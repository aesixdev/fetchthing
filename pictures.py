"""Pictures inside documents (the Images tab)."""
import collections
import hashlib
import io
import os
import re
import shutil
import tempfile
import zipfile

import oldppt
import shares
from config import SHARE_CACHE_DIR, SHARE_PREFIX, SOFFICE, UPLOAD_PREFIX, file_type
from state import db, images_status, images_wake, log, pdfium_lock
from reading import UNKNOWN_CHARS, shape_lines, soffice_convert, text_len, tidy_pdf_text
from library import IMAGE_DIR, image_info, image_paths, share_fetch, split_root
from previews import share_cover
from readers import Readers
from words import add_exact, bold, exact_sql, expansions, fts, joined, merge_phrases, narrow_sql, only_exact, parse


IMAGE_MIN = 96            # pixels: anything narrower or shorter is an icon, bullet or line
IMAGE_EXT = {".pptx", ".ppt", ".docx", ".doc", ".pdf"}
DECORATION_FILES = 4      # the same picture in this many different documents is a logo/background


def save_image(blob):
    """Store a thumbnail and a large copy of one picture. -> (hash, width, height, full ext) or
    None for something too small, too thin, or in a format that can't be shown."""
    from PIL import Image
    digest = hashlib.sha256(blob).hexdigest()
    thumb, full = image_paths(digest)
    try:
        im = Image.open(io.BytesIO(blob))
        im.seek(0)
        w, h = im.size
    except Exception:
        return None  # e.g. EMF/WMF vector pictures
    if min(w, h) < IMAGE_MIN or max(w, h) > 12 * min(w, h):
        return None
    kind = "png" if (im.format or "").upper() in ("PNG", "GIF", "BMP", "TIFF") else "jpg"
    if not (os.path.exists(thumb) and os.path.exists(full + "." + kind)):
        try:
            im.load()
        except Exception:
            return None
        if im.mode in ("RGBA", "LA", "P", "PA") or "transparency" in im.info:
            rgba = im.convert("RGBA")
            im = Image.new("RGB", rgba.size, (255, 255, 255))  # transparent parts show as white, as on a slide
            im.paste(rgba, mask=rgba.split()[3])
        elif im.mode != "RGB":
            im = im.convert("RGB")
        os.makedirs(os.path.dirname(thumb), exist_ok=True)
        big = im.copy()
        big.thumbnail((1800, 1800))
        big.save(full + "." + kind + ".part", "PNG" if kind == "png" else "JPEG", quality=90, optimize=True)
        os.replace(full + "." + kind + ".part", full + "." + kind)
        small = im.copy()
        small.thumbnail((480, 360))
        small.save(thumb + ".part", "WEBP", quality=80)
        os.replace(thumb + ".part", thumb)
    return digest, w, h, kind


def pptx_images(path):
    """-> [{blob, page, alt, title, body}] for the pictures placed on each slide."""
    from pptx import Presentation
    out = []

    def pictures(shapes):
        for shape in shapes:
            if hasattr(shape, "shapes"):
                yield from pictures(shape.shapes)
                continue
            try:
                blob = shape.image.blob
            except Exception:  # not a picture (or a linked one that isn't in the file)
                continue
            el = shape._element.find(".//{*}cNvPr")
            yield blob, (el.get("descr") or "") if el is not None else ""

    for n, slide in enumerate(Presentation(path).slides, 1):
        lines = list(shape_lines(slide.shapes))
        title = ""
        try:
            if slide.shapes.title is not None and slide.shapes.title.has_text_frame:
                title = slide.shapes.title.text_frame.text.strip()
        except Exception:
            pass
        notes = ""
        if slide.has_notes_slide and slide.notes_slide.notes_text_frame is not None:
            notes = slide.notes_slide.notes_text_frame.text.strip()
        body = "\n".join(lines + [notes])[:6000]
        for blob, alt in pictures(slide.shapes):
            out.append({"blob": blob, "page": n, "alt": alt, "title": title or (lines[0] if lines else ""), "body": body})
    return out


def docx_images(path):
    """-> [{blob, page None, alt, title (the heading above it), body (the paragraphs around it)}]"""
    import posixpath
    from lxml import etree
    W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    R = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
    out = []
    with zipfile.ZipFile(path) as z:
        rels = {}
        try:
            for rel in etree.fromstring(z.read("word/_rels/document.xml.rels")):
                rels[rel.get("Id")] = rel.get("Target")
        except KeyError:
            return out
        doc = etree.fromstring(z.read("word/document.xml"))
        paras = list(doc.iter(W + "p"))
        texts = ["".join(t.text or "" for t in p.iter(W + "t")).strip() for p in paras]
        heading = ""
        for i, p in enumerate(paras):
            style = p.find("./" + W + "pPr/" + W + "pStyle")
            if style is not None and re.match(r"(heading|title)", style.get(W + "val", ""), re.I) and texts[i]:
                heading = texts[i]
            for blip in p.iter("{*}blip"):
                target = rels.get(blip.get(R + "embed"))
                if not target or target.startswith(("http:", "https:")):
                    continue
                name = posixpath.normpath(posixpath.join("word", target))
                try:
                    blob = z.read(name)
                except KeyError:
                    continue
                alt = ""
                node = blip.getparent()
                while node is not None and node.tag != W + "drawing":
                    node = node.getparent()
                if node is not None:
                    pr = node.find(".//{*}docPr")
                    if pr is not None:
                        alt = " ".join(x for x in (pr.get("title"), pr.get("descr")) if x)
                around = [t for t in texts[max(0, i - 3):i + 3] if t]
                out.append({"blob": blob, "page": None, "alt": alt, "title": heading,
                            "body": "\n".join(around)[:4000]})
    return out


def pdf_images(path):
    """Yields the pictures on each PDF page with that page's text. Scanned pages are skipped:
    their picture is just the page itself. One at a time: a scanned manual has gigabytes of them."""
    import pypdfium2 as pdfium
    import pypdfium2.raw as pdfium_c
    with pdfium_lock:
        pdf = pdfium.PdfDocument(path)
    try:
        for n in range(len(pdf)):
            with pdfium_lock:                # page by page, so other parts of fetchthing get their turn
                page = pdf[n]
                try:
                    tp = page.get_textpage()
                    text = tp.get_text_bounded()
                    tp.close()
                    if text_len(text) < 15:
                        continue
                    text = UNKNOWN_CHARS.sub(" ", tidy_pdf_text([text])[0])
                    lines = [l.strip() for l in text.splitlines() if l.strip()]
                    for obj in page.get_objects(filter=(pdfium_c.FPDF_PAGEOBJ_IMAGE,), max_depth=3):
                        try:
                            buf = io.BytesIO()
                            obj.get_bitmap(render=False).to_pil().save(buf, "PNG")
                        except Exception:
                            continue
                        yield ({"blob": buf.getvalue(), "page": n + 1, "alt": "",
                                    "title": lines[0] if lines else "", "body": "\n".join(lines)[:6000]})
                finally:
                    page.close()
    finally:
        with pdfium_lock:
            pdf.close()


def file_images(full, ext):
    if ext == ".ppt":
        return oldppt.images(full)
    if ext == ".doc":                # old Word files: read a converted copy
        if not SOFFICE:
            raise RuntimeError("pictures in old .doc files need LibreOffice")
        new_ext = ".docx"
        work = tempfile.mkdtemp(prefix="fetchthing-img-")
        try:
            copy = os.path.join(work, "converted" + new_ext)
            soffice_convert(full, new_ext[1:], new_ext, copy)
            return file_images(copy, new_ext)
        finally:
            shutil.rmtree(work, ignore_errors=True)
    if ext == ".pptx":
        return pptx_images(full)
    if ext == ".docx":
        return docx_images(full)
    if ext == ".pdf":
        return pdf_images(full)
    return []


def images_pass():
    con, reader = db(), Readers(1)       # in a process of its own: a damaged or enormous file stops only that
    try:
        with con:                    # .ppt files needed LibreOffice for this before: give those another go
            con.execute("DELETE FROM image_files WHERE problem = 'old .ppt/.doc pictures need LibreOffice'")
        todo = con.execute(
            "SELECT f.id, f.path, f.mtime, f.size FROM files f LEFT JOIN image_files i ON i.fileid = f.id "
            "WHERE i.fileid IS NULL OR i.mtime <> f.mtime ORDER BY f.path").fetchall()
        todo = [t for t in todo if file_type(t[1]) in IMAGE_EXT]
        images_status["left"] = len(todo)
        offline = set()              # shares that couldn't be reached: not tried again in this pass
        for fid, rel, mtime, size in todo:
            images_status["working"] = rel
            base, inner = split_root(rel)
            full = os.path.join(base, inner)
            remote = rel.startswith(SHARE_PREFIX + "/")
            if remote and rel.split("/", 2)[1] in offline:
                continue
            kept, pages, problem = [], 0, None
            try:
                if remote:
                    full = os.path.join(SHARE_CACHE_DIR, ".pictures", "file" + file_type(rel))
                    share_fetch(rel, full)
                kept, pages, problem = reader.pictures(full, file_type(rel))
                if remote:
                    share_cover(rel, full, mtime, size)
            except shares.ShareError as e:
                if isinstance(e, shares.ShareOffline):
                    offline.add(rel.split("/", 2)[1])
                log.warning("pictures in %s not read this time: %s", rel, e)
                continue                       # tried again on a later pass
            except Exception as e:
                problem = str(e) or type(e).__name__
            finally:
                if remote and os.path.exists(full):
                    os.remove(full)
            if problem:
                log.warning("pictures in %s couldn't be read: %s", rel, problem)
            # a picture on many slides of one deck is a logo or background, not content
            per_hash = collections.Counter(k[4][0] for k in kept)
            kept = [k for k in kept if not (per_hash[k[4][0]] >= 4 and per_hash[k[4][0]] > 0.3 * (pages or 1))]
            seen_here = set()
            with con:
                if not con.execute("SELECT 1 FROM files WHERE id=? AND mtime=?", (fid, mtime)).fetchone():
                    continue  # the file changed while we read it: it'll be read again
                for (iid,) in con.execute("SELECT id FROM images WHERE fileid=?", (fid,)).fetchall():
                    con.execute("DELETE FROM images_fts WHERE rowid=?", (iid,))
                con.execute("DELETE FROM images WHERE fileid=?", (fid,))
                info = image_info(con, rel)
                for on_page, alt, title, body, (digest, w, h, kind) in kept:
                    if (digest, on_page) in seen_here:  # same picture twice on one slide
                        continue
                    seen_here.add((digest, on_page))
                    iid = con.execute("INSERT INTO images(fileid, hash, page, width, height, kind) VALUES(?,?,?,?,?,?)",
                                      (fid, digest, on_page, w, h, kind)).lastrowid
                    con.execute("INSERT INTO images_fts(rowid, alt, title, body, info) VALUES(?,?,?,?,?)",
                                (iid, alt, title, body, info))
                con.execute("INSERT OR REPLACE INTO image_files(fileid, mtime, count, problem) VALUES(?,?,?,?)",
                            (fid, mtime, len(seen_here), problem))
            if seen_here:
                log.info("pictures: %d from %s", len(seen_here), rel)
            images_status["left"] -= 1
        if todo:
            cleanup_images(con)
    finally:
        reader.close()
        con.close()
        images_status.update(working="", left=0)


def cleanup_images(con):
    """Delete stored pictures that no document has any more."""
    used = {h for (h,) in con.execute("SELECT DISTINCT hash FROM images")}
    if not os.path.isdir(IMAGE_DIR):
        return
    for sub in os.listdir(IMAGE_DIR):
        folder = os.path.join(IMAGE_DIR, sub)
        for name in os.listdir(folder) if os.path.isdir(folder) else []:
            if name.split(".", 1)[0] not in used and not name.endswith(".part"):
                try:
                    os.remove(os.path.join(folder, name))
                except OSError:
                    pass


def images_loop():
    while True:
        images_wake.wait(timeout=600)
        images_wake.clear()
        try:
            images_pass()
        except Exception:
            log.exception("pictures pass failed")


def search_images(q, page, per_page=60, scope=""):
    """-> (pictures, total). One result per distinct picture, best match first."""
    query = parse(q)
    pos, neg = query.pos, query.neg
    if not pos and not query.lists and not scope:
        return [], 0
    filt_sql, filt_args = narrow_sql(query)
    if scope:
        filed_in = UPLOAD_PREFIX + "/" + scope
        filt_sql += " AND (substr(f.path, 1, ?) = ? OR substr(f.path, 1, ?) = ?)"
        filt_args += [len(scope), scope, len(filed_in), filed_in]
    # the same picture in several different documents is a logo or a background
    filt_sql += (" AND i.hash NOT IN (SELECT i2.hash FROM images i2 JOIN files f2 ON f2.id = i2.fileid "
                 "GROUP BY i2.hash HAVING count(DISTINCT coalesce(f2.hash, f2.id)) >= %d)" % DECORATION_FILES)
    con = db()
    con.create_function("file_type", 1, file_type, deterministic=True)
    add_exact(con)
    try:
        pos = merge_phrases(con, pos)
        groups = [[t] + expansions(con, t) for t in pos]
        exact, exact_args = exact_sql(pos, neg, "images_fts", "images_fts.alt, images_fts.title, images_fts.body, images_fts.info", "info")
        exclude = "".join(" NOT " + fts(n, names="info") for n in neg if not only_exact(n))
        if pos:
            for op in (" AND ", " OR "):
                match = joined(op, groups, names="info") + exclude
                m = ("SELECT i.id, i.hash, bm25(images_fts, 8.0, 5.0, 1.0, 3.0) AS rank FROM images_fts "
                     "JOIN images i ON i.id = images_fts.rowid JOIN files f ON f.id = i.fileid "
                     "WHERE images_fts MATCH ?" + filt_sql + exact)
                args = [match] + filt_args + exact_args
                total = con.execute("SELECT count(DISTINCT hash) FROM (%s)" % m, args).fetchone()[0]
                if total:
                    break
        else:
            m = ("SELECT i.id, i.hash, lower(f.path) || printf('%06d', coalesce(i.page, 0)) AS rank "
                 "FROM images i JOIN files f ON f.id = i.fileid WHERE 1" + filt_sql)
            args = list(filt_args)
            for n in neg:
                m += " AND i.id NOT IN (SELECT rowid FROM images_fts WHERE images_fts MATCH ?)"
                args.append(fts(n, names="info"))
            total = con.execute("SELECT count(DISTINCT hash) FROM (%s)" % m, args).fetchone()[0]
        rows = con.execute(
            "WITH m AS (%s), r AS (SELECT id, rank, ROW_NUMBER() OVER (PARTITION BY hash ORDER BY rank, id) rn FROM m) "
            "SELECT id FROM r WHERE rn = 1 ORDER BY rank, id LIMIT ? OFFSET ?" % m,
            args + [per_page, (page - 1) * per_page]).fetchall()
        ids = [r[0] for r in rows]
        if not ids:
            return [], total
        marks = ",".join("?" * len(ids))
        snips = {}
        if pos:
            snips = {r[0]: r[1:] for r in con.execute(
                "SELECT rowid, snippet(images_fts, 2, char(2), char(3), ' … ', 24), title FROM images_fts "
                "WHERE images_fts MATCH ? AND rowid IN (%s)" % marks, [match] + ids)}
        info = {r[0]: r[1:] for r in con.execute(
            "SELECT i.id, i.hash, i.page, i.width, i.height, i.kind, f.path, t.title FROM images i "
            "JOIN files f ON f.id = i.fileid JOIN images_fts t ON t.rowid = i.id WHERE i.id IN (%s)" % marks, ids)}
        out = []
        for iid in ids:
            digest, pg, w, h, kind, path, title = info[iid]
            snip, _ = snips.get(iid, ("", ""))
            ext = file_type(path)
            out.append({"hash": digest, "page": pg, "w": w, "h": h, "kind": kind, "path": path,
                        "name": path.rsplit("/", 1)[-1], "folder": " / ".join(path.split("/")[:-1]),
                        "title": title or "", "snippet": bold(snip or ""),
                        "page_label": "Slide" if ext in (".pptx", ".ppt") else "Page"})
        return out, total
    finally:
        con.close()
