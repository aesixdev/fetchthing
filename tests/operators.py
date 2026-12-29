"""Search operators, without a running server: OR, wildcards, -type:, intitle:, inurl:, site:, dates, newest first,
and that they work on every tab and don't upset the answer box, pins or "did you mean"."""
import os, re, shutil, sys, tempfile, time, zipfile
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
W = tempfile.mkdtemp(prefix="fetchthing-test-")
for name, path in {"DOCS_DIR": "docs", "UPLOAD_DIR": "up", "INBOX_DIR": "in", "PDFJS_DIR": "pdfjs"}.items():
    os.makedirs(os.path.join(W, path)); os.environ[name] = os.path.join(W, path)
os.environ.update(DB_PATH=os.path.join(W, "data", "index.db"), SHARE_CACHE_DIR=os.path.join(W, "cache"), INDEX_WORKERS="0",
                  USED_FOR="homelab", ADMIN_PASSWORD="", API_KEY="", TZ="America/New_York")
time.tzset()
failed = 0


def check(name, ok, got=""):
    global failed
    failed += not ok
    print("PASS" if ok else "FAIL", name, "" if ok else repr(got)[:400])


FILES = {  # path: (text, when it changed)
    "Network/switches/core.txt": ("switch core vlan 20 interface Gi1/0/19 address 192.168.20.8", "2026-12-24 23:30"),
    "Network/switches/edge.txt": ("switch edge trunk interface Gi1/1/2 address 192.168.30.8", "2026-12-25 00:30"),
    "Network/routing.md": ("router notes about ospf and address 192.168.10.1", "2026-11-05 12:00"),
    "Media/backup-nas-daily.sh": ("rsync the pictures to the shelf", "2026-12-20 09:00"),
    "Media/journal.txt": ("journald and journalctl notes, vlan mention", "2025-06-01 12:00"),
    "Media/old backup/list.txt": ("iptables and nftables rules, trunk mention", "2024-02-29 12:00"),
    "units/shelf.service": ("[Unit]\nDescription=shelf vlan helper", "2026-12-26 08:00"),
    "units/shelf.timer": ("[Timer]\nOnCalendar=daily shelf", "2026-12-26 09:00"),
    "units/compose.yaml": ("network_mode: host\ncommand: running things", "2026-12-26 10:00"),
}
for rel, (text, when) in FILES.items():
    p = os.path.join(W, "docs", *rel.split("/")); os.makedirs(os.path.dirname(p), exist_ok=True)
    open(p, "w").write(text); t = time.mktime(time.strptime(when, "%Y-%m-%d %H:%M")); os.utime(p, (t, t))
with zipfile.ZipFile(os.path.join(W, "docs", "Media", "bundle.zip"), "w") as z:
    z.writestr("a.txt", "zipmarker vlan first"); z.writestr("b.txt", "zipmarker trunk second")
t = time.mktime((2026, 12, 1, 12, 0, 0, 0, 0, -1)); os.utime(os.path.join(W, "docs", "Media", "bundle.zip"), (t, t))
up = os.path.join(W, "up", "Network"); os.makedirs(up); open(os.path.join(up, "added.txt"), "w").write("uploadmarker vlan")

import logging; logging.disable(logging.CRITICAL)
import server, state, indexing, searching, words, answers
from web import app
state.init_db(); con = state.db(); server.overview.init_db(con); con.close()
indexing.index_once(); searching.build_vocab()
app.testing = True
web = app.test_client()
api = lambda q, **more: web.get("/api/search", query_string={"q": q, "num": 50, **more}).get_json()
order = lambda q, **more: [r["path"].split("/")[-1] for r in api(q, **more)["results"]]
find = lambda q, **more: set(order(q, **more))


def finds(q, *want, **more):
    got = find(q, **more)
    check(q + (" " + str(more) if more else ""), got == set(want), got)


VLAN, ALL = {"core.txt", "journal.txt", "shelf.service", "bundle.zip", "added.txt"}, set(p.split("/")[-1] for p in FILES) | {"bundle.zip", "added.txt"}
finds("vlan", *VLAN)
# leaving types out
finds("vlan -type:txt", "shelf.service", "bundle.zip")
finds("vlan -type:txt -filetype:zip", "shelf.service")
finds("vlan type:txt", "core.txt", "journal.txt", "added.txt")
finds("vlan ext:service OR ext:zip", "shelf.service", "bundle.zip")
check("only a minus finds nothing, as before", not find("-type:txt"))
# OR
finds("vlan OR trunk", *VLAN, "edge.txt", "list.txt")
finds("switch vlan OR trunk", "core.txt", "edge.txt")
finds("vlan OR trunk switch", "core.txt", "edge.txt")
finds("ospf OR iptables OR pictures", "routing.md", "list.txt", "backup-nas-daily.sh")
finds('"switch core" OR "switch edge"', "core.txt", "edge.txt")
finds("vlan OR trunk -switch", *(VLAN - {"core.txt"}), "list.txt")
finds("(vlan OR trunk) switch", "core.txt", "edge.txt")
finds("ospf OR", "routing.md"); finds("OR ospf", "routing.md"); finds("vlan or switch", "core.txt")
# wildcards
finds("192.168.20.*", "core.txt")
finds("192.168.*", "core.txt", "edge.txt", "routing.md")
finds("192.168.*.8", "core.txt", "edge.txt")
finds("Gi1/0/*", "core.txt"); finds("Gi1/*", "core.txt", "edge.txt")
finds("journalc*", "journal.txt"); finds("*tables", "list.txt"); finds("j*ctl", "journal.txt")
finds("runni*", "compose.yaml")
finds("network_*", "compose.yaml", "core.txt", "edge.txt", "routing.md", "added.txt")     # the folder Network counts too
finds("backup*.sh", "backup-nas-daily.sh")
finds("shelf *.service", "shelf.service"); finds("*.service", "shelf.service"); finds("*.service OR *.timer", "shelf.service", "shelf.timer")
finds("-*.txt vlan", "shelf.service", "bundle.zip")
finds("trunk -192.168.30.*", "list.txt", "bundle.zip")
for odd in ("*", "* * * * *", "a*", "**vlan**", "count(*)", "_*", "*_", "x*y*z*w*v*u", '"vlan *"', "-*", "OR", "OR OR OR", "vlan OR OR trunk", "site:", "site:/",
            "type:", "intitle:", 'intitle:"', "after:", "daterange:..", "daterange:5..", "after:reboot", "before:2026-99-99", "after:0001", "after:9999-12-31",
            "-after:2026-01-01", "(((", "intitle:* vlan", "NEAR(a b)", "title : x", "intitle:a*b OR inurl:*c", "\u201cvlan\u201d", "it's OR they're"):
    bad = [u for u in ("/", "/documents", "/images", "/api/search", "/overview") if web.get(u, query_string={"q": odd}).status_code not in (200, 400)]
    check("odd search %r works everywhere" % odd, not bad, bad)
finds("**vlan**", *VLAN)
finds("what about ospf?", "routing.md")
# names and folders
finds("intitle:backup", "backup-nas-daily.sh"); finds("inurl:backup", "backup-nas-daily.sh", "list.txt")
finds("intitle:shelf vlan", "shelf.service"); finds("shelf -intitle:shelf", "backup-nas-daily.sh")
finds("intitle:core OR intitle:edge", "core.txt", "edge.txt"); finds("intitle:core OR ospf", "core.txt", "routing.md")
finds("intitle:back*", "backup-nas-daily.sh"); finds('intitle:"nas daily"', "backup-nas-daily.sh")
finds("vlan site:Network", "core.txt", "added.txt"); finds("vlan site:network", "core.txt", "added.txt")
finds("site:Network/switches", "core.txt", "edge.txt"); finds("trunk -site:Media", "edge.txt")
finds('site:"Media/old backup"', "list.txt"); finds("site:Net"); finds("site:units OR site:Network/switches vlan", "shelf.service", "core.txt")
finds("zipmarker trunk intitle:bundle", "bundle.zip")
# dates: a day is a day here, not in UTC
finds("daterange:2026-12-24..2026-12-24", "core.txt"); finds("daterange:2026-12-24", "core.txt")
finds("daterange:2026-12-24..2026-12-25", "core.txt", "edge.txt"); finds("daterange:12/24/2026..12/25/2026", "core.txt", "edge.txt")
finds("before:2026-12-25 switch", "core.txt"); finds("after:2026-12-25 switch", "edge.txt")
finds("daterange:..2025-12-31", "journal.txt", "list.txt"); finds("daterange:2024", "list.txt"); finds("daterange:2026-11", "routing.md")
finds("after:2026-12-01 before:2026-12-21", "bundle.zip", "backup-nas-daily.sh")
finds("vlan daterange:2025-01-01..2025-12-31", "journal.txt")
check("dates alone: newest first", order("after:2026-12-25 before:2026-12-27") == ["compose.yaml", "shelf.timer", "shelf.service", "edge.txt"], order("after:2026-12-25 before:2026-12-27"))
check("newest first", order("switch OR ospf", sort="date")[:3] == ["edge.txt", "core.txt", "routing.md"], order("switch OR ospf", sort="date"))
pages = [api("site:Media OR site:units", sort="date", num=2, page=n)["results"] for n in range(1, 6)]
check("newest first, page by page", [r["path"].split("/")[-1] for p in pages for r in p] == order("site:Media OR site:units", sort="date"))
check("same files either way", find("vlan", sort="date") == VLAN)
# the pages
text = lambda u, **a: web.get(u, query_string=a).get_data(as_text=True)
r = web.get("/", query_string={"q": "vlan before:2020-01-01", "from": "2026-12-24", "to": "2026-12-25", "kind": "text", "page": "3"})
check("date boxes go into the search", r.status_code == 302 and r.location == "/?q=vlan+daterange%3A2026-12-24..2026-12-25&kind=text", r.location)
h = text("/", q="switch daterange:2026-12-24..2026-12-25", sort="date")
check("date boxes show the dates", 'name="from" value="2026-12-24"' in h and 'name="to" value="2026-12-25"' in h)
check("results show when they changed", "Changed Dec 25, 2026, 12:30 AM" in h and "Changed Dec 24, 2026, 11:30 PM" in h)
check("the choice stays in the links", 'name="sort" value="date"' in h and "newest first" in h.lower())
check("clearing the dates", web.get("/documents?q=vlan+daterange:2026..2026&from=&to=").location == "/documents?q=vlan")
h = text("/documents", q="switch", sort="date"); check("Documents: newest first", 0 < h.find(">edge.txt<") < h.find(">core.txt<"))
h = text("/view/Network/switches/core.txt", q="vlan OR 192.168.20.* intitle:core")
check("highlights what was found", 'const terms = ["vlan", "192 168 20"]' in h, re.findall("const terms.*", h))
check("zip opens at the file that matched", "zipview" in text("/", q="zipmarker trunk OR nothinghere intitle:bundle"))
# a folder, type or date chosen without any words lists its files
listed = lambda **a: sorted(r["path"].split("/")[-1] for r in web.get("/api/search", query_string={"num": 50, **a}).get_json()["results"])
units = ["compose.yaml", "shelf.service", "shelf.timer"]
check("only a folder", listed(**{"in": "units"}) == units, listed(**{"in": "units"}))
check("a folder inside it", listed(**{"in": "Network", "folder": "switches"}) == ["core.txt", "edge.txt"], listed(**{"in": "Network", "folder": "switches"}))
h = text("/", q="", **{"in": "Network"})
check("no raw template text", "{{" not in h and "names.one" not in h)
check("only the top of a folder", listed(**{"in": "units", "folder": "."}) == units and listed(**{"in": "Network", "folder": "."}) == ["added.txt", "routing.md"], listed(**{"in": "Network", "folder": "."}))
check("only a type", listed(kind="zip") == ["bundle.zip"], listed(kind="zip"))
check("nothing at all is still refused", web.get("/api/search").status_code == 400)
for u in ("/", "/documents"):
    h = text(u, q="", **{"in": "units"}); check(u + " lists a folder", all(n in h for n in units) and "core.txt" not in h and "Images for" not in h and 'id="overview"' not in h)
    check(u + " lists a type", "bundle.zip" in text(u, q="", kind="zip")); check(u + " newest", text(u, q="", when="year").count("shelf.service") >= 1)
check("the home page is still there", "home" in web.get("/?q=&in=").get_data(as_text=True) and "core.txt" not in text("/", q=""))
check("/open without words doesn't open something at random", web.get("/?q=&in=units&open=1").status_code == 200)
check("Images lists a folder", web.get("/images?q=&in=units").status_code == 200 and "Search for pictures" not in text("/images", q="", **{"in": "units"}))
# speed: nothing may read the whole page index to learn that a file has no pages
rows = lambda: dict((p, (lo, hi)) for p, lo, hi in state.db().execute("SELECT path, lo, hi FROM files LEFT JOIN page_rows ON fileid = id"))
good = rows(); check("every file's pages are looked up directly", all(hi is not None for _, hi in good.values()) and good["Media/journal.txt"] == (0, -1)
                     and good["Media/bundle.zip"][1] > 0, good)
con = state.db(); con.execute("DELETE FROM page_rows WHERE lo = 0"); con.commit(); con.close(); state.init_db()
check("an older index gets that at start-up", rows() == good, rows())
long = "filler words here. " * 9000 + "the vlan alone. " + "more filler. " * 50 + "a trunk carries each vlan here. " + "filler words here. " * 900
snip = words.quick_snippet(long, ["vlan", "trunk"])
check("long texts: the snippet has the words together", "\x02trunk\x03 carries each \x02vlan\x03" in snip and len(snip) < 400, snip)
check("long texts: whole words first", "\x02file\x03 is" in words.quick_snippet("filename x. " * 50 + "this file is it", ["file"]))
check("long texts: word starts otherwise", "\x02config\x03uration" in words.quick_snippet("the configuration", ["config"]))
# a share that's switched off is tried once, not once for every file
import shares
con = state.db()
with con:
    con.execute("INSERT INTO shares(name, url, files) VALUES('nas', 'smb://nas.invalid/x', 40)")
    con.executemany("INSERT INTO share_files VALUES('nas', ?, 10, 1)", [("f%d.txt" % i,) for i in range(40)])
con.close(); open(os.path.join(W, "docs", "late.txt"), "w").write("latemarker"); tries, real = [], indexing.share_fetch
def switched_off(rel, dest):
    tries.append(rel); raise shares.ShareOffline("off")
indexing.share_fetch = switched_off; indexing.index_once()
check("a share that's off is tried once, and the rest is indexed", len(tries) == 1 and find("latemarker") == {"late.txt"}, tries)
def one_bad(rel, dest):
    if rel.endswith("f7.txt"): raise shares.ShareError("that one file")
    open(dest, "w").write("sharemarker")
os.makedirs(os.path.join(W, "cache", ".indexing"), exist_ok=True)
indexing.share_fetch = one_bad; indexing.index_once(); indexing.share_fetch = real
con = state.db(); n = con.execute("SELECT count(*) FROM files WHERE path LIKE 'shares/nas/%'").fetchone()[0]; con.close()
check("back on: all its files, except one that can't be read", n == 39, n)
# the rest of fetchthing
check("operators are never corrected", searching.did_you_mean("intitle:swich after:2026-01-01 vlna* -swich") is None, searching.did_you_mean("intitle:swich after:2026-01-01 vlna* -swich"))
check("the words beside them are", searching.did_you_mean("swich intitle:core") == "switch intitle:core", searching.did_you_mean("swich intitle:core"))
check("plain searches keep their key", searching.query_key("Vlans trunking type:pdf") == "trunking vlan type:pdf")
check("searches with operators have their own", len({searching.query_key(q) for q in ("vlan trunk", "vlan OR trunk", "vlan trunk -type:pdf", "vlan trunk after:2026")}) == 4)
check("no card or comparison for them", answers.card_query("vlan OR trunk facts") is None and answers.compare_query("a* vs b") is None)
check("cards and comparisons as before", answers.card_query("ipv6 stats") == ("ipv6", "facts") and answers.compare_query("hsrp vs vrrp") == ("hsrp", "vrrp"))
shutil.rmtree(W, ignore_errors=True)
print("all passed" if not failed else "%d failed" % failed); sys.exit(1 if failed else 0)
