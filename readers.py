"""Reads documents for the indexer in separate processes, several at once.

Reading a PDF is pure calculation, and Python only runs one thread of that at a time. In processes
of their own, documents are read side by side and the web pages stay quick meanwhile. The readers
run at low priority. A document that crashes its reader is reported, and the rest carry on.
"""
import multiprocessing
import os
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool

import hide_secrets
from config import INDEX_WORKERS, READER_MB, TESSERACT
from reading import UNKNOWN_CHARS, extract, file_hash, find_acronyms, text_len, unknown_letters

EMPTY_PAGES_MIN = 3        # this many pages without text (and a tenth of the document) is worth a mention


def partly_read(ext, parts):
    """Why some of a document's text is missing, or None."""
    if ext != ".pdf":
        return None
    why = []
    unknown = sum(1 for _, t in parts if unknown_letters(t))
    if unknown:
        why.append("%d of %d pages have text in a font that doesn't say which letters it shows" % (unknown, len(parts)))
    empty = sum(1 for _, t in parts if text_len(t) < 15)
    if not TESSERACT and empty >= EMPTY_PAGES_MIN and empty * 10 >= len(parts):
        why.append("%d of %d pages have no text (scanned, or only pictures)" % (empty, len(parts)))
    return "; ".join(why) or None


def read_document(full, ext, key, rel, hide):
    """Everything the index needs from one file. Never raises: what went wrong is in "problem"."""
    problem, partial, parts, digest = None, None, [], None
    try:
        digest = file_hash(full)
        parts = extract(full, ext, key, rel)
        if text_len("".join(t for _, t in parts)) < 15 and ext in (".pdf", ".docx", ".doc", ".pptx", ".ppt"):
            if ext == ".pdf" and not TESSERACT:
                problem = ("no text found: it looks scanned. Install Tesseract to read scanned pages "
                           "(it's in the Docker image)")
            else:
                problem = "no text found (text inside pictures can't be searched)"
        else:
            partial = partly_read(ext, parts)
    except MemoryError:
        parts, problem = [], "could not read: it needs more memory than a reader may use (READER_MB, %g MB)" % READER_MB
    except Exception as e:  # unreadable/encrypted files still get listed by name
        problem = "could not read: %s" % (str(e) or type(e).__name__)
    parts = [(n, UNKNOWN_CHARS.sub(" ", t)) for n, t in parts]
    if hide:
        parts = [(n, hide_secrets.hide(t, ext)) for n, t in parts]
    text = "\n".join(t for _, t in parts)
    return {"problem": problem, "partial": partial, "parts": parts, "digest": digest, "text": text,
            "acronyms": find_acronyms(text)}


def read_pictures(full, ext):
    """The pictures in one file, saved -> ([(page, alt, title, body, (hash, width, height, kind))], how many
    pages have pictures, problem or None)."""
    from pictures import file_images, save_image       # (pictures.py imports this file)
    kept, pages, problem = [], set(), None
    try:
        for f in file_images(full, ext):               # one at a time: together they may not fit in memory
            pages.add(f["page"])
            saved = save_image(f["blob"])
            if saved:
                kept.append((f["page"], f["alt"], f["title"], f["body"], saved))
    except MemoryError:
        problem = "it needs more memory than a reader may use (READER_MB, %g MB)" % READER_MB
    except Exception as e:
        problem = str(e) or type(e).__name__
    return kept, len(pages), problem


def crashed():
    return {"problem": "could not read: the reader crashed on this file", "partial": None, "parts": [],
            "digest": None, "text": "", "acronyms": []}


def settle_in():
    """Runs once in each reader process: give way to everything else on this computer."""
    try:
        if os.name == "nt":
            import ctypes
            kernel = ctypes.windll.kernel32
            kernel.GetCurrentProcess.restype = ctypes.c_void_p
            kernel.SetPriorityClass(ctypes.c_void_p(kernel.GetCurrentProcess()), 0x4000)   # below normal
        else:
            os.nice(10)
    except (OSError, AttributeError):
        pass
    try:                         # short of memory, the system stops a reader, not fetchthing itself
        with open("/proc/self/oom_score_adj", "w") as f:
            f.write("1000")
    except OSError:
        pass
    if READER_MB > 0:
        try:
            import resource
            resource.setrlimit(resource.RLIMIT_DATA, (int(READER_MB * 1024 * 1024),) * 2)
        except (ImportError, ValueError, OSError):
            pass
    if INDEX_WORKERS > 1:        # Tesseract would start several threads in each reader
        os.environ.setdefault("OMP_THREAD_LIMIT", "1")


class Readers:
    """A few reader processes, started when the first document is handed over."""
    def __init__(self, count):
        self.count = count
        self.pool = None

    def submit(self, *job):
        if self.pool is None:
            self.pool = ProcessPoolExecutor(self.count, mp_context=multiprocessing.get_context("spawn"),
                                            initializer=settle_in)
        try:
            return self.pool.submit(read_document, *job)
        except BrokenProcessPool:
            self.close()
            return self.submit(*job)

    def alone(self, *job):
        """Read one document with nothing beside it, to tell which one crashes the readers."""
        self.close()
        try:
            return self.submit(*job).result()
        except BrokenProcessPool:
            self.close()
            return crashed()

    def pictures(self, full, ext):
        """The same for the pictures in one document."""
        try:
            if self.pool is None:
                self.pool = ProcessPoolExecutor(1, mp_context=multiprocessing.get_context("spawn"), initializer=settle_in)
            return self.pool.submit(read_pictures, full, ext).result()
        except BrokenProcessPool:
            self.close()
            return [], 0, "the reader crashed on this file"

    def close(self):
        if self.pool is not None:
            self.pool.shutdown(wait=True, cancel_futures=True)
            self.pool = None
