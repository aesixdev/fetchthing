"""Backup and restore: what you told fetchthing yourself, in one readable JSON file (Manage -> Overview).
The index isn't in it, because it can be made again from the documents. Restoring only adds what is missing."""
import json
import math
import os
import re
import time

import shares
from config import UPLOAD_DIR
from library import apply_tags, clean_tags, own_tags
from searching import SEARCH_LOG, view_scores
from state import SETTING_DEFAULTS, USES, changes, db, log, password_set, set_setting, setting, shares_wake
from words import synonym_cache

VERSION = 1
MAX_BYTES = 200 * 1024 * 1024
TABLES = {       # what's saved, in this order. Share passwords are left out on purpose.
    "tags": ("target", "tag"),
    "pins": ("words", "exact", "target", "title", "note", "created"),
    "synonyms": ("terms",),
    "shares": ("name", "url", "username"),
    "opens": ("q", "path", "score", "at"),
    "views": ("path", "score", "at", "total"),
    "searches": ("at", "q", "key", "scope", "results", "fixed"),
    "filed": ("at", "source", "dest", "note"),
}
NAMES = {"tags": ("tag", "tags"), "pins": ("pinned result", "pinned results"), "synonyms": ("synonym group", "synonym groups"),
         "shares": ("network share", "network shares"), "opens": ("often-opened result", "often-opened results"),
         "views": ("document's open count", "documents' open counts"), "searches": ("past search", "past searches"),
         "filed": ("inbox entry", "inbox entries")}
SETTINGS = {"hide_secrets": ("on", "off"), "used_for": tuple(USES)}


class BackupError(Exception):
    """The file can't be used; the message says why, in words for the person."""


def make():
    con = db()
    try:
        con.execute("BEGIN")        # everything as it was at one moment
        data = {t: [dict(zip(cols, row)) for row in con.execute("SELECT %s FROM %s ORDER BY rowid" % (", ".join(cols), t))]
                for t, cols in TABLES.items()}
    finally:
        con.close()
    return json.dumps({"fetchthing_backup": VERSION, "made": time.strftime("%Y-%m-%d %H:%M"),
                       "settings": {k: setting(k) for k in SETTINGS}, **data}, ensure_ascii=False, indent=1).encode()


def uploads_size():
    """-> (files, MB) added through fetchthing: these aren't in a backup and have to be copied."""
    n = size = 0
    for root, dirs, files in os.walk(UPLOAD_DIR):
        dirs[:] = [d for d in dirs if not d.startswith(".")]
        for f in files:
            try:
                size += os.path.getsize(os.path.join(root, f))
                n += 1
            except OSError:
                pass
    return n, size / 1024 / 1024


def text(row, key, most=2000, need=False):
    v = row.get(key)
    if v is None and not need:
        return ""
    if not isinstance(v, str) or (need and not v.strip()):
        raise ValueError(key)
    return v[:most]


def number(row, key, low=0.0, high=1e12):
    v = row.get(key)
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
        raise ValueError(key)
    return min(max(v, low), high)


def rows_of(data, table):
    """-> (the usable rows of one table as tuples, how many weren't usable). Nothing in the file is trusted."""
    good, bad = [], 0
    now = time.time()
    for r in data.get(table) or []:
        try:
            if not isinstance(r, dict):
                raise ValueError("row")
            if table == "tags":
                tag = clean_tags(text(r, "tag", need=True))
                row = (text(r, "target", need=True), tag[0])
            elif table == "pins":
                target = text(r, "target", need=True).strip()
                words = " ".join(sorted(set(re.findall(r"\w+", text(r, "words", need=True).lower()))))
                if not words:
                    raise ValueError("words")
                row = (words, 1 if r.get("exact") else 0, target if re.match(r"https?://", target, re.I) else target.strip("/"),
                       text(r, "title", 200), text(r, "note", 500), text(r, "created", 20))
            elif table == "synonyms":
                terms = list(dict.fromkeys(" ".join(re.findall(r"[\w-]+", t.lower())) for t in text(r, "terms", need=True).split("|")))
                terms = [t for t in terms if t][:12]
                if len(terms) < 2:
                    raise ValueError("terms")
                row = ("|".join(terms),)
            elif table == "shares":
                url = text(r, "url", need=True).strip()
                shares.parse_url(url)
                name = shares.slug(text(r, "name")) or shares.default_name(url)
                if not name:
                    raise ValueError("name")
                row = (name, url, text(r, "username", 200))
            elif table == "opens":
                row = (text(r, "q", need=True), text(r, "path", need=True), number(r, "score", high=1e6), number(r, "at", high=now))
            elif table == "views":
                row = (text(r, "path", need=True), number(r, "score", high=1e6), number(r, "at", high=now), int(number(r, "total")))
            elif table == "searches":
                row = (number(r, "at", high=now), text(r, "q", 200, need=True), text(r, "key"), text(r, "scope"),
                       int(number(r, "results")), text(r, "fixed") or None)
            else:
                row = (text(r, "at", 20), text(r, "source"), text(r, "dest") or None, text(r, "note"))
            good.append(row)
        except (ValueError, IndexError, shares.ShareError):
            bad += 1
    return good, bad


def read(raw):
    """The bytes of a backup file -> its contents, or BackupError."""
    if len(raw) > MAX_BYTES:
        raise BackupError("That file is too big to be a fetchthing backup.")
    try:
        data = json.loads(raw.decode("utf-8-sig"))
    except (ValueError, RecursionError):
        raise BackupError("That isn't a fetchthing backup, or it's damaged.")
    version = data.get("fetchthing_backup") if isinstance(data, dict) else None
    if not isinstance(version, int) or isinstance(version, bool) or version < 1:
        raise BackupError("That isn't a fetchthing backup.")
    if version > VERSION:
        raise BackupError("That backup is from a newer fetchthing. Update this one first.")
    if any(not isinstance(data.get(t) or [], list) for t in TABLES) or not isinstance(data.get("settings") or {}, dict):
        raise BackupError("That backup is damaged.")
    return data


def restore(raw):
    """Add what's in a backup and not here yet: all of it or nothing. -> what happened, as sentences."""
    data = read(raw)
    rows, bad = {}, 0
    for t in TABLES:
        rows[t], wrong = rows_of(data, t)
        bad += wrong
    notes, added = [], dict.fromkeys(TABLES, 0)
    if rows["shares"] and not password_set():
        notes.append("Network shares were left out: set a Manage password and restore again to add them.")
        rows["shares"] = []
    if not SEARCH_LOG:
        rows["searches"] = []
    need_password = []
    con = db()
    try:
        with con:
            con.execute("BEGIN IMMEDIATE")
            by_target = {}
            for target, tag in rows["tags"]:
                by_target.setdefault(target, []).append(tag)
            for target, tags in by_target.items():
                old = own_tags(con, target)
                new = clean_tags(", ".join(old + tags))
                if len(new) > len(old):
                    apply_tags(con, target, new)
                    added["tags"] += len(new) - len(old)

            def add(table, cols, new, key):
                """Insert the rows whose key columns aren't there yet."""
                at = [cols.index(k) for k in key]
                have = set(con.execute("SELECT %s FROM %s" % (", ".join(key), table)))
                for row in new:
                    k = tuple(row[i] for i in at)
                    if k not in have:
                        have.add(k)
                        con.execute("INSERT INTO %s(%s) VALUES(%s)" % (table, ", ".join(cols), ",".join("?" * len(cols))), row)
                        added[table] += 1
            add("pins", TABLES["pins"], rows["pins"], ("words", "exact", "target"))
            add("searches", TABLES["searches"], rows["searches"], ("at", "q", "scope"))
            add("filed", TABLES["filed"], rows["filed"], ("at", "source", "dest", "note"))
            groups = {frozenset(t.split("|")) for (t,) in con.execute("SELECT terms FROM synonyms")}
            for (terms,) in rows["synonyms"]:
                if frozenset(terms.split("|")) not in groups:
                    groups.add(frozenset(terms.split("|")))
                    con.execute("INSERT INTO synonyms(terms) VALUES(?)", (terms,))
                    added["synonyms"] += 1
            for name, url, user in rows["shares"]:
                if con.execute("SELECT 1 FROM shares WHERE name=? OR url=?", (name, url)).fetchone():
                    continue
                con.execute("INSERT INTO shares(name, url, username, password, added) VALUES(?,?,?,'',?)",
                            (name, url, user, time.time()))
                added["shares"] += 1
                if user:
                    need_password.append(name)
            # opened since the backup was made: what's here is newer, so it stays
            for table, key in (("opens", ("q", "path")), ("views", ("path",))):
                cols = TABLES[table]
                at = cols.index("at")
                for row in rows[table]:
                    was = con.execute("SELECT at FROM %s WHERE %s" % (table, " AND ".join(k + "=?" for k in key)),
                                      row[:len(key)]).fetchone()
                    if not was or was[0] < row[at]:
                        con.execute("INSERT OR REPLACE INTO %s(%s) VALUES(%s)" % (table, ", ".join(cols), ",".join("?" * len(cols))), row)
                        added[table] += 1
    finally:
        con.close()
    saved = data.get("settings") or {}
    for key, choices in SETTINGS.items():
        if saved.get(key) in choices and saved[key] != setting(key):
            set_setting(key, saved[key])
            if key == "hide_secrets":
                notes.append("Hide secrets is now %s, as in the backup, so every file is being read again." % saved[key])
            else:
                notes.append("Used for is now %s, as in the backup." % saved[key].capitalize())
    synonym_cache["groups"] = None
    view_scores["at"] = 0
    changes.set()
    if added["shares"]:
        shares_wake.set()
    if need_password:
        notes.append("Type the password again for %s in Network shares: passwords aren't kept in backups." % ", ".join(need_password))
    if bad:
        notes.append("%d damaged entr%s skipped." % (bad, "y was" if bad == 1 else "ies were"))
    parts = ["%d %s" % (n, NAMES[t][n != 1]) for t, n in added.items() if n]
    log.info("backup restored: %s", ", ".join(parts) or "nothing new")
    return ["Restored %s." % ", ".join(parts) if parts else "Everything in that backup is already here."] + notes
