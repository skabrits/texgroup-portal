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


def sample(seed, turns):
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


async def run(sizes, seed):
    fixture = LiveQwen("test_deadline")
    fixture.setUp()
    try:
        async with httpx.AsyncClient(trust_env=False, timeout=480) as client:
            await llama.ready(client, 32768)
            results = [await probe(client, n, seed) for n in sizes]
        print(f"exact {sum(results)}/{len(results)}")
        return all(results)
    finally:
        fixture.doCleanups()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sizes", type=int, nargs="+", default=[4000, 12000, 21000, 27500])
    parser.add_argument("--seed", type=int, default=61)
    args = parser.parse_args()
    if not all(1500 <= n <= 28000 for n in args.sizes):
        parser.error("Choose input lengths between 1500 and 28000 tokens.")
    LiveQwen.setUpClass()
    raise SystemExit(0 if asyncio.run(run(args.sizes, args.seed)) else 1)
