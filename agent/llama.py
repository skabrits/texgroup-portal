"""Local llama-server. Only JSON text and locally re-encoded images cross this boundary."""
import json
import os
import re

BASE = "http://assistant:11434"
ALIAS = "qwen35-4b"
THINK_BUDGET = int(os.getenv("AGENT_THINK_BUDGET", "512"))
if not 1 <= THINK_BUDGET <= 2048:
    raise RuntimeError("Invalid reasoning budget")
TEMPLATE = {"enable_thinking": True}


def answer_budget(context):
    # Preserve both legacy windows. From 16K on, reserve 1/16 for the final response.
    return max(1024, context // 16)


async def ready(client, context):
    props = (await client.get(BASE + "/props")).raise_for_status().json()
    models = (await client.get(BASE + "/v1/models")).raise_for_status().json()["data"]
    if not any(m["id"] == ALIAS for m in models):
        raise ValueError("unexpected local model")
    if props["default_generation_settings"]["n_ctx"] != context:
        raise ValueError("context size differs from profile")
    if not props.get("modalities", {}).get("vision"):
        raise ValueError("vision projector missing")


def select_text(text, question, limit):
    """Preserve the opening and highest ranking excerpts in their original order."""
    if len(text) <= limit:
        return text
    if limit < 600:
        return text[:limit]
    width = min(1100, limit // 3)
    terms = set(re.findall(r"\w{4,}", question.casefold()))
    stems = {word[:5] for word in terms}
    pieces = [text[i:i + width] for i in range(0, len(text), width)]

    def score(i):
        words = set(re.findall(r"\w{4,}", pieces[i].casefold()))
        return 2 * len(terms & words) + len(stems.intersection(w[:5] for w in words))

    count = max(2, (limit + 5) // (width + 5))
    candidates = range(1, len(pieces))
    # If there is no exact match, include the conclusion as well as the beginning.
    ranked = sorted(candidates, key=lambda i: (score(i), i == len(pieces) - 1), reverse=True)
    best = sorted(ranked[:count - 1])
    return "\n[…]\n".join(pieces[i] for i in [0, *best])[:limit]


async def count_tokens(client, messages):
    templated = await client.post(BASE + "/apply-template", json={
        "messages": messages, "chat_template_kwargs": TEMPLATE
    })
    prompt = templated.raise_for_status().json()["prompt"]
    response = await client.post(BASE + "/tokenize", json={
        "content": prompt, "parse_special": True, "add_special": True
    })
    tokens = response.raise_for_status().json()["tokens"]
    if not tokens:
        raise ValueError("missing token count")
    return len(tokens)


class TooLong(ValueError):
    pass


def select_history(turns, priority, sizes, budget):
    """Fit complete exchanges by relevance and return them in conversation order."""
    keep = []
    for i in priority:
        if sizes[i] <= budget:
            keep.append(i)
            budget -= sizes[i]
    return [turns[i] for i in sorted(keep)], sum(sizes[i] for i in keep)


def encode_prompt(data):
    # Keep user text containing template delimiters inside a JSON string.
    return json.dumps(data, ensure_ascii=False).replace("<", r"\u003c").replace(">", r"\u003e")


async def prepare(client, job, spec, attachment, context):
    messages = spec["messages"]
    user = messages[-1]
    data = json.loads(user["content"])
    image = user.pop("images", [])
    material = data.get("материалы портала")
    # llama.cpp counts reasoning and final text together, including the closing tag.
    thinking = min(THINK_BUDGET, 128) if job.mode == "route" else THINK_BUDGET
    effort = getattr(job, "effort", "default")
    if effort == "select":
        thinking = min(thinking, 1024)
        # Avoid spending a full planning pass on a short, standalone tool choice.
        # Keep the larger allowance for bindings, corrections and follow-ups.
        if (job.mode == "action" and job.role == "lead" and len(job.question) <= 120
                and not (image or attachment.get("text") or job.previous) and isinstance(material, dict)
                and not any(material.get(k) for k in ("история", "вложение", "проверка", "уточнение",
                    "параметры действия", "план поручения", "текущий черновик", "рабочий CSV", "итоги специалистов"))):
            thinking = min(thinking, 384)
        elif spec.get("presentation"):
            thinking = min(thinking, 768)
    elif effort == "repair" and context == 32768:
        thinking = min(3072, thinking + thinking // 2)
    if job.role == "clarifier":
        thinking = min(thinking, 512)
    answer = answer_budget(context)
    if job.mode=="answer" and isinstance(material,dict) and "чтение страницы" in material:
        answer = min(answer,512)
    # A read-only worker emits one small tool call or a 500-character report.
    action = min(answer, 640) if getattr(job, "role", "lead") in ("analyst", "research", "review") else answer
    if isinstance(material, dict) and "план пакета" in material:
        action = answer
    output = {"answer": answer, "action": action, "tasks": answer * 5 // 8, "route": 96}[job.mode] + thinking + 16
    # /apply-template counts text. Keep headroom for image embeddings and their markers.
    budget = context - output - 128 - (1024 if image else 0)
    fields = {
        "материалы портала": job.context if effort == "default" else "",
        "вложение": attachment.get("text", ""),
        "предыдущий вопрос для контекста": job.previous,
    }
    lengths = {key: min(len(text), 6 * context) for key, text in fields.items() if text}
    material = data.get("материалы портала", {}) if effort != "default" else {}
    turns = material.get("история", [])
    selection = material.pop("отбор истории", {})
    total = selection.get("всего", len(turns))
    priority = selection.get("приоритет", [])
    if sorted(priority) != list(range(len(turns))):
        priority = list(reversed(range(len(turns))))
    sizes = [len(json.dumps(t, ensure_ascii=False)) + 2 for t in turns]
    history_size = sum(sizes)
    # Limit the quick tool selector to about a quarter-window of dialogue.
    # Evidence, files and the answer stage can use the full available budget.
    quick = job.mode == "action" and effort == "select" and bool(turns)
    fixed = None
    reduced = False
    for _ in range(16):
        if turns:
            material["история"], history_size = select_history(turns, priority, sizes, history_size)
        for key, length in lengths.items():
            data[key] = select_text(fields[key], job.question, length)
        if effort != "default" and "текущий запрос" in data:
            # Place the latest instruction after the chronological transcript and the attachment.
            data["текущий запрос"] = data.pop("текущий запрос")
        user["content"] = encode_prompt(data)
        used = await count_tokens(client, messages)
        if quick and used > context // 4:
            quick = False
            without_history = {**data, "материалы портала": {**material, "история":[]}}
            full = user["content"]
            user["content"] = encode_prompt(without_history)
            history_tokens = used - await count_tokens(client, messages)
            user["content"] = full
            if history_tokens > context // 4:
                history_size = history_size * (context // 4) // history_tokens
                continue
        if used <= budget:
            break
        # Reduce optional inputs together. Cutting the entire transcript first
        # would lose the user's instructions whenever a long file is attached.
        if fixed is None:
            mandatory = {k:v for k,v in data.items() if k not in lengths}
            if turns:
                mandatory["материалы портала"] = {**material, "история":[]}
            user["content"] = encode_prompt(mandatory)
            fixed = await count_tokens(client, messages)
        if fixed < budget and (history_size or any(n > 100 for n in lengths.values())):
            ratio = min(0.94, 0.96 * (budget - fixed) / (used - fixed))
            history_size = int(history_size * ratio)
            lengths = {key: min(n, max(100, int(n * ratio))) for key, n in lengths.items()}
            continue
        if material.get("фрагменты"):
            material.pop("фрагменты")
            fixed = None
            reduced = True
            continue
        raise TooLong
    else:
        raise TooLong
    if image:
        user["content"] = [
            {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + image[0]}},
            {"type": "text", "text": user["content"]},
        ]
    # Per-request options also override the disabled default in the original sm61-v1 image.
    body = {"model": ALIAS, "messages": messages, "max_tokens": output, "stream": True,
            "temperature": 0.6, "top_k": 20, "top_p": 0.95, "cache_prompt": False,
            "chat_template_kwargs": TEMPLATE, "reasoning_format": "deepseek",
            "reasoning_budget_tokens": thinking}
    if "format" in spec:
        body["response_format"] = {"type": "json_schema", "json_schema": {
            "name": job.mode, "strict": True, "schema": spec["format"]}}
    retained = len(material.get("история", []))
    clipped = reduced or retained < total or any(len(fields[k]) > size for k, size in lengths.items())
    return body, {"clipped": clipped, "tokens": used, "context": context, "thinking_budget": thinking,
                  "history_used":retained, "history_total":total}


async def stream(client, body):
    async with client.stream("POST", BASE + "/v1/chat/completions", json=body) as response:
        response.raise_for_status()
        async for line in response.aiter_lines():
            if not line.startswith("data:"):
                continue
            raw = line[5:].strip()
            if raw == "[DONE]":
                break
            packet = json.loads(raw)
            if "error" in packet:
                raise ValueError("generation failed")
            choices = packet.get("choices")
            if not choices:
                continue
            choice = choices[0]
            finish = choice.get("finish_reason")
            if finish not in (None, "stop", "length"):
                raise ValueError("unexpected generation status")
            delta = choice.get("delta") or {}
            yield {"message": {"content": delta.get("content") or ""}, "done": bool(finish),
                   "thinking": bool(delta.get("reasoning_content") or delta.get("reasoning")),
                   "done_reason": finish}
            if finish:
                return
    raise ValueError("incomplete generation")
