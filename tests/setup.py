"""The first-run setup page, without a running server: only new installs get it, only the owner can finish it."""
import base64, io, json, os, re, subprocess, sys, tempfile, shutil
HERE = os.path.dirname(os.path.abspath(__file__))
if len(sys.argv) == 1:                 # once with a password from the container's settings, once without
    bad = sum(subprocess.run([sys.executable, __file__, m]).returncode != 0 for m in ("code", "env"))
    print("all passed" if not bad else "failed"); sys.exit(1 if bad else 0)
MODE = sys.argv[1]
sys.path.insert(0, os.path.join(HERE, ".."))
W = tempfile.mkdtemp(prefix="fetchthing-test-")
for name, path in {"DOCS_DIR": "docs", "UPLOAD_DIR": "up", "INBOX_DIR": "in", "PDFJS_DIR": "pdfjs"}.items():
    os.makedirs(os.path.join(W, path)); os.environ[name] = os.path.join(W, path)
os.environ.update(DB_PATH=os.path.join(W, "data", "index.db"), SHARE_CACHE_DIR=os.path.join(W, "cache"), INDEX_WORKERS="0",
                  USED_FOR="homelab", ADMIN_PASSWORD="from-settings" if MODE == "env" else "", API_KEY="")
failed = 0


def check(name, ok, got=""):
    global failed
    failed += not ok
    print("PASS" if ok else "FAIL", MODE, name, "" if ok else repr(got)[:300])


os.makedirs(os.path.join(W, "docs", "Network")); open(os.path.join(W, "docs", "Network", "a.txt"), "w").write("vlan")
import logging; logging.disable(logging.CRITICAL)
import server, state, firstrun, backup
from web import app
state.init_db(); con = state.db(); server.overview.init_db(con); con.close()
web = app.test_client(); app.testing = True
login = lambda pw: {"Authorization": "Basic " + base64.b64encode(("admin:" + pw).encode()).decode()}

firstrun.check_first_run(False)
check("an install that already has a database never sees it", web.get("/").status_code == 200 and web.get("/setup", headers=login("from-settings")).status_code == 302)
firstrun.check_first_run(True); code = firstrun.setup["code"]
firstrun.check_first_run(False)
check("still open after a restart, with a new code", firstrun.setup["needed"] and (MODE == "env" or firstrun.setup["code"] != code))
code = firstrun.setup["code"]
for u in ("/", "/documents", "/view/Network/a.txt", "/raw/Network/a.txt"):
    check(u + " leads to setup", web.get(u).headers.get("Location") == "/setup")
check("the API says so", web.get("/api/search?q=a").status_code == 503)
own = login("from-settings") if MODE == "env" else {}
if MODE == "env":
    check("setup asks for the password", web.get("/setup").status_code == 401 and web.post("/setup", data={"start": "new"}).status_code == 401 and web.get("/setup", headers=login("no")).status_code == 401)
    check("Manage too", web.get("/admin").status_code == 401)
h = web.get("/setup", headers=own).get_data(as_text=True)
check("it shows the files", "Found 1 file" in h and "<b>Network</b>" in h)
firstrun.FROM_SHARES, was = True, firstrun.look_at_docs
firstrun.look_at_docs = lambda *a: {"files": 0, "more": False, "folders": [], "extra": 0}
check("made for a file server: it says that's next", "you'll add your file server" in web.get("/setup", headers=own).get_data(as_text=True).replace("&#39;", "'"))
firstrun.FROM_SHARES, firstrun.look_at_docs = False, was
check("it asks for a code only when needed", ("Setup code" in h) == (MODE == "code") and (not code or code not in h))
base = {"start": "new", "use": "education", **({"code": code, "password": "long enough", "password2": "long enough"} if MODE == "code" else {})}
post = lambda extra={}, **kw: web.post("/setup", headers={**own, **kw}, data={**base, **extra}, content_type="multipart/form-data")
closed = lambda r: r.status_code == 400 and firstrun.setup["needed"] and state.setting("used_for") == "homelab" and not state.setting("admin_hash")
if MODE == "code":
    check("a wrong code", closed(post({"code": "AAAAAAAA"}))); check("no code", closed(post({"code": ""}))); check("a code in other letters", closed(post({"code": "ééé"})))
    check("a short password", closed(post({"password": "short", "password2": "short"}))); check("two different passwords", closed(post({"password2": "something else"})))
check("not from another site", post(Origin="http://evil.example").status_code == 403 and firstrun.setup["needed"])
check("restore without a file", closed(post({"start": "restore"})))
check("restore with a bad file changes nothing", closed(post({"start": "restore", "backup": (io.BytesIO(b"nope"), "b.json")})))
if MODE == "code":
    r = post({"code": " " + code.lower()[:4] + " " + code.lower()[4:]})
    me = login("long enough")
    check("finished", r.status_code == 302 and not firstrun.setup["needed"] and state.setting("used_for") == "education" and state.setting("hide_secrets") == "off", r.status_code)
    check("only the password's hash is kept", b"long enough" not in open(os.environ["DB_PATH"], "rb").read() + (open(os.environ["DB_PATH"] + "-wal", "rb").read() if os.path.exists(os.environ["DB_PATH"] + "-wal") else b""))
    check("and it isn't in backups", b"admin_hash" not in backup.make() and b"scrypt" not in backup.make())
    check("Manage needs it now", web.get("/admin").status_code == 401 and web.get("/admin", headers=login("wrong one")).status_code == 401 and web.get("/admin", headers=me).status_code == 200 and web.get("/admin", headers=me).status_code == 200)
    pw = lambda old, new: web.post("/admin/password", headers=me, data={"old": old, "new": new}) and state.password_ok(new)
    check("changing it needs the old one", not pw("nope nope", "another one") and not pw("long enough", "short") and pw("long enough", "another one") and web.get("/admin", headers=me).status_code == 401)
    me = login("another one")
else:
    data = {"fetchthing_backup": 1, "settings": {"used_for": "education"}, "synonyms": [{"terms": "telly|tv"}], "shares": [{"name": "nas", "url": "smb://nas/x", "username": "jo"}]}
    r = post({"start": "restore", "use": "homelab", "backup": (io.BytesIO(json.dumps(data).encode()), "b.json")}); me = own
    check("restored", r.status_code == 302 and state.setting("used_for") == "education" and len(json.loads(backup.make())["shares"]) == 1)
    check("it says so", "1 synonym group" in web.get("/admin/welcome", headers=me).get_data(as_text=True))
check("setup is closed for good", web.get("/setup", headers=me).headers.get("Location") == "/" and web.post("/setup", headers=me, data=base).status_code == 302)
firstrun.check_first_run(False); check("also after a restart", not firstrun.setup["needed"])
check("search is open", web.get("/").status_code == 200)
w = web.get("/admin/welcome", headers=me).get_data(as_text=True); check("the last page points somewhere", "Add a network share" in w and "in=Network" in w)
shutil.rmtree(W, ignore_errors=True); sys.exit(1 if failed else 0)
