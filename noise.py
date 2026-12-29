"""What fetchthing leaves out of search, or ranks lower, so your own files come first.

Never indexed (code you didn't write, installed with a tool):
  folders named node_modules, __pycache__, site-packages, dist-packages, bower_components,
  and any folder holding a pyvenv.cfg (a Python virtual environment, whatever it's called);
  lock files (package-lock.json, yarn.lock, go.sum...) and minified .min.js / .min.css files.

Ranked lower (still found, shown after your own files):
  logs (*.log, anything in a log/ or logs/ folder), build output (build/, dist/, out/, target/)
  and backups (a folder with "backup" in its name, *.bak, *.orig, *.old).

.fetchignore: a text file in any folder (on a network share too) that lists more to leave out,
one pattern per line, like a simple .gitignore:
    *.csv            any file or folder with that name, anywhere below
    raw-dumps/       a trailing / means folders only
    exports/2019/*   with a / inside: a path from the .fetchignore's own folder
    # a comment
"""
import fnmatch
import os
import re

SKIP_DIRS = {"node_modules", "__pycache__", "site-packages", "dist-packages", "bower_components"}
VENV_MARK = "pyvenv.cfg"
IGNORE_FILE = ".fetchignore"
_LOCK = re.compile(r"(^|/)(package-lock\.json|npm-shrinkwrap\.json|yarn\.lock|pnpm-lock\.yaml|go\.sum|"
                   r"Cargo\.lock|poetry\.lock|Pipfile\.lock|composer\.lock|Gemfile\.lock)$|\.min\.(js|css)$", re.I)
_LOW = re.compile(r"(\.log$|(^|/)logs?/|(^|/)(build|dist|out|target)/|(^|/)[^/]*backup[^/]*/|\.(bak|orig|old)$)", re.I)
LOW_WEIGHT = 0.35        # multiplies the match score: lower files need a much better match to come first


def skip_dir(name):
    return name in SKIP_DIRS


def skip_file(rel):
    return bool(_LOCK.search(rel))


def ranked_low(rel):
    return bool(_LOW.search(rel))


def weight(rel):
    return LOW_WEIGHT if ranked_low(rel) else 1.0


def parse_ignore(text):
    """.fetchignore text -> [(pattern, folders_only, anchored)]"""
    rules = []
    for line in text.splitlines():
        p = line.strip()
        if not p or p.startswith("#"):
            continue
        folders_only = p.endswith("/")
        p = p.rstrip("/")
        anchored = "/" in p
        if p:
            rules.append((p.lstrip("/"), folders_only, anchored))
    return rules


def ignored(rules, rel, is_dir):
    """rel: path from the .fetchignore's folder to a file or folder below it."""
    name = rel.rsplit("/", 1)[-1]
    for pattern, folders_only, anchored in rules:
        if folders_only and not is_dir:
            continue
        if fnmatch.fnmatch(rel if anchored else name, pattern):
            return True
    return False


class Ignores:
    """.fetchignore rules found while walking a tree: folder (relative to the top) -> rules."""

    def __init__(self):
        self.rules = {}

    def add(self, folder, text):
        rules = parse_ignore(text)
        if rules:
            self.rules[folder] = rules

    def hit(self, rel, is_dir):
        for folder, rules in self.rules.items():
            if folder == "" or rel.startswith(folder + "/"):
                if ignored(rules, rel[len(folder) + 1:] if folder else rel, is_dir):
                    return True
        return False


def read_small(path, limit=65536):
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read(limit)
    except OSError:
        return ""
