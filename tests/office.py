"""PowerPoint and Word files drawn by the browser, without a running server: which viewer opens, what the
slide data says, files inside zips, secret files, damaged files, and that the viewer page can't run a document's code.
Give a real old .ppt file as an argument to check its slides too."""
import io, os, shutil, sys, tempfile, zipfile
from urllib.parse import unquote
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
W = tempfile.mkdtemp(prefix="fetchthing-test-")
for name, path in {"DOCS_DIR": "docs", "UPLOAD_DIR": "up", "INBOX_DIR": "in", "PDFJS_DIR": "pdfjs"}.items():
    os.makedirs(os.path.join(W, path)); os.environ[name] = os.path.join(W, path)
os.environ.update(DB_PATH=os.path.join(W, "data", "index.db"), SHARE_CACHE_DIR=os.path.join(W, "cache"), INDEX_WORKERS="0",
                  ADMIN_PASSWORD="", API_KEY="", SOFFICE="")
failed = 0


def check(name, ok, got=""):
    global failed
    failed += not ok
    print("PASS" if ok else "FAIL", name, "" if ok else repr(got)[:300])


from pptx import Presentation
from pptx.util import Inches
from PIL import Image
deck = Presentation()
for i in range(3):
    s = deck.slides.add_slide(deck.slide_layouts[1])
    s.shapes.title.text = "Slide title %d" % (i + 1); s.placeholders[1].text = "bodymarker%d" % (i + 1)
deck.slides[1].notes_slide.notes_text_frame.text = "notemarker"
buf = io.BytesIO(); deck.save(buf); pptx = buf.getvalue()
art = Image.new("RGB", (256, 144), "teal"); art.paste("white", (20, 20, 200, 60)); thumb = io.BytesIO(); art.save(thumb, "JPEG")
with zipfile.ZipFile(os.path.join(W, "docs", "a deck #1.pptx"), "w") as out, zipfile.ZipFile(io.BytesIO(pptx)) as z:
    for n in z.namelist():
        if n != "docProps/thumbnail.jpeg":
            out.writestr(n, z.read(n))
    out.writestr("docProps/thumbnail.jpeg", thumb.getvalue())
word = ('<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body><w:p><w:r><w:t>wordmarker</w:t></w:r></w:p></w:body></w:document>')
with zipfile.ZipFile(os.path.join(W, "docs", "letter.docx"), "w") as z:
    z.writestr("[Content_Types].xml", '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="xml" ContentType="application/xml"/><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/></Types>')
    z.writestr("_rels/.rels", '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="r1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/></Relationships>')
    z.writestr("word/document.xml", word)
open(os.path.join(W, "docs", "broken.ppt"), "wb").write(b"not a presentation")
open(os.path.join(W, "docs", "broken.pptx"), "wb").write(b"not a presentation")
with zipfile.ZipFile(os.path.join(W, "docs", "pack.zip"), "w") as z:
    z.writestr("talks/inner.pptx", pptx); z.writestr("id_rsa.pptx", pptx); z.writestr("readme.txt", "hello")
import logging; logging.disable(logging.CRITICAL)
import server, state, indexing, previews, oldppt
from web import app
state.init_db(); con = state.db(); server.overview.init_db(con); con.close()
indexing.index_once()
c = app.test_client()

r = c.get("/view/a%20deck%20%231.pptx?q=bodymarker2&page=2").get_data(as_text=True)
u = unquote(r)
check("a .pptx opens in the slide viewer", "/office/viewer#" in r and '"kind": "pptx"' in u and '"page": 2' in u, u[-900:])
check("its address survives spaces and #", '"/raw/a%20deck%20%231.pptx"' in u, u[-900:])
r = c.get("/view/letter.docx?q=wordmarker").get_data(as_text=True)
check("a .docx opens in the Word viewer", '"kind": "docx"' in unquote(r))
r = c.get("/view/letter.docx?text=1").get_data(as_text=True)
check("text only is still there", "wordmarker" in r and "/office/viewer" not in r)
r = c.get("/view/a%20deck%20%231.pptx?text=1").get_data(as_text=True)
check("text-only slides too", "bodymarker3" in r and "/office/viewer" not in r)

r = c.get("/office/viewer")
csp = r.headers.get("Content-Security-Policy", "")
check("the viewer allows only its own scripts", "script-src 'self';" in csp and "default-src 'none'" in csp and "frame-ancestors 'self'" in csp, csp)
check("and has none written into the page", "<script>" not in r.get_data(as_text=True) and " onclick" not in r.get_data(as_text=True))
for p in ("office.js", "office.css", "vendor/office/pptx-renderer.js", "vendor/office/docx-preview.js", "vendor/office/jszip.min.js"):
    check("static " + p, c.get("/static/" + p).status_code == 200)

d = c.get("/office/data/a%20deck%20%231.pptx").get_json()
check("slide text and notes", [s["text"].split("\n")[-1] for s in d["slides"]] == ["bodymarker1", "bodymarker2", "bodymarker3"]
      and d["slides"][1]["notes"] == "notemarker", d)
check("damaged .ppt", c.get("/office/data/broken.ppt").status_code == 422)
check("damaged .pptx", c.get("/office/data/broken.pptx").status_code == 422)
check("the page of a damaged file still opens", c.get("/view/broken.ppt").status_code == 200)
check("only for slides", c.get("/office/data/letter.docx").status_code == 404)
check("no way out of the folder", c.get("/office/data/../../etc/passwd").status_code in (400, 403, 404))
check("missing file", c.get("/office/data/none.pptx").status_code == 404)

import reading
with zipfile.ZipFile(os.path.join(W, "docs", "pack.zip")) as z:
    nums = {m.filename: i for i, m in reading.zip_members(z)}
r = unquote(c.get("/zipview/pack.zip?n=%d&q=bodymarker1" % nums["talks/inner.pptx"]).get_data(as_text=True))
check("a deck inside a zip opens as slides", '"kind": "pptx"' in r and "/zipitem/pack.zip?n=" in r, r[-900:])
d = c.get("/office/data/pack.zip?n=%d" % nums["talks/inner.pptx"]).get_json()
check("and its slide data", len(d["slides"]) == 3, d)
check("a text file in a zip isn't slides", c.get("/office/data/pack.zip?n=%d" % nums["readme.txt"]).status_code == 404)
check("a number that isn't there", c.get("/office/data/pack.zip?n=999").status_code == 404)
left = [f for f in os.listdir(tempfile.gettempdir()) if f.endswith(".pptx")]
check("no temporary copies left", not left, left)

con = state.db(); fid = con.execute("SELECT id FROM files WHERE path LIKE 'a deck%'").fetchone()[0]; con.close()
r = c.get("/cover/%d.webp" % fid)
check("cover from the picture Office saved", r.status_code == 200 and Image.open(io.BytesIO(r.data)).size == (256, 144), r.status_code)

blank = io.BytesIO(); Image.new("RGB", (256, 144), "white").save(blank, "JPEG")
for name, pic in (("x1.pptx", thumb), ("x2.pptx", blank)):
    with zipfile.ZipFile(os.path.join(W, name), "w") as z:
        z.writestr("docProps/thumbnail.jpeg", pic.getvalue())
check("a blank page 1 is no cover", previews.own_thumbnail(os.path.join(W, "x2.pptx")) is None)
asked = []; previews.safe_path, keep = (lambda p: asked.append(p)), previews.safe_path
check("listing a share's deck doesn't fetch it", previews.cover_source("shares/nas/x1.pptx", 1, 2) is None and not asked, asked)
previews.share_cover("shares/nas/x1.pptx", os.path.join(W, "x1.pptx"), 1, 2)
check("its cover is kept while its pictures are read", previews.cover_source("shares/nas/x1.pptx", 1, 2) and not asked, asked)
previews.safe_path = keep

# made-up records: a damaged old deck must end in an error or an empty slide, never hang
o = oldppt.OldPpt.__new__(oldppt.OldPpt)
import random, struct
random.seed(4)
for _ in range(300):
    o.b = bytes(random.randrange(256) for _ in range(200)); o.fonts = {}; o.pics = o.b; o.blips = [0]
    list(oldppt.records(o.b, 0, len(o.b))); o.picture(1)
    try:
        o.text_styles(oldppt.Rec(0, 0, 0, 0, 200), 50); o.master_style(oldppt.Rec(0, 1, 0, 0, 200))
    except struct.error:
        pass
check("damaged records end", True)
for path in sys.argv[1:]:
    whole = open(path, "rb").read()
    d = oldppt.slides(path)
    check("real .ppt: " + os.path.basename(path), d["slides"] and any(oldppt.text_of(s) for s in d["slides"]) and d["w"] > 100, d["w"])
    old = {n for n, _ in reading.ppt_pages(path) if n}
    check("  same slides as search has", max(old) <= len(d["slides"]), (max(old), len(d["slides"])))
    texts = [" ".join(" ".join(oldppt.text_of(s)).split()) for s in d["slides"]]
    lost = [(n, t[:40]) for n, t in reading.ppt_pages(path) if n and " ".join(t.split()) not in texts[n - 1]]
    check("  every slide text is drawn", not lost, lost[:5])
    errors = set()
    for k in range(40):
        b = bytearray(whole)
        for _ in range(60):
            b[random.randrange(2048, len(b))] = random.randrange(256)
        open(os.path.join(W, "docs", "x.ppt"), "wb").write(b)
        r = c.get("/office/data/x.ppt"); errors.add(r.status_code)
    check("  damaged copies answer properly", errors <= {200, 422}, errors)
shutil.rmtree(W, ignore_errors=True)
print("%d failed" % failed if failed else "all passed")
sys.exit(bool(failed))
