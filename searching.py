"""Searching: results, filters, pinned and often-opened results, "did you mean", suggestions, the search log."""
import collections
import heapq
import math
import os
import re
import sqlite3
import time
from urllib.parse import quote, urlparse
from flask import request
from markupsafe import escape

import noise
from config import ARCHIVE_EXT, EBOOK_EXT, HTML_EXT, PAGE_SIZE, SHEET_EXT, TEXT_EXT, UPLOAD_PREFIX, file_type
from state import db, log
from library import TAG_SEP, looks_like_copy, nice_date, split_class, still_there, zip_view_url
from words import (Exact, add_exact, exact_marks, exact_snippet, exact_sql, joined, only_exact,
                   AnyOf, BIG_TEXT, NOT_PLAIN_RE, QUESTION_WORDS, bold, expansions, fts, in_file, in_text, merge_phrases,
                   narrow_sql, norm_word, parse, plain_query, quick_snippet)


# ---------------------------------------------------------------- filters beside the results
# Narrow results by class, kind of file, folder inside the class and when it changed, with how
# many results each choice has. Each group is counted with the other groups' choices applied.
KINDS = [("slides", "Slides", {".pptx", ".ppt"}), ("pdf", "PDFs", {".pdf"}), ("word", "Word", {".docx", ".doc"}),
         ("sheet", "Spreadsheets", SHEET_EXT), ("web", "Web pages", HTML_EXT), ("text", "Text and code", TEXT_EXT),
         ("ebook", "Ebooks", EBOOK_EXT), ("zip", "Zips", ARCHIVE_EXT)]
KIND_OF = {e: k for k, _, exts in KINDS for e in exts}
WHENS = [("week", "Past week", 7), ("month", "Past month", 31), ("year", "Past year", 366)]
WHEN_DAYS = {k: d for k, _, d in WHENS}


def read_filters(args):
    f = {"kind": args.get("kind", ""), "folder": args.get("folder", "").strip("/"), "when": args.get("when", "")}
    if f["kind"] not in KIND_OF.values():
        f["kind"] = ""
    if f["when"] not in WHEN_DAYS:
        f["when"] = ""
    return f


def kind_of(path):
    return KIND_OF.get(file_type(path), "")


PathFacts = collections.namedtuple("PathFacts", "kind top folder calm copy")
_path_facts = {}


def path_facts(path):
    """What ranking and the filters need to know about a file, worked out once from its path."""
    facts = _path_facts.get(path)
    if facts is None:
        top, inside = split_class(path)
        facts = PathFacts(kind_of(path), top, inside[0] if inside else "", noise.weight(path), looks_like_copy(path))
        if len(_path_facts) > 500_000:           # files that are long gone
            _path_facts.clear()
        _path_facts[path] = facts
    return facts


TOP = "."    # the folder filter for files that are in the class itself, not in a folder inside it


def passes(path, mtime, filters, skip=None, now=None):
    facts = path_facts(path)
    if filters.get("kind") and skip != "kind" and facts.kind != filters["kind"]:
        return False
    if filters.get("folder") and skip != "folder" and (facts.folder or TOP) != filters["folder"]:
        return False
    if filters.get("when") and skip != "when" and \
            (mtime or 0) < (now or time.time()) - WHEN_DAYS[filters["when"]] * 86400:
        return False
    return True


def one_per_copy(rows, boosts):
    """rows = [(id, path, mtime, contents, score)] of every match. Identical files (same contents) are one
    result: ranked by the best of them, shown under the name that doesn't look like a copy.
    Files that only *look* like copies are never hidden. -> {contents: [rank, looks like a copy, path, id, mtime]}"""
    found = {}
    for fid, path, mtime, contents, score in rows:
        facts = path_facts(path)
        rank = score * facts.calm * boosts.get(path, 1.0)
        best = found.get(contents)
        if best is None:
            found[contents] = [rank, facts.copy, path, fid, mtime]
            continue
        if rank < best[0]:                       # lower is better
            best[0] = rank
        if (facts.copy, len(path), path) < (best[1], len(best[2]), best[2]):
            best[1:] = [facts.copy, path, fid, mtime]
    return found


def count_filters(rows, filters, scope):
    """rows = [(path, mtime)] of every match (one per identical file), before the filters."""
    now = time.time()
    by = {"class": collections.Counter(), "kind": collections.Counter(), "folder": collections.Counter(),
          "when": collections.Counter()}
    narrowed = any(filters.get(k) for k in ("kind", "folder", "when"))
    keep = lambda skip: [r for r in rows if passes(r[0], r[1], filters, skip, now)] if narrowed else rows
    by["class"].update(path_facts(p).top for p, _ in keep(None))
    by["kind"].update(path_facts(p).kind for p, _ in keep("kind"))
    if scope:
        by["folder"].update(path_facts(p).folder for p, _ in keep("folder"))
    times = [mtime or 0 for _, mtime in keep("when")]
    by["when"][""] = len(times)
    for k, _, days in WHENS:
        by["when"][k] = sum(1 for t in times if t >= now - days * 86400)
    labels = dict((k, l) for k, l, _ in KINDS)
    return {
        "class": sorted(((c, n) for c, n in by["class"].items() if c), key=lambda x: (-x[1], x[0].lower())),
        "kind": [(k, labels[k], by["kind"][k]) for k, _, _ in KINDS if by["kind"][k]],
        "folder": sorted(((f or TOP, n) for f, n in by["folder"].items()), key=lambda x: (x[0] == TOP, -x[1], x[0].lower())),
        "when": [("", "Any time", by["when"][""])] + [(k, l, by["when"][k]) for k, l, _ in WHENS],
        "any": narrowed,
    }


ZIP_ALSO = 6  # other matching files listed under a zip's result


def search(q, page, per_page=PAGE_SIZE, scope="", filters=None, counts=None, info=None, sort=""):
    """-> (results, total, also) where also = [(word, [other ways it's written])].
    filters: {"kind", "folder", "when"} to narrow by; counts: a dict to fill with count_filters().
    sort: "date" for the newest first, instead of the best."""
    filters = filters or {}
    query = parse(q)
    pos, neg = query.pos, query.neg
    if not pos and not query.lists and not scope and not any(filters.values()):
        return [], 0, []
    filt_sql, filt_args = narrow_sql(query)
    if scope:  # one class (top-level folder) only, including uploads filed into it
        filed_in = UPLOAD_PREFIX + "/" + scope
        filt_sql += " AND (substr(f.path, 1, ?) = ? OR substr(f.path, 1, ?) = ?)"
        filt_args += [len(scope), scope, len(filed_in), filed_in]
    con = db()
    con.create_function("file_type", 1, file_type, deterministic=True)
    add_exact(con)
    now = time.time()
    try:
        # each word also matches its acronym / spelled-out form, learned from the documents
        pos = merge_phrases(con, pos)
        groups = [[t] + expansions(con, t) for t in pos]
        also = [(t, forms) for g in pos for t in (g.options if isinstance(g, AnyOf) else [g])
                for forms in [expansions(con, t)] if forms]
        page_groups = [[t] + expansions(con, t) for t in in_text(pos)]    # pages have text, but no file name
        any_word = " OR ".join(fts(x) for g in page_groups for x in g)
        exact, exact_args = exact_sql(pos, neg, "docs", "docs.title, docs.body, docs.folder, docs.tags")
        quoted = [t for p in in_text(pos) for t in (p.options if isinstance(p, AnyOf) else [p]) if isinstance(t, Exact)]
        # the page to open, and which files in a zip match, go by the phrases in quotes as well
        on_page = " AND (" + " OR ".join(["has_exact(?, pages.body)"] * len(quoted)) + ")" if quoted else ""
        h = "coalesce(f.hash, 'id' || f.id)"
        if pos:
            exclude = "".join(" NOT " + fts(n) for n in neg if not only_exact(n))
            page_exclude = "".join(" NOT " + fts(n) for n in in_text(neg) if not only_exact(n))
            # all words first, then any word, then words that only start the way they were typed
            for op, partial in ((" AND ", False), (" OR ", False), (" AND ", True)):
                match = joined(op, groups, partial) + exclude
                rows = con.execute(    # every match once, with its score: counted, filtered and ranked from this
                    "SELECT f.id, f.path, f.mtime, %s, bm25(docs, 10.0, 1.0, 5.0, 8.0) FROM docs "
                    "JOIN files f ON f.id = docs.rowid WHERE docs MATCH ?%s" % (h, filt_sql + exact), [match] + filt_args + exact_args).fetchall()
                if rows:
                    break
            if info is not None:  # found only by "any of the words"
                info["loose"] = (op == " OR " and len(groups) > 1) or partial
                info["partial"] = partial
            if partial:   # page numbers and the best slide come from the same kind of match
                any_word = " OR ".join(fts(x, True) for g in page_groups for x in g)
            page_match = joined(op, page_groups, partial) + page_exclude if page_groups else ""
            boosts = view_boosts(con)
        else:  # no words, only types, folders or dates (typed, or chosen as filters): list those files by name, or by date
            m = "SELECT f.id, f.path, f.mtime, %s, 0 FROM files f WHERE 1%s" % (h, filt_sql)
            for n in neg:
                sure = exact_sql([n], [], "docs", "docs.title, docs.body, docs.folder, docs.tags")
                m += " AND f.id NOT IN (SELECT rowid FROM docs WHERE docs MATCH ?%s)" % sure[0]
                filt_args = filt_args + [fts(n)] + sure[1]
            rows, boosts = con.execute(m, filt_args).fetchall(), {}
        found = one_per_copy(rows, boosts)
        if counts is not None:
            counts.update(count_filters([(f[2], f[4]) for f in found.values()], filters, scope))
        if any(filters.values()):
            found = one_per_copy([r for r in rows if passes(r[1], r[2], filters, None, now)], boosts)
        total = len(found)
        named = pos or query.types or query.sites or scope or filters.get("kind")
        if sort == "date" or not named:          # only dates: what changed then, newest first
            order = lambda f: -(f[4] or 0)
        else:
            order = (lambda f: f[0]) if pos else (lambda f: f[2].lower())
        first = (page - 1) * per_page
        ids = [f[2] for f in heapq.nsmallest(
            first + per_page, ((order(f), contents, f[3]) for contents, f in found.items()))[first:]]
        if not ids:
            return [], total, also
        marks = ",".join("?" * len(ids))
        if pos:
            info = {r[0]: r[1:] for r in con.execute(
                "SELECT rowid, highlight(docs, 2, char(2), char(3)), "
                "highlight(docs, 3, char(2), char(3)) FROM docs WHERE docs MATCH ? AND rowid IN (%s)" % marks, [match] + ids)}
        else:
            info = {r[0]: r[1:] for r in con.execute(
                "SELECT rowid, folder, tags FROM docs WHERE rowid IN (%s)" % marks, ids)}
        files = {r[0]: r[1:] for r in con.execute(
            "SELECT id, path, hash, mtime FROM files WHERE id IN (%s)" % marks, ids)}
        hashes = [v[1] for v in files.values() if v[1]]
        copies = collections.defaultdict(list)
        if hashes:
            for p, hsh in con.execute("SELECT path, hash FROM files WHERE hash IN (%s) ORDER BY path"
                                      % ",".join("?" * len(hashes)), hashes):
                copies[hsh].append(p)
        results = []
        for fid in ids:
            path, hsh, mtime = files[fid]
            folder, tags = info.get(fid, ("", ""))
            where = None
            if any_word:  # the slide / page this search matches best
                where = con.execute(
                    "SELECT page, CASE WHEN length(body) > %d THEN NULL ELSE snippet(pages, 0, char(2), char(3), ' … ', 30) END FROM pages " % BIG_TEXT +
                    "WHERE pages MATCH ? AND fileid = ?" + in_file(con, fid) + on_page + " ORDER BY bm25(pages) LIMIT 1",
                    [any_word, fid] + quoted).fetchone()
            snip = where[1] if where else ""
            if snip is None and not quoted:      # a long page, such as a big log in a zip (see below)
                body = con.execute("SELECT body FROM pages WHERE fileid = ?" + in_file(con, fid) + " AND page = ?", (fid, where[0])).fetchone()[0]
                snip = quick_snippet(body, [x for g in page_groups for x in g])
            if quoted:       # the index's own snippets go by the stem
                row = (con.execute("SELECT body FROM pages WHERE fileid = ?" + in_file(con, fid) + " AND page = ?", (fid, where[0]))
                       if where else con.execute("SELECT body FROM docs WHERE rowid = ?", (fid,))).fetchone()
                snip = exact_snippet(row[0] or "", [x for g in groups for x in g if not isinstance(x, AnyOf)]
                                     + [x for g in groups if isinstance(g[0], AnyOf) for x in g[0].options]) if row else ""
            if pos and not snip and not quoted:  # no pages: from the whole text, which takes longer
                # snippet() gets very slow on long texts with many matches (a 22 MB package list took minutes):
                # those get a quick snippet made here instead
                row = con.execute("SELECT CASE WHEN length(body) > ? THEN NULL ELSE snippet(docs, 1, char(2), char(3), ' … ', 30) "
                                  "END FROM docs WHERE docs MATCH ? AND rowid = ?", (BIG_TEXT, match, fid)).fetchone()
                snip = row[0] if row else ""
                if snip is None:
                    body = con.execute("SELECT body FROM docs WHERE rowid=?", (fid,)).fetchone()[0]
                    snip = quick_snippet(body, [x for g in groups for x in g])
            ext = file_type(path)
            chips = [{"html": bold(t), "text": t.replace("\x02", "").replace("\x03", "")}
                     for t in (tags or "").split(TAG_SEP) if t.strip()]
            inside_zip = open_at = None
            zip_also = []
            if where and ext in ARCHIVE_EXT:
                row = con.execute("SELECT body FROM pages WHERE fileid = ?" + in_file(con, fid) + " AND page = ?", (fid, where[0])).fetchone()
                if row:
                    member = row[0].split("\n", 1)[0]
                    inside_zip = member.rsplit("/", 1)[-1]
                    open_at = zip_view_url(path, where[0], member)
                # the other files in the zip that match, best first ("Also matching in this zip")
                for n, first in con.execute(
                        "SELECT page, substr(body, 1, instr(body || char(10), char(10)) - 1) FROM pages "
                        "WHERE pages MATCH ? AND fileid = ?" + in_file(con, fid) + on_page + " AND page != ? ORDER BY bm25(pages) LIMIT ?",
                        [page_match, fid] + quoted + [where[0], ZIP_ALSO + 1]):
                    zip_also.append({"name": first.rsplit("/", 1)[-1], "member": first,
                                     "url": zip_view_url(path, n, first)})
            results.append({
                "inside": inside_zip, "open_at": open_at,
                "zip_also": zip_also[:ZIP_ALSO], "zip_more": len(zip_also) > ZIP_ALSO,
                "path": path, "name": path.rsplit("/", 1)[-1], "folder": bold(exact_marks(folder or "", pos)),
                "snippet": bold(snip or ""), "tags": chips,
                "page": where[0] if where else None, "mtime": mtime, "changed": nice_date(mtime),
                "page_label": "Slide" if ext in (".pptx", ".ppt") else "Page",
                "copies": [p for p in copies.get(hsh, []) if p != path]})
        return results, total, also
    finally:
        con.close()


# ---------------------------------------------------------------- pinned and often-opened results
# Pinned: you choose a file (or a web link) to show at the top for searches with certain words.
# Often opened: results people keep opening for a search float to the top of it. Each open adds
# 1 to a score that halves every OFTEN_HALF_LIFE_DAYS, so old habits fade. Nothing about who
# opened what is kept, only search + file + score. LEARN_CLICKS=0 turns it off.
LEARN_CLICKS = os.environ.get("LEARN_CLICKS", "1") != "0"
OFTEN_MIN = float(os.environ.get("OFTEN_MIN", "2"))          # score needed to show (about 2 opens)
OFTEN_HALF_LIFE_DAYS = float(os.environ.get("OFTEN_HALF_LIFE_DAYS", "60"))
OFTEN_MAX = 3
OPEN_REPEAT_SECONDS = float(os.environ.get("OPEN_REPEAT_SECONDS", "120"))  # a reload or double-click isn't a new open
recent_opens = {}  # (who, search, file) -> when


def query_words(q):
    query = parse(q)
    return {norm_word(w) for t in query.pos for w in t.split()}, sorted(set(query.types))


def query_key(q):
    """A search, written the same way however it was typed: 'VLANs trunking' = 'trunking vlan'."""
    words, types = query_words(q)
    return " ".join(sorted(words) + ["type:" + t for t in types] + sorted(parse(q).special))


def in_scope(path, scope):
    return not scope or split_class(path)[0] == scope.strip("/")


def result_link(target, title="", note=""):
    """A pin's target (an indexed path, or a web link) -> what's shown, or None if it's gone."""
    if re.match(r"https?://", target or "", re.I):
        return {"title": title or target, "url": target, "path": "", "folder": urlparse(target).netloc,
                "note": note, "external": True}
    if not still_there(target):
        return None
    return {"title": title or target.rsplit("/", 1)[-1], "url": "/view/" + quote(target), "path": target,
            "folder": " / ".join(target.split("/")[:-1]), "note": note, "external": False}


def pinned_for(q, scope=""):
    words, _ = query_words(q)
    if not words:
        return []
    con = db()
    try:
        pins = con.execute("SELECT words, exact, target, title, note FROM pins ORDER BY id").fetchall()
    finally:
        con.close()
    out = []
    for pw, exact, target, title, note in pins:
        pw = set(pw.split())
        if pw and (pw == words if exact else pw <= words):
            item = result_link(target, title, note)
            if item and (item["external"] or in_scope(target, scope)) and item not in out:
                out.append(item)
    return out


def often_for(q, scope=""):
    key = query_key(q)
    if not key:
        return []
    con = db()
    try:
        rows = con.execute("SELECT path, score, at FROM opens WHERE q = ?", (key,)).fetchall()
    finally:
        con.close()
    now, out = time.time(), []
    for path, score, at in rows:
        score *= 0.5 ** ((now - at) / (OFTEN_HALF_LIFE_DAYS * 86400))
        if score >= OFTEN_MIN and in_scope(path, scope):
            item = result_link(path)
            if item:
                item["opens"] = int(round(score))
                out.append((score, item))
    return [item for _, item in sorted(out, key=lambda x: -x[0])[:OFTEN_MAX]]


def record_open(q, path):
    """Someone opened path from the results for q."""
    key = query_key(q)
    if not LEARN_CLICKS or not key:
        return
    now = time.time()
    who = (request.remote_addr, key, path)
    for k in [k for k, t in recent_opens.items() if now - t > OPEN_REPEAT_SECONDS]:
        del recent_opens[k]
    if who in recent_opens:
        return
    recent_opens[who] = now
    con = db()
    try:
        with con:
            row = con.execute("SELECT score, at FROM opens WHERE q = ? AND path = ?", (key, path)).fetchone()
            score = 1.0 + (row[0] * 0.5 ** ((now - row[1]) / (OFTEN_HALF_LIFE_DAYS * 86400)) if row else 0.0)
            con.execute("INSERT OR REPLACE INTO opens(q, path, score, at) VALUES(?,?,?,?)", (key, path, score, now))
    finally:
        con.close()


# Most opened: every document opened (from a search or not) adds 1 to its score, which halves
# every OFTEN_HALF_LIFE_DAYS. Once it's about 2 (OFTEN_MIN), search ranks it a little higher:
# relevance * (1 + VIEW_BOOST * ln(1 + score)), at most VIEW_BOOST_MAX: +13% after 2 opens, +29% after 10.
# A tie-breaker between similar matches; it can't lift a poor match over a good one. VIEW_BOOST=0 turns it off.
VIEW_BOOST = float(os.environ.get("VIEW_BOOST", "0.12"))
VIEW_BOOST_MAX = 1.35
recent_views = {}  # (who, file) -> when
view_scores = {"at": 0, "boost": {}}


def record_view(path):
    if not LEARN_CLICKS:
        return
    now = time.time()
    who = (request.remote_addr, path)
    for k in [k for k, t in recent_views.items() if now - t > OPEN_REPEAT_SECONDS]:
        del recent_views[k]
    if who in recent_views:
        return
    recent_views[who] = now
    con = db()
    try:
        with con:
            row = con.execute("SELECT score, at, total FROM views WHERE path = ?", (path,)).fetchone()
            score = 1.0 + (row[0] * 0.5 ** ((now - row[1]) / (OFTEN_HALF_LIFE_DAYS * 86400)) if row else 0.0)
            con.execute("INSERT OR REPLACE INTO views(path, score, at, total) VALUES(?,?,?,?)",
                        (path, score, now, (row[2] if row else 0) + 1))
    finally:
        con.close()
    view_scores["at"] = 0  # recompute on the next search


def view_boosts(con):
    """path -> ranking multiplier, recomputed at most once a minute."""
    now = time.time()
    if not VIEW_BOOST or not LEARN_CLICKS:
        return {}
    if now - view_scores["at"] > 60:
        boost = {}
        for path, score, at in con.execute("SELECT path, score, at FROM views"):
            s = score * 0.5 ** ((now - at) / (OFTEN_HALF_LIFE_DAYS * 86400))
            if s >= OFTEN_MIN - 0.05:
                boost[path] = min(VIEW_BOOST_MAX, 1 + VIEW_BOOST * math.log1p(s))
        view_scores.update(at=now, boost=boost)
    return view_scores["boost"]


# ---------------------------------------------------------------- vocabulary, "did you mean", suggestions
# The words in your documents (as written, not stemmed) and how many documents have each.
# Counted in full when fetchthing starts; after that only files that change are counted again.
VOCAB_RE = re.compile(r"\b[a-z][a-z0-9]{2,24}\b")
vocab = {"words": {}, "sig": None, "docs": 0}       # sig None: count everything
word_changes = {"counts": collections.Counter(), "docs": 0}


def words_in(title, body):
    return set(VOCAB_RE.findall(((title or "") + " " + (body or "")[:500000]).lower()))


def forget_words():
    """Count every document again at the end of the next index pass."""
    vocab["sig"] = None
    word_changes.update(counts=collections.Counter(), docs=0)


def start_words():
    """The index is empty: nothing to count yet."""
    forget_words()
    vocab.update(words={}, sig=(), docs=0)


def count_words(was, now):
    """One file changed in the index. was, now: (title, text), or None for a new or a deleted file."""
    if vocab["sig"] is None:
        return
    if was:
        word_changes["counts"].subtract(words_in(*was))
    if now:
        word_changes["counts"].update(words_in(*now))
    word_changes["docs"] += bool(now) - bool(was)


def build_vocab():
    con = db()
    try:
        sig = con.execute("SELECT count(*), max(id), total(mtime) FROM files").fetchone()
        if sig == vocab["sig"] and not word_changes["counts"]:
            return
        if vocab["sig"] is not None and vocab["docs"] + word_changes["docs"] == sig[0]:
            counts = dict(vocab["words"])        # a copy: searches are using the old one
            for w, n in word_changes["counts"].items():
                n += counts.get(w, 0)
                if n > 0:
                    counts[w] = n
                else:
                    counts.pop(w, None)
        else:
            counts = collections.Counter()
            for title, body in con.execute("SELECT title, body FROM docs"):
                counts.update(words_in(title, body))
    finally:
        con.close()
    forget_words()
    vocab.update(words=dict(counts), sig=sig, docs=sig[0])
    log.info("vocabulary: %d words", len(counts))


LETTERS = "abcdefghijklmnopqrstuvwxyz0123456789"


def edits1(w):
    splits = [(w[:i], w[i:]) for i in range(len(w) + 1)]
    return set([a + b[1:] for a, b in splits if b] +
               [a + b[1] + b[0] + b[2:] for a, b in splits if len(b) > 1] +
               [a + c + b[1:] for a, b in splits if b for c in LETTERS] +
               [a + c + b for a, b in splits for c in LETTERS])


def correct_word(w):
    """The most common word in your documents one or two typos away from w, or None."""
    words = vocab["words"]
    near = [c for c in edits1(w) if c in words]
    if not near and 4 <= len(w) <= 12:           # two typos: but then the start is right ("iptables" isn't "nftables")
        near = [c for e in edits1(w) for c in edits1(e) if c in words and c[0] in w[:2]]
    near = [c for c in near if c != w and len(c) >= 3]
    # leaving letters off an end isn't a typo: "iptables" isn't "tables" (one letter, "vlans" -> "vlan", still is)
    near = [c for c in near if not (len(w) - len(c) >= 2 and (w.startswith(c) or w.endswith(c)))]
    return max(near, key=lambda c: (words[c], -abs(len(c) - len(w)), c)) if near else None


def split_word(w):
    """A word typed as two run together -> 'spanning tree': both common in your documents, or None."""
    words = vocab["words"]
    best = None
    for i in range(3, len(w) - 2):
        a, b = w[:i], w[i:]
        n = min(words.get(a, 0), words.get(b, 0))
        if n >= 2 and (best is None or n > best[0]):
            best = (n, a + " " + b)
    return best[1] if best else None


def more_as_phrase(con, joined, phrase, factor=10):
    """Is "spanning tree" in at least `factor` times as many documents as the words run together?"""
    try:
        n_joined = con.execute("SELECT count(*) FROM docs WHERE docs MATCH ?", ('"%s"' % joined,)).fetchone()[0]
        n_phrase = con.execute("SELECT count(*) FROM docs WHERE docs MATCH ?", ('"%s"' % phrase,)).fetchone()[0]
    except sqlite3.Error:
        return False
    return n_joined <= 2 and n_phrase >= max(5, factor * n_joined)


def edit_distance(a, b):
    if a == b:
        return 0
    return 1 if b in edits1(a) else 2


def known(con, w):
    """Is the word in the index (in any form: the index matches 'channels' for 'channel')?"""
    if w in vocab["words"]:
        return True
    try:
        return con.execute("SELECT 1 FROM docs WHERE docs MATCH ? LIMIT 1", (fts(w),)).fetchone() is not None
    except sqlite3.Error:
        return True


def did_you_mean(q):
    """'spaning tree' -> 'spanning tree' when a word isn't in any document but a close one is."""
    if not vocab["words"]:
        return None
    q = plain_query(q)
    con = db()
    try:
        changed = False

        def fix(m):
            nonlocal changed
            word = m.group(0)
            w = word.lower()
            if re.fullmatch(r"[a-z]{3,}\d+|\d+[a-z]{3,}", w):  # a word and a number typed together
                a, b = re.match(r"([a-z]+|\d+)(.*)", w).groups()
                if (not known(con, w) and known(con, a if a.isalpha() else b)) or more_as_phrase(con, w, a + " " + b):
                    changed = True
                    return a + " " + b
                return word
            if re.fullmatch(r"[a-z]{6,}", w) and known(con, w):  # in a file or two, but far more often as two words
                split = split_word(w)
                if split and more_as_phrase(con, w, split):
                    changed = True
                    return split
            if len(w) < 3 or not re.fullmatch(r"[a-z]+", w) or w in QUESTION_WORDS or known(con, w):
                return word
            if expansions(con, w):
                return word
            c = correct_word(w)
            split = split_word(w)
            # two words typed together beat a guess two typos away (inter+vlan, not "interval")
            if split and (not c or edit_distance(w, c) > 1):
                changed = True
                return split
            if c:
                changed = True
                return c
            return word
        # only plain words: not inside "quotes", not -leftout, not type:x, not wild*
        parts = NOT_PLAIN_RE.split(q)
        fixed = "".join(p if i % 2 else re.sub(r"[A-Za-z0-9]*[A-Za-z][A-Za-z0-9]*", fix, p) for i, p in enumerate(parts))
    finally:
        con.close()
    return fixed if changed and fixed.strip().lower() != q.strip().lower() else None


def mark_changes(new, old):
    """'spanning tree' vs 'spaning tree' -> '<b><i>spanning</i></b> tree' (escaped)."""
    had = {w.lower() for w in old.split()}
    return " ".join(str(escape(w)) if w.lower() in had else "<b><i>%s</i></b>" % escape(w) for w in new.split())


def suggestions(text, n=8):
    """What to offer while someone types: past searches that found something, then the typed
    words with the last one completed from the vocabulary, and spelled-out names (acronyms)."""
    t = " ".join(text.lower().split())
    if len(t) < 2:
        return []
    out = []
    con = db()
    try:
        like = t.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        if SEARCH_LOG:
            out += [q for (q,) in con.execute(
                "SELECT lower(q) FROM searches WHERE lower(q) LIKE ? ESCAPE '\\' AND results > 0 AND fixed IS NULL AND lower(q) != ? "
                "GROUP BY lower(q) ORDER BY count(*) DESC, max(at) DESC LIMIT ?", (like, t, n))]
        out += [l for (l,) in con.execute("SELECT DISTINCT long FROM acronyms WHERE long LIKE ? ESCAPE '\\' LIMIT 4", (like,))]
        head, _, last = t.rpartition(" ")
        if last and not text.endswith(" "):
            words = vocab["words"]
            last_like = last.replace("%", "").replace("_", "") + "%"
            # names of things first: acronyms and their spelled-out forms
            terms = [w.lower() for (w,) in con.execute(
                "SELECT short FROM acronyms WHERE short LIKE ? AND short != ? GROUP BY short "
                "ORDER BY count(DISTINCT fileid) DESC LIMIT ?", (last_like, last, n))]
            if head and all(w in QUESTION_WORDS for w in head.split()):  # "what is r" -> things, not "required"
                terms += [l for (l,) in con.execute(
                    "SELECT long FROM acronyms WHERE long LIKE ? GROUP BY long ORDER BY count(DISTINCT fileid) DESC LIMIT ?",
                    (last_like, n))]
            else:
                terms += sorted((w for w in words if w.startswith(last) and w != last), key=lambda w: (-words[w], w))[:n]
            out += [(head + " " + w).strip() for w in terms]
    finally:
        con.close()
    seen, final = set(), []
    for x in out:
        if x not in seen and x != t:
            seen.add(x)
            final.append(x)
    return final[:n]


# ---------------------------------------------------------------- search log (Manage -> Reports)
SEARCH_LOG = os.environ.get("SEARCH_LOG", "1") != "0"
SEARCH_LOG_DAYS = float(os.environ.get("SEARCH_LOG_DAYS", "365"))
recent_searches = {}  # (who, search, class) -> when: a reload or the next page isn't a new search


def log_search(q, scope, results, fixed=None):
    if not SEARCH_LOG or not q.strip():
        return
    now = time.time()
    key = query_key(q) or " ".join(q.lower().split())
    who = (request.remote_addr, key, scope)
    if now - recent_searches.get(who, 0) < 60:
        return
    recent_searches[who] = now
    if len(recent_searches) > 2000:
        for k in [k for k, t in recent_searches.items() if now - t > 60]:
            del recent_searches[k]
    con = db()
    try:
        with con:
            con.execute("INSERT INTO searches(at, q, key, scope, results, fixed) VALUES(?,?,?,?,?,?)",
                        (now, " ".join(q.split())[:200], key, scope or "", results, fixed))
    except sqlite3.Error:
        log.exception("could not log a search")
    finally:
        con.close()
