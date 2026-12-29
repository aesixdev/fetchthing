#!/bin/bash
# Makes release/fetchthing-unraid-offline.zip: the image, the template, install.sh and README.md for an Unraid server without internet.
set -e; cd "$(dirname "$0")/.."; out=release/fetchthing-unraid; rm -rf "$out"; mkdir -p "$out"
docker build -q -t fetchthing:offline . >/dev/null
docker save fetchthing:offline | gzip -6 > "$out/fetchthing-image.tar.gz"
[ ! -f public/LICENSE ] || cp public/LICENSE "$out/"; [ ! -f LICENSE ] || cp LICENSE "$out/"
cp unraid/offline/install.sh unraid/offline/README.md "$out/"
python3 - "$out/fetchthing.xml" <<'P'
import re, sys
s = open("unraid/fetchthing.xml").read()
s = re.sub(r"<!-- Before publishing.*?-->\n", "", s)
s = re.sub(r"<Repository>.*?</Repository>", "<Repository>fetchthing:offline</Repository>", s)
s = re.sub(r"  <(Registry|Support|Project|Icon)>.*?</\1>\n", "", s)
assert "OWNER" not in s; open(sys.argv[1], "w").write(s)
P
(cd "$out" && sha256sum fetchthing-image.tar.gz fetchthing.xml install.sh README.md > SHA256SUMS)
(cd release && rm -f fetchthing-unraid-offline.zip && zip -q -r -0 fetchthing-unraid-offline.zip fetchthing-unraid)
ls -la release/fetchthing-unraid-offline.zip
