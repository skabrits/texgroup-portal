"""Opt-in multi-fact attention probe against the user's llama.cpp. Synthetic conversations only."""
import argparse
import asyncio
import json
import random
import time

import httpx

from agent import llama, service
from portal.db import pack
from tests.live_qwen import LiveQwen


def sample(seed, turns, values=None):
    rng = random.Random(seed)
    topics = ("Парус", "Тайга", "Гранит", "Утёс", "Атлас", "Маяк", "Волна", "Гроза", "Прибой")
    history = []
    for n in range(turns):
        stage = rng.choice(topics)
        equipment = rng.choice(("проектор", "пульт", "компрессор", "микрофон", "штатив"))
        room = rng.randint(100, 999)
        history.append({"пользователь": f"На площадке «{stage}» в зале {room} проверь {equipment} "
                                        f"после репетиции в {rng.randrange(10, 21)}:{rng.randrange(6)}0. "
                                        f"Маркировка оборудования {rng.randrange(10000, 99000)}.",
                        "состояние": "model",
                        "ответ": f"Для проверки на площадке «{stage}» в зале {room} потребуется {equipment}. "
                                 "Сверьте подключение, питание и работоспособность до начала выступления."})
    if values is None:
        values = rng.sample(range(10000, 99999), 5)
    for position, message in (
        (0, f"Для фестиваля «Полюс» номер заказа {values[0]}."),
        (turns // 4, f"На «Полюс» сначала планируем взять пульт {values[1]}."),
        (turns // 2, f"Пропуск для разгрузки фестиваля «Полюс» имеет номер {values[2]}."),
        (turns * 3 // 4, f"Замена для «Полюса». Берём другой пульт, его номер {values[3]}. Старый отменён."),
        (turns - 2, f"Для «Полюса» забираем кейс {values[4]}."),
    ):
        history[position] = {"пользователь": message, "состояние": "model", "ответ": "Понял."}
    return history, [str(values[i]) for i in (0, 2, 3, 4)], str(values[1])


QUESTION = ("Напомни по нашему диалогу о фестивале «Полюс» номер заказа, пропуска, "
            "актуального пульта и кейса именно в этом порядке. Только четыре номера через пробел.")


def request(turns, seed):
    history, targets, obsolete = sample(seed, turns)
    job = service.Input(mode="answer", effort="work", question=QUESTION, context=pack({"история": history}))
    return job, service.payload(job, "", None), targets, obsolete


async def probe(client, size, seed):
    turns = max(12, size // 100)
    for _ in range(4):
        job, spec, targets, obsolete = request(turns, seed)
        length = await llama.count_tokens(client, spec["messages"])
        if abs(length - size) < 120:
            break
        turns = max(12, round(turns * size / length))
    body, stats = await llama.prepare(client, job, spec, {}, 32768)
    body.update(temperature=0, seed=seed)
    print(f"seed={seed} turns={turns} raw={length} used={stats['tokens']} clipped={stats['clipped']}", flush=True)
    started = time.monotonic()
    parts = []
    async for event in llama.stream(client, body):
        parts.append(event["message"]["content"])
    result = "".join(parts).strip()
    hits = [number in result for number in targets]
    exact = result.split() == targets
    print(f"hits={hits} obsolete={obsolete in result} exact={exact} "
          f"seconds={time.monotonic()-started:.1f} answer={result[:96]!r} expected={targets}", flush=True)
    return exact


SUM_QUESTION = ("Для каждого зала сложи количество только по оплаченным строкам (да). "
                "Ответ — три целых числа для А Б В через пробел.")


def sales(count):
    rng = random.Random(1981)
    sums = {"А":0, "Б":0, "В":0}
    rows = ["Зал;Количество;Оплачен"]
    for _ in range(count):
        hall = rng.choice(list(sums))
        amount = rng.randint(1,17)
        paid = rng.choice(["да","нет","да"])
        rows.append(f"{hall};{amount};{paid}")
        if paid == "да":
            sums[hall] += amount
    return "\n".join(rows), sums


def controls(suite):
    if suite == "math":
        question = ("Монтаж сцены длится 47 минут, потом саундчек 38 минут, и надо оставить запас ещё 19 минут. "
                    "Начало концерта в 20:00. Во сколько самое позднее начинать монтаж? Ответ в формате ЧЧ:ММ.")
        for budget in (512,1024):
            yield "clock", budget, question, "18:16"
        for count, budget in ((8,512),(24,1024),(24,2048),(96,2048)):
            csv, sums = sales(count)
            yield f"rows={count}", budget, SUM_QUESTION + "\n" + csv, " ".join(map(str,sums.values()))
    elif suite == "history":
        from portal.dialog import memory_order
        # Keep both the facts and the correction fixed while changing only distractors.
        for count, focus in ((24,False),(150,False),(242,True),(242,False),(340,False)):
            history, expected, _ = sample(91, count, [47319,17902,21315,63501,84103])
            if focus:
                history = [history[i] for i in sorted(memory_order(history,QUESTION)[:12])]
            content = pack({"история":history,"текущий запрос":QUESTION})
            yield f"turns={len(history)}/{count}", 768, content, " ".join(expected)


async def control(client, label, budget, text, expected):
    messages = [
        {"role":"system","content":"Ответь по фактам, учитывая последние исправления. Дай только требуемый ответ без пояснений."},
        {"role":"user","content":text},
    ]
    tokens = await llama.count_tokens(client, messages)
    if tokens + budget + 240 > 32768:
        print(f"{label} input={tokens} too long", flush=True)
        return False
    body = dict(model=llama.ALIAS, messages=messages, max_tokens=budget+112, stream=True,
                temperature=0, seed=91, top_k=20, top_p=.95, reasoning_format="deepseek",
                reasoning_budget_tokens=budget, chat_template_kwargs=llama.TEMPLATE)
    start = time.monotonic()
    parts = [event["message"]["content"] async for event in llama.stream(client,body)]
    actual = " ".join("".join(parts).split())
    print(f"{label} input={tokens} budget={budget} seconds={time.monotonic()-start:.1f} "
          f"exact={actual==expected} answer={actual[:96]!r} expected={expected!r}", flush=True)
    return actual == expected


async def run(sizes, seed, baseline=None):
    fixture = LiveQwen("test_deadline")
    fixture.setUp()
    try:
        async with httpx.AsyncClient(trust_env=False, timeout=480) as client:
            await llama.ready(client, 32768)
            if baseline:
                results = [await control(client, *case) for case in controls(baseline)]
            else:
                results = [await probe(client, n, seed) for n in sizes]
        print(f"exact {sum(results)}/{len(results)}")
        return all(results)
    finally:
        fixture.doCleanups()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sizes", type=int, nargs="+", default=[4000, 12000, 21000, 27500])
    parser.add_argument("--seed", type=int, default=61)
    parser.add_argument("--baseline", choices=("history","math"),
                        help="Fixed synthetic prompts directly to llama.cpp without the agent")
    args = parser.parse_args()
    if not all(1500 <= n <= 28000 for n in args.sizes):
        parser.error("Choose input lengths between 1500 and 28000 tokens.")
    LiveQwen.setUpClass()
    raise SystemExit(0 if asyncio.run(run(args.sizes, args.seed, args.baseline)) else 1)
