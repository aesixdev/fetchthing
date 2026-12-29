"""The setup page a new install opens with. An install that already has an index never sees it."""
import hmac
import os
import secrets
import time
from flask import flash, jsonify, redirect, render_template, request

import backup
from config import ADMIN_PASSWORD, DOCS_DIR
from state import USES, changes, hiding_secrets, log, set_password, set_setting, setting, status, used_for
from web import app

setup = {"needed": False, "code": ""}
MIN_PASSWORD = 8
FROM_SHARES = os.environ.get("FILES_FROM") == "shares"      # made to search a file server, such as the Proxmox VM: /docs is empty


def check_first_run(new):
    """At startup. new: there was no database yet. Setup stays open until it's finished, also after a restart."""
    if new and os.environ.get("SKIP_SETUP") != "1":
        set_setting("setup_done", "0")
    setup["needed"] = setting("setup_done") == "0"
    if not setup["needed"]:
        return
    if ADMIN_PASSWORD:
        log.info("New install: open fetchthing in a browser to set it up (log in with the Manage password).")
    else:
        setup["code"] = "".join(secrets.choice("ABCDEFGHJKMNPQRSTUVWXYZ23456789") for _ in range(8))
        log.info("New install: open fetchthing in a browser to set it up. Setup code: %s", setup["code"])


@app.before_request
def first_run():
    if not setup["needed"] or request.path.startswith(("/setup", "/static/")) or request.path == "/favicon.ico":
        return None
    if request.path.startswith("/api"):
        return jsonify({"error": "fetchthing isn't set up yet: open it in a browser"}), 503
    return redirect("/setup")


def look_at_docs(seconds=1.5, most=20000):
    """What's in the documents folder, without waiting long for a big one."""
    n, more, end = 0, False, time.time() + seconds
    try:
        top = sorted((e.name for e in os.scandir(DOCS_DIR) if e.is_dir() and not e.name.startswith(".")), key=str.lower)
    except OSError:
        return {"files": 0, "more": False, "folders": [], "extra": 0}
    for _, dirs, files in os.walk(DOCS_DIR):
        dirs[:] = [d for d in dirs if not d.startswith(".")]
        n += len(files)
        if n > most or time.time() > end:
            more = True
            break
    return {"files": n, "more": more, "folders": top[:12], "extra": max(0, len(top) - 12)}


@app.route("/setup", methods=["GET", "POST"])
def setup_page():
    if not setup["needed"]:
        return redirect("/")
    problems, form = [], request.form
    if request.method == "POST":
        pw = form.get("password", "")
        if not ADMIN_PASSWORD:
            if not hmac.compare_digest("".join(form.get("code", "").upper().split()).encode(), setup["code"].encode()):
                problems.append("That isn't the setup code." + ("" if FROM_SHARES else " It's in the container's log."))
            if len(pw) < MIN_PASSWORD:
                problems.append("The password needs at least %d characters." % MIN_PASSWORD)
            elif pw != form.get("password2", ""):
                problems.append("The two passwords aren't the same.")
        raw, chosen = None, request.files.get("backup")
        if form.get("start") == "restore":
            if not chosen or not chosen.filename:
                problems.append("Choose your backup file, or start as new.")
            else:
                raw = chosen.read(backup.MAX_BYTES + 1)
                try:
                    backup.read(raw)
                except backup.BackupError as e:
                    problems.append(str(e))
        if not problems:
            if not ADMIN_PASSWORD:
                set_password(pw)
            if raw:                 # its settings come with it
                for line in backup.restore(raw):
                    flash(line)
            else:
                if form.get("use") in USES:
                    set_setting("used_for", form["use"])
                hide = bool(form.get("hide_secrets"))
                if hide != hiding_secrets():
                    set_setting("hide_secrets", "on" if hide else "off")
                    changes.set()
            set_setting("setup_done", "1")
            setup.update(needed=False, code="")
            log.info("setup finished")
            return redirect("/admin/shares" if FROM_SHARES and not raw and not look_at_docs()["files"] else "/admin/welcome")
    return render_template("setup.html", problems=problems, env_password=bool(ADMIN_PASSWORD), docs=look_at_docs(), from_shares=FROM_SHARES,
                           min_password=MIN_PASSWORD, form=form, posted=request.method == "POST", use=used_for()), 400 if problems else 200


@app.route("/admin/welcome")
def welcome():
    return render_template("welcome.html", status=status, docs=look_at_docs())
