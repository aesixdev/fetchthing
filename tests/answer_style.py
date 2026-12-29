import base64, json, re, sys, urllib.request, urllib.parse, http.cookiejar
B = "http://127.0.0.1:4000"
def cookie(d): return base64.urlsafe_b64encode(json.dumps(d).encode()).decode()
def page(q, c=None):
    req = urllib.request.Request(B + "/?q=" + urllib.parse.quote(q), headers={"Cookie": "ft_prefs=" + c} if c else {})
    h = urllib.request.urlopen(req).read().decode()
    ov = 'id="overview"' in h
    auto = re.search(r'data-auto="(\d)"', h)
    ans = re.search(r'<section class="answer"[^>]*>', h)
    return {"overview": ov and (auto.group(1) == "1" and "auto" or "button"),
            "passage": (ans and ("hidden-fallback" if "data-fallback" in ans.group(0) else "shown")) or "none",
            "card": 'class="card' in h}
fails = 0
def check(name, got, want):
    global fails
    ok = got == want; fails += not ok
    print(("PASS " if ok else "FAIL ") + name, got if ok else f"got {got}, want {want}")
Q, KW, CARD = "what is a native vlan", "native vlan", "hsrp facts"
for style, want_q, want_kw in [
        ("ai",      {"overview": "auto",   "passage": "hidden-fallback"}, {"overview": "button", "passage": "shown"}),
        ("passage", {"overview": False,    "passage": "shown"},           {"overview": False,    "passage": "shown"}),
        ("off",     {"overview": False,    "passage": "none"},            {"overview": False,    "passage": "none"})]:
    c = cookie({"answer_style": style})
    r = page(Q, c); check(f"{style:7s} question", {k: r[k] for k in want_q}, want_q)
    r = page(KW, c); check(f"{style:7s} keywords", {k: r[k] for k in want_kw}, want_kw)
    check(f"{style:7s} topic card", page(CARD, c)["card"], style != "off")
check("no cookie = ai", {k: page(Q)[k] for k in ("overview", "passage")}, {"overview": "auto", "passage": "hidden-fallback"})
# browsers that saved settings before the choice existed
check("old: answers+overview", page(Q, cookie({"answers": True, "overview": True}))["overview"], "auto")
check("old: answers only",     page(Q, cookie({"answers": True, "overview": False}))["passage"], "shown")
check("old: answers off",      page(Q, cookie({"answers": False, "overview": True}))["passage"], "none")
check("bad value -> ai",       page(Q, cookie({"answer_style": "zzz"}))["overview"], "auto")
# saving the form
jar = http.cookiejar.CookieJar(); op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
op.open(B + "/settings", data=urllib.parse.urlencode({"theme": "fetchthing", "mode": "auto", "per_page": "10",
        "answer_style": "passage", "back": "/"}).encode())
saved = json.loads(base64.urlsafe_b64decode([c.value for c in jar if c.name == "ft_prefs"][0]))
check("settings form saves answer_style", saved.get("answer_style"), "passage")
html = op.open(B + "/settings").read().decode()
check("settings page shows passage checked", bool(re.search(r'value="passage" checked', html)), True)
print("\nall passed" if not fails else f"\n{fails} failed"); sys.exit(1 if fails else 0)
