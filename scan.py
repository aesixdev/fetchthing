"""Turn photos of paper (notebook pages, handouts, whiteboards) into a clean, searchable PDF.

Used by the Scan notes page and by the inbox/upload when they're given photos:
  1. find the page in the photo and its four corners (OpenCV; the whole photo if it can't),
  2. flatten it: undo the tilt and perspective so it looks scanned from straight above,
  3. clean it: even out shadows, whiten the paper, darken the writing,
  4. join the pages into one PDF, with Tesseract adding an invisible text layer so it's searchable.
Without OpenCV the photo is used as it is (rotated upright); without Tesseract the PDF has no text.
"""
import itertools
import os
import re
import shutil
import subprocess
import tempfile

from PIL import Image, ImageOps

try:
    import cv2
    import numpy as np
except ImportError:  # running outside Docker without opencv: no auto-crop, still works
    cv2 = np = None
try:
    from pillow_heif import register_heif_opener  # iPhone photos (.heic)
    register_heif_opener()
    HEIC = True
except ImportError:
    HEIC = False

PHOTO_EXT = {".jpg", ".jpeg", ".png", ".webp", ".tif", ".tiff", ".bmp"} | ({".heic", ".heif"} if HEIC else set())
WORK_LONG = 3000    # px: photos are stored at most this big while you edit them
PAGE_LONG = 2200    # px: long side of a finished page (about 200 dpi on letter or A4 paper)
PAGE_INCHES = 11.0  # the long side of a page is shown this big in the PDF
MODES = ("clean", "color", "photo")
FULL = [[0, 0], [1, 0], [1, 1], [0, 1]]  # corners covering the whole photo


def load(src, long_side=WORK_LONG):
    """A photo (path or file object) -> upright RGB image no bigger than long_side."""
    img = Image.open(src)
    img = ImageOps.exif_transpose(img)  # phones store photos sideways plus a "rotate me" note
    img = img.convert("RGB")
    if max(img.size) > long_side:
        img.thumbnail((long_side, long_side), Image.LANCZOS)
    return img


def _order(pts):
    """Four points in any order -> top-left, top-right, bottom-right, bottom-left."""
    pts = np.asarray(pts, dtype="float32").reshape(4, 2)
    s, d = pts.sum(axis=1), np.diff(pts, axis=1).ravel()
    return np.array([pts[np.argmin(s)], pts[np.argmin(d)], pts[np.argmax(s)], pts[np.argmax(d)]], dtype="float32")


def _best_quad(contour):
    """The biggest four-cornered shape that fits the outline. Works when part of the page runs
    off the photo: the corners that are cut off are trimmed a little instead of guessed."""
    hull = cv2.convexHull(contour)
    peri = cv2.arcLength(hull, True)
    pts = None
    for eps in (0.005, 0.01, 0.02, 0.03):
        pts = cv2.approxPolyDP(hull, eps * peri, True).reshape(-1, 2).astype("float32")
        if len(pts) <= 14:
            break
    if pts is None or len(pts) < 4:
        return None
    if len(pts) == 4:
        return pts
    best, best_area = None, 0.0
    for idx in itertools.combinations(range(len(pts)), 4):  # keeps the outline's order, so always convex
        q = pts[list(idx)]
        area = cv2.contourArea(q)
        if area > best_area:
            best, best_area = q, area
    return best


def _paper_mask(gray):
    """Where the paper is, judged by brightness: it's usually lighter than what it's lying on."""
    blur = cv2.GaussianBlur(gray, (7, 7), 0)
    _, mask = cv2.threshold(blur, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((9, 9), np.uint8))    # cut thin links (cables, glare)
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((15, 15), np.uint8))  # fill in writing and lines
    return mask


def _fits(quad, mask, min_area):
    """Is quad really the paper: big enough, and almost all of it paper rather than desk?"""
    area = cv2.contourArea(quad.reshape(4, 1, 2))
    if area < min_area:
        return False
    inside = np.zeros_like(mask)
    cv2.fillConvexPoly(inside, quad.astype(np.int32), 255)
    paper = cv2.countNonZero(cv2.bitwise_and(inside, mask))
    return paper >= 0.9 * cv2.countNonZero(inside)


def detect(img):
    """Find the sheet of paper in a photo -> its corners as fractions of the photo's width and
    height [[x, y] top-left, top-right, bottom-right, bottom-left], and whether it found one."""
    if cv2 is None:
        return FULL, False
    w, h = img.size
    scale = 800.0 / max(w, h)
    small = cv2.cvtColor(np.asarray(img.resize((max(1, round(w * scale)), max(1, round(h * scale))))), cv2.COLOR_RGB2GRAY)
    sh, sw = small.shape
    area = sw * sh
    min_area = 0.2 * area
    mask = _paper_mask(small)
    found = None
    # 1) the biggest light area: works even when the page runs off the edges of the photo
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    for c in sorted(contours, key=cv2.contourArea, reverse=True)[:3]:
        q = _best_quad(c)
        if q is not None and _fits(q, mask, min_area):
            found = q
            break
    # 2) outlines: for paper on a light surface, where brightness can't tell them apart
    if found is None:
        blur = cv2.GaussianBlur(small, (5, 5), 0)
        med = float(np.median(blur))
        edges = cv2.Canny(blur, int(max(0, 0.66 * med)), int(min(255, 1.33 * med)))
        edges = cv2.dilate(edges, np.ones((3, 3), np.uint8), iterations=2)
        contours, _ = cv2.findContours(edges, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        for c in sorted(contours, key=cv2.contourArea, reverse=True)[:5]:
            filled = np.zeros_like(small)
            cv2.drawContours(filled, [c], -1, 255, cv2.FILLED)
            q = _best_quad(c)
            if q is not None and _fits(q, filled, min_area):
                found = q
                break
    if found is None:
        return FULL, False
    quad = _order(found)
    if cv2.contourArea(quad.reshape(4, 1, 2)) > 0.97 * area:  # that's just the edge of the photo
        return FULL, False
    corners = [[min(1.0, max(0.0, float(x) / sw)), min(1.0, max(0.0, float(y) / sh))] for x, y in quad]
    return [[round(x, 4), round(y, 4)] for x, y in corners], True


def flatten(img, corners):
    """Cut the page out along its corners and straighten it into a rectangle."""
    w, h = img.size
    if corners == FULL or corners is None:
        return img
    pts = [(x * w, y * h) for x, y in corners]
    if cv2 is None:
        xs, ys = [p[0] for p in pts], [p[1] for p in pts]
        return img.crop((int(min(xs)), int(min(ys)), int(max(xs)), int(max(ys))))
    src = _order(pts)
    tl, tr, br, bl = src
    out_w = int(max(np.linalg.norm(tr - tl), np.linalg.norm(br - bl)))
    out_h = int(max(np.linalg.norm(bl - tl), np.linalg.norm(br - tr)))
    if out_w < 20 or out_h < 20:
        return img
    dst = np.array([[0, 0], [out_w - 1, 0], [out_w - 1, out_h - 1], [0, out_h - 1]], dtype="float32")
    m = cv2.getPerspectiveTransform(src, dst)
    out = cv2.warpPerspective(np.asarray(img), m, (out_w, out_h), flags=cv2.INTER_CUBIC,
                              borderMode=cv2.BORDER_REPLICATE)
    t = max(2, round(0.006 * max(out_w, out_h)))  # trim a sliver: the corners rarely hit the exact edge,
    return Image.fromarray(out[t:out_h - t, t:out_w - t])  # and a line of desk along it looks bad


def _background(channel):
    """The paper's brightness at each point (shadows, uneven light), with the writing removed."""
    h, w = channel.shape
    f = 4  # work on a smaller copy: much faster, and the background changes slowly anyway
    small = cv2.resize(channel, (max(1, w // f), max(1, h // f)), interpolation=cv2.INTER_AREA)
    k = max(3, (max(small.shape) // 120) | 1)
    bg = cv2.dilate(small, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k)))  # paints over thin ink
    bg = cv2.medianBlur(bg, min(255, max(3, (max(small.shape) // 25) | 1)))
    return cv2.resize(bg, (w, h), interpolation=cv2.INTER_LINEAR)


def _levels(a, black, white, gamma):
    """Stretch so 'black' and darker is black, 'white' and lighter is white; gamma > 1 darkens."""
    a = np.clip((a.astype("float32") - black) / max(1.0, white - black), 0, 1)
    return (np.power(a, gamma) * 255).astype("uint8")


def clean(img, mode="clean"):
    """clean: grayscale, white paper, dark writing (best for reading and OCR, smallest file).
    color: keeps ink and highlighter colors, but evens out shadows and whitens the paper.
    photo: left as it is."""
    if mode == "photo":
        return img
    if cv2 is None:
        if mode == "clean":
            return ImageOps.autocontrast(img.convert("L"), cutoff=1)
        return ImageOps.autocontrast(img, cutoff=1)
    a = np.asarray(img)
    if mode == "clean":
        gray = cv2.cvtColor(a, cv2.COLOR_RGB2GRAY)
        flat = cv2.divide(gray, _background(gray), scale=255)
        black = min(110.0, float(np.percentile(flat, 0.5)))
        return Image.fromarray(_levels(flat, black, 225, 1.6), "L")
    chans = [cv2.divide(c, _background(c), scale=255) for c in cv2.split(a)]
    flat = cv2.merge(chans)
    black = min(80.0, float(np.percentile(flat, 0.3)))
    return Image.fromarray(_levels(flat, black, 240, 1.2), "RGB")


def render(img, corners=None, rotate=0, mode="clean", long_side=PAGE_LONG):
    """A photo -> a finished page: flattened, cleaned, turned, at most long_side pixels."""
    page = flatten(img, corners or FULL)
    if max(page.size) > long_side:
        page.thumbnail((long_side, long_side), Image.LANCZOS)
    page = clean(page, mode)
    rotate = int(rotate or 0) % 360
    if rotate:
        page = page.rotate(-rotate, expand=True)  # rotate is clockwise; PIL turns counter-clockwise
    return page


def _save_page(page, path):
    dpi = max(72, round(max(page.size) / PAGE_INCHES))
    page.save(path, "JPEG", quality=72 if page.mode == "L" else 80, dpi=(dpi, dpi), optimize=True)


NO_OCR_MARK = "/FetchthingNoOCR"  # in a PDF's info: "don't read the text in these pages" (handwriting)


def build_pdf(pages, dest, title="", tesseract=None, lang="eng", progress=None):
    """pages: finished page images, in order -> a PDF at dest. With Tesseract, each page gets an
    invisible layer of the text it reads, so the PDF can be searched and the text copied.
    Without it, the PDF is marked so fetchthing won't try to read it later either: it's found
    by its name, folder and tags. progress(done, total) is called as pages are made.
    Returns the text found (may be '')."""
    from pypdf import PdfReader, PdfWriter
    work = tempfile.mkdtemp(prefix="fetchthing-scan-")
    texts = []
    try:
        jpgs = []
        for i, page in enumerate(pages):
            p = os.path.join(work, "p%04d.jpg" % i)
            _save_page(page, p)
            jpgs.append(p)
        writer = PdfWriter()
        for i, p in enumerate(jpgs):
            if progress:
                progress(i, len(jpgs))
            out = os.path.join(work, "o%04d" % i)
            made = False
            if tesseract:
                # one page at a time, so the page can show how far along it is
                res = subprocess.run(tesseract + [p, out, "-l", lang, "pdf", "txt"], capture_output=True, timeout=300)
                made = res.returncode == 0 and os.path.exists(out + ".pdf")
            if made:
                with open(out + ".txt", encoding="utf-8", errors="replace") as f:
                    texts.append(f.read())
                for pg in PdfReader(out + ".pdf").pages:
                    writer.add_page(pg)
            else:  # no Tesseract (or it failed): a picture-only page
                with Image.open(p) as im:
                    im.save(out + ".pdf", "PDF", resolution=im.info.get("dpi", (200, 200))[0])
                for pg in PdfReader(out + ".pdf").pages:
                    writer.add_page(pg)
        if progress:
            progress(len(jpgs), len(jpgs))
        info = {"/Creator": "fetchthing Scan notes"}
        if title:
            info["/Title"] = title
        if not tesseract:
            info[NO_OCR_MARK] = "1"
        writer.add_metadata(info)
        tmp = dest + ".part"
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        with open(tmp, "wb") as f:
            writer.write(f)
        os.replace(tmp, dest)
        return "\n\f".join(texts)
    finally:
        shutil.rmtree(work, ignore_errors=True)


def natural_key(name):
    """'IMG_2.jpg' before 'IMG_10.jpg'."""
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", name)]


def photos_to_pdf(paths, dest, title="", tesseract=None, lang="eng", mode="clean"):
    """With tesseract=None the pages aren't read (see build_pdf)."""
    """Photos (in the order given) -> one PDF, each page found, flattened and cleaned automatically."""
    pages = []
    for p in paths:
        img = load(p)
        corners, _ = detect(img)
        pages.append(render(img, corners, 0, mode))
    return build_pdf(pages, dest, title, tesseract, lang)
