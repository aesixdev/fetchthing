"""Homelab files, without a running server: which files are found, how they're read, that their secrets stay
out of search, the viewer and downloads (also inside zips), ebooks, and the Used for setting."""
import io, os, shutil, sys, tempfile, threading, time, zipfile
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
W = tempfile.mkdtemp(prefix="fetchthing-test-")
for name, path in {"DOCS_DIR": "docs", "UPLOAD_DIR": "up", "INBOX_DIR": "in", "PDFJS_DIR": "pdfjs"}.items():
    os.makedirs(os.path.join(W, path)); os.environ[name] = os.path.join(W, path)
os.environ.update(DB_PATH=os.path.join(W, "data", "index.db"), SHARE_CACHE_DIR=os.path.join(W, "cache"), INDEX_WORKERS="0",
                  USED_FOR="homelab", ADMIN_PASSWORD="", API_KEY="")
failed = 0


def check(name, ok, got=""):
    global failed
    failed += not ok
    print("PASS" if ok else "FAIL", name, "" if ok else repr(got)[:300])


FILES = {
    "stack/.env": "POSTGRES_PASSWORD=zebra,one two\nTZ=UTC\nDOMAIN=lab.example\n",
    "stack/.env.local": "APP_KEY=zebraone",
    "stack/Dockerfile": "FROM alpine\nENV API_TOKEN zebratwo\nRUN echo dockermarker\n",
    "stack/Dockerfile.dev": "FROM devmarker\n",
    "proxy/Caddyfile": "nas.lan {\n  reverse_proxy caddymarker:5000\n  dns cloudflare zebrathree\n}\n",
    "vpn/wg0.conf": "[Interface]\nPrivateKey = zebrafour=\n[Peer]\nPresharedKey = zebrafive=\nEndpoint = wgmarker:51820\n",
    "units/backup.service": "[Service]\nEnvironment=\"RESTIC_PASSWORD=zebra six\"\nExecStart=/bin/servicemarker\n",
    "infra/main.tf": "variable \"db_password\" {\n  default = \"zebraseven\"\n}\n# tfmarker\n",
    "infra/app.toml": "secret = \"zebraeight\"\nname = \"tomlmarker\"\n",
    "traefik/acme.json": "{\"Key\": \"zebranine\"}",
    "stack/.gitignore": "ignoremarker",
}


def epub(path, extra=b""):
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("mimetype", "application/epub+zip")
        z.writestr("META-INF/container.xml", '<container><rootfiles><rootfile full-path="OPS/book.opf"/></rootfiles></container>')
        z.writestr("OPS/book.opf", '<package><metadata><dc:title>Rack Handbook</dc:title></metadata><manifest>'
                   '<item id="b" href="two.xhtml"/><item id="a" href="text/one%201.xhtml"/><item id="x" href="gone.xhtml"/></manifest>'
                   '<spine><itemref idref="a"/><itemref idref="x"/><itemref idref="b"/></spine></package>')
        z.writestr("OPS/text/one 1.xhtml", "<html><head><title>no</title></head><body><p>firstmarker chapter</p></body></html>")
        z.writestr("OPS/two.xhtml", b"<html><body><p>secondmarker chapter</p>" + extra + b"</body></html>")


for rel, text in FILES.items():
    p = os.path.join(W, "docs", *rel.split("/")); os.makedirs(os.path.dirname(p), exist_ok=True)
    open(p, "w", newline="\n").write(text)
epub(os.path.join(W, "docs", "book.epub"))
epub(os.path.join(W, "docs", "bomb.epub"), b" " * (60 * 1024 * 1024))
with zipfile.ZipFile(os.path.join(W, "docs", "backup.zip"), "w") as z:
    for rel, text in FILES.items():
        z.writestr("old/" + rel, text)

import logging; logging.disable(logging.CRITICAL)
import server, state, indexing, searching
from web import app
state.init_db(); con = state.db(); server.overview.init_db(con); con.close()
indexing.index_once(); searching.build_vocab()
app.testing = True      # show errors
web = app.test_client()
con = state.db()
got = {p: (b, prob) for p, b, prob in con.execute("SELECT f.path, d.body, f.problem FROM files f JOIN docs d ON d.rowid = f.id")}
everything = "\n".join(b for b, _ in got.values()) + "\n".join(b for (b,) in con.execute("SELECT body FROM pages"))
want = {k for k in FILES if k not in ("traefik/acme.json", "stack/.gitignore")} | {"book.epub", "bomb.epub", "backup.zip"}
check("finds .env, Dockerfile, Caddyfile and the rest", set(got) == want, set(got) ^ want)
check("no secret in the index", "zebra" not in everything, [l for l in everything.split("\n") if "zebra" in l])
check("no secret among the suggestions", not [w for w in searching.vocab["words"] if "zebra" in w])
for word in ("dockermarker", "devmarker", "caddymarker", "wgmarker", "servicemarker", "tfmarker", "tomlmarker"):
    check("reads the rest: " + word, word in everything)
pages = []
for p in got:
    pages += [web.get("/view/" + p + "?q=lab"), web.get("/raw/" + p)] if p != "backup.zip" else [web.get("/view/" + p)]
for n in range(1, len(FILES) + 1):
    pages += [web.get("/zipview/backup.zip?n=%d" % n), web.get("/zipitem/backup.zip?n=%d&dl=1" % n)]
leaks = [r.request.path + "?" + r.request.query_string.decode() for r in pages if b"zebra" in r.data]
check("no secret in the viewer or downloads, zips included", not leaks, leaks)
check("those pages work", all(r.status_code in (200, 302, 404) for r in pages), [r.status_code for r in pages])
check("ebook in reading order", got["book.epub"][0].split() == "Rack Handbook firstmarker chapter secondmarker chapter".split(), got["book.epub"][0])
check("huge ebook is refused, with a reason", "unpacks to more" in (got["bomb.epub"][1] or ""), got["bomb.epub"][1])
find = lambda q: {r["path"] for r in web.get("/api/search", query_string={"q": q, "num": 50}).get_json()["results"]}
check("type:dockerfile", find("type:dockerfile") == {"stack/Dockerfile", "stack/Dockerfile.dev"}, find("type:dockerfile"))
check("type:env", find("type:env") == {"stack/.env", "stack/.env.local"}, find("type:env"))
check("ebooks filter", web.get("/api/search?q=chapter&kind=ebook").get_json()["total"] == 1)

a = web.get("/api/collections").get_json(); b = web.get("/api/classes").get_json()
check("API: collections, and classes as before", a["collections"] == b["classes"] and "stack" in a["collections"], a)
text = lambda u: web.get(u).get_data(as_text=True)
check("homelab wording", "one collection" in text("/help") and "class documents" not in text("/help"))
web.post("/admin/use", data={"use": "education"})
check("education wording", "one class" in text("/help") and "class documents" in text("/help"))
check("unknown use is refused", web.post("/admin/use", data={"use": "x"}).status_code == 400)

# the word list, counted change by change, is the same as counting everything
before = searching.vocab["words"]["tomlmarker"]      # in the file and in the zip
os.remove(os.path.join(W, "docs", "infra", "app.toml"))
open(os.path.join(W, "docs", "stack", "Dockerfile"), "w").write("FROM alpine\nRUN echo changedmarker\n")
open(os.path.join(W, "docs", "new.md"), "w").write("newmarker alpine")
indexing.index_once(); searching.build_vocab(); step = dict(searching.vocab["words"])
searching.forget_words(); searching.build_vocab()
check("word list kept up to date", step == searching.vocab["words"] and "newmarker" in step
      and step["tomlmarker"] == before - 1)
check("new collections show up", "infra" in web.get("/api/collections").get_json()["collections"])

# saving from a page while the indexer is busy
os.makedirs(os.path.join(W, "docs", "many"))
for i in range(1500):
    open(os.path.join(W, "docs", "many", "n%d.txt" % i), "w").write("filler words number %d " % i * 40)
t = threading.Thread(target=indexing.index_once); t.start(); slow, n = 0, 0
while t.is_alive():
    s = time.time(); c = state.db()
    with c:
        c.execute("INSERT OR REPLACE INTO options(key, value) VALUES('test', ?)", (str(n),))
    c.close(); slow = max(slow, time.time() - s); n += 1; time.sleep(0.02)
check("pages can save while files are being indexed (%d times, slowest %.2f s)" % (n, slow), n > 5 and slow < 1, (n, slow))
check("and every file is there", con.execute("SELECT count(*) FROM files WHERE path LIKE 'many/%'").fetchone()[0] == 1500)

# one file that can't be stored doesn't take others with it
bad = {"problem": None, "partial": None, "digest": "x", "text": "t", "parts": [(1, object())], "acronyms": []}
try:
    indexing.store(con, "bad.txt", os.stat(HERE), None, dict(bad, parts=[(1, "x")], acronyms=[("A", object())])); check("bad file raises", False)
except Exception:
    con.commit(); check("a file is stored whole or not at all", not con.execute("SELECT 1 FROM files WHERE path='bad.txt'").fetchone())
con.close(); shutil.rmtree(W, ignore_errors=True)
print("all passed" if not failed else "%d failed" % failed); sys.exit(1 if failed else 0)
