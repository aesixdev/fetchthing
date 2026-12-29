"""The Manage pages: overview, uploads, inbox, scan notes, network shares, pins, reports."""
import collections
import io
import math
import os
import re
import shutil
import sqlite3
import threading
import time
import zipfile
from urllib.parse import quote, urlparse
from flask import Response, abort, flash, jsonify, redirect, render_template, request, send_file

import backup
import scan
import shares
from config import (ADMIN_PASSWORD, DATA_DIR, DB_PATH, DOCS_DIR, INBOX_DIR, MAX_FILE_MB, MAX_UPLOAD_MB,
                    OCR_LANG, PREVIEW_DIR, REINDEX_MINUTES, SCAN_OCR, SHARES_DIR, SHARE_CACHE_DIR, SHARE_PREFIX,
                    SHARE_SYNC_MINUTES, SOFFICE, SUPPORTED, TESSERACT, UPLOAD_DIR, UPLOAD_PREFIX, file_type)
from state import (USES, changes, db, hiding_secrets, password_ok, password_set, set_password, setting, images_status, inbox_status, inbox_tags, log,
                   preview_jobs, recent_logs, set_setting, shares_busy, shares_wake, status, used_for)
from reading import text_len
from library import (UNSORTED, add_tags, clean_name, clean_parts, clean_tags, filing_places, inside, own_tags,
                     set_tags, still_there, unique)
from web import app
from words import norm_word, synonym_cache
from searching import LEARN_CLICKS, OFTEN_HALF_LIFE_DAYS, OFTEN_MIN, SEARCH_LOG, VIEW_BOOST, VIEW_BOOST_MAX
from inbox import SET_ASIDE, as_indexed, photos_into_pdfs, record


# ---------------------------------------------------------------- admin panel
@app.before_request
def guard_admin():
    if not request.path.startswith(("/admin", "/setup")):
        return None
    if password_set():
        auth = request.authorization
        if not auth or not password_ok(auth.password or ""):
            return Response("Login required", 401, {"WWW-Authenticate": 'Basic realm="fetchthing admin"'})
    if request.method == "POST":
        # only accept forms sent from this site's own pages
        origin = request.headers.get("Origin") or request.headers.get("Referer") or ""
        if origin and urlparse(origin).netloc != request.host:
            abort(403)
    return None


def save_zip(storage, dest_parts):
    """Unpack the documents in a zip into uploads, byte for byte. Returns (saved, skipped)."""
    tmp = os.path.join(UPLOAD_DIR, ".incoming-%d.zip" % time.time_ns())
    storage.save(tmp)
    saved, skipped = 0, 0
    try:
        with zipfile.ZipFile(tmp) as z:
            members = [m for m in z.infolist() if not m.is_dir()]
            total_mb = sum(m.file_size for m in members) / 1024 / 1024
            if total_mb > MAX_UPLOAD_MB:
                raise ValueError("it unpacks to %.0f MB, over the %g MB limit" % (total_mb, MAX_UPLOAD_MB))
            for m in members:
                parts = clean_parts(m.filename)
                if not parts or parts[0] == "__MACOSX":
                    continue
                if file_type(parts[-1]) not in SUPPORTED:
                    skipped += 1
                    continue
                dest = unique(inside(UPLOAD_DIR, *dest_parts, *parts))
                os.makedirs(os.path.dirname(dest), exist_ok=True)
                with z.open(m) as src, open(dest, "wb") as out:
                    shutil.copyfileobj(src, out)
                t = time.mktime(m.date_time + (0, 0, -1))  # keep the file's original date
                os.utime(dest, (t, t))
                saved += 1
    finally:
        os.remove(tmp)
    return saved, skipped


def browse(con, folder):
    """What's directly inside a folder ('' = top): (subfolders, files), from the index."""
    prefix = folder + "/" if folder else ""
    sub = collections.Counter()
    files = []
    rows = con.execute("SELECT path, size, mtime, coalesce(problem, partial), hash FROM files WHERE substr(path, 1, ?) = ? ORDER BY path",
                       (len(prefix), prefix)).fetchall()
    hashes = collections.Counter(h for (h,) in con.execute("SELECT hash FROM files WHERE hash IS NOT NULL"))
    for path, size, mtime, problem, digest in rows:
        rest = path[len(prefix):]
        if "/" in rest:
            sub[rest.split("/", 1)[0]] += 1
        else:
            twins = []
            if digest and hashes[digest] > 1:
                twins = [p for (p,) in con.execute("SELECT path FROM files WHERE hash=? AND path<>?", (digest, path))]
            files.append({"path": path, "name": rest, "size": size, "problem": problem,
                          "modified": time.strftime("%Y-%m-%d", time.localtime(mtime)),
                          "tags": own_tags(con, path), "twins": twins})
    folders = [{"name": n, "path": prefix + n, "count": c, "tags": own_tags(con, prefix + n + "/")}
               for n, c in sorted(sub.items(), key=lambda kv: kv[0].lower())]
    return folders, sorted(files, key=lambda f: f["name"].lower())


PROBLEMS_SHOWN = 500       # of each kind, on the Problems page


def problem_count(con):
    return sum(con.execute("SELECT count(*) FROM " + source).fetchone()[0] for _, _, source, _, _ in PROBLEM_KINDS)


# What the Problems page lists: (heading, what it means, where from, columns, can it be opened)
PROBLEM_KINDS = [
    ("Not searchable by contents", "Found by name, folder and tags only.",
     "files WHERE problem IS NOT NULL", "path, problem", True),
    ("Only partly read", "Searchable, but some words in them won't be found.",
     "files WHERE problem IS NULL AND partial IS NOT NULL", "path, partial", True),
    ("Left out", "Not in search at all, not even by name.",
     "skipped", "path, why", False),
    ("Pictures not read", "The text is searchable; their pictures are missing from the Images tab.",
     "files f JOIN image_files i ON i.fileid = f.id WHERE i.problem IS NOT NULL AND f.problem IS NULL",
     "f.path, i.problem", True),
]


def problem_groups(con):
    """Everything that couldn't be read properly, by kind; kinds with nothing in them are left out."""
    groups = []
    for title, note, source, columns, opens in PROBLEM_KINDS:
        rows = con.execute("SELECT %s FROM %s ORDER BY 1 LIMIT %d" % (columns, source, PROBLEMS_SHOWN)).fetchall()
        if rows:
            total = con.execute("SELECT count(*) FROM " + source).fetchone()[0]
            groups.append({"title": title, "note": note, "rows": rows, "total": total, "opens": opens})
    return groups


@app.route("/admin")
def admin():
    tab = request.args.get("tab", "overview")
    if tab not in ("overview", "browse", "upload", "inbox", "pinned", "reports", "problems", "log"):
        tab = "overview"
    folder = request.args.get("path", "").strip("/")
    con = db()
    try:
        problems = problem_groups(con) if tab == "problems" else []
        troubled = problem_count(con)
        count = con.execute("SELECT count(*) FROM files").fetchone()[0]
        dupes = con.execute("SELECT count(*) - count(DISTINCT hash) FROM files WHERE hash IN "
                            "(SELECT hash FROM files WHERE hash IS NOT NULL GROUP BY hash HAVING count(*) > 1)").fetchone()[0]
        acronyms = con.execute("SELECT short, long, count(DISTINCT fileid) n FROM acronyms GROUP BY short, long "
                               "ORDER BY short").fetchall()
        sub, entries = browse(con, folder) if tab == "browse" else ([], [])
        folder_tags = own_tags(con, folder + "/") if folder else []
        filed = con.execute("SELECT id, at, source, dest, note FROM filed ORDER BY id DESC LIMIT 100").fetchall()
        image_count = con.execute("SELECT count(DISTINCT hash) FROM images").fetchone()[0]
        image_docs = con.execute("SELECT count(*) FROM image_files WHERE count > 0").fetchone()[0]
        places = filing_places(con)
        pins = con.execute("SELECT id, words, exact, target, title, note, created FROM pins ORDER BY words, id").fetchall()
        learned = con.execute("SELECT q, path, score, at FROM opens").fetchall() if tab == "pinned" else []
        all_paths = [p for (p,) in con.execute("SELECT path FROM files ORDER BY path")] if tab == "pinned" else []
        synonyms = con.execute("SELECT id, terms FROM synonyms ORDER BY id DESC").fetchall()
        days = request.args.get("days", 30, type=int)
        days = days if days in (7, 30, 365) else 30
        report = search_report(con, days) if tab == "reports" else {}
    finally:
        con.close()
    now = time.time()
    pins = [{"id": i, "words": w, "exact": e, "target": t, "title": ti, "note": n, "created": c,
             "missing": not re.match(r"https?://", t, re.I) and not still_there(t)} for i, w, e, t, ti, n, c in pins]
    learned = sorted(({"q": k, "path": p, "at": time.strftime("%Y-%m-%d", time.localtime(at)),
                       "score": sc * 0.5 ** ((now - at) / (OFTEN_HALF_LIFE_DAYS * 86400))} for k, p, sc, at in learned),
                     key=lambda x: -x["score"])[:200]
    upload_root = UPLOAD_DIR + os.sep
    filed = [{"id": i, "at": at, "source": src, "dest": dest, "note": note,
              # can still be moved: it's an upload that is still where the inbox put it
              "movable": bool(dest) and dest.startswith(UPLOAD_PREFIX + "/") and os.path.exists(
                  os.path.join(upload_root, *dest.split("/")[1:])),
              "folder": dest if dest and os.path.isdir(os.path.join(upload_root, *dest.split("/")[1:]))
              else (dest or "").rsplit("/", 1)[0]}
             for i, at, src, dest, note in filed]
    set_aside_dir = os.path.join(INBOX_DIR, SET_ASIDE)
    set_aside_count = sum(len(fs) for _, _, fs in os.walk(set_aside_dir)) if os.path.isdir(set_aside_dir) else 0
    crumbs = []
    for part in folder.split("/") if folder else []:
        crumbs.append((part, (crumbs[-1][1] + "/" if crumbs else "") + part))
    uploads = []
    for name in sorted(os.listdir(UPLOAD_DIR), key=str.lower):
        if name.startswith("."):
            continue
        full = os.path.join(UPLOAD_DIR, name)
        files, size = 0, 0
        if os.path.isdir(full):
            for root, _, fs in os.walk(full):
                for f in fs:
                    files += 1
                    size += os.path.getsize(os.path.join(root, f))
        else:
            files, size = 1, os.path.getsize(full)
        uploads.append({"name": name, "is_dir": os.path.isdir(full), "files": files,
                        "size": "%.1f MB" % (size / 1024 / 1024)})
    errors_only = request.args.get("errors") == "1"
    logs = [l for l in reversed(recent_logs) if not errors_only or l[1] in ("WARNING", "ERROR")]
    db_mb = sum(os.path.getsize(p) for p in (DB_PATH, DB_PATH + "-wal") if os.path.exists(p)) / 1024 / 1024
    pv = [os.path.join(PREVIEW_DIR, f) for f in os.listdir(PREVIEW_DIR)] if os.path.isdir(PREVIEW_DIR) else []
    previews = {"count": len(pv), "mb": "%.1f" % (sum(os.path.getsize(p) for p in pv) / 1024 / 1024),
                "working": sum(1 for v in list(preview_jobs.values()) if v == "running"),
                "enabled": bool(SOFFICE)}
    return render_template("admin.html", tab=tab, status=status, count=count, problems=problems,
                           hide_secrets=hiding_secrets(), own_password=not ADMIN_PASSWORD and password_set(), last_backup=setting("last_backup"), uploaded=backup.uploads_size(),
                           problem_count=troubled, uploads=uploads, logs=logs,
                           errors_only=errors_only, db_mb="%.1f" % db_mb, previews=previews,
                           folder=folder, crumbs=crumbs, sub=sub, entries=entries, folder_tags=folder_tags,
                           dupes=dupes, acronyms=acronyms, ocr=bool(TESSERACT), ocr_lang=OCR_LANG,
                           docs_dir=DOCS_DIR, max_upload_mb=MAX_UPLOAD_MB,
                           images={"count": image_count, "docs": image_docs, "left": images_status["left"],
                                   "working": images_status["working"]},
                           filed=filed, places=places, inbox_dir=INBOX_DIR, inbox=inbox_status,
                           set_aside=SET_ASIDE, set_aside_count=set_aside_count, unsorted=UNSORTED,
                           pins=pins, learned=learned, all_paths=all_paths, learn_clicks=LEARN_CLICKS,
                           synonyms=[{"id": i, "terms": t.split("|")} for i, t in synonyms],
                           report=report, days=days, search_log=SEARCH_LOG,
                           pin_words=request.args.get("words", ""), syn_words=request.args.get("syn", ""),
                           often_min=OFTEN_MIN, half_life=OFTEN_HALF_LIFE_DAYS,
                           protected=password_set(), interval=REINDEX_MINUTES)


@app.post("/admin/tags")
def admin_tags():
    target = request.form.get("target", "")
    con = db()
    try:
        if target.endswith("/"):
            ok = con.execute("SELECT 1 FROM files WHERE substr(path, 1, ?) = ? LIMIT 1",
                             (len(target), target)).fetchone()
        else:
            ok = con.execute("SELECT 1 FROM files WHERE path=?", (target,)).fetchone()
    finally:
        con.close()
    if not target or not ok:
        abort(404)
    tags = clean_tags(request.form.get("tags", ""))
    n = set_tags(target, tags)
    if target.endswith("/"):
        flash("Tags for folder %s saved (applies to %d file%s)." % (target.rstrip("/"), n, "" if n == 1 else "s"))
    back = request.form.get("back") or "/admin"
    return redirect(back if back.startswith("/") and not back.startswith("//") else "/admin")


@app.post("/admin/secrets")
def admin_secrets():
    on = request.form.get("on") == "1"
    set_setting("hide_secrets", "on" if on else "off")
    log.info("Hide secrets turned %s", "on" if on else "off")
    changes.set()       # the next pass reads every file again
    flash("Hide secrets is %s. fetchthing is reading every file again so search matches; "
          "this takes a few minutes." % ("on" if on else "off"))
    return redirect("/admin")


@app.post("/admin/password")
def admin_password():
    new = request.form.get("new", "")
    if ADMIN_PASSWORD:
        flash("The password is set by ADMIN_PASSWORD in the container's settings. Change it there.")
    elif not password_ok(request.form.get("old", "")):
        flash("Not changed: that isn't the current password.")
    elif len(new) < 8:
        flash("Not changed: the new password needs at least 8 characters.")
    else:
        set_password(new)
        flash("Password changed. Your browser will ask for it.")
    return redirect("/admin")


@app.post("/admin/use")
def admin_use():
    use = request.form.get("use")
    if use not in USES:
        abort(400)
    set_setting("used_for", use)
    flash("Set to %s." % use.capitalize())
    return redirect("/admin")


@app.route("/admin/backup")
def admin_backup():
    """The backup file. A script can fetch it too: curl -u admin:PASSWORD http://server:8080/admin/backup"""
    data = backup.make()
    set_setting("last_backup", time.strftime("%Y-%m-%d"))
    return Response(data, mimetype="application/json", headers={"Cache-Control": "no-store", "Content-Disposition":
                    'attachment; filename="fetchthing-backup-%s.json"' % time.strftime("%Y-%m-%d")})


@app.post("/admin/restore")
def admin_restore():
    f = request.files.get("file")
    if not f or not f.filename:
        flash("Choose a backup file first.")
        return redirect("/admin#backup")
    try:
        for line in backup.restore(f.read(backup.MAX_BYTES + 1)):
            flash(line)
    except backup.BackupError as e:
        flash("Nothing was restored. %s" % e)
    return redirect("/admin#backup")


@app.post("/admin/rescan")
def admin_rescan():
    if request.form.get("full"):
        status["rebuild"] = True
        flash("Rebuilding the index from scratch. Search results will fill back in as files are read.")
    else:
        flash("Rescan started.")
    changes.set()
    return redirect("/admin")


@app.post("/admin/upload")
def admin_upload():
    folder = clean_parts(request.form.get("folder", ""))
    tags = clean_tags(request.form.get("tags", ""))
    auto = request.form.get("auto") and not folder  # hand it to the inbox, which sorts it into a class
    tag_targets = []  # each uploaded file, or each unpacked zip's folder
    saved, skipped, failed = 0, 0, []
    files = [(f, clean_parts(f.filename)) for f in request.files.getlist("files") if f and f.filename]
    files = [(f, parts) for f, parts in files if parts]  # parts keep sub-folders when a whole folder is picked
    is_photo = lambda parts: file_type(parts[-1]) in scan.PHOTO_EXT
    # Loose photos picked together are pages of one thing: they become one PDF.
    batch = "Scanned notes " + time.strftime("%Y-%m-%d %H.%M")
    loose = sum(1 for _, parts in files if len(parts) == 1 and is_photo(parts))
    photo_dir = None  # photos for a chosen folder wait here until they're made into PDFs
    for f, parts in files:
        if is_photo(parts) and (len(parts) == 1 and loose > 1):
            parts = [batch] + parts
        try:
            if is_photo(parts) and not auto:
                photo_dir = photo_dir or os.path.join(UPLOAD_DIR, ".photos-%d" % time.time_ns())
                dest = unique(inside(photo_dir, *parts))
                os.makedirs(os.path.dirname(dest), exist_ok=True)
                f.save(dest)
                continue
            if auto:
                if (not parts[-1].lower().endswith(".zip") and not is_photo(parts)
                        and file_type(parts[-1]) not in SUPPORTED):
                    skipped += 1
                    continue
                dest = unique(inside(INBOX_DIR, *parts))
                os.makedirs(os.path.dirname(dest), exist_ok=True)
                f.save(dest)
                if tags:
                    inbox_tags[os.path.relpath(dest, INBOX_DIR).replace(os.sep, "/").split("/")[0]] = tags
                saved += 1
            elif parts[-1].lower().endswith(".zip"):
                # each zip goes into a folder named after it (inside the chosen folder, if any)
                zip_dir = os.path.splitext(parts[-1])[0] or "upload"
                s, k = save_zip(f, folder + parts[:-1] + [zip_dir])
                saved, skipped = saved + s, skipped + k
                tag_targets.append(UPLOAD_PREFIX + "/" + "/".join(folder + parts[:-1] + [zip_dir]) + "/")
                log.info("upload: unpacked %s (%d documents, %d other files skipped)", parts[-1], s, k)
            elif file_type(parts[-1]) in SUPPORTED:
                dest = unique(inside(UPLOAD_DIR, *folder, *parts))
                os.makedirs(os.path.dirname(dest), exist_ok=True)
                f.save(dest)
                saved += 1
                tag_targets.append(UPLOAD_PREFIX + "/" + os.path.relpath(dest, UPLOAD_DIR).replace(os.sep, "/"))
                log.info("upload: saved %s", os.path.relpath(dest, UPLOAD_DIR).replace(os.sep, "/"))
            else:
                skipped += 1
        except (zipfile.BadZipFile, ValueError, OSError) as e:
            failed.append("%s (%s)" % (parts[-1], e))
            log.error("upload of %s failed: %s", parts[-1], e)
    if photo_dir:
        try:
            for pdf in photos_into_pdfs(photo_dir, batch):
                dest = unique(inside(UPLOAD_DIR, *folder, *clean_parts(os.path.relpath(pdf, photo_dir))))
                os.makedirs(os.path.dirname(dest), exist_ok=True)
                shutil.move(pdf, dest)
                saved += 1
                tag_targets.append(as_indexed(dest))
                log.info("upload: made %s from photos", as_indexed(dest))
        except Exception as e:
            failed.append("photos (%s)" % e)
            log.exception("upload: could not turn photos into a PDF")
        finally:
            shutil.rmtree(photo_dir, ignore_errors=True)
    if tags:
        for target in tag_targets:  # merged with any tags the target already has
            con = db()
            try:
                existing = own_tags(con, target)
            finally:
                con.close()
            set_tags(target, clean_tags(", ".join(existing + tags)))
    msg = "Uploaded %d document%s." % (saved, "" if saved == 1 else "s")
    if auto and saved:
        msg = ("Sent %d item%s to the inbox. They'll be sorted into the right %s in a few seconds: "
               "see the Inbox tab." % (saved, "" if saved == 1 else "s", USES[used_for()]["one"]))
    if tags and saved:
        msg += " Tagged: " + ", ".join(tags) + "."
    if skipped:
        msg += " Skipped %d file%s of a type fetchthing can't search." % (skipped, "" if skipped == 1 else "s")
    if failed:
        msg += " Failed: " + "; ".join(failed)
    flash(msg)
    changes.set()
    return redirect("/admin?tab=upload")


@app.post("/admin/move")
def admin_move():
    """Move something the inbox filed (a file or a folder in uploads) to another class/folder."""
    src = request.form.get("path", "")
    to = clean_parts(request.form.get("to", ""))
    if not src.startswith(UPLOAD_PREFIX + "/") or not to:
        abort(400)
    try:
        full = inside(UPLOAD_DIR, *clean_parts(src[len(UPLOAD_PREFIX) + 1:]))
        dest = unique(inside(UPLOAD_DIR, *to, os.path.basename(full)))
    except ValueError:
        abort(400)
    if full == UPLOAD_DIR or not os.path.exists(full):
        flash("%s isn't there any more." % src)
        return redirect("/admin?tab=inbox")
    if os.path.commonpath([dest, full]) == full:
        flash("Can't move a folder into itself.")
        return redirect("/admin?tab=inbox")
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    shutil.move(full, dest)
    parent = os.path.dirname(full)  # tidy up folders the move emptied
    while parent != UPLOAD_DIR and not os.listdir(parent):
        os.rmdir(parent)
        parent = os.path.dirname(parent)
    new = as_indexed(dest)
    con = db()
    try:
        with con:
            con.execute("UPDATE filed SET dest=?, note=? WHERE dest=?", (new, "moved by you", src))
    finally:
        con.close()
    log.info("moved %s -> %s", src, new)
    flash("Moved to %s." % new)
    changes.set()
    return redirect("/admin?tab=inbox")


@app.post("/admin/delete")
def admin_delete():
    name = request.form.get("name", "")
    try:
        full = inside(UPLOAD_DIR, clean_name(name))
    except ValueError:
        abort(400)
    if full == UPLOAD_DIR or not os.path.exists(full):
        abort(404)
    if os.path.isdir(full):
        shutil.rmtree(full)
    else:
        os.remove(full)
    log.info("upload: deleted %s", name)
    flash("Deleted %s from uploads." % name)
    changes.set()
    return redirect("/admin?tab=upload")


# ---------------------------------------------------------------- Scan notes
# Photos of paper pages -> one clean, searchable PDF. Each photo is sent as soon as it's taken and
# kept in DATA_DIR/scans/<session>/ while you work; the page keeps the order, crop and rotation
# (in the browser, so a phone reloading the tab after using the camera loses nothing).
# Saving builds the PDF in the background and files it, then the photos are deleted.
SCAN_DIR = os.path.join(DATA_DIR, "scans")
SCAN_ID = re.compile(r"^[0-9a-f]{16,32}$")
SCAN_KEEP_DAYS = 3        # unsaved scans are cleared after this long
scan_jobs = {}            # job id -> progress, for the page to show
scan_one_at_a_time = threading.Semaphore(1)  # reading text is heavy: don't swamp a small server


def scan_folder(sid, create=False):
    if not SCAN_ID.match(sid or ""):
        abort(404)
    d = os.path.join(SCAN_DIR, sid)
    if create:
        os.makedirs(d, exist_ok=True)
        os.utime(d)
    elif not os.path.isdir(d):
        abort(404)
    return d


def scan_photo(sid, pid, kind=""):
    if not SCAN_ID.match(pid or ""):
        abort(404)
    p = os.path.join(scan_folder(sid), pid + kind + ".jpg")
    if not os.path.isfile(p):
        abort(404)
    return p


def scan_corners(value):
    """'x1,y1,...,x4,y4' (fractions of the photo) -> [[x, y]] * 4, or the whole photo."""
    try:
        v = [min(1.0, max(0.0, float(x))) for x in (value or "").split(",")]
    except ValueError:
        return scan.FULL
    return [v[i:i + 2] for i in range(0, 8, 2)] if len(v) == 8 else scan.FULL


def tidy_scans():
    if not os.path.isdir(SCAN_DIR):
        return
    for name in os.listdir(SCAN_DIR):
        d = os.path.join(SCAN_DIR, name)
        if time.time() - os.path.getmtime(d) > SCAN_KEEP_DAYS * 86400:
            shutil.rmtree(d, ignore_errors=True)


# ---------------------------------------------------------------- network shares
@app.route("/admin/shares")
def admin_shares():
    con = db()
    try:
        rows = con.execute("SELECT id, name, url, username, added, last_try, last_ok, status, files, bytes "
                           "FROM shares ORDER BY name").fetchall()
        troubled = problem_count(con)
    finally:
        con.close()
    fmt = lambda t: time.strftime("%Y-%m-%d %H:%M", time.localtime(t)) if t else "never"
    items = [{"id": i, "name": n, "url": u, "user": us or "", "last_ok": fmt(ok), "last_try": fmt(tr),
              "status": st or "waiting for the first copy", "files": f or 0,
              "mb": "%.1f" % ((b or 0) / 1024 / 1024), "busy": i in shares_busy,
              "offline": (st or "").startswith(("offline", "error"))}
             for i, n, u, us, ad, tr, ok, st, f, b in rows]
    return render_template("shares.html", shares=items, protected=password_set(),
                           available=shares.smbclient is not None, interval=SHARE_SYNC_MINUTES,
                           max_mb=MAX_FILE_MB, problem_count=troubled, tab="shares")


def share_form():
    url = request.form.get("url", "").strip()
    user = request.form.get("username", "").strip()
    pw = request.form.get("password", "")
    sid = request.form.get("id", type=int)
    if sid and not pw:           # editing: a blank password keeps the saved one
        con = db()
        try:
            row = con.execute("SELECT password FROM shares WHERE id=?", (sid,)).fetchone()
        finally:
            con.close()
        pw = row[0] if row else ""
    return sid, url, user, pw


@app.post("/admin/shares/test")
def admin_shares_test():
    _, url, user, pw = share_form()
    try:
        names, total = shares.test(url, user, pw)
    except shares.ShareError as e:
        return {"ok": False, "error": str(e)}
    return {"ok": True, "entries": names, "total": total}


@app.post("/admin/shares/save")
def admin_shares_save():
    if not password_set():
        flash("Set a Manage password first (ADMIN_PASSWORD): without it, anyone on the network could open this page.")
        return redirect("/admin/shares")
    sid, url, user, pw = share_form()
    name = shares.slug(request.form.get("name", "")) or shares.default_name(url)
    if not name:
        flash("Give the share a name.")
        return redirect("/admin/shares")
    try:
        shares.test(url, user, pw)      # only save a login that works
    except shares.ShareError as e:
        flash("Not saved: %s" % e)
        return redirect("/admin/shares")
    con = db()
    try:
        with con:
            if sid:
                old = con.execute("SELECT name FROM shares WHERE id=?", (sid,)).fetchone()
                con.execute("UPDATE shares SET name=?, url=?, username=?, password=?, status=NULL WHERE id=?",
                            (name, url, user, pw, sid))
                if old and old[0] != name:     # renamed: its files move to shares/<new name>/
                    con.execute("UPDATE share_files SET share=? WHERE share=?", (name, old[0]))
                    shutil.rmtree(os.path.join(SHARE_CACHE_DIR, old[0]), ignore_errors=True)
                    changes.set()
            else:
                con.execute("INSERT INTO shares(name, url, username, password, added) VALUES(?,?,?,?,?)",
                            (name, url, user, pw, time.time()))
    except sqlite3.IntegrityError:
        flash("There's already a share called %s." % name)
        return redirect("/admin/shares")
    finally:
        con.close()
    shares.forget(url)                  # sign in again with what was just saved
    log.info("share %s saved (%s)", name, url)
    shares_wake.set()
    flash("Saved %s. fetchthing is listing its searchable files and reading their text now; they appear "
          "in search under %s/%s/ as they're read." % (name, SHARE_PREFIX, name))
    return redirect("/admin/shares")


@app.post("/admin/shares/<int:sid>/sync")
def admin_shares_sync(sid):
    shares_wake.set()
    flash("Checking the shares for changes now.")
    return redirect("/admin/shares")


@app.post("/admin/shares/<int:sid>/delete")
def admin_shares_delete(sid):
    con = db()
    try:
        row = con.execute("SELECT name FROM shares WHERE id=?", (sid,)).fetchone()
        with con:
            con.execute("DELETE FROM shares WHERE id=?", (sid,))
            if row:
                con.execute("DELETE FROM share_files WHERE share=?", (row[0],))
    finally:
        con.close()
    if row:
        shutil.rmtree(os.path.join(SHARE_CACHE_DIR, row[0]), ignore_errors=True)
        shutil.rmtree(os.path.join(SHARES_DIR, row[0]), ignore_errors=True)
        changes.set()            # the index forgets its files on the next pass
        log.info("share %s removed", row[0])
        flash("Removed %s from search. Nothing on the share itself was touched." % row[0])
    return redirect("/admin/shares")


@app.route("/admin/scan")
def scan_page():
    tidy_scans()
    con = db()
    try:
        places = filing_places(con)
    finally:
        con.close()
    return render_template("scan.html", tab="scan", places=places, ocr=bool(TESSERACT), ocr_default=SCAN_OCR,
                           autocrop=scan.cv2 is not None, protected=password_set())


@app.post("/admin/scan/<sid>/add")
def scan_add(sid):
    f = request.files.get("photo")
    if not f:
        return jsonify(error="no photo was sent"), 400
    folder = scan_folder(sid, create=True)
    pid = os.urandom(8).hex()
    try:
        img = scan.load(f.stream)
    except Exception as e:
        log.warning("scan: could not open %s: %s", f.filename, e)
        return jsonify(error="%s isn't a photo fetchthing can open" % (f.filename or "That file")), 400
    img.save(os.path.join(folder, pid + ".jpg"), quality=92)
    view = img.copy()
    view.thumbnail((1600, 1600))
    view.save(os.path.join(folder, pid + ".view.jpg"), quality=85)
    corners, found = scan.detect(img)
    return jsonify(id=pid, corners=corners, found=found, w=img.width, h=img.height)


@app.route("/admin/scan/<sid>/list")
def scan_list(sid):
    folder = scan_folder(sid)
    return jsonify(ids=[n[:-4] for n in os.listdir(folder) if n.endswith(".jpg") and n.count(".") == 1])


@app.route("/admin/scan/<sid>/<pid>/photo.jpg")
def scan_view(sid, pid):
    return send_file(scan_photo(sid, pid, ".view"), mimetype="image/jpeg", max_age=86400)


@app.route("/admin/scan/<sid>/<pid>/page.jpg")
def scan_preview(sid, pid):
    """The finished page as it will look, small, with the given crop, rotation and look."""
    size = min(1600, max(100, request.args.get("s", 600, type=int)))
    mode = request.args.get("m") if request.args.get("m") in scan.MODES else "clean"
    src = scan_photo(sid, pid, ".view" if size <= 1000 else "")
    page = scan.render(scan.load(src), scan_corners(request.args.get("c")), request.args.get("r", 0, type=int),
                       mode, long_side=size)
    buf = io.BytesIO()
    page.save(buf, "JPEG", quality=82)
    buf.seek(0)
    return send_file(buf, mimetype="image/jpeg", max_age=86400)


@app.post("/admin/scan/<sid>/<pid>/delete")
def scan_delete(sid, pid):
    for kind in ("", ".view"):
        try:
            os.remove(scan_photo(sid, pid, kind))
        except Exception:
            pass
    return jsonify(ok=True)


@app.post("/admin/scan/<sid>/save")
def scan_save(sid):
    folder = scan_folder(sid)
    data = request.get_json(silent=True) or {}
    pages = []
    for p in data.get("pages") or []:
        path = scan_photo(sid, str(p.get("id", "")))
        corners = scan_corners(",".join(str(x) for pt in (p.get("c") or []) for x in (pt if isinstance(pt, list) else [pt])))
        pages.append((path, corners, int(p.get("r") or 0)))
    if not pages:
        return jsonify(error="Add at least one page first."), 400
    name = clean_name(str(data.get("name") or ""))
    if name.lower().endswith(".pdf"):
        name = name[:-4].strip()
    if not name:
        return jsonify(error="Give it a name: it's what you'll search for."), 400
    ocr = bool(data.get("ocr")) and bool(TESSERACT)
    place = clean_parts(str(data.get("place") or ""))
    mode = data.get("mode") if data.get("mode") in scan.MODES else "clean"
    tags = clean_tags(str(data.get("tags") or ""))
    jid = os.urandom(8).hex()
    scan_jobs[jid] = {"state": "waiting", "msg": "Waiting for another scan to finish…", "done": 0,
                      "total": len(pages), "started": time.time()}
    threading.Thread(target=scan_job, args=(jid, folder, pages, name, place, mode, tags, ocr), daemon=True).start()
    return jsonify(job=jid)


def scan_job(jid, folder, pages, name, place, mode, tags, ocr):
    job = scan_jobs[jid]
    try:
        with scan_one_at_a_time:
            job["state"] = "working"
            images = []
            for i, (path, corners, rotate) in enumerate(pages):
                job["msg"] = "Cleaning up page %d of %d…" % (i + 1, len(pages))
                images.append(scan.render(scan.load(path), corners, rotate, mode))

            def progress(done, total):
                job["done"] = done
                job["msg"] = ("Reading the text on page %d of %d…" if ocr else "Adding page %d of %d…") % (
                    min(done + 1, total), total) if done < total else "Saving…"
            if place:
                dest = unique(inside(UPLOAD_DIR, *place, name + ".pdf"))
            else:  # the inbox sorts it, by the text just read
                dest = unique(inside(INBOX_DIR, name + ".pdf"))
                if tags:
                    inbox_tags[os.path.basename(dest)] = tags
            text = scan.build_pdf(images, dest, name, TESSERACT if ocr else None, OCR_LANG, progress)
        n = len(pages)
        if place:
            rel = as_indexed(dest)
            add_tags(rel, tags)
            record(name + ".pdf", rel, "scanned %d page%s" % (n, "" if n == 1 else "s"))
            job["view"] = "/view/" + quote(rel)
            job["msg"] = "Saved %d page%s to %s." % (n, "" if n == 1 else "s", rel)
        else:
            job["msg"] = "Saved %d page%s. The inbox is sorting it into the right %s now." % (
                n, "" if n == 1 else "s", USES[used_for()]["one"])
            job["inbox"] = True
        if ocr and text_len(text) < 15:
            job["note"] = "No text could be read on these pages. Search for it by its name, folder or tags."
        job["state"] = "done"
        changes.set()
        shutil.rmtree(folder, ignore_errors=True)
        log.info("scan: saved %s (%d page%s)", dest, n, "" if n == 1 else "s")
    except Exception as e:
        log.exception("scan: could not save %s", name)
        job.update(state="failed", msg="Couldn't make the PDF: %s. Your pages are still here; try again." % (
            str(e) or type(e).__name__))


@app.route("/admin/scan/job/<jid>")
def scan_job_status(jid):
    job = scan_jobs.get(jid)
    if not job:
        abort(404)
    for old in [k for k, v in scan_jobs.items() if time.time() - v["started"] > 3600]:
        del scan_jobs[old]
    return jsonify({k: v for k, v in job.items() if k != "started"})


@app.post("/admin/pins/add")
def admin_pin_add():
    words = " ".join(sorted({norm_word(w) for w in re.findall(r"\w+", request.form.get("words", ""))}))
    target = request.form.get("target", "").strip()
    if not words or not target:
        flash("A pin needs search words and a result.")
        return redirect("/admin?tab=pinned")
    if not re.match(r"https?://", target, re.I):
        target = target.strip("/")
        if not still_there(target):
            flash("%s isn't one of your documents. Pick one from the list, or give a web link (https://...)." % target)
            return redirect("/admin?tab=pinned")
    con = db()
    try:
        with con:
            con.execute("INSERT INTO pins(words, exact, target, title, note, created) VALUES(?,?,?,?,?,?)",
                        (words, 1 if request.form.get("exact") else 0, target,
                         request.form.get("title", "").strip()[:200], request.form.get("note", "").strip()[:500],
                         time.strftime("%Y-%m-%d")))
    finally:
        con.close()
    flash("Pinned. Search for \u201c%s\u201d to see it at the top." % words)
    return redirect("/admin?tab=pinned")


@app.post("/admin/pins/delete")
def admin_pin_delete():
    con = db()
    try:
        with con:
            con.execute("DELETE FROM pins WHERE id = ?", (request.form.get("id", type=int),))
    finally:
        con.close()
    flash("Pin removed.")
    return redirect("/admin?tab=pinned")


@app.post("/admin/opens/forget")
def admin_opens_forget():
    con = db()
    try:
        with con:
            if request.form.get("all"):
                con.execute("DELETE FROM opens")
            else:
                con.execute("DELETE FROM opens WHERE q = ? AND path = ?", (request.form.get("q", ""), request.form.get("path", "")))
    finally:
        con.close()
    flash("Forgotten.")
    return redirect("/admin?tab=pinned")


def search_report(con, days):
    since = time.time() - days * 86400
    total, distinct, none = con.execute(
        "SELECT count(*), count(DISTINCT key), coalesce(sum(results = 0), 0) FROM searches WHERE at >= ?", (since,)).fetchone()

    def grouped(where, limit):
        rows = con.execute(
            "SELECT key, count(*) n, max(at), avg(results), "
            "(SELECT s2.q FROM searches s2 WHERE s2.key = s.key AND s2.at >= ? GROUP BY s2.q ORDER BY count(*) DESC LIMIT 1), "
            "(SELECT s3.fixed FROM searches s3 WHERE s3.key = s.key AND s3.fixed IS NOT NULL ORDER BY s3.at DESC LIMIT 1) "
            "FROM searches s WHERE at >= ? %s GROUP BY key ORDER BY n DESC, max(at) DESC LIMIT ?" % where,
            (since, since, limit)).fetchall()
        return [{"q": q or k, "n": n, "last": time.strftime("%Y-%m-%d", time.localtime(at)),
                 "results": int(round(r or 0)), "fixed": f} for k, n, at, r, q, f in rows]
    per_day = con.execute("SELECT date(at, 'unixepoch', 'localtime') d, count(*) FROM searches WHERE at >= ? "
                          "GROUP BY d ORDER BY d", (since,)).fetchall()
    now = time.time()
    opened = sorted(((sc * 0.5 ** ((now - at) / (OFTEN_HALF_LIFE_DAYS * 86400)), p, tot, at)
                     for p, sc, at, tot in con.execute("SELECT path, score, at, total FROM views")), reverse=True)[:30]
    return {"opened": [{"path": p, "name": p.rsplit("/", 1)[-1], "score": sc, "total": tot,
                        "boost": min(VIEW_BOOST_MAX, 1 + VIEW_BOOST * math.log1p(sc)) if VIEW_BOOST and sc >= OFTEN_MIN - 0.05 else 1,
                        "last": time.strftime("%Y-%m-%d", time.localtime(at))} for sc, p, tot, at in opened],
            "total": total, "distinct": distinct, "none": none,
            "none_pct": int(round(100.0 * none / total)) if total else 0,
            "top": grouped("", 50), "missing": grouped("AND results = 0", 50),
            "few": [r for r in grouped("AND results BETWEEN 1 AND 2", 30)],
            "per_day": per_day, "busiest": max([n for _, n in per_day] or [1])}


@app.post("/admin/searches/forget")
def admin_searches_forget():
    con = db()
    try:
        with con:
            con.execute("DELETE FROM searches")
    finally:
        con.close()
    flash("The search log is cleared.")
    return redirect("/admin?tab=reports")


@app.post("/admin/synonyms/add")
def admin_synonyms_add():
    terms = []
    for t in re.split(r"[,;\n=]+", request.form.get("terms", "")):
        t = " ".join(re.findall(r"[\w-]+", t.lower()))
        if t and t not in terms and len(t.split()) <= 4:
            terms.append(t)
    if len(terms) < 2:
        flash("Give two or more words or phrases that mean the same, with commas between them.")
        return redirect("/admin?tab=pinned")
    con = db()
    try:
        with con:
            con.execute("INSERT INTO synonyms(terms) VALUES(?)", ("|".join(terms[:12]),))
    finally:
        con.close()
    synonym_cache["groups"] = None
    flash("Searching for any of %s now finds all of them." % ", ".join("\u201c%s\u201d" % t for t in terms[:12]))
    return redirect("/admin?tab=pinned#synonyms")


@app.post("/admin/synonyms/delete")
def admin_synonyms_delete():
    con = db()
    try:
        with con:
            con.execute("DELETE FROM synonyms WHERE id = ?", (request.form.get("id", type=int),))
    finally:
        con.close()
    synonym_cache["groups"] = None
    return redirect("/admin?tab=pinned#synonyms")


@app.errorhandler(413)
def too_big(_):
    flash("That upload is bigger than the %g MB limit (MAX_UPLOAD_MB)." % MAX_UPLOAD_MB)
    return redirect("/admin?tab=upload")
