"""The indexer: finds new and changed files and makes them searchable."""
import collections
import os
import shutil
import threading
import time
import types
from concurrent.futures import FIRST_COMPLETED, wait
from concurrent.futures.process import BrokenProcessPool

import hide_secrets
import noise
import shares
from config import (DOCS_DIR, HTML_EXT, INDEX_WORKERS, MAX_FILE_MB, REINDEX_MINUTES, SHARE_CACHE_DIR,
                    SHARE_PREFIX, SUPPORTED, TEXT_EXT, UPLOAD_DIR, UPLOAD_PREFIX, file_type, hidden_name)
from state import (changes, db, hiding_secrets, images_wake, index_version, log, set_setting, setting, status,
                   writers)
from reading import PDF_READER
from readers import Readers, read_document
from library import TAG_SEP, forget_images, preview_key, share_fetch, tags_for
from words import in_file
from previews import cleanup_covers, cleanup_previews
from searching import build_vocab, count_words, forget_words, start_words


# ---------------------------------------------------------------- indexing
def all_files():
    """Yield (indexed path, full path) for every supported file in docs and uploads, then
    (indexed path, (size, mtime)) for every file in the network shares' last complete listings."""
    roots = [("", DOCS_DIR), (UPLOAD_PREFIX + "/", UPLOAD_DIR)]
    secrets_off = not hiding_secrets()
    for prefix, base in roots:
        ignores = noise.Ignores()
        for root, dirs, files in os.walk(base):
            here = os.path.relpath(root, base).replace(os.sep, "/").strip(".")
            if noise.VENV_MARK in files:         # a Python virtual environment: installed code, not yours
                dirs[:] = []
                continue
            if noise.IGNORE_FILE in files:
                ignores.add(here, noise.read_small(os.path.join(root, noise.IGNORE_FILE)))
            dirs[:] = [d for d in dirs if not d.startswith(".") and not noise.skip_dir(d)
                       and not ignores.hit((here + "/" + d).lstrip("/"), True)]
            if prefix == "" and root == base and SHARE_PREFIX in dirs:
                dirs.remove(SHARE_PREFIX)        # that name is the network shares' folder
            if prefix == "" and root == base and UPLOAD_PREFIX in dirs:
                dirs.remove(UPLOAD_PREFIX)
                if not status.get("warned_clash"):
                    status["warned_clash"] = True
                    log.warning("docs folder '%s' is skipped: that name is used for uploads. "
                                "Rename it to include it in search.", UPLOAD_PREFIX)
            for name in files:
                ext = file_type(name)
                if ext in SUPPORTED and not hidden_name(name) and not name.endswith(".part"):
                    inner = (here + "/" + name).lstrip("/")
                    if noise.skip_file(inner) or ignores.hit(inner, False):
                        continue
                    if not secrets_off and hide_secrets.secret_file(inner):
                        continue
                    yield prefix + inner, os.path.join(root, name)
    con = db()
    try:
        listed = con.execute("SELECT f.share, f.rel, f.size, f.mtime FROM share_files f "
                             "JOIN shares s ON s.name = f.share ORDER BY f.share, f.rel").fetchall()
    finally:
        con.close()
    for share, rel, size, mtime in listed:
        if not secrets_off and hide_secrets.secret_file(rel):
            continue
        yield "%s/%s/%s" % (SHARE_PREFIX, share, rel), (size, mtime)


QUICK_EXT = TEXT_EXT | HTML_EXT       # read right here: handing them to a reader would take longer
QUICK_BYTES = 1024 * 1024
COST = {".pdf": 1.0, ".zip": 1.0, ".xlsx": 3.0, ".xls": 3.0}   # how slow a kind of file is for its size


def reading_cost(rel, size):
    """Roughly how long a file takes to read, to read the quick ones first. Office files are mostly pictures."""
    return size * COST.get(file_type(rel), 0.2)


class Batch:
    """Saves files to the index a moment's worth at a time. Waiting for the disk after every
    file took half the time for small ones. After a crash, the unsaved ones are read again."""
    SECONDS, MOST = 0.5, 5.0

    def __init__(self, con):
        self.con, self.saved, self.every = con, time.time(), self.SECONDS
        # Don't wait for the disk at every save: a power cut can lose the last few, never the index itself, and
        # what's lost is read again. Only for this connection: tags, pins and settings are always safely written.
        con.execute("PRAGMA synchronous=NORMAL")
        con.execute("PRAGMA wal_autocheckpoint=8000")    # move saved pages into the index file every 32 MB, not 4

    def save(self):
        if self.con.in_transaction:
            started = time.time()
            self.con.commit()
            index_version["n"] += 1
            # a slow disk: save less often, so most of the time goes into reading files
            self.every = min(self.MOST, max(self.SECONDS, 4 * (time.time() - started)))
        self.saved = time.time()

    def file_done(self):
        if writers["waiting"]:                  # a page wants to save something: let it go first
            self.save()
            give_up = time.time() + 2
            while writers["waiting"] and time.time() < give_up:
                time.sleep(0.001)
        elif time.time() - self.saved > self.every:
            self.save()


def store(con, rel, st, old, got):
    """Put what was read from one file into the index, replacing what was there: all of it or nothing.
    It's saved to disk by the Batch it's part of."""
    name, was = os.path.basename(rel), None
    if not con.in_transaction:
        con.execute("BEGIN IMMEDIATE")
    con.execute("SAVEPOINT one_file")
    try:
        if old:
            was = con.execute("SELECT title, body FROM docs WHERE rowid=?", (old[0],)).fetchone()
        if old:
            con.execute("DELETE FROM pages WHERE fileid=?" + in_file(con, old[0]), (old[0],))
            con.execute("DELETE FROM page_rows WHERE fileid=?", (old[0],))
            for table, col in (("docs", "rowid"), ("acronyms", "fileid")):
                con.execute("DELETE FROM %s WHERE %s=?" % (table, col), (old[0],))
            forget_images(con, old[0])
            con.execute("UPDATE files SET mtime=?, size=?, problem=?, partial=?, hash=?, reread=0 WHERE id=?",
                        (st.st_mtime, st.st_size, got["problem"], got["partial"], got["digest"], old[0]))
            fid = old[0]
        else:
            fid = con.execute("INSERT INTO files(path, mtime, size, problem, partial, hash) VALUES(?,?,?,?,?,?)",
                              (rel, st.st_mtime, st.st_size, got["problem"], got["partial"], got["digest"])).lastrowid
        # folder names are searchable keywords too, e.g. "class" for school/class/notes.pdf
        folder = " / ".join(rel.split("/")[:-1])
        con.execute("INSERT INTO docs(rowid, title, body, folder, tags) VALUES(?,?,?,?,?)",
                    (fid, name, got["text"], folder, TAG_SEP.join(tags_for(con, rel))))
        before = con.execute("SELECT coalesce(max(rowid), 0) FROM pages").fetchone()[0]
        con.executemany("INSERT INTO pages(body, fileid, page) VALUES(?,?,?)",
                        [(t, fid, n) for n, t in got["parts"] if n and t.strip()])
        after = con.execute("SELECT coalesce(max(rowid), 0) FROM pages").fetchone()[0]
        if after == before:                  # no pages (a config, code): remember that, or finding out reads them all
            con.execute("INSERT OR REPLACE INTO page_rows VALUES(?,0,-1)", (fid,))
        elif con.execute(                    # all new rows are this file's: remember where they are
                "SELECT count(*) FROM pages WHERE rowid BETWEEN ? AND ? AND fileid = ?",
                (before + 1, after, fid)).fetchone()[0] == after - before:
            con.execute("INSERT OR REPLACE INTO page_rows VALUES(?,?,?)", (fid, before + 1, after))
        con.executemany("INSERT INTO acronyms(fileid, short, long) VALUES(?,?,?)",
                        [(fid, s, l) for s, l in got["acronyms"]])
    except BaseException:
        con.execute("ROLLBACK TO one_file")
        con.execute("RELEASE one_file")
        raise
    con.execute("RELEASE one_file")
    count_words(was, (name, got["text"]))
    if got["problem"]:
        log.warning("%s: %s", rel, got["problem"])
    elif got["partial"]:
        log.warning("indexed %s, but only partly: %s", rel, got["partial"])
    else:
        log.info("indexed %s", rel)


def is_quick(t):
    return file_type(t[0]) in QUICK_EXT and t[2].st_size <= QUICK_BYTES


def read_and_store(con, todo, hide, before=0):
    """Read every (path, full path or None for a share, stat, old row) in todo and index it -> how many.
    Small text files are read here; the rest go to the readers, quickest first, a few at a time.
    before: how many this pass has already done."""
    todo.sort(key=lambda t: (reading_cost(t[0], t[2].st_size), t[0]))
    quick, slow = collections.deque(), collections.deque()
    for t in todo:
        (quick if is_quick(t) or INDEX_WORKERS < 1 else slow).append(t)
    done, number, running, readers = 0, 0, {}, Readers(max(1, min(INDEX_WORKERS, len(slow))))
    if con.in_transaction:
        con.commit()                            # (the disk setting can't change halfway through a save)
    batch = Batch(con)
    offline = set()                             # shares that couldn't be reached: not tried again in this pass

    def job(t):
        """What to read for t: (arguments for read_document, temporary copy to delete or None), or None."""
        nonlocal number
        rel, full, st, _ = t
        ext, temporary = file_type(rel), None
        if full is None:                        # read it once from the share, keep only its text
            share = rel.split("/", 2)[1]
            if share in offline:
                return None
            number += 1
            batch.save()                        # nothing else can save while a batch is open: not during a download
            full = temporary = os.path.join(SHARE_CACHE_DIR, ".indexing", "file%d%s" % (number, ext))
            try:
                share_fetch(rel, full)
            except shares.ShareOffline as e:    # finding that out takes seconds, and it's the same for every file
                offline.add(share)
                log.warning("share %s: its new and changed files wait until it's back (%s)", share, e)
                return None
            except (shares.ShareError, ValueError) as e:
                log.warning("%s: not read this time (%s); kept as it was", rel, e)
                return None                    # an older version stays searchable
        return (full, ext, preview_key(rel, st.st_mtime, st.st_size), rel, hide), temporary

    def finish(t, got, temporary):
        nonlocal done
        if temporary:
            try:
                os.remove(temporary)
            except OSError:
                pass
        store(con, t[0], t[2], t[3], got)
        done += 1
        batch.file_done()

    def show(now=None):
        names = [t[0] for t, _, _ in running.values()] + ([now] if now else [])
        status.update(done=before + done, left=len(quick) + len(slow) + len(names), current=", ".join(names))

    try:
        while quick or slow or running:
            while slow and len(running) < readers.count + 1:   # one waiting, so no reader sits idle
                t = slow.popleft()
                made = job(t)
                if made:
                    running[readers.submit(*made[0])] = (t, *made)
            for _ in range(min(20, len(quick))):
                t = quick.popleft()
                show(t[0])
                if t[2].st_size > QUICK_BYTES or INDEX_WORKERS < 1:   # may take a while
                    batch.save()
                made = job(t)
                if made:
                    finish(t, read_document(*made[0]), made[1])
            show()
            if not quick:
                batch.save()
            ready, _ = wait(running, timeout=0 if quick else None, return_when=FIRST_COMPLETED)
            retry = []
            for future in ready:
                t, args, temporary = running.pop(future)
                try:
                    finish(t, future.result(), temporary)
                except BrokenProcessPool:
                    retry.append((t, args, temporary))
            if retry:        # a reader crashed, which stops them all: read those again, one by one
                retry += running.values()
                running.clear()
                for t, args, temporary in retry:
                    show(t[0])
                    batch.save()
                    finish(t, readers.alone(*args), temporary)
    finally:
        batch.save()
        readers.close()
        status.update(current="", left=0)
    return done


def known_files(con):
    return con.execute("SELECT 1 FROM files LIMIT 1").fetchone() is not None


FIRST_FILES, FIRST_SECONDS = 500, 3       # small files found so far are indexed this often while looking for more


def index_once():
    status.update(indexing=True, looking=True, done=0, left=0, current="")
    started = time.time()
    con = db()
    if status["rebuild"]:
        status["rebuild"] = False
        with con:
            for table in ("docs", "files", "pages", "page_rows", "acronyms", "images", "images_fts", "image_files"):
                con.execute("DELETE FROM " + table)
        log.info("index cleared, rebuilding from scratch")
    hide = hiding_secrets()
    want = "on, rules %d" % hide_secrets.RULES if hide else "off"
    if setting("secrets_indexed") != want:   # the switch changed (or first run): read every file again
        with con:
            con.execute("UPDATE files SET reread=1")
        set_setting("secrets_indexed", want)
        if known_files(con):
            log.info("Hide secrets is %s: reading every file again", want)
    if setting("pdf_reader") != PDF_READER:  # read by an older version of fetchthing
        with con:
            con.execute("UPDATE files SET reread=1 WHERE lower(path) LIKE '%.pdf' OR lower(path) LIKE '%.zip'")
        set_setting("pdf_reader", PDF_READER)
    known = {p: (i, m, s, r) for i, p, m, s, r in con.execute("SELECT id, path, mtime, size, reread FROM files")}
    if not known:
        start_words()                            # counted as the files come in
    seen, todo, skipped = set(), [], []
    early, changed, last = [], 0, time.time()    # early: small files, read before everything has been found
    for rel, full in all_files():
        remote = isinstance(full, tuple)        # a network share file: (size, mtime) from its listing
        if remote:
            st = types.SimpleNamespace(st_size=full[0], st_mtime=full[1])
        else:
            try:
                st = os.stat(full)
            except OSError:
                continue
        if st.st_size > MAX_FILE_MB * 1024 * 1024:
            log.warning("skipped %s: larger than MAX_FILE_MB (%g MB)", rel, MAX_FILE_MB)
            skipped.append((rel, "%.0f MB: larger than the %g MB limit (MAX_FILE_MB)"
                            % (st.st_size / 1024 / 1024, MAX_FILE_MB)))
            continue
        seen.add(rel)
        old = known.get(rel)
        if old and not old[3] and old[2] == st.st_size and (old[1] == st.st_mtime or (remote and abs(old[1] - st.st_mtime) < 1)):
            continue
        t = (rel, None if remote else full, st, old)
        if remote or not is_quick(t):
            todo.append(t)
        else:
            early.append(t)
        if early and (len(early) >= FIRST_FILES or time.time() - last > FIRST_SECONDS):
            changed += read_and_store(con, early, hide, changed)
            early, last = [], time.time()
    todo += early
    status["looking"] = False
    with con:
        con.execute("DELETE FROM skipped")
        con.executemany("INSERT OR REPLACE INTO skipped(path, why) VALUES(?,?)", skipped)
    changed += read_and_store(con, todo, hide, changed)
    gone = set(known) - seen
    # A share with no stored listing (just added, or before its first check) can't say what was deleted:
    # keep its files. A check that really found 0 files sets files=0, so those do go; so do removed shares'.
    unlisted = {n for (n,) in con.execute("SELECT name FROM shares WHERE coalesce(files, 1) > 0 "
                                           "AND name NOT IN (SELECT DISTINCT share FROM share_files)")}
    if unlisted:
        gone = {r for r in gone if not (r.startswith(SHARE_PREFIX + "/") and r.split("/", 2)[1] in unlisted)}
    with con:
        for rel in gone:
            count_words(con.execute("SELECT title, body FROM docs WHERE rowid=?", (known[rel][0],)).fetchone(), None)
            con.execute("DELETE FROM pages WHERE fileid=?" + in_file(con, known[rel][0]), (known[rel][0],))
            con.execute("DELETE FROM page_rows WHERE fileid=?", (known[rel][0],))
            for table, col in (("docs", "rowid"), ("files", "id"), ("acronyms", "fileid")):
                con.execute("DELETE FROM %s WHERE %s=?" % (table, col), (known[rel][0],))
            forget_images(con, known[rel][0])
            log.info("removed %s", rel)
    if gone or not known:
        index_version["n"] += 1
    cleanup_previews(con)
    cleanup_covers(con)
    con.close()
    status.update(indexing=False, looking=False, current="", last_run=time.strftime("%Y-%m-%d %H:%M:%S"))
    images_wake.set()  # look for pictures in what changed
    if changed or gone or not known:
        log.info("index pass: %d updated, %d removed, %.1fs", changed, len(gone), time.time() - started)


def watch():
    """Wake the indexer when files are added, deleted, renamed or saved.
    Read-only events (open/close without writing) are ignored, so the indexer
    reading files never triggers itself."""
    try:
        from watchdog.events import FileSystemEventHandler
        from watchdog.observers import Observer
    except ImportError:
        return False

    class Handler(FileSystemEventHandler):
        def on_any_event(self, event):
            if event.event_type not in ("created", "deleted", "moved", "modified", "closed"):
                return
            paths = [event.src_path, getattr(event, "dest_path", "") or ""]
            if event.is_directory or any(file_type(p) in SUPPORTED for p in paths):
                changes.set()

    try:
        obs = Observer()
        for base in (DOCS_DIR, UPLOAD_DIR):
            obs.schedule(Handler(), base, recursive=True)
        obs.daemon = True
        obs.start()
        return True
    except Exception as e:  # e.g. too many folders for the OS watch limit
        log.warning("live file watching unavailable (%s); using the periodic check only", e)
        return False


def start_watching():
    """Asking the system to watch every folder takes minutes when there are very many, so indexing doesn't
    wait for it. What changed meanwhile wasn't seen: look once more when it's ready."""
    started = time.time()
    status["watching"] = watch()
    took = time.time() - started
    log.info("live file watching %s; backup check every %g min",
             "on" if status["watching"] else "off", REINDEX_MINUTES)
    if status["watching"] and took > 1:
        changes.set()


def index_loop():
    for d in (".indexing", ".pictures"):    # downloads cut short by a restart
        shutil.rmtree(os.path.join(SHARE_CACHE_DIR, d), ignore_errors=True)
    threading.Thread(target=start_watching, daemon=True).start()
    while True:
        try:
            index_once()
        except Exception:
            status.update(indexing=False, looking=False)
            forget_words()
            log.exception("index pass failed")
        try:
            build_vocab()
        except Exception:
            log.exception("could not build the vocabulary")
        # Sleep until a change is seen, or until the backup check is due
        # (network shares often don't report changes).
        if changes.wait(timeout=max(REINDEX_MINUTES, 0.1) * 60):
            time.sleep(5)  # let a burst of copies/deletes finish first
        changes.clear()
