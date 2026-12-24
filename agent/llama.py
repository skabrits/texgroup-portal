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


async def prepare(client, job, spec, attachment, context):
    messages = spec["messages"]
    user = messages[-1]
    data = json.loads(user["content"])
    image = user.pop("images", [])
    # llama.cpp counts reasoning and final text together, including the closing tag.
    thinking = min(THINK_BUDGET, 128) if job.mode == "route" else THINK_BUDGET
    effort = getattr(job, "effort", "default")
    if effort == "select":
        thinking = min(thinking, 1024)
    elif effort == "repair" and context == 32768:
        thinking = min(3072, thinking + thinking // 2)
    answer = answer_budget(context)
    # A read-only worker emits one small tool call or a 500-character report.
    action = min(answer, 640) if getattr(job, "role", "lead") in ("analyst", "research", "review") else answer
    output = {"answer": answer, "action": action, "tasks": answer * 5 // 8, "route": 96}[job.mode] + thinking + 16
    # /apply-template counts text. Keep headroom for image embeddings and their markers.
    budget = context - output - 128 - (1024 if image else 0)
    fields = {
        "материалы портала": job.context if effort == "default" else "",
        "вложение": attachment.get("text", ""),
        "предыдущий вопрос для контекста": job.previous,
    }
    lengths = {key: min(len(text), 6 * context) for key, text in fields.items() if text}
    # Trim complete old turns rather than slicing through field names, tool schemas or the latest request.
    material = data.get("материалы портала", {}) if effort != "default" else {}
    turns = material.get("история", [])
    reduced = False
    for _ in range(16):
        for key, length in lengths.items():
            data[key] = select_text(fields[key], job.question, length)
        # Keep user text containing template delimiters inside a JSON string.
        user["content"] = json.dumps(data, ensure_ascii=False).replace("<", r"\u003c").replace(">", r"\u003e")
        used = await count_tokens(client, messages)
        if used <= budget:
            break
        if len(turns) > 1:
            del turns[:max(1, len(turns) // 2)]
            reduced = True
            continue
        if material.get("фрагменты"):
            material.pop("фрагменты")
            reduced = True
            continue
        if not lengths:
            raise TooLong
        ratio = min(0.85, 0.92 * budget / used)
        lengths = {key: max(100, int(length * ratio)) for key, length in lengths.items()}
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
    clipped = reduced or any(len(fields[k]) > size for k, size in lengths.items())
    return body, {"clipped": clipped, "tokens": used, "context": context, "thinking_budget": thinking}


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
