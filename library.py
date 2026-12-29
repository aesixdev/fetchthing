"""Files, folders, classes and tags: where things are and what they're called."""
import collections
import hashlib
import os
import re
import time
from urllib.parse import quote
from flask import Response, abort

import hide_secrets
import shares
from config import (ARCHIVE_EXT, DATA_DIR, DOCS_DIR, SHARE_CACHE_DIR, SHARE_CACHE_MB, SHARE_PREFIX, SUPPORTED,
                    UPLOAD_DIR, UPLOAD_PREFIX, file_type)
from state import db, hiding_secrets, index_version, log


COPY_RE = re.compile(r"(^copy of\b|[\s_-]+copy(\s*\(\d+\))?$|\s\(\d+\)$|[\s_-]copy\s*\d*$)", re.I)


def looks_like_copy(path):
    """'Chapter 3 - Copy (1).ppt', 'Copy of notes.docx', 'notes (2).pdf' -> 1, else 0."""
    stem = os.path.splitext(path.rsplit("/", 1)[-1])[0].strip()
    return 1 if COPY_RE.search(stem) else 0


# ---------------------------------------------------------------- tags
TAG_SEP = " | "


def clean_tags(text):
    """'CCNA, week 3,  ccna' -> ['CCNA', 'week 3']"""
    out, seen = [], set()
    for t in re.split(r"[,\n|]+", text or ""):
        t = " ".join(t.split())[:50]
        if t and t.lower() not in seen:
            seen.add(t.lower())
            out.append(t)
    return out[:30]


def ancestors(rel):
    """'a/b/c.pdf' -> ['a/', 'a/b/']"""
    parts = rel.split("/")[:-1]
    return ["/".join(parts[:i]) + "/" for i in range(1, len(parts) + 1)]


def own_tags(con, target):
    return [t for (t,) in con.execute("SELECT tag FROM tags WHERE target=? ORDER BY rowid", (target,))]


def tags_for(con, rel):
    """A file's own tags plus the tags of every folder it is in."""
    out = []
    targets = [rel] + ancestors(rel)
    if rel.startswith(UPLOAD_PREFIX + "/"):  # a class's folder tags also apply to uploads filed into it
        targets += ancestors(rel[len(UPLOAD_PREFIX) + 1:])
    for target in targets:
        for t in own_tags(con, target):
            if t.lower() not in (x.lower() for x in out):
                out.append(t)
    return out


def apply_tags(con, target, tags):
    """Replace the tags of a file or folder ('.../') and update the index, in the caller's transaction. -> files changed"""
    con.execute("DELETE FROM tags WHERE target=?", (target,))
    con.executemany("INSERT INTO tags(target, tag) VALUES(?,?)", [(target, t) for t in tags])
    if target.endswith("/"):
        mirror = UPLOAD_PREFIX + "/" + target  # uploads filed into this class folder
        rows = con.execute("SELECT id, path FROM files WHERE substr(path, 1, ?) = ? OR substr(path, 1, ?) = ?",
                           (len(target), target, len(mirror), mirror)).fetchall()
    else:
        rows = con.execute("SELECT id, path FROM files WHERE path=?", (target,)).fetchall()
    for fid, path in rows:
        con.execute("UPDATE docs SET tags=? WHERE rowid=?", (TAG_SEP.join(tags_for(con, path)), fid))
        info = image_info(con, path)
        for (iid,) in con.execute("SELECT id FROM images WHERE fileid=?", (fid,)).fetchall():
            con.execute("UPDATE images_fts SET info=? WHERE rowid=?", (info, iid))
    return len(rows)


def set_tags(target, tags):
    """Replace the tags of a file or folder ('.../') and update the index right away."""
    con = db()
    try:
        with con:
            n = apply_tags(con, target, tags)
    finally:
        con.close()
    log.info("tags for %s: %s", target, ", ".join(tags) or "(none)")
    return n


# ---------------------------------------------------------------- inbox (sorts new files by itself)
# Drop files, folders or .zip files (e.g. a course site's "Download" of a whole module) into
# INBOX_DIR. Each one is read and compared with what is already indexed to work out which
# class it belongs to, then moved into uploads/<class>/<subfolder>, e.g. uploads/CISS 431/slides.
# - An exact copy of something already indexed is not added again (the inbox copy is removed).
# - If the class can't be told apart with confidence, it goes to uploads/Unsorted.
# - Files fetchthing can't search are moved to "Not searchable" inside the inbox, never deleted.
UNSORTED = "Unsorted"


def split_class(path):
    """Indexed path -> (class, folders inside the class). Uploads filed under uploads/<class>/
    belong to that class. 'A/labs/x.pdf' -> ('A', ['labs']); 'uploads/x.pdf' -> ('uploads', [])."""
    parts = path.split("/")[:-1]
    if len(parts) > 1 and parts[0] == UPLOAD_PREFIX:
        parts = parts[1:]
    return (parts[0], parts[1:]) if parts else ("", [])


def split_root(rel):
    """Indexed path -> (folder on disk, path inside it): uploads/..., shares/... or the docs folder."""
    if rel.startswith(UPLOAD_PREFIX + "/"):
        return UPLOAD_DIR, rel[len(UPLOAD_PREFIX) + 1:]
    if rel.startswith(SHARE_PREFIX + "/"):
        return SHARE_CACHE_DIR, rel[len(SHARE_PREFIX) + 1:]   # only what was fetched for viewing
    return DOCS_DIR, rel


def no_secret_file(rel):
    """404 for a file that only holds secrets, while Hide secrets is on."""
    if hiding_secrets() and hide_secrets.secret_file(rel):
        abort(404)


# ---- network share files: listed in share_files, fetched only when needed (see shares.py)
share_cache_used = {}   # cached file -> last time it was opened


def share_of(rel):
    """'shares/<name>/<inner>' -> ((id, name, url, username, password), inner), or (None, None)."""
    parts = rel.split("/", 2)
    if len(parts) < 3 or parts[0] != SHARE_PREFIX:
        return None, None
    con = db()
    try:
        row = con.execute("SELECT id, name, url, username, password FROM shares WHERE name=?", (parts[1],)).fetchone()
    finally:
        con.close()
    return row, parts[2]


def share_listed(rel):
    """(size, mtime) from the share's last complete listing, or None."""
    parts = rel.split("/", 2)
    if len(parts) < 3:
        return None
    con = db()
    try:
        return con.execute("SELECT size, mtime FROM share_files WHERE share=? AND rel=?", (parts[1], parts[2])).fetchone()
    finally:
        con.close()


def share_fetch(rel, dest):
    row, inner = share_of(rel)
    if not row:
        raise shares.ShareError("That share was removed from fetchthing.")
    return shares.fetch(row[2], row[3], row[4], inner, dest)


def share_cached(rel):
    """A local copy of a share file, for viewing: reused if it still matches the listing, else fetched."""
    row, inner = share_of(rel)
    if not row:
        return None
    dest = inside(SHARE_CACHE_DIR, row[1], *inner.split("/"))
    listed = share_listed(rel)
    try:
        st = os.stat(dest)
        fresh = listed and st.st_size == listed[0] and int(st.st_mtime) == int(listed[1])
    except OSError:
        fresh = False
    if not fresh:
        share_fetch(rel, dest)
        trim_share_cache()
    share_cache_used[dest] = time.time()
    return dest


def trim_share_cache():
    """Keep the viewing cache under SHARE_CACHE_MB: drop the files opened longest ago."""
    files = []
    for root, dirs, names in os.walk(SHARE_CACHE_DIR):
        dirs[:] = [d for d in dirs if not d.startswith(".")]   # .indexing/.pictures: files being read right now
        for n in names:
            full = os.path.join(root, n)
            try:
                st = os.stat(full)
            except OSError:
                continue
            files.append((max(share_cache_used.get(full, 0), st.st_ctime), st.st_size, full))
    total, limit = sum(f[1] for f in files), SHARE_CACHE_MB * 1024 * 1024
    for _, size, full in sorted(files):
        if total <= limit:
            break
        try:
            os.remove(full)
            total -= size
            share_cache_used.pop(full, None)
        except OSError:
            pass


def still_there(rel):
    """Is the indexed path rel still a file (in docs, uploads, or a share's last listing)?"""
    if rel.startswith(SHARE_PREFIX + "/"):
        return share_listed(rel) is not None
    base, rel = split_root(rel)
    try:
        return os.path.isfile(inside(base, rel))
    except ValueError:
        return False


def add_tags(target, tags):
    if not tags:
        return
    con = db()
    try:
        existing = own_tags(con, target)
    finally:
        con.close()
    set_tags(target, clean_tags(", ".join(existing + tags)))


# ---------------------------------------------------------------- images (the Images tab)
# Pictures inside slides, Word files and PDFs are pulled out after a file is indexed, in a
# background pass, and made searchable by the words around them: their slide's title, text and
# notes, the paragraphs next to them, their alt text, and the document's name, folder and tags.
# Only copies are stored (thumbnails and a large version, in DATA_DIR/images); documents
# are never changed. Icons, bullets, logos and slide backgrounds are left out.
IMAGE_DIR = os.path.join(DATA_DIR, "images")
HEX_RE = re.compile(r"[0-9a-f]{64}")


def image_paths(digest):
    folder = os.path.join(IMAGE_DIR, digest[:2])
    return os.path.join(folder, digest + ".t.webp"), os.path.join(folder, digest + ".f")


def image_info(con, rel):
    """The document's words that every picture in it is also found by."""
    folder = " / ".join(rel.split("/")[:-1])
    return "%s\n%s\n%s" % (os.path.basename(rel), folder, TAG_SEP.join(tags_for(con, rel)))


def forget_images(con, fid):
    for (iid,) in con.execute("SELECT id FROM images WHERE fileid=?", (fid,)).fetchall():
        con.execute("DELETE FROM images_fts WHERE rowid=?", (iid,))
    con.execute("DELETE FROM images WHERE fileid=?", (fid,))
    con.execute("DELETE FROM image_files WHERE fileid=?", (fid,))


def preview_key(rel, mtime, size):
    """Changes whenever the file changes, so an edited file gets a fresh preview."""
    return hashlib.sha1(("%s|%r|%d" % (rel, mtime, size)).encode()).hexdigest()


_folders = {"version": None, "tree": {}}


def folder_tree():
    """{class: {folders directly in it}} of everything indexed. Kept until the index changes: every page needs it."""
    version = index_version["n"]
    if _folders["version"] != version:
        con = db()
        try:
            paths = [p for (p,) in con.execute("SELECT path FROM files")]
        finally:
            con.close()
        tree = collections.defaultdict(set)
        for p in paths:
            top, inner = split_class(p)
            if top:
                tree[top].update(inner[:1])
        _folders.update(tree=dict(tree), version=version)
    return _folders["tree"]


def classes():
    """Top-level folders (one per class), for the 'search in' picker."""
    return sorted(folder_tree(), key=lambda t: (t in (UPLOAD_PREFIX, UNSORTED), t.lower()))


def doc_count():
    con = db()
    try:
        return con.execute("SELECT count(*) FROM files").fetchone()[0]
    finally:
        con.close()


def inside(base, *parts):
    """Join parts onto base, refusing anything that would land outside base."""
    full = os.path.realpath(os.path.join(base, *parts))
    if os.path.commonpath([full, base]) != base:
        raise ValueError("path outside of " + base)
    return full


def safe_path(rel):
    """Indexed path -> real file: 'uploads/...' in UPLOAD_DIR, the rest in DOCS_DIR. 'shares/...' files
    are fetched from their network share into a small cache (503 if the share can't be reached)."""
    if rel.startswith(SHARE_PREFIX + "/"):
        try:
            full = share_cached(rel)
        except ValueError:
            abort(404)
        except shares.ShareError as e:
            abort(Response("This file is on a network share that can't be reached right now, so it can't be "
                           "opened. Its text is still searchable.\n\n%s\n" % e, 503,
                           {"Content-Type": "text/plain; charset=utf-8"}))
        if not full:
            abort(404)
        return full
    base, rel = split_root(rel)
    try:
        full = inside(base, rel)
    except ValueError:
        abort(404)
    if not os.path.isfile(full):
        abort(404)
    return full


def zip_view_url(rel, n, name):
    """Where a file inside a zip opens: its own viewer if it can be read, else the zip at that file."""
    ext = file_type(name)
    if ext in SUPPORTED and ext not in ARCHIVE_EXT:
        return "/zipview/%s?n=%d" % (quote(rel), n)
    return "/view/%s?page=%d" % (quote(rel), n)


def clean_name(s):
    return re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", s).strip(" .")[:200]


def clean_parts(path):
    """'a/b/../c.pdf' -> ['a', 'b', 'c.pdf'] with unsafe and hidden pieces dropped."""
    parts = [clean_name(p) for p in path.replace("\\", "/").split("/")]
    return [p for p in parts if p and not p.startswith(".")]


def unique(path):
    """Never overwrite: 'notes.pdf' -> 'notes (2).pdf' if it already exists."""
    stem, ext = os.path.splitext(path)
    n = 2
    while os.path.exists(path):
        path = "%s (%d)%s" % (stem, n, ext)
        n += 1
    return path


def human_size(n):
    for unit in ("bytes", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return ("%d %s" if unit == "bytes" else "%.1f %s") % (n, unit)
        n /= 1024


def filing_places(con):
    """'Class' and 'Class/folder' for every class, for 'where should this go' boxes."""
    return sorted({"/".join([c] + inner[:1]) for c, inner in map(split_class, (p for (p,) in con.execute(
        "SELECT path FROM files"))) if c and c != UPLOAD_PREFIX} | {UNSORTED}, key=str.lower)


def nice_date(t):
    """'Dec 25, 2026, 9:36 PM'"""
    t = time.localtime(t or 0)
    return "%s %d, %d, %d:%02d %s" % (time.strftime("%b", t), t.tm_mday, t.tm_year, t.tm_hour % 12 or 12, t.tm_min,
                                      "PM" if t.tm_hour >= 12 else "AM")
