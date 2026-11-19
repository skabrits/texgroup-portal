"""Content-addressed local or Nextcloud storage. Access control belongs to the caller."""

import hashlib
import os
import re
import stat
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

import httpx


_KEY = re.compile(r"[0-9a-f]{64}\Z")
_MAX_BYTES = 20 * 1024 * 1024


class StorageError(OSError):
    """Safe diagnostic for the operator. Never includes URLs, credentials, or contents."""


def _validate_key(key):
    if not isinstance(key, str) or not _KEY.fullmatch(key):
        raise ValueError("Требуется SHA-256 содержимого файла в нижнем регистре")


def _verified(key, content):
    if len(content) > _MAX_BYTES or hashlib.sha256(content).hexdigest() != key:
        raise StorageError("Размер или контрольная сумма файла не совпадает")
    return content


def _backend():
    backend = os.getenv("FILES_BACKEND", "local").lower()
    if backend not in {"local", "webdav"}:
        raise StorageError("Неизвестный тип хранилища файлов")
    return backend


def _local_root():
    root = Path(os.getenv("DATA_DIR", "./var")) / "files"
    root.mkdir(mode=0o750, parents=True, exist_ok=True)
    if root.is_symlink() or not root.is_dir():
        raise StorageError("Неверная папка локального хранилища")
    return root


def _sync_directory(root):
    fd = os.open(root, os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _get_local(path, key):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > _MAX_BYTES:
            raise StorageError("Повреждён объект локального хранилища")
        return _verified(key, stream.read(_MAX_BYTES + 1))


def _put_local(key, data):
    root = _local_root()
    target = root / key
    fd, temp = tempfile.mkstemp(prefix=".upload-", dir=root)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        try:
            os.link(temp, target)
        except FileExistsError:
            _get_local(target, key)
        _sync_directory(root)
    finally:
        os.unlink(temp)


def _webdav_config():
    root = os.getenv("WEBDAV_URL", "").rstrip("/")
    parts = urlsplit(root)
    if (parts.scheme != "https" or not parts.hostname or parts.username is not None
            or parts.password is not None or parts.query or parts.fragment or "\\" in root
            or any(ch.isspace() or ord(ch) < 32 for ch in root)):
        raise StorageError("WEBDAV_URL должен содержать HTTPS-адрес папки")
    user = os.getenv("WEBDAV_USER", "")
    password_file = os.getenv("WEBDAV_PASSWORD_FILE")
    password = Path(password_file).read_text(encoding="utf-8").rstrip("\r\n") if password_file else os.getenv("WEBDAV_PASSWORD", "")
    if not user or not password:
        raise StorageError("Не заданы учётные данные WebDAV")
    return root, (user, password)


def _client():
    return httpx.Client(timeout=httpx.Timeout(20, connect=5), follow_redirects=False, trust_env=False)


def _webdav(method, key, data=None):
    root, auth = _webdav_config()
    headers = {"If-None-Match": "*", "Content-Type": "application/octet-stream"} if method == "PUT" else {}
    statuses = {"GET": {200, 404}, "PUT": {200, 201, 204, 412}, "DELETE": {200, 204, 404}}
    try:
        with _client() as client, client.stream(method, f"{root}/{key}", headers=headers, auth=auth, content=data) as response:
            status = response.status_code
            if status not in statuses[method]:
                raise StorageError(f"WebDAV вернул HTTP {status}")
            if method == "GET" and status == 200:
                output = bytearray()
                for chunk in response.iter_bytes(65536):
                    if len(output) + len(chunk) > _MAX_BYTES:
                        raise StorageError("Удалённый файл превышает предел размера")
                    output.extend(chunk)
                return status, _verified(key, bytes(output))
            return status, b""
    except httpx.HTTPError:
        raise StorageError("Не удалось связаться с хранилищем WebDAV") from None


def put(key: str, data: bytes) -> None:
    """Create an immutable blob. Repeating a successful call verifies the shared object."""
    _validate_key(key)
    if not isinstance(data, bytes):
        raise TypeError("Ожидается двоичное содержимое файла")
    _verified(key, data)
    if _backend() == "local":
        _put_local(key, data)
    else:
        status, _ = _webdav("PUT", key, data)
        if status == 412:
            status, _ = _webdav("GET", key)
            if status == 404:
                raise StorageError("Объект изменился во время загрузки")


def get(key: str) -> bytes:
    """Read and verify a blob by its content digest after the caller authorizes access."""
    _validate_key(key)
    if _backend() == "local":
        return _get_local(_local_root() / key, key)
    status, data = _webdav("GET", key)
    if status == 404:
        raise FileNotFoundError("Содержимое файла отсутствует")
    return data


def delete(key: str) -> None:
    """Remove an unreferenced blob. The caller locks and checks the reference set."""
    _validate_key(key)
    if _backend() == "local":
        root = _local_root()
        (root / key).unlink(missing_ok=True)
        _sync_directory(root)
    else:
        _webdav("DELETE", key)
