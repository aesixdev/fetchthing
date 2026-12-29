"""Checks for the Documents tab, over HTTP (and one in headless Firefox). Run with the app on :4000."""
import os, re, sys, time, html, urllib.request, datetime
B = os.environ.get("BASE", "http://127.0.0.1:4000")
fails = 0
def check(name, ok, detail=""):
    global fails; fails += not ok; print(("PASS " if ok else "FAIL ") + name, detail if not ok or detail else "")
def get(u):
    with urllib.request.urlopen(B + u) as r:
        return r.status, r.headers.get("Content-Type", ""), r.read()
def page(u):
    return get(u)[2].decode()
def cards(h):
    return re.findall(r'<article class="doc">(.*?)</article>', h, re.S)
def dates(h):
    return [datetime.datetime.strptime(d, "%b %d, %Y") for d in
            re.findall(r'class="doc-by">[^<]*· ([A-Z][a-z]{2} \d{1,2}, \d{4})</div>', h)]

h = page("/?q=vlan")
check("All tab links to Documents", 'href="/documents?q=vlan"' in h)
h = page("/documents?q=vlan")
check("Documents tab is the current one", re.search(r'href="/documents\?q=vlan"\s+class="on"', h) is not None)
cs = cards(h)
check("10 cards on page 1", len(cs) == 10, len(cs))
check("every card has a title, place and date", all('class="doc-title"' in c and 'class="doc-by"' in c for c in cs))
covers = re.findall(r'src="(/cover/\d+\.webp\?v=[0-9a-f]+)"', h)
check("PDF/Office cards have covers", len(covers) >= 5, len(covers))
st, ct, body = get(covers[0])
check("a cover is a webp image", st == 200 and ct == "image/webp" and body[:4] == b"RIFF", ct)
check("cards without a cover get a paper sheet", '<span class="paper">' in h)
check("search inside: page numbers link to that page", re.search(r'class="doc-hits">Matches on \d+ slides:.*?href="/view/[^"]+&page=\d+"', h, re.S) is not None)
check("zip cards list matching files", 'class="doc-hits doc-files"' in h)
# (its own search, so it doesn't depend on how app.py ranks for "vlan" among everything indexed)
check("code files keep their name", '>app.py</a>' in page("/documents?q=trim_share_cache"))
try:
    get("/cover/999999.webp"); check("unknown cover is a 404", False)
except urllib.error.HTTPError as e:
    check("unknown cover is a 404", e.code == 404)
tot = int(re.search(r"About (\d+) documents", h).group(1))
h2 = page("/documents?q=vlan&page=2")
check("page 2 has different documents", cards(h2) and cards(h2)[0] != cs[0])
check("pager shows page 2 as current", "<b>2</b>" in h2)
hd = page("/documents?q=vlan&sort=date")
d = dates(hd)
check("sorted by date: newest first", d == sorted(d, reverse=True) and len(d) == 10, [x.date().isoformat() for x in d][:4])
check("sorted by date: same total", int(re.search(r"About (\d+) documents", hd).group(1)) == tot)
check("sort is kept by the type menu", "kind=pdf&amp;sort=date" in hd or "kind=pdf&sort=date" in hd)
hp = page("/documents?q=vlan&kind=pdf")
check("type filter: only PDFs", all("<span class=\"doc-ext\">PDF</span>" in c for c in cards(hp)) and cards(hp))
check("type menu shows the choice", ">PDFs</summary>" in hp)
hc = page("/documents?q=vlan&in=fetchthing")
check("class choice is shown", ">fetchthing</summary>" in hc)
nonsense = "zq" + "xv" + str(int(time.time()))  # made up here, so this file can't match it
hn = page("/documents?q=" + nonsense)
check("no results message", "No documents match" in hn and "About 0" not in hn)
check("empty search explains the tab", "Search whole documents" in page("/documents"))

# the /documents command, in a browser
try:
    from selenium import webdriver
    from selenium.webdriver.common.by import By
    from selenium.webdriver.common.keys import Keys
    from selenium.webdriver.firefox.service import Service
    o = webdriver.FirefoxOptions(); o.add_argument("--headless")
    drv = webdriver.Firefox(options=o, service=Service("/snap/bin/geckodriver"))
    try:
        drv.get(B + "/"); box = drv.find_element(By.CSS_SELECTOR, "input.box")
        box.send_keys("/doc"); time.sleep(.5); box.send_keys(Keys.ENTER); time.sleep(.3)
        box.send_keys("hsrp", Keys.ENTER); time.sleep(1.5)
        check("/documents searches on the Documents tab", drv.current_url.startswith(B + "/documents?") and "q=hsrp" in drv.current_url, drv.current_url)
        chip = drv.find_elements(By.CSS_SELECTOR, ".cmdchip")
        check("Documents tab starts with its chip", bool(chip) and "DOCUMENTS" in chip[0].text.upper())
    finally:
        drv.quit()
except ImportError:
    print("skip browser check (no selenium)")
print("\nall passed" if not fails else "\n%d failed" % fails); sys.exit(1 if fails else 0)
