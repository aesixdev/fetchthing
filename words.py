"""Turning what you type into a search: phrases, acronyms and synonyms."""
import collections
import datetime
import functools
import html
import itertools
import re
import time
from flask import g as request_store, has_request_context

from config import SUPPORTED, UPLOAD_PREFIX
from reading import normalize_long


synonym_cache = {"groups": None}


def synonym_groups(con):
    """[[phrase, ...], ...] (lowercase), from Manage -> Pinned & synonyms."""
    if synonym_cache["groups"] is None:
        synonym_cache["groups"] = [[t for t in terms.split("|") if t]
                                   for (terms,) in con.execute("SELECT terms FROM synonyms ORDER BY id")]
    return synonym_cache["groups"]


def same_phrase(a, b):
    return [norm_word(w) for w in a.split()] == [norm_word(w) for w in b.split()]


def synonyms_of(con, term):
    t = " ".join(term.lower().split())
    out = []
    for g in synonym_groups(con):
        if any(same_phrase(t, x) for x in g):
            out += [x for x in g if not same_phrase(t, x) and x not in out]
    return out


# ---------------------------------------------------------------- "in quotes": exactly these words
def folded(text):
    """Lower case and without accents, the way the index compares letters."""
    import unicodedata
    text = text.lower()
    return text if text.isascii() else "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c))


@functools.lru_cache(maxsize=1000)
def exact_pattern(phrase):
    words = re.findall(r"[^\W_]+", folded(phrase))
    return (words[0] if words else ""), re.compile(r"(?<![^\W_])" + r"[\W_]+".join(map(re.escape, words)) + r"(?![^\W_])")


PIECE, OVERLAP = 1_000_000, 400                  # characters: long texts are looked through a piece at a time


def pieces(text):
    """A long text in pieces that overlap a little, so nothing on the edge of one is missed: (where it starts, piece)."""
    for at in range(0, max(1, len(text)), PIECE):
        start = max(0, at - OVERLAP)
        yield start, text[start:at + PIECE + OVERLAP]


def has_phrase(phrase, text):
    """Is exactly this phrase somewhere in text? A piece's cut-off edges don't count as the edge of a word."""
    for start, piece in pieces(text):
        low = folded(piece)
        m = exact_at(phrase, low)
        while m and ((start and m.start() == 0) or (m.end() == len(low) and start + len(piece) < len(text))):
            m = exact_at(phrase, low, m.start() + 1)
        if m:
            return True
    return False


def exact_at(phrase, text, at=0):
    """-> the first place in text (already folded) with exactly this phrase, or None."""
    first, pattern = exact_pattern(phrase)
    at = text.find(first, at)                    # much quicker than the pattern at finding where to look
    while first and at >= 0:
        m = pattern.match(text, at)
        if m:
            return m
        at = text.find(first, at + 1)
    return None


def add_exact(con):
    """has_exact(phrase, text, ...) in SQL."""
    con.create_function("has_exact", -1, lambda phrase, *texts: any(has_phrase(phrase, t) for t in texts if t), deterministic=True)


def only_exact(term):
    return isinstance(term, Exact) or isinstance(term, InName) and isinstance(term.term, Exact)


def exact_sql(pos, neg, table, columns, names=None):
    """-> (SQL that keeps only rows of an index table that really have the phrases in quotes, and none of the
    ones left out; its arguments). columns: where to look. names: the column with the file's name, as in fts()."""
    def one(t):
        if isinstance(t, InName):
            where = names and table + "." + names or ", ".join(table + "." + c for c in t.columns.strip("{}").split())
            return "has_exact(?, %s)" % where, [str(t.term)]
        return "has_exact(?, %s)" % columns, [str(t)]
    sql, args = "", []
    for t in pos:
        if isinstance(t, AnyOf):                 # "avs" OR vlan
            if any(only_exact(x) for x in t.options):
                each = [one(x) if only_exact(x) else
                        ("%s.rowid IN (SELECT rowid FROM %s WHERE %s MATCH ?)" % (table, table, table), [fts(x, names=names)])
                        for x in t.options]
                sql += " AND (%s)" % " OR ".join(s for s, _ in each)
                args += [a for _, more in each for a in more]
        elif only_exact(t):
            s, more = one(t)
            sql, args = sql + " AND " + s, args + more
    for t in neg:
        if only_exact(t):
            s, more = one(t)
            sql, args = sql + " AND NOT " + s, args + more
    return sql, args


def joined(op, groups, partial=False, names=None):
    """The search for all (AND) or any (OR) of these groups of words. What's in quotes is always required."""
    each = lambda gs: ["(" + " OR ".join(fts(x, partial, names) for x in g) + ")" for g in gs]
    must = [g for g in groups if op == " AND " or only_exact(g[0])]
    may = [g for g in groups if g not in must]
    parts = each(must) + (["(" + " OR ".join(each(may)) + ")"] if may and not must else [])
    return "(" + " AND ".join(parts) + ")"


def exact_snippet(body, terms, width=110):
    """The first place with a phrase in quotes, with that and the other words marked like snippet() does."""
    exact = [t for t in terms if isinstance(t, Exact)]
    body = next((p for _, p in pieces(body) for low in [folded(p)] if any(exact_at(t, low) for t in exact)), "")
    text = folded(body)
    if len(text) != len(body):                   # letters that fold to more than one: show it without its accents
        body = text
    m = next((m for m in (exact_at(t, text) for t in exact) if m), None)
    if not m:
        return ""
    start, end = max(0, m.start() - width), min(len(body), m.end() + width)
    while start and start < m.start() and not body[start - 1].isspace():
        start += 1
    while end < len(body) and end > m.end() and not body[end].isspace():
        end -= 1
    words = [exact_pattern(t)[1].pattern for t in terms if re.search(r"[^\W_]", t)]
    hits, piece, at = sorted((h.start(), h.end()) for w in words for h in re.finditer(w, text[start:end])), "", 0
    for a, b in hits:
        if a >= at:
            piece += body[start + at:start + a] + "\x02" + body[start + a:start + b] + "\x03"
            at = b
    return ("… " if start else "") + piece + body[start + at:end] + (" …" if end < len(body) else "")


def exact_marks(text, pos):
    """A marked name or folder: without the marks on words that only have the same stem as what's in quotes."""
    exact = {w for t in pos if only_exact(t) for w in folded(t).replace("_", " ").split()}
    other = {norm_word(w) for t in pos if not only_exact(t) for w in t.split()}
    if not exact:
        return text
    keep = lambda m: m.group(0) if any(w in exact or norm_word(w) in other for w in re.findall(r"[^\W_]+", folded(m.group(1)))) else m.group(1)
    return re.sub("\x02(.*?)\x03", keep, text or "", flags=re.S)


def merge_phrases(con, pos):
    """Unquoted words that together are a synonym ('port channel') become one term."""
    groups = synonym_groups(con)
    if not groups or len(pos) < 2:
        return pos
    phrases = [x for g in groups for x in g if " " in x]
    out, i = [], 0
    while i < len(pos):
        for n in (4, 3, 2):
            joined = " ".join(pos[i:i + n])
            if i + n <= len(pos) and all(type(t) is str for t in pos[i:i + n]) and any(same_phrase(joined, p) for p in phrases):
                out.append(Words(joined))
                i += n
                break
        else:
            out.append(pos[i])
            i += 1
    return out


def expansions(con, term):
    """Other ways the same thing is written: 'hsrp' -> ['hot standby router protocol'] and back,
    plus the synonyms you added."""
    if isinstance(term, AnyOf):
        return list(dict.fromkeys(x for t in term.options for x in expansions(con, t)))
    if isinstance(term, (Wild, InName, Exact)):
        return []
    syn = synonyms_of(con, term)
    return syn + [x for x in acronym_forms(con, term) if x.lower() not in syn]


def acronym_forms(con, term):
    t = " ".join(term.split())
    if " " not in t:
        if len(t) < 3:
            return []
        rows = con.execute("SELECT long, count(*) c FROM acronyms WHERE short=? GROUP BY long "
                           "ORDER BY c DESC LIMIT 3", (t.upper(),)).fetchall()
    else:
        rows = con.execute("SELECT short, count(*) c FROM acronyms WHERE long=? GROUP BY short "
                           "ORDER BY c DESC LIMIT 2", (normalize_long(t),)).fetchall()
    return [r[0] for r in rows if r[0].lower() != t.lower()]


# ---------------------------------------------------------------- search
QUESTION_WORDS = set("""
    what whats is are was were be the a an of to in on at for and or does do did how why when where which
    who whom define definition meaning mean means explain describe between vs versus can could should would
    i you we it its about tell me my please there this that these those
    difference differences differ compare comparison compared work works
""".split())


def plain_query(q):
    """Full-width letters (ｈｓｒｐ), ligatures, odd spaces and dashes -> the plain ones, so they match."""
    import unicodedata
    q = unicodedata.normalize("NFKC", q or "")
    return re.sub(r"[\u2010-\u2015\u2212]", "-", q)


# ---------------------------------------------------------------- what can be typed
#   "exact phrase"   -leaveout   vlan OR trunk   192.168.1.*   *.service
#   type:pdf (or filetype:, ext:)   intitle:backup   inurl:proxmox   site:Network/switches
#   daterange:2026-12-01..2026-12-24   after:2026-12-01   before:2026-12-25
# A minus works in front of all of them except the dates.
OPERATORS = r"(?:type|filetype|ext|intitle|inurl|site|daterange|after|before)"
TOKEN_RE = re.compile(r'(-?)(?:\(*(%s):("[^"]*"|[^\s"]+)|"([^"]+)"|([^\s"]+))' % OPERATORS, re.I)
DATE_RE = re.compile(r"\(*\b(?:daterange|after|before):\S+", re.I)
# the parts of a search that aren't plain words, so they're never "corrected"
NOT_PLAIN_RE = re.compile(r'(\(*-?\b%s:(?:"[^"]*"|\S+)|"[^"]*"|[^\s"]*\*[^\s"]*|-\S+)' % OPERATORS, re.I)


class Term(str):
    """Something to find that isn't just a word or a phrase. As text it's the plain words in it."""
    def __new__(cls, text, **more):
        term = str.__new__(cls, text)
        term.__dict__.update(more)
        return term


class AnyOf(Term):
    """vlan OR trunk: .options"""


class Wild(Term):
    """192.168.1.* or jour*: .pattern"""


class Exact(Term):
    """"avs": in quotes, so just these words, as written. The index keeps words by their stem (av, avs and
    "running", run are the same to it), so what it finds is checked against the text: see exact_sql."""


class InName(Term):
    """intitle: (the file's name) or inurl: (its folders too): .term is what to find, .columns where"""


class Query:
    def __init__(self):
        self.pos, self.neg = [], []                  # what to find, what to leave out
        self.types, self.not_types = [], []
        self.sites, self.not_sites = [], []          # folders
        self.since = self.until = None               # changed from this time, and before this one
        self.special = []                            # the operators used, written one way (for query_key)

    @property
    def lists(self):
        """Without any words, this still says which files to list."""
        return bool(self.types or self.sites or self.since is not None or self.until is not None)


def period(text):
    """'2026-12-25', '12/25/2026', '2026-12' or '2026' -> (when it starts, when it's over), or None."""
    m = re.fullmatch(r"(\d{4})(?:-(\d{1,2})(?:-(\d{1,2}))?)?", text)
    us = re.fullmatch(r"(\d{1,2})/(\d{1,2})/(\d{4})", text)
    if not m and not us:
        return None
    y, mon, d = (us.group(3), us.group(1), us.group(2)) if us else m.groups()
    try:
        first = datetime.date(int(y), int(mon or 1), int(d or 1))
        if d:
            after = first + datetime.timedelta(days=1)
        elif mon:
            after = (first + datetime.timedelta(days=31)).replace(day=1)
        else:
            after = first.replace(year=first.year + 1)
        return tuple(time.mktime(x.timetuple()) for x in (first, after))
    except (ValueError, OverflowError):
        return None


def date_limits(op, value):
    """-> (since, until), either of them None for no limit; or None when it isn't a date."""
    start, dots, end = value.partition("..") if op == "daterange" else (value, "", "")
    first, last = period(start), period(end)
    if (start and not first) or (end and not last) or not (first or last):
        return None
    if op == "after":
        return first[0], None
    if op == "before":
        return None, first[0]
    if not dots:
        return first
    return first and first[0], last and last[1]


def word_term(word):
    """A typed word -> what to find, or None when there's nothing in it to look for."""
    word = re.sub(r"(?<=\w)['\u2019]s$", "", word)  # "fetchthing's" is about fetchthing, not the phrase "fetchthing s"
    text = " ".join(re.findall(r"\w+", word))
    if not text:
        return None
    return Wild(text, pattern=word) if "*" in word and wild_pieces(word) else text


def parse(q):
    """What was typed -> a Query."""
    out, asked, joining = Query(), [], False         # asked: [(term, was it in quotes)]
    last = None                                      # the list the word before went into, if it was something to find

    def add(term, quoted, minus):
        nonlocal joining, last
        if minus:
            out.neg.append(term)
            joining, last = False, None
            return
        if joining:                                  # "a OR b"
            before = asked.pop()[0]
            options = (before.options if isinstance(before, AnyOf) else [before]) + [term]
            term, quoted = AnyOf(" ".join(options), options=options), True
            if "OR" not in out.special:
                out.special.append("OR")
        asked.append((term, quoted))
        joining, last = False, asked

    for minus, op, value, phrase, word in TOKEN_RE.findall(plain_query(q)):
        if word == "OR" and (asked or out.neg or out.lists or out.not_types or out.not_sites):
            joining = last is not None               # several types or folders already mean any of them
            continue
        glob = re.fullmatch(r"\(*\*\.(\w+)\)*", word)
        if glob and "." + glob.group(1).lower() in SUPPORTED:      # *.service: that type of file
            op, value = "type", glob.group(1)
        if op:
            op = {"filetype": "type", "ext": "type"}.get(op.lower(), op.lower())
            quoted = value.startswith('"')
            value = value.strip('"') if quoted else value.rstrip("),;")
            limits = date_limits(op, value) if op in ("daterange", "after", "before") and not minus else None
            name = " ".join(re.findall(r"\w+", value))
            if op == "type" and name:
                (out.not_types if minus else out.types).append(value.lower().lstrip("."))
            elif op == "site" and value.strip("/"):
                (out.not_sites if minus else out.sites).append(value.strip("/"))
            elif limits:
                since, until = limits
                out.since = since if out.since is None else max(out.since, since or out.since)
                out.until = until if out.until is None else min(out.until, until or out.until)
            elif op in ("intitle", "inurl") and name:
                add(InName(name, term=Exact(name) if quoted else word_term(value),
                           columns="title" if op == "intitle" else "{title folder}"), True, minus)
            else:                                    # after:reboot isn't a date: just words
                op = ""
                if name:
                    add(name, False, minus)
            if op:
                if op != "type" or minus:            # (types have always been part of query_key themselves)
                    out.special.append("%s%s:%s" % (minus, op, value.lower()))
                if op not in ("intitle", "inurl"):
                    joining, last = False, None
            continue
        term = Exact(" ".join(re.findall(r"\w+", phrase))) if phrase else word_term(word)
        if term:
            if isinstance(term, Wild):
                out.special.append(term.pattern.lower())
            add(term, bool(phrase), minus)
    # "what is the hsrp virtual mac" -> hsrp virtual mac: words like these are in nearly every
    # document, and requiring them hides the answer. Kept if they're all there is, or in "quotes".
    content = [t for t, quoted in asked if quoted or t.lower() not in QUESTION_WORDS]
    out.pos = content if content else [t for t, _ in asked]
    return out


def parse_query(q):
    """-> (words/phrases to find, words/phrases to leave out, file types)."""
    query = parse(q)
    return query.pos, query.neg, query.types


def has_operators(q):
    """More than words, "phrases" and -leftout: OR, wildcards, type:, dates..."""
    query = parse(q)
    return bool(query.special or query.types)


def narrow_sql(query):
    """The types, folders and dates asked for -> (SQL about files f, its arguments). Needs file_type() in SQL."""
    sql, args = "", []
    for types, sign in ((query.types, ""), (query.not_types, "NOT ")):
        if types:
            sql += " AND file_type(f.path) %sIN (%s)" % (sign, ",".join("?" * len(types)))
            args += ["." + t for t in types]
    for sites, sign in ((query.sites, ""), (query.not_sites, "NOT ")):
        if sites:            # in that folder, or uploaded into it
            starts = [p + s + "/" for s in sites for p in ("", UPLOAD_PREFIX + "/")]
            sql += " AND %s(%s)" % (sign, " OR ".join("lower(substr(f.path, 1, ?)) = lower(?)" for _ in starts))
            args += [x for s in starts for x in (len(s), s)]
    if query.since is not None:
        sql += " AND f.mtime >= ?"
        args.append(query.since)
    if query.until is not None:
        sql += " AND f.mtime < ?"
        args.append(query.until)
    return sql, args


def with_dates(q, start, end):
    """The search with its dates replaced by these (from the date boxes beside the results)."""
    q = " ".join(DATE_RE.sub(" ", q).split())
    start, end = [d if period(d) else "" for d in (start.strip(), end.strip())]
    return ("%s daterange:%s..%s" % (q, start, end)).strip() if start or end else q


def dates_in(query):
    """-> {"from", "to"}: a search's dates for the date boxes (YYYY-MM-DD, or "")."""
    day = lambda t: time.strftime("%Y-%m-%d", time.localtime(t))
    return {"from": day(query.since) if query.since is not None else "",
            "to": day(query.until - 43200) if query.until is not None else ""}   # over at midnight: the day before


def in_text(terms):
    """The terms that can be found in a document's text: not the ones about its name."""
    out = []
    for t in terms:
        if isinstance(t, AnyOf):
            options = in_text(t.options)
            t = AnyOf(" ".join(options), options=options) if len(options) > 1 else options[0] if options else None
        if t and not isinstance(t, InName):
            out.append(t)
    return out


def parse_terms(q):
    """Just the words to find, as they can appear in a document (used for highlighting)."""
    out = []
    for t in in_text(parse(q).pos):
        for x in t.options if isinstance(t, AnyOf) else [t]:
            out += wild_words(x) if isinstance(x, Wild) else [x]
    return out


# ---------------------------------------------------------------- wildcards
# The index can only look up whole words and the starts of words. Other patterns (*tables, net*mode) are
# turned into the words in your documents that fit, the most common ones first.
WILD_WORDS = 60


def words_like(regex, n=WILD_WORDS):
    from searching import vocab          # (searching.py imports this file)
    fits, words = re.compile(regex).fullmatch, vocab["words"]
    return sorted((w for w in words if fits(w)), key=lambda w: (-words[w], w))[:n]


def wild_pieces(pattern):
    """'backup*.sh' -> [(['backup'], False, True), (['sh'], False, False)]: the words between the stars, and
    whether the first and the last of them go on past where the star is."""
    parts = re.split(r"\*+", pattern.lower())
    out = []
    for i, part in enumerate(parts):
        words = re.findall(r"[^\W_]+", part)
        if words:
            out.append((words, i > 0 and part[0].isalnum(), i < len(parts) - 1 and part[-1].isalnum()))
    return out


def wild_phrases(piece, n=WILD_WORDS):
    """One piece -> the index searches that find it."""
    words, before, after = piece
    more = len(words) > 1
    if before:
        first = words_like("[a-z0-9]*" + re.escape(words[0]) + ("[a-z0-9]*" if after and not more else ""), n)
        first = list(dict.fromkeys([words[0]] + first))
    else:
        first = [words[0]]
        if after and not more and len(words[0]) > 1:    # runni*: "running" is in the index as "run"
            first += words_like(re.escape(words[0]) + "[a-z0-9]+", 20)
    star = "*" if after and (more or len(words[0]) > 1) else ""
    return ['"%s"%s' % (" ".join([w] + words[1:]), star) for w in first]


def wild_fts(pattern):
    pieces = wild_pieces(pattern)
    if len(pieces) == 1:
        return "(" + " OR ".join(wild_phrases(pieces[0])) + ")"
    # several: close together (the index can't check their order). 192.168.*.8 leaves out one number
    gap = 1 if not any(before or after for _, before, after in pieces) else 3
    each = [wild_phrases(p, 8)[:8] for p in pieces[:4]]
    found = ["NEAR(%s, %d)" % (" ".join(c), gap) for c in itertools.islice(itertools.product(*each), 100)]
    if all(len(words) == 1 for words, _, _ in pieces) and all(p[2] for p in pieces[:-1]) and all(p[1] for p in pieces[1:]):
        inside = "[a-z0-9]*".join(re.escape(p[0][0]) for p in pieces)       # j*nal: also one word
        ends = ["[a-z0-9]*" if on else "" for on in (pieces[0][1], pieces[-1][2])]
        found += ['"%s"' % w for w in words_like(ends[0] + inside + ends[1])]
    return "(" + " OR ".join(found) + ")"


def wild_words(term):
    """What a wildcard found, as words to highlight."""
    found = [re.sub(r'["*]', "", x) for p in wild_pieces(term.pattern) for x in wild_phrases(p, 12)[:12]]
    return list(dict.fromkeys(found))


def in_file(con, fid):
    """SQL that narrows a pages query to one file's rows: a quick rowid range when it's known."""
    row = con.execute("SELECT lo, hi FROM page_rows WHERE fileid=?", (fid,)).fetchone()
    return " AND rowid BETWEEN %d AND %d" % row if row else ""


def file_pages(con, fid):
    """[(page, text)] of one file, kept for the rest of this request: topic cards and comparisons
    read the same documents several times."""
    memo = request_store.setdefault("file_pages", {}) if has_request_context() else {}
    if fid not in memo:
        memo[fid] = con.execute("SELECT page, body FROM pages WHERE fileid = ?" + in_file(con, fid) + " ORDER BY page",
                                (fid,)).fetchall()
    return memo[fid]


BIG_TEXT = 100_000       # characters: above this, search snippets are made by quick_snippet


def quick_snippet(body, terms, width=110):
    """The place with the most different search words close together (the first such place), marked like
    snippet() does (char 2 / char 3)."""
    words = [w for t in terms for w in re.findall(r"[^\W_]+", str(t))]
    if not words:
        return body[:width * 2]
    any_of = r"(?<![^\W_])(" + "|".join(re.escape(w) for w in sorted(set(words), key=len, reverse=True)) + r")"
    for rx in (re.compile(any_of + r"(?=(?:s|es|ed|ing)?(?![^\W_]))", re.I), re.compile(any_of, re.I)):    # whole words if there are any
        hits = [(m.start(), m.end(), m.group(1).lower()) for m in itertools.islice(rx.finditer(body), 5000)]
        if hits:
            break
    if not hits:
        return body[:width * 2]
    best, most, wanted, j, near = hits[0], 0, len({w.lower() for w in words}), 0, collections.Counter()
    for i, hit in enumerate(hits):               # near: the words from this one on, up to a snippet's length away
        while j < len(hits) and hits[j][0] < hit[0] + width:
            near[hits[j][2]] += 1
            j += 1
        if len(near) > most:
            best, most = hit, len(near)
            if most == wanted:
                break
        near[hit[2]] -= 1
        if not near[hit[2]]:
            del near[hit[2]]
    start, end = max(0, best[0] - width), min(len(body), best[1] + width)
    piece = rx.sub(lambda x: "\x02" + x.group(0) + "\x03", body[start:end])
    return ("… " if start else "") + piece + (" …" if end < len(body) else "")


def bold(s):
    return html.escape(" ".join(s.split())).replace("\x02", "<b>").replace("\x03", "</b>")


class Words(str):
    """Typed words joined because together they're a synonym ('port channel'): they still match
    in any order, like separate words, as well as through their synonyms."""


def fts(t, partial=False, names=None):
    """t as an FTS5 query. partial: the last word may be the start of a longer one (sync -> synchronous),
    used only when nothing matches whole words; short words (under 3 letters) stay whole.
    names: the column with the file's name, where that isn't the one in docs."""
    if isinstance(t, AnyOf):
        return "(" + " OR ".join(fts(x, partial, names) for x in t.options) + ")"
    if isinstance(t, InName):
        return "%s : (%s)" % (names or t.columns, fts(t.term, partial))
    if isinstance(t, Wild):
        return wild_fts(t.pattern)
    if partial and not isinstance(t, Exact):
        words = [w for w in re.findall(r"[^\W_]+", t)]
        if words and (len(words[-1]) >= 3 or len(words) > 1):
            return '"%s"*' % " ".join(words)
    if isinstance(t, Words):
        return "(" + " AND ".join('"%s"' % w.replace('"', "") for w in t.split()) + ")"
    return '"%s"' % t.replace('"', "")


@functools.lru_cache(maxsize=100_000)          # comparisons ask for the same words over and over
def norm_word(w):
    """'VLANs' -> 'vlan', so a pin or a habit for one form works for the other."""
    w = w.lower()
    return w[:-1] if len(w) > 3 and w.endswith("s") and not w.endswith("ss") else w
