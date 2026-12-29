"""Getting the text out of documents: PDF (with OCR), Word, PowerPoint, Excel, web pages, zips.\n\nOriginal documents are only ever READ."""
import hashlib
import os
import posixpath
import pathlib
import re
import shutil
import signal
import subprocess
import tempfile
import zipfile
from urllib.parse import unquote

import hide_secrets
import scan
from config import (ARCHIVE_EXT, DATA_DIR, EBOOK_EXT, HTML_EXT, OCR_DPI, OCR_LANG, OCR_MAX_PAGES, PREVIEW_DIR,
                    PREVIEW_TIMEOUT, SHEET_EXT, SOFFICE, SUPPORTED, TESSERACT, ZIP_MAX_FILES, ZIP_READ_MB, ZIP_TEXT_MB,
                    file_type)
from state import convert_lock, hiding_secrets, log, pdfium_lock, status


# ---------------------------------------------------------------- extraction
def read_text(path):
    with open(path, "rb") as f:
        return decode_text(f.read())


def decode_text(data):
    for enc in ("utf-8-sig", "cp1252"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            pass
    return data.decode("latin-1")


def shape_lines(shapes):
    """The text lines of slide shapes: text boxes, tables and grouped shapes."""
    for shape in shapes:
        if hasattr(shape, "shapes"):  # group
            yield from shape_lines(shape.shapes)
        if getattr(shape, "has_text_frame", False) and shape.has_text_frame:
            for p in shape.text_frame.paragraphs:
                if p.text.strip():
                    yield p.text
        if getattr(shape, "has_table", False) and shape.has_table:
            for row in shape.table.rows:
                cells = [c.text.strip() for c in row.cells]
                if any(cells):
                    yield " | ".join(cells)


def pptx_slides(path):
    """[{n, lines, notes}] for each slide: text boxes, tables, grouped shapes and speaker notes."""
    from pptx import Presentation
    slides = []
    for i, slide in enumerate(Presentation(path).slides, 1):
        notes = ""
        if slide.has_notes_slide and slide.notes_slide.notes_text_frame is not None:
            notes = slide.notes_slide.notes_text_frame.text.strip()
        slides.append({"n": i, "lines": list(shape_lines(slide.shapes)), "notes": notes})
    return slides


def ppt_pages(path):
    """Old PowerPoint 97-2003 .ppt -> [(slide number or None, text)].
    The slide order is the list of SlidePersistAtoms in SlideListWithText. Older files keep
    each slide's text right there; newer ones keep it inside each Slide record, which the
    persist directory locates by id. Both are handled. Notes text has no slide number."""
    import struct
    import olefile
    with olefile.OleFileIO(path) as ole:
        if not ole.exists("PowerPoint Document"):
            raise RuntimeError("not a PowerPoint 97-2003 file")
        data = ole.openstream("PowerPoint Document").read()

    # 1. persist directory: persist id -> where that record starts in the stream
    persist = {}
    pos = 0
    while pos + 8 <= len(data):
        ver_inst, rtype, rlen = struct.unpack_from("<HHI", data, pos)
        if rtype == 0x1772:                          # PersistDirectoryAtom (later ones win)
            p, end = pos + 8, min(pos + 8 + rlen, len(data))
            while p + 4 <= end:
                head, = struct.unpack_from("<I", data, p)
                first, count = head & 0xFFFFF, head >> 20
                for k in range(count):
                    if p + 8 + 4 * k <= end:
                        persist[first + k], = struct.unpack_from("<I", data, p + 4 + 4 * k)
                p += 4 + 4 * count
        pos += 8 + rlen

    out = []                       # (slide or None, text)
    state = {"slide": 0, "order": []}

    def walk(start, end, in_slide_list, slide):
        pos = start
        while pos + 8 <= end:
            ver_inst, rtype, rlen = struct.unpack_from("<HHI", data, pos)
            body, nxt = pos + 8, min(pos + 8 + rlen, end)
            if ver_inst & 0x0F == 0x0F:              # a container: look inside
                if rtype == 0x0FF0:                  # SlideListWithText: 0 slides, 1 masters, 2 notes
                    inst = ver_inst >> 4
                    if inst != 1:
                        walk(body, nxt, inst == 0, None)
                elif rtype == 0x03EE:                # Slide: which slide number is this record?
                    walk(body, nxt, False, slide_at.get(pos))
                elif rtype != 0x03F8:                # skip the slide master's placeholder text
                    walk(body, nxt, in_slide_list, slide)
            elif rtype == 0x03F3 and in_slide_list:  # SlidePersistAtom: the next slide starts
                state["slide"] += 1
                if rlen >= 4:
                    state["order"].append(struct.unpack_from("<I", data, body)[0])
            elif rtype in (0x0FA0, 0x0FA8):          # TextCharsAtom (UTF-16) / TextBytesAtom (8-bit)
                raw = data[body:nxt]
                text = raw.decode("utf-16-le", "replace") if rtype == 0x0FA0 else raw.decode("cp1252", "replace")
                n = (state["slide"] or None) if in_slide_list else slide
                out.append((n, text))
            pos = nxt  # always moves forward by at least the 8-byte header

    # 2. read the slide order first, so Slide records can be numbered as they're met
    slide_at = {}
    walk(0, len(data), False, None)
    slide_at = {persist[pid]: n for n, pid in enumerate(state["order"], 1) if pid in persist}
    out.clear()
    state.update(slide=0, order=[])
    walk(0, len(data), False, None)
    parts, prev = [], None
    for slide, t in out:
        t = t.replace("\r", "\n").replace("\x0b", "\n").strip()
        # skip slide-number placeholders ("*") and the master's "Click to edit" prompts
        if t and t != prev and t != "*" and not t.startswith("Click to edit Master"):
            parts.append((slide, t))
        prev = t
    return parts


def ppt_text(path):
    return "\n".join(t for _, t in ppt_pages(path))


def text_len(s):
    return len(re.sub(r"\s", "", s or ""))


def ocr_pdf(path, indexes, searchable_dest=None):
    """Read scanned PDF pages with Tesseract -> {page index: text}.
    With searchable_dest, also writes a searchable copy of the whole (scanned) PDF there."""
    import pypdfium2 as pdfium
    work = tempfile.mkdtemp(prefix="fetchthing-ocr-")
    try:
        images = []
        with pdfium_lock:
            doc = pdfium.PdfDocument(path)
        try:
            for i in indexes[:OCR_MAX_PAGES]:
                with pdfium_lock:
                    page = doc[i]
                    img = page.render(scale=OCR_DPI / 72).to_pil().convert("RGB")
                    page.close()
                p = os.path.join(work, "p%05d.jpg" % i)
                img.save(p, quality=80)
                images.append((i, p))
        finally:
            with pdfium_lock:
                doc.close()
        if not images:
            return {}
        listfile = os.path.join(work, "pages.txt")
        with open(listfile, "w", encoding="utf-8") as f:
            f.write("\n".join(p for _, p in images) + "\n")
        out = os.path.join(work, "out")
        cmd = TESSERACT + [listfile, out, "-l", OCR_LANG, "txt"] + (["pdf"] if searchable_dest else [])
        res = subprocess.run(cmd, capture_output=True, timeout=120 + 60 * len(images))
        if not os.path.exists(out + ".txt"):
            raise RuntimeError(res.stderr.decode("utf-8", "replace").strip()[-300:] or "Tesseract failed")
        with open(out + ".txt", encoding="utf-8", errors="replace") as f:
            texts = f.read().split("\f")         # Tesseract separates pages with a form feed
        if searchable_dest and os.path.exists(out + ".pdf"):
            os.makedirs(os.path.dirname(searchable_dest), exist_ok=True)
            shutil.move(out + ".pdf", searchable_dest + ".part")
            os.replace(searchable_dest + ".part", searchable_dest)
        return {i: (texts[k] if k < len(texts) else "") for k, (i, _) in enumerate(images)}
    finally:
        shutil.rmtree(work, ignore_errors=True)


PDF_READER = "pdfium"      # changing this makes the indexer read every PDF again
LINE_HYPHEN = re.compile(r"(\w+)\x02(\w+)")
UNKNOWN_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]")   # letters of a font that doesn't say what they are


def tidy_pdf_text(texts):
    """PDFium marks a word split over two lines with \\x02, and a hyphen that was there anyway looks the same:
    'workman|ship' and 'port|channel'. It's one word if the document has that word elsewhere."""
    if any("\x02" in t for t in texts):
        words = {w.lower() for t in texts for w in re.findall(r"\w+", t)}
        join = lambda m: m.group(1) + ("" if (m.group(1) + m.group(2)).lower() in words else "-") + m.group(2)
        texts = [LINE_HYPHEN.sub(join, t) for t in texts]
    return [t.replace("\r\n", "\n").replace("\r", "\n") for t in texts]


def unknown_letters(text):
    """Is a good part of this page in a font that doesn't say which letters it shows?"""
    return len(UNKNOWN_CHARS.findall(text)) * 10 > text_len(text)


def read_pdf(path):
    """-> ([text of each page], was it saved with "don't read the text in these pages"?)"""
    import pypdfium2 as pdfium
    try:
        with pdfium_lock:
            doc = pdfium.PdfDocument(path)
    except pdfium.PdfiumError:               # damaged: the other reader is slower but more forgiving
        from pypdf import PdfReader
        reader = PdfReader(path)
        return [(p.extract_text() or "") for p in reader.pages], bool((reader.metadata or {}).get(scan.NO_OCR_MARK))
    try:
        texts = []
        for i in range(len(doc)):
            with pdfium_lock:                # page by page, so covers and pictures get their turn
                page = doc[i]
                text = page.get_textpage()
                texts.append(text.get_text_bounded())
                text.close()
                page.close()
        with pdfium_lock:
            no_ocr = bool(doc.get_metadata_value(scan.NO_OCR_MARK.lstrip("/")))
    finally:
        with pdfium_lock:
            doc.close()
    return tidy_pdf_text(texts), no_ocr


def pdf_pages(path, key=None, rel=""):
    """-> [(page number, text)]. Scanned pages are read with OCR when Tesseract is available;
    a fully scanned PDF also gets a searchable copy (a preview) so highlighting works on it."""
    import json
    texts, no_ocr = read_pdf(path)
    empty = [i for i, t in enumerate(texts) if text_len(t) < 15]
    if empty and TESSERACT and key and not no_ocr:
        cache = os.path.join(PREVIEW_DIR, key + ".ocr.json")
        found = None
        if os.path.exists(cache):            # already OCR'd this exact file before
            try:
                with open(cache, encoding="utf-8") as f:
                    found = {int(k): v for k, v in json.load(f).items()}
            except (ValueError, OSError):
                found = None
        if found is None:
            status["current"] = rel + " (reading scanned pages)"
            whole = len(empty) == len(texts)
            found = ocr_pdf(path, empty, preview_path(key) if whole else None)
            os.makedirs(PREVIEW_DIR, exist_ok=True)
            with open(cache, "w", encoding="utf-8") as f:
                json.dump(found, f)
            log.info("OCR read %d scanned page%s of %s", len(found), "" if len(found) == 1 else "s", rel)
        for i, t in found.items():
            if i < len(texts):  # keep any real text the page had (e.g. a short title), add the OCR'd text
                texts[i] = (texts[i].strip() + "\n" + t).strip()
    return [(i + 1, t) for i, t in enumerate(texts)]


def cell_text(v):
    if v is None:
        return ""
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    if hasattr(v, "isoformat"):
        s = v.isoformat(sep=" ") if hasattr(v, "hour") else v.isoformat()
        return s[:-9] if s.endswith(" 00:00:00") else s
    return str(v)


def sheet_rows(path, ext):
    """[(sheet name, [[cell text, ...], ...])] with empty trailing rows/columns trimmed."""
    out = []
    if ext == ".xlsx":
        import openpyxl
        wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
        try:
            for ws in wb.worksheets:
                out.append((ws.title, [[cell_text(v) for v in row] for row in ws.iter_rows(values_only=True)]))
        finally:
            wb.close()
    else:
        import xlrd
        wb = xlrd.open_workbook(path)
        for sh in wb.sheets():
            rows = []
            for r in range(sh.nrows):
                row = []
                for c in range(sh.ncols):
                    cell = sh.cell(r, c)
                    if cell.ctype == xlrd.XL_CELL_DATE:
                        try:
                            row.append(cell_text(xlrd.xldate_as_datetime(cell.value, wb.datemode)))
                            continue
                        except Exception:
                            pass
                    row.append(cell_text(cell.value) if cell.ctype != xlrd.XL_CELL_ERROR else "")
                rows.append(row)
            out.append((sh.name, rows))
    trimmed = []
    for name, rows in out:
        while rows and not any(rows[-1]):
            rows.pop()
        width = max((max((i + 1 for i, v in enumerate(r) if v), default=0) for r in rows), default=0)
        trimmed.append((name, [r[:width] + [""] * (width - len(r[:width])) for r in rows]))
    return trimmed


def doc_text(path):
    """Old Word .doc files: catdoc if it's installed (fast), otherwise LibreOffice."""
    if shutil.which("catdoc"):
        res = subprocess.run(["catdoc", "-w", "-d", "utf-8", path], capture_output=True, timeout=120)
        if res.returncode == 0:
            return res.stdout.decode("utf-8", "replace")
        if not SOFFICE:
            raise RuntimeError(res.stderr.decode("utf-8", "replace").strip() or "catdoc failed")
    if SOFFICE:
        fd, tmp = tempfile.mkstemp(suffix=".txt")
        os.close(fd)
        try:
            soffice_convert(path, "txt:Text (encoded):UTF8", ".txt", tmp)
            with open(tmp, "rb") as f:
                return f.read().decode("utf-8-sig", "replace")
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)
    raise RuntimeError("reading .doc files needs LibreOffice or catdoc installed (both are in the Docker image)")


ZIP_JUNK = re.compile(r"(^|/)(__MACOSX|\.DS_Store|Thumbs\.db|desktop\.ini)(/|$)", re.I)


def zip_members(z):
    """The files in an open zip worth listing: [(number from 1, ZipInfo)]."""
    out = []
    for m in z.infolist():
        if m.is_dir() or ZIP_JUNK.search(m.filename):
            continue
        out.append((len(out) + 1, m))
        if len(out) >= ZIP_MAX_FILES:
            break
    return out


def zip_member_text(z, m, hide=None):
    """Text of one file inside a zip (via a temporary copy), or (None, why not). With secrets hidden
    while that's on (hide: whether it is, if the caller knows)."""
    hide = hiding_secrets() if hide is None else hide
    if hide and hide_secrets.secret_file(m.filename.replace("\\", "/")):
        return None, "holds secrets: not shown while Hide secrets is on"
    ext = file_type(m.filename)
    if ext not in SUPPORTED or ext in ARCHIVE_EXT:
        return None, ""
    if m.flag_bits & 0x1:
        return None, "password-protected"
    if m.file_size > ZIP_READ_MB * 1024 * 1024:
        return None, "too big to read (over %g MB)" % ZIP_READ_MB
    fd, tmp = tempfile.mkstemp(suffix=ext)
    try:
        with os.fdopen(fd, "wb") as out, z.open(m) as src:
            shutil.copyfileobj(src, out)
        text = "\n".join(t for _, t in extract(tmp, ext))
        return (hide_secrets.hide(text, ext) if hide else text), ""
    except Exception as e:
        return None, "couldn't be read (%s)" % (str(e)[:80] or type(e).__name__)
    finally:
        os.remove(tmp)


def zip_pages(path):
    """Each file inside is one 'page': its path, then its text. So a search can say which file matched."""
    with zipfile.ZipFile(path) as z:
        pages, hide, left = [], hiding_secrets(), ZIP_TEXT_MB * 1024 * 1024    # a zip can unpack to far more than fits in memory
        for n, m in zip_members(z):
            text = zip_member_text(z, m, hide)[0] if left > 0 else None
            left -= len(text or "")
            name = m.filename.replace("\\", "/")
            pages.append((n, name + "\n" + " ".join(re.split(r"[/_.-]+", name)) + ("\n" + text if text else "")))
        return pages


def epub_text(path):
    """An ebook's text, in reading order. An .epub is a zip of small web pages with a list of their order."""
    from bs4 import BeautifulSoup
    left = int(ZIP_READ_MB * 1024 * 1024)        # in all: a tiny file can unpack to something enormous
    with zipfile.ZipFile(path) as z:
        def read(name):
            nonlocal left
            with z.open(name) as f:
                data = f.read(left + 1)
            if len(data) > left:
                raise ValueError("unpacks to more than %g MB" % ZIP_READ_MB)
            left -= len(data)
            return BeautifulSoup(data, "html.parser")
        book = read("META-INF/container.xml").find("rootfile")["full-path"]
        contents = read(book)
        files = {i.get("id"): i.get("href") for i in contents.find_all("item") if i.get("href")}
        title = contents.find("dc:title")
        out = [title.get_text(" ", strip=True)] if title else []
        for item in contents.find_all("itemref"):
            href = files.get(item.get("idref"))
            if not href:
                continue
            try:
                page = read(posixpath.normpath(posixpath.join(posixpath.dirname(book), unquote(href))))
            except KeyError:                     # listed but missing: the rest is still worth having
                continue
            for tag in page(["script", "style", "head"]):
                tag.decompose()
            out.append("\n".join(l.strip() for l in page.get_text("\n").splitlines() if l.strip()))
    return "\n\n".join(t for t in out if t)


def extract(path, ext, key=None, rel=""):
    """-> [(page or slide number, or None, text)]. Only PDFs and slide decks have page numbers
    (and zips: each file inside is a 'page')."""
    if ext in ARCHIVE_EXT:
        return zip_pages(path)
    if ext == ".pdf":
        return pdf_pages(path, key, rel)
    if ext == ".ppt":
        return ppt_pages(path)
    if ext == ".pptx":
        return [(s["n"], "\n".join(s["lines"] + [s["notes"]])) for s in pptx_slides(path)]
    if ext == ".docx":
        import mammoth
        with open(path, "rb") as f:
            return [(None, mammoth.extract_raw_text(f).value)]
    if ext == ".doc":
        return [(None, doc_text(path))]
    if ext in EBOOK_EXT:
        return [(None, epub_text(path))]
    if ext in SHEET_EXT:
        return [(None, "\n\n".join(name + "\n" + "\n".join("\t".join(r) for r in rows)
                                   for name, rows in sheet_rows(path, ext)))]
    text = read_text(path)
    if ext in HTML_EXT:
        from bs4 import BeautifulSoup
        soup = BeautifulSoup(text, "html.parser")
        code = []   # searchable too (homelab pages and templates keep their IPs, ports and names here)
        for tag in soup.find_all(True):
            for v in tag.attrs.values():
                v = " ".join(v) if isinstance(v, list) else str(v)
                if v and not v.startswith("data:") and len(v) < 400:
                    code.append(v)
        for tag in soup(["script", "style"]):
            code.extend(line for line in tag.get_text().splitlines() if len(line) < 400)   # not minified blobs
            tag.decompose()
        text = soup.get_text(" ")
        extra = "\n".join(c.strip() for c in code if c.strip())[:300000]
        return [(None, text), (None, extra)] if extra else [(None, text)]
    return [(None, text)]


# ---------------------------------------------------------------- acronyms (learned automatically)
SMALL_WORDS = {"of", "and", "the", "for", "to", "in", "on", "a", "an", "with", "by", "at", "or", "&"}
WORD_RE = re.compile(r"[A-Za-z0-9]+(?:[-/][A-Za-z0-9]+)*")


def _initials_fit(letters, words):
    """Can these words spell out these letters? Small words ('of', 'and') are skipped, unless the
    acronym has a lowercase letter there (IoT = Internet of Things). An all-caps word may stand
    for several letters (Virtual LAN = VLAN); hyphenated parts count separately."""
    pieces = []
    for w in words:
        pieces.extend(p for p in re.split(r"[-/]", w) if p)
    if not pieces or pieces[0].lower() in SMALL_WORDS:
        return False
    memo = {}

    def fit(i, j):
        if (i, j) in memo:
            return memo[(i, j)]
        if j == len(pieces):
            ok = i == len(letters)
        else:
            w = pieces[j]
            small = w.lower() in SMALL_WORDS
            ok = (small and fit(i, j + 1)) or \
                 (i < len(letters) and w[0].upper() == letters[i].upper()
                  and (not small or letters[i].islower()) and fit(i + 1, j + 1)) or \
                 (len(w) > 1 and w.isupper() and "".join(letters[i:i + len(w)]).upper() == w.upper()
                  and fit(i + len(w), j + 1))
        memo[(i, j)] = ok
        return ok
    return fit(0, 0)


def normalize_long(text):
    """One spelling for singular/plural: 'Access Control Lists' -> 'access control list'."""
    long = " ".join(text.split()).lower()
    if re.search(r"[a-z]{2}ies$", long):         # entries -> entry
        long = long[:-3] + "y"
    elif re.search(r"[a-z]{3}[^su]s$", long):    # lists -> list (but not "address", "status")
        long = long[:-1]
    return long


def find_acronyms(text):
    """Find 'Hot Standby Router Protocol (HSRP)' and 'HSRP (Hot Standby Router Protocol)'.
    -> {('HSRP', 'hot standby router protocol')}"""
    found = set()

    def letters_of(short):
        core = short[:-1] if short.endswith("s") and short[:-1].isupper() else short
        return core, [c for c in core if c.isalnum()]

    def long_form(words):
        return normalize_long(" ".join(words))

    for m in re.finditer(r"\(\s*([A-Z][A-Za-z0-9]{1,9})\s*\)", text):        # long form (SHORT)
        short, letters = letters_of(m.group(1))
        if sum(c.isupper() for c in short) < 2:
            continue
        words = WORD_RE.findall(text[max(0, m.start() - 150):m.start()])[-(len(letters) + 4):]
        for start in range(len(words) - 1, -1, -1):           # shortest run of words that fits
            if _initials_fit(letters, words[start:]):
                if len(words) - start >= 2:
                    found.add((short.upper(), long_form(words[start:])))
                break
    for m in re.finditer(r"\b([A-Z][A-Z0-9]{1,9}s?)\s*\(([A-Za-z][^()\n]{3,80})\)", text):  # SHORT (long form)
        short, letters = letters_of(m.group(1))
        words = WORD_RE.findall(m.group(2))
        if len(words) >= 2 and _initials_fit(letters, words):
            found.add((short.upper(), long_form(words)))
    return found


def file_hash(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def preview_path(key):
    return os.path.join(PREVIEW_DIR, key + ".pdf")


def soffice_convert(full, target, out_ext, dest):
    """Have LibreOffice convert a temporary COPY of `full`, and move the result to `dest`."""
    if not SOFFICE:
        raise RuntimeError("LibreOffice is not installed")
    work = tempfile.mkdtemp(prefix="fetchthing-")
    try:
        with convert_lock:
            ext = file_type(full)
            src = os.path.join(work, "document" + ext)
            shutil.copyfile(full, src)  # LibreOffice only ever sees this copy
            profile = pathlib.Path(DATA_DIR, "libreoffice-profile").resolve().as_uri()
            cmd = SOFFICE + ["--headless", "--norestore", "--nolockcheck", "--nologo", "--nodefault",
                             "-env:UserInstallation=" + profile,
                             "--convert-to", target, "--outdir", work, src]
            proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                    start_new_session=os.name == "posix")
            try:
                _, err = proc.communicate(timeout=PREVIEW_TIMEOUT)
            except subprocess.TimeoutExpired:
                if os.name == "posix":
                    os.killpg(proc.pid, signal.SIGKILL)
                else:
                    proc.kill()
                proc.communicate()
                raise RuntimeError("took longer than %g seconds" % PREVIEW_TIMEOUT)
            out = os.path.join(work, "document" + out_ext)
            if not os.path.exists(out):
                raise RuntimeError(err.decode("utf-8", "replace").strip()[-300:] or "LibreOffice made no output")
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            shutil.move(out, dest + ".part")
            os.replace(dest + ".part", dest)
    finally:
        shutil.rmtree(work, ignore_errors=True)
