"""What the parts of fetchthing share while running: progress, the log, the database and saved switches."""
import collections
import hashlib
import hmac
import logging
import os
import sqlite3
import threading
import time

from werkzeug.security import check_password_hash, generate_password_hash

from config import ADMIN_PASSWORD, DB_PATH, SCHEMA_VERSION, USED_FOR


status = {"indexing": False, "last_run": None, "watching": False, "rebuild": False,
          "looking": False, "current": "", "done": 0, "left": 0}


# ---------------------------------------------------------------- logging
# Recent log lines are kept in memory for the admin panel.
recent_logs = collections.deque(maxlen=500)


class RingHandler(logging.Handler):
    def emit(self, record):
        msg = record.getMessage()
        if record.exc_info:
            msg += "\n" + logging.Formatter().formatException(record.exc_info)
        recent_logs.append((time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(record.created)),
                            record.levelname, msg))


logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logging.getLogger().addHandler(RingHandler())
log = logging.getLogger("fetchthing")


# ---------------------------------------------------------------- database
writers = {"waiting": 0}             # "with con:" blocks running or waiting, in any thread but the indexer's
_writers_lock = threading.Lock()


class Connection(sqlite3.Connection):
    """SQLite lets one connection write at a time. The indexer saves many files at once, so it
    watches writers["waiting"] and steps aside when a page needs to save something."""
    def __enter__(self):
        with _writers_lock:
            writers["waiting"] += 1
        return super().__enter__()

    def __exit__(self, *error):
        try:
            return super().__exit__(*error)
        finally:
            with _writers_lock:
                writers["waiting"] -= 1


index_version = {"n": 0}             # goes up when files are added, changed or removed: what's kept in memory is stale


def db():
    con = sqlite3.connect(DB_PATH, timeout=30, factory=Connection)
    con.execute("PRAGMA journal_mode=WAL")
    return con


def init_db():
    os.makedirs(os.path.dirname(DB_PATH) or ".", exist_ok=True)
    con = db()
    if con.execute("PRAGMA user_version").fetchone()[0] < SCHEMA_VERSION:
        # Index layout changed: throw the old index away; it is rebuilt from the documents.
        con.executescript("DROP TABLE IF EXISTS docs; DROP TABLE IF EXISTS files; "
                          "DROP TABLE IF EXISTS pages; DROP TABLE IF EXISTS acronyms; DROP TABLE IF EXISTS images; "
                          "DROP TABLE IF EXISTS images_fts; DROP TABLE IF EXISTS image_files; "
                          "DROP TABLE IF EXISTS page_rows;")
    con.executescript("""
        CREATE TABLE IF NOT EXISTS files(
            id INTEGER PRIMARY KEY, path TEXT UNIQUE, mtime REAL, size INTEGER, problem TEXT,
            hash TEXT);                                -- identical contents = identical hash
        CREATE INDEX IF NOT EXISTS files_hash ON files(hash);
        CREATE VIRTUAL TABLE IF NOT EXISTS docs USING fts5(
            title, body, folder, tags, tokenize='porter unicode61');
        -- text per PDF page / slide, to say "Slide 14" and open right there
        CREATE VIRTUAL TABLE IF NOT EXISTS pages USING fts5(
            body, fileid UNINDEXED, page UNINDEXED, tokenize='porter unicode61');
        -- acronyms learned from the documents, e.g. HSRP = hot standby router protocol
        CREATE TABLE IF NOT EXISTS acronyms(fileid INTEGER, short TEXT, long TEXT);
        CREATE INDEX IF NOT EXISTS acronyms_short ON acronyms(short);
        CREATE INDEX IF NOT EXISTS acronyms_long ON acronyms(long);
        CREATE INDEX IF NOT EXISTS acronyms_file ON acronyms(fileid);
        -- extra keywords you add, stored here and never in the files.
        -- target is a file path, or a folder path ending in '/' (applies to everything inside)
        CREATE TABLE IF NOT EXISTS tags(target TEXT, tag TEXT, PRIMARY KEY(target, tag));
        -- what the inbox did with each thing dropped into it (kept through a rebuild)
        CREATE TABLE IF NOT EXISTS filed(id INTEGER PRIMARY KEY, at TEXT, source TEXT, dest TEXT, note TEXT);
        -- pictures found inside documents (the Images tab); the picture files are in DATA_DIR/images
        CREATE TABLE IF NOT EXISTS images(id INTEGER PRIMARY KEY, fileid INTEGER, hash TEXT, page INTEGER,
                                          width INTEGER, height INTEGER, kind TEXT);
        CREATE INDEX IF NOT EXISTS images_file ON images(fileid);
        CREATE INDEX IF NOT EXISTS images_hash ON images(hash);
        CREATE VIRTUAL TABLE IF NOT EXISTS images_fts USING fts5(alt, title, body, info, tokenize='porter unicode61');
        CREATE TABLE IF NOT EXISTS image_files(fileid INTEGER PRIMARY KEY, mtime REAL, count INTEGER, problem TEXT);
        -- pinned results: for searches with these words, show this file or link at the top (kept through a rebuild)
        CREATE TABLE IF NOT EXISTS pins(id INTEGER PRIMARY KEY, words TEXT, exact INTEGER, target TEXT,
                                        title TEXT, note TEXT, created TEXT);
        -- which results get opened for which search, for "Often opened" (kept through a rebuild)
        CREATE TABLE IF NOT EXISTS opens(q TEXT, path TEXT, score REAL, at REAL, PRIMARY KEY(q, path));
        -- what was searched for, for Manage -> Reports and suggestions (kept through a rebuild; no IPs)
        CREATE TABLE IF NOT EXISTS searches(at REAL, q TEXT, key TEXT, scope TEXT, results INTEGER, fixed TEXT);
        CREATE INDEX IF NOT EXISTS searches_at ON searches(at);
        CREATE INDEX IF NOT EXISTS searches_key ON searches(key);
        -- words that mean the same, one group per row: "port channel|etherchannel|lag"
        CREATE TABLE IF NOT EXISTS synonyms(id INTEGER PRIMARY KEY, terms TEXT);
        CREATE TABLE IF NOT EXISTS shares(id INTEGER PRIMARY KEY, name TEXT UNIQUE, url TEXT, username TEXT,
                                          password TEXT, added REAL, last_try REAL, last_ok REAL, status TEXT,
                                          files INTEGER, bytes INTEGER);
        CREATE TABLE IF NOT EXISTS options(key TEXT PRIMARY KEY, value TEXT);
        -- where each file's pages are in pages (they're written together, so one rowid range): pages
        -- can't index fileid, and looking a file's pages up without this reads all of them
        CREATE TABLE IF NOT EXISTS page_rows(fileid INTEGER PRIMARY KEY, lo INTEGER, hi INTEGER);   -- switches set in Manage
        CREATE TABLE IF NOT EXISTS share_files(share TEXT, rel TEXT, size INTEGER, mtime REAL,
                                               PRIMARY KEY(share, rel));
        -- how often each document is opened (from anywhere), fading over time: ranks it higher
        CREATE TABLE IF NOT EXISTS views(path TEXT PRIMARY KEY, score REAL, at REAL, total INTEGER);
        -- files left out of the index, and why (rewritten by every index pass)
        CREATE TABLE IF NOT EXISTS skipped(path TEXT PRIMARY KEY, why TEXT);
        -- left over from a removed feature
        DROP TABLE IF EXISTS bs_courses; DROP TABLE IF EXISTS bs_items; DROP TABLE IF EXISTS settings;
    """)
    if con.execute("SELECT 1 FROM files WHERE id NOT IN (SELECT fileid FROM page_rows) LIMIT 1").fetchone():
        # an index from before page_rows, or from before files without pages were in it (0 to -1: none)
        con.execute("CREATE TEMP TABLE page_span AS SELECT fileid, min(rowid) AS lo, max(rowid) AS hi, count(*) AS n "
                    "FROM pages GROUP BY fileid")
        con.execute("INSERT OR IGNORE INTO page_rows SELECT fileid, lo, hi FROM page_span WHERE n = hi - lo + 1")
        con.execute("INSERT OR IGNORE INTO page_rows SELECT id, 0, -1 FROM files "
                    "WHERE id NOT IN (SELECT fileid FROM page_span)")
        con.execute("DROP TABLE page_span")
    if "reread" not in [r[1] for r in con.execute("PRAGMA table_info(files)")]:
        con.execute("ALTER TABLE files ADD COLUMN reread INTEGER DEFAULT 0")   # 1 = read it again next pass
    if "partial" not in [r[1] for r in con.execute("PRAGMA table_info(files)")]:
        con.execute("ALTER TABLE files ADD COLUMN partial TEXT")   # why only some of its text could be read
    con.execute("PRAGMA user_version=%d" % SCHEMA_VERSION)
    con.commit()
    con.close()


changes = threading.Event()
inbox_tags = {}         # inbox entry -> tags to add once it is filed (from the Upload page)
inbox_status = {"waiting": 0, "working": "", "on": False}


# ---- settings changed in Manage (stored in the index database)
SETTING_DEFAULTS = {"hide_secrets": "on", "used_for": USED_FOR}
USES = {      # what fetchthing calls a top-level folder, and the examples it gives. Searching is the same.
    "homelab": {"one": "collection", "many": "collections", "folder": "Homelab/Network",
                "tags": "e.g. nas, backup", "tags2": "e.g. network, how-to", "topic": "vlan",
                "leads": "your files: notes, configs, compose files, manuals, PDFs, Office files, code and zips",
                "download": "such as a folder of manuals you downloaded", "pin": "the rack diagram to \"rack\"",
                "pin2": "the restore steps for \"backup\" or the port list for \"ports\"",
                "find": "network maps, screenshots, wiring diagrams, charts", "in": "notes, manuals and PDFs"},
    "education": {"one": "class", "many": "classes", "folder": "Class/Week 3",
                  "tags": "e.g. exam 2", "tags2": "e.g. week 3, exam review", "topic": "hsrp",
                  "leads": "your class documents: slides, PDFs, Word files, spreadsheets, code, configs and zips",
                  "download": "such as a module downloaded from your course site", "pin": "the exam review sheet to \"exam\"",
                  "pin2": "the exam review sheet for \"exam\" or the lab handout for \"lab 4\"",
                  "find": "diagrams, topologies, screenshots, charts", "in": "slides, labs and PDFs"},
}


def setting(key):
    con = db()
    try:
        row = con.execute("SELECT value FROM options WHERE key=?", (key,)).fetchone()
    finally:
        con.close()
    return row[0] if row else SETTING_DEFAULTS.get(key)


def set_setting(key, value):
    con = db()
    try:
        with con:
            con.execute("INSERT OR REPLACE INTO options(key, value) VALUES(?,?)", (key, value))
    finally:
        con.close()


def hiding_secrets():
    return setting("hide_secrets") != "off"


# ---- the Manage password: ADMIN_PASSWORD, or the one chosen during setup (only its hash is kept)
_right = {}                      # the last password that was right, as a keyed digest: the real check is slow on purpose
_key = os.urandom(32)


def password_set():
    return bool(ADMIN_PASSWORD or setting("admin_hash"))


def password_ok(given):
    if ADMIN_PASSWORD:
        return hmac.compare_digest(given.encode(), ADMIN_PASSWORD.encode())
    saved = setting("admin_hash")
    if not saved:
        return False
    digest = hmac.new(_key, (saved + "\0" + given).encode(), hashlib.sha256).digest()
    if hmac.compare_digest(_right.get("digest", b""), digest):
        return True
    if not check_password_hash(saved, given):
        return False
    _right["digest"] = digest
    return True


def set_password(new):
    set_setting("admin_hash", generate_password_hash(new))


def used_for():
    """"homelab" or "education": Manage -> Overview."""
    use = setting("used_for")
    return use if use in USES else "homelab"


images_wake = threading.Event()
shares_wake = threading.Event()
shares_busy = {}         # share id -> "syncing" while its copy is being updated
images_status = {"working": "", "left": 0}

# ---------------------------------------------------------------- exact previews
preview_jobs = {}                   # key -> "running" or an error message
jobs_lock = threading.Lock()
pdfium_lock = threading.Lock()      # PDFium can't do two things at once: everything that uses it takes this
convert_lock = threading.Lock()     # LibreOffice converts one file at a time
