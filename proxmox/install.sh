#!/bin/bash
# Makes a small VM on a Proxmox server with fetchthing in it. Run in the Proxmox shell, as root:
#   bash -c "$(curl -fsSL https://raw.githubusercontent.com/aesixdev/fetchthing/main/proxmox/install.sh)"
# It only adds one VM. Nothing else on the server is changed. To choose something yourself, add it at the end
# after "--", for example:  bash -c "$(curl ...)" -- --storage local-zfs --vlan 20
set -u -o pipefail

usage() { cat <<'E'
Options (each has a sensible default):
  --id N            VM number (the next free one)
  --name NAME       VM name (fetchthing)
  --storage NAME    where its disk goes (the one with the most free space)
  --bridge NAME     network bridge (vmbr0, or the first one)
  --vlan N          VLAN tag (none)
  --ip ADDRESS/BITS --gateway ADDRESS [--dns ADDRESS]   fixed address (default: automatic, from your router)
  --cores N         processor cores (up to 4)
  --memory MB       memory (4096)
  --disk GB         disk (32)
  --image NAME      fetchthing image (ghcr.io/aesixdev/fetchthing:latest)
  --yes             don't ask, just go
E
}

say()  { printf '%s\n' "$*"; }
fail() { printf '\nStopped: %s\n' "$*" >&2; exit 1; }

id="" name=fetchthing storage="" bridge="" vlan="" ip="" gateway="" dns="" cores="" memory=4096 disk=32 yes=""
image=ghcr.io/aesixdev/fetchthing:latest
while [ $# -gt 0 ]; do
  case "$1" in
    --id|--name|--storage|--bridge|--vlan|--ip|--gateway|--dns|--cores|--memory|--disk|--image)
      [ $# -ge 2 ] || fail "$1 needs a value."
      printf -v "${1#--}" '%s' "$2"; shift 2;;
    --yes) yes=1; shift;;
    --) shift;;
    -h|--help) usage; exit 0;;
    *) usage; fail "unknown option $1";;
  esac
done

# ---------------------------------------------------------------- checks
command -v qm >/dev/null && command -v pveversion >/dev/null || fail "this isn't a Proxmox VE server."
[ "$(id -u)" = 0 ] || fail "run this as root."
[ "$(dpkg --print-architecture)" = amd64 ] || fail "fetchthing's image is for Intel and AMD servers."
major="$(pveversion | sed -E 's#^pve-manager/([0-9]+).*#\1#')"
[ "$major" -ge 8 ] 2>/dev/null || fail "this needs Proxmox VE 8 or newer."
command -v genisoimage >/dev/null || fail "genisoimage is missing (it normally comes with Proxmox)."
for v in vlan cores memory disk id; do
  case "${!v}" in *[!0-9]*) fail "--$v must be a number.";; esac
done
case "$name" in ""|-*|*-|*[!A-Za-z0-9-]*) fail "--name can have letters, numbers and dashes.";; esac
case "$image" in *[!A-Za-z0-9._:/@-]*) fail "that isn't an image name.";; esac
[ "$memory" -ge 2048 ] || fail "give it at least 2048 MB of memory."
[ "$disk" -ge 10 ] || fail "give it a disk of at least 10 GB."
if [ -n "$ip" ]; then
  [[ "$ip" =~ ^[0-9]+(\.[0-9]+){3}/[0-9]+$ ]] || fail "--ip needs an address like 192.168.1.50/24."
  [[ "$gateway" =~ ^[0-9]+(\.[0-9]+){3}$ ]] || fail "--ip also needs --gateway, such as 192.168.1.1."
  dns="${dns:-$gateway}"; [[ "$dns" =~ ^[0-9]+(\.[0-9]+){3}$ ]] || fail "--dns needs an address."
fi
if [ -z "$id" ]; then id="$(pvesh get /cluster/nextid)" || fail "couldn't get a free VM number."
elif ! pvesh get /cluster/nextid --vmid "$id" >/dev/null 2>&1; then fail "number $id is already used."; fi

stores="$(pvesm status --content images 2>/dev/null | awk 'NR > 1 && $3 == "active" {print $6, $1}' | sort -rn)"
[ -n "$stores" ] || fail "no storage here can hold VM disks."
[ -n "$storage" ] || storage="$(head -1 <<<"$stores" | cut -d' ' -f2)"
free="$(awk -v s="$storage" '$2 == s {print int($1 / 1048576)}' <<<"$stores")"
[ -n "$free" ] || fail "storage \"$storage\" isn't there, or can't hold VM disks. Choose from: $(cut -d' ' -f2 <<<"$stores" | xargs)"
[ "$free" -ge 6 ] || fail "storage \"$storage\" has only $free GB free."
bridges="$(ls -d /sys/class/net/*/bridge 2>/dev/null | cut -d/ -f5 | grep -vE '^(fwbr|docker|br-)')"
[ -n "$bridge" ] || bridge="$(grep -x vmbr0 <<<"$bridges" || head -1 <<<"$bridges")"
[ -n "$bridge" ] || fail "no network bridge found."
[ -d "/sys/class/net/$bridge" ] || fail "network bridge \"$bridge\" isn't there. Choose from: $(xargs <<<"$bridges")"
most="$(nproc)"; [ -n "$cores" ] || cores=$((most < 4 ? most : 4))

say
say "fetchthing for Proxmox. This adds one VM and changes nothing else:"
say
say "  VM        $id, \"$name\""
say "  Size      $cores cores, $memory MB memory, $disk GB disk (grows as it's used on most storage)"
say "  Storage   $storage ($free GB free)"
say "  Network   $bridge${vlan:+, VLAN $vlan}, ${ip:-automatic address}"
say
if [ -z "$yes" ]; then
  [ -r /dev/tty ] && { : < /dev/tty; } 2>/dev/null || fail "add --yes to go ahead without being asked."
  read -r -p "Go ahead? Enter = yes, n = no (--help lists the options): " answer < /dev/tty || fail "no answer."
  case "$answer" in ""|y|Y|yes) ;; *) say "Nothing was changed."; exit 0;; esac
fi

# ---------------------------------------------------------------- the VM's system: Debian's own cloud image
work="$(mktemp -d /var/tmp/fetchthing.XXXXXX)"; made=""
cleanup() {
  rm -rf "$work"
  if [ "$made" = 1 ]; then say "Removing the unfinished VM $id."; qm stop "$id" >/dev/null 2>&1; qm destroy "$id" --purge >/dev/null 2>&1; fi
}
trap cleanup EXIT; trap 'exit 130' INT TERM
base=https://cloud.debian.org/images/cloud/trixie/latest file=debian-13-genericcloud-amd64.qcow2
say "1/4  Downloading Debian (about 330 MB)..."
curl -fsSL -o "$work/SHA512SUMS" "$base/SHA512SUMS" || fail "couldn't reach cloud.debian.org. Does this server have internet?"
curl -fL --progress-bar -o "$work/$file" "$base/$file" || fail "the download broke off. Try again."
(cd "$work" && grep " $file\$" SHA512SUMS | sha512sum -c --quiet) || fail "the download is damaged. Try again."

password="$(head -c 400 /dev/urandom | LC_ALL=C tr -dc 'a-hjkmnp-z2-9' | cut -c1-14)"
hash="$(openssl passwd -6 "$password")"
cat > "$work/meta-data" <<E
instance-id: fetchthing-$id-$(date +%s)
local-hostname: $name
E
{ echo "version: 2"; echo "ethernets:"; echo "  lan:"; echo "    match: {name: \"e*\"}"
  if [ -n "$ip" ]; then echo "    addresses: [$ip]"; echo "    routes: [{to: 0.0.0.0/0, via: $gateway}]"; echo "    nameservers: {addresses: [$dns]}"
  else echo "    dhcp4: true"; fi; } > "$work/network-config"
cat > "$work/user-data" <<E
#cloud-config
users:
  - name: fetchthing
    gecos: fetchthing
    shell: /bin/bash
    groups: [sudo]
    lock_passwd: false
    passwd: "$hash"
ssh_pwauth: false
timezone: $(cat /etc/timezone 2>/dev/null || timedatectl show -p Timezone --value)
package_update: true
apt:
  conf: 'APT::Install-Recommends "false";'
packages: [qemu-guest-agent, docker.io, docker-cli, docker-compose, unattended-upgrades]
write_files:
  - path: /etc/issue
    content: |
      fetchthing: open http://\4 in a browser
      Log in here as "fetchthing" only to look after this VM.

  - path: /srv/fetchthing/docker-compose.yml
    content: |
      services:
        fetchthing:
          container_name: fetchthing
          image: $image
          restart: unless-stopped
          ports: ["80:8080"]
          volumes:
            - ./docs:/docs:ro
            - ./uploads:/uploads
            - ./inbox:/inbox
            - ./data:/data
            - /etc/localtime:/etc/localtime:ro
          environment:
            REINDEX_MINUTES: "15"
            FILES_FROM: shares
  - path: /usr/local/bin/fetchthing
    permissions: "0755"
    content: |
      #!/bin/bash
      # Looks after fetchthing in this VM.
      [ "\$(id -u)" = 0 ] || exec sudo "\$0" "\$@"
      cd /srv/fetchthing || exit 1
      case "\$1" in
        update) docker compose pull -q && docker compose up -d && docker image prune -f >/dev/null && echo "fetchthing is up to date.";;
        code)   docker logs fetchthing 2>&1 | sed -n 's/.*Setup code: //p' | tail -1;;
        logs)   docker logs --tail 100 fetchthing;;
        restart) docker compose restart;;
        *) echo "fetchthing update | code | logs | restart"; echo "code: the setup code, for the first time you open it";;
      esac
runcmd:
  - systemctl enable --now qemu-guest-agent docker
  - mkdir -p /srv/fetchthing/docs /srv/fetchthing/uploads /srv/fetchthing/inbox /srv/fetchthing/data
  - cd /srv/fetchthing && for i in 1 2 3 4 5; do docker compose up -d && break; sleep 10; done
E
genisoimage -quiet -output "$work/seed.iso" -volid cidata -joliet -rock "$work/user-data" "$work/meta-data" "$work/network-config" || fail "couldn't prepare the VM's settings."

say "2/4  Making the VM..."
log="$work/qm.log"
qm create "$id" --name "$name" --ostype l26 --cpu x86-64-v2-AES --cores "$cores" --memory "$memory" --agent enabled=1 --onboot 1 \
  --scsihw virtio-scsi-single --net0 "virtio,bridge=$bridge${vlan:+,tag=$vlan}" --serial0 socket --vga std --tags fetchthing \
  --description "fetchthing: search your own files. https://github.com/aesixdev/fetchthing" >"$log" 2>&1 || { cat "$log"; fail "Proxmox couldn't make the VM."; }
made=1
qm set "$id" --scsi0 "$storage:0,import-from=$work/$file,discard=on,iothread=1" --boot order=scsi0 >"$log" 2>&1 \
  && qm resize "$id" scsi0 "${disk}G" >>"$log" 2>&1 \
  && qm set "$id" --scsi1 "$storage:0,import-from=$work/seed.iso" >>"$log" 2>&1 || { tail -5 "$log"; fail "Proxmox couldn't make its disk on \"$storage\"."; }
qm start "$id" >"$log" 2>&1 || { tail -5 "$log"; fail "the VM didn't start. Is virtualization (VT-x or AMD-V) on in the server's BIOS?"; }
made=0                      # from here on it's kept, whatever happens

# ---------------------------------------------------------------- wait for it
inside() { qm guest exec "$id" --timeout 20 -- "$@" 2>/dev/null | perl -MJSON -0777 -ne 'my $r = eval { decode_json($_) } or exit 1; print $r->{"out-data"} // ""; exit($r->{exitcode} // 1)'; }
address() { qm guest cmd "$id" network-get-interfaces 2>/dev/null | perl -MJSON -0777 -ne 'my $r = eval { decode_json($_) } or exit; for my $i (@$r) { next unless $i->{name} =~ /^e/; for my $a (@{$i->{"ip-addresses"} // []}) { if ($a->{"ip-address-type"} eq "ipv4") { print $a->{"ip-address"}; exit } } }'; }
say "3/4  Debian is starting and installing Docker (2 to 5 minutes)..."
at="" code="" started=$SECONDS shown=""
while [ $((SECONDS - started)) -lt 1200 ]; do
  sleep 5
  [ -n "$at" ] || at="$(address)"
  [ -n "$at" ] || continue
  [ -n "$shown" ] || { say "4/4  Downloading and starting fetchthing..."; shown=1; }
  if curl -fsS -m 5 -o /dev/null "http://$at/setup" 2>/dev/null; then code="$(inside fetchthing code)"; [ -n "$code" ] && break; fi
  [ -n "$(inside docker ps -q -f name=fetchthing)" ] && code="$(inside fetchthing code)" && [ -n "$code" ] && break
done
code="$(tr -dc 'A-Z0-9' <<<"$code")"
say
if [ -z "$code" ]; then
  say "The VM is running${at:+ at $at}, but fetchthing isn't ready yet. It may just need more time: a slow connection, for example."
  say "To see what it's doing: Proxmox, VM $id, Console. Log in as \"fetchthing\" with the password $password and run: sudo cloud-init status --long"
  exit 1
fi
say "fetchthing is ready."
say
say "  Open        http://$at"
say "  Setup code  $code"
say
say "Then add your file server in Manage, Network shares."
say
say "For looking after the VM (not needed for searching):"
say "  Update      qm guest exec $id --timeout 600 -- fetchthing update"
say "  Console     Proxmox, VM $id, Console: user fetchthing, password $password"
say "              Write the password down: it isn't shown again."
