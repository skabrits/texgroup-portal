#!/usr/bin/env python3
"""Interactive TeXgroup installer. Run on servachok with sudo python3 -I.
The portal image contains all release templates. Use the same tag for this file.
"""

import argparse
import datetime as dt
import fcntl
import getpass
import hashlib
import http.client
import json
import os
import pwd
import re
import secrets
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time
from contextlib import closing
from pathlib import Path
from urllib.parse import urlsplit
from uuid import UUID

VERSION = "1.41.4"
BASE = Path("/home/texgroup")
ROOT = BASE / "texgroup-portal"
VAULT = BASE / "vault"
STATE = VAULT / "vw-iam-state"
DB = VAULT / "vw-data/db.sqlite3"
RUNTIME = ROOT / "runtime"
KEYS = ROOT / "secrets"
CONFIG = ROOT / "config"
SPOOL = Path("/var/lib/texgroup-runtime")
LEDGER = RUNTIME / "installation.json"
PUBLIC = "https://texgroup.duckdns.org"
AUTH = "https://a.texgroup.duckdns.org"
VW = "https://v.texgroup.duckdns.org"
ISSUER = AUTH + "/application/o/texgroup/"
ORG = "cc7d4376-f550-48db-82f7-3a29f23ce2d0"
OLD = "vault-vw-iam-autosync"
PORTAL = "skabrits/texgroup-portal:" + VERSION
IMAGES = {
    "PORTAL_IMAGE": PORTAL,
    "IAM_IMAGE": "skabrits/texgroup-iam:1.8.7",
    "POSTGRES_IMAGE": "skabrits/texgroup-postgres:16-1.2.0",
    "RUNNER_IMAGE": "skabrits/texgroup-runner:1.9.1",
    "ADAPTER_IMAGE": "skabrits/texgroup-adapter:1.2.0",
}
# Recognize only unedited copies of the previous templates.
PREVIOUS = {
    "compose.yaml": "045e9728fa33617f626706844a475d78e0893f5392bcbc15cf4271ecf641e099",
    "compose.iam.yaml": "9cb03a263c6ad1510193a9e8bc37e4484f637f2410cbf796f345642c2bab6ee4",
    ".env.example": "1297bac61ac380c3a7304489422804bde2390565799081775a9b1d88f30ae939",
}
OWNER = None
LOG = None
RECORD = {}
FLAGS = []
RUN = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + secrets.token_hex(3)
READER = "texgroup-membership-reader"
PRIOR_171 = {
    ".env.example": "2e957b8fee3290fdc23272527837b521899706224fc919251066be78fbe333ee",
    "compose.yaml": "d4dc8f835bca237a4a08c767432553a697cf9aa777c789e76fe183e12966bea5",
    "compose.iam.yaml": "decfb373a5828eec41d41a19b8182a3b494171246e2faca539c0b2d72f4ba499",
    "compose.runner.yaml": "d51ce52135f86c95fb07cbad2b9ec684a6d0780cb9f49cd8c95cb9c5c18313c9",
}
PRIOR_172 = {
    ".env.example": "f9014cf6e371c9660fdd91a25140166ed6fe878c9613c38ada494d0333a5db61",
    "compose.yaml": "9d8bf4906301d5735362c1e5f9271847f2010404b9cb61b37243e42775d20f73",
    "compose.telegram.yaml": "55942b5ace9a60ca87a511abe6195b0d250f58f22026858a646b35a7860c5699",
}
PRIOR_180 = {
    ".env.example": "df65033056b954b966eb9e8a0e37d904ffb28dda14c4bfdd28681969cbff38fe",
    "compose.yaml": "4ec02a3c4eae64d0689107b6aabb648dc746937ba310c812e1a3f2b0a37b260e",
    "compose.telegram.yaml": "e96af9052cf9f1cd9e4ab0256035699255c1dc1acaa9306d30e746c24acd4055",
}
PRIOR_110 = {
    ".env.example": "3d2b2c2025a55f840c93533eee2b7d93a4a6a2511158e4e181fa182b54ed00b4",
    "compose.yaml": "779c1137fc5e0085283d5be9259cde72602913ccc141b4fc2423efc960adfc09",
    "compose.telegram.yaml": "9368e553364a661fba6dc91a53f573f774bcff25084a1a354807c24306a9809e",
}
PRIOR_111 = {
    ".env.example": "7b5d132de17523b861114c0a8ca55c748983a31bd223e5de81c1abae66d7e76f",
    "compose.yaml": "fa4cf212986b53161c6fd591ea2c46596423c2b151f6ed802617fcadd540155d",
    "compose.telegram.yaml": "233e22d8a30465bf72bf16612b06437f4cba51b94720605445ef065e6392e0ef",
}
PRIOR_112 = {
    ".env.example": "473e47e7439070b13bee65d18aae6f5a03bcde6bf8c00240f6244e2ec470ecf0",
    "compose.yaml": "775b29ca08ea073e12896e94d3b7827894bd2d38ec728ce9de2cad6b209a8615",
    "compose.telegram.yaml": "7009e347f532bc785004e98580804eb48fa21dbebd8ffc81940dd4cf48d22c3c",
}
PRIOR_113 = {
    ".env.example": "8e1903174a480bd434192ed511dec817abe375a7f7dbdfa9048db81a7e370d9b",
    "compose.yaml": "e40b042ede33a790d2114055aa044e2ec1e015b16e8ee58d41b09b595a72c8a5",
    "compose.telegram.yaml": "4ba762829567d163f95bf050441f3dcd8314dafec59d3fee28789bb37bffc902"
}
PRIOR_114 = {
    ".env.example": "3847397fed3b0dc695ab187f3f4b8dacde18e23ff30d9508ec26bde55ed148d2",
    "compose.yaml": "6f3558dcbde7b9c89db2fd87566a2a6a76df2345ae27cb1fed4614cdf117e80a",
    "compose.telegram.yaml": "93bdc3ffd504779b3f1eac01cf85492e5e8c8d0f53f79116ec1aa20ddde415ba",
}
PRIOR_115 = {
    ".env.example": "4cf89ba0f4a0bf62439659f2df7d5dc4339cd3695653db80df9aab1c06ebc654",
    "compose.yaml": "3fd266acb0ca6b36bb65ac2280386c95fd08f3ee3517ac2d2de36154e80e6c1a",
    "compose.telegram.yaml": "641c0a32bc1df0b13c11eff0e5a9c43695747b92848561a0a28e98463683d9cb"
}
PRIOR_116 = {
    ".env.example": "0318166dc3b59588862a05e2446c8277bea9630382f435926d64378624f3d1f1",
    "compose.yaml": "5360074384038e9fa80c817293f5b9d5dc27858f2143938649ebddca5e08c342",
    "compose.telegram.yaml": "acfae1413104957f799253f27ddf1a2481db4818046eb0f9fad49b48ac5ad86d"
}
PRIOR_117 = {
    ".env.example": "24467aae66669358f5944c089262cfcb13e493d8e5520c25238c580db87ecaf9",
    "compose.yaml": "4a3b718daf7c948688852148aa39ca5fd1b08324875a76586ee44a4f87f79850",
    "compose.telegram.yaml": "e3fcea284f900b5062af83534bfab7b91535c133fd02bbe58bca1bb3c592e5ec",
}
PRIOR_118 = {
    ".env.example": "79e5ddfe6244d196be32674eeb0cd08af3cdd46a23638f69058e1a62e1c823bc",
    "compose.yaml": "2800f48dd4aee1a2cc52219954aa28ca6a122becdc02c5da44cab2d16256245f",
    "compose.telegram.yaml": "68e7052754af865bd60c63799338b11185e912d500b6874e27f4e33dbb373309",
}
PRIOR_1181 = {
    ".env.example": "08dad3f797026e920b37ffc67714f87f8155a4ef775b410e39755577c5c3e78a",
    "compose.yaml": "6d2ebb2c4135d7e655030b1abc880b28f903c6feec88bf85fbaf4d744a03ad06",
    "compose.telegram.yaml": "1829b4f963a76d50499983cbf2d40a6c3ae61460e7ac86f7e13fb8a7252e058e"
}
PRIOR_119 = {
    ".env.example": "a67bbbfb286593c2be90df58804a87408ea372889eeae2e3fc5c1cb2d11ab322",
    "compose.yaml": "c9e778a1c1a92a32f20179c207aabdadca0f5d4dd68c9f6931a1aa0a837139d3",
    "compose.telegram.yaml": "52b28c6980d6ec0a42f9bea85a71f0c5f9dc847d2f8962d43958e0c3ec676eb2"
}
PRIOR_120 = {
    ".env.example": "8de285ab9accd0e3d9f9ad95ca6f3f0951a7be0cd8e0b7f2704c0cf1f337b7a4",
    "compose.yaml": "280d2469a53ed16e88bbd884c0f163237150d41fda3f7065cbce8810c7581484",
    "compose.telegram.yaml": "e4e6a98b29de944e0f359d14e09e73c0fd8fbf9913c2acfbbbe0de56ab5a9e4e"
}
PRIOR_1201 = {
    ".env.example": "cd29b3afd88beb73169696c274273d8dee893795ec3652152357f1100807754d",
    "compose.yaml": "1bce9cd443c0ddc1e63f4691ad4d95a6af0c8f7a642073edbd5017ab43fe3eb1",
    "compose.telegram.yaml": "573cde0dcdbf7b51ab42081e6bf8f8aafbb0599575f53334ee566ddf950d6edb"
}
PRIOR_121 = {
    ".env.example": "a4564ebda6a422d7d96c53165e9d95aa2e4cfb98711baf7caa06abcc6e147c5a",
    "compose.yaml": "1b4cdf0e25318e3876fe3634f2315b513287f45ed609b1b38476635cb790dcd5",
    "compose.telegram.yaml": "f8aed625aa11fe3f27e85a0f890df217d7f4b6d72b57bde7e011c4e8748555a8",
    "compose.runner.yaml": "c786fe0f264c1eb93849a1517905dfc5695fae73400f8a95957720b4cf631efc"
}
PRIOR_122 = {
    ".env.example": "9a63982aa9de68d29c34c07b8a61cb52a0d85fc3eaa3749dcaa7a24c7b97d191",
    "compose.yaml": "7914d9a1390a3b9edee31ed45a71b56c77e814c147749b5582539c2904414742",
    "compose.telegram.yaml": "9298266ead0fe1643f9069ed8ce9172b2113077043588ac989ef4b3156467613",
}
PRIOR_124 = {
    ".env.example": "c6d7caa03cf96a35bfa90c3cb9b995e39511d9822ce4c56d1f9a4b31666d6eff",
    "compose.yaml": "aad64c5f015172b9507a9ae80550da523b8cf0d3c16f2d6f45a416a9ae9d5f24",
    "compose.telegram.yaml": "0af3d467d16764b618d9c4c3407abafe3bd2f161d8d14c582d9ad128dcf30af1"
}
PRIOR_1241 = {
    ".env.example": "37bcd58b7cc8a50de3c3162aa0ed1d34e8216fd472b8f78ba082c5da9ef04700",
    "compose.yaml": "93929d7fe0bdf049cbe7c815a60c9a0a4a286298199cb117c4d2cda04f14494a",
    "compose.telegram.yaml": "3b51325bee800e017a197068f143753662a869cd88d14a904fa5401da94619c3"
}
PRIOR_1242 = {
    ".env.example": "5fd5c636cc90e02d64ce9a99099bb84057d085e60c5ddfbc3a8875a642662154",
    "compose.yaml": "f6445522ad211d62a3d8a1ed2a08227561811c668912daadc36e4e79e1909c97",
    "compose.telegram.yaml": "e518a7aa9feb34b50fc6e8b8adab1abe92d3b07663fb5bac41e4810d1c5667e7",
}
PRIOR_1243 = {
    ".env.example": "2e1fb6011c370408ce69f262102bf1b98db08c8062378ea150e55e7387b5723f",
    "compose.yaml": "a96eec09aa4ede5cda4dab401ee0dfe5ba30f93386c1271df7b65e87ec9cda3f",
    "compose.telegram.yaml": "7643c74eb50962674e761bd0a2436e7e92fda4fc38319acafb5affea15cb77fc"
}
PRIOR_1244 = {
    ".env.example": "c28af8626192d6f53d969fbd799fb80c40980c756930600d0b692c3f92dd3ab4",
    "compose.yaml": "d92b54c0cc5d8d5ec03b713444a8281d31c00bfe473b24938124ce9a792663cd",
    "compose.telegram.yaml": "1b1039e9a66dd2f5c23e6776e4ed22198df033220f472426d2c10ec766f7e007"
}
PRIOR_125 = {
    ".env.example": "e28612910599d64d9059572513323c19f76c217a17ba9aec081f2b999d0279b3",
    "compose.yaml": "854be0c4a5f04ef9f207ca3938c2509065c7bf2c97704b1543f5db7475f2508e",
    "compose.telegram.yaml": "edd24548b6095e6ce5c3b76dc1b2c4aceef03c84ad5841a0967b0652a3a3a878"
}
PRIOR_126 = {
    "compose.yaml": "e8b56748c4ec847429737bb7e622ca7b3ebe22384ebe264c5dc3255fc7772bf6",
    "compose.telegram.yaml": "7d0bf2eb806313689f5ee07b238a98d3364cb3c9702aa91ded1efb24b8412141",
    ".env.example": "d46ebf0d1f10dadee639dbd1f1a6062777d0feba0fbb8b5ccc80fffd2aef1a58"
}
PRIOR_138 = {
    ".env.example": "aa9250fb2541ef5057b0e3b0e32f3e87316ae03cc769158e1e659327c162c953",
    "compose.yaml": "21ae9136574e2171675359f403289ed28d74e85ab8bac1d647580c25ee074268",
    "compose.telegram.yaml": "0e7f09f011d525be555d25e7f602bce5f8367390bd51e0497934800a659f2901",
    "compose.iam.yaml": "e410eb8922903418232a6f695923a2340b55d2154baafdc0429e0754222ccb9b"
}
PRIOR_137 = {
    ".env.example": "db389902ad114d850aec3d666e30bd56e4c9bc87789a94a18b9ea21aa47807b1",
    "compose.yaml": "f7086fe9d369a5ce780e9d3461d89178d0d1abb5910e596a0bb7ad06e258d36b",
    "compose.telegram.yaml": "0436788d3aa75c6d3991cd84033ef9b9254a1c744b1254e4e8a9641787f8e792",
    "compose.iam.yaml": "7a558014d46099c99c946850c2555e1a68dd2e8fd0a10694431c0c67ffa21780",
}
PRIOR_136 = {
    ".env.example": "254cc20e844c50eed76fc38abc03c889d7d5fd18232cfd0d1064070f9610031a",
    "compose.yaml": "a5d6d3c6d065445575e47530a4ccdb59c4ed926f7237dda5da07e0e8c04a2a48",
    "compose.telegram.yaml": "3ef50c35892347d3df636ecbd7147c217de608b596793b0b48928835057264b7",
    "compose.iam.yaml": "d1caf57768fc68937855d154ccf487d20250266fdf676727fc197d467983ab90",
}
PRIOR_135 = {
    ".env.example": "44900190cc610a07dbcf7282b8ff7ab06b262acc5f6e451d242b8a31bad928f9",
    "compose.yaml": "96b376aa3f95a51bc39bf90fa38031df0018195a31bb7d71dd547ba16139c497",
    "compose.telegram.yaml": "57bd66a712cd5383f28480f45063a4b019d82a1b6c170aaec32b026e74ad7c16",
}
PRIOR_134 = {
    ".env.example": "77b69f61c226c9e01d6a12a822ed5e08fc9307d1e025bb0b358d50f9d43732a5",
    "compose.yaml": "b17e923793345aeba710a0f132df69ad26d24df930a8ddbbe09b47d8b624fe2d",
    "compose.telegram.yaml": "90583610419aeaac2f036a1052c886b80cf1e8623fb8ce33cc419c319fd72d1a",
}
PRIOR_133 = {
    ".env.example": "da6df8b23daa61a967aec9e4fba55f37d6615975ece7f4f0935ecf5cdb8b201e",
    "compose.yaml": "ded6060e0e2d088f98424f1e599af0e7f6ee72fb92b0b55b427a5d7cb444820e",
    "compose.telegram.yaml": "55d28be6071d124d3016f74af9ae41d2a2b176d292186e7b06330290c48edf39",
    "compose.iam.yaml": "b88f66d7a8553d0bfa25bcdc6c2d79cb30ddb98af497adeb3c37b3d767c375da",
}
PRIOR_131 = {
    ".env.example": "c28d19f7f5b7c1e2c3a626181d30c33447c83e97f07d0777f69ba60278ba6baa",
    "compose.yaml": "43798f0127425576478e67acba39ddda417c64744f10e0fb3bcaaefe260c9efe",
    "compose.telegram.yaml": "77bff2614068cc8f9dc14563a47b77b27644c394d5a40ca052962c4154d0391f",
}
PRIOR_130 = {
    ".env.example": "4b79c81916a961723073687da7aeac4db1a7b62ebe472fda460efbf0e0ef3761",
    "compose.yaml": "4126622e09a08d1f952a273b301ffc61187c3f06f4b324d6de3b3f08a74456b4",
    "compose.telegram.yaml": "2339adb394036cc9c08703406164a941619b673a94ad0aa59e4de03f57a39770",
}
PRIOR_129 = {
    ".env.example": "e03aea4b7e138affb73b6f05c3df78558a8d174234d9fbba94139d71cf974dfc",
    "compose.yaml": "af2324f70be7e436abd7c7f6bec53a7505ce0212f92616753f11c560fca59604",
    "compose.telegram.yaml": "dd3b563485136eea1e23954c4c88a0662c7dcc118482411e326b77f809be64ce",
    "compose.iam.yaml": "c120ea1644ba7ebb232b71ef2232aeda2ac8b41ffbf542ddcf89f685be3a4d35"
}
IAM_181_TEMPLATES = {
    ".env.example": "a19534f929ff4b225b6380185d184083f7eb1d1c9deb6bd69edcd0499132a8cd",
    "compose.iam.yaml": "f315ab008e8c59874fb1c75415ee481aee926c780c37a0e70c88a3dfe44f3da6",
}
TEMPLATES = ("compose.yaml", "compose.iam.yaml", "compose.runner.yaml", "compose.telegram.yaml", ".env.example")


class Stop(Exception):
    pass


class Busy(Stop):
    pass


def need(ok, message):
    if not ok:
        raise Stop(message)


def clean(text):
    return "".join(ch if ch.isprintable() else " " for ch in str(text))[:240]


def log(message):
    stamp = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
    line = f"{stamp} run={RUN} {clean(message)}"
    print(line, flush=True)
    if LOG:
        print(line, file=LOG, flush=True)
        os.fsync(LOG.fileno())


def confirm(message, expected):
    need(
        input(f"{message}\nВведите {expected} для продолжения → ").strip() == expected,
        "Операция остановлена пользователем.",
    )


def regular(path):
    need(
        not path.is_symlink() and (not path.exists() or path.is_file() and path.stat().st_nlink == 1),
        f"Ожидается обычный файл {path}",
    )


def directory(path, mode=0o700, owner=None):
    need(not path.is_symlink() and (not path.exists() or path.is_dir()), f"Проверьте каталог {path}")
    who = owner or OWNER
    if not path.exists():
        path.mkdir(mode=mode)
        os.chown(path, *who)
    need(path.stat().st_uid in (0, who[0]), f"Другой владелец {path}")
    if owner:
        os.chown(path, *owner)
    path.chmod(mode)


def atomic(path, content, mode=0o600):
    regular(path)
    data = content.encode() if isinstance(content, str) else content
    if path.exists() and path.read_bytes() == data:
        path.chmod(mode)
        return
    fd, tmp = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as out:
            out.write(data)
            out.flush()
            os.fchown(fd, *OWNER)
            os.fchmod(fd, mode)
            os.fsync(fd)
        os.replace(tmp, path)
        handle = os.open(path.parent, os.O_DIRECTORY)
        try:
            os.fsync(handle)
        finally:
            os.close(handle)
    finally:
        Path(tmp).unlink(missing_ok=True)


def save(**values):
    RECORD.update(values)
    atomic(LEDGER, json.dumps(RECORD, ensure_ascii=False, indent=2) + "\n")


def key(name, value=None, random=False):
    path = KEYS / name
    regular(path)
    current = path.read_text().strip() if path.exists() else ""
    if value is None and random and not current:
        need(not RECORD.get("db_started"), f"Восстановите исходный секрет {path} из копии.")
        value = secrets.token_hex(32)
    if value is not None:
        need(not current or current == value, f"Другой секрет в {path}. Сверьте установку.")
        current = value
    need("\n" not in current and "\r" not in current, f"Ожидается одна строка в {path}")
    if value is not None or path.exists():
        atomic(path, current + "\n" if current else "", 0o444)
    return current


def private_input(label):
    need(sys.stdin.isatty(), "Запустите установщик в интерактивном терминале.")
    value = getpass.getpass(label + " (ввод скрыт) → ").strip()
    need(value and "\n" not in value, "Требуется значение в одну строку.")
    return value


def docker(*args, data=None, output=None, timeout=300, diagnostic=False):
    proc = subprocess.run(
        ["docker", *args],
        cwd=ROOT,
        input=data,
        check=False,
        stdin=subprocess.DEVNULL if data is None else None,
        stdout=output or subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=timeout,
        env={k: v for k, v in os.environ.items() if k in ("PATH", "HOME", "LANG", "DOCKER_CONFIG", "TERM")},
    )
    if proc.returncode:
        text = (proc.stderr + (proc.stdout or b"")).decode(errors="replace")
        hints = [
            ("permission denied", "Проверьте права файлов, UID/GID, Docker и доступ к реестру."),
            ("denied", "Проверьте sudo docker login и права на образы skabrits."),
            ("manifest unknown", "Тег ещё не опубликован в Docker Hub."),
            ("address already in use", "Порт 8080 уже занят."),
            ("cannot assign requested address", "Проверьте адрес 192.168.253.73 на tun2."),
            ("no such file", "Отсутствует ожидаемый файл или путь монтирования."),
            ("unhealthy", "Проверьте состояние контейнеров через sudo docker compose ps -a."),
            ("no matching manifest", "Для архитектуры сервера требуется соответствующая сборка."),
            ("timeout", "Истекло время ожидания сети или запуска контейнера."),
        ]
        for pattern, hint in hints:
            if pattern in text.lower():
                log(hint)
                break
        if diagnostic:
            if "Другой экземпляр уже работает" in text:
                raise Busy("Блокировка IAM занята.")
            for line in text.splitlines()[-15:]:
                if line.startswith(("СТОП.", "PermissionError:")) or " ERROR " in line:
                    log(re.sub(r"[\w.+%-]+@[\w.-]+", "[email]", line))
        raise Stop(f"Docker {args[0]} завершился с кодом {proc.returncode}. Этап указан выше.")
    return proc.stdout or b""


def compose(*args, **kwargs):
    return docker("compose", "--env-file", ".env", *FLAGS, *args, **kwargs)


def job(*args, **kwargs):
    return compose(
        "run", "--rm", "--no-deps", "--pull", "never", "-T", *args, diagnostic=True, **kwargs
    ).decode()


def up(*services):
    log("Запуск " + ", ".join(services))
    compose(
        "up",
        "-d",
        "--no-deps",
        "--wait",
        "--wait-timeout",
        "240",
        "--no-build",
        "--pull",
        "never",
        *services,
        timeout=350,
    )


def inspect(name):
    return json.loads(docker("inspect", "--type", "container", name))[0]


def containers(all_containers=True):
    args = ["ps", "--format", "{{.Names}}"]
    if all_containers:
        args.append("-a")
    return set(docker(*args).decode().splitlines())


def state_checks():
    need(
        STATE.is_dir() and STATE.resolve() == STATE and stat.S_IMODE(STATE.stat().st_mode) == 0o700,
        f"Проверьте каталог {STATE} и его режим 700.",
    )
    owner = STATE.stat()
    for name in ("operation.lock", "audit.log"):
        path = STATE / name
        regular(path)
        if path.exists():
            need(
                path.stat().st_uid == owner.st_uid and path.stat().st_mode & stat.S_IWUSR,
                f"Проверьте право владельца UID {owner.st_uid} на запись в {path}",
            )
    for name in ("credentials.json", "mapping.json", "oauth-install.json"):
        path = STATE / name
        regular(path)
        need(
            path.is_file()
            and path.stat().st_uid == owner.st_uid
            and stat.S_IMODE(path.stat().st_mode) == 0o600,
            f"Проверьте {path} и права владельца {owner.st_uid}, режим 600.",
        )
    need(json.loads((STATE / "mapping.json").read_bytes())["org"] == ORG, "Проверьте организацию TeXgroup.")
    creds = json.loads((STATE / "credentials.json").read_bytes())
    need(
        all(creds.get(k) for k in ("authentik_token", "vw_client_id", "vw_client_secret")),
        "Проверьте учётные данные прежнего IAM и Personal API Key Vaultwarden.",
    )
    return creds["authentik_token"]


def request(host, path, label, *, port=None, token=None, body=None, timeout=20):
    headers = {"Host": host, "Accept": "application/json", "Cache-Control": "no-cache"}
    if port:
        client = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
        headers["X-Forwarded-Proto"] = "https"
    else:
        client = http.client.HTTPSConnection(host, timeout=timeout)
    if token:
        need(port == 9000 and path.startswith("/api/v3/"), "Проверьте адрес API Authentik.")
        headers["Authorization"] = "Bearer " + token
    payload = None
    if body is not None:
        headers["Content-Type"] = "application/json"
        payload = json.dumps(body).encode()
    try:
        with closing(client):
            client.request("GET" if payload is None else "POST", path, payload, headers)
            reply = client.getresponse()
            raw = reply.read(16 * 1024 * 1024)
            if not 200 <= reply.status < 300:
                hint = (
                    " Используйте --ask-token для отдельного API-токена администратора."
                    if port == 9000 and reply.status in (401, 403)
                    else ""
                )
                raise Stop(f"{label} HTTP {reply.status}." + hint)
            return json.loads(raw) if raw else None
    except (OSError, http.client.HTTPException, ValueError) as exc:
        raise Stop(f"{label} {type(exc).__name__}. Проверьте сеть, сертификат и адрес.") from None


def public(base, path, port=None):
    return request(urlsplit(base).netloc, path, base + path, port=port)


def routes():
    log("Проверка HTTPS, адресов и сети Authentik/Vaultwarden")
    active = containers(False)
    need(
        {"vaultwarden", "authentik-server", "authentik-postgres"} <= active,
        "Проверьте работающий стек ~/vault.",
    )
    vault = inspect("vaultwarden")
    server = inspect("authentik-server")
    networks = set(vault["NetworkSettings"]["Networks"]) & set(server["NetworkSettings"]["Networks"])
    network = (
        "vault_proxy" if "vault_proxy" in networks else next(iter(networks)) if len(networks) == 1 else None
    )
    need(network and re.fullmatch(r"[\w.-]+", network), "Проверьте общую сеть vaultwarden и authentik-server.")
    env = dict(row.split("=", 1) for row in vault["Config"]["Env"] if "=" in row)
    need(
        env.get("DOMAIN") == VW and env.get("SSO_AUTHORITY") == AUTH + "/application/o/vaultwarden/",
        "Проверьте завершение переноса доменов Vaultwarden и Authentik.",
    )
    for k in ("INVITATIONS_ALLOWED", "ORG_GROUPS_ENABLED", "SSO_ENABLED"):
        need(env.get(k, "").lower() == "true", f"Проверьте {k} в Vaultwarden.")
    cfg = public(VW, "/api/config")["environment"]
    need(
        (cfg.get("vault") or cfg["api"].removesuffix("/api")).rstrip("/") == VW, "Другой DOMAIN в Vaultwarden."
    )
    discovery("vaultwarden")
    return network


def discovery(slug):
    path = f"/application/o/{slug}/"
    need(
        public(AUTH, path + ".well-known/openid-configuration")["issuer"] == AUTH + path,
        f"Проверьте issuer {slug}.",
    )
    jwks = path + "jwks/"

    def signing(port):
        return {
            (row.get("n"), row.get("e"))
            for row in public(AUTH, jwks, port)["keys"]
            if row.get("n") and row.get("kty") == "RSA" and row.get("use", "sig") == "sig"
        }

    keys = signing(None)
    need(keys and keys == signing(9000), f"Разные ключи RSA у внешнего и локального Authentik для {slug}.")


def snapshot(folder, container, user, name, filename):
    log(f"pg_dump и проверка {filename}")
    with (folder / filename).open("xb") as f:
        docker("exec", container, "pg_dump", "-U", user, "-d", name, "-Fc", output=f, timeout=600)
        f.flush()
        os.fsync(f.fileno())
    with (folder / filename).open("rb") as f:
        proc = subprocess.run(
            ["docker", "exec", "-i", container, "pg_restore", "--list"],
            stdin=f,
            capture_output=True,
            check=False,
            timeout=120,
        )
    need(proc.returncode == 0 and proc.stdout, f"Ошибка проверки {filename}.")


def backup_vault(folder, plan):
    log("Копия SQLite и проверка access_all по UUID групп")
    need(DB.is_file() and DB.resolve() == DB, "Проверьте vw-data/db.sqlite3.")
    with (
        closing(sqlite3.connect(DB.as_uri() + "?mode=ro", uri=True, timeout=12)) as db,
        closing(sqlite3.connect(folder / "db.sqlite3")) as dest,
    ):
        db.backup(dest)
        need(dest.execute("PRAGMA quick_check").fetchall() == [("ok",)], "Копия Vaultwarden повреждена.")
        flags = dict(dest.execute("SELECT uuid,access_all FROM groups WHERE organizations_uuid=?", (ORG,)))
        need(
            set(flags) == set(plan["vault"]) and all(x == 0 for x in flags.values()),
            "Группы расходятся с планом или есть access_all. Сверьте права.",
        )


class Authentik:
    def __init__(self, token):
        self.token = token

    def call(self, path, data=None):
        if data is not None:
            log("POST Authentik " + path)
        return request(
            urlsplit(AUTH).netloc,
            "/api/v3/" + path,
            "Authentik " + path,
            port=9000,
            token=self.token,
            body=data,
        )

    def rows(self, path):
        separator = "&" if "?" in path else "?"
        result = []
        for page in range(1, 501):
            reply = self.call(f"{path}{separator}page_size=100&page={page}")
            result.extend(reply["results"])
            meta = reply["pagination"]
            if not meta["next"]:
                need(len(result) == meta["count"], "Изменился список Authentik. Повторите запуск.")
                return result
        raise Stop("Неполный ответ Authentik.")

    def ensure(self, tag, path, data, field="name"):
        # Record intent before POST. After an interrupted reply, find the single
        # created object by its exact name and verify its fields before reuse.
        expected = data[field]
        row = one(self.rows(path), field, expected, optional=True)
        ids = RECORD.setdefault("objects", {})
        if row is None:
            need(not ids.get(tag), f"Утеряна связь Authentik {tag}. Проверьте журнал.")
            ids[tag] = None
            save()
            row = self.call(path, data)
        else:
            need(
                tag in ids and ids[tag] in (None, row["pk"]),
                f"Имя {expected} уже занято в Authentik. Объект не принадлежит этой установке.",
            )
        need(row[field] == expected, f"Проверьте поле {field} у {tag}.")
        ids[tag] = row["pk"]
        save()
        return row

    def check(self):
        me = self.call("core/users/me/")["user"]
        need(me["is_superuser"], "Для создания OIDC и отдельного API-токена Reader запустите с --ask-token.")
        scopes = self.rows("propertymappings/provider/scope/")
        self.scopes = []
        for name in ("openid", "profile", "email"):
            found = [
                r
                for r in scopes
                if r["scope_name"] == name
                and r.get("managed")
                in (
                    f"goauthentik.io/providers/oauth2/scope-{name}",
                    f"authentik.io/providers/oauth2/scope-{name}",
                )
            ]
            need(len(found) == 1, f"Проверьте стандартный Scope Mapping {name}.")
            self.scopes.append(found[0]["pk"])
        self.authorization = self.call("flows/instances/default-provider-authorization-implicit-consent/")["pk"]
        self.invalidation = self.call("flows/instances/default-provider-invalidation-flow/")["pk"]
        vault = self.call("core/applications/vaultwarden/")
        provider = self.call(f"providers/oauth2/{vault['provider']}/")
        keys = self.rows("crypto/certificatekeypairs/")
        matching = [
            k
            for k in keys
            if k["pk"] == provider["signing_key"]
            and k.get("private_key_available")
            and str(k.get("key_type")).lower() == "rsa"
        ]
        need(len(matching) == 1, "Проверьте ключ подписи RSA существующего провайдера Vaultwarden.")
        self.signing = matching[0]["pk"]
        ids = RECORD.get("objects", {})
        for item in self.rows("providers/oauth2/"):
            if item.get("client_id") == "texgroup" or item["name"] == "TeXgroup Portal":
                need(
                    "oidc" in ids and ids["oidc"] in (None, item["pk"]),
                    "Уже есть клиент texgroup. Проверьте его владельца.",
                )
        for item in self.rows("core/applications/"):
            if item["slug"] == "texgroup":
                need(
                    "application" in ids and ids["application"] in (None, item["pk"]),
                    "Уже существует приложение с таким slug.",
                )
        log("OK Authentik, штатные scopes, RSA, два потока провайдера")

    def provision(self):
        path = "propertymappings/provider/scope/"
        expression = 'return {"ak_pk": str(request.user.pk), "portal_groups": []}'
        mapping = self.ensure(
            "mapping",
            path,
            {"name": "TeXgroup Portal Identity", "scope_name": "portal_groups", "expression": expression},
        )
        need(
            mapping["expression"].strip() == expression and mapping["scope_name"] == "portal_groups",
            "Проверьте scope portal_groups.",
        )
        scopes = self.scopes + [mapping["pk"]]
        secret = key("oidc_client_secret", random=True)
        data = {
            "name": "TeXgroup Portal",
            "client_id": "texgroup",
            "client_type": "confidential",
            "client_secret": secret,
            "authorization_flow": self.authorization,
            "invalidation_flow": self.invalidation,
            "issuer_mode": "per_provider",
            "sub_mode": "hashed_user_id",
            "grant_types": ["authorization_code"],
            "include_claims_in_id_token": True,
            "property_mappings": scopes,
            "signing_key": self.signing,
            "redirect_uris": [{"matching_mode": "strict", "url": PUBLIC + "/auth/callback"}],
        }
        client = self.ensure("oidc", "providers/oauth2/", data, field="client_id")
        for k in (
            "name",
            "client_type",
            "issuer_mode",
            "sub_mode",
            "signing_key",
            "include_claims_in_id_token",
            "authorization_flow",
            "invalidation_flow",
        ):
            need(client[k] == data[k], "Изменился OIDC provider, поле " + k)
        need(
            set(client["property_mappings"]) == set(scopes)
            and client["grant_types"] == ["authorization_code"]
            and not client.get("encryption_key"),
            "Проверьте scopes и типы доступа OIDC.",
        )
        redirects = client["redirect_uris"]
        need(
            len(redirects) == 1
            and redirects[0]["url"] == PUBLIC + "/auth/callback"
            and redirects[0]["matching_mode"] == "strict"
            and redirects[0].get("redirect_uri_type", "authorization") == "authorization",
            "Другой callback у OIDC.",
        )
        application = self.ensure(
            "application",
            "core/applications/",
            {
                "name": "TeXgroup Portal",
                "slug": "texgroup",
                "provider": client["pk"],
                "meta_launch_url": PUBLIC + "/",
            },
            "slug",
        )
        need(application["provider"] == client["pk"], "У приложения другой провайдер.")
        role = self.ensure("role", "rbac/roles/", {"name": "TeXgroup Portal Reader"})
        role_id = role["pk"]

        def grants():
            rows = self.rows("rbac/permissions/assigned_by_roles/?model=authentik_core.user")
            return one(rows, "role_pk", role_id, optional=True)

        perms = grants()
        if not perms:
            self.call(
                f"rbac/permissions/assigned_by_roles/{role_id}/assign/",
                {"permissions": ["authentik_core.view_user"]},
            )
            perms = grants()
        need(
            perms
            and not perms["object_permissions"]
            and {(p["app_label"], p["codename"]) for p in perms["model_permissions"]}
            == {("authentik_core", "view_user")},
            "Проверьте права TeXgroup Portal Reader. Ожидается только authentik_core.view_user.",
        )
        reader = self.ensure(
            "reader",
            "core/users/",
            {
                "username": READER,
                "name": "TeXgroup Membership Reader",
                "type": "service_account",
                "path": "goauthentik.io/service-accounts",
                "is_active": True,
                "roles": [role_id],
                "groups": [],
            },
            "username",
        )
        need(
            reader["is_active"]
            and not reader["is_superuser"]
            and reader["type"] == "service_account"
            and not reader["groups"]
            and reader["roles"] == [role_id],
            "Проверьте принадлежность и права Reader.",
        )
        name = "texgroup-portal-reader"
        token = self.ensure(
            "reader_token",
            "core/tokens/",
            {
                "identifier": name,
                "user": reader["pk"],
                "intent": "api",
                "expiring": False,
                "description": "TeXgroup Portal Reader",
            },
            "identifier",
        )
        need(
            token["intent"] == "api" and token["user"] == reader["pk"] and token["expiring"] is False,
            "Другие параметры API-токена Reader.",
        )
        if not key("authentik_api_token"):
            key("authentik_api_token", self.call(f"core/tokens/{name}/view_key/")["key"])
        identity = Authentik(key("authentik_api_token")).call("core/users/me/")["user"]
        need(identity["pk"] == reader["pk"] and not identity["is_superuser"], "Другой владелец токена Reader.")
        discovery("texgroup")
        log("OK клиент texgroup, отдельный API-токен чтения, discovery и открытые ключи")


def one(rows, field, value, optional=False):
    found = [r for r in rows if r[field] == value]
    need(len(found) == 1 or optional and not found, f"Ожидался один объект {field}={value}.")
    return found[0] if found else None


CHATS = {
    "queue": "Заявки",
    "finance": "Финансы",
    "sound": "Звук",
    "light": "Свет",
    "cameras": "Камеры",
    "stream": "Трансляции",
    "general": "Вопросы главе",
}
CHAT_RIGHTS = {
    "manage_topics": "управление темами",
    "delete_messages": "удаление сообщений",
    "invite_users": "приглашение участников",
    "restrict_members": "блокировка участников",
}
UPDATES = ["message", "callback_query", "chat_join_request", "chat_member", "my_chat_member"]
COMMANDS = {
    "start": "Открыть портал",
    "join": "Получить доступные чаты",
    "queue": "Моя очередь заявок",
    "request": "Создать заявку",
    "requests": "Заявки",
    "catalog": "Оборудование",
    "book": "Бронирования",
    "issue": "Выдачи",
    "return": "Возвраты",
    "calendar": "Календарь",
    "tasks": "Задачи",
    "purchase": "Закупки",
    "compensation": "Компенсации",
    "docs": "Документы",
    "messages": "Переписка",
}


class ChatInputError(Stop):
    """The operator can fix the selected chat without restarting setup."""


def telegram_chat_id(text):
    # A private message link contains an MTProto channel ID, not a Bot API ID.
    link = re.fullmatch(
        r"(?:https?://)?t\.me/c/([1-9][0-9]{0,11})(?:/[0-9]+){0,2}/?(?:\?[^\s]*)?", text
    )
    if link and int(link[1]) <= 997_852_516_352:
        return -(1_000_000_000_000 + int(link[1]))
    if re.fullmatch(r"-[1-9][0-9]{0,12}", text):
        cid = int(text)
        if cid >= -1_997_852_516_352 and cid != -1_000_000_000_000:
            return cid
    raise ChatInputError("Скопируйте ссылку на сообщение внутри группы (t.me/c/…) или укажите её ID из Bot API.")


class Telegram:
    def __init__(self, token, proxy):
        need(re.fullmatch(r"[0-9]+:[A-Za-z0-9_-]{20,}", token), "Проверьте формат токена BotFather.")
        self.token = token
        self.proxy = proxy
        log(
            "Проверка прямого подключения к Telegram" if proxy == "direct" else "Проверка Telegram через прокси"
        )
        self.bot = self.call("getMe")
        self.name = self.bot["username"]
        need(self.bot["is_bot"] and re.fullmatch(r"[A-Za-z0-9_]+", self.name), "Проверьте имя бота.")
        need(RECORD.get("bot_id", self.bot["id"]) == self.bot["id"], "Обнаружен другой бот.")
        need(
            not self.call("getWebhookInfo")["url"],
            "У этого бота уже есть webhook. Нужен отдельный бот TeXgroup.",
        )
        log("Проверен Telegram @" + self.name)

    def call(self, method, *, optional=False, **args):
        # Use exactly the same HTTPS client as the running service. Secrets go through stdin only.
        log("Telegram " + method)
        payload = {"token": self.token, "proxy": self.proxy, "method": method, "args": args}
        raw = docker(
            "run",
            "--rm",
            "--pull",
            "never",
            "--read-only",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges",
            "--add-host",
            "host.docker.internal:host-gateway",
            "-i",
            PORTAL,
            "python",
            "-B",
            "-m",
            "portal.telegram_api",
            data=json.dumps(payload).encode(),
            timeout=60,
        )
        result = json.loads(raw)
        if result.get("ok"):
            return result["result"]
        code = result.get("status")
        if optional and code in (400, 404):
            return None
        if code == 401:
            raise Stop("Telegram HTTP 401. Проверьте токен BotFather.")
        if code == 409:
            raise Stop("Telegram HTTP 409. Проверьте webhook и другие процессы getUpdates.")
        if method in ("getChat", "getChatMember") and code in (400, 403, 404):
            raise ChatInputError(
                f"Telegram {method} HTTP {code}. Проверьте, что @{self.name} добавлен в группу. "
                "После включения тем скопируйте ссылку на новое сообщение."
            )
        if code:
            raise Stop(f"Telegram {method} HTTP {code}. Проверьте настройки бота и чата.")
        raise Stop(
            f"Telegram {method} · {result.get('error', 'сеть')}. Проверьте адрес, авторизацию и доступ к прокси из Docker."
        )

    def discover_chats(self):
        # No offset: only the portal's poller should acknowledge updates.
        self.known = {}
        self.upgrades = {}
        for update in self.call("getUpdates", limit=100, timeout=0, allowed_updates=UPDATES):
            obj = update.get("message") or update.get("my_chat_member") or {}
            chat = obj.get("chat", {})
            if chat.get("type") not in ("group", "supergroup"):
                continue
            self.known[chat["id"]] = chat["title"]
            if chat["type"] == "supergroup" and "migrate_from_chat_id" in obj:
                self.upgrades[obj["migrate_from_chat_id"]] = chat["id"]
            elif chat["type"] == "group" and "migrate_to_chat_id" in obj:
                self.upgrades[chat["id"]] = obj["migrate_to_chat_id"]

    def match_chat(self, wanted):
        matches = {
            self.upgrades.get(cid, cid)
            for cid, title in self.known.items()
            if title.strip().casefold() == wanted.casefold()
        }
        return matches.pop() if len(matches) == 1 else None

    def check_chat(self, cid):
        details = self.call("getChat", chat_id=cid)
        need(details["id"] == cid, "Telegram вернул другой ID чата. Сверьте группу.")
        if details["type"] == "group":
            raise ChatInputError(
                f"«{clean(details['title'])}» ({cid}) — обычная группа. Владелец может включить «Темы» "
                "в настройках группы. При переходе в супергруппу Telegram выдаёт новый ID. "
                "Скопируйте ссылку на новое сообщение."
            )
        if details["type"] != "supergroup" or details.get("username") or details.get("active_usernames"):
            raise ChatInputError("Для этого направления выберите закрытую супергруппу.")
        if not details.get("is_forum"):
            raise ChatInputError(f"Включите «Темы» в настройках группы «{clean(details['title'])}».")
        status = self.call("getChatMember", chat_id=cid, user_id=self.bot["id"])
        # Telegram deep links use the same rights as getChatMember without the can_ prefix.
        missing = [label for key, label in CHAT_RIGHTS.items() if not status.get("can_" + key)]
        if status["status"] != "administrator":
            missing = ["роль администратора", *CHAT_RIGHTS.values()]
        if missing:
            log(f"@{self.name} в «{clean(details['title'])}» ({cid}) · статус {clean(status['status'])}")
            print("Откройте ссылку в Telegram, выберите эту группу и подтвердите права бота.")
            print(f"https://t.me/{self.name}?startgroup&admin={'+'.join(CHAT_RIGHTS)}")
            raise ChatInputError("Требуется " + ", ".join(missing) + ".")
        return clean(details["title"])

    def choose_chat(self, wanted, used, adding):
        candidate = self.match_chat(wanted)
        previous = None
        while True:
            try:
                if candidate is None:
                    text = input(wanted + " · ссылка на сообщение t.me/c/… или ID Bot API → ").strip()
                    if text:
                        candidate = telegram_chat_id(text)
                    else:
                        if not adding:
                            self.discover_chats()
                        candidate = previous or self.match_chat(wanted)
                        if candidate is None:
                            raise ChatInputError("Укажите ссылку на сообщение из нужной группы.")
                # Only a Telegram migration event can link a basic group to its successor.
                candidate = self.upgrades.get(candidate, candidate)
                if candidate in used:
                    raise ChatInputError("Эта группа уже выбрана для другого направления.")
                return candidate, self.check_chat(candidate)
            except ChatInputError as exc:
                log(f"{wanted} · {exc}")
                if candidate is not None:
                    previous = candidate
                candidate = None
                print("Вставьте новую ссылку или нажмите Enter для повторной проверки. Ctrl+C — выйти.")

    def chats(self, adding=False):
        selected = dict(RECORD.get("chats", {}))
        chosen = set(selected)
        if adding or not RECORD.get("bot_id"):
            print("Бот поддерживает личные сообщения и темы без общих групп.")
            names = list(CHATS)
            for num, name in enumerate(names, 1):
                print(f"  {num}. {CHATS[name]}" + (" ✓" if name in selected else ""))
            choices = input("Какие общие группы подключить? Номера через пробел, Enter — пропустить → ")
            for code in choices.replace(",", " ").split():
                need(code.isdigit() and 1 <= int(code) <= len(names), "Укажите номера из списка.")
                chosen.add(names[int(code) - 1])
        need(
            not chosen or self.bot.get("can_join_groups", True),
            "Разрешите добавление бота в группы в BotFather.",
        )
        if adding:
            # The already running poller owns getUpdates.
            self.known, self.upgrades = {}, {}
        else:
            self.discover_chats()
        for name, title in CHATS.items():
            if name not in chosen:
                continue
            wanted = "TeXgroup " + title
            if name in selected:
                # An installed route may already have permanent topic IDs.
                cid = selected.pop(name)
                need(cid not in selected.values(), "У двух направлений совпадает ID группы.")
                actual = self.check_chat(cid)
            else:
                cid, actual = self.choose_chat(wanted, selected.values(), adding)
            print(f"  {title} → {actual} ({cid})")
            selected[name] = cid
        self.ids = selected

    def topics(self):
        key("bot_token", self.token)
        key("telegram_proxy", self.proxy)
        save(bot_id=self.bot["id"], chats=self.ids)
        threads = RECORD.setdefault("topics", {})
        for name in ("queue", "finance"):
            if name not in self.ids:
                continue
            if name not in threads:
                threads[name] = None
                save()
                topic = self.call("createForumTopic", chat_id=self.ids[name], name=CHATS[name])
                threads[name] = int(topic["message_thread_id"])
                save()
            elif not threads[name]:
                reply = input(
                    f"Первый вызов createForumTopic мог пройти. Введите номер созданной темы {CHATS[name]} или + для создания → "
                ).strip()
                if reply == "+":
                    threads[name] = int(
                        self.call("createForumTopic", chat_id=self.ids[name], name=CHATS[name])[
                            "message_thread_id"
                        ]
                    )
                else:
                    need(reply.isdigit() and int(reply) > 0, "Проверьте номер темы.")
                    threads[name] = int(reply)
                save()
        return {
            "queue_chat": self.ids.get("queue", 0),
            "queue_thread": threads.get("queue", 0),
            "finance_chat": self.ids.get("finance", 0),
            "finance_thread": threads.get("finance", 0),
            "routes": {k: v for k, v in self.ids.items() if k not in threads},
        }

    def private_topics(self):
        if not self.bot.get("has_topics_enabled"):
            self.call(
                "setMySettings", optional=True, has_topics_enabled=True, allows_users_to_create_topics=False
            )
            self.bot = self.call("getMe")
        if self.bot.get("has_topics_enabled"):
            log("OK личные темы по мероприятиям")
            return "1"
        log("Темы в личном чате недоступны. Бот будет доставлять сообщения в обычном личном чате.")
        return "0"

    def publish(self):
        menu = {"type": "web_app", "text": "Портал", "web_app": {"url": PUBLIC + "/"}}
        self.call("setChatMenuButton", menu_button=menu)
        self.call(
            "setMyCommands",
            commands=[{"command": k, "description": v} for k, v in COMMANDS.items()],
            scope={"type": "all_private_chats"},
        )
        need(
            not self.call("getWebhookInfo")["url"], "У бота внезапно появился webhook. Проверьте его настройки."
        )
        need(
            self.call("getChatMenuButton").get("web_app", {}).get("url") == PUBLIC + "/",
            "Проверьте кнопку Telegram Mini App.",
        )
        up("telegram")
        log("OK Telegram getUpdates, меню Mini App и команды")


def proxy_input():
    value = private_input(
        "Прокси Telegram, например socks5://user:pass@host:1080 или http://host:3128. Прямой выход — direct"
    )
    if value != "direct":
        try:
            parsed = urlsplit(value)
            valid = parsed.scheme in ("http", "https", "socks5", "socks5h") and parsed.hostname and parsed.port
        except ValueError:
            valid = False
        need(valid, "Укажите URL с типом прокси и портом. Для прямого доступа введите direct.")
    return value


def configured_bot():
    token = key("bot_token") or private_input("Token отдельного бота от @BotFather")
    return Telegram(token, key("telegram_proxy") or proxy_input())


def telegram_settings(action):
    need(RECORD.get("bot_id"), "Сначала подключите бота в мастере установки.")
    env = RECORD.get("installed_env")
    if env:
        stack_files(env)
        current = parse_env((ROOT / ".env").read_text())
        # Preserve the optional service overlays installed by texgroup-connect.
        compose_files = current.get("COMPOSE_FILE", "").split(":")
        extra = {"compose.assistant.yaml", "compose.apps.yaml", "compose.agent.yaml",
                 "compose.texgroup-gpu.yaml", "compose.qwen4b.yaml", "compose.qr-print.yaml",
                 "compose.qwen-local.yaml", "compose.search.yaml", "compose.research.yaml"}
        base_files = ":".join(f for f in compose_files if f not in extra)
        upgraded = (RECORD.get("complete") and base_files == env.get("COMPOSE_FILE")
                    and current == {**env, "PORTAL_IMAGE": PORTAL, "COMPOSE_FILE": current["COMPOSE_FILE"]})
        if upgraded:
            env = current
            stack_files(env)
        need(current == env or upgraded, "Сверьте параметры .env с установкой.")
    services = ["web", "worker", "telegram"]
    if action == "proxy":
        value = proxy_input()
        Telegram(key("bot_token"), value)
        atomic(KEYS / "telegram_proxy", value + "\n", 0o444)
        if not RECORD.get("complete"):
            running = compose("ps", "--status", "running", "--services").decode().splitlines() if env else []
            services = [name for name in services if name in running]
    else:
        need(RECORD.get("complete"), "Сначала завершите установку.")
        bot = configured_bot()
        bot.chats(adding=True)
        confirm("Подключить перечисленные группы? IAM контролирует членство в них.", "texgroup")
        path = CONFIG / "portal.yaml"
        regular(path)
        data = path.read_bytes()
        settings = bot.topics()
        new_data = portal_python(
            """
import json, os, sys, yaml
sys.path.insert(0, os.getcwd())
from portal.config import Config
text, chats = json.load(sys.stdin)
cfg = yaml.safe_load(text)
cfg["telegram"] = chats
Config.model_validate(cfg)
print(yaml.safe_dump(cfg,allow_unicode=True,sort_keys=False))
""",
            json.dumps([data.decode(), settings]).encode(),
        )
        if new_data != data:
            atomic(RUNTIME / ("portal-before-chats-" + RUN + ".yaml"), data)
            atomic(path, new_data, 0o644)
    # Bind mounts keep the previous inode after an atomic replacement.
    if services:
        compose(
            "up",
            "-d",
            "--force-recreate",
            "--no-deps",
            "--no-build",
            "--pull",
            "never",
            "--wait",
            "--wait-timeout",
            "180",
            *services,
            timeout=240,
        )
    if RECORD.get("complete"):
        ready()
    else:
        log("Прокси проверен и сохранён. Для продолжения запустите установщик без аргументов.")


def portal_python(code, data=b""):
    return docker(
        "run",
        "--rm",
        "--pull",
        "never",
        "--network",
        "none",
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges",
        "--read-only",
        "-i",
        PORTAL,
        "python",
        "-IB",
        "-c",
        code,
        data=data,
    )


def load_templates(runner):
    for kind, image in IMAGES.items():
        if not runner and kind in ("ADAPTER_IMAGE", "RUNNER_IMAGE"):
            continue
        log("Загрузка " + image)
        docker("pull", image, timeout=900)
        need(json.loads(docker("image", "inspect", image))[0]["Id"], "Проверьте образ " + image)
    log("Извлечение конфигурации из образа портала")
    pack = json.loads(
        portal_python("""
import json
from pathlib import Path
files=['.env.example','compose.yaml','compose.iam.yaml','compose.runner.yaml','compose.telegram.yaml']
data={p:(Path('/app/install')/p).read_text() for p in files}
data['config/portal.yaml']=Path('/app/config/portal.yaml').read_text()
print(json.dumps(data))
""")
    )
    for name in TEMPLATES:
        path = ROOT / name
        regular(path)
        if path.exists():
            current = path.read_text()
            if current == pack[name]:
                continue
            # Recent Compose templates differ only in the pinned portal image.
            if any(current == pack[name].replace(PORTAL, "skabrits/texgroup-portal:" + version)
                   for version in ("1.39.0", "1.40.0", "1.40.1", "1.40.2", "1.40.3", "1.41.0", "1.41.1", "1.41.2", "1.41.3")):
                continue
            previous = hashlib.sha256(current.encode()).hexdigest()
            if previous in (IAM_181_TEMPLATES.get(name), PRIOR_129.get(name), PRIOR_130.get(name),
                            PRIOR_131.get(name), PRIOR_133.get(name), PRIOR_134.get(name), PRIOR_135.get(name),
                            PRIOR_136.get(name), PRIOR_137.get(name), PRIOR_138.get(name)):
                continue
            need(
                previous in (PREVIOUS.get(name), PRIOR_171.get(name), PRIOR_172.get(name), PRIOR_180.get(name), PRIOR_110.get(name), PRIOR_111.get(name), PRIOR_112.get(name), PRIOR_113.get(name), PRIOR_114.get(name), PRIOR_115.get(name), PRIOR_116.get(name), PRIOR_117.get(name), PRIOR_118.get(name), PRIOR_1181.get(name), PRIOR_119.get(name), PRIOR_120.get(name), PRIOR_1201.get(name), PRIOR_121.get(name), PRIOR_122.get(name), PRIOR_124.get(name), PRIOR_1241.get(name), PRIOR_1242.get(name), PRIOR_1243.get(name), PRIOR_1244.get(name), PRIOR_125.get(name), PRIOR_126.get(name)),
                f"Файл {path} изменён вручную. Сверьте с шаблоном {VERSION} и сохраните свою версию отдельно.",
            )
    return pack


def parse_env(text):
    result = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        k, eq, v = line.partition("=")
        need(
            eq and k not in result and re.fullmatch("[A-Z][A-Z_0-9]*", k),
            "Проверьте формат .env и повторяющиеся имена переменных.",
        )
        result[k] = v.strip().strip("'\"")
    return result


def stack_files(env):
    FLAGS.clear()
    for f in env["COMPOSE_FILE"].split(":"):
        need(
            f in (*TEMPLATES[:-1], "compose.integrations.yaml", "compose.apps.yaml", "compose.assistant.yaml",
                  "compose.agent.yaml", "compose.texgroup-gpu.yaml", "compose.qwen-local.yaml",
                  "compose.qwen4b.yaml", "compose.qr-print.yaml", "compose.search.yaml", "compose.research.yaml"),
            "Проверьте список файлов Compose.",
        )
        FLAGS.extend(["-f", f])


def env_text(values):
    for k, v in values.items():
        need(not re.search(r"[\s$'\"#]", v), f"Проверьте значение {k}.")
    return "".join(k + "=" + v + "\n" for k, v in values.items())


def config_for(pack, network, runner):
    values = parse_env(pack[".env.example"])
    need(all(values[k] == v for k, v in IMAGES.items()), "Версии образов расходятся с установщиком.")
    path = ROOT / ".env"
    regular(path)
    current = parse_env(path.read_text()) if path.exists() else {}
    if not RECORD.get("installed_env") and current != RECORD.get("next_env"):
        for k, v in current.items():
            default = values.get(k, "")
            if k in ("IAM_UID_GID", "IAM_ADMIN_UUID", "VAULT_NETWORK"):
                continue
            need(
                k in values
                and v
                in (
                    default,
                    default.replace("texgroup", "techgroup"),
                    default.replace(VERSION, "1.7.0"),
                    default.replace(VERSION, "1.7.1"),
                    default.replace(VERSION, "1.7.2"),
                    default.replace(VERSION, "1.8.0"),
                    default.replace(VERSION, "1.9.0"),
                    default.replace(VERSION, "1.9.1"),
                    default.replace(VERSION, "1.9.2"),
                    default.replace(VERSION, "1.10.0"),
                    default.replace(VERSION, "1.11.0"),
                    default.replace(VERSION, "1.12.0"),
                    default.replace(VERSION, "1.13.0"),
                    default.replace(VERSION, "1.14.0"),
                    default.replace(VERSION, "1.15.0"),
                    default.replace(VERSION, "1.16.0"),
                    default.replace(VERSION, "1.17.0"),
                    default.replace(VERSION, "1.18.0"),
                    default.replace(VERSION, "1.18.1"),
                    default.replace(VERSION, "1.19.0"),
                    default.replace(VERSION, "1.20.0"),
                    default.replace(VERSION, "1.20.1"),
                    default.replace(VERSION, "1.21.0"),
                    default.replace(VERSION, "1.22.0"),
                    default.replace(VERSION, "1.23.0"),
                    default.replace(VERSION, "1.24.0"),
                    default.replace(VERSION, "1.24.1"),
                    default.replace(VERSION, "1.24.2"),
                    default.replace(VERSION, "1.24.4"),
                    default.replace(VERSION, "1.25.0"),
                    default.replace(VERSION, "1.26.0"),
                    default.replace(VERSION, "1.27.0"),
                    default.replace(VERSION, "1.28.0"),
                    default.replace(VERSION, "1.29.0"),
                    default.replace(VERSION, "1.30.0"),
                    default.replace(VERSION, "1.31.0"),
                    default.replace(VERSION, "1.32.0"),
                    default.replace(VERSION, "1.32.1"),
                    default.replace(VERSION, "1.33.0"),
                    default.replace(VERSION, "1.34.0"),
                    default.replace(VERSION, "1.35.0"),
                    default.replace(VERSION, "1.36.0"),
                    default.replace(VERSION, "1.37.0"),
                    default.replace(VERSION, "1.38.0"),
                    default.replace(VERSION, "1.39.0"),
                    default.replace(VERSION, "1.40.0"),
                    default.replace(VERSION, "1.40.1"),
                    default.replace(VERSION, "1.40.2"),
                    default.replace(VERSION, "1.40.3"),
                    default.replace(VERSION, "1.41.0"),
                    default.replace(VERSION, "1.41.1"),
                    default.replace(VERSION, "1.41.2"),
                    default.replace(VERSION, "1.41.3"),
                    default.replace("texgroup-iam:1.8.7", "texgroup-iam:1.8.6"),
                    default.replace("texgroup-iam:1.8.7", "texgroup-iam:1.8.5"),
                    default.replace("texgroup-iam:1.8.7", "texgroup-iam:1.8.4"),
                    default.replace("texgroup-iam:1.8.7", "texgroup-iam:1.8.3"),
                    default.replace("texgroup-iam:1.8.7", "texgroup-iam:1.8.2"),
                    default.replace("texgroup-iam:1.8.7", "texgroup-iam:1.8.1"),
                    default.replace("texgroup-iam:1.8.7", "texgroup-iam:1.8.0"),
                    default.replace("texgroup-iam:1.8.7", "texgroup-iam:1.7.2"),
                    default.replace("texgroup-iam:1.8.7", "texgroup-iam:1.7.1"),
                    default.replace("texgroup-iam:1.8.7", "texgroup-iam:1.7.0"),
                    default.replace(VERSION, "1.24.3"),
                    default.replace("runner:1.9.1", "runner:1.9.0"),
                    default.replace("runner:1.9.1", "runner:1.8.0"),
                    default.replace("runner:1.9.1", "runner:1.7.2"),
                    default.replace("runner:1.9.1", "runner:1.7.1"),
                    default.replace("runner:1.9.1", "runner:1.7.0"),
                    default.replace("1.7.2", "1.7.0"),
                    default.replace("1.7.2", "1.7.1"),
                    ISSUER.replace("/texgroup/", "/techgroup/") if k == "OIDC_ISSUER" else default,
                ),
                f"В .env изменено поле {k}. Сохраните свою конфигурацию отдельно перед первой установкой.",
            )
    else:
        need(
            current == RECORD.get("installed_env") or current == RECORD.get("next_env"),
            "После запуска изменился .env. Сверьте его с runtime/installation.json перед возобновлением.",
        )
    owner = STATE.stat()
    values.update(
        IAM_UID_GID=f"{owner.st_uid}:{owner.st_gid}",
        VAULT_NETWORK=network,
        COMPOSE_FILE="compose.yaml:compose.iam.yaml",
        IAM_ADMIN_UUID=current.get("IAM_ADMIN_UUID", ""),
    )
    if runner:
        sock = Path("/var/run/docker.sock")
        need(
            sock.is_socket() and sock.stat().st_mode & stat.S_IWGRP,
            "Runner требует локальный Docker Engine с доступным сокетом /var/run/docker.sock.",
        )
        security = json.loads(docker("info", "--format", "{{json .SecurityOptions}}"))
        need(
            not any("rootless" in row or "userns" in row for row in security),
            "Сопоставление UID Docker требует ручной настройки runner. Доступен --without-runner.",
        )
        values.update(RUNNER_ENABLED="1", DOCKER_GID=str(sock.stat().st_gid))
        values["COMPOSE_FILE"] += ":compose.runner.yaml"
    return values


def write_env(values):
    stack_files(values)
    text = env_text(values)
    save(next_env=dict(values))
    atomic(ROOT / ".env", text)
    save(installed_env=dict(values), next_env=None)


def setup_runner(cfg):
    # The web UID can post jobs only in in/. The Docker broker never imports submitted code.
    directory(SPOOL, 0o751, (0, 0))
    directory(SPOOL / "io", 0o700, (10002, 10001))
    queue = SPOOL / "runner"
    directory(queue, 0o751, (0, 0))
    slot = queue / "texgroup"
    for path, mode in [(slot, 0o2750), (slot / "in", 0o2770), (slot / "out", 0o2750)]:
        directory(path, mode, (10002, 10001))
    directory(CONFIG / "runner", 0o750, (0, 10001))
    path = CONFIG / "runner/texgroup.json"
    regular(path)
    if not path.exists():
        atomic(path, '{\n  "slot": "texgroup",\n  "routes": []\n}\n', 0o640)
        os.chown(path, 0, 10001)
    if "texgroup" not in cfg["runner_slots"]:
        cfg["runner_slots"].append("texgroup")
    sources = cfg["sources"]
    entry = sources.setdefault(
        "texgroup",
        {
            "title": "TeXgroup · импорт Python",
            "adapter": "python",
            "slot": "texgroup",
            "entities": [
                "equipment",
                "calendar",
                "room",
                "stock",
                "event",
                "task",
                "request",
                "purchase",
                "document",
                "message",
            ],
            "interval_minutes": 0,
            "visibility": "team",
        },
    )
    need(
        entry.get("slot") == "texgroup" and entry["adapter"] == "python",
        "В YAML занят ключ источника texgroup.",
    )


def endpoint(label):
    url = input(label + " (HTTPS, Enter — пропустить) → ").strip().rstrip("/")
    if url:
        parts = urlsplit(url)
        need(
            parts.scheme == "https"
            and parts.hostname
            and not (parts.username or parts.password or parts.query or parts.fragment)
            and not any(c.isspace() for c in url),
            "Ожидается HTTPS URL без параметров и пароля.",
        )
    return url


def integrations(cfg, env):
    if "extras" not in RECORD:
        ready = input("Есть отдельный календарь, Nextcloud или Mattermost? [д/Н] ").strip().lower() in (
            "д",
            "да",
            "y",
            "yes",
        )
        extra = {"enabled": ready, "env": {}, "files": []}
        if ready:

            def credential(name, label):
                if not key(name):
                    key(name, private_input(label))
                extra["files"].append(name)
                extra["env"][name.upper() + "_FILE"] = "/run/secrets/" + name

            url = endpoint("URL календаря ICS/CalDAV")
            if url:
                adapter = input("Тип календаря [ics/caldav] → ").strip().lower() or "ics"
                need(adapter in ("ics", "caldav"), "Тип календаря — ics или caldav.")
                spec = {
                    "adapter": adapter,
                    "url": url + ("/" if adapter == "caldav" else ""),
                    "title": "TeXgroup · календарь",
                    "entities": ["calendar"],
                    "visibility": "team",
                    "interval_minutes": 30,
                }
                user = input("Логин календаря (Enter для общедоступного) → ").strip()
                if user:
                    credential("texgroup_calendar", "Пароль приложения календаря")
                    spec.update(username=user, secret_ref="TEXGROUP_CALENDAR")
                if adapter == "caldav":
                    spec["writeback_calendar"] = input(
                        "Разрешить явную публикацию в календарь? [д/Н] "
                    ).lower() in ("д", "да", "y")
                extra["calendar"] = spec
            url = endpoint("URL выделенной папки WebDAV в Nextcloud")
            if url:
                user = input("Пользователь WebDAV → ").strip()
                need(user, "Укажите пользователя WebDAV.")
                credential("webdav_password", "Пароль приложения Nextcloud")
                extra["env"].update(FILES_BACKEND="webdav", WEBDAV_URL=url, WEBDAV_USER=user)
            url = endpoint("URL Mattermost")
            if url:
                channels = {}
                for d in cfg["directions"]:
                    channel = input(f"ID закрытого канала {d} (Enter — пропустить) → ").strip()
                    if channel:
                        need(re.fullmatch("[a-z0-9]{26}", channel), "Проверьте ID канала.")
                        channels[d] = {"url": url, "channel": channel, "secret_ref": "TEXGROUP_MATTERMOST"}
                if channels:
                    credential("texgroup_mattermost", "Токен бота Mattermost")
                    extra["channels"] = channels
        save(extras=extra)
    extra = RECORD["extras"]
    if extra.get("calendar"):
        cfg["sources"]["texgroup-calendar"] = extra["calendar"]
    if extra.get("channels"):
        cfg["mattermost"].update(extra["channels"])
    filename = RUNTIME / "integrations.env"
    regular(filename)
    text = env_text(extra["env"])
    need(
        not filename.exists() or not filename.read_text().strip() or filename.read_text() == text,
        "В runtime/integrations.env есть пользовательские параметры. Сверьте их с выбранными интеграциями.",
    )
    atomic(filename, text)
    files = extra["files"]
    if files:
        env["COMPOSE_FILE"] += ":compose.integrations.yaml"
        overlay = {
            "services": {s: {"secrets": files} for s in ("web", "migrate", "worker")},
            "secrets": {f: {"file": "./secrets/" + f} for f in files},
        }
        atomic(ROOT / "compose.integrations.yaml", json.dumps(overlay, indent=2) + "\n")


def configure(pack, env, bot):
    path = CONFIG / "portal.yaml"
    regular(path)
    text = path.read_text() if path.exists() else pack["config/portal.yaml"]
    cfg = json.loads(
        portal_python("import json,sys,yaml; print(json.dumps(yaml.safe_load(sys.stdin)))", text.encode())
    )
    if bot:
        cfg["telegram"] = bot.topics()
        env.update(TELEGRAM_ENABLED="1", BOT_NAME=bot.name, TELEGRAM_PRIVATE_TOPICS=bot.private_topics())
        env["COMPOSE_FILE"] += ":compose.telegram.yaml"
    else:
        need(not RECORD.get("bot_id"), "Для продолжения установки нужен ранее подключённый бот.")
        key("bot_token", "")
    if env["RUNNER_ENABLED"] == "1":
        setup_runner(cfg)
    integrations(cfg, env)
    data = portal_python(
        "import json,sys,yaml; print(yaml.safe_dump(json.load(sys.stdin),allow_unicode=True,sort_keys=False))",
        json.dumps(cfg).encode(),
    )
    atomic(path, data, 0o644)
    for f in TEMPLATES:
        atomic(ROOT / f, pack[f], 0o644)
    for name in ("postgres_admin_password", "portal_db_password", "app_secret", "telegram_webhook_secret"):
        need(len(key(name, random=True)) >= 32, "Восстановите исходное значение " + name)
    write_env(env)
    log("Проверка Compose, файловых прав и зависимостей")
    compose("config", "--quiet")
    doc = json.loads(compose("config", "--format", "json"))
    need(
        doc["name"] == "texgroup"
        and all("build" not in s and s["image"] in IMAGES.values() for s in doc["services"].values()),
        "В Compose присутствуют другие образы.",
    )
    for name in doc["services"].keys() - {"runner"}:
        need("docker.sock" not in str(doc["services"][name]), "Лишний доступ к Docker.")
    job("migrate", "python", "-m", "portal.cli", "check")
    job("iam", "--help")
    if bot:
        log("Проверка Bot API из сети Compose")
        job("telegram", "python", "-m", "portal.telegram_poll", "--check")
    if "runner" in doc["services"]:
        job(
            "runner",
            "--slot",
            "texgroup",
            "--spool",
            "/spool",
            "--policy",
            "/etc/texgroup/adapters/texgroup.json",
            "--check",
        )
    save(db_started=True)
    up("db")
    log("Миграции PostgreSQL портала")
    job("migrate")


def read_plan(token):
    need(re.fullmatch("[0-9a-f]{16}", token), "Нет корректного PLAN.")
    path = STATE / f"portal-plan-{token}.json"
    regular(path)
    need(path.is_file(), "Отсутствует план. Проверьте каталог vw-iam-state.")
    plan = json.loads(path.read_bytes())
    need(plan["mapping"]["org"] == ORG, "Проверьте организацию в плане.")
    return plan


def preview(env):
    log("Сверка групп, приглашений и ACL. Ожидается блокировка прежнего IAM.")
    for attempt in range(6):
        try:
            output = job("iam", "plan", timeout=480)
            break
        except Busy:
            if attempt == 5:
                raise Stop("Прежний обработчик занят. Повторите после его цикла.")
            time.sleep(5)
    line = next((row for row in output.splitlines() if "PREVIEW " in row), "")
    match = re.search(r"PLAN=([0-9a-f]{16})\b", line)
    need(match, "Нет PREVIEW в ответе IAM.")
    for row in output.splitlines():
        if any(item in row for item in ("GROUP id=", "PENDING member=", "PREVIEW ")):
            log(row)
    token = match[1]
    plan = read_plan(token)
    accounts = [(k, p) for k, p in plan["observed"]["people"].items() if p["active"] and p["uuid"]]
    need(accounts, "В плане нет активных участников.")
    for i, (k, p) in enumerate(accounts, 1):
        print(f"  {i}. {clean(p['name'])}  {clean(plan['desired']['people'][k]['email'])}  {p['uuid']}")
    choice = input("Номер вашей учётной записи для управления IAM → ").strip()
    need(choice.isdigit() and 1 <= int(choice) <= len(accounts), "Нужен номер из списка.")
    person = accounts[int(choice) - 1][1]
    admin = str(UUID(person["uuid"]))
    if env.get("IAM_ADMIN_UUID") and env["IAM_ADMIN_UUID"] != admin:
        confirm("Вы выбрали другую учётную запись. Заменить администратора в .env до импорта?", admin)
    env["IAM_ADMIN_UUID"] = admin
    write_env(env)
    save(plan=token, admin=admin, pk=int(person["pk"]))
    return plan


def check_web(env):
    log("Проверка OIDC и чтения пользователя из контейнера портала")
    job("migrate", "python", "-m", "portal.iam_check", RECORD["admin"], str(RECORD["pk"]))
    services = ["web", "worker"]
    if env["RUNNER_ENABLED"] == "1":
        services.append("runner")
    up(*services)
    if "runner" in services:
        log("Проверка изоляции и обмена файлами. Два задания runner без записи в каталог.")
        compose(
            "exec",
            "-T",
            "worker",
            "python",
            "-m",
            "runner.smoke",
            "--slot",
            "texgroup",
            timeout=205,
            diagnostic=True,
        )
        log("OK runner")
    need(public(PUBLIC, "/healthz").get("status") == "ok", "Проверьте доступ к порталу.")
    info = public(PUBLIC, "/api/v1/public")
    need(not info["demo"] and info["bot_name"] == env["BOT_NAME"], "Публичный адрес ведёт на другую установку.")
    schema = public(PUBLIC, "/api/v1/openapi.json")
    need(schema["info"]["version"] == VERSION, "Версия сайта отличается от образа.")
    log("OK публичный HTTPS, версия портала, БД и доступ к каталогу")


def old_worker():
    if OLD not in containers():
        return None
    item = inspect(OLD)
    need(
        any(m.get("Source") == str(STATE) for m in item["Mounts"])
        and (item["Config"].get("Labels") or {}).get("org.texgroup.vw-iam.autosync", ORG) == ORG,
        "Старый контейнер использует другой каталог или организацию.",
    )
    return item


def stop_old():
    old = old_worker()
    if old:
        name = old["Id"]
        if not RECORD.get("old"):
            policy = old["HostConfig"]["RestartPolicy"]
            restart = policy["Name"] or "no"
            if restart == "on-failure" and policy.get("MaximumRetryCount"):
                restart += ":" + str(policy["MaximumRetryCount"])
            save(old={"id": name, "running": old["State"]["Running"], "restart": restart})
        need(RECORD["old"]["id"] == name, "Изменился контейнер прежней синхронизации.")
        docker("update", "--restart=no", name)
        if old["State"]["Running"]:
            log("Остановка прежнего vw-iam-autosync")
            docker("stop", "--time", "300", name, timeout=345)
    need(OLD not in containers(False), "Прежняя синхронизация ещё работает.")


def restore_old():
    old = RECORD.get("old")
    if not old or (STATE / "portal-mapping.json").exists() or RECORD.get("enabled"):
        return
    # A detached 'compose run' can finish after its CLI was interrupted.
    with (STATE / "operation.lock").open("rb") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        need(
            not any(name.startswith("texgroup-iam-") for name in containers(False)),
            "Ещё работает контейнер IAM. Проверьте sudo docker ps и повторите запуск после его завершения.",
        )
        if (STATE / "portal-mapping.json").exists():
            return
        item = old_worker()
        need(item and item["Id"] == old["id"], "Старый контейнер был заменён. Проверьте вручную.")
        docker("update", "--restart=" + old["restart"], old["id"])
    if old["running"] and not item["State"]["Running"]:
        docker("start", old["id"])
    save(old=None)
    log("До импорта восстановлено исходное состояние прежней синхронизации.")


def handoff(plan, folder):
    token = RECORD["plan"]
    if not (STATE / "portal-mapping.json").exists():
        print(f"\nОткройте {PUBLIC} в приватном окне, войдите выбранным пользователем.")
        print("До импорта Центр доступа предложит активацию. Проверьте вход и состав плана.")
        print("После подтверждения прежняя синхронизация остановится. IAM получит управление группами,")
        print("приглашениями, правами коллекций и общей политикой входа Google и Mail.ru.")
        confirm("Подтвердите переключение идентификатором PLAN.", token)
        log("Проверка веб-входа выбранного администратора")
        compose(
            "exec",
            "-T",
            "web",
            "python",
            "-c",
            """
import os, sys
from portal.db import transaction, epoch
from portal.identity import issuer
with transaction(False) as db:
    session=db.one('''SELECT p.id FROM principals p JOIN sessions s ON s.principal=p.id
        WHERE p.issuer=? AND p.iam_uuid=? AND s.channel='web' AND s.expires>? LIMIT 1''',
        (issuer(), os.environ['IAM_ADMIN_UUID'], epoch()))
    if not session:
        sys.exit("СТОП. Войдите в портал выбранным администратором и повторите запуск.")
""",
            diagnostic=True,
        )
        save(approved=token)
    else:
        need(RECORD.get("approved") == token, "Найдена другая регистрация IAM.")
    try:
        stop_old()
        if not (STATE / "portal-mapping.json").exists():
            db_id = compose("ps", "-q", "db").decode().strip()
            need(db_id, "Проверьте БД портала.")
            snapshot(folder, db_id, "postgres", "texgroup", "texgroup.dump")
            backup_vault(folder, plan)
            with (STATE / "operation.lock").open("rb") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                shutil.copytree(STATE, folder / "vw-iam-state", symlinks=True)
                save(cutover_backup=str(folder))
        log("Повторная проверка плана и импорт в БД портала")
        job("iam", "enable", token, timeout=480)
        need((STATE / "portal-mapping.json").is_file(), "Не найдено подтверждение импорта.")
        save(enabled=True)
    except BaseException:
        restore_old()
        raise
    log("Первая сверка с записью изменений в Authentik/Vaultwarden")
    result = job("iam", "sync", timeout=700)
    line = next((s for s in result.splitlines() if "OK sync revision=" in s), "")
    need(line, "Первая сверка не подтверждена.")
    log(line)
    need(OLD not in containers(False), "Прежний обработчик появился повторно. Проверьте автозапуск.")
    up("iam")
    save(online=True)


def ready():
    log("Проверка запущенных сервисов")
    need(OLD not in containers(False), "Работает прежний обработчик. Проверьте автостарт.")
    expected = {"db", "web", "worker", "iam"}
    if RECORD["runner"]:
        expected.add("runner")
    if RECORD.get("bot_id"):
        expected.add("telegram")
    missing = expected - set(compose("ps", "--status", "running", "--services").decode().splitlines())
    need(not missing, "Проверьте остановленные сервисы " + ", ".join(sorted(missing)))
    compose("exec", "-T", "iam", "python", "-IB", "/app/iam/agent.py", "health")
    if RECORD.get("bot_id"):
        compose("exec", "-T", "telegram", "python", "-m", "portal.telegram_poll", "--health")
    need(public(PUBLIC, "/healthz")["status"] == "ok", "Ошибка публичного /healthz.")
    log("OK " + PUBLIC + "/#/iam")


def installation(args):
    version = docker("compose", "version", "--short").decode().strip()
    numbers = re.search(r"(\d+)\.(\d+)", version)
    need(numbers and (int(numbers[1]), int(numbers[2])) >= (2, 24), "Требуется Docker Compose v2.24+.")
    if args.action in ("chats", "proxy"):
        telegram_settings(args.action)
        return
    if args.action in ("status", "pause", "resume") or RECORD.get("complete"):
        need(RECORD.get("installed_env"), "Сначала выполните установку.")
        stack_files(RECORD["installed_env"])
        if args.action == "pause":
            compose("stop", "-t", "300", "iam", timeout=350)
            log("Обработчик IAM остановлен.")
            return
        if args.action == "resume":
            need(
                RECORD.get("enabled") and OLD not in containers(False),
                "Сверьте состояние старого и нового IAM.",
            )
            up("iam")
        print(compose("ps", "-a").decode())
        ready()
        return
    if not RECORD.get("version"):
        volumes = set(docker("volume", "ls", "--format", "{{.Name}}").decode().splitlines())
        need(
            not volumes.intersection({"texgroup_pg", "texgroup_files", "techgroup_pg", "techgroup_files"}),
            "Обнаружены существующие тома портала. Для них требуется обновление с прежними реквизитами.",
        )
        need(
            not (STATE / "portal-mapping.json").exists(),
            "Имеется активированный IAM. Проверьте путь установки.",
        )
        save(version=VERSION, runner=not args.without_runner)
    need(RECORD["version"] == VERSION, "Для возобновления используйте прежнюю версию установщика.")
    auth_key = state_checks()
    network = routes()
    if RECORD.get("old") and not (STATE / "portal-mapping.json").exists():
        restore_old()
    if RECORD.get("online"):
        stack_files(RECORD["installed_env"])
        if RECORD.get("bot_id"):
            configured_bot().publish()
        ready()
        save(complete=True)
        return
    if "texgroup-iam-1" in containers(False):
        need(
            RECORD.get("enabled") and OLD not in containers(False),
            "Контейнер IAM уже запущен. Выполните status.",
        )
        stack_files(RECORD["installed_env"])
        if RECORD.get("bot_id"):
            configured_bot().publish()
        ready()
        save(online=True, complete=True)
        return
    runner = RECORD["runner"]
    pack = load_templates(runner)
    env = config_for(pack, network, runner)
    auth = Authentik(private_input("API Token администратора Authentik") if args.ask_token else auth_key)
    try:
        auth.check()
    except Stop as exc:
        if args.ask_token or "--ask-token" not in str(exc):
            raise
        print("У прежней учётки ограниченные права. Однократный ключ нужен для настройки только портала.")
        auth = Authentik(private_input("API Token администратора Authentik"))
        auth.check()
    bot = None
    if not args.without_bot:
        bot = configured_bot()
        bot.chats()
    print(
        "\nПроект texgroup, отдельные БД и тома, OIDC /application/o/texgroup/, Reader с правом чтения всех пользователей."
    )
    if runner:
        print(
            "Доверенный диспетчер runner получит доступ к Docker Engine на хосте. Загружаемые адаптеры запускаются отдельно."
        )
    if bot and bot.ids:
        print(
            "Выбранные Telegram-группы будут управляться правами IAM. Бот сможет исключать участников без доступа."
        )
    if not RECORD.get("approved"):
        confirm(
            "Создать резервные копии и подготовить сервисы? Переключение IAM подтверждается отдельно.",
            "texgroup",
        )
    folder = RUNTIME / ("before-" + RUN)
    directory(folder)
    log("Резервные копии " + str(folder))
    for name in (
        ".env",
        ".env.example",
        "compose.yaml",
        "compose.iam.yaml",
        "compose.runner.yaml",
        "compose.telegram.yaml",
        "config/portal.yaml",
    ):
        path = ROOT / name
        regular(path)
        if path.is_file():
            shutil.copyfile(path, folder / path.name)
    if KEYS.exists():
        shutil.copytree(KEYS, folder / "secrets", symlinks=True)
    snapshot(folder, "authentik-postgres", "authentik", "authentik", "authentik.dump")
    auth.provision()
    configure(pack, env, bot)
    if (STATE / "portal-mapping.json").exists():
        need(
            RECORD.get("approved") and env["IAM_ADMIN_UUID"] == RECORD.get("admin"),
            "Проверьте подтверждённую установку IAM.",
        )
        plan = read_plan(RECORD["plan"])
    else:
        plan = preview(env)
    check_web(env)
    handoff(plan, folder)
    if bot:
        bot.publish()
    ready()
    save(complete=True)
    log("Секреты портала и настройки установки храните вместе с резервными копиями.")


def main():
    global OWNER, LOG
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "action",
        nargs="?",
        choices=["install", "status", "pause", "resume", "chats", "proxy"],
        default="install",
    )
    parser.add_argument(
        "--ask-token", action="store_true", help="Однократный API Token администратора Authentik"
    )
    parser.add_argument("--without-runner", action="store_true", help="Установить портал без диспетчера Python")
    parser.add_argument("--without-bot", action="store_true", help="Установить портал без Telegram")
    args = parser.parse_args()
    os.umask(0o077)
    need(
        os.geteuid() == 0 and sys.version_info >= (3, 10), "Запустите sudo python3 -I с Python 3.10 или новее."
    )
    need(shutil.which("docker"), "Установите Docker с Compose.")
    user = pwd.getpwnam("texgroup")
    OWNER = (user.pw_uid, user.pw_gid)
    need(BASE.is_dir() and BASE.resolve() == BASE, "Проверьте /home/texgroup.")
    for path in (ROOT, RUNTIME, KEYS, CONFIG):
        directory(path)
    for path in (LEDGER, RUNTIME / "install.lock", RUNTIME / "install.log"):
        regular(path)
    with (RUNTIME / "install.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        LOG = (RUNTIME / "install.log").open("a", encoding="utf-8")
        log("START TeXgroup " + VERSION + " " + args.action)
        if LEDGER.is_file():
            RECORD.update(json.loads(LEDGER.read_bytes()))
        installation(args)


if __name__ == "__main__":
    try:
        main()
    except (Exception, KeyboardInterrupt) as exc:  # noqa: BLE001 - never print raw API responses or secrets
        if isinstance(exc, Stop):
            message = str(exc)
        elif isinstance(exc, (KeyboardInterrupt, EOFError)):
            message = "Прервано. Повторный запуск продолжит с сохранённого состояния."
        elif isinstance(exc, BlockingIOError):
            message = "Занята блокировка. Завершите текущую операцию."
        elif isinstance(exc, subprocess.TimeoutExpired):
            message = "Превышено время ожидания Docker. Проверьте состояние контейнеров перед повтором."
        elif isinstance(exc, OSError):
            message = f"{type(exc).__name__} errno={exc.errno} {exc.filename or ''}"
        else:
            message = type(exc).__name__ + " при разборе конфигурации или ответа. Проверьте последний этап."
        log("СТОП. " + message)
        if (STATE / "portal-mapping.json").exists():
            log("Импорт в процессе или завершён. Оставьте прежний autosync остановленным.")
        sys.exit(1)
