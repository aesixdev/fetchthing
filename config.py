"""Settings, all from environment variables, and which kinds of file fetchthing reads."""
import os
import shlex
import shutil


# Folders default to sitting next to this file, so `python app.py` works the same on
# Windows, macOS and Linux. The Docker image points them at /docs, /uploads and /data instead.
HERE = os.path.dirname(os.path.abspath(__file__))
DOCS_DIR = os.path.realpath(os.environ.get("DOCS_DIR", os.path.join(HERE, "docs")))
UPLOAD_DIR = os.path.realpath(os.environ.get("UPLOAD_DIR", os.path.join(HERE, "uploads")))
# Drop files here and they are sorted into the right class automatically (see "inbox" below).
INBOX_DIR = os.path.realpath(os.environ.get("INBOX_DIR", os.path.join(HERE, "inbox")))
INBOX_SETTLE = float(os.environ.get("INBOX_SETTLE", "5"))  # seconds a file must stay unchanged first
DB_PATH = os.environ.get("DB_PATH", os.path.join(HERE, "data", "index.db"))
PDFJS_DIR = os.environ.get("PDFJS_DIR", os.path.join(HERE, "pdfjs"))
PDFJS_VERSION = os.environ.get("PDFJS_VERSION", "4.10.38")
HOST = os.environ.get("HOST", "0.0.0.0")
REINDEX_MINUTES = float(os.environ.get("REINDEX_MINUTES", "60"))  # backup check interval
# Documents read at the same time while indexing (each in a process of its own, about 250 MB of memory).
# 0 reads them one at a time inside fetchthing itself.
INDEX_WORKERS = int(os.environ.get("INDEX_WORKERS") or min(4, os.cpu_count() or 1))
MAX_FILE_MB = float(os.environ.get("MAX_FILE_MB", "200"))
READER_MB = float(os.environ.get("READER_MB", "3072"))   # memory one reader may use for a file; 0: no limit
MAX_UPLOAD_MB = float(os.environ.get("MAX_UPLOAD_MB", "2048"))
USED_FOR = os.environ.get("USED_FOR", "homelab").lower()   # or education: wording and examples, until it's set in Manage
ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "")
PORT = int(os.environ.get("PORT", "8080"))
PAGE_SIZE = 10
SCHEMA_VERSION = 5  # bump when the index layout changes; forces a rebuild (tags are kept)
UPLOAD_PREFIX = "uploads"  # uploads show up in search under this folder name
SHARE_PREFIX = "shares"    # network shares show up in search under shares/<name>/
SHARES_DIR = "/data/shares"   # where full copies of shares used to be kept (removed once a share is listed)
SHARE_CACHE_DIR = os.environ.get("SHARE_CACHE_DIR", "/data/share-cache")   # share files fetched for viewing
SHARE_CACHE_MB = float(os.environ.get("SHARE_CACHE_MB", "2048"))           # ...kept up to this size, oldest dropped
SHARE_SYNC_MINUTES = float(os.environ.get("SHARE_SYNC_MINUTES", "30"))

TEXT_EXT = {
    ".txt", ".md", ".markdown", ".csv", ".tsv", ".log", ".json", ".xml", ".yaml", ".yml",
    ".ini", ".cfg", ".conf", ".rst", ".py", ".js", ".ts", ".java", ".c", ".h", ".cpp",
    ".cs", ".go", ".rb", ".php", ".sh", ".ps1", ".bat", ".sql", ".css",
    # settings and services
    ".toml", ".env", ".properties", ".tf", ".tfvars", ".hcl", ".nix", ".j2", ".tmpl", ".tpl", ".rules",
    ".service", ".timer", ".socket", ".mount", ".network", ".netdev", ".container",
    ".dockerfile", ".caddyfile", ".makefile",      # also files with just that name: see file_type()
    # more code
    ".bash", ".zsh", ".fish", ".psm1", ".jsx", ".tsx", ".vue", ".scss", ".lua", ".rs", ".kt", ".swift",
}
EBOOK_EXT = {".epub"}
HTML_EXT = {".html", ".htm"}
SHEET_EXT = {".xlsx", ".xls"}
ARCHIVE_EXT = {".zip"}
SUPPORTED = TEXT_EXT | HTML_EXT | SHEET_EXT | ARCHIVE_EXT | EBOOK_EXT | {".pdf", ".docx", ".doc", ".pptx", ".ppt"}
# Files known by their whole name -> the type they're read as
NAMED = {"dockerfile": ".dockerfile", "containerfile": ".dockerfile", "caddyfile": ".caddyfile",
         "makefile": ".makefile", "justfile": ".makefile", "vagrantfile": ".rb", "gemfile": ".rb",
         "hosts": ".conf", "fstab": ".conf", "crontab": ".conf", "exports": ".conf",
         "sshd_config": ".conf", "ssh_config": ".conf", "readme": ".txt"}


def is_env_file(name):
    """.env, .env.local, .env.example, stack.env"""
    name = name.lower()
    return name.startswith(".env.") or name.endswith(".env")


def file_type(path):
    """What kind of file it is, as an extension: 'a/Notes.PDF' -> '.pdf', 'web/Dockerfile' -> '.dockerfile',
    '.env.local' -> '.env'. '' when it has none."""
    name = path.replace("\\", "/").rsplit("/", 1)[-1].lower()
    if is_env_file(name):
        return ".env"
    if name in NAMED:
        return NAMED[name]
    if name.startswith(("dockerfile.", "caddyfile.")):       # Dockerfile.dev
        return "." + name.split(".", 1)[0]
    return os.path.splitext(name)[1]


def hidden_name(name):
    """Files that aren't documents: dot files (but not .env) and Office's lock files."""
    return name.startswith(("~$", ".")) and not is_env_file(name)


ZIP_MAX_FILES = int(os.environ.get("ZIP_MAX_FILES", "2000"))   # files listed from one zip
ZIP_READ_MB = float(os.environ.get("ZIP_READ_MB", "50"))       # files inside bigger than this: name only
ZIP_TEXT_MB = float(os.environ.get("ZIP_TEXT_MB", "100"))      # text read from one zip in all; the rest: names only
MAX_VIEW_ROWS = 2000  # rows per sheet shown in the viewer (all rows are searchable)

# Office files are shown as exact previews: LibreOffice turns a temporary COPY into a PDF,
# which is cached here and shown in the PDF viewer. The original is never opened in place.
OFFICE_EXT = {".docx", ".doc", ".pptx", ".ppt", ".xlsx", ".xls"}
DATA_DIR = os.path.dirname(os.path.abspath(DB_PATH))
PREVIEW_DIR = os.environ.get("PREVIEW_DIR", os.path.join(DATA_DIR, "previews"))
PREVIEW_TIMEOUT = float(os.environ.get("PREVIEW_TIMEOUT", "600"))
def find_soffice():
    """LibreOffice on the PATH, or in its usual install folder on Windows / macOS."""
    found = shutil.which("soffice") or shutil.which("libreoffice")
    if found:
        return found
    candidates = [
        os.path.join(os.environ.get("ProgramFiles", r"C:\Program Files"), "LibreOffice", "program", "soffice.exe"),
        os.path.join(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"), "LibreOffice", "program", "soffice.exe"),
        "/Applications/LibreOffice.app/Contents/MacOS/soffice",
        os.path.expanduser("~/Applications/LibreOffice.app/Contents/MacOS/soffice"),
    ]
    return next((c for c in candidates if os.path.isfile(c)), None)


if os.environ.get("SOFFICE"):
    SOFFICE = shlex.split(os.environ["SOFFICE"], posix=os.name == "posix")
else:
    _found = find_soffice()
    SOFFICE = [_found] if _found else None


def find_tesseract():
    """Tesseract OCR on the PATH, or in its usual install folder on Windows / macOS."""
    found = shutil.which("tesseract")
    if found:
        return found
    candidates = [
        os.path.join(os.environ.get("ProgramFiles", r"C:\Program Files"), "Tesseract-OCR", "tesseract.exe"),
        os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs", "Tesseract-OCR", "tesseract.exe"),
        "/opt/homebrew/bin/tesseract", "/usr/local/bin/tesseract",
    ]
    return next((c for c in candidates if c and os.path.isfile(c)), None)


# OCR reads the text in scanned PDF pages, so they can be searched too.
if os.environ.get("TESSERACT"):
    TESSERACT = shlex.split(os.environ["TESSERACT"], posix=os.name == "posix")
else:
    _found = find_tesseract()
    TESSERACT = [_found] if _found else None
OCR_LANG = os.environ.get("OCR_LANG", "eng")          # e.g. "eng+deu" (needs those language packs)
OCR_MAX_PAGES = int(os.environ.get("OCR_MAX_PAGES", "300"))
OCR_DPI = 200
# Photos of pages (Scan notes, and photos given to Upload or the inbox) are usually handwriting,
# which OCR mostly can't read: by default they're found by name, folder and tags instead.
SCAN_OCR = os.environ.get("SCAN_OCR", "0") == "1"
