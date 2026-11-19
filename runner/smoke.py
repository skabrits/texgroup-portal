"""End-to-end check using two disposable Docker jobs on an enabled demo slot."""
import argparse
from pathlib import Path

from .client import RunnerError, run
from .protocol import valid_slot


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--slot", type=valid_slot, default="demo")
    parser.add_argument("--spool", type=Path, default=Path("/data/runner"))
    args = parser.parse_args()
    code = (Path(__file__).resolve().parents[1] / "adapters" / "demo.py").read_bytes()
    folder = args.spool / args.slot
    config = {"day": "2030-01-16"}
    try:
        initial = run(folder, code, config, None)
        if not initial["complete"] or {r["entity"] for r in initial["records"]} != {"calendar", "equipment"}:
            raise RunnerError("Отсутствуют ожидаемые записи")
        again = run(folder, code, config, initial["cursor"])
        if again["records"] or again["complete"]:
            raise RunnerError("Неверный результат инкрементальной загрузки")
    except RunnerError as exc:
        parser.exit(1, str(exc) + "\n")
    print("Два задания завершены: полный импорт оборудования и календаря, затем пустой инкремент.")


if __name__ == "__main__":
    main()
