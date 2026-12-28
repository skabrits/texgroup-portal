"""Short-lived reading jobs. Only the synthesis sees a reader's report."""
import asyncio
from pathlib import Path
import time
import httpx

from . import assistant, specialists, web_search
from .db import pack


def passages(text, question, limit):
    """Read short documents in full, rank overlapping windows of long ones."""
    if len(text) <= limit:
        return text
    words = assistant.terms(question)
    chunks = []
    for offset in range(0, len(text), 1600):
        piece = text[offset:offset + 1800]
        score = len(words.intersection(assistant.terms(piece)))
        chunks.append((score, offset, piece))
    top = sorted(chunks, key=lambda item: -item[0])[:max(1,limit//1804)]
    return "\n…\n".join(piece for _,_,piece in sorted(top,key=lambda it:it[1]))[:limit]


async def extract(name, raw):
    suffix = Path(name).suffix.lower()
    async with httpx.AsyncClient(trust_env=False, timeout=15) as client:
        res = await client.post("http://agent:8010/extract", files={"file":("source"+suffix,raw)})
        return res.raise_for_status().json().get("text","")


async def page(link):
    async with httpx.AsyncClient(trust_env=False, timeout=30) as client:
        response = await client.post("http://reader:8092/read", json={"url":link})
        response.raise_for_status()
        if response.headers.get("content-type") == "application/pdf":
            return await extract("page.pdf",response.content), False
        data = response.json()
        return data["text"], data["cut"]


async def read_pages(hits, question, progress, deadline, verify, generate, *, reuse=False, chosen=None, part=0):
    # With one GPU slot, leave one full generation and part of the deadline to the coordinator.
    seen = set()
    remaining = min(specialists.MAX_JOBS - len(progress.get("team", [])),
                    specialists.MAX_CALLS - progress["generations"] - 1)
    for number,hit in enumerate(hits,1):
        if remaining <= 0 or asyncio.get_running_loop().time() > deadline-65:
            break
        if chosen and number not in chosen:
            continue
        if not chosen and hit["host"] in seen:
            continue
        if reuse and not hit.get("_text"):
            continue
        seen.add(hit["host"])
        remaining -= 1
        start = time.monotonic()
        worker = specialists.begin(progress, "reader", f"[{number}] {hit['host']} · {question[:220]}")
        worker["title"] = f"Читатель [{number}] · {hit['host']}"
        try:
            await verify()
            if not hit.get("_text"):
                async with asyncio.timeout_at(min(deadline-65, asyncio.get_running_loop().time()+36)):
                    text, cut = await page(hit["url"])
                if not text.strip():
                    raise ValueError
                hit["_text"] = text[:350000]
                hit["_cut"] = cut or len(text) > 350000
            limit = min(32000, assistant.local_context())
            hit["parts"] = (len(hit["_text"])+limit-1)//limit
            if part:
                if part>hit["parts"]:
                    raise ValueError
                portion = hit["_text"][(part-1)*limit:part*limit]
                hit["coverage"] = f"часть {part} из {hit['parts']}"
            else:
                portion = passages(hit["_text"],question,limit)
                hit["coverage"] = "выдержки" if hit["_cut"] or len(hit["_text"])>limit else "весь текст"
            progress["generations"] += 1
            worker["calls"] = 1
            worker["status"] = "Читает"
            local = {"answer":""}
            job = {"mode":"answer","effort":"select","question":question,
                   "context":pack({"история":[],"чтение страницы":portion,"источник":hit["host"]})}
            await verify()
            async with asyncio.timeout_at(min(deadline-65, asyncio.get_running_loop().time()+145)):
                response = await generate(job, None, local)
            report = local["answer"].strip()[:1800]
            if response.get("state") not in ("model","truncated") or not report:
                raise ValueError
            await verify()
            if local.get("clipped"):
                hit["coverage"] = "выдержки"
            hit["report"] = report
            specialists.end(worker,start,"Готово",report)
        except (ValueError, TypeError, KeyError, TimeoutError, httpx.HTTPError):
            hit["coverage"] = "поисковый фрагмент"
            hit.pop("report",None)
            specialists.end(worker,start,"Только выдача","Не удалось получить ответ по тексту страницы.")


def public(hits):
    return [{k:v for k,v in hit.items() if k not in {"_text","_cut","report"}} for hit in hits]
