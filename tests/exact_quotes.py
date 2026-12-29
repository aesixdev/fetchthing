"""Words in quotes are found exactly as written, however common their stem is; a new install indexes at once;
a document with enormous pictures, or one that crashes the picture finder, doesn't stop fetchthing.
Run in the Docker image: python tests/exact_quotes.py"""
import os, sys, tempfile, time


def main():
    work = tempfile.mkdtemp()
    docs = os.path.join(work, "docs") + "/"
    os.makedirs(docs + "avs/deep")
    os.environ.update(DOCS_DIR=docs, UPLOAD_DIR=work + "/up", INBOX_DIR=work + "/in", DB_PATH=work + "/data/index.db", ADMIN_PASSWORD="x")
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
    import zipfile
    put = lambda name, text: open(docs + name, "w", encoding="utf-8").write(text)
    put("keys.txt", "Pulsa la tecla Av Pag para ver el resto. " * 3)
    put("curl.txt", "RETURN VALUE A pointer to a string. AV AILABILITY This function was added in 7.12")
    put("ssl.h", "#pragma once\nnamespace avs::ssl { constexpr int SSL = 0x102; void init(); }")
    put("dwnldr.log", "Av Av Av Av\n" + "x y z\n" * 200 + "Initialize avs_fs_mout E:\\download\\ -> /download/")
    put("logs.txt", "logging logs logged")
    put("log.txt", "one log here, and a résumé")
    put("avs/deep/other.txt", "nothing about it")
    put("runs.txt", "native vlans are here")
    put("run.txt", "the native vlan is 99")
    with zipfile.ZipFile(docs + "pack.zip", "w") as z:
        z.writestr("a.txt", "Av Av Av Av"); z.writestr("b.txt", "the avs library"); z.writestr("c.txt", "avs too")
    os.makedirs(work + "/up"); os.makedirs(work + "/in")
    line = "2023-11-26 12:59:09 [Rcv] zz_fs_mount CDownloadSharedMemoryCommand::ExecuteGIJP Recv %d\n"
    with zipfile.ZipFile(docs + "dump.zip", "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("big.log", "".join(line % i for i in range(120000)) + "é zzlast")
    import server, indexing, state
    from searching import search
    state.init_db(); indexing.index_once(); indexing.build_vocab()
    failed = 0
    def check(what, ok, more=""):
        nonlocal failed
        failed += not ok
        print("ok  " if ok else "FAIL", what, "" if ok else more)
    names = lambda q, **k: sorted(r["name"] for r in search(q, 1, **k)[0])
    for q, want in {
        '"avs"': ["dwnldr.log", "other.txt", "pack.zip", "ssl.h"], '"AVS"': ["dwnldr.log", "other.txt", "pack.zip", "ssl.h"],
        '"av"': ["curl.txt", "dwnldr.log", "keys.txt", "pack.zip"], '"avs_fs_mout"': ["dwnldr.log"], '"log"': ["dump.zip", "dwnldr.log", "log.txt"],
        '"native vlan"': ["run.txt"], '"native vlans"': ["runs.txt"], '"resume"': ["log.txt"], '"résumé"': ["log.txt"],
        'native -"vlans"': ["run.txt"], '"avs" -"ssl"': ["dwnldr.log", "other.txt", "pack.zip"], 'intitle:"log"': ["dwnldr.log", "log.txt"],
        '"vlans" OR "ssl"': ["runs.txt", "ssl.h"], '"vlans" OR logged': ["dump.zip", "dwnldr.log", "log.txt", "logs.txt", "runs.txt"],
        '"vlans" nosuchword': ["runs.txt"], '"nosuchword" native': [], 'type:h "avs"': ["ssl.h"]}.items():
        check(q, names(q) == want, names(q))
    check("without quotes, other forms still count", {"keys.txt", "ssl.h"} <= set(names("avs")), names("avs"))
    check("only left out", "runs.txt" not in names('-"vlans" type:txt') and "run.txt" in names('-"vlans" type:txt'), names('-"vlans" type:txt'))
    by = {r["name"]: r for r in search('"avs"', 1)[0]}
    check("the snippet shows the exact word", "<b>avs</b>_fs_mout" in by["dwnldr.log"]["snippet"] and "<b>Av</b>" not in by["dwnldr.log"]["snippet"], by["dwnldr.log"]["snippet"])
    check("the right file in a zip", by["pack.zip"]["inside"] in ("b.txt", "c.txt") and [z["name"] for z in by["pack.zip"]["zip_also"]] in (["b.txt"], ["c.txt"]), by["pack.zip"]["zip_also"])
    for q in ("zz", '"zz"', '"zzlast"', "zzlast"):
        t = time.time(); r = search(q, 1)[0]; t = time.time() - t
        check("%s in a 10 MB log in a zip is quick" % q, len(r) == 1 and "<b>zz" in r[0]["snippet"] and t < 3, (t, r and r[0]["snippet"]))
    counts = {}; total = search('"avs"', 1, counts=counts)[1]
    check("the count is right", total == 4, total)
    c = server.app.test_client()
    page = c.get("/?q=%22avs%22").get_data(as_text=True)
    check("the page opens", "4 results for &#34;avs&#34;" in page or "4 results" in page)
    links = lambda url: [k for k in ("Images", "Scan notes", "Help", "Settings", "Manage") if ">%s</a>" % k in c.get(url, headers={"Authorization": "Basic eDp4"}).get_data(as_text=True)]
    for url in ("/", "/?q=avs", "/documents?q=avs", "/images?q=avs", "/help", "/settings", "/admin", "/admin/shares", "/admin/scan"):
        check("same links on " + url, len(links(url)) == 5, links(url))

    # watching thousands of folders is slow: indexing doesn't wait for it
    import threading
    def slow_watch(): time.sleep(6); return True
    indexing.watch = slow_watch
    put("late.txt", "brand new")
    threading.Thread(target=indexing.index_loop, daemon=True).start(); t = time.time()
    while not names('"brand new"') and time.time() - t < 5: time.sleep(0.1)
    check("indexing doesn't wait for watching", names('"brand new"') == ["late.txt"] and not state.status["watching"])

    # a file that kills the picture finder, and one with too much in it
    import readers
    from pictures import images_pass
    r = readers.Readers(1)
    open(docs + "bad.pdf", "wb").write(b"%PDF-1.4 broken")
    got = r.pictures(docs + "bad.pdf", ".pdf"); check("a broken PDF is reported", got[0] == [] and got[2], got)
    r.pool.submit(os._exit, 9) ; time.sleep(0.5)
    got = r.pictures(docs + "bad.pdf", ".pdf"); check("a crash stops only the picture finder", got[0] == [] and got[2], got)
    got = r.pictures(docs + "bad.pdf", ".pdf"); check("and it starts again", "crashed" not in (got[2] or "crashed"), got); r.close()
    print("all passed" if not failed else "%d failed" % failed); sys.exit(bool(failed))


if __name__ == "__main__":            # (the reader processes load this file too)
    main()
