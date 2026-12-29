"""Starts fetchthing: the database, the PDF viewer, the background loops and the web server."""
import faulthandler
import os
import threading
import zipfile

import overview
from config import DOCS_DIR, HOST, INBOX_DIR, MAX_UPLOAD_MB, PDFJS_DIR, PDFJS_VERSION, PORT, SOFFICE, UPLOAD_DIR, DB_PATH
from state import db, init_db, log
from web import app
from pictures import images_loop
from shares_sync import shares_loop
from indexing import index_loop
from inbox import inbox_loop
import pages, manage, api, firstrun  # noqa: F401  (these add their pages to the web app)


def ensure_pdfjs():
    """The Docker image ships the PDF viewer; when run directly, fetch it once on first start."""
    if os.path.isfile(os.path.join(PDFJS_DIR, "web", "viewer.html")):
        return
    import io
    import urllib.request
    url = ("https://github.com/mozilla/pdf.js/releases/download/v{0}/pdfjs-{0}-dist.zip"
           .format(PDFJS_VERSION))
    log.info("downloading the PDF viewer (pdf.js %s), one time only…", PDFJS_VERSION)
    try:
        data = urllib.request.urlopen(url, timeout=60).read()
        zipfile.ZipFile(io.BytesIO(data)).extractall(PDFJS_DIR)
    except Exception as e:
        log.error("could not download the PDF viewer (%s). PDFs and Office previews won't open "
                  "until it's in %s. Check the internet connection and restart.", e, PDFJS_DIR)


def start():
    faulthandler.enable()        # a crash in a library says where in the log, instead of nothing
    for d in (DOCS_DIR, UPLOAD_DIR, INBOX_DIR):
        os.makedirs(d, exist_ok=True)
    new = not os.path.exists(DB_PATH)
    init_db()
    con = db()
    overview.init_db(con)
    con.close()
    firstrun.check_first_run(new)
    ensure_pdfjs()
    if not SOFFICE:
        log.info("LibreOffice not found (it's optional): Excel and old .doc files are shown as plain tables and text")
    threading.Thread(target=index_loop, daemon=True).start()
    threading.Thread(target=inbox_loop, daemon=True).start()
    threading.Thread(target=images_loop, daemon=True).start()
    threading.Thread(target=shares_loop, daemon=True).start()


def main():
    start()
    from waitress import serve
    log.info("fetchthing on http://%s:%d, searching %s and %s",
             "localhost" if HOST in ("0.0.0.0", "::") else HOST, PORT, DOCS_DIR, UPLOAD_DIR)
    serve(app, host=HOST, port=PORT, threads=8, max_request_body_size=int(MAX_UPLOAD_MB * 1024 * 1024))
