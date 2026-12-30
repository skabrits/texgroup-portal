"""Paginate the reconstructed document outside the database transaction."""
import os
from pathlib import Path
import signal
import subprocess
import tempfile
import threading

from lxml import etree
from PIL import Image

from . import word_forms
from .db import Problem, require

# One short-lived Writer per web worker. No shared profiles or document cache.
_SLOT = threading.BoundedSemaphore(1)
MAX_PAGES = 40


def run(folder, *command, timeout=12):
    env = {"PATH":os.environ.get("PATH", os.defpath), "LANG":"C.UTF-8",
           "HOME":str(folder), "TMPDIR":str(folder), "SAL_USE_VCLPLUGIN":"svp"}
    with subprocess.Popen(command, cwd=folder, env=env, start_new_session=True,
                          stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL) as process:
        try:
            status = process.wait(timeout)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            raise Problem(503, "Истекло время построения страниц. Откройте текст или повторите позже.") from None
        require(status == 0, "Не удалось отобразить страницы Word. Доступен текст документа.", 503)


def positions(folder):
    """Only locate the synthetic pen icon. A signer's PNG never goes to Writer."""
    run(folder, "pdftohtml", "-xml", "-zoom", "2", "-f", "1", "-l", str(MAX_PAGES), "proof.pdf", "map.xml")
    pages = etree.parse(str(folder / "map.xml"), etree.XMLParser(resolve_entities=False, no_network=True))
    locations = {}
    for page in pages.iter("page"):
        w, h = float(page.get("width")), float(page.get("height"))
        found = []
        for img in page.iter("image"):
            path = folder / Path(img.get("src")).name
            if not path.is_file():
                continue
            with Image.open(path) as picture:
                if abs(picture.width - 3 * picture.height) > 4:
                    continue
                pixels = picture.convert("RGB").resize((300, 100))
                # Allow for JPEG rounding in the PDF intermediate.
                if any(min(pixels.getpixel(pt)) < 235 for pt in ((30,20), (250,50), (150,86))):
                    continue
                if any(sum(abs(a-b) for a,b in zip(pixels.getpixel(pt), (83,122,115))) > 48
                       for pt in ((150,40), (160,32), (166,25))):
                    continue
            found.append([float(img.get(key))/scale for key, scale in
                          (("left",w), ("top",h), ("width",w), ("height",h))])
        locations[int(page.get("number"))] = found
    return locations


def paginate(path, local_signature):
    run(path, "soffice", "-env:UserInstallation=" + (path/"profile").as_uri(),
        "--headless", "--norestore", "--nofirststartwizard", "--convert-to", "pdf:writer_pdf_Export",
        "--outdir", str(path), "proof.docx", timeout=30)
    require((path/"proof.pdf").is_file(), "Writer не смог открыть документ. Доступен текст.", 503)
    run(path, "pdftoppm", "-scale-to", "1700", "-f", "1", "-l", str(MAX_PAGES+1),
        "-jpeg", "-jpegopt", "quality=92", "proof.pdf", "page", timeout=24)
    files = sorted(path.glob("page-*.jpg"), key=lambda p: int(p.stem.split("-")[-1]))
    require(files, "Нет страниц для просмотра", 503)
    require(len(files) <= MAX_PAGES and sum(p.stat().st_size for p in files) <= 16_000_000,
            "Для просмотра доступно до 40 страниц и 16 МБ изображений. Откройте текст документа.")
    slots = positions(path) if local_signature else {}
    return [{"image":word_forms.encoded(file.read_bytes()), "signatures":slots.get(index, [])}
            for index, file in enumerate(files, 1)]


def pages(source, data, fields, *, participant=None, signature=False):
    require(_SLOT.acquire(timeout=6), "Предпросмотр занят. Повторите через несколько секунд.", 503)
    try:
        raw, report = word_forms.render(source, data, participant=participant, export="preview", proof=fields)
        with tempfile.TemporaryDirectory(prefix="word-") as tmp:
            folder = Path(tmp).resolve()
            (folder/"proof.docx").write_bytes(raw)
            return {"pages":paginate(folder, signature), **report}
    except (OSError, ValueError, etree.XMLSyntaxError):
        raise Problem(503, "Не удалось построить страницы. Проверьте установку LibreOffice и Poppler.") from None
    finally:
        _SLOT.release()
