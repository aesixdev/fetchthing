<p align="center"><picture><source media="(prefers-color-scheme: dark)" srcset="static/logo/logo-on-dark.svg"><img src="static/logo/logo.svg" alt="fetchthing" height="64"></picture></p>

<p align="center">Search your own files like the web.</p>

fetchthing is a search engine for your server. It reads your notes, configs, manuals, PDFs, Office files, code, ebooks and zips, and opens each result at the page that matches, with your words highlighted.

![Search results](screenshots/results.png)

- **Private.** It runs on your own machine. There's no account and nothing is sent anywhere.
- **Read-only.** Your files are never changed.
- **Finds what's inside:** scanned pages (OCR), slides, spreadsheets, files in zips, and the pictures in documents.
- **Knows homelab files:** compose files, `.env`, systemd units, Caddyfiles, and network configs. Try `192.168.1.*` or `type:yaml`.
- **Can hide secrets.** Passwords and keys it recognizes in configs are kept out of search. It can miss some.
- **Optional AI overview** from your own [Ollama](https://ollama.com) server. Off by default.

## Install

**Docker Compose:** save [docker-compose.yml](docker-compose.yml), change `./docs` to the folder you want to search, and run:

```
docker compose up -d
```

Open http://localhost:8080 and answer the few questions on the setup page. If it asks for a setup code, it's in the log: `docker compose logs fetchthing`.

**Unraid:** put [unraid/fetchthing.xml](unraid/fetchthing.xml) in `/boot/config/plugins/dockerMan/templates-user/`, then choose it under **Docker → Add Container → Template**. For a server without internet, `unraid/make_offline.sh` makes a zip with everything in it.

**Proxmox:** paste this into the Proxmox shell (your server, then **Shell**):

```
bash -c "$(curl -fsSL https://raw.githubusercontent.com/aesixdev/fetchthing/main/proxmox/install.sh)"
```

It adds a small Debian VM with fetchthing in it and changes nothing else, then shows the address and the setup code. Add your file server or NAS on the **Network shares** page (Windows and Samba shares). To choose the storage, VLAN, a fixed address or the size, add options at the end, such as `-- --storage local-zfs --vlan 20`. `-- --help` lists them all.

The published image is for Intel and AMD computers.

## Keep it on your own network

Anyone who can open the page can search the files you gave it. The password only protects the setup and Manage pages. Don't put it on the internet; use a VPN.

## Searching

| Type | To find |
| --- | --- |
| `backup nas` | files with both words, or other forms of them |
| `"native vlan"` | exactly these words, in this order |
| `vlan -guest` | leave a word out |
| `caddy OR nginx` | either one |
| `type:pdf` `intitle:switch` `site:Network` | by type, name or folder |
| `after:2026-01-01` | by date |

Everything else, including every setting, is in the **[guide](GUIDE.md)**.

![Home page](screenshots/home.png)

## Building and testing

```
docker build -t fetchthing .
docker run --rm -v "$PWD:/app:ro" fetchthing python tests/operators.py
```

Each file in `tests` is run on its own. `documents.py`, `search_edge_cases.py` and the `browser_` ones need a running server.

## Third-party parts

fetchthing includes [docx-preview](https://github.com/VolodymyrBaydalka/docxjs), [JSZip](https://github.com/Stuk/jszip), [pptx-renderer](https://github.com/aiden0z/pptx-renderer) and the [Instrument Sans](https://github.com/Instrument/instrument-sans) font. Their licenses are in `static/vendor/office` and `static/fonts`. The Docker image also downloads [PDF.js](https://github.com/mozilla/pdf.js) and Tesseract.

## AI disclaimer

Much of fetchthing, including its code, tests and documentation, was written with the help of AI (Anthropic's Claude). It's tested, but it can still have mistakes, including in what it finds, what it hides, and what the optional AI overview says. Keep backups, and check anything important against the original file. Use at your own risk.

## License

Copyright (C) 2026 aesixdev. fetchthing is free software under the [GNU Affero General Public License v3.0](LICENSE): you may use, change and share it, and if you share a changed version or let others use one over a network, you must offer them its source code too. It comes without any warranty.
