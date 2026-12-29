"""Search edge cases, against the class documents (in=fetchthing, folder=classes), on the results page as people
see it: the right document in the top 10, "Showing results for" when a typo is fixed, no fix for real terms, and no
errors for odd input. Searches are stored in ROT13 so this file can't teach the spelling checker its typos."""
import codecs, os, re, sys, html, urllib.request, urllib.parse
B = os.environ.get("BASE", "http://127.0.0.1:4000") + "/?in=fetchthing&folder=classes&q="
CASES = [
    ('UFEC', 'Implement HSRP.pdf', ''),
    ('Ufec Cerrzcgvba', 'Implement HSRP.pdf', ''),
    ('cerrzcgvat', 'Implement HSRP.pdf', ''),
    ('rgurepunaaryf', 'Tune EtherChannel.pdf', ''),
    ('ufec cerzcgvba', 'Implement HSRP.pdf', 'ufec cerrzcgvba'),
    ('rgurepunary', 'Tune EtherChannel.pdf', 'rgurepunaary'),
    ('qvssvr uryzna', 'Module 18.pptx', 'qvssvr uryyzna'),
    ('iyan gehax', '', 'iyna gehax'),
    ('fcnaavatgerr', '', 'fcnaavat gerr'),
    ('vagreiyna ebhgvat', 'Inter-VLAN Routing.pdf', 'vagre iyna ebhgvat'),
    ('Zbqhyr14', 'Module 14.pptx', 'zbqhyr 14'),
    ('vagre-iyna ebhgvat', 'Inter-VLAN Routing.pdf', ''),
    ('qvssvr-uryyzna', 'Module 18.pptx', ''),
    ('fcnaavat-gerr', 'RSTP and Advanced STP', ''),
    ('10.1.13.1/24', 'Inter-VLAN Routing.pdf', ''),
    ('10.21.0.254', 'Implement VRRP.pdf', ''),
    ('2001:qo8:npnq:1013::1/64', 'Inter-VLAN Routing.pdf', ''),
    ('2001:QO8:NPNQ:1013::1', 'Inter-VLAN Routing.pdf', ''),
    ('sr80::1:1', 'Inter-VLAN Routing.pdf', ''),
    ('Tv1/0/1', 'RSTP and Advanced STP', ''),
    ('t1/0/1', 'RSTP and Advanced STP', ''),
    ('TvtnovgRgurearg1/0/1', 'RSTP and Advanced STP', ''),
    ('s8r9.4s9o.7s80', 'RSTP and Advanced STP', ''),
    ('s8:r9:4s:9o:7s:80', 'RSTP and Advanced STP', ''),
    ('fgnaqol 116 cevbevgl 150', 'Implement HSRP.pdf', ''),
    ('Q1(pbasvt-vs)# fgnaqol 11 cerrzcg', 'Implement HSRP.pdf', ''),
    ('suec irefvba ieec i3', 'Implement VRRP.pdf', ''),
    ('"iveghny ebhgre erqhaqnapl cebgbpby"', 'Implement VRRP.pdf', ''),
    ('ufec -ieec', 'Implement HSRP.pdf', ''),
    ('ubj qb v pbasvther ufec cerrzcgvba', 'Implement HSRP.pdf', ''),
    ('ｈｓｒｐ', 'Implement HSRP.pdf', ''),
    ('qbg1d', '', ''),
    ('bfcsi3', '', ''),
    ('iyna10', '', ''),
    ('802.1d', '', ''),
    ('vcgnoyrf', '', ''),
    ('ocqhthneq', '', ''),
    ('rhv-64', '', ''),
    ('fun256', '', ''),
    ('fazci3', '', ''),
    ('802.11np', '', ''),
    ('cbegsnfg', '', ''),
    ('ufec*', 'Implement HSRP.pdf', ''),
    ('ARNE(ufec ieec)', '', ''),
    ('(', '', ''),
    ('"', '', ''),
    ('#', '', ''),
    ('ufec:', 'Implement HSRP.pdf', ''),
    ('nnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnn', '', ''),
    ('😀', '', ''),
    ('--', '', ''),
    ('-ufec', '', ''),
]
fails = 0
for q13, want_file, fix13 in CASES:
    q, want_fix = codecs.decode(q13, "rot13"), codecs.decode(fix13, "rot13")
    try:
        h = urllib.request.urlopen(B + urllib.parse.quote(q), timeout=30).read().decode()
    except Exception as e:
        print("FAIL %-32s error %s" % (q[:32], e)); fails += 1; continue
    titles = [html.unescape(t) for t in re.findall(r'class="title"[^>]*>([^<]+)<', h)]
    m = re.search(r'Showing results for <a[^>]*>(.*?)</a>', h, re.S)
    fixed = re.sub(r"<[^>]+>", "", html.unescape(m.group(1))).strip().lower() if m else ""
    problems = []
    if want_file and not any(want_file in t for t in titles[:10]):
        problems.append("%s not in the top 10" % want_file)
    if fixed != want_fix.lower():
        problems.append("fixed to %r, wanted %r" % (fixed, want_fix))
    fails += bool(problems)
    print(("FAIL " if problems else "ok   ") + "%-32s %s" % (q[:32], "; ".join(problems)))
print("\nall passed" if not fails else "\n%d failed" % fails); sys.exit(1 if fails else 0)
