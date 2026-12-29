"""Exact previews of Office files, and document covers."""
import os
import re
import threading
import time
import zipfile

from config import DATA_DIR, OFFICE_EXT, PREVIEW_DIR, SHARE_PREFIX, SHEET_EXT, file_type
from state import jobs_lock, log, pdfium_lock, preview_jobs
from reading import preview_path, soffice_convert
from library import preview_key, safe_path


def cleanup_previews(con):
    """Delete previews of files that were changed or removed."""
    if not os.path.isdir(PREVIEW_DIR):
        return
    valid = {preview_key(p, m, s) for p, m, s in con.execute("SELECT path, mtime, size FROM files")}
    for name in os.listdir(PREVIEW_DIR):
        key = name.split(".")[0]   # <key>.pdf (preview) or <key>.ocr.json (OCR text)
        if re.fullmatch(r"[0-9a-f]{40}", key) and key not in valid and key not in preview_jobs:
            try:
                os.remove(os.path.join(PREVIEW_DIR, name))
            except OSError:
                pass


def make_preview(rel, full, key):
    try:
        started = time.time()
        target = "pdf"
        ext = file_type(full)
        if ext in SHEET_EXT:  # each sheet on one page, like on screen
            target = 'pdf:calc_pdf_Export:{"SinglePageSheets":{"type":"boolean","value":"true"}}'
        elif ext in (".pptx", ".ppt"):  # keep hidden slides, so page N is PowerPoint's slide N
            target = 'pdf:impress_pdf_Export:{"ExportHiddenSlides":{"type":"boolean","value":"true"}}'
        soffice_convert(full, target, ".pdf", preview_path(key))
        log.info("preview ready: %s (%.0fs)", rel, time.time() - started)
        with jobs_lock:
            preview_jobs.pop(key, None)
    except Exception as e:
        with jobs_lock:
            preview_jobs[key] = str(e) or type(e).__name__
        log.warning("could not make a preview of %s: %s", rel, preview_jobs[key])


def preview_state(rel, full):
    """('ready', url) | ('working', None) | ('failed', message). Starts a conversion if needed."""
    st = os.stat(full)
    key = preview_key(rel, st.st_mtime, st.st_size)
    if os.path.exists(preview_path(key)):
        return "ready", "/preview/%s.pdf" % key
    with jobs_lock:
        job = preview_jobs.get(key)
        if job is None:
            preview_jobs[key] = "running"
            threading.Thread(target=make_preview, args=(rel, full, key), daemon=True).start()
            job = "running"
    return ("working", None) if job == "running" else ("failed", job)
COVER_DIR = os.path.join(DATA_DIR, "covers")
COVER_WIDTH = 220


def cover_source(path, mtime, size):
    """The PDF a document's cover is drawn from: the PDF itself, or an Office file's saved preview."""
    ext = file_type(path)
    if ext == ".pdf":
        try:
            return safe_path(path)
        except Exception:
            return None
    if ext in OFFICE_EXT:
        pv = preview_path(preview_key(path, mtime, size))
        if os.path.exists(pv):
            return pv
        made = os.path.join(COVER_DIR, preview_key(path, mtime, size) + ".webp")
        if os.path.exists(made):
            return made
        if ext not in OWN_COVER or path.startswith(SHARE_PREFIX + "/"):
            return None                      # (on a share: made while its pictures are read, see images_pass)
        try:
            full = safe_path(path)
            return full if own_thumbnail(full) else None
        except Exception:
            return None
    return None


OWN_COVER = (".pptx", ".docx")


def own_thumbnail(full):
    """The small picture of page 1 that Office often saves inside a .pptx or .docx, or None (also when it's blank)."""
    from PIL import Image
    with zipfile.ZipFile(full) as z:
        for n in ("docProps/thumbnail.jpeg", "docProps/thumbnail.jpg", "docProps/thumbnail.png"):
            if n in z.NameToInfo and z.NameToInfo[n].file_size < 5_000_000:
                with z.open(n) as f:
                    img = Image.open(f).convert("RGB")
                low, high = img.convert("L").getextrema()
                return img if high - low > 24 else None
    return None


def share_cover(path, full, mtime, size):
    """A share's file is only here for a moment while its pictures are read: keep its cover now."""
    dest = os.path.join(COVER_DIR, preview_key(path, mtime, size) + ".webp")
    if file_type(path) in OWN_COVER and not os.path.exists(dest) and own_thumbnail(full):
        make_cover(full, dest)


def make_cover(src, dest):
    if file_type(src) in OFFICE_EXT:
        img = own_thumbnail(src)
    else:
        import pypdfium2 as pdfium
        with pdfium_lock:
            doc = pdfium.PdfDocument(src)
            try:
                page = doc[0]
                img = page.render(scale=COVER_WIDTH * 2 / page.get_width()).to_pil().convert("RGB")
                page.close()
            finally:
                doc.close()
    os.makedirs(COVER_DIR, exist_ok=True)
    img.thumbnail((COVER_WIDTH * 2, COVER_WIDTH * 4))
    tmp = dest + ".tmp"
    img.save(tmp, "WEBP", quality=78)
    os.replace(tmp, dest)


def cleanup_covers(con):
    if not os.path.isdir(COVER_DIR):
        return
    valid = {preview_key(p, m, s) for p, m, s in con.execute("SELECT path, mtime, size FROM files")}
    for name in os.listdir(COVER_DIR):
        if name.split(".")[0] not in valid:
            try:
                os.remove(os.path.join(COVER_DIR, name))
            except OSError:
                pass
