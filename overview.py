"""AI overview: a short answer written by a local model, from your own documents only.

fetchthing finds the passages (app.py gives them to us); this module
  1. numbers them and asks a local Ollama model to answer *only* from them, citing [n],
  2. checks what comes back: citations must point at a real passage, and every number in a
     sentence must appear in the passages it cites; anything else is flagged, not hidden,
  3. caches the result, keyed on the question, the model and the passages' exact text, so a
     repeat is instant and a changed document makes a fresh one.

Nothing leaves the machine: the model runs in Ollama on this server (or wherever OLLAMA_URL says).

Settings (environment):
  OVERVIEW            "1" (default) shows the AI overview, "0" turns it off everywhere
  OLLAMA_URL          where Ollama listens (default http://127.0.0.1:11434)
  OVERVIEW_MODEL      which model writes it (default qwen3.5:9b; gemma4:e4b is faster)
  OVERVIEW_TIMEOUT    seconds to wait for the model, including loading it (default 120)
  OVERVIEW_KEEP_ALIVE how long Ollama keeps the model loaded afterwards (default 30m)
"""
import hashlib
import html
import json
import logging
import os
import re
import threading
import time
import urllib.error
import urllib.request
from urllib.parse import quote

log = logging.getLogger("fetchthing")

ENABLED = os.environ.get("OVERVIEW", "1") != "0"
OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434").rstrip("/")
MODEL = os.environ.get("OVERVIEW_MODEL", "qwen3.5:9b")
TIMEOUT = int(os.environ.get("OVERVIEW_TIMEOUT", "120"))
KEEP_ALIVE = os.environ.get("OVERVIEW_KEEP_ALIVE", "30m")

MAX_PASSAGES = 8
PASSAGE_CHARS = 1400       # longest single passage given to the model
BUDGET_CHARS = 11000       # all passages together: roughly 3,000 tokens, leaving room in an 8k context
NOT_COVERED = "NOT_COVERED"
VERSION = 8               # bump when the prompt, checks or HTML change: saved overviews are then rewritten

SYSTEM = """You answer a question using ONLY the numbered excerpts from the person's own documents.

Rules:
- Use only facts stated in the excerpts. Do not add anything from your own knowledge.
- After every sentence, cite the excerpt(s) it comes from, like [2] or [1][3].
- Copy numbers, timers, defaults, addresses and command syntax exactly as the excerpts give them.
- Be brief: 2 to 5 sentences, or a short bulleted list for steps, lists or comparisons.
- No introduction, no closing remarks, no mention of "the excerpts".
- If the excerpts do not answer the question, reply with exactly: NOT_COVERED"""

_gpu = threading.Lock()  # one generation at a time: the GPU only fits one model anyway


# ---------------------------------------------------------------- cache
def init_db(con):
    con.execute("CREATE TABLE IF NOT EXISTS overviews(key TEXT PRIMARY KEY, q TEXT, model TEXT, "
                "result TEXT, at REAL)")
    con.commit()


def cache_key(q, scope, passages):
    h = hashlib.sha256()
    for part in [str(VERSION), MODEL, " ".join(q.lower().split()), scope] + \
            ["%s#%s#%s" % (p["path"], p["page"], p["text"]) for p in passages]:
        h.update(part.encode("utf-8", "replace") + b"\0")
    return h.hexdigest()


# ---------------------------------------------------------------- talking to Ollama
def available():
    """-> (True, "") if Ollama answers and has the model, else (False, why)."""
    try:
        with urllib.request.urlopen(OLLAMA_URL + "/api/tags", timeout=3) as r:
            names = {m["name"] for m in json.load(r).get("models", [])}
    except (OSError, ValueError) as e:
        return False, "Ollama isn't reachable at %s (%s)" % (OLLAMA_URL, e)
    if MODEL not in names and MODEL + ":latest" not in names:
        return False, "the model %s isn't installed in Ollama (ollama pull %s)" % (MODEL, MODEL)
    return True, ""


def ask_model(question, passages):
    numbered = "\n\n".join("[%d] %s%s\n%s" % (i + 1, p["name"],
                                               " (%s %s)" % (p["page_label"], p["page"]) if p["page"] else "",
                                               p["text"])
                           for i, p in enumerate(passages))
    body = {
        "model": MODEL, "stream": False, "think": False, "keep_alive": KEEP_ALIVE,
        "messages": [{"role": "system", "content": SYSTEM},
                     {"role": "user", "content": "Excerpts:\n\n%s\n\nQuestion: %s" % (numbered, question)}],
        "options": {"temperature": 0.2, "num_ctx": 8192, "num_predict": 450},
    }
    req = urllib.request.Request(OLLAMA_URL + "/api/chat", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
        reply = json.load(r)
    text = (reply.get("message") or {}).get("content", "")
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S).strip()  # in case a model thinks anyway
    stats = {"model": MODEL, "tokens": reply.get("eval_count"),
             "seconds": round((reply.get("total_duration") or 0) / 1e9, 1)}
    return text, stats


# ---------------------------------------------------------------- checking the answer
CITE = re.compile(r"\[(\d+(?:\s*[,;]\s*\d+)*)\]")
NUMBER = re.compile(r"(?<![\w.])\d+(?:[.:/]\d+)*(?![\w])")
SENTENCE = re.compile(r"(?<=[.!?])\s+(?=[A-Z\[\(\"])|(?<=\])\s+(?=[A-Z])")


def _units(text):
    """Split the answer into checkable units: bullet lines, or sentences within a paragraph."""
    out = []
    # "...on the trunk. [1] It is..." -> "...on the trunk [1]. It is...": a citation written
    # after the full stop belongs to the sentence before it, not the one after.
    text = re.sub(r"([.!?])((?:\s*\[\d+(?:\s*[,;]\s*\d+)*\])+)", r"\2\1", text)
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        bullet = re.match(r"^(?:[-*•]|\d+[.)])\s+", line)
        if bullet:
            out.append(("bullet", line[bullet.end():]))
        else:
            out += [("sentence", s) for s in SENTENCE.split(line) if s.strip()]
    return out


def _numbers_in(text, parts=False):
    """The numbers in a text. With parts, a source's "8080:8080" or "10.0.0.1" also gives each piece,
    so an answer that quotes one of them is not flagged."""
    found = {n.rstrip(".") for n in NUMBER.findall(text)}
    if parts:
        found |= {p for n in found for p in re.split(r"[.:/]", n) if p}
    return found


def check(text, passages):
    """-> list of units {kind, text, cites, problem}. Problems are shown, not hidden:
    "bad-cite" (cites a passage that doesn't exist), "no-cite", "number" (a number not in its sources)."""
    units = []
    for kind, raw in _units(text):
        cited = [int(n) for grp in CITE.findall(raw) for n in re.split(r"\s*[,;]\s*", grp)]
        valid = [n for n in cited if 1 <= n <= len(passages)]
        plain = re.sub(r"\s+([.,;:!?])", r"\1", CITE.sub("", raw)).strip()  # "timer [2]." -> "timer."
        problem = None
        if cited and not valid:
            problem = "bad-cite"
        elif not cited:
            problem = "no-cite"
        else:
            sources = " ".join(passages[n - 1]["text"] for n in valid)
            missing = _numbers_in(plain) - _numbers_in(sources, parts=True)
            if missing:
                problem = "number"
        units.append({"kind": kind, "text": plain, "cites": sorted(set(valid)), "problem": problem,
                      "missing": sorted(missing) if problem == "number" else []})
    return units


PROBLEM_NOTE = {
    "no-cite": "Not linked to a source: check this one.",
    "bad-cite": "Points at a source that doesn't exist: check this one.",
    "number": "A number here (%s) isn't in the source it cites: check this one.",
}


def render(units, passages, q, shown=None):
    """Checked units -> HTML. Citations become links to the slide or page.
    shown: {passage number: number to show}, so the sources read 1, 2, 3 in the order first cited."""
    shown = shown or {}

    def link(n):
        p = passages[n - 1]
        href = (p["url"] + "&q=" + quote(q)) if p.get("url") else \
            "/view/%s?q=%s%s" % (quote(p["path"], safe="/"), quote(q), "&page=%d" % p["page"] if p["page"] else "")
        title = p["name"] + (" · %s %s" % (p["page_label"], p["page"]) if p["page"] else "")
        return '<a class="ov-cite" href="%s" title="%s" data-n="%d">%d</a>' % (
            html.escape(href), html.escape(title), shown.get(n, n), shown.get(n, n))

    def inline(text):  # the little markdown models use: **bold** and `commands`
        t = html.escape(text)
        t = re.sub(r"`([^`]+)`", r"<code>\1</code>", t)
        return re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", t)

    parts, in_list = [], False
    for u in units:
        body = inline(u["text"]) + "".join(link(n) for n in u["cites"])
        if u["problem"]:
            note = PROBLEM_NOTE[u["problem"]]
            if u["problem"] == "number":
                note %= ", ".join(u["missing"])
            body = '<span class="ov-flag" title="%s">%s</span>' % (html.escape(note), body)
        if u["kind"] == "bullet":
            if not in_list:
                parts.append("<ul>")
                in_list = True
            parts.append("<li>%s</li>" % body)
        else:
            if in_list:
                parts.append("</ul>")
                in_list = False
            parts.append(body + " ")
    if in_list:
        parts.append("</ul>")
    return "".join(parts).strip()


# ---------------------------------------------------------------- the whole thing
def overview(q, scope, passages, con):
    """-> dict for the page: {"html", "sources", "flags", "cached", "stats"} or {"none": why} / {"error": why}."""
    if not passages:
        return {"none": "Nothing in your documents to write an overview from."}
    key = cache_key(q, scope, passages)
    row = con.execute("SELECT result FROM overviews WHERE key = ?", (key,)).fetchone()
    if row:
        out = json.loads(row[0])
        out["cached"] = True
        return out
    ok, why = available()
    if not ok:
        return {"error": "AI overview unavailable: " + why}
    if not _gpu.acquire(timeout=TIMEOUT):
        return {"error": "AI overview is busy with another search. Try again in a moment."}
    try:
        t0 = time.time()
        text, stats = ask_model(q, passages)
    except (OSError, ValueError) as e:
        log.warning("AI overview failed for %r: %s", q, e)
        return {"error": "AI overview failed: %s" % e}
    finally:
        _gpu.release()
    if not text or text.strip().rstrip(".") == NOT_COVERED or text.strip().startswith(NOT_COVERED):
        out = {"none": "Your documents don't seem to answer this directly.", "stats": stats}
    else:
        units = check(text, passages)
        used = []  # passage numbers in the order they're first cited
        for u in units:
            used += [n for n in u["cites"] if n not in used]
        shown = {n: i + 1 for i, n in enumerate(used)}
        out = {"html": render(units, passages, q, shown),
               "sources": [{"n": shown[n], "name": passages[n - 1]["name"], "path": passages[n - 1]["path"],
                            "page": passages[n - 1]["page"], "page_label": passages[n - 1]["page_label"],
                            "url": passages[n - 1].get("url")}
                           for n in used],
               "flags": sum(1 for u in units if u["problem"]), "stats": stats}
    log.info("AI overview for %r: %s tokens in %.1fs with %s", q, stats.get("tokens"), time.time() - t0, MODEL)
    con.execute("INSERT OR REPLACE INTO overviews(key, q, model, result, at) VALUES (?, ?, ?, ?, ?)",
                (key, q, MODEL, json.dumps(out), time.time()))
    con.commit()
    out["cached"] = False
    return out
