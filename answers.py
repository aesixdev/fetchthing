"""What's shown above the results: the answer box, AI overview, topic cards and comparisons."""
import collections
import html
import math
import re
import sqlite3
from flask import g as request_store, has_request_context

import overview
from config import ARCHIVE_EXT, file_type
from state import db, used_for
from library import zip_view_url
from words import (AnyOf, QUESTION_WORDS, Wild, expansions, file_pages, fts, has_operators, in_file, in_text, merge_phrases,
                   norm_word, parse_query)
from searching import search


# ---------------------------------------------------------------- the answer box
# Like a featured snippet: for a search, the passage from your documents that best answers it,
# shown above the results with where it's from, so you often don't need to open anything.
# Chosen from the pages/slides of the top few results: a passage must contain every word searched
# for (or its acronym / spelled-out form), and wins by how tightly it covers them; for
# "what is X" searches, a passage that starts by saying what X is wins.
ANSWER_DOCS = 5         # look in this many top results
ANSWER_MAX_WORDS = 70   # longest passage shown
ANSWER_MIN_WORDS = 10
# what may follow a term at the start of a line that says what it is: "VTP is", "VTP (VLAN ...", "VTP - ..."
DEFINES = re.compile(r"\s*(?:\(|[:\u2013\u2014-]|=|is\b|are\b|was\b|refers\b|means\b|stands\b|provides\b|"
                     r"allows\b|enables\b|lets\b|combines\b|reduces\b|uses\b|defines\b|describes\b|"
                     r"is used\b|has\b|can\b)", re.I)
ANSWER_MIN_SCORE = 2.0 # below this, no answer box: better none than a poor one
# teaching notes in slide decks ("Tell the class ...", "Ask students ..."): not answers
TEACHER_NOTE = re.compile(r"^\W*(?:tell|ask|remind|explain to|have|elicit|show|point out|emphasi[sz]e)\b.{0,40}?"
                          r"\b(?:class|students?|learners?)\b|\binstructor\b|\bthe class\b", re.I)
CLI_LINE = re.compile(r"[#>]\s*$|^\s*\S+(?:\(config[^)]*\))?[#>]|^\s*(?:show|interface|switchport|router|ip|no)\s+\S", re.I)


def prose(line):
    """Is the line an explanation in words (rather than a heading, command or output)?"""
    toks = re.findall(r"\S+", line)
    if len(toks) < 6 or CLI_LINE.search(line):
        return False
    wordy = sum(1 for t in toks if re.fullmatch(r"[A-Za-z][A-Za-z'’,.;:()-]*", t))
    return wordy >= 0.7 * len(toks)  # below this, no answer box: better none than a poor one
BOILERPLATE = re.compile(r"\u00a9|all rights reserved|^\W*page \d+( of \d+)?\W*$|^\W*\d+\W*$|cisco public|confidential", re.I)


def page_lines(body):
    return [" ".join(l.split()).strip(" |") for l in (body or "").replace("\x0b", "\n").replace("\f", "\n").splitlines()]


SENTENCE_END = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9\"\u201c(])")


def as_sentences(lines):
    """PDF and Word text breaks lines anywhere: rejoin it, and split it into sentences instead.
    Short lines on their own (headings, table cells) stay as they are."""
    out, buf = [], []
    for l in lines:
        if len(l.split()) <= 4 and not buf:
            out.append(l)
            continue
        buf.append(l)
        if re.search(r"[.!?:]$", l):
            out += SENTENCE_END.split(" ".join(buf))
            buf = []
    if buf:
        out += SENTENCE_END.split(" ".join(buf))
    return [x.strip() for x in out if x.strip()]


def repeated_lines(pages):
    """Headers and footers: lines that are on many pages of one document."""
    if len(pages) < 4:
        return set()
    counts = collections.Counter(l for _, body in pages for l in set(page_lines(body)) if l)
    return {l for l, n in counts.items() if n >= max(3, 0.4 * len(pages))}


def term_forms(con, pos):
    """Each searched term -> the word lists it may appear as (itself, its acronym or spelled-out form)."""
    return [[[norm_word(w) for w in f.split()] for f in [t] + expansions(con, t)] for t in pos]


def other_things(con, pos):
    """Longer names that contain a term's spelled-out form but are something else, e.g. for 'stp':
    'Rapid Spanning Tree Protocol (RSTP)'. -> patterns to blank out before looking for the terms."""
    out = []
    for t in pos:
        if " " in t:
            continue
        for long in expansions(con, t):
            words = r"[\s-]+".join(re.escape(w) for w in long.split())
            out.append(re.compile(r"\b[\w-]+[\s-]+%s\w*\s*\((?!%s\))[^()\s]{2,12}\)" % (words, re.escape(t)), re.I))
    return out


def find_forms(tokens, forms):
    """Positions in tokens where any of the forms (word lists) appears."""
    hits = set()
    for form in forms:
        n = len(form)
        if not n or form[0] not in tokens:
            continue
        for i in range(len(tokens) - n + 1):
            if tokens[i:i + n] == form:
                hits.update(range(i, i + n))
    return hits


def says_what_it_is(line, forms):
    """Does the line start with the thing asked about (one of forms), followed by what it is?"""
    words = list(re.finditer(r"\w+", line))
    toks = [norm_word(m.group(0)) for m in words]
    for g in [forms]:
        for form in g:
            n = len(form)
            for i in range(0, min(3, len(toks) - n + 1)):  # the term first ("the", "a" or "an" may come before it)
                if all(t in ("the", "a", "an") for t in toks[:i]) and toks[i:i + n] == form \
                        and DEFINES.match(line[words[i + n - 1].end():]):
                    return True
    return False


def best_answer(q, scope="", results=None):
    """-> the passage that best answers q, or None if nothing answers it well.
    results: the first page of a plain search for q, when it has just been done."""
    teaching = used_for() == "education"
    pos = in_text(parse_query(q)[0])
    if not pos or any(isinstance(t, (AnyOf, Wild)) for t in pos):    # vlan OR trunk: no one passage answers that
        return None
    asks_what = bool(re.match(r"\s*(what|what's|whats|define|definition|meaning|explain|describe)\b", q, re.I))
    question = asks_what or q.strip().endswith("?") or bool(
        re.match(r"\s*(how|why|when|where|which|who|does|do|is|are|can|should|difference|compare)\b", q, re.I))
    if not question and len([w for t in pos for w in t.split()]) < 2:
        return None  # one word isn't a question: the results say more than a passage would
    if results is None:
        results = search(q, 1, ANSWER_DOCS, scope + "/" if scope else "")[0]
    results = results[:ANSWER_DOCS]
    if not results:
        return None
    con = db()
    try:
        pos = merge_phrases(con, pos)
        groups = term_forms(con, pos)
        not_it = other_things(con, pos)
        # what a definition must start with: everything asked about, in order (or one term's other form)
        subject = [[norm_word(w) for t in pos for w in t.split()]] + (groups[0][1:] if len(groups) == 1 else [])
        best = None
        present = [re.compile("|".join(r"(?<!\w)" + r"\W+".join(re.escape(w) + "s?" for w in f) + r"(?!\w)"
                                       for f in g if f)) for g in groups if any(g)]
        for rank, r in enumerate(results):
            if file_type(r["path"]) in ARCHIVE_EXT:
                continue  # a zip's files are quoted from where they're unpacked, if anywhere
            fid = con.execute("SELECT id FROM files WHERE path = ?", (r["path"],)).fetchone()
            if not fid:
                continue
            pages = file_pages(con, fid[0])
            if not pages:
                pages = [(None, con.execute("SELECT substr(body, 1, 300000) FROM docs WHERE rowid = ?", (fid[0],)).fetchone()[0])]
            skip = repeated_lines(pages)
            slides = file_type(r["path"]) in (".pptx", ".ppt")
            for page, body in pages:
                # an answer has every searched term, so skip pages without them: a term's words, one after
                # another (a word may have lost a plural s: norm_word), as answers are matched below
                low = (body or "").lower()
                if not all(rx.search(low) for rx in present):
                    continue
                lines = [l for l in page_lines(body) if l and re.search(r"\w", l) and l not in skip
                         and not BOILERPLATE.search(l) and not (teaching and TEACHER_NOTE.search(l))]
                if not slides:
                    lines = as_sentences(lines)
                looked_at = []  # the lines with other things (RSTP when asked about STP) blanked out
                for l in lines:
                    for rx in not_it:
                        l = rx.sub(" ", l)
                    looked_at.append(l)
                toks = [[norm_word(w) for w in re.findall(r"\w+", l)] for l in looked_at]
                for start in range(len(lines)):
                    words, end = 0, start
                    while end < len(lines) and words + len(toks[end]) <= ANSWER_MAX_WORDS:
                        words += len(toks[end])
                        end += 1
                    if end == start or words < ANSWER_MIN_WORDS:
                        continue
                    flat = [t for k in range(start, end) for t in toks[k]]
                    found = [find_forms(flat, g) for g in groups]
                    if not all(found):  # every word searched for must be in it
                        continue
                    first = find_forms(toks[start], [f for g in groups for f in g])
                    score = 1.0 - 0.08 * rank
                    score += 0.3 if first else 0                 # starts with what was asked about
                    hit_lines = sum(1 for k in range(start, end) if any(find_forms(toks[k], g) for g in groups))
                    score += 0.4 * hit_lines / (end - start)     # the words are spread through it, not one line
                    span = max(max(h) for h in found) - min(min(h) for h in found) + 1
                    score += 0.3 * min(1.0, len(groups) * 3 / span)  # the words are close together
                    score += 0.4 * min(1.0, words / 35.0)        # has some substance, not just headings
                    prose_words = sum(len(toks[k]) for k in range(start, end) if prose(lines[k]))
                    score += 0.6 * prose_words / words - 0.3     # sentences beat commands and output
                    if re.match(r"[a-z(),.;:]", lines[start]):  # starts mid-sentence
                        score -= 0.4
                    if asks_what and says_what_it_is(looked_at[start], subject):
                        score += 0.8
                    if best is None or score > best[0]:
                        best = (score, r, page, lines[start:end], start > 0, end < len(lines))
        if not best or best[0] < ANSWER_MIN_SCORE:
            return None
        score, r, page, lines, cut_before, cut_after = best
        mark = {w for g in groups for f in g for w in f}
        def show(line):
            return re.sub(r"\w+", lambda m: "<b>%s</b>" % m.group(0) if norm_word(m.group(0)) in mark else m.group(0),
                          html.escape(line))
        ext = file_type(r["path"])
        listy = ext in (".pptx", ".ppt") or sum(len(l.split()) < 12 for l in lines) > len(lines) / 2
        return {"path": r["path"], "name": r["name"], "page": page, "score": round(score, 2),
                "page_label": "Slide" if ext in (".pptx", ".ppt") else "Page",
                "folder": " / ".join(r["path"].split("/")[:-1]), "lines": [show(l) for l in lines],
                "listy": listy, "text": ("\n" if listy else " ").join(lines),
                "more_before": cut_before, "more_after": cut_after}
    finally:
        con.close()


# ---------------------------------------------------------------- AI overview
# A local model writes a short answer from the best-matching pages, citing them (see overview.py).
# This part only chooses the pages; overview.py asks the model, checks the answer and caches it.
OVERVIEW_DOCS = 6        # look in this many top results
OVERVIEW_PAGES = 2       # and take up to this many best-matching pages or slides from each


def looks_like_question(q):
    """A question, or a search of several words: worth writing an overview for without being asked."""
    pos, _, _ = parse_query(q)
    if q.strip().endswith("?") or re.match(
            r"\s*(what|what's|whats|define|explain|describe|how|why|when|where|which|who|does|do|is|are|can|"
            r"should|difference|compare)\b", q, re.I):
        return True
    return len([w for t in pos for w in t.split()]) >= 3


def around_words(text, words, size):
    """The size-long stretch of a long text with the most of the searched words in it (its start if none are)."""
    text = text or ""
    if len(text) <= size or not words:
        return text[:size]
    low = text.lower()
    hits = sorted((m.start(), w) for w in set(words) if len(w) > 2
                  for m in re.finditer(r"\b" + re.escape(w), low))
    if not hits:
        return text[:size]
    best, best_n = 0, -1
    for i, (start, _) in enumerate(hits):
        begin = max(0, start - size // 5)  # a little before the first word, for context
        found = {w for pos, w in hits[i:] if pos < begin + size}
        n = len(found) * 1000 + sum(1 for pos, _ in hits[i:] if pos < begin + size)  # all the words first, then most
        if n > best_n:
            best, best_n = begin, n
    nl = text.rfind("\n", 0, best)  # start at a line
    best = nl + 1 if nl >= 0 and best - nl < 200 else best
    return text[best:best + size]


def overview_passages(q, scope=""):
    """-> the passages to give the model: [{path, name, page, page_label, text}], best first."""
    teaching = used_for() == "education"
    pos = in_text(parse_query(q)[0])
    if not pos:
        return []
    results, _, _ = search(q, 1, OVERVIEW_DOCS, scope + "/" if scope else "")
    con = db()
    try:
        pos = merge_phrases(con, pos)
        any_word = " OR ".join(fts(x) for t in pos for x in [t] + expansions(con, t))
        out, used = [], 0
        words = [w for t in pos for x in [t] + expansions(con, t) for w in x.lower().split()]
        for r in results:
            ext = file_type(r["path"])
            in_zip = ext in ARCHIVE_EXT  # a zip's "pages" are the files inside it, each starting with its name
            fid = con.execute("SELECT id FROM files WHERE path = ?", (r["path"],)).fetchone()
            if not fid:
                continue
            every_page = con.execute("SELECT page, body FROM pages WHERE fileid = ?" + in_file(con, fid[0]), (fid[0],)).fetchall()
            skip = set() if in_zip else repeated_lines(every_page)
            best = con.execute("SELECT page, body FROM pages WHERE pages MATCH ? AND fileid = ?" + in_file(con, fid[0]) + " "
                               "ORDER BY bm25(pages) LIMIT ?", (any_word, fid[0], OVERVIEW_PAGES)).fetchall()
            if not best and not every_page:  # one block of text (Word, text files): where the words are
                body = con.execute("SELECT body FROM docs WHERE rowid = ?", (fid[0],)).fetchone()
                best = [(None, around_words(body[0], words, overview.PASSAGE_CHARS * 2))] if body else []
            slides = ext in (".pptx", ".ppt")
            for page, body in sorted(best, key=lambda pb: pb[0] or 0):
                name, url, label = r["name"], None, "Slide" if slides else "Page"
                if in_zip:
                    member, _, body = (body or "").partition("\n")
                    name = "%s (in %s)" % (member.rsplit("/", 1)[-1], r["name"])
                    url, label = zip_view_url(r["path"], page, member), "File"
                    body = around_words(body, words, overview.PASSAGE_CHARS * 2)
                lines = [l for l in page_lines(body) if l and re.search(r"\w", l) and l not in skip
                         and not BOILERPLATE.search(l) and not (teaching and TEACHER_NOTE.search(l))]
                text = ("\n".join(lines) if slides else " ".join(as_sentences(lines)))[:overview.PASSAGE_CHARS]
                if len(text) < 40:
                    continue
                if used + len(text) > overview.BUDGET_CHARS:
                    return out
                out.append({"path": r["path"], "name": name, "page": None if in_zip else page, "text": text,
                            "page_label": label, "url": url})
                used += len(text)
                if len(out) >= overview.MAX_PASSAGES:
                    return out
        return out
    finally:
        con.close()


# ---------------------------------------------------------------- routes
# ---------------------------------------------------------------- topic cards
# "ipv6 facts", "hsrp stats", "dhcp snooping commands": a card about the topic, put together from
# your documents: what it is, key facts (numbers, defaults, standards), the commands used with it,
# related topics and where to read more. Only statements from the documents are used, each linked.
CARD_WORDS = {"stats", "stat", "facts", "fact", "info", "information", "overview", "summary", "cheatsheet",
              "basics", "details", "specs", "quick", "key", "card", "about"}
CARD_FOCUS = {"commands": "commands", "command": "commands", "cli": "commands", "syntax": "commands",
              "defaults": "defaults", "default": "defaults", "timers": "defaults"}
CARD_DOCS = 15
CARD_FACTS = 6
FACT_NUM = re.compile(r"\d")
FACT_WORDS = re.compile(r"\b(default|bits?|bytes?|port|range|maximum|minimum|seconds?|ms|priority|multicast|"
                        r"hexadecimal|length|prefix|version|layer|standard|ieee|rfc|tcp|udp|"
                        r"timers?|hello|hold|interval|cost|metric|administrative distance)\b", re.I)
FACT_STATES = re.compile(r"\b(is|are|was|uses?|has|have|provides?|supports?|allows?|sends?|requires?|must|can be|"
                         r"by default|defaults? to|ranges?|consists?|contains?|operates?|runs?|replaces?|defines?|"
                         r"enables?|prevents?|identif(y|ies)|works?|listens?)\b", re.I)
FACT_DOING = re.compile(r"^(step \d+|note\b|tip\b|task\b|part \d+|use|verify|configure|issue|set|from|ping|enter|"
                        r"navigate|assign|open|click|type|record|display|examine|observe|create|add|remove|apply|"
                        r"connect|save|in this|you|while|if you|after|before|when you|now|next|then|first|finally|"
                        r"repeat|check|answer|question|explain|describe|why|what|how|which|list|complete|refer|"
                        r"review|test|try|log ?in|access|exit|return|close|start|restart|reload|copy|erase|delete|"
                        r"cable|disable|enable|as shown|notice|the following|for example|in the|specify|change|"
                        r"select|choose|make|ensure|be sure|go|place|move|drag|run|execute|policy|goal|objective)\b", re.I)
FACT_JUNK = re.compile(r"\b\d+\.\d+\.\d+\b.*\|.*\b(lab|packet tracer|syntax checker|video|activity|recommended|"
                       r"optional)\b|\(cont\.?\)|\byou\b|\byour\b|\bwe\b|\bissue the\b|\bthe following\b|"
                       r"\bexample\b|\bwill (now )?(see|configure|use|verify|learn|receive)\b|"
                       r"\b(R|S|D|A|SW|PC)-?\d\b|\bPC-[A-Z]\b|\bthis (lab|activity|topology)\b|"
                       r"^\d+(\.\d+)+:?\s|^[A-Z][\w ]{0,20}:\s", re.I)
CARD_CMD = re.compile(r"^(?:\S+[#>]\s*)?((?:show|ipv6|ip|interface|router|no|switchport|standby|vrrp|spanning-tree|"
                      r"channel-group|debug|clear|crypto|username|transport|access-list|port-security|errdisable|"
                      r"lacp|pagp|vlan|snmp-server|ntp|aaa|login|service|hostname|banner|logging|track|"
                      r"glbp|fhrp|dot1x|wlan|radius|tacacs|zone|class-map|policy-map|object-group)"
                      r"(?:\s+[\w\-/.:{}|\[\]<>]+){0,7})\s*$")


def card_query(q):
    """'ipv6 stats' -> ('ipv6', 'facts'); 'hsrp commands' -> ('hsrp', 'commands'); else None."""
    words = re.findall(r"[\w-]+|\"[^\"]*\"", q.lower())
    if any(w.startswith('"') or w.startswith("-") for w in words) or has_operators(q):
        return None
    words = [w for w in words if w not in ("cheat",)]
    focus = [CARD_FOCUS[w] for w in words if w in CARD_FOCUS]
    asked = [w for w in words if w in CARD_WORDS or w in CARD_FOCUS or w == "sheet"]
    rest = [w for w in words if w not in CARD_WORDS and w not in CARD_FOCUS and w != "sheet" and w not in QUESTION_WORDS]
    if not asked or not rest or len(rest) > 3:
        return None
    return " ".join(rest), (focus[0] if focus else "facts")


GENERIC_COMMANDS = re.compile(r"^(interface|ip address|no shutdown|shutdown|hostname|exit|end|configure|enable|"
                              r"show (run|running-config|start|startup-config|ip interface brief|version|clock|ip route|"
                              r"interfaces?|vlan|cdp)|no shut|"
                              r"copy|write|reload|ping|traceroute|description|ip route|router|line|vlan \d+|"
                              r"switchport mode|switchport access|no ip domain|banner|service|login|password)\b")
GENERIC_TOPICS = {"vlan", "mac", "ip", "ipv4", "tcp", "udp", "lan", "wan", "arp", "dns", "pc", "os", "id", "it",
                  "cli", "gui", "nic", "isp", "url", "http", "https", "acl"}


def tidy_fact(l):
    l = re.sub(r"\s+([,.;:)])", r"\1", l)
    l = re.sub(r"(\d) -(\w)", r"\1-\2", l)
    return re.sub(r"\(\s+", "(", l)


def tidy_command(c):
    out = []
    for t in c.split():
        if re.match(r"^[A-Z][a-z]+", t) and not re.match(r"^(GigabitEthernet|FastEthernet|Ethernet|Port-channel|Vlan|Loopback)", t):
            break  # where the command ends and a description starts
        out.append(t)
    while out and re.fullmatch(r"[a-z]\.|\W+", out[-1]):
        out.pop()
    return " ".join(out).replace(" -", "-")


def readable_pages(con, fid, path, teaching):
    """[(page, its sentences or lines)] of one file, without headers and other clutter. Kept for the rest of this
    request: a comparison goes through the same documents for each side, and for both."""
    memo = request_store.setdefault("readable_pages", {}) if has_request_context() else {}
    if (fid, teaching) not in memo:
        pages = file_pages(con, fid)
        if not pages:
            pages = [(None, con.execute("SELECT substr(body, 1, 300000) FROM docs WHERE rowid = ?", (fid,)).fetchone()[0])]
        skip = repeated_lines(pages)
        slides = file_type(path) in (".pptx", ".ppt")
        out = memo[fid, teaching] = []
        for page, body in pages:
            lines = [l for l in page_lines(body) if l and re.search(r"\w", l) and l not in skip
                     and not BOILERPLATE.search(l) and not (teaching and TEACHER_NOTE.search(l))]
            out.append((page, lines if slides else as_sentences(lines)))
    return memo[fid, teaching]


def topic_card(term, scope="", focus="facts"):
    """-> {title, long, definition, facts, commands, related, sources} or None if too little is known."""
    teaching = used_for() == "education"
    results, total, _ = search(term, 1, CARD_DOCS, scope + "/" if scope else "")
    results = [r for r in results if file_type(r["path"]) not in ARCHIVE_EXT]
    if not results:
        return None
    con = db()
    try:
        pos = merge_phrases(con, parse_query(term)[0])
        if not pos:
            return None
        groups = term_forms(con, pos)
        long = expansions(con, pos[0]) if len(pos) == 1 else []
        subject = [[norm_word(w) for t in pos for w in t.split()]] + (groups[0][1:] if len(groups) == 1 else [])
        acronyms = {a for (a,) in con.execute("SELECT DISTINCT lower(short) FROM acronyms")}
        cands, defs, related = [], [], collections.Counter()
        commands, command_text, command_on_topic, command_pages = collections.Counter(), {}, set(), {}
        spellings = collections.Counter()
        # how commands name it: "spanning-tree" for Spanning Tree Protocol
        cmd_forms = {"-".join(f[:2]) for g in groups for f in g if len(f) >= 2 and len(f[0]) > 2}
        names = [r"[\s-]+".join(re.escape(w) for w in f) for g in groups[:1] for f in g]
        def_re = re.compile(r"^(the |an? )?(%s)s?\b\s*(\([^)]{1,40}\)\s*)?,?\s*(is|are|refers to|provides|enables|"
                            r"allows|lets|creates|combines|bundles|prevents|protects|was developed|stands for)\b"
                            % "|".join(names), re.I)
        term_re = re.compile(r"\b(%s)\b" % r"[\s-]+".join(re.escape(w) for t in pos for w in t.split()), re.I)
        for rank, r in enumerate(results):
            fid = con.execute("SELECT id FROM files WHERE path = ?", (r["path"],)).fetchone()
            if not fid:
                continue
            for page, lines in readable_pages(con, fid[0], r["path"], teaching):
                page_toks = [[norm_word(w) for w in re.findall(r"\w+", l)] for l in lines]
                mentions = [i for i, t in enumerate(page_toks) if all(find_forms(t, g) for g in groups)]
                for i, (l, toks) in enumerate(zip(lines, page_toks)):
                    on_page = any(abs(i - j) <= 4 for j in mentions)  # a command near a mention of the topic
                    hits = [find_forms(toks, g) for g in groups]
                    n = len(l.split())
                    m = CARD_CMD.match(l)
                    if m and on_page and ((n <= 9 and l[0].islower() and not l.endswith(".")) or re.match(r"^\S+[#>]", l)):
                        c = tidy_command(" ".join(m.group(1).split()))
                        if c and not re.search(r"\b\d+\.\d+\.\d+\.\d+\b|\b2001:|fe80::", c, re.I) \
                                and not GENERIC_COMMANDS.match(c):
                            key = re.sub(r"\d+", "N", c)  # standby 11 priority 150 = standby 21 priority 110
                            commands[key] += 1
                            command_text.setdefault(key, c)
                            command_pages.setdefault(key, set()).add((fid[0], page))
                            if all(hits) or any(f in c.lower() for f in cmd_forms):
                                command_on_topic.add(key)
                        continue
                    if not all(hits):
                        continue
                    spellings.update(term_re.findall(l))
                    for t in set(toks) & acronyms:  # topics mentioned together
                        related[t] += 1
                    first = min(min(h) for h in hits)
                    if 6 <= n <= 45 and not FACT_JUNK.search(l) and "|" not in l and def_re.match(l):
                        defs.append((1 - 0.05 * rank + (0.5 if re.search(r"\b(is|are) (a|an|the)\b", l) else 0)
                                     - abs(n - 20) * 0.02, l, r, page))
                    if n < 6 or n > 34 or CLI_LINE.search(l) or FACT_DOING.match(l) or FACT_JUNK.search(l) \
                            or "|" in l or not FACT_STATES.search(l):
                        continue
                    if first > 0 and toks[first - 1] in ("unlike", "than", "like", "versus", "vs"):
                        continue  # about something else: "Unlike HSRP, VRRP ..."
                    if focus == "defaults" and not re.search(r"\bdefault|\btimers?\b", l, re.I):
                        continue
                    if not (FACT_NUM.search(l) or FACT_WORDS.search(l)):
                        continue
                    score = (1 - 0.04 * rank + (0.8 if FACT_NUM.search(l) else 0)
                             + (0.6 if re.search(r"\bdefault\b", l, re.I) else 0)
                             + min(3, len(FACT_WORDS.findall(l))) * 0.25 + (0.5 if first <= 3 else 0)
                             - abs(n - 16) * 0.02 + (0.3 if l[0].isupper() and l.rstrip()[-1:] in ".)" else -0.3))
                    cands.append((score, set(t for t in toks if len(t) > 2), l, r, page))
    finally:
        con.close()
    definition = None
    if defs:
        _, l, r, page = max(defs, key=lambda d: d[0])
        definition = {"text": tidy_fact(SENTENCE_END.split(l)[0]), "name": r["name"],
                      "path": r["path"], "page": page, "page_label": r["page_label"]}
    facts = []
    def_words = set(re.findall(r"\w+", definition["text"].lower())) if definition else set()
    for c in sorted(cands, key=lambda c: -c[0]):
        if def_words and len(c[1] & def_words) >= 0.7 * len(def_words):
            continue  # the definition already says it
        if any(len(c[1] & f[1]) / max(1, len(c[1] | f[1])) >= 0.6 for f in facts):
            continue  # says the same as one already picked
        facts.append(c)
        if len(facts) == CARD_FACTS:
            break
    # commands that name the topic first, then ones seen at least twice on pages about it
    con = db()
    try:
        def mostly_here(k):  # seen on 2+ pages about the topic, and those are at least half the pages it's on
            here = len(command_pages.get(k, ()))
            if here < 2:
                return False
            try:
                everywhere = con.execute("SELECT count(*) FROM pages WHERE pages MATCH ?",
                                         (fts(command_text[k]),)).fetchone()[0]
            except sqlite3.Error:
                return False
            return here * 3 >= everywhere
        cmds = [command_text[k] for k, n in sorted(commands.items(), key=lambda kv: (kv[0] not in command_on_topic, -kv[1]))
                if k in command_on_topic][:8]
        if len(cmds) < 8:
            cmds += [command_text[k] for k, n in commands.most_common(30)
                     if k not in command_on_topic and mostly_here(k)][:8 - len(cmds)]
    finally:
        con.close()
    if len(facts) < 2 and len(cmds) < 3:
        return None  # too little to be worth a card
    term_words = {norm_word(w) for t in pos for w in t.split()} | {norm_word(w) for x in long for w in x.split()}
    con = db()
    try:  # related: often mentioned with it, and not something every document mentions
        def docs_with(t):
            return con.execute("SELECT count(*) FROM docs WHERE docs MATCH ?", (fts(t),)).fetchone()[0] or 1
        rel = sorted(((n / math.sqrt(docs_with(t)), t) for t, n in related.most_common(20)
                      if t not in term_words and t not in GENERIC_TOPICS and n >= 2), reverse=True)
    finally:
        con.close()
    cased = [w for w, _ in spellings.most_common() if w != w.lower()]  # "VRRP" over "vrrp" from CLI output
    title = cased[0] if cased else spellings.most_common(1)[0][0] if spellings else term
    def src(r, page):
        return {"name": r["name"], "path": r["path"], "page": page, "page_label": r["page_label"]}
    return {
        "term": term, "title": title if title != title.lower() else title.title(),
        "long": long[0].title() if long else None, "focus": focus, "definition": definition,
        "facts": [{"text": tidy_fact(l), **src(r, page)} for _, _, l, r, page in facts],
        "commands": cmds,
        "related": [t.upper() for _, t in rel[:6]],
        "sources": [src(r, r["page"]) for r in results[:3]],
    }


# ---------------------------------------------------------------- comparison cards
# "hsrp vs vrrp", "compare lacp and pagp", "difference between stp and rstp": the two side by side.
# A table of what can be read off the documents for each (standard, addresses, port, defaults, timers…),
# the sentences that contrast them, and each one's key facts. All quoted, all linked.
COMPARE_RE = re.compile(r"^\s*(?:compare\s+|(?:the\s+)?differences?\s+between\s+|(?:what(?:'s| is| are)\s+)?"
                        r"(?:the\s+)?differences?\s+between\s+)?(.+?)\s+(?:vs\.?|versus|and|or|compared\s+(?:to|with))\s+"
                        r"(.+?)\s*(?:differences?|comparison|compared)?\s*\??\s*$", re.I)
CONTRAST = re.compile(r"\b(unlike|whereas|while|but|however|instead|compared|than|both|differ|difference|"
                      r"proprietary|open standard|same|similar|alternative|replaces?|faster|slower|more|less)\b", re.I)
# (row name, pattern, how to show what was found)
COMPARE_ROWS = [
    ("Standard", re.compile(r"\b(cisco[- ]proprietary|proprietary|open standard|(?:ieee\s+)?802\.\d+[a-z]{0,3}|rfc\s?\d{3,4})\b", re.I),
     lambda m: {"cisco proprietary": "Cisco proprietary", "cisco-proprietary": "Cisco proprietary"}.get(
         m.group(1).lower(), m.group(1)[0].upper() + m.group(1)[1:])),
    ("Multicast address", re.compile(r"\b((?:22[4-9]|23\d)\.\d{1,3}\.\d{1,3}\.\d{1,3}|ff0[0-9a-f]::[0-9a-f:]+)\b", re.I),
     lambda m: m.group(1)),
    ("Port", re.compile(r"\b(udp|tcp)\s+port\s+(\d{1,5})\b|\bport\s+(\d{1,5})\s*\(?(udp|tcp)\b", re.I),
     lambda m: "%s %s" % ((m.group(1) or m.group(4)).upper(), m.group(2) or m.group(3))),
    ("IP protocol", re.compile(r"\bip protocol(?: number)?\s+(\d{1,3})\b", re.I), lambda m: m.group(1)),
    ("Default priority", re.compile(r"\bdefault priority(?: value)?(?: is| of)?\s+(\d{1,3})\b|\bpriority (?:is|of)\s+(\d{1,3}) by default\b", re.I),
     lambda m: m.group(1) or m.group(2)),
    ("Preemption", re.compile(r"\bpreempt\w*\b[^.]{0,40}?\b(enabled|disabled|on|off|not enabled)\b[^.]{0,20}\bby default\b|"
                              r"\b(uses|has) preempt\w* by default\b|\bby default\b[^.]{0,30}\bpreempt\w* is (enabled|disabled)\b", re.I),
     lambda m: "On by default" if (m.group(2) or (m.group(1) or m.group(3) or "").lower() in ("enabled", "on")) else "Off by default"),
    ("Hello / hold", re.compile(r"\b(\d{1,3})[- ]?second hello\b[^.]{0,40}?\b(\d{1,3})[- ]?second hold\b|"
                                r"\bhello (?:timer|interval|time)[^.]{0,25}?\b(\d{1,3}(?:\.\d+)?) ?(seconds?|s|ms|milliseconds?)\b", re.I),
     lambda m: ("%s s / %s s" % (m.group(1), m.group(2))) if m.group(1) else "hello %s %s" % (m.group(3), m.group(4))),
    ("MAC address", re.compile(r"\bmac\b[^.]{0,40}?\b([0-9a-f]{4}[.:][0-9a-f]{4}[.:][0-9a-fx]{4})\b(?!:)", re.I), lambda m: m.group(1)),
    ("Groups", re.compile(r"\bgroup numbers?\b[^.]{0,40}?\bbetween (\d+) and (\d+)\b|\b(\d+)\s*(?:to|-|–)\s*(\d+)\s+groups\b", re.I),
     lambda m: "%s–%s" % (m.group(1) or m.group(3), m.group(2) or m.group(4))),
    ("Modes", re.compile(r"\bmodes?\b[^.]{0,20}?\b(active|desirable|on)\b[^.]{0,20}?\b(passive|auto)\b", re.I),
     lambda m: "%s / %s" % (m.group(1).lower(), m.group(2).lower())),
]
COMPARE_NEAR = 70  # characters between the topic's name and the value


def compare_query(q):
    """'hsrp vs vrrp' -> ('hsrp', 'vrrp'), or None."""
    if '"' in q or re.search(r"(^|\s)-\S", q) or has_operators(q):
        return None
    if not re.search(r"\b(vs\.?|versus|compare|compared|difference|differences|comparison)\b", q, re.I):
        return None
    m = COMPARE_RE.match(q)
    if not m:
        return None
    a, b = (" ".join(w for w in x.lower().split() if w not in QUESTION_WORDS) for x in m.groups())
    if not a or not b or a == b or len(a.split()) > 3 or len(b.split()) > 3:
        return None
    return a, b


def compare_card(a, b, scope=""):
    teaching = used_for() == "education"
    sides = []
    for term in (a, b):
        card = topic_card(term, scope)
        if not card:  # little known about it on its own: just its name, and what the table finds
            con = db()
            try:
                long = expansions(con, term) if " " not in term else []
            finally:
                con.close()
            if not search(term, 1, 1, scope + "/" if scope else "")[1]:
                return None  # not in the documents at all
            card = {"term": term, "title": term.upper() if len(term) <= 6 and " " not in term else term,
                    "long": long[0].title() if long else None, "definition": None, "facts": [], "commands": []}
        sides.append(card)
    con = db()
    try:
        forms, name_res, not_it = [], [], []
        for term in (a, b):
            pos = merge_phrases(con, parse_query(term)[0])
            forms.append(term_forms(con, pos))
            not_it += other_things(con, pos)
            name_res.append(re.compile(r"\b(%s)s?\b" % "|".join(
                r"[\s-]+".join(re.escape(w) for w in f) for g in forms[-1][:1] for f in g), re.I))
        res_a = search(a, 1, CARD_DOCS, scope + "/" if scope else "")[0]
        res_b = search(b, 1, CARD_DOCS, scope + "/" if scope else "")[0]
        both = search(a + " " + b, 1, CARD_DOCS, scope + "/" if scope else "")[0]
        seen, docs = set(), []
        for r in both + res_a + res_b:
            if r["path"] not in seen and file_type(r["path"]) not in ARCHIVE_EXT:
                seen.add(r["path"])
                docs.append(r)
        cells = [{} for _ in sides]   # row -> (value, line, r, page, rank)
        contrasts = []
        for rank, r in enumerate(docs[:30]):
            fid = con.execute("SELECT id FROM files WHERE path = ?", (r["path"],)).fetchone()
            if not fid:
                continue
            for page, lines in readable_pages(con, fid[0], r["path"], teaching):
                for l in lines:
                    if FACT_JUNK.search(l) or FACT_DOING.match(l) or CLI_LINE.search(l):
                        continue
                    seen_as = l
                    for rx in not_it:  # "Multiple Spanning Tree Protocol (MST)" isn't STP
                        seen_as = rx.sub(lambda m: " " * len(m.group(0)), seen_as)
                    toks = [norm_word(w) for w in re.findall(r"\w+", seen_as)]
                    has = [all(find_forms(toks, g) for g in f) for f in forms]
                    n = len(l.split())
                    if all(has):
                        if 7 <= n <= 40 and "|" not in l and CONTRAST.search(l) and FACT_STATES.search(l):
                            contrasts.append((rank, l, r, page))
                        continue
                    if not any(has) or n > 40:
                        continue
                    side = 0 if has[0] else 1
                    names = [x.span() for x in name_res[side].finditer(seen_as)]
                    subject = any(len(seen_as[:s0].split()) <= 3 for s0, _ in names)
                    for row, rx, show in COMPARE_ROWS:
                        m = rx.search(seen_as)
                        if not m:
                            continue
                        apart = [(s0, e) for s0, e in names if e <= m.start() or s0 >= m.end()]  # not inside the value
                        if not apart or not (subject or any(0 <= m.start() - e <= COMPARE_NEAR for s0, e in apart)):
                            continue  # the value has to be said about it, not just in the same sentence
                        if row not in cells[side] or cells[side][row][4] > rank:
                            cells[side][row] = (show(m), l, r, page, rank)
    finally:
        con.close()
    rows = []
    for row, _, _ in COMPARE_ROWS:
        got = [c.get(row) for c in cells]
        if not any(got):
            continue
        rows.append({"name": row, "cells": [None if g is None else {"value": g[0], "text": g[1], "name": g[2]["name"],
                                                                     "path": g[2]["path"], "page": g[3],
                                                                     "page_label": g[2]["page_label"]} for g in got]})
    picked = []
    for rank, l, r, page in sorted(contrasts, key=lambda c: c[0]):
        words = set(re.findall(r"\w+", l.lower()))
        if any(len(words & p[0]) >= 0.6 * len(words) for p in picked):
            continue
        picked.append((words, {"text": tidy_fact(l), "name": r["name"], "path": r["path"], "page": page,
                               "page_label": r["page_label"]}))
        if len(picked) == 4:
            break
    if not rows and not picked and not all(s["facts"] for s in sides):
        return None
    for s in sides:
        s["facts"] = s["facts"][:4]
        s["commands"] = s["commands"][:4]
    return {"a": a, "b": b, "sides": sides, "rows": rows, "contrasts": [p[1] for p in picked]}
