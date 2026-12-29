"""Backup and restore, without a running server: everything comes back on an empty box (also before its documents
are indexed), nothing is deleted or doubled, share passwords stay out, and bad files change nothing."""
import base64, io, json, os, shutil, sys, tempfile
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
W = tempfile.mkdtemp(prefix="fetchthing-test-")
for name, path in {"DOCS_DIR": "docs", "UPLOAD_DIR": "up", "INBOX_DIR": "in", "PDFJS_DIR": "pdfjs"}.items():
    os.makedirs(os.path.join(W, path)); os.environ[name] = os.path.join(W, path)
os.environ.update(DB_PATH=os.path.join(W, "data", "index.db"), SHARE_CACHE_DIR=os.path.join(W, "cache"), INDEX_WORKERS="0",
                  USED_FOR="homelab", ADMIN_PASSWORD="pw", API_KEY="", SEARCH_LOG="1")
failed = 0


def check(name, ok, got=""):
    global failed
    failed += not ok
    print("PASS" if ok else "FAIL", name, "" if ok else repr(got)[:400])


for rel, words in {"net/sw1.txt": "vlan trunk", "net/sw2.txt": "vlan access", "media/tv.txt": "jellyfin"}.items():
    p = os.path.join(W, "docs", *rel.split("/")); os.makedirs(os.path.dirname(p), exist_ok=True); open(p, "w").write(words)
import logging; logging.disable(logging.CRITICAL)
import server, state, indexing, searching, backup
from web import app
from library import set_tags


def fresh():
    for end in ("", "-wal", "-shm"):
        if os.path.exists(os.environ["DB_PATH"] + end): os.remove(os.environ["DB_PATH"] + end)
    state.init_db(); con = state.db(); server.overview.init_db(con); con.close()
    backup.synonym_cache["groups"] = None; searching.view_scores["at"] = 0


def dump():
    d = json.loads(backup.make()); d.pop("made")
    for t in backup.TABLES: d[t] = sorted(json.dumps(r, sort_keys=True) for r in d[t])
    return d


def sql(q, *a):
    con = state.db()
    try:
        with con: return con.execute(q, a).fetchall()
    finally: con.close()


app.testing = True
web = app.test_client(); auth = {"Authorization": "Basic " + base64.b64encode(b"admin:pw").decode()}
send = lambda raw, **h: web.post("/admin/restore", headers={**auth, **h}, data={"file": (io.BytesIO(raw), "b.json")}, follow_redirects=True).get_data(as_text=True)
found = lambda q: sorted(r["path"] for r in searching.search(q, 1)[0])

fresh(); indexing.index_once(); searching.build_vocab()
set_tags("net/", ["rackone", "core switch"]); set_tags("media/tv.txt", ["Living Room"])
post = lambda u, **d: web.post(u, headers=auth, data=d)
post("/admin/pins/add", words="Best Switch", target="net/sw1.txt", title="The \u201cmain\u201d one", note="n")
post("/admin/pins/add", words="router", target="https://example.com/x?a=1", exact="1")
post("/admin/synonyms/add", terms="telly, jellyfin, media server")
post("/admin/use", use="education"); post("/admin/secrets", on="0")
sql("INSERT INTO shares(name,url,username,password,added) VALUES('nas','smb://nas.lan/files','jo','zebrasecret',1)")
sql("INSERT INTO opens VALUES('vlan','net/sw1.txt',3.5,1700000000)"); sql("INSERT INTO views VALUES('net/sw1.txt',4.5,1700000000,9)")
sql("INSERT INTO searches VALUES(1700000000.25,'vlan','vlan','net',2,NULL)"); sql("INSERT INTO filed(at,source,dest,note) VALUES('2026-01-01 10:00','a.pdf',NULL,'set aside')")
r = web.get("/admin/backup", headers=auth); raw = r.data; before = dump()
check("it downloads as a file", r.status_code == 200 and "attachment" in r.headers["Content-Disposition"] and r.headers["Cache-Control"] == "no-store")
check("it needs the password", web.get("/admin/backup").status_code == 401 and web.post("/admin/restore").status_code == 401)
check("share passwords aren't in it", b"zebrasecret" not in raw and b"password" not in raw.lower())
check("everything is in it", all(before[t] for t in backup.TABLES), {t: len(before[t]) for t in backup.TABLES})
check("the page says when it was made", state.time.strftime("%Y-%m-%d") in web.get("/admin", headers=auth).get_data(as_text=True))

fresh()                                   # a new box, before it has indexed anything
page = send(raw)
check("all of it comes back", dump() == before, [t for t in before if dump()[t] != before[t]])
check("the page says what was restored", "3 tags" in page and "2 pinned results" in page and "1 network share" in page, page[page.find("flash"):][:500])
check("it asks for the share's password", "Type the password again for nas" in page)
check("the share has no password", sql("SELECT password FROM shares") == [("",)])
indexing.index_once(); searching.build_vocab()
check("folder tags work once indexed", found("rackone") == ["net/sw1.txt", "net/sw2.txt"], found("rackone"))
check("file tags too", found("living room") == ["media/tv.txt"], found("living room"))
check("synonyms work", found("telly") == ["media/tv.txt"], found("telly"))
check("pins work", "main" in web.get("/?q=best+switch").get_data(as_text=True))
now = dump(); check("a second time adds nothing", "already here" in send(raw) and dump() == now)

fresh(); indexing.index_once()            # a box in use: its own things stay
set_tags("net/", ["mine"]); post("/admin/pins/add", words="tv", target="media/tv.txt")
sql("INSERT INTO shares(name,url,username,password) VALUES('nas','smb://other.lan/x','me','keepme')")
sql("INSERT INTO opens VALUES('vlan','net/sw1.txt',1.0,1750000000)")
send(raw)
check("tags are added to the ones there, and searchable right away", sql("SELECT tag FROM tags WHERE target='net/' ORDER BY rowid") == [("mine",), ("rackone",), ("core switch",)] and len(found("rackone")) == 2 and len(found("mine")) == 2)
check("its own pin stays", len(sql("SELECT 1 FROM pins")) == 3)
check("a share with the same name isn't touched", sql("SELECT url, username, password FROM shares") == [("smb://other.lan/x", "me", "keepme")])
check("the newer opens stay", sql("SELECT score FROM opens") == [(1.0,)])

fresh(); empty = dump()
good = json.loads(raw)
for name, bad in {"not JSON": b"hello", "nothing": b"", "binary": bytes(range(256)), "a list": b"[]", "another JSON": b'{"a": 1}', "a newer version": json.dumps({**good, "fetchthing_backup": 99}).encode(),
                  "wrong shapes": json.dumps({**good, "tags": {"a": 1}}).encode(), "deep": b"[" * 100000, "half a file": raw[:len(raw) // 2]}.items():
    page = send(bad)
    check("refused: " + name, "Nothing was restored" in page and dump() == empty, page[page.find("flash"):][:200])
check("no file chosen", "Choose a backup file" in web.post("/admin/restore", headers=auth, follow_redirects=True).get_data(as_text=True))
check("not from another site", web.post("/admin/restore", headers={**auth, "Origin": "http://evil.example"}, data={"file": (io.BytesIO(raw), "b.json")}).status_code == 403 and dump() == empty)
odd = {"fetchthing_backup": 1, "settings": {"hide_secrets": "maybe", "used_for": ["x"], "last_backup": "<b>"}, "tags": [{"target": "net/", "tag": "ok"}, {"target": 5, "tag": "x"}, {"target": "net/", "tag": " , "}, 7, None],
       "pins": [{"words": "a", "target": "javascript:alert(1)", "title": "<script>x</script>"}, {"words": "!!", "target": "b"}], "synonyms": [{"terms": "one"}], "shares": [{"name": "../up", "url": "smb://h/s/../../x"}, {"name": "x", "url": "smb://u:p@h/s"}, {"name": "../../ok", "url": "smb://h/s"}],
       "opens": [{"q": "a", "path": "b", "score": float("inf"), "at": 1}, {"q": "a", "path": "b", "score": 1e300, "at": 9e99}], "views": [{"path": "b", "score": True, "at": 1, "total": 1}], "searches": [{"at": "now", "q": "x", "results": 1}]}
page = send(json.dumps(odd).encode()); d = json.loads(backup.make())
check("odd entries are skipped, good ones kept", "11 damaged entries were skipped" in page and [t["tag"] for t in d["tags"]] == ["ok"], page[page.find("flash"):][:400])
check("no odd settings", d["settings"] == {"hide_secrets": "on", "used_for": "homelab"}, d["settings"])
check("a share can't have a path as its name", [s["name"] for s in d["shares"]] == ["ok"], d["shares"])
check("scores and times are kept in range", d["opens"][0]["score"] == 1e6 and d["opens"][0]["at"] <= state.time.time(), d["opens"])
h = web.get("/?q=a").get_data(as_text=True)
check("a pin can't run a script", 'href="javascript:' not in h and "<script>x" not in h)
real = backup.apply_tags; fresh(); indexing.index_once(); empty = dump()
def broken(con, target, tags): real(con, target, tags); raise RuntimeError("stop")
backup.apply_tags = broken
try: backup.restore(raw); check("a failure is noticed", False)
except RuntimeError: check("a failure halfway leaves nothing behind", dump() == empty)
backup.apply_tags = real
backup.password_set = lambda: False; notes = backup.restore(raw)
check("no shares without a Manage password", sql("SELECT 1 FROM shares") == [] and any("Manage password" in n for n in notes), notes)
shutil.rmtree(W, ignore_errors=True)
print("all passed" if not failed else "%d failed" % failed); sys.exit(1 if failed else 0)
