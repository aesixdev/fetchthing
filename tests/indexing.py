"""The indexer, on a few made-up files, without a running server: every file is indexed, quick ones first;
a file that crashes its reader is reported and stops nothing; what's left out or half-read is on the Problems
page; and reading side by side gives exactly the index that reading one at a time does."""
import os, sys, tempfile

ROOT = os.environ.get("FT_TEST_DIR") or tempfile.mkdtemp(prefix="fetchthing-test-")
os.environ.update(FT_TEST_DIR=ROOT, DOCS_DIR=ROOT + "/docs", UPLOAD_DIR=ROOT + "/uploads", INBOX_DIR=ROOT + "/inbox",
                  DB_PATH=ROOT + "/data/index.db", MAX_FILE_MB="2")
os.environ.setdefault("INDEX_WORKERS", "3")
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import readers

real = readers.read_document


def reader(full, ext, key, rel, hide):
    if "crash" in rel:
        os._exit(1)              # like a fault inside a PDF library: the whole process goes
    return real(full, ext, key, rel, hide)


failed = 0


def check(name, ok, got=None):
    global failed
    failed += not ok
    print("PASS" if ok else "FAIL", name, "" if ok or got is None else repr(got))


def main():
    import docx_maker
    import indexing, manage, server, state  # noqa: F401  (server adds the pages)
    from web import app
    readers.read_document = reader
    for d in ("docs/class", "uploads", "inbox", "data"):
        os.makedirs(os.path.join(ROOT, d), exist_ok=True)
    docs = ROOT + "/docs/class/"
    for i in range(12):
        docx_maker.docx(docs + "lesson %02d.docx" % i, "Hot Standby Router Protocol (HSRP) lesson%02d" % i, i)
    for i in range(5):
        open(docs + "note%d.txt" % i, "w").write("plain note%d password: hunter2" % i)
    docx_maker.docx(docs + "crash.docx", "never read", 3)
    open(docs + "broken.pdf", "wb").write(b"%PDF-1.4 not really" + b"x" * 5000)
    open(docs + "huge.txt", "w").write("x" * (3 * 1024 * 1024))
    docx_maker.pdf(docs + "half.pdf", ["words on page one, enough of them to count"] + [""] * 5)

    def contents():
        con = state.db()
        try:
            return (sorted(con.execute("SELECT f.path, f.problem, f.partial, f.hash, d.title, d.body, d.folder FROM files f "
                                       "JOIN docs d ON d.rowid = f.id")),
                    sorted(con.execute("SELECT f.path, p.page, p.body FROM pages p JOIN files f ON f.id = p.fileid")),
                    sorted(con.execute("SELECT f.path, a.short, a.long FROM acronyms a JOIN files f ON f.id = a.fileid")))
        finally:
            con.close()

    state.init_db()
    indexing.index_once()
    files, pages, acronyms = contents()
    by = {f[0].split("/")[-1]: f for f in files}
    check("every file is listed", len(files) == 20, len(files))
    check("documents beside a crash are still read", all("lesson%02d" % i in by["lesson %02d.docx" % i][5] for i in range(12)))
    check("the crash is reported", "crashed" in (by["crash.docx"][1] or ""), by["crash.docx"][1])
    check("an unreadable file is reported", "could not read" in (by["broken.pdf"][1] or ""), by["broken.pdf"][1])
    check("secrets stay hidden", "hunter2" not in by["note1.txt"][5] and "[hidden]" in by["note1.txt"][5])
    check("acronyms are learned", len(acronyms) == 12, len(acronyms))
    if not readers.TESSERACT:
        check("a half-read PDF says so", "5 of 6 pages" in (by["half.pdf"][2] or ""), by["half.pdf"][2])
    order = [m for _, _, m in state.recent_logs if m.startswith("indexed ")]
    check("status is cleared", not state.status["indexing"] and not state.status["left"] and not state.status["current"])
    check("smallest documents first", order.index("indexed class/lesson 00.docx") < order.index("indexed class/lesson 11.docx"))
    page = app.test_client().get("/admin?tab=problems").get_data(as_text=True)
    check("Problems page lists them all", all(n in page for n in ("crash.docx", "broken.pdf", "huge.txt", "Left out"))
          and "note1.txt" not in page)
    con = state.db()
    check("the count matches the page", manage.problem_count(con) == sum(g["total"] for g in manage.problem_groups(con)))
    con.close()

    os.remove(docs + "note0.txt"); os.remove(docs + "huge.txt")
    open(docs + "note1.txt", "w").write("changed words here")
    indexing.index_once()
    files, _, _ = contents()
    by = {f[0].split("/")[-1]: f for f in files}
    check("a deleted file goes, a changed one is read again", "note0.txt" not in by and "changed" in by["note1.txt"][5])
    check("a file no longer too big leaves the page", "huge.txt" not in app.test_client().get("/admin?tab=problems").get_data(as_text=True))

    os.remove(docs + "crash.docx")
    state.status["rebuild"] = True
    indexing.index_once()
    side_by_side = contents()
    indexing.INDEX_WORKERS = 0
    state.status["rebuild"] = True
    indexing.index_once()
    check("one at a time gives the same index", contents() == side_by_side)
    print("FAILED: %d" % failed if failed else "all fine")
    sys.exit(bool(failed))


if __name__ == "__main__":
    main()
