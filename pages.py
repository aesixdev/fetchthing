"""The pages everyone sees: search, images, documents, the viewer and settings."""
import json
import os
import re
import shutil
import sqlite3
import tempfile
import time
import zipfile
from contextlib import contextmanager
from urllib.parse import quote, urlencode, urlparse
from flask import Response, abort, jsonify, redirect, render_template, request, send_file, send_from_directory
from werkzeug.exceptions import HTTPException

import hide_secrets
import highlight
import oldppt
import overview
from config import (ARCHIVE_EXT, EBOOK_EXT, HTML_EXT, MAX_VIEW_ROWS, OFFICE_EXT, PDFJS_DIR, PREVIEW_DIR,
                    SHEET_EXT, SOFFICE, SUPPORTED, TEXT_EXT, UPLOAD_PREFIX, ZIP_READ_MB, file_type)
from state import USES, db, hiding_secrets, images_status, log, status, used_for
from reading import (decode_text, doc_text, epub_text, extract, ppt_text, pptx_slides, preview_path, read_text,
                     sheet_rows, zip_member_text, zip_members)
from library import (HEX_RE, UNSORTED, ancestors, classes, doc_count, folder_tree, human_size, image_paths,
                     no_secret_file, own_tags, preview_key, safe_path, split_class, zip_view_url)
from web import app
from words import dates_in, expansions, fts, in_file, in_text, merge_phrases, parse, parse_query, parse_terms, with_dates
from previews import COVER_DIR, cover_source, make_cover, preview_state
from pictures import search_images
from searching import (KINDS, KIND_OF, WHENS, did_you_mean, log_search, mark_changes, often_for, pinned_for,
                       read_filters, record_open, record_view, search, suggestions)
from answers import (best_answer, card_query, compare_card, compare_query, looks_like_question,
                     overview_passages, topic_card)


def pdf_viewer_url(pdf_url, terms, page=None):
    url = "/pdfjs/web/viewer.html?file=%s" % quote(pdf_url, safe="")
    prefs = get_prefs()
    params = []
    if prefs["jump"] and page:
        params.append("page=%d" % page)     # the slide/page the search matched best
    # the PDF viewer always jumps to what it highlights, so it needs both settings on
    if prefs["jump"] and prefs["highlight"] and terms:
        params.append("search=" + quote(" ".join(terms)))
    return url + ("#" + "&".join(params) if params else "")


BROWSER_DRAWN = {".pptx", ".ppt", ".docx"}   # drawn by the browser itself (static/office.js): no conversion


def office_viewer_url(kind, file_url, data_url, text_url, terms, page=None):
    prefs = get_prefs()
    return "/office/viewer#" + quote(json.dumps({
        "kind": kind, "file": file_url, "data": data_url, "pic": data_url, "text": text_url, "page": page,
        "terms": terms, "jump": bool(prefs["jump"]), "highlight": bool(prefs["highlight"]),
        "dark": {"auto": "auto", "dark": True}.get(prefs["mode"], False)}))


@app.route("/office/viewer")
def office_viewer():
    resp = Response(render_template("office.html"))
    # documents are other people's files: nothing in one may run, or load anything from elsewhere
    resp.headers["Content-Security-Policy"] = (
        "default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' blob: data:; "
        "media-src 'self' blob: data:; font-src 'self' blob: data:; connect-src 'self' blob: data:; "
        "worker-src 'self' blob:; frame-ancestors 'self'; base-uri 'none'; form-action 'none'")
    return resp


@contextmanager
def office_file(rel):
    """The PowerPoint file a request is about: the file itself, or ?n= inside a zip (as a temporary copy)."""
    no_secret_file(rel)
    full = safe_path(rel)
    n = request.args.get("n", type=int)
    if n is None:
        yield full, file_type(full)
        return
    if file_type(full) not in ARCHIVE_EXT:
        abort(404)
    with zipfile.ZipFile(full) as z:
        m = next((m for i, m in zip_members(z) if i == n), None)
        if m is None or m.flag_bits & 0x1 or m.file_size > ZIP_READ_MB * 1024 * 1024:
            abort(404)
        name = m.filename.replace("\\", "/")
        no_secret_file(name)
        ext = file_type(name)
        fd, tmp = tempfile.mkstemp(suffix=ext)
        try:
            with os.fdopen(fd, "wb") as out, z.open(m) as src:
                shutil.copyfileobj(src, out)
            yield tmp, ext
        finally:
            os.remove(tmp)


@app.route("/office/data/<path:rel>")
def office_data(rel):
    """For the slide viewer: what each slide says and its notes; for an old .ppt also where everything
    sits, and with ?pic= one of its pictures."""
    with office_file(rel) as (path, ext):
        try:
            if ext == ".pptx":
                return jsonify({"slides": [{"text": "\n".join(s["lines"]), "notes": s["notes"]} for s in pptx_slides(path)]})
            if ext == ".ppt":
                pic = request.args.get("pic", type=int)
                if pic is not None:
                    got = oldppt.OldPpt(path).picture(pic)
                    if not got or not got[1]:
                        abort(404)
                    resp = Response(got[1], mimetype=got[0])
                    resp.headers["X-Content-Type-Options"] = "nosniff"
                    resp.headers["Cache-Control"] = "private, max-age=3600"
                    return resp
                deck = oldppt.slides(path)
                for s in deck["slides"]:
                    s["text"] = "\n".join(oldppt.text_of(s))
                return jsonify(deck)
        except HTTPException:
            raise
        except Exception as e:
            log.warning("could not read the slides of %s: %s", rel, e)
            return jsonify({"error": str(e) or type(e).__name__}), 422
    abort(404)


@app.route("/suggest")
@app.route("/api/suggest")
def suggest():
    return jsonify(suggestions(request.args.get("q", "")[:200]))


@app.route("/overview")
def overview_json():
    """The AI overview for a search, as JSON. The results page asks for it after it has loaded."""
    if not overview.ENABLED:
        return jsonify({"none": "The AI overview is turned off on this server."})
    q = request.args.get("q", "").strip()
    scope = request.args.get("in", "").strip("/")
    if scope not in classes():
        scope = ""
    if not q:
        return jsonify({"none": "Nothing was searched for."})
    passages = overview_passages(q, scope)
    con = db()
    try:
        return jsonify(overview.overview(q, scope, passages, con))
    except Exception:
        log.exception("AI overview failed for %r", q)
        return jsonify({"error": "AI overview failed. See Manage → Log."})
    finally:
        con.close()


# ---------------------------------------------------------------- personal settings
# Saved per browser in a cookie, so everyone using the server can pick their own.
THEMES = {
    "fetchthing": "fetchthing: the house style",
    "classic": "Classic: clean and white, multicolor logo (Google-like)",
    "bold": "Bold: blue accents, results on cards (Bing-like)",
    "friendly": "Friendly: warm orange accents, roomy (DuckDuckGo-like)",
}
DEFAULT_PREFS = {"theme": os.environ.get("DEFAULT_THEME", "fetchthing"), "mode": "auto",
                 "new_tab": True, "jump": True, "highlight": True, "per_page": 10, "answers": True,
                 "overview": True, "answer_style": "ai"}
# What's shown above the results (Settings -> "Above the results, show"):
#   "passage": the passage that best answers the search (the answer box), plus topic cards and comparisons
#   "ai":      an AI overview instead of that passage (the passage is the fallback), plus cards and comparisons
#   "off":     none of them
ANSWER_STYLES = ("passage", "ai", "off")


def encode_prefs(prefs):
    import base64, json  # base64 keeps the cookie free of quotes and commas
    return base64.urlsafe_b64encode(json.dumps(prefs).encode()).decode()


def get_prefs():
    import base64, json
    prefs = dict(DEFAULT_PREFS)
    try:
        saved = json.loads(base64.urlsafe_b64decode(request.cookies.get("ft_prefs", "").encode()) or b"{}")
        prefs.update({k: v for k, v in saved.items() if k in DEFAULT_PREFS})
        if "answer_style" not in saved and ("answers" in saved or "overview" in saved):
            # saved before the choice existed: two checkboxes, answer box and AI overview
            prefs["answer_style"] = ("off" if not saved.get("answers", True)
                                     else "ai" if saved.get("overview", True) else "passage")
    except (ValueError, AttributeError, TypeError):
        pass
    if prefs["answer_style"] not in ANSWER_STYLES:
        prefs["answer_style"] = "ai"
    if prefs["answer_style"] == "ai" and not overview.ENABLED:
        prefs["answer_style"] = "passage"  # the AI overview is turned off on this server
    # what the rest of the code reads: cards and the answer box, and the AI overview
    prefs["answers"] = prefs["answer_style"] != "off"
    prefs["overview"] = prefs["answer_style"] == "ai"
    if prefs["theme"] not in THEMES:
        prefs["theme"] = "fetchthing"
    if prefs["mode"] not in ("auto", "light", "dark"):
        prefs["mode"] = "auto"
    if prefs["per_page"] not in (10, 20, 50):
        prefs["per_page"] = 10
    return prefs


@app.context_processor
def inject_prefs():
    return {"prefs": get_prefs(), "command_data": command_data, "names": USES[used_for()], "use": used_for()}


def command_data():
    """What the / commands in the search box offer: classes and their folders for /folder,
    kinds of file for /type, and how recent for /new. Called by templates that have a search box."""
    folders = folder_tree()
    targets = []
    for cls in sorted(folders, key=lambda t: (t in (UPLOAD_PREFIX, UNSORTED), t.lower())):
        targets.append({"label": cls, "kind": "class", "in": cls, "folder": ""})
    for cls in sorted(folders, key=lambda t: (t in (UPLOAD_PREFIX, UNSORTED), t.lower())):
        for f in sorted(folders[cls], key=str.lower):
            targets.append({"label": cls + " / " + f, "kind": "folder", "in": cls, "folder": f})
    return {"targets": targets, "place": USES[used_for()]["one"],
            "kinds": [{"key": k, "label": label} for k, label, _ in KINDS],
            "whens": [{"key": k, "label": label} for k, label, _ in WHENS]}


@app.route("/help")
def help_page():
    return render_template("help.html", overview_enabled=overview.ENABLED)


@app.route("/settings", methods=["GET", "POST"])
def settings():
    if request.method == "POST":
        f = request.form
        prefs = {"theme": f.get("theme", "fetchthing"), "mode": f.get("mode", "auto"),
                 "new_tab": bool(f.get("new_tab")), "jump": bool(f.get("jump")),
                 "highlight": bool(f.get("highlight")), "per_page": f.get("per_page", 10, type=int),
                 "answer_style": f.get("answer_style", "ai")}
        back = f.get("back") or "/"
        if not back.startswith("/") or back.startswith("//"):
            back = "/"
        resp = redirect(back)
        resp.set_cookie("ft_prefs", encode_prefs(prefs), max_age=10 * 365 * 24 * 3600, samesite="Lax")
        return resp
    back = request.args.get("back")
    if not back and request.referrer:
        ref = urlparse(request.referrer)
        if ref.netloc == request.host and ref.path != "/settings":
            back = ref.path + ("?" + ref.query if ref.query else "")
    return render_template("settings.html", themes=THEMES, back=back or "/", overview_enabled=overview.ENABLED)


def dates_moved():
    """The date boxes beside the results: put their dates in the search itself, where they can be seen and
    changed, and where every page and link keeps them. -> a redirect, or None when they weren't used."""
    if "from" not in request.args and "to" not in request.args:
        return None
    args = {k: v for k, v in request.args.items() if v and k not in ("from", "to", "page")}
    args["q"] = with_dates(args.get("q", ""), request.args.get("from", ""), request.args.get("to", ""))
    return redirect(request.path + "?" + urlencode(args))


@app.route("/")
def home():
    moved = dates_moved()
    if moved:
        return moved
    q = request.args.get("q", "").strip()
    sort = "date" if request.args.get("sort") == "date" else ""
    scope_name = request.args.get("in", "").strip("/")
    all_classes = classes()
    if scope_name not in all_classes:
        scope_name = ""
    filters = read_filters(request.args)
    if not scope_name:
        filters["folder"] = ""
    if not q and not scope_name and not any(filters.values()):    # (a folder, type or date on its own lists its files)
        return render_template("home.html", count=doc_count(), status=status,
                               classes=all_classes, scope=scope_name)
    per_page = get_prefs()["per_page"]
    page = max(request.args.get("page", 1, type=int), 1)
    t0 = time.time()
    card_for = card_query(q) if get_prefs()["answers"] and page == 1 else None
    card_said = q
    if card_for:  # "ipv6 stats": search for ipv6, with a card about it
        q = card_for[0]
    typed_q = q
    counts, info = {}, {}
    results, total, also = search(q, page, per_page, scope_name + "/" if scope_name else "", filters, counts, info, sort)
    fixed = did_you_mean(q) if page == 1 and not request.args.get("nofix") else None
    corrected = None
    # Search for the fix instead, like Google's "Showing results for": when nothing was found, or when only
    # some of the words were (a typo next to "hsrp" finds every HSRP page) and the fix finds all of them.
    if fixed and (total == 0 or info.get("loose")):
        info2 = {}
        r2, t2, a2 = search(fixed, page, per_page, scope_name + "/" if scope_name else "", filters, {}, info2, sort)
        if t2 and (total == 0 or not info2.get("loose")):
            corrected, q_typed, q = fixed, q, fixed
            results, total, also, fixed = r2, t2, a2, None
            counts = {}
            search(q, 1, 1, scope_name + "/" if scope_name else "", filters, counts)
    if page == 1:
        # as typed: a search that needed correcting found nothing itself
        log_search(card_said if card_for else q_typed if corrected else q, scope_name,
                   0 if corrected else total, corrected or fixed)
    strip = search_images(q, 1, 8, scope_name + "/" if scope_name else "")[0] if page == 1 and q else []
    pinned = pinned_for(q, scope_name) if page == 1 else []
    answer = card = comparison = None
    pair = compare_query(card_said) if get_prefs()["answers"] and page == 1 and not card_for else None
    if pair:
        try:
            comparison = compare_card(pair[0], pair[1], scope_name)
        except Exception:
            log.exception("comparison failed for %r", pair)
    if card_for:
        try:
            card = topic_card(card_for[0], scope_name, card_for[1])
        except Exception:
            log.exception("topic card failed for %r", card_for)
        if not card:
            q = card_said  # nothing to show: search for what was typed after all
            results, total, also = search(q, page, per_page, scope_name + "/" if scope_name else "", filters, counts, sort=sort)
    if page == 1 and get_prefs()["answers"] and not card and not comparison:
        try:
            answer = best_answer(q, scope_name, None if sort or any(filters.values()) else results)
        except Exception:
            log.exception("answer box failed for %r", q)
    often = often_for(q, scope_name) if page == 1 and not sort else []    # by date: in order, whatever gets opened most
    shown = {p["path"] for p in pinned if p["path"]}
    often = [o for o in often if o["path"] not in shown]
    shown |= {o["path"] for o in often}
    results = [r for r in results if r["path"] not in shown]  # already at the top
    if request.args.get("open") and q:  # /open: go straight to the best match (pinned, often opened, then results)
        best = (pinned or often or [None])[0]
        if best:
            target = best["url"] if best["external"] else best["url"] + "?q=" + quote(q)
            return redirect(target)
        if results:
            r = results[0]
            if r["open_at"]:
                return redirect(r["open_at"] + "&q=" + quote(q))
            return redirect("/view/%s?q=%s%s" % (quote(r["path"]), quote(q), "&page=%d" % r["page"] if r["page"] else ""))
    return render_template("results.html", q=q, results=results, total=total, page=page, strip=strip,
                           pinned=pinned, often=often, answer=answer, card=card, card_said=card_said if card else None,
                           comparison=comparison,
                           fixed=fixed, corrected=corrected,
                           typed=corrected and q_typed, filters=filters, counts=counts, sort=sort, dates=dates_in(parse(q)),
                           fixed_html=mark_changes(corrected or fixed, typed_q) if (corrected or fixed) else "",
                           pages=(total + per_page - 1) // per_page, also=also,
                           classes=all_classes, scope=scope_name,
                           overview_on=overview.ENABLED and get_prefs()["overview"] and page == 1 and bool(results) and bool(q),
                           overview_auto=looks_like_question(q), overview_model=overview.MODEL,
                           # with the AI overview on, a question gets it instead of the passage, which is kept
                           # hidden in the page and shown only if the overview has nothing to say
                           answer_fallback=bool(answer) and overview.ENABLED and get_prefs()["overview"]
                           and page == 1 and bool(results) and looks_like_question(q),
                           secs="%.2f" % (time.time() - t0))


IMAGES_PER_PAGE = 60


@app.route("/images")
def images_page():
    q = request.args.get("q", "").strip()
    scope_name = request.args.get("in", "").strip("/")
    all_classes = classes()
    if scope_name not in all_classes:
        scope_name = ""
    page = max(request.args.get("page", 1, type=int), 1)
    t0 = time.time()
    found, total = search_images(q, page, IMAGES_PER_PAGE, scope_name + "/" if scope_name else "")
    more = total > page * IMAGES_PER_PAGE
    if request.args.get("more"):  # the next tiles, for "More images"
        return render_template("_tiles.html", images=found, q=q, more=more, page=page)
    con = db()
    try:
        count = con.execute("SELECT count(DISTINCT hash) FROM images").fetchone()[0]
    finally:
        con.close()
    return render_template("images.html", q=q, images=found, total=total, more=more, page=page,
                           classes=all_classes, scope=scope_name, count=count, reading=images_status["left"],
                           secs="%.2f" % (time.time() - t0))


# ---------------------------------------------------------------- Documents tab
# Like Google's Books tab: one card per document, with a cover (its first page), where it is,
# its type, length and date, and the pages inside it that match ("search inside").
DOCS_PER_PAGE = 10
DOCS_MATCH_PAGES = 12     # page numbers listed under a document
KIND_LABEL = {"slides": "Slides", "pdf": "PDF", "word": "Word document", "sheet": "Spreadsheet",
              "web": "Web page", "text": "Text", "ebook": "Ebook", "zip": "Zip"}


@app.route("/cover/<int:fid>.webp")
def cover(fid):
    """A document's first page, small. Made the first time it's asked for, then kept."""
    con = db()
    try:
        row = con.execute("SELECT path, mtime, size FROM files WHERE id = ?", (fid,)).fetchone()
    finally:
        con.close()
    if not row:
        abort(404)
    key = preview_key(*row)
    dest = os.path.join(COVER_DIR, key + ".webp")
    if not os.path.exists(dest):
        src = cover_source(*row)
        if not src:
            abort(404)
        try:
            make_cover(src, dest)
        except Exception as e:
            log.warning("could not make a cover for %s: %s", row[0], e)
            abort(404)
    return send_from_directory(COVER_DIR, key + ".webp", max_age=7 * 86400, mimetype="image/webp")


def document_cards(results, q):
    """Search results -> cards for the Documents tab."""
    pos = in_text(parse_query(q)[0])
    con = db()
    try:
        any_word = None
        if pos:
            pos = merge_phrases(con, pos)
            any_word = " OR ".join(fts(x) for t in pos for x in [t] + expansions(con, t))
        cards = []
        for r in results:
            row = con.execute("SELECT id, mtime, size FROM files WHERE path = ?", (r["path"],)).fetchone()
            if not row:
                continue
            fid, mtime, size = row
            ext = file_type(r["path"])
            kind = KIND_OF.get(ext, "text")
            n_pages = con.execute("SELECT count(*) FROM pages WHERE fileid = ?" + in_file(con, fid), (fid,)).fetchone()[0]
            hits = []
            if any_word and n_pages > 1 and kind != "zip":
                hits = sorted(p for (p,) in con.execute(
                    "SELECT page FROM pages WHERE pages MATCH ? AND fileid = ?" + in_file(con, fid), (any_word, fid)) if p)
            cls, folders = split_class(r["path"])
            has_cover = cover_source(r["path"], mtime, size) is not None
            sample = ""
            if not has_cover:  # drawn as a sheet of paper with its first lines
                body = con.execute("SELECT substr(body, 1, 4000) FROM docs WHERE rowid = ?", (fid,)).fetchone()
                sample = re.sub(r"[ \t]+", " ", (body[0] if body else "") or "")[:420]
            label = ("Slide" if kind == "slides" else "File" if kind == "zip" else "Sheet" if kind == "sheet" else "Page")
            files = []  # a zip: the files inside it that match, best first
            if kind == "zip" and r.get("inside"):
                files = [{"name": r["inside"], "url": r["open_at"]}] + [
                    {"name": z["name"], "url": z["url"]} for z in r.get("zip_also", [])]
            cards.append({
                **r, "id": fid, "kind": kind, "kind_label": KIND_LABEL.get(kind, ext.lstrip(".").upper()),
                "ext": ext.lstrip(".").upper() or "FILE",
                # documents by their name (like a book's title); code and other files keep theirs whole
                "title": (re.sub(r"_+", " ", os.path.splitext(r["name"])[0]).strip() or r["name"])
                         if kind in ("slides", "pdf", "word", "sheet") else r["name"],
                "where": " › ".join([c for c in [cls] + folders if c]) or "Documents",
                "date": time.strftime("%b %-d, %Y", time.localtime(mtime)), "mtime": mtime,
                "size": human_size(size),
                "pages": n_pages, "unit": label, "hits": hits[:DOCS_MATCH_PAGES], "hit_count": len(hits), "files": files,
                "more_files": r.get("zip_more", False),
                "cover": "/cover/%d.webp?v=%s" % (fid, preview_key(r["path"], mtime, size)[:8]) if has_cover else None,
                "sample": sample})
        return cards
    finally:
        con.close()


@app.route("/documents")
def documents_page():
    moved = dates_moved()
    if moved:
        return moved
    q = request.args.get("q", "").strip()
    scope_name = request.args.get("in", "").strip("/")
    all_classes = classes()
    if scope_name not in all_classes:
        scope_name = ""
    filters = read_filters(request.args)
    if not scope_name:
        filters["folder"] = ""
    sort = "date" if request.args.get("sort") == "date" else "relevance"
    page = max(request.args.get("page", 1, type=int), 1)
    t0 = time.time()
    results, total, counts = [], 0, {}
    scope = scope_name + "/" if scope_name else ""
    fixed = corrected = typed = None
    if q and page == 1 and not request.args.get("nofix"):
        fixed = did_you_mean(q)
        if fixed:
            info, info2 = {}, {}
            t1 = search(q, 1, 1, scope, filters, {}, info)[1]
            if t1 == 0 or info.get("loose"):
                t2 = search(fixed, 1, 1, scope, filters, {}, info2)[1]
                if t2 and (t1 == 0 or not info2.get("loose")):
                    corrected, typed, q, fixed = fixed, q, fixed, None
    asked = bool(q or scope or any(filters.values()))    # a folder, type or date on its own lists its documents
    if asked:
        results, total, _ = search(q, page, DOCS_PER_PAGE, scope, filters, counts, sort=sort)
    cards = document_cards(results, q)
    pages = max(1, -(-total // DOCS_PER_PAGE))
    return render_template("documents.html", q=q, asked=asked, cards=cards, total=total, page=page, pages=pages,
                           fixed=fixed, corrected=corrected, typed=typed,
                           fixed_html=mark_changes(corrected or fixed, typed or q) if (corrected or fixed) else "",
                           sort=sort, dates=dates_in(parse(q)), filters=filters, counts=counts, classes=all_classes, scope=scope_name,
                           secs="%.2f" % (time.time() - t0), count=doc_count())


@app.route("/img/<digest>.<size>")
def image_file(digest, size):
    """A stored picture: 't' is the thumbnail, 'f' the large copy."""
    if not HEX_RE.fullmatch(digest) or size not in ("t", "f"):
        abort(404)
    thumb, full = image_paths(digest)
    if size == "t":
        path = thumb
    else:
        path = next((full + "." + k for k in ("png", "jpg") if os.path.exists(full + "." + k)), "")
    if not os.path.isfile(path):
        abort(404)
    resp = send_file(path, max_age=30 * 24 * 3600)
    resp.headers["Cache-Control"] = "public, max-age=2592000, immutable"  # named by contents: never changes
    return resp


@app.route("/raw/<path:rel>")
def raw(rel):
    """The original file, byte for byte (text files with secrets hidden, while that's on)."""
    no_secret_file(rel)
    full = safe_path(rel)
    ext = file_type(full)
    if hiding_secrets() and ext in TEXT_EXT | HTML_EXT:
        body = hide_secrets.hide(read_text(full), ext)
        kind = "text/html" if ext in HTML_EXT else "text/plain"
        resp = Response(body, mimetype=kind)
        if ext in HTML_EXT:
            resp.headers["Content-Security-Policy"] = "sandbox allow-same-origin"
        return resp
    resp = send_file(full, conditional=True)
    if file_type(full) in HTML_EXT | {".xml"}:
        # never run scripts from documents (an uploaded page could otherwise act as you)
        resp.headers["Content-Security-Policy"] = "sandbox allow-same-origin"
    return resp


@app.route("/view/<path:rel>")
def view(rel):
    no_secret_file(rel)
    full = safe_path(rel)
    q = request.args.get("q", "")
    came_from = urlparse(request.headers.get("Referer") or "")
    if q and came_from.netloc == request.host and came_from.path in ("/", "/images"):
        try:
            record_open(q, rel)  # opened from the results: helps "Often opened"
        except sqlite3.Error:
            log.exception("could not record an open")
    if came_from.path != request.path:  # not just moving around inside it
        try:
            record_view(rel)
        except sqlite3.Error:
            log.exception("could not record a view")
    page = request.args.get("page", type=int)
    ext = file_type(full)
    raw_url = "/raw/" + quote(rel)
    con = db()
    try:
        file_tags = own_tags(con, rel)
        folder_tags = [(a, own_tags(con, a)) for a in ancestors(rel)]
        terms = []
        for t in merge_phrases(con, parse_terms(q)):  # highlight acronyms / spelled-out forms / synonyms too
            terms += [t] + expansions(con, t)
    finally:
        con.close()
    ctx = {"rel": rel, "name": os.path.basename(full), "raw_url": raw_url, "q": q,
           "terms": terms, "file_tags": file_tags, "target_page": page,
           "folder_tags": [(a, t) for a, t in folder_tags if t],
           "tag_count": len(file_tags) + sum(len(t) for _, t in folder_tags)}
    if ext == ".pdf":
        # pdf.js shows the original PDF (or, for a scanned one, its searchable OCR copy),
        # opens the best-matching page and highlights the terms
        st = os.stat(full)
        ocr_copy = preview_path(preview_key(rel, st.st_mtime, st.st_size))
        url = "/preview/%s" % os.path.basename(ocr_copy) if os.path.exists(ocr_copy) else raw_url
        return render_template("view.html", mode="pdf", viewer=pdf_viewer_url(url, terms, page), **ctx)
    if ext in HTML_EXT:
        return render_template("view.html", mode="html", **ctx)
    if ext in ARCHIVE_EXT:
        return render_zip(full, rel, ctx)
    if ext in BROWSER_DRAWN and not request.args.get("text"):
        viewer = office_viewer_url(ext[1:], raw_url, "/office/data/" + quote(rel), "?" + urlencode({"q": q, "text": 1}), terms, page)
        return render_template("view.html", mode="pdf", viewer=viewer, **ctx)
    if ext in OFFICE_EXT and SOFFICE and not request.args.get("text"):
        state, info = preview_state(rel, full)
        if state == "ready":
            return render_template("view.html", mode="pdf", viewer=pdf_viewer_url(info, terms, page), **ctx)
        if state == "working":
            return render_template("view.html", mode="preparing", **ctx)
        return render_template("view.html", mode="failed", error=info, text_fallback=True, **ctx)
    try:
        return render_copy(full, ext, ctx)
    except Exception as e:
        log.warning("could not show %s: %s", rel, e)
        return render_template("view.html", mode="failed", error=str(e) or type(e).__name__, **ctx)


ZIP_SHOW_CHARS = 30000  # text shown per file inside a zip (all of it is searchable)
INLINE_TYPES = {".pdf": "application/pdf", ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
                ".gif": "image/gif", ".webp": "image/webp"}


def render_zip(full, rel, ctx):
    try:
        z = zipfile.ZipFile(full)
    except (zipfile.BadZipFile, OSError) as e:
        return render_template("view.html", mode="failed", error="not a readable zip (%s)" % e, **ctx)
    with z:
        all_files = sum(1 for m in z.infolist() if not m.is_dir())
        files = []
        for n, m in zip_members(z):
            name = m.filename.replace("\\", "/")
            ext = file_type(name)
            text, why = zip_member_text(z, m)
            item_url = "/zipitem/%s?n=%d" % (quote(rel), n)
            files.append({
                "n": n, "dir": name.rsplit("/", 1)[0] + "/" if "/" in name else "", "name": name.rsplit("/", 1)[-1],
                "size": m.file_size, "date": "%04d-%02d-%02d" % m.date_time[:3],
                "type": (ext.lstrip(".").upper() or "file"), "why": why,
                "text": text[:ZIP_SHOW_CHARS] if text else None, "cut": bool(text) and len(text) > ZIP_SHOW_CHARS,
                "download": item_url + "&dl=1",
                "open": (zip_view_url(rel, n, name) + ("&q=" + quote(ctx["q"]) if ctx["q"] else "")
                         if text is not None or ext == ".pdf" else item_url if ext in INLINE_TYPES else None)})
    return render_template("view.html", mode="zip", files=files, total_size=sum(f["size"] for f in files),
                           more=all_files - len(files), **ctx)


@app.route("/zipview/<path:rel>")
def zip_view(rel):
    """One readable file from inside a zip, in the normal viewer (a readable copy; Download gives the file)."""
    full = safe_path(rel)
    if file_type(full) not in ARCHIVE_EXT:
        abort(404)
    n = request.args.get("n", type=int)
    q = request.args.get("q", "")
    try:
        record_view(rel)  # a file inside a zip counts for the zip
    except sqlite3.Error:
        log.exception("could not record a view")
    with zipfile.ZipFile(full) as z:
        found = [m for i, m in zip_members(z) if i == n]
        if not found:
            abort(404)
        m = found[0]
        name = m.filename.replace("\\", "/")
        no_secret_file(name)
        ext = file_type(name)
        if ext not in SUPPORTED or ext in ARCHIVE_EXT or m.flag_bits & 0x1 or m.file_size > ZIP_READ_MB * 1024 * 1024:
            return redirect("/view/%s?page=%d" % (quote(rel), n) + ("&q=" + quote(q) if q else ""))
        con = db()
        try:
            terms = []
            for t in merge_phrases(con, parse_terms(q)):
                terms += [t] + expansions(con, t)
        finally:
            con.close()
        item_url = "/zipitem/%s?n=%d" % (quote(rel), n)
        ctx = {"rel": rel + " \u203a " + name, "name": name.rsplit("/", 1)[-1], "raw_url": item_url + "&dl=1",
               "q": q, "terms": terms, "file_tags": [], "target_page": None, "folder_tags": [], "tag_count": 0,
               "in_zip": {"url": "/view/%s?page=%d" % (quote(rel), n) + ("&q=" + quote(q) if q else ""),
                          "name": rel.rsplit("/", 1)[-1]}}
        if ext == ".pdf":
            return render_template("view.html", mode="pdf", viewer=pdf_viewer_url(item_url, terms), **ctx)
        if ext in BROWSER_DRAWN and not request.args.get("text"):
            viewer = office_viewer_url(ext[1:], ctx["raw_url"], "/office/data/%s?n=%d" % (quote(rel), n),
                                       "?" + urlencode({"n": n, "q": q, "text": 1}), terms)
            return render_template("view.html", mode="pdf", viewer=viewer, **ctx)
        if ext in HTML_EXT:  # shown as text: a page from a zip doesn't get to run in fetchthing's site
            ctx["in_zip"]["note"] = "a web page, shown as its text"
        fd, tmp = tempfile.mkstemp(suffix=ext)
        try:
            with os.fdopen(fd, "wb") as out, z.open(m) as src:
                shutil.copyfileobj(src, out)
            if ext in HTML_EXT:
                body = extract(tmp, ext)[0][1]
                return render_template("view.html", mode="text",
                                       body=hide_secrets.hide(body, ext) if hiding_secrets() else body, **ctx)
            return render_copy(tmp, ext, ctx)
        except Exception as e:
            log.warning("could not show %s in %s: %s", name, rel, e)
            return render_template("view.html", mode="failed", error=str(e) or type(e).__name__, **ctx)
        finally:
            os.remove(tmp)


@app.route("/zipitem/<path:rel>")
def zip_item(rel):
    """One file from inside a zip. Only PDFs and pictures open in the browser; everything else downloads."""
    full = safe_path(rel)
    if file_type(full) not in ARCHIVE_EXT:
        abort(404)
    n = request.args.get("n", type=int)
    with zipfile.ZipFile(full) as z:
        found = [m for i, m in zip_members(z) if i == n]
        if not found or found[0].flag_bits & 0x1:
            abort(404)
        m = found[0]
        no_secret_file(m.filename.replace("\\", "/"))
        data = z.read(m)
    name = m.filename.replace("\\", "/").rsplit("/", 1)[-1]
    ext = file_type(name)
    if hiding_secrets() and ext in TEXT_EXT | HTML_EXT:      # like /raw
        data = hide_secrets.hide(decode_text(data), ext).encode("utf-8")
    inline = ext in INLINE_TYPES and not request.args.get("dl")
    resp = Response(data, mimetype=INLINE_TYPES.get(ext, "application/octet-stream") if inline
                    else "application/octet-stream")
    resp.headers["Content-Disposition"] = "%s; filename*=UTF-8''%s" % ("inline" if inline else "attachment", quote(name))
    resp.headers["X-Content-Type-Options"] = "nosniff"
    return resp


def render_copy(full, ext, ctx):
    if ext == ".docx":
        import mammoth
        with open(full, "rb") as f:
            body = mammoth.convert_to_html(f).value
        return render_template("view.html", mode="docx", body=body, copy=True, **ctx)
    if ext == ".pptx":
        return render_template("view.html", mode="slides", slides=pptx_slides(full), copy=True, **ctx)
    if ext in SHEET_EXT:
        sheets = [(name, rows[:MAX_VIEW_ROWS], len(rows)) for name, rows in sheet_rows(full, ext)]
        return render_template("view.html", mode="sheets", sheets=sheets, copy=True, **ctx)
    if ext in EBOOK_EXT:
        return render_template("view.html", mode="text", body=epub_text(full), copy=True, **ctx)
    if ext == ".doc":
        return render_template("view.html", mode="text", body=doc_text(full), copy=True, **ctx)
    if ext == ".ppt":
        return render_template("view.html", mode="text", body=ppt_text(full), copy=True, **ctx)
    body = read_text(full)
    if hiding_secrets():
        body = hide_secrets.hide(body, ext)
    html_body = highlight.colored(ctx["name"], body)
    if html_body is not None:
        return render_template("view.html", mode="code", body_html=html_body, code_css=highlight.CSS, **ctx)
    return render_template("view.html", mode="text", body=body, **ctx)


@app.route("/preview/<key>.pdf")
def preview_file(key):
    if not re.fullmatch(r"[0-9a-f]{40}", key):
        abort(404)
    return send_from_directory(PREVIEW_DIR, key + ".pdf")


@app.route("/pdfjs/<path:p>")
def pdfjs(p):
    return send_from_directory(PDFJS_DIR, p)
