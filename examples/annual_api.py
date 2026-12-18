"""Create or reuse one yearly draft with a scoped personal key. Never approves it."""
import argparse
import json
import os
from urllib.parse import urlsplit
import httpx


def run(client, series_id, year):
    params={"id":series_id,"year":year}
    response=client.post("commands/series.generate",json=params,
                         headers={"Idempotency-Key":f"prepare-{series_id}-{year}"})
    response.raise_for_status()
    row=next((e for e in response.json()["editions"] if e["year"]==year),None)
    if not row:
        raise RuntimeError("Год недоступен. Проверьте область ключа и права организатора.")
    return row


def main():
    parser=argparse.ArgumentParser(description="Подготовить выпуск ежегодной серии")
    parser.add_argument("series_id")
    parser.add_argument("year",type=int)
    args=parser.parse_args()
    url=os.environ["PORTAL_URL"].rstrip("/")
    parts=urlsplit(url)
    if not parts.hostname or parts.username or parts.password or parts.query or parts.fragment or (
        parts.scheme!="https" and not (parts.scheme=="http" and parts.hostname in {"127.0.0.1","::1"})):
        parser.error("Укажите HTTPS-адрес портала или локальный адрес демостенда")
    with httpx.Client(base_url=url+"/api/v1/",headers={"Authorization":"Bearer "+os.environ["PORTAL_TOKEN"]},
                      timeout=20,follow_redirects=False,trust_env=False) as client:
        try:
            row=run(client,args.series_id,args.year)
        except httpx.HTTPStatusError as exc:
            raise SystemExit(f"Ошибка API {exc.response.status_code}. Проверьте год, состояние серии и права ключа.") from None
        print(json.dumps(row,ensure_ascii=False))


if __name__=="__main__":
    main()
