"""The inbox: sorts new files into the right class by itself."""
import collections
import os
import re
import shutil
import time
import zipfile

import scan
from config import (INBOX_DIR, INBOX_SETTLE, MAX_UPLOAD_MB, OCR_LANG, SCAN_OCR, SUPPORTED, TESSERACT,
                    UPLOAD_DIR, UPLOAD_PREFIX, file_type)
from state import changes, db, inbox_status, inbox_tags, log, status
from reading import extract, file_hash
from library import UNSORTED, add_tags, clean_name, clean_parts, inside, split_class, still_there, unique
from words import fts


SET_ASIDE = "Not searchable"
PHOTOS_USED = "Photos used"  # photos already turned into PDFs, kept inside the inbox in case you want them
PARTIAL_EXT = {".crdownload", ".part", ".partial", ".download", ".tmp", ".opdownload"}
FAMILY = {".ppt": "slides", ".pptx": "slides", ".doc": "doc", ".docx": "doc", ".pdf": "doc",
          ".xls": "sheet", ".xlsx": "sheet", ".csv": "sheet"}
# Course sites may name module downloads like "Week 5 - Firewalls Download Dec 12, 2026 1046 AM.zip":
# the folder is named without the " Download <date>" part.
DOWNLOAD_SUFFIX = re.compile(r"\s+Download\s+[A-Z][a-z]{2,8}\.?\s+\d{1,2},?\s+\d{4}\b.*$")
KEYWORD_RE = re.compile(r"[a-z][a-z0-9]{2,}")
STOPWORDS = set("""
    the and for with that this from are was were you your can will not but all any have has had its
    into than then them they their there these those which what when where who whom how why our out
    use used using also may each more most other such only over some very one two three about after
    before between both does did doing done few here just like make made many much must need off once
    own same should since still under until upon via while would yes yet within without per etc let
    get got see now new way well able been being his her him she he it is be to of in on at by an or
    copy download http https www com org edu html pdf docx pptx doc ppt xlsx
""".split())

inbox_state = {}        # top-level inbox entry -> (signature, first seen unchanged at, or "failed")
recent_hashes = {}      # contents filed in the last few minutes -> where, until the indexer catches up


def keywords(names, text, n=40):
    """The words that best describe a document: its most frequent words, with filename words counting extra."""
    counts = collections.Counter(w for w in KEYWORD_RE.findall((text or "")[:300000].lower()) if w not in STOPWORDS)
    for name in names:
        for w in KEYWORD_RE.findall(os.path.splitext(name)[0].lower()):
            if w not in STOPWORDS:
                counts[w] += 25
    return [w for w, _ in counts.most_common(n)]


def guess_home(names, text, ext=None, exclude=()):
    """Which class (and subfolder) a document belongs in, judged by the indexed documents most
    like it. -> (class, subfolder, reason); class is '' when it can't tell."""
    terms = keywords(names, text)
    if not terms:
        return "", "", "no words to go on"
    con = db()
    try:
        rows = con.execute(
            "SELECT f.path, bm25(docs, 10.0, 1.0, 0.0, 0.0) FROM docs JOIN files f ON f.id = docs.rowid "
            "WHERE docs MATCH ? ORDER BY 2 LIMIT 60",
            ["{title body}: (" + " OR ".join(fts(t) for t in terms) + ")"]).fetchall()
    finally:
        con.close()
    votes, subs, used = collections.Counter(), collections.defaultdict(collections.Counter), 0
    for path, rank in rows:
        cls, inner = split_class(path)
        if path in exclude or cls in ("", UPLOAD_PREFIX, UNSORTED):
            continue
        used += 1
        if used > 25:
            break
        weight = -rank
        votes[cls] += weight
        same_kind = ext and FAMILY.get(file_type(path), "x") == FAMILY.get(ext, "y")
        subs[cls][inner[0] if inner else ""] += weight * (3 if same_kind else 1)
    total = sum(votes.values())
    # Files in one folder tend to be named alike ("Network Security v1.0 - Module 14",
    # "CISS431 Week 10 ..."), so how close the name is to each class's files counts as much as the text.
    name_votes, name_subs = collections.Counter(), collections.defaultdict(collections.Counter)
    con = db()
    try:
        indexed = [p for (p,) in con.execute("SELECT path FROM files") if p not in exclude]
    finally:
        con.close()
    wanted = [name_tokens(n) for n in names]
    best_per_name = [collections.Counter() for _ in names]
    for path in indexed:
        cls, inner = split_class(path)
        if cls in ("", UPLOAD_PREFIX, UNSORTED):
            continue
        have = name_tokens(path.rsplit("/", 1)[-1])
        for i, want in enumerate(wanted):
            if want and have:
                sim = len(want & have) / len(want | have)
                best_per_name[i][cls] = max(best_per_name[i][cls], sim)
                if ext and sim:
                    same_kind = FAMILY.get(file_type(path), "x") == FAMILY.get(ext, "y")
                    sub = inner[0] if inner else ""
                    name_subs[cls][sub] = max(name_subs[cls][sub], sim * (1 if same_kind else 0.5))
    for counter in best_per_name:
        for cls, sim in counter.items():
            name_votes[cls] += sim / len(names)
    scores = collections.Counter({c: v / total for c, v in votes.items()} if total > 0 else {})
    for cls, sim in name_votes.items():
        scores[cls] += sim
    if not scores or sum(scores.values()) <= 0:
        return "", "", "nothing similar is indexed yet"
    total = sum(scores.values())
    ranked = scores.most_common()
    best, score = ranked[0]
    share = score / total
    if share < INBOX_CONFIDENCE:
        return "", "", "not sure: %s (%d%%) or %s (%d%%)" % (best, share * 100, ranked[1][0], ranked[1][1] / total * 100)
    sub_total = sum(subs[best].values()) or 1
    sub_scores = collections.Counter({s: v / sub_total for s, v in subs[best].items()})
    for s, sim in name_subs[best].items():
        sub_scores[s] += sim
    sub = sub_scores.most_common(1)[0][0] if sub_scores and ext else ""  # a group keeps its own folder
    return best, sub, "most like %s (%d%% sure)" % (best + ("/" + sub if sub else ""), share * 100)


# Words in names that say nothing about the class: phone camera names (IMG_1234, PXL_...),
# and the names given to scans. Left out so every scan isn't pulled to wherever the first one went.
GENERIC_NAME_WORDS = {"copy", "download", "img", "pxl", "dsc", "dscn", "image", "photo", "photos", "scan",
                      "scanned", "scans", "note", "notes", "screenshot", "untitled", "document", "page"}


def name_tokens(name):
    """'CISS431_Week10_Monitoring.pptx' -> {'ciss', '431', 'week', 'monitoring'}.
    Short numbers (chapter 3, week 10) are left out: they differ between files of one folder;
    so are dates and camera timestamps (2026, 20261212)."""
    stem = os.path.splitext(name)[0].lower()
    return {t for t in re.findall(r"[a-z]+|\d+", stem)
            if (3 <= len(t) <= 5 and not re.match(r"(19|20)\d\d$", t) if t.isdigit()
                else len(t) >= 2 and t not in GENERIC_NAME_WORDS)}


INBOX_CONFIDENCE = float(os.environ.get("INBOX_CONFIDENCE", "0.4"))


def record(source, dest, note):
    con = db()
    try:
        with con:
            con.execute("INSERT INTO filed(at, source, dest, note) VALUES(?,?,?,?)",
                        (time.strftime("%Y-%m-%d %H:%M"), source, dest, note))
    finally:
        con.close()
    log.info("inbox: %s -> %s (%s)", source, dest or "-", note)


def already_have(digest):
    """Indexed (or just filed) path with exactly these contents, or None."""
    now = time.time()
    for h in [h for h, (_, t) in recent_hashes.items() if now - t > 600]:
        del recent_hashes[h]
    if digest in recent_hashes and still_there(recent_hashes[digest][0]):
        return recent_hashes[digest][0]
    con = db()
    try:
        rows = con.execute("SELECT path FROM files WHERE hash=? ORDER BY length(path)", (digest,)).fetchall()
    finally:
        con.close()
    # the index can lag a moment behind a deletion: only count copies that are really there
    return next((p for (p,) in rows if still_there(p)), None)


def text_for_sorting(full, ext):
    """Text to judge a document by. Skips OCR so a scanned PDF doesn't hold up the inbox
    (it is still OCR'd for search once filed)."""
    try:
        return "\n".join(t for _, t in extract(full, ext))
    except Exception:
        return ""


def as_indexed(full):
    return UPLOAD_PREFIX + "/" + os.path.relpath(full, UPLOAD_DIR).replace(os.sep, "/")


def set_aside(full, name, why):
    dest = unique(os.path.join(INBOX_DIR, SET_ASIDE, name))
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    shutil.move(full, dest)
    record(name, "", why + "; moved to inbox/" + SET_ASIDE)


def keep_photos(photos, *where):
    """Move photos that were made into a PDF to inbox/Photos used/<where>/, never overwriting."""
    keep = inside(INBOX_DIR, PHOTOS_USED, *[p for w in where for p in clean_parts(w)])
    os.makedirs(keep, exist_ok=True)
    for p in photos:
        shutil.move(p, unique(os.path.join(keep, os.path.basename(p))))


def photos_into_pdfs(folder, title, keep_as=None):
    """Each folder (and sub-folder) holding photos gets one PDF of them, named after the folder
    (the top one is named title), pages in filename order. The photos go to inbox/Photos used/
    <keep_as, or title>/. Returns the PDFs made."""
    made = []
    for root, dirs, files in os.walk(folder):
        dirs[:] = [d for d in dirs if not d.startswith(".") and d != "__MACOSX"]
        photos = sorted((f for f in files if file_type(f) in scan.PHOTO_EXT
                         and not f.startswith(".")), key=scan.natural_key)
        if not photos:
            continue
        name = title if root == folder else os.path.basename(root)
        dest = unique(os.path.join(root, (clean_name(name) or "Scanned notes") + ".pdf"))
        scan.photos_to_pdf([os.path.join(root, f) for f in photos], dest, name, TESSERACT if SCAN_OCR else None, OCR_LANG)
        keep_photos([os.path.join(root, f) for f in photos], title if keep_as is None else keep_as,
                    os.path.relpath(root, folder))
        log.info("made %s from %d photo%s", os.path.basename(dest), len(photos), "" if len(photos) == 1 else "s")
        made.append(dest)
    return made


def file_one(full, name, tags):
    """Sort a single document into uploads/<class>/<subfolder>."""
    ext = file_type(name)
    if ext in scan.PHOTO_EXT:  # a photo of a page: make it a searchable PDF, then sort that
        work = os.path.join(INBOX_DIR, ".work-%d" % time.time_ns())
        try:
            os.makedirs(work)
            title = os.path.splitext(name)[0]
            shutil.move(full, os.path.join(work, name))
            pdf, = photos_into_pdfs(work, title, keep_as="")
            return file_one(pdf, os.path.basename(pdf), tags)
        finally:
            if os.path.exists(os.path.join(work, name)):  # it failed: put the photo back
                shutil.move(os.path.join(work, name), full)
            shutil.rmtree(work, ignore_errors=True)
    if ext not in SUPPORTED:
        set_aside(full, name, "not a type fetchthing can search")
        return False
    digest = file_hash(full)
    twin = already_have(digest)
    if twin:
        os.remove(full)
        record(name, twin, "already had an identical copy, so it wasn't added again")
        return False
    cls, sub, why = guess_home([name], text_for_sorting(full, ext), ext)
    dest = unique(inside(UPLOAD_DIR, *clean_parts(cls or UNSORTED), *clean_parts(sub), clean_name(name) or "file" + ext))
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    shutil.move(full, dest)
    recent_hashes[digest] = (as_indexed(dest), time.time())
    add_tags(as_indexed(dest), tags)
    record(name, as_indexed(dest), why)
    return True


def file_group(docs, group, source, tags):
    """Sort a folder's or zip's documents together, into uploads/<class>/<group>/...
    docs = [(path parts inside the group, full path)]. Returns how many were filed."""
    keep, names, texts, dupes, here = [], [], [], 0, set()
    for parts, full in docs:
        digest = file_hash(full)
        if digest in here or already_have(digest):  # identical files inside the group count once
            dupes += 1
            continue
        here.add(digest)
        keep.append((parts, full, digest))
        names.append(parts[-1])
        texts.append(text_for_sorting(full, file_type(parts[-1]))[:50000])
    if not keep:
        record(source, "", "nothing new: all %d document%s already indexed" % (dupes, "" if dupes == 1 else "s"))
        return 0
    cls, _, why = guess_home(names, "\n".join(texts))
    base = clean_parts(cls or UNSORTED) + (clean_parts(group) or ["Inbox " + time.strftime("%Y-%m-%d")])
    for parts, full, digest in keep:  # merges into an existing folder of the same name; files never overwrite
        dest = unique(inside(UPLOAD_DIR, *base, *parts))
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        shutil.move(full, dest)
        recent_hashes[digest] = (as_indexed(dest), time.time())
    target = UPLOAD_PREFIX + "/" + "/".join(base)
    add_tags(target + "/", tags)
    note = "%d document%s, %s" % (len(keep), "" if len(keep) == 1 else "s", why)
    if dupes:
        note += "; %d already indexed, skipped" % dupes
    record(source, target, note)
    return len(keep)


def group_docs(folder):
    """[(parts relative to folder, full path)] for the searchable files in a folder."""
    out = []
    for root, dirs, files in os.walk(folder):
        dirs[:] = [d for d in dirs if not d.startswith(".") and d != "__MACOSX"]
        for f in files:
            if file_type(f) in SUPPORTED and not f.startswith(("~$", ".")):
                full = os.path.join(root, f)
                out.append((clean_parts(os.path.relpath(full, folder)), full))
    return [(p, f) for p, f in out if p]


def file_zip(full, name, tags):
    work = os.path.join(INBOX_DIR, ".work-%d" % time.time_ns())
    try:
        with zipfile.ZipFile(full) as z:
            members = [m for m in z.infolist() if not m.is_dir()]
            if sum(m.file_size for m in members) > MAX_UPLOAD_MB * 1024 * 1024:
                raise ValueError("it unpacks to more than MAX_UPLOAD_MB (%g MB)" % MAX_UPLOAD_MB)
            paths = [clean_parts(m.filename) for m in members]
            # a zip holding one folder: use what's inside it
            tops = {p[0] for p in paths if p and p[0] != "__MACOSX"}
            strip = 1 if len(tops) == 1 and all(len(p) > 1 for p in paths if p and p[0] != "__MACOSX") else 0
            skipped = 0
            for m, parts in zip(members, paths):
                if not parts or parts[0] == "__MACOSX":
                    continue
                ext = file_type(parts[-1])
                if ext not in SUPPORTED and ext not in scan.PHOTO_EXT:
                    skipped += 1
                    continue
                dest = unique(inside(work, *parts[strip:]))
                os.makedirs(os.path.dirname(dest), exist_ok=True)
                with z.open(m) as src, open(dest, "wb") as out:
                    shutil.copyfileobj(src, out)
                t = time.mktime(m.date_time + (0, 0, -1))  # keep each file's original date
                os.utime(dest, (t, t))
        group = DOWNLOAD_SUFFIX.sub("", os.path.splitext(name)[0]).strip()
        if os.path.isdir(work):
            photos_into_pdfs(work, group)
        n = file_group(group_docs(work), group, name, tags) if os.path.isdir(work) else 0
        if skipped:  # keep the zip: it has files that weren't taken in
            set_aside(full, name, "%d file%s in it can't be searched" % (skipped, "" if skipped == 1 else "s"))
        else:
            os.remove(full)
        return n > 0
    finally:
        shutil.rmtree(work, ignore_errors=True)


def file_folder(full, name, tags):
    made = photos_into_pdfs(full, name)
    docs = group_docs(full)
    if len(docs) == 1 and docs[0][1] in made and len(docs[0][0]) == 1:
        # just a folder of photos: file the one PDF made of them like a single document
        n = 1 if file_one(docs[0][1], docs[0][0][0], tags) else 0
    else:
        n = file_group(docs, name, name + "/", tags)
    for root, dirs, files in os.walk(full, topdown=False):  # tidy up emptied folders
        if not os.listdir(root):
            os.rmdir(root)
    if os.path.exists(full):  # whatever is left can't be searched; keep it
        set_aside(full, name, "files left in it can't be searched")
    return n > 0


def entry_signature(full):
    """What an inbox entry looks like right now, and whether a download is still running in it."""
    if not os.path.isdir(full):
        st = os.stat(full)
        return (st.st_size, st.st_mtime), st.st_size == 0
    sig, busy = [], False
    for root, _, files in os.walk(full):
        for f in files:
            p = os.path.join(root, f)
            st = os.stat(p)
            sig.append((p, st.st_size, st.st_mtime))
            busy = busy or file_type(f) in PARTIAL_EXT
    return tuple(sorted(sig)), busy


def inbox_pass():
    names = [n for n in os.listdir(INBOX_DIR) if not n.startswith((".", "~$")) and n not in (SET_ASIDE, PHOTOS_USED)]
    for gone in set(inbox_state) - set(names):
        del inbox_state[gone]
    downloading = {os.path.splitext(n)[0] for n in names if file_type(n) in PARTIAL_EXT}
    waiting, filed = 0, False
    for name in sorted(names, key=str.lower):
        full = os.path.join(INBOX_DIR, name)
        if file_type(name) in PARTIAL_EXT or name in downloading:
            waiting += 1  # a browser is still downloading it (Firefox also makes an empty placeholder)
            continue
        try:
            sig, busy = entry_signature(full)
        except OSError:
            continue
        prev = inbox_state.get(name)
        if prev and prev[0] == sig and prev[1] == "failed":
            continue  # tried and failed; try again once it changes
        if busy or not prev or prev[0] != sig or time.time() - prev[1] < INBOX_SETTLE:
            if not prev or prev[0] != sig:
                inbox_state[name] = (sig, time.time())
            waiting += 1
            continue
        inbox_status["working"] = name
        tags = inbox_tags.pop(name, [])
        try:
            if os.path.isdir(full):
                filed |= file_folder(full, name, tags)
            elif name.lower().endswith(".zip"):
                filed |= file_zip(full, name, tags)
            else:
                filed |= file_one(full, name, tags)
            inbox_state.pop(name, None)
        except Exception as e:
            inbox_state[name] = (sig, "failed")
            log.exception("inbox: could not sort %s", name)
            record(name, "", "failed: %s (left in the inbox)" % (str(e) or type(e).__name__))
        finally:
            inbox_status["working"] = ""
    inbox_status["waiting"] = waiting
    if filed:
        changes.set()


def inbox_loop():
    while not status["last_run"]:  # sort against a finished index, not a half-built one
        time.sleep(2)
    inbox_status["on"] = True
    log.info("inbox: sorting anything dropped into %s", INBOX_DIR)
    while True:
        try:
            inbox_pass()
        except Exception:
            log.exception("inbox pass failed")
        time.sleep(2)
