"""Fill a folder with a made-up homelab, for trying fetchthing without real files: every type of file it reads,
dates from today back to two years ago, fake secrets, identical copies, a scan for OCR and topics to compare.
    python tests/dummy_files.py FOLDER     (the folder has to be empty, or one this made before)"""
import csv, io, json, os, random, shutil, sys, time, zipfile
from PIL import Image, ImageDraw, ImageFont
from pptx import Presentation
from pptx.util import Inches
import openpyxl
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import docx_maker

ROOT, MARK = sys.argv[1], ".dummy-files"
if os.path.isdir(ROOT) and os.listdir(ROOT) and not os.path.exists(os.path.join(ROOT, MARK)):
    sys.exit("%s has files in it that this didn't make: not touching it" % ROOT)
for name in os.listdir(ROOT) if os.path.isdir(ROOT) else []:
    p = os.path.join(ROOT, name)
    shutil.rmtree(p) if os.path.isdir(p) else os.remove(p)
os.makedirs(ROOT, exist_ok=True); open(os.path.join(ROOT, MARK), "w").close()
R, NOW, made = random.Random(7), time.time(), []


def put(rel, data, days=None):
    p = os.path.join(ROOT, *rel.split("/")); os.makedirs(os.path.dirname(p), exist_ok=True)
    if callable(data):
        data(p)
    else:
        open(p, "wb").write(data if isinstance(data, bytes) else data.encode())
    t = NOW - 86400 * (days if days is not None else R.choice([0.1, 1, 2, 5, 12, 25, 60, 150, 300, 500, 700]) * R.uniform(.8, 1.2))
    os.utime(p, (t, t)); made.append(rel)


def pdf(pages):
    """A small text PDF: [[line, ...], ...]"""
    esc = lambda s: s.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    objs = ["<< /Type /Catalog /Pages 2 0 R >>", "<< /Type /Pages /Count %d /Kids [%s] >>" % (len(pages), " ".join("%d 0 R" % (4 + 2 * i) for i in range(len(pages)))),
            "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    for i, lines in enumerate(pages):
        text = "BT /F1 18 Tf 60 740 Td (%s) Tj /F1 11 Tf 0 -30 Td 16 TL %s ET" % (esc(lines[0]), " ".join("(%s) Tj T*" % esc(l) for l in lines[1:]))
        objs += ["<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 3 0 R >> >> /Contents %d 0 R >>" % (5 + 2 * i),
                 "<< /Length %d >>\nstream\n%s\nendstream" % (len(text), text)]
    out, at = b"%PDF-1.4\n", []
    for i, o in enumerate(objs):
        at.append(len(out)); out += ("%d 0 obj\n%s\nendobj\n" % (i + 1, o)).encode("latin-1")
    x = len(out)
    return out + ("xref\n0 %d\n0000000000 65535 f \n%strailer << /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF" % (
        len(objs) + 1, "".join("%010d 00000 n \n" % a for a in at), len(objs) + 1, x)).encode()


def wrap(text, n=88):
    out, line = [], ""
    for w in text.split():
        if len(line) + len(w) > n:
            out.append(line); line = ""
        line = (line + " " + w).strip()
    return out + [line]


def font(n):
    return ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", n)


def diagram(title, boxes):
    im = Image.new("RGB", (900, 420), "white"); d = ImageDraw.Draw(im); d.text((20, 15), title, fill="black", font=font(26)); last = None
    for i, b in enumerate(boxes):
        x, y = 40 + i * 215, 150 + (i % 2) * 90; d.rounded_rectangle((x, y, x + 170, y + 80), 12, outline="navy", width=4, fill="#dfe8ff")
        d.text((x + 14, y + 28), b, fill="black", font=font(20))
        if last: d.line((last[0] + 170, last[1] + 40, x, y + 40), fill="gray", width=4)
        last = (x, y)
    b = io.BytesIO(); im.save(b, "PNG"); return b.getvalue()


# topic: (acronym, name, what it is, facts, commands)
TOPICS = {
    "HSRP": ("Hot Standby Router Protocol", "a Cisco first hop redundancy protocol that lets two routers share one virtual gateway address",
             ["By default, HSRP uses a 3-second hello timer and a 10-second hold timer.", "The default HSRP priority is 100.", "HSRP version 1 uses the multicast address 224.0.0.2.",
              "Unlike VRRP, HSRP has preemption disabled by default."], ["standby 10 ip 10.20.10.1", "standby 10 priority 150", "standby 10 preempt", "show standby brief"]),
    "VRRP": ("Virtual Router Redundancy Protocol", "an open standard first hop redundancy protocol that elects one master router for a virtual address",
             ["VRRP uses the multicast address 224.0.0.18.", "The default VRRP priority is 100 and the advertisement timer is 1 second.", "Unlike HSRP, VRRP has preemption enabled by default."],
             ["vrrp 10 ip 10.20.10.1", "vrrp 10 priority 120", "show vrrp brief"]),
    "VLAN": ("Virtual Local Area Network", "a group of switch ports that behave like their own separate network", ["The normal VLAN range is 1 to 1005.", "The native VLAN is VLAN 1 by default and its frames are sent untagged on a trunk."],
             ["switchport mode access", "switchport access vlan 20", "show vlan brief"]),
    "STP": ("Spanning Tree Protocol", "a protocol that prevents switching loops by blocking redundant links", ["The default STP bridge priority is 32768.", "STP uses a 2-second hello timer and a 15-second forward delay."],
            ["spanning-tree mode rapid-pvst", "spanning-tree portfast", "show spanning-tree"]),
    "OSPF": ("Open Shortest Path First", "a link-state routing protocol that builds a map of the whole area", ["OSPF has an administrative distance of 110.", "OSPF sends hello packets every 10 seconds on Ethernet."],
             ["router ospf 1", "network 10.20.0.0 0.0.255.255 area 0", "show ip ospf neighbor"]),
    "DHCP": ("Dynamic Host Configuration Protocol", "a service that hands out addresses to devices when they join a network", ["DHCP uses UDP port 67 on the server and port 68 on the client.", "The default DHCP lease on this server is 24 hours."],
             ["ip dhcp pool LAB", "show ip dhcp binding"]),
}
HOSTS = ["atlas", "borealis", "cinder", "dynamo", "ember", "falcon", "granite", "harbor"]
SERVICES = [("jellyfin", 8096), ("grafana", 3000), ("nextcloud", 8443), ("gitea", 3001), ("vaultwarden", 8222), ("pihole", 8053), ("immich", 2283), ("uptime-kuma", 3002), ("paperless", 8010), ("homepage", 3005)]

for a, (name, what, facts, cmds) in TOPICS.items():
    others = [t for t in TOPICS if t != a]
    intro = "%s (%s) is %s." % (name, a, what)
    put("Manuals/protocols/%s guide.pdf" % a, pdf([[name] + wrap(intro) + [""] + facts, ["Configuring " + a] + ["Type these on the switch or router:"] + cmds,
        ["Troubleshooting " + a] + wrap("Check the cable and the interface state first. Then compare the %s settings on both sides, and look in the log for errors about %s." % (a, R.choice(others)))]))
    put("Manuals/protocols/%s cheat sheet.md" % a, "# %s\n\n%s\n\n%s\n\n```\n%s\n```\n" % (a, intro, "\n".join("- " + f for f in facts), "\n".join(cmds)))
    def deck(p, a=a, name=name, intro=intro, facts=facts, cmds=cmds):
        pr = Presentation()
        for title, body in ((name, "Homelab study slides"), ("What is %s?" % a, intro), ("Key facts about " + a, "\n".join(facts)), ("%s commands" % a, "\n".join(cmds))):
            s = pr.slides.add_slide(pr.slide_layouts[1]); s.shapes.title.text = title; s.placeholders[1].text = body
        s = pr.slides.add_slide(pr.slide_layouts[5]); s.shapes.title.text = a + " topology"
        s.shapes.add_picture(io.BytesIO(diagram(a + " topology", R.sample(["core-sw1", "edge-sw2", "router-a", "router-b", "firewall"], 4))), Inches(1), Inches(2), Inches(8)); pr.save(p)
    put("Manuals/slides/%s slides.pptx" % a, deck)
    put("Notes/labs/Lab - Configure %s.docx" % a, lambda p, a=a, intro=intro, facts=facts: docx_maker.docx(p, "Lab: configure %s on the test rack. %s %s" % (a, intro, " ".join(facts)), 1))

for i in range(1, 13):
    vl = R.sample([10, 20, 30, 40, 50, 99], 3)
    put("Network/switches/sw%02d.cfg" % i, "hostname sw%02d\nenable secret 5 $1$fake$NotARealHash%02d\nsnmp-server community dummycommunity RO\n!\n%s\n%s!\ninterface GigabitEthernet1/0/24\n description uplink to core\n switchport mode trunk\n switchport trunk native vlan 99\n!\ninterface Vlan%d\n ip address 10.20.%d.%d 255.255.255.0\n" % (
        i, i, "\n".join("vlan %d" % v for v in vl), "".join("interface Gi1/0/%d\n description %s\n switchport access vlan %d\n spanning-tree portfast\n" % (n, R.choice(HOSTS), R.choice(vl)) for n in range(1, 9)), vl[0], vl[0], i + 1))
for r in ("router-a", "router-b"):
    put("Network/routers/%s.cfg" % r, "hostname %s\nrouter ospf 1\n network 10.20.0.0 0.0.255.255 area 0\ninterface Vlan10\n ip address 10.20.10.%d 255.255.255.0\n standby 10 ip 10.20.10.1\n standby 10 priority %d\n standby 10 preempt\n" % (r, 2 if r[-1] == "a" else 3, 150 if r[-1] == "a" else 100))
def ips(p):
    wb = openpyxl.Workbook(); w = wb.active; w.title = "Addresses"; w.append(["Host", "Address", "VLAN", "Notes"])
    for i, h in enumerate(HOSTS): w.append([h, "10.20.20.%d" % (10 + i), 20, "server in rack %d" % (1 + i % 2)])
    s = wb.create_sheet("VLANs"); [s.append(x) for x in (["VLAN", "Name"], [10, "Management"], [20, "Servers"], [30, "Trusted"], [40, "Guests"], [50, "Cameras"], [99, "Native"])]; wb.save(p)
put("Network/IP plan.xlsx", ips, 3)
put("Network/wireguard/wg0.conf", "[Interface]\nPrivateKey = ZmFrZWtleWZha2VrZXlmYWtla2V5ZmFrZWtleWZha2U=\nAddress = 10.99.0.1/24\nListenPort = 51820\n\n[Peer]\n# laptop\nAllowedIPs = 10.99.0.2/32\n")

for s, port in SERVICES:
    h = R.choice(HOSTS); d = "Docker/%s/" % s
    put(d + "compose.yaml", "services:\n  %s:\n    image: example/%s:latest\n    container_name: %s\n    restart: unless-stopped\n    ports:\n      - \"%d:%d\"\n    env_file: .env\n    volumes:\n      - /srv/%s:/data\n    networks: [proxy]\nnetworks:\n  proxy:\n    external: true\n" % (s, s, s, port, port, s))
    put(d + ".env", "TZ=America/New_York\nAPP_HOST=%s.lab.example\nDB_PASSWORD=dummy-password-%s\nAPI_KEY=dummykey%d\n" % (s, s, port))
    put(d + "README.md", "# %s\n\nRuns on **%s** at http://%s.lab.example:%d.\n\nUpdate it with `docker compose pull` and `docker compose up -d`. Its data is in `/srv/%s`, which is backed up every night at 2:30 AM.\n" % (s, h, h, port, s))
    put("Servers/units/%s-backup.service" % s, "[Unit]\nDescription=Back up %s\n\n[Service]\nType=oneshot\nExecStart=/usr/local/bin/backup.sh %s\n" % (s, s))
    put("Servers/units/%s-backup.timer" % s, "[Unit]\nDescription=Nightly backup of %s\n\n[Timer]\nOnCalendar=*-*-* 02:30\nPersistent=true\n" % s)
for i, h in enumerate(HOSTS):
    put("Servers/%s.md" % h, "# %s\n\n- Address: 10.20.20.%d\n- Memory: %d GB\n- Runs: %s\n\nLogs: `journalctl -u docker -f`. The firewall is nftables; the old iptables rules are gone.\n" % (h, 10 + i, R.choice([16, 32, 64]), ", ".join(s for s, _ in R.sample(SERVICES, 3))))
    put("Servers/logs/%s.log" % h, "".join("%s %s %s[%d]: %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(NOW - 3600 * n)), h, R.choice(["sshd", "dockerd", "kernel", "systemd"]), R.randint(300, 9000), R.choice(["Started nightly backup", "link is up 1000 Mbps", "Accepted publickey for admin", "disk temperature 41 C", "container restarted", "Failed to reach 10.20.20.%d" % R.randint(10, 17)])) for n in range(3000, 0, -1)), 0.05)
put("Servers/scripts/backup.sh", "#!/bin/bash\n# Copies one service's data to the backup server.\nset -e\nrsync -a --delete \"/srv/$1/\" \"backup@10.20.20.17:/backups/$1/\"\n", 4)
put("Servers/scripts/backup-nas-daily.sh", "#!/bin/bash\nfor s in /srv/*; do /usr/local/bin/backup.sh \"$(basename \"$s\")\"; done\n", 9)
put("Servers/scripts/check_ports.py", "import socket\n\nAPI_TOKEN = \"dummy-token-1234\"\nPORTS = %s\n\nfor name, port in PORTS.items():\n    s = socket.socket()\n    s.settimeout(1)\n    print(name, 'open' if s.connect_ex(('10.20.20.10', port)) == 0 else 'closed')\n" % dict(SERVICES))
put("Servers/ansible/inventory.ini", "[servers]\n" + "\n".join("%s ansible_host=10.20.20.%d" % (h, 10 + i) for i, h in enumerate(HOSTS)))
put("Servers/terraform/main.tf", "variable \"db_password\" {\n  default = \"dummy-terraform-password\"\n}\nresource \"proxmox_vm\" \"lab\" {\n  name   = \"lab-vm\"\n  memory = 4096\n}\n")
put("Servers/grafana dashboard.json", json.dumps({"title": "Rack power", "panels": [{"title": "UPS load"}, {"title": "Room temperature"}]}, indent=1))

WORK = ["Moved %s to the second rack and relabelled its cables.", "Replaced a noisy fan in %s.", "Updated the firmware on %s; the first try failed.", "%s lost its link again, so I swapped the patch cable.", "Restored %s from backup to prove that it works.", "Added more memory to %s."]
for n in range(60):
    t = time.localtime(NOW - 86400 * 7 * n); port = R.choice(SERVICES)
    put("Notes/journal/%s.md" % time.strftime("%Y-%m-%d", t), "# %s\n\n%s\n\n%s is on port %d now.\n\nNext: read about %s.\n" % (time.strftime("%A, %B %d, %Y", t), " ".join(w % R.choice(HOSTS) for w in R.sample(WORK, 3)), port[0], port[1], R.choice(list(TOPICS))), 7 * n + .3)
put("Notes/shopping.csv", "item,price,bought\nSSD 1 TB,89,yes\nPatch panel 24 port,35,no\nRack shelf,28,yes\n"); put("Notes/bookmarks.html", "<html><head><title>Lab bookmarks</title></head><body><h1>Lab bookmarks</h1><p>Wiring diagrams and the UPS manual.</p></body></html>")
def scan(p):
    im = Image.new("RGB", (1240, 1754), "#fbfaf5"); d = ImageDraw.Draw(im)
    for i, l in enumerate(["Rack wiring notes", "Port 14 goes to the garage camera.", "The spare power supply is in the blue box.", "UPS battery replaced in March."]): d.text((120, 160 + i * 110), l, fill="#222", font=font(44 if i else 60))
    im.save(p, "PDF", resolution=150)
put("Notes/scanned wiring notes.pdf", scan, 20)
put("Manuals/UPS manual.pdf", pdf([["UPS manual", "Page %d of 12" % i] + wrap(R.choice(["Charge the battery for 8 hours before the first use.", "The alarm beeps every 10 seconds while running on battery.", "Replace the battery every 3 to 5 years.", "Do not plug a laser printer into the UPS."]) + " Section %d." % i) for i in range(1, 13)]))
def book(p):
    with zipfile.ZipFile(p, "w") as z:
        z.writestr("mimetype", "application/epub+zip"); z.writestr("META-INF/container.xml", '<container><rootfiles><rootfile full-path="b.opf"/></rootfiles></container>')
        z.writestr("b.opf", '<package><metadata><dc:title>The Small Rack</dc:title></metadata><manifest><item id="a" href="a.xhtml"/></manifest><spine><itemref idref="a"/></spine></package>')
        z.writestr("a.xhtml", "<html><body><h1>The Small Rack</h1><p>A quiet rack starts with slow fans and short cables.</p></body></html>")
put("Manuals/The Small Rack.epub", book)
for rel in ("Network/switches/sw01.cfg", "Docker/grafana/compose.yaml", "Notes/shopping.csv"):       # identical copies
    put("Backups/old copies/" + rel.split("/")[-1].replace(".", " - Copy.", 1), open(os.path.join(ROOT, rel), "rb").read(), 200)
def bundle(p):
    with zipfile.ZipFile(p, "w", zipfile.ZIP_DEFLATED) as z:
        for rel in made:
            if rel.startswith(("Network/", "Docker/")): z.write(os.path.join(ROOT, *rel.split("/")), rel)
put("Backups/config backup.zip", bundle, 30)
big = "".join("package %s-%d version %d.%d depends on lib%s\n" % (R.choice(HOSTS), n, n % 9, n % 13, R.choice(HOSTS)) for n in range(30000))
put("Manuals/package list.txt", big + "the vlan and the trunk are only mentioned here, at the end\n", 90)
print(len(made), "files in", ROOT)
