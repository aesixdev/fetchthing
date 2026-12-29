# fetchthing guide

Search everything on your server from one box. fetchthing indexes your files (notes, configs, compose files, manuals, PDFs, Office documents, code, ebooks and zips), gives you a Google-style search page, and opens each result at the most relevant spot with your search terms highlighted.

- **Runs on your own machine.** Nothing is sent anywhere, and there's no account to make.
- **Reads your files, never changes them.** Folders, uploads and network shares (SMB).
- **Keeps passwords out of search.** API keys, passwords, private keys and tokens in your configs are hidden, on by default. See [Hide secrets](#hide-secrets).
- **Knows homelab files:** `.env`, `Dockerfile`, `Caddyfile`, systemd units, Terraform, WireGuard and Cisco-style configs. IP addresses are searchable, and MAC addresses are found however they're written.

Anyone who can open the page can search, so keep it on your own network or behind a VPN.

## Run it

```
docker compose up -d --build
```

This works on Windows, macOS (Intel and Apple Silicon) and Linux, wherever Docker runs. Then open http://localhost:8080. Put files in `./docs`. New, changed and deleted files are picked up within a few seconds. As a backup, it also checks for changes every 60 minutes (set by `REINDEX_MINUTES`), because network shares often don't report changes. If you search a file server, lower it to something like 5 or 10. To force a rescan right away, run `docker compose restart`.

The first time, fetchthing opens a short **setup page**: a Manage password, a look at the files it found, and starting as new or from a backup. If `ADMIN_PASSWORD` is set, log in with that. If not, the page asks for the setup code in the container's log, so nobody else on your network can claim it first. Set `SKIP_SETUP=1` to go without the page. An install that already has an index never sees it.

`unraid/fetchthing.xml` is the template for Unraid's **Docker → Add Container** form.

## Homelab or education

**Manage → Overview → Used for** changes the wording and the examples. Set the starting choice with `USED_FOR=education` in `docker-compose.yml`.

- **Homelab** (the default): your top-level folders are called *collections*, such as `Network`, `Media` or `Manuals`.
- **Education:** they're called *classes*, the examples are about coursework, and teaching notes in slides ("Ask the class...") aren't used as answers.

Files, searches and settings are the same in both, and you can switch at any time. This README says *collection*.

## Images

Click **Images** under the search box, or the **Images** button on the home page, to search the pictures inside your documents: topology diagrams, screenshots, charts and tables in slides, Word files and PDFs. It works like an image search engine:

- Pictures are found by the words around them: their slide's title, text and speaker notes, the paragraphs and heading next to them in a document, their alt text, and the document's name, folder and tags. Searching `topology` finds the lab topologies; `spanning tree` finds the diagrams on STP slides.
- Click a picture to see it larger with where it came from. **Open slide** opens the document at that slide or page. **Full size** shows the picture on its own. Use ← → to step through them and Esc to close.
- `/folder`, `type:pdf`, `-word` and `"phrases"` work here too.
- Normal results show a row of matching pictures at the top when there are some.
- Left out on purpose: icons and bullets (smaller than 96 px), and logos and backgrounds (the same picture on many slides of one deck, or in 4 or more documents). Each picture is shown once, even if it's in several files.
- Pictures are read in the background after a document is indexed, about 2 minutes for a few dozen slide decks. Pictures in old `.doc` files need LibreOffice for this. Scanned PDF pages and vector drawings (EMF/WMF) aren't included.
- Only copies are stored, in the data folder. Your documents are never changed.

## Inbox: add files without sorting them yourself

Drop files, whole folders or .zip files into `./inbox`. Within a few seconds each one is:

1. **Checked for copies.** If you already have the exact same file (even under another name), it isn't added again.
2. **Matched to a collection.** fetchthing compares its text and its filename with the documents you already have, and picks the collection (top-level folder) it's most like, plus the subfolder (`labs`, `slides`…) where files like it live.
3. **Moved** to `uploads/<collection>/<subfolder>/`. It's searchable within seconds and counts as part of that collection: `/folder`, folder tags and Browse all include it. Your `docs` folder stays read-only.

Zips are unpacked into a folder named after the zip. `Router manuals.zip` becomes `uploads/<collection>/Router manuals/`. If fetchthing can't tell which collection something belongs to, it goes to `uploads/Unsorted`. Files it can't search (installers, Packet Tracer files, a zip that held some of those) are moved to `inbox/Not searchable`. Nothing is ever deleted except an exact copy of something you already have.

Downloads that are still running (`.crdownload`, `.part`) are left alone until they finish.

**Manage → Inbox** lists what happened to each file and why. If something went to the wrong place, type the right collection (or `Collection/folder`) and click **Move**. Sorting learns from where your files are, so moved files make the next guess better.

**A new collection:** its first file has nothing to match yet, so it goes to Unsorted. Move it to the new collection's name (for example `Network/switches`). Files after that are matched to it.

**Getting files from your laptop to the inbox** (when fetchthing runs on another machine), easiest first:

- **Download straight into it.** Share the server's `inbox` folder on your network (Samba on Linux, or a shared folder on Windows), map it as a drive on your laptop, and set your browser to ask where to save each download, or save everything there.
- **Syncthing** (free, any OS): sync a folder on your laptop, such as `Downloads/fetchthing`, with the server's `inbox`. Anything saved there shows up in fetchthing a few seconds later, even if you saved it while away from home.
- **Upload page:** leave the folder box empty and keep **Sort into the right collection for me** ticked.

`INBOX_CONFIDENCE` (default `0.4`) sets how sure it must be before choosing a collection. Raise it to send more files to Unsorted, lower it to send fewer.

## Scan notes: photos of paper become PDFs

Click **Scan notes** on the home page (it's also a tab under Manage). On your phone, open fetchthing in the browser, tap **Take photo** for each page of your notebook, handout or whiteboard, and tap **Save as PDF**. For each photo, fetchthing:

1. finds the page and its four corners (tap a page to drag the corners if it got them wrong),
2. straightens it, as if it was scanned from straight above,
3. cleans it up: evens out shadows, whitens the paper, darkens the writing. Pick **Color** to keep pen and highlighter colors, or **Photo** to leave it as taken.

The **name** you give it is how you find it: search matches the name, the collection and folder it's in, and its tags. So name it after what's in it ("Rack wiring, front and back"), not the date. Type a collection (or `Collection/folder`) in **Save to**, or leave it empty and the inbox picks the collection from the name.

The text on the pages isn't read, because OCR mostly can't read handwriting and would fill your search results with nonsense. For typed handouts, tick **Read printed text too** and the PDF becomes searchable by its contents as well. To read photos given to Upload or the inbox, set `SCAN_OCR=1`. Pages can be turned, reordered and removed before saving. Unsaved pages survive the phone reloading the tab and are cleared after 3 days.

Photos also work without the Scan notes page, with the page found and cleaned automatically:
- **Upload:** photos picked together become one PDF; a folder of photos becomes one PDF named after the folder, so name the folder after what's in it.
- **Inbox:** drop in a photo, a folder of photos (pages in filename order), or a zip of them. The photos are kept in `inbox/Photos used`.

iPhone `.heic` photos work too. Tips: lay the page flat on a darker surface and keep your shadow off it. It's fine if the page fills the whole photo.

To use it from your phone, both need to be on the same network (open `http://<server IP>:8080`). Away from home, a VPN such as Tailscale lets you reach it without opening it to the internet.

## Colors for code and configs

Code and config files open with colors, like in a code editor: Python, shell, PowerShell, JavaScript, SQL, YAML, JSON, Markdown and about 500 more (by [Pygments](https://pygments.org)). Cisco-style device configs and `show` output get their own colors (comments, `interface` blocks, interface names, IP and MAC addresses), whatever the file is called, so `R1-running-config.txt` is colored too. Plain `.txt`, `.log` and `.csv` files stay plain, and so do files over 1.5 MB. Your search words are still highlighted on top.

## Zips

A `.zip` in your documents or uploads is searchable as it is, without unpacking it: the names of the files in it, and the text of every file inside that fetchthing can read (configs, scripts, notes, PDFs, Word, slides, spreadsheets). A result is the file inside that matched ("S1.cfg", in *Week 6 labs.zip*), and clicking it opens that file in the normal viewer, with your search words highlighted; PDFs open in the PDF viewer. When other files in the same zip match too, they're listed under it ("Also matching in this zip: app.py, README.md"), best first, up to six. Click the zip's name to see everything in it: each file's text can be expanded right there, pictures open in the browser, and every file has its own **Download**. Files it can't read inside (Packet Tracer, programs, password-protected files) are still found by name. Zips are under **Type → Zips** in the filters.

Up to `ZIP_MAX_FILES` files (2000) are listed from one zip, and files inside bigger than `ZIP_READ_MB` (50) are found by name only. A zip dropped into the **inbox** is still unpacked and filed, as before.

## Documents tab

Next to **All** and **Images**, **Documents** shows whole documents, like Google's Books tab. There's one card per document,
with a cover (page 1 of a PDF, or of an Office file's preview; text and code files are drawn as a sheet of paper with
their first lines), where it is (collection › folder), its type, number of pages or slides, size and date, and the best
passage. **Matches on 7 pages: 2 7 8 …** links straight to each page inside it that matches; a zip lists its matching
files instead. Above the cards: collection, folder, type, when it changed, and **Sorted by relevance / by date**. Covers are made the first time they're shown (about 0.1 s each) and kept in
`/data/covers`; they're deleted with the file, like previews. A PowerPoint or Word file uses the small picture of page 1 that Office saved in it, if there is one. Otherwise it shows the paper
sheet until its preview has been made.

## Commands

Type `/` in the search box for the commands, then pick one with the arrow keys and Enter (or Tab), or click it. Type more after the `/` to narrow the list: `/fo` is `/folder`.

| Command | What it does |
|---|---|
| `/folder` | Search in one collection or folder. Shows your collections and the folders inside them; type to narrow the list (`/folder wire`). |
| `/type` | Only one kind of file: slides, PDFs, Word, spreadsheets, web pages, text and code, zips |
| `/new` | Only files changed in the past week, month or year |
| `/documents` | Search on the **Documents** tab: whole documents, with covers |
| `/images` | Search the pictures in your slides and PDFs |
| `/open` | Open the best match straight away, without the results page |
| `/facts` | A topic card: `/facts` then `hsrp` is the same as searching `hsrp facts` |
| `/commands` | The commands used for a topic: `/commands` then `dhcp snooping` |
| `/compare` | Two things side by side: `/compare` then `hsrp vrrp` is the same as `hsrp vs vrrp` |
| `/help` | How to use fetchthing: opens the help page (also at `/help`, and **Help** on the home and results pages) |

Each choice becomes a chip at the start of the box ("IN Multilayer Switching 001"); then type what to search for, with suggestions as usual. `/folder`, `/type` and `/new` can be combined, and work without any words: press Enter to list the files. Click × on a chip, or press Backspace in an empty box, to remove it. On the results page the chips show what the search is narrowed to, and removing one searches again without it.

## Did you mean, suggestions and filters

- **Did you mean.** A word that isn't in any of your documents but is a typo or two away from one that is gets a suggestion: "spaning tree" → *Did you mean: spanning tree*. If the search found nothing at all, or found only some of its words while the corrected one finds them all (a typo next to "hsrp" would otherwise show every HSRP page), the corrected one is shown straight away, with a link to search for what you typed instead. Words typed together are split when both halves are common words in your documents ("spanning" + "tree", "module" + "14"), even if the run-together form is in a file or two, as long as the two-word form is in at least ten times as many. Full-width and look-alike characters are read as plain ones. Fixes never just cut letters off a word's ends ("iptables" is not "tables"). The Documents tab does the same. Suggestions come from your own documents' words, so class terms like "EtherChannel" are never "corrected".
- **Suggestions while typing.** Past searches that found something, the names of things in your documents (acronyms and what they stand for), then words that complete what you're typing. Use the arrow keys or tap one.
- **Filters.** Click **Tools** above the results for the menus: the collection, the folder inside it, the type of file (slides, PDFs, Word…), when it last changed, each with how many results it has, and the order. Choosing one keeps the others.

## Search operators

| Type | What it finds |
|---|---|
| `"native vlan"` | exactly that phrase |
| `vlan -lab` | leaves out files with that word |
| `vlan OR trunk` | either one. `OR` has to be in capitals, and it joins only the words next to it: `switch vlan OR trunk` needs "switch" and one of the other two |
| `192.168.1.*`, `Gi1/0/*`, `jour*`, `*tables`, `backup*.sh` | a star stands for whatever comes there |
| `type:pdf` (or `filetype:pdf`, `ext:pdf`, `*.pdf`) | one type of file. Use it more than once for several types |
| `intitle:backup` | the word is in the file's name; `inurl:backup` looks at its folders' names too |
| `site:Network/switches` | in that folder, starting from the collection |
| `daterange:2026-12-01..2026-12-24` | changed on those days or between them. Leave one end out for no limit |
| `after:2026-12-24`, `before:2026-12-25` | changed since the start of that day; changed before it. `2026-12`, `2026` and `12/25/2026` work as dates too |

A minus works with these too, except the dates: `-type:log`, `-intitle:old`, `-site:shares`. Types, folders and dates don't need
any words: `after:2026-12-24` lists everything changed since then, newest first. Quote names with spaces: `site:"My notes"`.

Dates can also be chosen under **Tools → Any time**, and **Best match → Newest first** puts the latest changes at the top. Days start at
midnight in the server's time zone (`TZ` in `docker-compose.yml`).

Stars follow the index, which holds whole words: `*tables` tries the words in your documents that end that way (the 60 most common
ones), and with a star in the middle the two parts only have to be close together.

## Synonyms

**Manage → Pinned & synonyms → Synonyms**: words or phrases that mean the same in your documents, such as `port channel, etherchannel, lag` or `l2, layer 2`. Searching for any of them finds them all, and highlights them all. Acronyms that your documents spell out, like "Hot Standby Router Protocol (HSRP)", are learned without this.

## Search reports

**Manage → Reports** shows what's been searched for in the past week, month or year: the top searches, the ones that **found nothing** (with one-click *Add synonym* and *Pin a result*), and the ones that found only one or two. Only the search, the class it was in and how many results it found are kept, not who searched; a search repeated within a minute (a reload, the next page) counts once. **Clear the search log** starts over. Set `SEARCH_LOG=0` to keep nothing (suggestions then come from your documents only).

## Topic cards

Add a word like **facts**, **stats**, **info**, **overview**, **summary** or **cheat sheet** to a topic ("hsrp facts", "ipv6 stats", "stp summary") and a card about it is shown above the results, put together from your documents:

- what it stands for, and a sentence saying what it is (when a document has one)
- **key facts**: statements with numbers, defaults, standards, ports and timers ("By default, HSRP uses a 3-second hello timer and a 10-second hold timer"), each linked to the slide or page it's from
- **commands** used with it, from the slides, labs and notes; click one to search for it
- **related** topics often mentioned with it, and the documents it came from

"…**commands**" ("dhcp snooping commands") lists the commands first; "…**defaults**" or "…**timers**" keeps only facts about defaults. Every line is quoted from your documents, not written by fetchthing; lab steps, exercise lists and lines about something else ("Unlike HSRP, VRRP…") are left out. When too little is found, there's no card and the search runs as typed. The results below are for the topic itself. The same Settings switch as the answer box turns cards off; the JSON API has them as `card`.

## Comparisons

"**hsrp vs vrrp**", "compare lacp and pagp", "difference between stp and rstp": the two side by side, from your documents. A table of what can be read off them for each (standard, multicast address, port, default priority, preemption, hello/hold timers, MAC address, group range, modes), where each value links to the sentence and slide it was read from; the sentences that contrast the two ("Unlike HSRP, preemption is enabled by default in VRRP"); and each one's key facts and commands. A value is only used when the sentence is about that topic, not just mentioning it. The JSON API has it as `comparison`.

## The answer box

For a question ("what is a native VLAN", "how does DHCP snooping work") or a search of two or more words, the passage from your documents that best answers it is shown above the results, like a featured snippet, with the document and slide or page it's from. Click it to open the document right there. fetchthing picks it from the pages and slides of the top results: it must contain every word searched for (or its acronym or spelled-out form), and passages that explain in sentences beat headings, commands and output. For "what is X", a passage that starts by saying what X is wins. Teaching notes ("Tell the class…") and page headers and footers are skipped. When nothing answers well, no box is shown.

Words like "what", "is", "the" and "how" are left out of a search when it has other words, so asking a question finds the same documents as the keywords would. Put them in quotes to search for them.

Each person can turn the box off in **Settings**. The JSON API includes it as `answer`.

## AI overview

A short answer written by an AI model that runs on your own server, from your own documents only. It's shown above the answer box. A question ("what are the hsrp timers", "how does dhcp snooping work?") or a search of three or more words gets one straight away; other searches get an **AI overview** button next to **Tools**. The results never wait for it: it fills in a few seconds after the page loads.

- **Only your documents.** fetchthing picks the best-matching pages and slides of the top results and gives the model those, numbered. The model is told to use only them, and to say so when they don't answer the question. Then no overview is shown.
- **Every sentence is linked.** The small numbers after each sentence open the slide or page it came from, and the sources are listed underneath.
- **It's checked before you see it.** A sentence that cites nothing, cites a source that doesn't exist, or has a number (a timer, a default, an RFC) that isn't in the source it cites is underlined, with the reason when you point at it. It's not hidden, so you can decide.
- **Saved.** The same search gives the saved overview instantly. When one of its documents changes, a new one is written.
- **Nothing leaves your server.** It uses [Ollama](https://ollama.com). Without Ollama, or with the model missing, the box says so and everything else works as before.

Each person chooses in **Settings → Above the results, show**: the passage that best answers the search (the answer box), an AI overview, or nothing. With the AI overview, questions get the overview instead of the passage; when it has nothing to say (or Ollama isn't working) the passage is shown instead, and other searches show the passage with a button for the overview. Topic cards and comparisons come with either of the first two, as before.

| Setting | Default | |
|---|---|---|
| `OVERVIEW` | `1` | `0` turns it off for everyone |
| `OLLAMA_URL` | `http://127.0.0.1:11434` | where Ollama is |
| `OVERVIEW_MODEL` | `qwen3.5:9b` | the model that writes it. `gemma4:e4b` is faster; bigger models are better but slower |
| `OVERVIEW_TIMEOUT` | `120` | seconds to wait, including loading the model |
| `OVERVIEW_KEEP_ALIVE` | `30m` | how long Ollama keeps the model loaded, so the next overview doesn't wait for it to load |

**Reaching Ollama from Docker:** Ollama listens only on its own machine (`127.0.0.1`) unless you change it, and it has no password, so don't open it to your network. The simplest way is to run fetchthing with `network_mode: host` and set `PORT` to where fetchthing should listen (`ports:` doesn't apply then). Otherwise, set `OLLAMA_URL` to an address the container can reach.

## Recently opened

The home page lists the documents you opened last (with the slide or page), so you can pick up where you left off. The list is kept in your browser, on that device only; **Clear**, or the × next to one, removes them.

## Pinned and often-opened results

**Pinned:** in **Manage → Pinned & synonyms**, choose search words and a document (or a web link) to show at the top of the results for them, in a highlighted box, with an optional title and description. Pin the restore steps to "backup", or the lab handout to "lab 4". A pin shows when the search has all of its words (in any order, plus others), or, if you tick **exact**, only when the search is exactly those words. Plural and singular count as the same word.

**Most opened:** every document opened, from a search or not, gets a little higher in all searches: from about 2 opens +13%, growing to at most +35% (older opens count less, like below). It decides between similar matches; a poor match isn't lifted over a good one. **Manage → Reports** lists the most opened documents and their boost. `VIEW_BOOST=0` turns it off.

**Often opened:** when a result is opened from a search, that counts toward that search. A result opened about twice for the same search shows under "Often opened for this search" at the top (up to 3). Older opens count less and less (half as much every 60 days), so it follows what you use now. Only the search and the file are kept, not who opened them. **Manage → Pinned & synonyms** lists what was learned, with **Forget** buttons.

| Setting | Default | |
|---|---|---|
| `LEARN_CLICKS` | `1` | `0` turns "Often opened" off |
| `OFTEN_MIN` | `2` | how many recent opens it takes |
| `OFTEN_HALF_LIFE_DAYS` | `60` | how fast old opens fade |
| `OPEN_REPEAT_SECONDS` | `120` | the same person opening the same result again this soon (a reload) doesn't count |

Pins and what was learned are kept through "Rebuild index from scratch".

## JSON API

Scripts and other apps (Home Assistant, a launcher, a Discord bot…) can search too. All read-only, GET:

- `/api/search?q=spanning+tree`: the same results as the search page. `q` uses the same syntax as the search box (`"exact phrase"`, `-leaveout`, `type:pdf`); optional `in` (a collection), `page` (from 1) and `num` (1-100, default 10). Each result has `title`, `path`, `folder`, `collection`, `type`, `url` (opens it, at the best page), `download_url`, `page`, `snippet` (plain text) and `snippet_html` (matches in `<b>`), `tags`, `size` and `modified`. Page 1 also has `pinned`, `answer`, `often_opened` and `did_you_mean`. Narrow it like the filters beside the results with `kind` (`slides`, `pdf`, `word`, `sheet`, `web`, `text`), `when` (`week`, `month`, `year`) and, with `in`, `folder`; `sort=date` puts the newest first; `filter_counts` says how many results each choice has.
- `/api/suggest?q=spann`: suggestions for what's been typed so far, as a list.
- `/api/images?q=topology`: pictures from inside documents, with `thumbnail_url`, `image_url` and `document_url`.
- `/api/collections`: the collection names, for `in`. (`/api/classes` and the `class` field still work.)
- `/api`: this list, with links.

```
curl "http://localhost:8080/api/search?q=hsrp&num=3"
```

The API is open to anyone who can open the search page. Set `API_KEY` to require it (send an `X-API-Key` header, or add `&key=`), for example if fetchthing can be reached from outside your home. Set `API_CORS` (`*`, or a site such as `http://homeassistant.local:8123`) to let web pages on other sites call it.

## Run it without Docker (Windows, macOS, Linux)

You need Python 3.9 or newer. In the fetchthing folder, run:

```
pip install -r requirements.txt
python app.py
```

On macOS and Linux, use `pip3` and `python3` if `pip` and `python` aren't found.

Then open http://localhost:8080. The `docs`, `uploads`, `inbox` and `data` folders are created next to `app.py`, and the PDF viewer downloads itself on first start. To search somewhere else, set `DOCS_DIR` first:

- **Windows (PowerShell):** `$env:DOCS_DIR = "D:\Uni"; python app.py`
- **macOS / Linux:** `DOCS_DIR=~/Uni python3 app.py`

Documents are read several at a time, quickest first, at low priority. `INDEX_WORKERS` sets how many (by default one per processor core, up to 4; each uses about 250 MB of memory while indexing). `INDEX_WORKERS=0` reads them one at a time.

Every setting from `docker-compose.yml` (`ADMIN_PASSWORD`, `REINDEX_MINUTES` and so on) works the same way. Set `HOST=127.0.0.1` if only this computer should be able to reach it.

**Optional: LibreOffice.** PowerPoint and Word files don't need it: your browser draws them. With [LibreOffice](https://www.libreoffice.org/download/) installed (fetchthing finds it on its own), Excel files and old `.doc` files also open as exact previews instead of plain tables and text. Old `.doc` files need LibreOffice, or `catdoc` on macOS/Linux, to be read at all.

## Settings

Click **Settings** at the top of the home or results page. Settings are saved per browser, so everyone using the server can set their own:

- **Style:** fetchthing (the house style), Classic (Google-like), Bold (Bing-like) or Friendly (DuckDuckGo-like)
- **Light or dark:** match your system, always light, or always dark
- **Open results in a new tab**
- **Jump straight to the most relevant text**
- **Highlight search words**
- **Results per page:** 10, 20 or 50

The default style (`fetchthing`) follows the design handoff of 2026-12-28: its rules are at the top of `static/fetchthing.css`, its colors at the top of `static/style.css`, the logo in `static/logo/` and the font (Instrument Sans, SIL Open Font License) in `static/fonts/`. Nothing is loaded from the internet.

To change the starting style for new visitors, set `DEFAULT_THEME` in `docker-compose.yml` (`fetchthing`, `classic`, `bold` or `friendly`).

## Tags

Tags are extra search keywords, so you don't have to rename files or folders. They're stored in fetchthing's index, never in your files, and they survive a full index rebuild.

- **A whole folder:** on the Manage page under **Folder tags**. A folder's tags apply to everything inside it, subfolders included. For example, tag a folder `networking, switches, ccna`.
- **One file:** open it and click **Tags** in the top bar.
- **While uploading:** fill in the Tags box.

Tags show as chips under each result; click one to search that tag. If a file is renamed or moved, its own tags don't follow it. Its folder's tags still apply.

## Manage page

Open http://localhost:8080/admin, or click "Manage" on the home page. It has these tabs:

- **Overview:** indexing status, Office preview and OCR status, the number of identical copies, and the acronyms learned. Also has "Rescan now" and "Rebuild index from scratch". Tags are kept through a rebuild. Backups are here too (see below).
- **Browse:** click through your folders and files without searching, see sizes, dates and identical copies, and tag a whole folder.
- **Upload:** files, a whole folder, .zip files or photos of pages, optionally into a folder and with tags. Zips are unpacked into a folder named after the zip, and only files fetchthing can search are kept. Uploads are saved byte for byte in `./uploads`, never overwrite anything, and show up in search under "uploads". You can delete uploads here; it can't delete anything from your documents folder.
- **Scan notes:** turn photos of paper into a searchable PDF (see above).
- **Inbox:** what the inbox did with each file, and a **Move** button for anything in the wrong place.
- **Pinned & synonyms:** pinned results, what "Often opened" has learned, and synonyms (see above).
- **Reports:** top searches, and searches that found nothing or little (see above).
- **Problems:** documents that couldn't be read, were only partly read (some pages have no text), were left out for being too big, or whose pictures couldn't be read, and why.
- **Log:** the recent log, or just the warnings and errors.

## Scanned PDFs (OCR)

Text in scanned pages is read with Tesseract (included in the Docker image), so it can be searched too, with page numbers. A fully scanned PDF also gets a searchable copy that opens in the viewer, so your words can be highlighted on it. The original file is untouched, and Download still gives you the original. OCR results are saved, so each file is only read once. PDFs made by Scan notes are left unread unless you asked for their text to be read.

- English is the default. For other languages, set `OCR_LANG` (for example `eng+deu`) and add the language pack (`tesseract-ocr-deu`) to the Dockerfile.
- Only the first 300 scanned pages of a file are read (`OCR_MAX_PAGES`).
- Without Docker, install Tesseract to turn this on: the UB Mannheim installer on Windows, `brew install tesseract` on macOS, `apt install tesseract-ocr` on Linux. fetchthing finds it on its own.

Set `ADMIN_PASSWORD` in `docker-compose.yml` so only you can use this page. Any username works. Without a password, anyone who can reach the server can upload files and delete uploads.

## What gets searched

Every word in a file counts, and so does its name and folder: IP addresses (`192.168.1.8`), ports
(`8091`, `host:7070`), interface names (`Gi1/0/19`), settings (`network_mode`), names in code
(`split_root`, `backup-guard`) and file names (`hyprland.conf`). Web pages and templates count with
their scripts, styles and attribute values too, not just the visible text. If nothing matches the whole
words, fetchthing tries them as the start of longer words (`sync` finds `synchronous`, `journal_mo` finds
`journal_mode`).

**Left out, so your own files come first** (see `noise.py`):
- installed code you didn't write: `node_modules`, `__pycache__`, `site-packages`, `dist-packages`,
  `bower_components`, and any Python virtual environment (a folder holding `pyvenv.cfg`), plus lock files
  and minified `.min.js` / `.min.css`;
- anything listed in a `.fetchignore` file. Put one in any folder (on a network share too), one pattern
  per line: `*.csv` (that name anywhere below), `raw-dumps/` (folders only), `exports/2019/*` (a path from
  that folder), `# comment`.

**Shown lower** (still found): logs (`*.log`, `log/` and `logs/` folders), build output (`build/`,
`dist/`, `out/`, `target/`) and backups (a folder with "backup" in its name, `*.bak`, `*.orig`, `*.old`).

## Hide secrets

A switch on Manage, **on** unless you turn it off. While it's on, passwords, keys and tokens stay out of
search, snippets, AI answers and fetchthing's viewer and downloads (see `hide_secrets.py`):
- files that only hold secrets aren't searchable or viewable: private keys (`id_rsa`, `*.pem`, `*.key`),
  `secrets.yaml`, `credentials.json`, `.htpasswd`, `*.kdbx`, `*.cred`...;
- elsewhere, the value of a secret-looking setting becomes `[hidden]`: `password: [hidden]`,
  `API_KEY="[hidden]"`, Cisco `enable secret 5 [hidden]`, `snmp-server community [hidden]`,
  `https://user:[hidden]@host`, private key blocks and well-known token formats. In code, only quoted
  values count, so `password = request.form["password"]` stays readable;
- `.env` files get stricter rules: names such as `KEY`, `SALT` and `AUTH` count too, and so does anything that
  looks random. Also hidden: WireGuard keys, `--password` and `curl -u` on a command line, password hashes, and
  Terraform defaults;
- files inside zips follow the same rules. Downloading the whole zip gives you the original, secrets included.

It's a careful guess, not a guarantee: a password written in a sentence can't be recognised. Your files
are never changed. Turning the switch either way reads every file again (a few minutes).

## Network shares

Search files on another computer or NAS alongside everything else. In **Manage → Network shares**, type the
share's address (`smb://server.local/share/folder`, or `\\server\share\folder`), a username and password,
and click **Test**, then **Save**. Its files appear in search under `shares/<name>/` (use `/folder shares`).

- fetchthing only ever reads the share, and it doesn't keep copies: each check lists the share's searchable
  files (the usual file types, up to `MAX_FILE_MB` each), and the indexer downloads only new or changed ones
  to a temporary file, keeps their text and deletes the file. So a share bigger than this computer is fine.
  Checks run every `SHARE_SYNC_MINUTES` (default 30), or right away with **Check now**.
- Opening a share file fetches it then, into a small cache (`SHARE_CACHE_MB`, default 2048, in the data
  volume; the files opened longest ago are dropped first).
- If the share is switched off, its files stay searchable (results and snippets come from the index), but
  they can't be opened until it's back. A file leaves search only after a complete check of a reachable
  share finds it deleted there.
- Saving a share needs `ADMIN_PASSWORD`, so the login isn't open to the whole network. The password is
  stored in the index database (in the data volume) and is never shown on the page again; leave it blank
  when editing to keep it.
- Names ending in `.local` work even inside Docker (fetchthing asks for them with multicast DNS), as long
  as the container uses host networking. Otherwise use the server's IP address.

## Search a file server instead

In `docker-compose.yml`, swap `./docs:/docs:ro` for `fileserver:/docs:ro` and fill in the `fileserver` volume at the bottom with your share path and login. Another way: mount the share on the host and point the bind mount at that path.

## Your originals are never changed

- Documents are mounted read-only (`:ro`), so the container cannot write to them even if it tried.
- The index is a separate SQLite file in the `fetchthing-data` volume.
- Highlighting happens in your browser when a document is shown. "Open original" and "Download" give you the exact file, byte for byte.

## How each file type is shown

| Type | Viewer |
|---|---|
| PDF | The original PDF in the built-in PDF viewer, with your words highlighted |
| PowerPoint (.pptx .ppt) | The real slides, with your words highlighted: small slides down the side, arrow keys, speaker notes (**Notes**), zoom, and full screen (**Present**). |
| Word (.docx) | The document as it looks in Word, with your words highlighted. |
| Excel (.xlsx .xls), old Word (.doc) | Plain tables, or plain text. With LibreOffice installed: an exact preview, with each sheet on one page. |
| Ebooks (.epub) | Their text, in reading order |
| HTML | The original page in a frame. Its scripts don't run. |
| Text, Markdown, code, configs, CSV, logs | The original text, with secrets hidden (see [Hide secrets](#hide-secrets)) |

Documents always keep their own colors. Dark mode only changes fetchthing's own pages, not the documents.

**How slides and Word files are shown:** your browser draws the original file itself, so there's nothing to convert, wait for or install, and it works the same for files inside zips. Nothing in a document can run or load anything from the internet. Keys: arrows, Page Up/Down, Home and End move between slides, `N` and `Shift+N` between matches, `F` is full screen, `+`, `-` and `0` zoom. Fonts your device doesn't have are replaced with similar ones, and a few things differ from Office: animations don't play, some effects are simplified, Word pages can break in different places, and in old `.ppt` files WordArt effects, charts and freehand drawings may be missing. If a file can't be drawn, you can view its text only, or download it.

**With LibreOffice installed**, Excel and old `.doc` files are converted to PDF the first time they're opened, which takes a few seconds. The preview is kept in the data volume and made again when the file changes.

**Fonts:** the image includes free fonts with the same sizes as Calibri, Cambria, Arial, Times New Roman and Courier New, so text lands in the same place. If your documents use other fonts, put the font files in a `fonts` folder and uncomment the fonts line in `docker-compose.yml`.

In text and HTML views, `N` / `Enter` goes to the next match and `Shift+N` to the previous one. The PDF viewer has its own up and down arrows next to its search box.

## Search tips

- All words must appear. If nothing matches, it falls back to any of the words.
- Put `"quotes"` around a phrase to match it exactly.
- Matching ignores word endings: `run` finds `running`.
- **Pick a collection:** `/folder` searches one collection (top-level folder), or one folder inside it. See **Commands** above.
- **Slides and pages:** PDF and PowerPoint results say which slide or page matched best (for example "Slide 14") and open right there. Word and Excel files have no fixed pages, so they open at the first match.
- **Acronyms are learned automatically** from your documents, from text like "Hot Standby Router Protocol (HSRP)". Searching `hsrp` also finds "hot standby router protocol", and the other way around. There's nothing to set up, and each new course adds its own. See the list under Manage → Overview.
- **Identical copies are shown once.** If two files have exactly the same contents, the result shows the one whose name doesn't look like a copy and lists the other under "Identical copy also in". A file with "Copy" in its name and no identical twin always shows normally.
- Folder names and tags count as keywords. `network notes` finds a file in a `Network` folder (at any depth), or tagged "network", whose name or text contains "notes".
- `-word` leaves out results that contain the word, for example `etherchannel -lab`. Also works with phrases: `-"week 1"`.
- `type:pdf`, `type:pptx` and so on show only that file type, for example `spanning tree type:pdf`. On its own, `type:pptx` lists every slide deck.

## Backup and restore

**Manage → Overview → Backup** downloads one small JSON file with everything you told fetchthing yourself: tags, pinned results, synonyms, network shares, the Hide secrets and Used for settings, search history and what gets opened. The index isn't in it, because fetchthing makes it again from your documents.

To move to a new server or recover from a failed disk: start fetchthing there with the same documents folder, then choose the file under **Restore**. Tags are matched by path, so keep your folders the same. They can be restored before the documents are indexed. Restoring only adds what's missing, so doing it twice is harmless; settings change to the ones in the backup.

Not in the file:
- **Network share passwords.** The shares come back, and you type their passwords again.
- **Your documents,** including files added with Upload, Scan notes or the Inbox. Copy the `uploads` folder for those.
- **Settings from `docker-compose.yml` and `.env`,** such as `ADMIN_PASSWORD`.

To back up every night, let another computer fetch it (the username can be anything):

```
curl -fsS -u admin:YOUR_PASSWORD -o "fetchthing-$(date +%F).json" http://your-server:8080/admin/backup
```

## Where things are in the code

| File | What's in it |
| --- | --- |
| `app.py`, `server.py` | Starting up |
| `config.py`, `state.py`, `web.py` | Settings; the log and database; the web app itself |
| `reading.py`, `readers.py`, `scan.py` | Getting text out of documents; doing that in several processes; photos of pages |
| `indexing.py`, `shares_sync.py`, `inbox.py`, `pictures.py` | The background work: the index, network shares, sorting new files, the Images tab |
| `library.py`, `words.py`, `searching.py`, `answers.py`, `overview.py` | Files, collections and tags; what a search means; results; what's shown above them |
| `pages.py`, `manage.py`, `firstrun.py`, `backup.py`, `api.py`, `previews.py` | The search pages; Manage; the setup page; backup and restore; the JSON API; Office previews and covers |
| `static/office.js`, `templates/office.html`, `oldppt.py` | The slide and Word viewer; reading old `.ppt` slides |
| `static/vendor/office` | The viewer's libraries ([pptx-renderer](https://github.com/aiden0z/pptx-renderer), [docx-preview](https://github.com/VolodymyrBaydalka/docxjs), JSZip) with their licences; `patch.py` lists what fetchthing changed in them |

Each file only uses the ones before it in this order: config, state, reading, readers, library, web, words, previews, pictures, shares_sync, searching, indexing, inbox, answers, pages, backup, manage, api, firstrun, server.
