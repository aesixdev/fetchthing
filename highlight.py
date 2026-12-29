"""Colors for code and configs in the viewer (Pygments), plus Cisco-style device configs,
which Pygments doesn't know. Without Pygments installed, files are shown plain, as before."""
import re

from config import file_type

try:
    from pygments import highlight as _highlight
    from pygments.formatters import HtmlFormatter
    from pygments.lexer import RegexLexer, bygroups
    from pygments.lexers import get_lexer_for_filename, guess_lexer_for_filename
    from pygments.token import Comment, Keyword, Name, Number, Operator, String, Text, Whitespace
    from pygments.util import ClassNotFound
except ImportError:  # optional
    HtmlFormatter = None

MAX_BYTES = 1_500_000  # bigger files are shown plain: coloring them would be slow
PLAIN = {".txt", ".log", ".csv", ".tsv"}  # shown plain unless they're a device config

# a running-config / startup-config, whatever the file is called
CONFIG_HINT = re.compile(r"^(hostname \S+|interface \S+|router (ospf|eigrp|bgp|rip)\b|ip route \S+|"
                         r"line (vty|con) \d|version \d+\.\d+|switchport mode \w+|end)\s*$", re.M)

if HtmlFormatter:
    class DeviceConfigLexer(RegexLexer):
        """Cisco IOS / IOS XE / NX-OS style configs and show output."""
        name = "Device config"
        aliases = ["ios"]
        tokens = {"root": [
            (r"^\s*!.*$", Comment),
            (r"^(\S+)(#|>)(.*)$", bygroups(Name.Label, Operator, Text)),              # prompt: R1# show ...
            (r"^(interface|router|line|vlan|class-map|policy-map|ip access-list|route-map|key chain|"
             r"track|address-family|crypto \S+|aaa \S+|spanning-tree mst configuration)\b",
             Keyword.Namespace),
            (r"^(hostname|end|version|enable|service|banner|ntp|logging|snmp-server|username)\b", Keyword.Declaration),
            (r"^\s+(no)\b", Keyword.Pseudo),
            (r"\b(description)(\s.*)$", bygroups(Keyword, String)),
            (r"\b(permit|deny)\b", Keyword.Reserved),
            (r"\b(shutdown|preempt|active|passive|desirable|auto|on|trunk|access)\b", Keyword.Constant),
            (r"\b(?:(?:Gigabit|TenGigabit|TwentyFiveGig|FortyGigabit|Hundred|Fast)?Ethernet|Gi|Te|Fa|Eth|"
             r"Port-channel|Po|Vlan|Vl|Loopback|Lo|Tunnel|Serial|Se|mgmt)\s?\d+(?:/\d+)*(?:\.\d+)?\b", Name.Class),
            (r"\b\d{1,3}(?:\.\d{1,3}){3}(?:/\d{1,2})?\b", Number.Hex),              # IPv4
            (r"\b[0-9A-Fa-f]{1,4}(?::[0-9A-Fa-f]{0,4}){2,7}(?:/\d{1,3})?(?=\s|$)", Number.Hex),  # IPv6
            (r"\b[0-9a-fA-F]{4}\.[0-9a-fA-F]{4}\.[0-9a-fA-F]{4}\b", Number.Hex),     # MAC
            (r"\b\d+\b", Number),
            (r"^\s*\S+", Name.Builtin),                                              # first word of a line
            (r"\s+", Whitespace),
            (r"\S+", Text),
        ]}

    _formatter = HtmlFormatter(nowrap=True, classprefix="hl-")
    # Light theme: the viewer always shows files on white
    CSS = _formatter.get_style_defs("").replace(".hl-", ".code .hl-")
    CSS += "\n.code .hl-nl { color: #6f42c1; font-weight: 600 }"
else:
    CSS = ""


def lexer_for(name, text):
    if not HtmlFormatter or len(text) > MAX_BYTES:
        return None
    ext = file_type(name)
    if len(CONFIG_HINT.findall(text[:200_000])) >= 2:
        return DeviceConfigLexer()
    if ext in PLAIN:
        return None
    if ext in (".cfg", ".conf") and not re.search(r"^\s*\[[^\]]+\]\s*$", text, re.M):
        return None  # not INI-style: unknown config format, plain is better than wrong colors
    try:
        return get_lexer_for_filename(name, text)
    except ClassNotFound:
        try:
            return guess_lexer_for_filename(name, text)
        except ClassNotFound:
            return None


def colored(name, text):
    """-> HTML with colors, or None to show it plain."""
    lexer = lexer_for(name, text)
    if lexer is None:
        return None
    try:
        return _highlight(text, lexer, _formatter)
    except Exception:
        return None
