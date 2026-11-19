"""Stream the portal's durable files to or from a tar archive, or compute a content index."""

import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import sys
import tarfile

CHUNK = 1024 * 1024
SPOOL = "runner"  # Transient adapter jobs; persisted uploads and installed code are under /data elsewhere.


def entries(root: Path):
    for parent, dirs, files in os.walk(root):
        base = Path(parent)
        if base == root and SPOOL in dirs:
            dirs.remove(SPOOL)
        dirs.sort()
        files.sort()
        for name in [*dirs, *files]:
            path = base / name
            if path.is_symlink() or not (path.is_dir() or path.is_file()):
                raise ValueError(f"Необычный тип файла в томе: {path.relative_to(root)}")
            yield path


def pack(root: Path, stream) -> None:
    with tarfile.open(fileobj=stream, mode="w|gz") as archive:
        for path in entries(root):
            archive.add(path, arcname=path.relative_to(root).as_posix(), recursive=False)


def unpack(root: Path, stream) -> None:
    if any(p.name != SPOOL for p in root.iterdir()):
        raise ValueError("Для восстановления нужен пустой том.")
    with tarfile.open(fileobj=stream, mode="r|gz") as archive:
        for member in archive:
            name = PurePosixPath(member.name)
            if not name.parts or name.is_absolute() or ".." in name.parts or name.parts[0] == SPOOL:
                raise ValueError("Недопустимый путь в архиве.")
            target = root.joinpath(*name.parts)
            if member.isdir():
                target.mkdir(parents=True, exist_ok=True)
            elif member.isfile():
                target.parent.mkdir(parents=True, exist_ok=True)
                with archive.extractfile(member) as src, target.open("xb") as dst:
                    shutil.copyfileobj(src, dst, CHUNK)
                target.chmod(0o600)
            else:
                raise ValueError("Архив содержит неподдерживаемый тип записи.")


def content_index(root: Path) -> dict:
    index = hashlib.sha256()
    total = count = 0
    for path in sorted(entries(root)):
        rel = path.relative_to(root).as_posix().encode()
        if path.is_dir():
            index.update(b"d\0" + rel + b"\0")
        else:
            with path.open("rb") as src:
                digest = hashlib.file_digest(src, "sha256").digest()
            size = path.stat().st_size
            total += size
            count += 1
            index.update(b"f\0" + rel + b"\0" + str(size).encode() + b"\0" + digest)
    return {"files": count, "bytes": total, "sha256": index.hexdigest()}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("pack", "unpack", "index"))
    parser.add_argument("--root", type=Path, default=Path("/data"))
    args = parser.parse_args()
    if not args.root.is_dir():
        parser.error(f"Отсутствует каталог {args.root}")
    if args.command == "pack":
        pack(args.root, sys.stdout.buffer)
    elif args.command == "unpack":
        unpack(args.root, sys.stdin.buffer)
    else:
        print(json.dumps(content_index(args.root)))
