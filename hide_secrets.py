"""Hide secrets: an on/off switch in Manage (on unless turned off).

When on, fetchthing keeps passwords, keys and tokens out of search, snippets, AI answers and its
file viewer:
  - files that exist to hold secrets aren't indexed or shown at all (private keys, secrets.yaml,
    credentials.json, .htpasswd, password databases...);
  - in every other file, the value after a secret-looking setting is replaced with [hidden]:
      password: hunter2           ->  password: [hidden]
      API_KEY="abc123"            ->  API_KEY="[hidden]"
      enable secret 5 $1$x$y      ->  enable secret 5 [hidden]      (Cisco)
      snmp-server community pub   ->  snmp-server community [hidden]
      https://user:pw@host        ->  https://user:[hidden]@host
    plus private key blocks and well-known token formats (GitHub, AWS, Slack, OpenAI-style, JWT).
  - .env files get stricter rules: any name like KEY, SALT or AUTH counts, and so do random-looking values;
  - also --password and curl -u on a command line, password hashes, and secrets inside zips;
  - in code files only quoted values count, so  password = request.form["password"]  stays readable.

It's a careful guess, not a guarantee: a secret written in plain prose can't be recognised.
The files themselves are never changed.
"""
import os
import re

SECRET_FILES = re.compile(
    r"(^|/)(id_(rsa|dsa|ecdsa|ed25519)|secrets?\.(ya?ml|json|toml|ini|txt|env)|credentials?(\.json|\.ya?ml|\.txt)?|"
    r"acme\.json|kubeconfig(\.ya?ml)?|terraform\.tfvars\.json|"
    r"\.?htpasswd|\.?netrc|\.?pgpass|[^/]*\.(pem|key|p12|pfx|jks|keystore|kdbx|cred|tfstate))$", re.I)

CODE_EXT = {".py", ".js", ".ts", ".java", ".c", ".h", ".cpp", ".cs", ".go", ".rb", ".php", ".ps1", ".psm1",
            ".jsx", ".tsx", ".vue", ".lua", ".rs", ".kt", ".swift", ".tf", ".hcl", ".nix"}
RULES = 2                # goes up when the rules change: every file is then read again, so old text doesn't stay behind
HIDDEN = "[hidden]"

_KEYWORD = (r"[\w.-]*(?:pass(?:word|wd|phrase)?|pwd|pw(?![a-z])|secret|token|api[_-]?key|apikey|access[_-]?key|"
            r"private[_-]?key|client[_-]?secret|auth[_-]?key|psk|pre-?shared-?key)[\w.-]*")
# NAME <sep> value, where sep is : or = (YAML, INI, .env, JSON, shell, Python, Go...)
_SETTING = re.compile(r"(?im)(?P<k>[\"']?\b" + _KEYWORD + r"[\"']?[ \t]*(?::=|[:=])[ \t]*(?:\n[ \t]+(?=[\"']|\S+[ \t]*$))?)"
                      r"(?P<v>\"[^\"\n]*\"|'[^'\n]*'|[^\s,;#]+)")
_CISCO = [
    re.compile(r"(?im)^(\s*(?:enable\s+)?(?:secret|password)\s+(?:\d\s+)?)(\S+)"),
    re.compile(r"(?im)^(\s*username\s+\S+.*?\b(?:secret|password)\s+(?:\d\s+)?)(\S+)"),
    re.compile(r"(?im)^(\s*snmp-server\s+community\s+)(\S+)"),
    re.compile(r"(?im)^(\s*(?:key-string|key\s+\d|pre-shared-key(?:\s+\w+)?|crypto\s+isakmp\s+key)\s+(?:\d\s+)?)(\S+)"),
]
_PRIVATE_KEY = re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----.*?(-----END [A-Z0-9 ]*PRIVATE KEY-----|\Z)", re.S)
_TOKENS = re.compile(r"\b(gh[pousr]_[A-Za-z0-9]{30,}|github_pat_\w{40,}|AKIA[0-9A-Z]{16}|xox[abprs]-[\w-]{10,}|"
                     r"sk-[A-Za-z0-9_-]{20,}|eyJ[\w-]{10,}\.[\w-]{10,}\.[\w-]{10,})\b")
_BEARER = re.compile(r"(?i)\b(bearer\s+|PVEAPIToken=\S+=)([\w.~+/=-]{8,})")
_URL_PW = re.compile(r"\b([a-z][a-z0-9+.-]*://[^\s:/@]+:)([^\s@/]+)(@)")
_NOT_A_VALUE = re.compile(r"^[\"']?(\$\{[^}]*\}|\$\w+|\d{1,6}|%\(?\w+\)?s?|<[^>]*>|\{\{.*\}\}|null|none|true|false|yes|no|on|off|"
                          r"\*+|x+|\[hidden\]|)[\"']?$", re.I)


# The rest of the line is the value: passwords can hold spaces, commas and #
_CONFIG_LINE = re.compile(r"(?im)^(?P<k>[ \t]*(?:-[ \t]+)?[\"']?" + _KEYWORD + r"[\"']?[ \t]*[:=][ \t]*)(?P<v>[^\s\"'{\[|>&][^\n]*)$")
CONFIG_EXT = {".yaml", ".yml", ".conf", ".ini", ".cfg", ".properties", ".toml", ".service", ".container", ".network", ".netdev"}
# password: |      (YAML: the value is the indented lines below)
_YAML_BLOCK = re.compile(r"(?im)^([ \t]*)((?:-[ \t]+)?[\"']?" + _KEYWORD + r"[\"']?[ \t]*:[ \t]*)[|>][-+\d]*[ \t]*\n"
                         r"(?:\1[ \t]+[^\n]*(?:\n|\Z)|[ \t]*\n)+")
# "DB_PASSWORD=my pass"   as systemd and compose files write it: the quotes go around both
_QUOTED_PAIR = re.compile(r"(?i)([\"'])(" + _KEYWORD + r"=)([^\"'\n]+)\1")
# .env files are mostly secrets, so more names count there, and anything that looks random
_ENV_LINE = re.compile(r"(?m)^([ \t]*#?[ \t]*(?:export[ \t]+)?([\w.-]+)[ \t]*=[ \t]*)((?:\"(?:[^\"\\]|\\.)*\"|'[^']*')?[^\n]*)$")
_ENV_NAME = re.compile(r"pass|pwd|pw|secret|token|key|salt|seed|cred|auth|cookie|hash|private|licen[sc]e|webhook|dsn|jwt|psk|"
                       r"(^|_)pin(_|$)", re.I)
_RANDOM = re.compile(r"[\"']?(?=[^\"']*\d)(?=[^\"']*[A-Za-z])[A-Za-z0-9+=_-][A-Za-z0-9+/=_-]{19,}[\"']?\s*$")
_ENV_PLAIN = re.compile(r"[\"']?(\$\{[^}]*\}|\$\w+|<[^>]*>|null|none|true|false|yes|no|on|off|\[hidden\]|)[\"']?\s*$", re.I)
# PASSWORD hunter2   with only a space between, one per line
_SPACED = re.compile(r"(?im)^([ \t]*(?:(?:ENV|ARG)[ \t]+)?(?:requirepass|masterauth|(?:" + _KEYWORD + r"))[ \t]+)(?![=:{])(\S[^\n]*)$")
SPACED_EXT = {".conf", ".dockerfile", ".caddyfile"}
_CADDY_DNS = re.compile(r"(?m)^(\s*(?:acme_)?dns[ \t]+[\w.-]+[ \t]+)([^\s{][^\n]*)$")
# --password hunter2, curl -u sam:hunter2
_FLAG = re.compile(r"(?i)((?<![\w-])--?[\w-]*(?:password|passwd|passphrase|token|secret|api-?key|access-?key)(?:=|[ \t]+))"
                   r"(\"[^\"\n]*\"|'[^'\n]*'|[^\s\"'\\-][^\s\"']*)")
_USER_FLAG = re.compile(r"((?<!\S)(?:-u|--user)(?:=|[ \t]*)[\"']?[\w.@-]+:)([^\s\"']+)")
# password hashes: bcrypt, sha512-crypt, yescrypt, argon2... ($$ in compose files)
_HASH = re.compile(r"\$\$?(?:2[abxy]|1|5|6|7|y|gy|apr1|argon2\w*)\$\$?[^\s\"',:;<>]{12,}")
# variable "db_password" { default = "hunter2" }
_TF_DEFAULT = re.compile(r"(?i)(\bvariable\s+\"" + _KEYWORD + r"\"\s*\{[^}]*?\bdefault\s*=\s*)(\"[^\"\n]*\")")
_REFERENCE = re.compile(r"[\"']?(\$\{[^}]*\}|\$\(?\w+\)?|\{[$\w.]+\}|<[^>]*>|\{\{.*\}\}|\d+)[\"']?;?$")   # not the value itself
_PASSWORD_NAME = re.compile(r"(?i)(password|passwd|passphrase|pwd)[\"']?\s*(?::=|[:=])\s*$")


def _keep(v):
    """Is it a placeholder or a switch, not a secret?"""
    v = v.strip().rstrip(";")
    return bool(_NOT_A_VALUE.match(v) or _REFERENCE.match(v))


def _after(m):
    return m.group(0) if _keep(m.group(2)) else m.group(1) + HIDDEN


def _line(m):
    v = m.group("v").strip()
    if _keep(v) and not (_PASSWORD_NAME.search(m.group("k")) and re.fullmatch(r"\d{4,}", v)):
        return m.group(0)
    if _keep(re.split(r"\s+[#;]", v)[0]) and re.search(r"\s[#;]", v):      # password: ${X}  # set in .env
        return m.group(0)
    return m.group("k") + HIDDEN


def _env(m):
    v = m.group(3)
    if _ENV_PLAIN.match(v) or not (_ENV_NAME.search(m.group(2)) or _RANDOM.match(v)):
        return m.group(0)
    quote = v[0] if v[0] in "\"'" and v.rstrip()[-1] == v[0] else ""
    return m.group(1) + quote + HIDDEN + quote


def secret_file(rel):
    return bool(SECRET_FILES.search(rel))


def _value(m, code):
    v = m.group("v")
    quoted = v[:1] in "\"'"
    if _NOT_A_VALUE.match(v) or (code and not quoted):
        return m.group(0)
    if quoted:
        return m.group("k") + v[0] + HIDDEN + v[0]
    return m.group("k") + HIDDEN


def hide(text, ext=""):
    """text with secrets replaced by [hidden]."""
    if not text:
        return text
    code = ext.lower() in CODE_EXT
    text = _PRIVATE_KEY.sub("[private key hidden]", text)
    text = _TOKENS.sub(HIDDEN, text)
    text = _BEARER.sub(lambda m: m.group(1) + HIDDEN, text)
    text = _URL_PW.sub(lambda m: m.group(1) + HIDDEN + m.group(3), text)
    text = _HASH.sub(HIDDEN, text)
    ext = ext.lower()
    if ext == ".env":
        text = _ENV_LINE.sub(_env, text)
    if ext in (".tf", ".hcl"):
        text = _TF_DEFAULT.sub(lambda m: m.group(1) + '"' + HIDDEN + '"', text)
    if not code:
        text = _QUOTED_PAIR.sub(lambda m: m.group(0) if _keep(m.group(3)) else
                                m.group(1) + m.group(2) + HIDDEN + m.group(1), text)
        if ext in (".yaml", ".yml"):
            text = _YAML_BLOCK.sub(lambda m: m.group(1) + m.group(2) + HIDDEN + "\n", text)
        if ext in CONFIG_EXT:
            text = _CONFIG_LINE.sub(_line, text)
        if ext in SPACED_EXT:
            text = _SPACED.sub(_after, text)
        if ext == ".caddyfile":
            text = _CADDY_DNS.sub(_after, text)
        text = _FLAG.sub(_after, text)
        text = _USER_FLAG.sub(_after, text)
    text = _SETTING.sub(lambda m: _value(m, code), text)
    if not code:
        for rx in _CISCO:
            text = rx.sub(lambda m: m.group(1) + HIDDEN, text)
    return text
