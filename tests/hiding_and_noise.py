"""Hide secrets and the noise rules (hide_secrets.py, noise.py), without a running server:
what becomes [hidden], what stays readable, which files are left out or ranked lower, .fetchignore."""
import os, sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import hide_secrets as h
import noise as n

failed = 0


def check(name, ok, got=None):
    global failed
    if not ok:
        failed += 1
        print("FAIL", name, "" if got is None else repr(got))


HIDE = [  # (file type, text, expected)
    (".yaml", "password: hunter2", "password: [hidden]"),
    (".env", 'API_KEY="abc123"', 'API_KEY="[hidden]"'),
    (".conf", "psk=MyWifiPass", "psk=[hidden]"),
    (".txt", "enable secret 5 $1$mERr$abc", "enable secret 5 [hidden]"),
    (".txt", "snmp-server community public RO", "snmp-server community [hidden] RO"),
    (".txt", "smb://sam:pw123@nas/share", "smb://sam:[hidden]@nas/share"),
    (".py", 'PW = "s3cret!"', 'PW = "[hidden]"'),
    (".md", "token: ghp_ABCDEFGHIJKLMNOPQRSTUVWXYZabcdef0123", "token: [hidden]"),
]
HIDE += [  # homelab files
    (".conf", "PresharedKey = abcdEFGH1234=", "PresharedKey = [hidden]"),
    (".conf", "PrivateKey = abcdEFGH1234=", "PrivateKey = [hidden]"),
    (".env", "DB_PASSWORD=ab,cd#ef gh", "DB_PASSWORD=[hidden]"),
    (".env", "DB_PASSWORD=123456", "DB_PASSWORD=[hidden]"),
    (".env", "export APP_KEY=base64:zzz=", "export APP_KEY=[hidden]"),
    (".env", "#OLD_SECRET=abc", "#OLD_SECRET=[hidden]"),
    (".env", "TUNNEL=eyFakeabcdefgh1234567890XYZ", "TUNNEL=[hidden]"),
    (".env", 'JWT_SIGNING="line one\nline two"\nTZ=UTC', 'JWT_SIGNING="[hidden]"\nTZ=UTC'),
    (".env", "DATABASE_URL=postgres://app:pw1@db:5432/app", "DATABASE_URL=postgres://app:[hidden]@db:5432/app"),
    (".service", 'Environment="DB_PASSWORD=my pass phrase"', 'Environment="DB_PASSWORD=[hidden]"'),
    (".service", "ExecStart=/usr/bin/app --token abc123 --port 80", "ExecStart=/usr/bin/app --token [hidden] --port 80"),
    (".yml", "password: my pass, phrase#1", "password: [hidden]"),
    (".yml", "  - DB_PASSWORD=ab cd", "  - DB_PASSWORD=[hidden]"),
    (".yml", '  - "DB_PASSWORD=ab cd"', '  - "DB_PASSWORD=[hidden]"'),
    (".yml", "admin_password: 482913", "admin_password: [hidden]"),
    (".yml", "password: |\n  hunter2\n  more\nport: 80", "password: [hidden]\nport: 80"),
    (".yml", "users: sam:$$2y$$05$$abcdefghijklmnopqrstuuMZ5PjVZ0zq8W1Yb7l6Yk1y1aBcDeF", "users: sam:[hidden]"),
    (".toml", 'api_token = "abc def"', 'api_token = "[hidden]"'),
    (".sh", "docker login -u sam --password hunter2", "docker login -u sam --password [hidden]"),
    (".sh", "curl -u sam:hunter2 http://nas/", "curl -u sam:[hidden] http://nas/"),
    (".md", "Run `restic --password=hunter2 snapshots`", "Run `restic --password=[hidden] snapshots`"),
    (".tf", 'variable "db_password" {\n  type = string\n  default = "hunter2"\n}',
     'variable "db_password" {\n  type = string\n  default = "[hidden]"\n}'),
    (".tfvars", 'db_password = "hunter2"', 'db_password = "[hidden]"'),
    (".conf", "requirepass foobared", "requirepass [hidden]"),
    (".dockerfile", "ENV DB_PASSWORD hunter2", "ENV DB_PASSWORD [hidden]"),
    (".caddyfile", "    dns cloudflare abc123def", "    dns cloudflare [hidden]"),
    (".caddyfile", "    sam $2a$14$abcdefghijklmnopqrstuuMZ5PjVZ0zq8W1Yb7l6Yk1y1aBcDeF", "    sam [hidden]"),
]
KEEP = [  # stays as it is
    (".env", "TZ=America/New_York\nPUID=1000\nIMAGE_TAG=v2.1.0\nMEDIA=/mnt/tank/media2/television-shows-hd\nAUTH_ENABLED=true"),
    (".env", "DB_PASSWORD=\nDB_HOST=db"),
    (".yml", "password: ${DB_PASSWORD}  # set in .env"),
    (".yml", "image: ghcr.io/home-assistant/home-assistant:2026.12\nports:\n  - 8123:8123"),
    (".conf", "PasswordAuthentication no\nListenPort = 51820\nPublicKey = abcdEFGH1234="),
    (".tf", "password = var.db_password"),
    (".nix", "passwordFile = config.sops.secrets.db.path;"),
    (".caddyfile", "nas.lan {\n    reverse_proxy 192.168.1.5:5000\n    dns cloudflare {env.CF_TOKEN}\n}"),
    (".dockerfile", "FROM alpine:3\nARG TOKEN\nEXPOSE 8080"),
    (".sh", "docker run -u 1000:1000 --token-file /run/x"),
    (".sh", 'curl --token "$TOKEN" -u "$USER:$PASS" x'),
    (".py", 'password = request.form["password"]'),
    (".go", "apiKey := cfg.APIKey"),
    (".yaml", "admin_password: ${ADMIN_PASSWORD:-}"),
    (".md", "max_tokens: 512"),
    (".md", "The password must be at least 8 characters."),
    (".yaml", "host: 192.168.20.8"),
]
for ext, text, want in HIDE:
    check("hides " + text, h.hide(text, ext) == want, h.hide(text, ext))
for ext, text in KEEP:
    check("keeps " + text, h.hide(text, ext) == text, h.hide(text, ext))
check("private key block", "PRIVATE" not in h.hide("-----BEGIN OPENSSH PRIVATE KEY-----\nabc\n-----END OPENSSH PRIVATE KEY-----"))
for p in ["config/secrets.yaml", "home/.ssh/id_ed25519", "certs/server.key", "a/credentials.json", "x/orrery.cred", "traefik/acme.json", "home/kubeconfig"]:
    check("secret file " + p, h.secret_file(p))
for p in ["notes/keyboard.md", "docs/password-policy.pdf", "secretsanta.txt"]:
    check("not a secret file " + p, not h.secret_file(p))

for d in ["node_modules", "__pycache__", "site-packages"]:
    check("skips folder " + d, n.skip_dir(d))
check("keeps a normal folder", not n.skip_dir("venv-notes"))
for p in ["web/package-lock.json", "app/go.sum", "static/app.min.js"]:
    check("skips " + p, n.skip_file(p))
check("keeps package.json", not n.skip_file("web/package.json"))
for p in ["srv/logs/requests/a.xml", "app/guard.log", "proj/build/out.txt", "orrery/backup-20261214/src/x.go", "a.conf.bak"]:
    check("ranks lower " + p, n.weight(p) < 1)
for p in ["orrery/orrery/main.go", "notes/login.md", "blog/catalog.md"]:
    check("normal rank " + p, n.weight(p) == 1)

ig = n.Ignores()
ig.add("", "*.csv\nraw-dumps/\n# comment\nexports/2019/*\n")
ig.add("sub", "secret-notes.md")
check(".fetchignore name anywhere", ig.hit("a/b/data.csv", False))
check(".fetchignore folders only", ig.hit("x/raw-dumps", True) and not ig.hit("x/raw-dumps", False))
check(".fetchignore anchored path", ig.hit("exports/2019/a.txt", False) and not ig.hit("old/exports/2019/a.txt", False))
check(".fetchignore in a subfolder", ig.hit("sub/secret-notes.md", False) and not ig.hit("other/secret-notes.md", False))
check(".fetchignore keeps the rest", not ig.hit("notes/readme.md", False))

print("all passed" if not failed else "%d failed" % failed)
sys.exit(1 if failed else 0)
