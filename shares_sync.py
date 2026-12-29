"""Keeps the file lists of network shares up to date."""
import os
import shutil
import time

import shares
from config import MAX_FILE_MB, SHARES_DIR, SHARE_SYNC_MINUTES, SUPPORTED
from state import changes, db, log, shares_busy, shares_wake


def sync_share(row):
    """Refresh one share's file listing and record how it went. Never raises.
    The listing is replaced only when a check completes, so an offline share keeps its last one."""
    sid, name, url, user, pw = row
    shares_busy[sid] = "checking"
    con = db()
    try:
        with con:
            con.execute("UPDATE shares SET last_try=? WHERE id=?", (time.time(), sid))
        try:
            found, skipped = shares.list_files(url, user, pw, SUPPORTED, int(MAX_FILE_MB * 1024 * 1024))
        except shares.ShareError as e:
            with con:
                con.execute("UPDATE shares SET status=? WHERE id=?", ("offline: %s" % e, sid))
            log.warning("share %s: %s", name, e)
            return
        except Exception as e:  # a bug, not the network: say so, keep the last listing
            with con:
                con.execute("UPDATE shares SET status=? WHERE id=?", ("error: %s" % (str(e) or type(e).__name__), sid))
            log.exception("share %s: check failed", name)
            return
        before = {r: (sz, mt) for r, sz, mt in con.execute("SELECT rel, size, mtime FROM share_files WHERE share=?", (name,))}
        note = "ok: %d searchable file%s" % (len(found), "" if len(found) == 1 else "s")
        if skipped:
            note += ", %d over %g MB skipped" % (skipped, MAX_FILE_MB)
        with con:
            if before != found:
                con.execute("DELETE FROM share_files WHERE share=?", (name,))
                con.executemany("INSERT INTO share_files(share, rel, size, mtime) VALUES(?,?,?,?)",
                                [(name, r, sz, mt) for r, (sz, mt) in found.items()])
            con.execute("UPDATE shares SET status=?, last_ok=?, files=?, bytes=? WHERE id=?",
                        (note, time.time(), len(found), sum(sz for sz, _ in found.values()), sid))
        old_copy = os.path.join(SHARES_DIR, name)       # full copies from the first version of this feature
        if os.path.isdir(old_copy):
            shutil.rmtree(old_copy, ignore_errors=True)
            log.info("share %s: removed the old full copy; files are now read from the share", name)
        if before != found:
            log.info("share %s: listing changed (%d files)", name, len(found))
            changes.set()        # index what changed
    finally:
        con.close()
        shares_busy.pop(sid, None)


def shares_loop():
    while True:
        con = db()
        try:
            rows = con.execute("SELECT id, name, url, username, password FROM shares ORDER BY id").fetchall()
        finally:
            con.close()
        for row in rows:
            sync_share(row)
        shares_wake.wait(timeout=max(SHARE_SYNC_MINUTES, 1) * 60)
        shares_wake.clear()
