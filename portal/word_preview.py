"""Paginate the reconstructed document outside the database transaction."""
import os
from pathlib import Path
import signal
import subprocess
import tempfile
import threading
from zipfile import ZIP_DEFLATED, ZipFile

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
    run(folder, "pdftohtml", "-xml", "-zoom", "8", "-f", "1", "-l", str(MAX_PAGES), "proof.pdf", "map.xml")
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
                # Poppler extracts the RGB layer separately from the alpha mask.
                # Match the pen itself, independent of the background.
                background = pixels.getpixel((35, 30))
                if max(background) - min(background) > 16:
                    continue
                if any(sum(abs(a-b) for a,b in zip(pixels.getpixel(pt), (83,122,115))) > 48
                       for pt in ((150,40), (160,32), (166,25))):
                    continue
            found.append([float(img.get(key))/scale for key, scale in
                          (("left",w), ("top",h), ("width",w), ("height",h))])
        locations[int(page.get("number"))] = found
    return locations


def paginate(path, local_slots):
    # Render both copies in the same Writer process. Only the marker copy is
    # used for coordinates. The browser gets the original cell fill and borders.
    documents = ["proof.docx"]
    if local_slots:
        blank = word_forms.signature_png()
        with ZipFile(path/"proof.docx") as source, ZipFile(path/"clean.docx", "w", ZIP_DEFLATED) as clean:
            for name in source.namelist():
                clean.writestr(name, blank if name in local_slots else source.read(name))
        documents.append("clean.docx")
    run(path, "soffice", "-env:UserInstallation=" + (path/"profile").as_uri(),
        "--headless", "--norestore", "--nofirststartwizard", "--convert-to", "pdf:writer_pdf_Export",
        "--outdir", str(path), *documents, timeout=30)
    require(all((path/name).with_suffix(".pdf").is_file() for name in documents),
            "Writer не смог открыть документ. Доступен текст.", 503)
    pdf = "clean.pdf" if local_slots else "proof.pdf"
    run(path, "pdftoppm", "-scale-to", "1700", "-f", "1", "-l", str(MAX_PAGES+1),
        "-jpeg", "-jpegopt", "quality=92", pdf, "page", timeout=24)
    files = sorted(path.glob("page-*.jpg"), key=lambda p: int(p.stem.split("-")[-1]))
    require(files, "Нет страниц для просмотра", 503)
    require(len(files) <= MAX_PAGES and sum(p.stat().st_size for p in files) <= 16_000_000,
            "Для просмотра доступно до 40 страниц и 16 МБ изображений. Откройте текст документа.")
    slots = positions(path) if local_slots else {}
    if local_slots:
        require(len(slots) == len(files) and sum(map(len, slots.values())) == len(local_slots),
                "Не удалось определить место подписи. Проверьте текст документа.", 503)
    return [{"image":word_forms.encoded(file.read_bytes()), "signatures":slots.get(index, [])}
            for index, file in enumerate(files, 1)]


def pages(source, data, fields, *, participant=None, signature=False):
    require(_SLOT.acquire(timeout=6), "Предпросмотр занят. Повторите через несколько секунд.", 503)
    try:
        raw, report = word_forms.render(source, data, participant=participant, export="preview", proof=fields)
        slots = set(report.pop("images"))
        with tempfile.TemporaryDirectory(prefix="word-") as tmp:
            folder = Path(tmp).resolve()
            (folder/"proof.docx").write_bytes(raw)
            return {"pages":paginate(folder, slots if signature else set()), **report}
    except (OSError, ValueError, etree.XMLSyntaxError):
        raise Problem(503, "Не удалось построить страницы. Проверьте установку LibreOffice и Poppler.") from None
    finally:
        _SLOT.release()
