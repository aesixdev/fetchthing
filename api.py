"""Read-only search as JSON, for scripts and other apps."""
import hmac
import html
import os
import re
import time
from urllib.parse import quote
from flask import Response, jsonify, request

from state import db
from config import file_type
from library import classes, doc_count, split_class
from web import app
from pictures import search_images
from searching import did_you_mean, often_for, pinned_for, read_filters, search
from answers import ANSWER_DOCS, best_answer, card_query, compare_card, compare_query, topic_card


# ---------------------------------------------------------------- JSON API
# Read-only search for scripts and other apps: the same results as the search page, as JSON.
# Open to whoever can open the search page; set API_KEY to require ?key= or an X-API-Key header.
# API_CORS (e.g. "*" or "http://homeassistant.local:8123") lets web pages on other sites call it.
API_KEY = os.environ.get("API_KEY", "")
API_CORS = os.environ.get("API_CORS", "")
API_MAX = 100


def api_reply(data, code=200):
    resp = jsonify(data)
    resp.status_code = code
    if API_CORS:
        resp.headers["Access-Control-Allow-Origin"] = API_CORS
    return resp


@app.before_request
def guard_api():
    if not request.path.startswith("/api"):
        return None
    if request.method == "OPTIONS":
        resp = Response(status=204)
        if API_CORS:
            resp.headers.update({"Access-Control-Allow-Origin": API_CORS,
                                 "Access-Control-Allow-Headers": "X-API-Key"})
        return resp
    if API_KEY:
        given = request.headers.get("X-API-Key") or request.args.get("key") or ""
        if not hmac.compare_digest(given.encode(), API_KEY.encode()):
            return api_reply({"error": "a valid API key is needed (X-API-Key header or ?key=)"}, 401)
    return None


def api_args():
    """-> (q, scope, page, num) from the query string, or an error reply."""
    q = request.args.get("q", "").strip()
    scope = request.args.get("in", "").strip("/")
    if scope and scope not in classes():
        return None, api_reply({"error": "no collection (top-level folder) called %r; see /api/collections" % scope}, 400)
    if not q and not scope and not any(read_filters(request.args).values()):
        return None, api_reply({"error": "q is required, e.g. /api/search?q=spanning+tree (or in, kind or when, to list files)"}, 400)
    page = max(request.args.get("page", 1, type=int), 1)
    num = min(max(request.args.get("num", 10, type=int), 1), API_MAX)
    return (q, scope, page, num), None


def plain(s):
    """Snippet HTML (with <b> around matches) -> plain text."""
    return html.unescape(re.sub(r"</?b>", "", s or ""))


def file_facts(paths):
    if not paths:
        return {}
    con = db()
    try:
        return {p: {"size": sz, "modified": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(mt))}
                for p, mt, sz in con.execute("SELECT path, mtime, size FROM files WHERE path IN (%s)"
                                             % ",".join("?" * len(paths)), list(paths))}
    finally:
        con.close()


@app.route("/api")
def api_index():
    base = request.host_url.rstrip("/")
    return api_reply({"name": "fetchthing", "documents": doc_count(), "endpoints": {
        "search": {"url": base + "/api/search?q=WORDS", "params": {
            "q": "optional with in, kind or when, which then list their files: what to find (same syntax as the search box: \"exact phrase\", -leaveout, a OR b, 192.168.1.*, type:pdf, "
                 "-type:pdf, intitle:, inurl:, site:, daterange:2026-12-01..2026-12-24, after:, before:)",
            "in": "optional: only this collection, a top-level folder (see collections)", "page": "page number, from 1",
            "num": "results per page, 1-%d (default 10)" % API_MAX,
            "kind": "optional: slides, pdf, word, sheet, ebook, web, text or zip",
            "folder": "optional, with in: a folder inside the collection", "when": "optional: week, month or year",
            "sort": "optional: date (newest first)"}},
        "suggest": {"url": base + "/api/suggest?q=PART", "params": {"q": "what has been typed so far"}},
        "images": {"url": base + "/api/images?q=WORDS", "params": "same as search"},
        "collections": {"url": base + "/api/collections"}},
        "auth": "API key required" if API_KEY else "none (same as the search page)"})


@app.route("/api/collections")
@app.route("/api/classes")               # its name before; "classes" and "class" are kept for scripts that use them
def api_classes():
    return api_reply({"collections": classes(), "classes": classes()})


@app.route("/api/search")
def api_search():
    args, err = api_args()
    if err:
        return err
    q, scope, page, num = args
    t0 = time.time()
    filters = read_filters(request.args)
    if not scope:
        filters["folder"] = ""
    counts = {}
    sort = "date" if request.args.get("sort") == "date" else ""
    results, total, also = search(q, page, num, scope + "/" if scope else "", filters, counts, sort=sort)
    base = request.host_url.rstrip("/")
    link = lambda path, extra="": base + "/view/" + quote(path) + "?q=" + quote(q) + extra
    facts = file_facts({r["path"] for r in results})
    tops = lambda items: [{"title": i["title"], "url": i["url"] if i["external"] else link(i["path"]),
                           "path": i["path"] or None, "description": i.get("note") or None,
                           **({"opens": i["opens"]} if "opens" in i else {})} for i in items]
    return api_reply({
        "query": q, "in": scope or None, "sort": sort or "relevance", "page": page, "num": num, "total": total,
        "pages": (total + num - 1) // num, "time_ms": round((time.time() - t0) * 1000, 1),
        "pinned": tops(pinned_for(q, scope)) if page == 1 else [],
        "answer": api_answer(q, scope, link, results if num >= ANSWER_DOCS and not sort and not any(filters.values()) else None)
                  if page == 1 else None,
        "card": api_card(q, scope, link) if page == 1 else None,
        "comparison": api_comparison(q, scope, link) if page == 1 else None,
        "often_opened": tops(often_for(q, scope)) if page == 1 else [],
        "also_matching": [{"word": w, "forms": alts} for w, alts in also],
        "did_you_mean": did_you_mean(q) if page == 1 else None,
        "filters": {"kind": filters["kind"] or None, "folder": filters["folder"] or None, "when": filters["when"] or None},
        "filter_counts": {
            "collection": [{"value": c, "count": n} for c, n in counts.get("class", [])],
            "class": [{"value": c, "count": n} for c, n in counts.get("class", [])],
            "kind": [{"value": k, "label": l, "count": n} for k, l, n in counts.get("kind", [])],
            "folder": [{"value": f, "count": n} for f, n in counts.get("folder", [])],
            "when": [{"value": k or None, "label": l, "count": n} for k, l, n in counts.get("when", [])],
        } if counts else None,
        "results": [{
            "title": r["name"], "path": r["path"], "folder": plain(r["folder"]), "collection": split_class(r["path"])[0], "class": split_class(r["path"])[0],
            "type": file_type(r["path"]).lstrip("."),
            "url": (base + r["open_at"] + "&q=" + quote(q)) if r.get("open_at")
                   else link(r["path"], "&page=%d" % r["page"] if r["page"] else ""),
            "download_url": base + "/raw/" + quote(r["path"]),
            "page": r["page"], "page_label": r["page_label"] if r["page"] else None,
            **({"inside": r["inside"]} if r.get("inside") else {}),
            "snippet": plain(r["snippet"]), "snippet_html": r["snippet"],
            "tags": [t["text"] for t in r["tags"]], "identical_copies": r["copies"],
            **facts.get(r["path"], {})} for r in results]})


def api_comparison(q, scope, link):
    pair = compare_query(q)
    c = compare_card(pair[0], pair[1], scope) if pair else None
    if not c:
        return None
    at = lambda x: link(x["path"], "&page=%d" % x["page"] if x["page"] else "")
    return {"topics": [{"title": s["title"], "stands_for": s["long"],
                        "definition": s["definition"]["text"] if s["definition"] else None,
                        "facts": [f["text"] for f in s["facts"]], "commands": s["commands"]} for s in c["sides"]],
            "table": [{"row": r["name"], "values": [x and {"value": x["value"], "quote": x["text"], "url": at(x)}
                                                    for x in r["cells"]]} for r in c["rows"]],
            "differences": [{"text": d["text"], "url": at(d)} for d in c["contrasts"]]}


def api_card(q, scope, link):
    asked = card_query(q)
    card = topic_card(asked[0], scope, asked[1]) if asked else None
    if not card:
        return None
    at = lambda x: link(x["path"], "&page=%d" % x["page"] if x["page"] else "")
    return {"title": card["title"], "stands_for": card["long"],
            "definition": dict(text=card["definition"]["text"], url=at(card["definition"])) if card["definition"] else None,
            "facts": [{"text": f["text"], "source": f["name"], "url": at(f)} for f in card["facts"]],
            "commands": card["commands"], "related": card["related"],
            "sources": [{"title": x["name"], "url": at(x)} for x in card["sources"]]}


def api_answer(q, scope, link, results):
    a = best_answer(q, scope, results)
    if not a:
        return None
    return {"text": a["text"], "html": ("<br>" if a["listy"] else " ").join(a["lines"]),
            "title": a["name"], "path": a["path"], "page": a["page"],
            "page_label": a["page_label"] if a["page"] else None,
            "url": link(a["path"], "&page=%d" % a["page"] if a["page"] else "")}


@app.route("/api/images")
def api_images():
    args, err = api_args()
    if err:
        return err
    q, scope, page, num = args
    items, total = search_images(q, page, num, scope + "/" if scope else "")
    base = request.host_url.rstrip("/")
    return api_reply({"query": q, "in": scope or None, "page": page, "num": num, "total": total,
                      "results": [{"document": i["name"], "path": i["path"], "folder": i["folder"],
                                   "page": i["page"], "page_label": i["page_label"] if i["page"] else None,
                                   "width": i["w"], "height": i["h"], "caption": i["title"] or None,
                                   "context": plain(i["snippet"]),
                                   "thumbnail_url": base + "/img/%s.t" % i["hash"],
                                   "image_url": base + "/img/%s.f" % i["hash"],
                                   "document_url": base + "/view/" + quote(i["path"]) + "?q=" + quote(q) +
                                   ("&page=%d" % i["page"] if i["page"] else "")} for i in items]})
