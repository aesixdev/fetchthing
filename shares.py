"""Network shares (SMB / Windows file sharing) for fetchthing.

Sign in to a share from Manage -> Network shares. fetchthing does NOT copy the share: each check
lists its searchable files (name, size, date) and the indexer downloads only new or changed ones
to a temporary file, keeps their text and deletes the file. So a share far bigger than this
computer works. Opening a file fetches it on demand into a small cache (oldest dropped first).

If the share is switched off, the last complete list is kept, so search and snippets keep working
and nothing is forgotten. A file leaves search only after a complete listing of a reachable share
no longer has it. An interrupted or failed check changes nothing.

Names ending in .local (e.g. basorinas.local) are looked up with a one-shot mDNS query, since
containers usually can't resolve them.
"""
import noise
from config import file_type, hidden_name
import logging
import os
import random
import re
import shutil
import socket
import struct
import threading
import time

log = logging.getLogger("fetchthing.shares")
logging.getLogger("smbprotocol").setLevel(logging.WARNING)   # never log protocol details
logging.getLogger("spnego").setLevel(logging.WARNING)

try:
    import smbclient
    from smbprotocol.exceptions import SMBException
except ImportError:          # the feature shows a note in Manage instead
    smbclient = None
    SMBException = Exception


_login_lock = threading.Lock()
_logins = {}                  # server ip -> username it is signed in as (smbclient keeps one session pool)


class ShareError(Exception):
    """A problem to show the user as-is (bad address, wrong password, offline...)."""


class ShareOffline(ShareError):
    """The server can't be reached or won't let us in, so its other files can't be read now either."""


# ---------------------------------------------------------------- addresses
def parse_url(url):
    """'smb://host/share/sub/dir' or '\\\\host\\share\\sub' -> (host, share, 'sub/dir')."""
    u = (url or "").strip()
    u = re.sub(r"^smb:", "", u, flags=re.I).replace("\\", "/").strip("/")
    parts = [p for p in u.split("/") if p]
    if len(parts) < 2:
        raise ShareError("Use an address like smb://server/share or smb://server/share/folder.")
    host, share, sub = parts[0], parts[1], "/".join(parts[2:])
    if "@" in host:
        raise ShareError("Put the username in the Username box, not in the address.")
    if any(p in (".", "..") for p in parts):
        raise ShareError("The address can't contain . or .. folders.")
    return host, share, sub


def default_name(url):
    """A short folder name for a share: smb://basorinas.local/public/NAS -> basorinas-nas."""
    try:
        host, share, sub = parse_url(url)
    except ShareError:
        return ""
    last = sub.split("/")[-1] if sub else share
    return slug(host.split(".")[0] + "-" + last)


def slug(text):
    return re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")[:40]


def mdns_resolve(name, timeout=2.0):
    """IPv4 address of a .local name via one multicast DNS query (RFC 6762), or None."""
    qid = random.randint(0, 0xFFFF)
    qname = b"".join(bytes([len(p)]) + p.encode() for p in name.rstrip(".").split(".")) + b"\0"
    # header, then the question: type A, class IN with the "unicast response" bit
    packet = struct.pack(">HHHHHH", qid, 0, 1, 0, 0, 0) + qname + struct.pack(">HH", 1, 0x8001)
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.settimeout(timeout)
        s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 255)
        s.sendto(packet, ("224.0.0.251", 5353))
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                data, _ = s.recvfrom(4096)
            except socket.timeout:
                break
            ip = _mdns_answer(data, name)
            if ip:
                return ip
    except OSError:
        return None
    finally:
        s.close()
    return None


def _read_name(data, i):
    labels, jumped, end = [], False, None
    while True:
        n = data[i]
        if n == 0:
            i += 1
            break
        if n & 0xC0 == 0xC0:                      # compression pointer
            if not jumped:
                end = i + 2
            i, jumped = ((n & 0x3F) << 8) | data[i + 1], True
            continue
        labels.append(data[i + 1:i + 1 + n].decode("utf-8", "replace"))
        i += 1 + n
    return ".".join(labels), (end if jumped else i)


def _mdns_answer(data, name):
    try:
        qd, an, ns, ar = struct.unpack(">HHHH", data[4:12])
        i = 12
        for _ in range(qd):
            _, i = _read_name(data, i)
            i += 4
        for _ in range(an + ns + ar):
            rname, i = _read_name(data, i)
            rtype, _, _, rlen = struct.unpack(">HHIH", data[i:i + 10])
            i += 10
            if rtype == 1 and rlen == 4 and rname.lower() == name.lower().rstrip("."):
                return socket.inet_ntoa(data[i:i + 4])
            i += rlen
    except (IndexError, struct.error):
        return None
    return None


def resolve(host):
    if host.lower().endswith(".local"):
        ip = mdns_resolve(host)
        if ip:
            return ip
    try:
        return socket.gethostbyname(host)
    except OSError:
        raise ShareOffline("Can't find %s on the network. Check the name, or use its IP address." % host)


# ---------------------------------------------------------------- talking to the share
SKIP_DIRS = {"#recycle", "@eaDir", "$RECYCLE.BIN", "System Volume Information", "#snapshot", ".snapshot"}


def _unc(ip, share, sub=""):
    return "\\\\%s\\%s%s" % (ip, share, ("\\" + sub.replace("/", "\\")) if sub else "")


def _connect(url, username, password):
    """Sign in (or reuse the sign-in) and return (ip, share, folder)."""
    if smbclient is None:
        raise ShareError("The SMB library isn't installed in this fetchthing image (smbprotocol).")
    host, share, sub = parse_url(url)
    ip = resolve(host)
    try:
        socket.create_connection((ip, 445), timeout=5).close()
    except OSError:
        raise ShareOffline("%s (%s) isn't answering on the file-sharing port (445). Is it switched on?" % (host, ip))
    with _login_lock:
        try:
            if _logins.get(ip) != (username or ""):
                forget_server(ip)
            smbclient.register_session(ip, username=username or None, password=password or None,
                                       connection_timeout=15)
            _logins[ip] = username or ""
        except Exception as e:                   # SMBException, spnego auth errors...
            forget_server(ip)
            raise ShareOffline(_friendly(e))
    return ip, share, sub


def forget_server(ip):
    """Drop any session to this server, e.g. after its saved password changed."""
    _logins.pop(ip, None)
    if smbclient is None:
        return
    try:
        smbclient.delete_session(ip)
    except Exception:
        pass


def forget(url):
    try:
        forget_server(resolve(parse_url(url)[0]))
    except ShareError:
        pass


def _friendly(e):
    text = str(e)
    if re.search(r"LOGON_FAILURE|STATUS_LOGON|authenticat|password", text, re.I):
        return "The share refused that username or password."
    if re.search(r"ACCESS_DENIED", text, re.I):
        return "That account isn't allowed into this share or folder."
    if re.search(r"BAD_NETWORK_NAME", text, re.I):
        return "There's no share by that name on this server."
    if re.search(r"OBJECT_(NAME|PATH)_NOT_FOUND", text, re.I):
        return "That file or folder doesn't exist on the share."
    return "Couldn't use the share: %s" % (text.splitlines()[0][:200] if text else type(e).__name__)


def test(url, username, password, limit=12):
    """Sign in and list the top of the folder: (entries, total). Raises ShareError."""
    ip, share, sub = _connect(url, username, password)
    try:
        names = []
        for entry in smbclient.scandir(_unc(ip, share, sub)):
            if entry.name.startswith("."):
                continue
            names.append(entry.name + ("/" if entry.is_dir() else ""))
        names.sort(key=str.lower)
        return names[:limit], len(names)
    except SMBException as e:
        raise ShareError(_friendly(e))


def list_files(url, username, password, supported, max_bytes, stop=lambda: False):
    """Every searchable file in the share's folder: ({rel: (size, mtime)}, skipped_big).
    Raises ShareError unless the listing is complete, so callers never act on a partial one."""
    ip, share, sub = _connect(url, username, password)
    found, skipped = {}, 0
    ignores = noise.Ignores()
    todo = [""]
    try:
        while todo:
            if stop():
                raise ShareError("Stopped before the check finished.")
            rel_dir = todo.pop()
            here = _unc(ip, share, "/".join(p for p in (sub, rel_dir) if p))
            entries = list(smbclient.scandir(here))
            names = {e.name for e in entries}
            if noise.VENV_MARK in names:         # a Python virtual environment: installed code, not yours
                continue
            if noise.IGNORE_FILE in names:
                try:
                    with smbclient.open_file(here + "\\" + noise.IGNORE_FILE, mode="r", errors="replace") as f:
                        ignores.add(rel_dir, f.read(65536))
                except (SMBException, OSError):
                    pass
            for entry in entries:
                name = entry.name
                if hidden_name(name) or name in SKIP_DIRS:
                    continue
                rel = (rel_dir + "/" + name) if rel_dir else name
                if entry.is_dir():
                    if not noise.skip_dir(name) and not ignores.hit(rel, True):
                        todo.append(rel)
                    continue
                if file_type(name) not in supported:
                    continue
                if noise.skip_file(rel) or ignores.hit(rel, False):
                    continue
                st = entry.stat()
                if st.st_size > max_bytes:
                    skipped += 1
                    continue
                found[rel] = (st.st_size, st.st_mtime)
    except SMBException as e:
        raise ShareError(_friendly(e))
    except OSError as e:
        raise ShareError("Lost the connection to the share: %s" % e)
    return found, skipped


def fetch(url, username, password, rel, dest):
    """Download one file from the share to dest (written whole, then renamed into place)."""
    ip, share, sub = _connect(url, username, password)
    os.makedirs(os.path.dirname(dest) or ".", exist_ok=True)
    tmp = "%s.part%d" % (dest, threading.get_ident())
    try:
        path = _unc(ip, share, "/".join(p for p in (sub, rel) if p))
        st = smbclient.stat(path)
        with smbclient.open_file(path, mode="rb") as src, open(tmp, "wb") as out:
            shutil.copyfileobj(src, out, 1024 * 1024)
        os.utime(tmp, (st.st_mtime, st.st_mtime))
        os.replace(tmp, dest)
        return st.st_size, st.st_mtime
    except SMBException as e:
        raise ShareError(_friendly(e))
    except OSError as e:
        raise ShareError("Lost the connection to the share: %s" % e)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)
