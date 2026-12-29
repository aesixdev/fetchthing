#!/bin/bash
# Installs or updates fetchthing on Unraid from the files next to this script. Nothing is downloaded.
# Run in Unraid's terminal:  bash /mnt/user/SHARE/fetchthing-unraid/install.sh
here="$(cd "$(dirname "$0")" && pwd)"
templates=/boot/config/plugins/dockerMan/templates-user
rebuild=/usr/local/emhttp/plugins/dynamix.docker.manager/scripts/rebuild_container
image=fetchthing:offline
stop() { echo; echo "Stopped: $1"; exit 1; }

[ -f /etc/unraid-version ] || stop "this isn't an Unraid server. On another system, use Docker with the settings listed in README.md."
[ "$(id -u)" = 0 ] || stop "run this as root, for example in Unraid's own terminal."
for f in fetchthing-image.tar.gz fetchthing.xml SHA256SUMS; do [ -f "$here/$f" ] || stop "$f is missing next to install.sh. Unpack the whole zip and try again."; done
docker info >/dev/null 2>&1 || stop "Docker isn't running. Start the array, then turn Docker on in Settings, Docker."

echo "Checking the files..."
(cd "$here" && sha256sum --quiet -c SHA256SUMS) || stop "a file is damaged. Copy the zip again."

old="$(docker images -q --no-trunc "$image")"
echo "Loading fetchthing into Docker. This takes a minute or two..."
docker load -q -i "$here/fetchthing-image.tar.gz" >/dev/null || stop "Docker couldn't load it. Is Docker's storage full? See Settings, Docker."
# One template only, under the name Unraid saves it with once it's filled in. A second one with the same container name
# would be picked instead during an update, and the password and port would be lost.
mine="$templates/my-fetchthing.xml"
mkdir -p "$templates"
if [ -f "$mine" ]; then sed -i -e "s#<Repository>.*</Repository>#<Repository>$image</Repository>#" \
  -e "s#<ExtraParams/>\|<ExtraParams></ExtraParams>#<ExtraParams>--restart unless-stopped</ExtraParams>#" "$mine"   # starts again after a crash
else cp "$here/fetchthing.xml" "$mine"; fi || stop "the template couldn't be saved on the boot drive."
new="$(docker images -q --no-trunc "$image")"

# Installed already from this kit: make the container again from the new version, with its saved settings.
if [ "$(docker inspect -f '{{.Config.Image}}' fetchthing 2>/dev/null)" = "$image" ]; then
  if [ "$(docker inspect -f '{{.Image}}' fetchthing)" = "$new" ]; then echo; echo "Done: this version is already installed."; exit 0; fi
  settings() { docker inspect -f '{{range .Config.Env}}{{println .}}{{end}}{{range .HostConfig.Binds}}bind {{println .}}{{end}}{{json .HostConfig.PortBindings}}' fetchthing 2>/dev/null \
    | grep -E '^(ADMIN_PASSWORD|OVERVIEW|OLLAMA_URL|REINDEX_MINUTES)=|^bind |^\{' | sort | sha256sum; }
  before="$(settings)"
  running="$(docker inspect -f '{{.State.Running}}' fetchthing)"
  echo "Updating the installed fetchthing..."
  "$rebuild" fetchthing >/dev/null 2>&1
  [ "$(docker inspect -f '{{.Image}}' fetchthing 2>/dev/null)" = "$new" ] || stop "the update didn't finish. Open the Docker tab, click fetchthing, Edit, then Apply. Your settings are kept."
  [ "$(settings)" = "$before" ] || { docker stop fetchthing >/dev/null; stop "fetchthing's settings changed during the update, so it was turned off. Docker tab, click fetchthing, Edit: check the password, port and folder, then Apply."; }
  [ "$running" = true ] && docker start fetchthing >/dev/null
  [ -n "$old" ] && [ "$old" != "$new" ] && docker rmi "$old" >/dev/null 2>&1
  echo; echo "Done: fetchthing is updated. Your settings, tags and index are kept."
  exit 0
fi
echo
echo "Done. Now finish in Unraid's web page:"
echo "  1. Docker tab, Add Container"
echo "  2. Template: choose fetchthing"
echo "  3. Fill in \"Files to search\" and \"Manage password\", then Apply"
echo "  4. Docker tab, click fetchthing's icon, WebUI. Log in with any username and that password."
echo "  5. Turn on Autostart next to it, so it comes back when the server restarts."
