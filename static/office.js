// Shows PowerPoint and Word files as they look, drawn by this browser: no LibreOffice, no waiting for a
// conversion, and the file never leaves your network. What to show comes in the address, after the #.
const want = JSON.parse(decodeURIComponent(location.hash.slice(1)));
const $ = id => document.getElementById(id);
const pages = $("pages"), thumbs = $("thumbs"), body = document.body;
body.classList.toggle("dark", want.dark === "auto" ? matchMedia("(prefers-color-scheme: dark)").matches : !!want.dark);
if (innerWidth < 700) body.classList.add("noside");
const NEAR = "1200px";      // slides this close to the visible part are drawn ahead

function fail(why) {
  pages.innerHTML = "";
  const box = document.createElement("div"), first = document.createElement("p"), a = document.createElement("a");
  box.id = "msg"; first.textContent = "This file couldn't be drawn (" + why + ").";
  a.href = want.text; a.target = "_parent"; a.textContent = "Show the text only";
  box.append(first, a); pages.append(box);
  $("tools").hidden = true; body.classList.add("noside");
}

async function download(url) {
  if (!/^\/(raw|zipitem)\//.test(url)) throw new Error("not a file from here");
  const res = await fetch(url);
  if (!res.ok) throw new Error("the server answered " + res.status);
  const total = +res.headers.get("Content-Length") || 0;
  if (total < 4e6 || !res.body) return res.arrayBuffer();
  const parts = [], reader = res.body.getReader();
  let got = 0;
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    parts.push(value); got += value.length;
    $("msg").textContent = "Opening… " + Math.min(99, Math.round(100 * got / total)) + "%";
  }
  return new Blob(parts).arrayBuffer();
}

// ---- highlighting: the same rules as fetchthing's other viewers

function termPattern(t) {
  const words = t.split(/\s+/).map(w => w.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"));
  if (words.length > 1) return words.join("\\W+");
  let w = words[0];
  const stem = w.replace(/(ing|ed|es|s|ly|er)$/i, "");
  if (stem.length >= 3) w = stem;
  return "\\b" + w + "\\w*";
}
const terms = (want.terms || []).filter(Boolean);
const any = terms.length ? new RegExp(terms.map(termPattern).join("|"), "gi") : null;     // for finding every match
const has = any && new RegExp(any.source, "i");          // for yes or no: a "g" pattern remembers where it stopped

function highlight(root) {
  if (!any || !want.highlight) return [];
  const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT | NodeFilter.SHOW_ELEMENT, {
    acceptNode: n => n.nodeType === 1 ? (n.nodeName === "BR" ? NodeFilter.FILTER_ACCEPT : NodeFilter.FILTER_SKIP) : /^(SCRIPT|STYLE)$/i.test(n.parentNode.nodeName) || n.parentNode.namespaceURI !== "http://www.w3.org/1999/xhtml"
      ? NodeFilter.FILTER_REJECT : NodeFilter.FILTER_ACCEPT });
  // words are often split over several pieces of text, so match on whole paragraphs
  const blocks = new Map();
  while (walker.nextNode()) {
    const n = walker.currentNode;
    let b = n.parentElement;
    while (b !== root && getComputedStyle(b).display.startsWith("inline")) b = b.parentElement;
    if (!blocks.has(b)) blocks.set(b, []);
    blocks.get(b).push(n);
  }
  const marks = [];
  for (const nodes of blocks.values()) {
    if (nodes.some(n => n.parentElement.closest("mark"))) continue;                 // done already
    const words = n => n.nodeType === 1 ? "\n" : n.nodeValue;      // a line break separates words too
    const text = nodes.map(words).join("");
    const hits = [...text.matchAll(any)].filter(m => m[0]).map(m => [m.index, m.index + m[0].length]);
    if (!hits.length) continue;
    let at = 0;
    for (const n of nodes) {
      const s = words(n), from = at;
      at += s.length;
      if (n.nodeType === 1) continue;
      const here = hits.filter(([a, b]) => a < at && b > from);
      if (!here.length) continue;
      const frag = document.createDocumentFragment();
      let last = 0;
      for (const [a, b] of here) {
        const x = Math.max(a - from, 0), y = Math.min(b - from, s.length), mark = document.createElement("mark");
        frag.append(s.slice(last, x)); mark.textContent = s.slice(x, y); mark.dataset.start = a >= from ? "1" : "";
        frag.append(mark); marks.push(mark); last = y;
      }
      frag.append(s.slice(last));
      n.replaceWith(frag);
    }
  }
  return marks;
}

// ---- old .ppt slides, from the positions fetchthing read out of the file

const SYM = { 0x6c: "●", 0x6e: "■", 0x71: "❑", 0x75: "◆", 0x76: "❖", 0x9f: "•", 0xa7: "▪", 0xa8: "◻", 0xb7: "•", 0xd8: "➢", 0xe0: "→", 0xfb: "✗", 0xfc: "✓", 0xfe: "☑" };
function bullet(c, font) {
  const n = c.charCodeAt(0), low = n >= 0xf000 && n <= 0xf0ff ? n - 0xf000 : n;
  if (!/wingdings|webdings|symbol|monotype sorts/i.test(font || "")) return n >= 0xf000 && n <= 0xf0ff ? "•" : c;
  if (/wingdings 2/i.test(font)) return low >= 0x9e && low <= 0xa7 ? "▪" : "●";
  if (/wingdings 3/i.test(font)) return "▶";
  return SYM[low] || "•";
}
function family(f) {
  const like = /mono|consol|courier/i.test(f) ? '"Liberation Mono", monospace' : /times|georgia|garamond|cambria/i.test(f) ? '"Liberation Serif", serif'
    : '"Segoe UI", Carlito, Arial, sans-serif';
  return f ? '"' + f.replace(/["\\]/g, "") + '", ' + like : like;
}
function make(tag, cls, parent) { const e = document.createElement(tag); if (cls) e.className = cls; parent.append(e); return e; }
const picUrl = n => want.pic + (want.pic.includes("?") ? "&" : "?") + "pic=" + n;
function paint(el, f) {
  if (f.fillpic) el.style.background = 'url("' + picUrl(f.fillpic) + '") 0 0 / 100% 100% no-repeat';
  else if (f.fill2) el.style.background = `linear-gradient(${90 + (f.angle || 0)}deg, ${f.fill2}, ${f.fill})`;
  else if (f.fill) el.style.background = f.fill;
}
const CUT = { diamond: "50% 0,100% 50%,50% 100%,0 50%", triangle: "50% 0,100% 100%,0 100%", right: "0 25%,65% 25%,65% 0,100% 50%,65% 100%,65% 75%,0 75%",
  left: "100% 25%,35% 25%,35% 0,0 50%,35% 100%,35% 75%,100% 75%", down: "25% 0,25% 65%,0 65%,50% 100%,100% 65%,75% 65%,75% 0", up: "25% 100%,25% 35%,0 35%,50% 0,100% 35%,75% 35%,75% 100%" };
function oldSlide(s, root) {
  paint(root, s.bg);
  for (const i of s.items) {
    const el = make("div", "o", root), st = el.style;
    Object.assign(st, { left: i.x + "px", top: i.y + "px", width: i.w + "px", height: i.h + "px" });
    if (i.turn) st.transform = `rotate(${i.turn}deg)`;
    if (i.opacity) st.setProperty("--o", i.opacity);
    if (i.shape === "line") {
      const len = Math.hypot(i.w, i.h), down = !!i.fx === !!i.fy;
      const l = make("div", "", el);
      l.style.cssText = `position:absolute;left:0;top:${down ? 0 : i.h}px;width:${len}px;border-top:${Math.max(i.lw || 1, .75)}px solid ${i.line || "#000"};transform-origin:0 0;transform:rotate(${Math.atan2(down ? i.h : -i.h, i.w)}rad)`;
      continue;
    }
    if (i.fill || i.fillpic || i.line) {
      const back = make("div", "", el);
      back.style.cssText = "position:absolute;inset:0";
      if (i.opacity) back.style.opacity = i.opacity;
      paint(back, i);
      if (CUT[i.shape]) back.style.clipPath = `polygon(${CUT[i.shape]})`;
      else if (i.line) back.style.border = `${i.lw}px solid ${i.line}`;
      if (i.shape === "round") back.style.borderRadius = Math.min(i.w, i.h) * .167 + "px";
      if (i.shape === "ellipse") back.style.borderRadius = "50%";
    }
    if (i.pic) {
      const frame = make("div", "", el), img = make("img", "pic", frame);
      frame.style.cssText = "position:absolute;inset:0;overflow:hidden" + (i.fx || i.fy ? `;transform:scale(${i.fx ? -1 : 1},${i.fy ? -1 : 1})` : "");
      const [t, b, l, r] = i.crop || [0, 0, 0, 0], w = i.w / Math.max(1 - l - r, .01), h = i.h / Math.max(1 - t - b, .01);
      Object.assign(img.style, { width: w + "px", height: h + "px", left: -l * w + "px", top: -t * h + "px" });
      img.alt = ""; img.draggable = false;
      img.onerror = () => { img.remove(); make("div", "gone", frame).textContent = "A drawing in an old format"; };
      img.src = picUrl(i.pic);
    }
    if (i.text) {
      const tx = make("div", "tx", el);
      tx.style.padding = `${i.pad[1]}px ${i.pad[2]}px ${i.pad[3]}px ${i.pad[0]}px`;
      tx.style.justifyContent = { middle: "safe center", bottom: "flex-end" }[i.valign] || "flex-start";
      for (const p of i.text) {
        const para = make("p", "", tx), size = (p.runs[0] || p).size;
        para.style.fontSize = size + "pt";
        if (p.align) para.style.textAlign = p.align;
        if (i.nowrap) para.style.whiteSpace = "pre";
        para.style.lineHeight = p.line > 0 ? 1.2 * p.line / 100 : p.line < 0 ? -p.line + "px" : 1.2;
        const gap = v => !v ? 0 : v < 0 ? -v : size * 96 / 72 * 1.2 * v / 100;
        para.style.marginTop = (para.previousSibling ? gap(p.before) : 0) + "px";
        para.style.marginBottom = gap(p.after) + "px";
        const first = p.indent || 0, left = p.left || 0;
        if (p.bullet) {
          const bu = make("span", "bu", para);
          bu.textContent = bullet(p.bullet, p.bfont);
          bu.style.left = first + "px"; bu.style.color = p.bcolor || (p.runs[0] || {}).color;
          if (p.bsize) bu.style.fontSize = p.bsize + "%";
          para.style.paddingLeft = Math.max(left, first) + "px";
        } else { para.style.paddingLeft = left + "px"; para.style.textIndent = first - left + "px"; }
        for (const r of p.runs) {
          const sp = make("span", "", para);
          sp.textContent = r.t;
          Object.assign(sp.style, { fontSize: r.size + "pt", color: r.color, fontFamily: family(r.font) });
          if (r.bold) sp.style.fontWeight = "bold";
          if (r.italic) sp.style.fontStyle = "italic";
          if (r.under) sp.style.textDecoration = "underline";
          if (r.raise) { sp.style.verticalAlign = r.raise > 0 ? "super" : "sub"; sp.style.fontSize = r.size * .66 + "pt"; }
        }
        if (!p.runs.length) para.append("\u200b");
      }
    }
  }
}

// ---- slides

async function showSlides() {
  let W, H, count, draw, info = null;
  const infoReady = fetch(want.data).then(r => r.ok ? r.json() : null).catch(() => null);
  if (want.kind === "ppt") {
    info = await infoReady;
    if (!info || !info.slides || !info.slides.length) throw new Error("its slides couldn't be read");
    W = info.w; H = info.h; count = info.slides.length;
    draw = (n, el) => { oldSlide(info.slides[n], el); return null; };
  } else {
    const [lib, file] = await Promise.all([import("/static/vendor/office/pptx-renderer.js"), download(want.file)]);
    const stage = document.createElement("div");      // the library wants a place of its own
    stage.style.cssText = "position:absolute;left:-99999px;width:960px;height:10px;overflow:hidden";
    body.append(stage);
    const MB = 1024 * 1024;
    const viewer = new lib.PptxViewer(stage, {
      lazyMedia: true, lazySlides: true, externalMedia: "block",     // nothing is fetched from the internet
      pdfjs: { moduleUrl: "/pdfjs/build/pdf.mjs", workerUrl: "/pdfjs/build/pdf.worker.mjs" },
      zipLimits: { ...lib.RECOMMENDED_ZIP_LIMITS, maxEntries: 20000, maxEntryUncompressedBytes: 256 * MB, maxTotalUncompressedBytes: 1024 * MB, maxMediaBytes: 1024 * MB } });
    await viewer.open(file, { renderMode: "slide" });
    W = viewer.slideWidth; H = viewer.slideHeight; count = viewer.slideCount;
    if (!count) throw new Error("it has no slides");
    stage.replaceChildren();
    draw = (n, el) => viewer.renderSlideToContainer(n, el, 1);
  }
  pages.innerHTML = "";
  let zoom = 1, cur = -1, hits = [], scale = 1;
  const list = [];
  function sheet(parent) { const s = make("div", "sheet", parent), i = make("div", "inner", s); i.style.width = W + "px"; i.style.height = H + "px"; return s; }
  for (let n = 0; n < count; n++) {
    const pg = make("div", "pg", pages), th = make("div", "th", thumbs);
    const it = { n, pg, th, big: sheet(pg), small: sheet(th), tag: make("div", "tag", pg), note: make("div", "note", pg) };
    it.tag.textContent = "Slide " + (n + 1);
    make("div", "no", th).textContent = n + 1;
    it.note.hidden = true;
    th.onclick = () => go(n);
    pg.it = th.it = it;
    list.push(it);
  }
  function mount(s, n, mark) {
    if (s.handle !== undefined) return;
    try { s.handle = draw(n, s.firstChild) || null; } catch (e) { s.handle = null; make("div", "gone", s).textContent = "This slide couldn't be drawn"; console.error(e); }
    if (!mark || !any) return;
    // the library redraws some text a moment later (once it has measured it): highlight that again
    const root = s.firstChild, again = () => { highlight(root); s.redrawn.takeRecords(); };
    let soon = 0;
    s.redrawn = new MutationObserver(() => { clearTimeout(soon); soon = setTimeout(again, 60); });
    s.redrawn.observe(root, { childList: true, subtree: true, characterData: true });
    again();
  }
  function unmount(s) {
    if (s.handle === undefined) return;
    if (s.redrawn) s.redrawn.disconnect();
    if (s.handle) s.handle.dispose();
    s.firstChild.replaceChildren(); s.firstChild.style.background = ""; s.handle = undefined;
  }
  const watch = (root, margin, key, mark) =>
    new IntersectionObserver(es => es.forEach(e => e.isIntersecting ? mount(e.target[key], e.target.it.n, mark) : unmount(e.target[key])),
      { root, rootMargin: margin + " 0px" });
  list.forEach(it => { it.pg.big = it.big; it.th.small = it.small; });

  function size() {
    const full = document.fullscreenElement;
    const w = pages.clientWidth - (full ? 0 : 36), h = pages.clientHeight - (full ? 0 : 52);
    const fit = Math.min(w / W, body.clientWidth < 700 ? 9 : h / H);
    const keep = cur < 0 ? null : (pages.scrollTop - list[cur].pg.offsetTop) / (H * scale);
    scale = Math.max(fit * (full ? 1 : zoom), .05);
    const tw = Math.max(thumbs.clientWidth - 24, 60);
    for (const it of list) {
      for (const [s, k] of [[it.big, scale], [it.small, tw / W]]) {
        s.style.width = Math.round(W * k) + "px"; s.style.height = Math.round(H * k) + "px"; s.firstChild.style.transform = `scale(${k})`;
      }
      it.note.style.width = Math.round(W * scale) + "px";
    }
    if (keep !== null && !full) pages.scrollTop = list[cur].pg.offsetTop + keep * H * scale;
  }
  function setCurrent(n) {
    if (n === cur) return;
    if (cur >= 0) { list[cur].pg.classList.remove("cur"); list[cur].th.classList.remove("cur"); }
    cur = n;
    list[n].pg.classList.add("cur"); list[n].th.classList.add("cur");
    if (document.activeElement !== $("num")) $("num").value = n + 1;
    const t = list[n].th, top = t.offsetTop - thumbs.offsetTop;
    if (top < thumbs.scrollTop || top + t.offsetHeight > thumbs.scrollTop + thumbs.clientHeight) thumbs.scrollTop = top - thumbs.clientHeight / 2 + t.offsetHeight / 2;
    matchLabel();
  }
  function go(n) {
    n = Math.max(0, Math.min(count - 1, n));
    mount(list[n].big, n, true);
    setCurrent(n);
    if (!document.fullscreenElement) pages.scrollTop = list[n].pg.offsetTop - 14;
  }
  let busy = 0;
  pages.addEventListener("scroll", () => {
    cancelAnimationFrame(busy);
    busy = requestAnimationFrame(() => {
      if (document.fullscreenElement) return;
      let n = list.findIndex(it => it.pg.offsetTop + it.big.offsetHeight / 2 > pages.scrollTop);   // the first one mostly in view
      if (pages.scrollTop + pages.clientHeight >= pages.scrollHeight - 2 && list[cur] && cur > n) return;
      setCurrent(n < 0 ? count - 1 : n);
    });
  });
  function matchLabel() {
    if (!hits.length) return;
    const at = hits.indexOf(cur);
    $("mcount").textContent = at >= 0 ? `matching slide ${at + 1} of ${hits.length}` : `${hits.length} slide${hits.length === 1 ? "" : "s"} match`;
  }
  const nextHit = d => {
    if (!hits.length) return;
    const n = d > 0 ? hits.find(h => h > cur) ?? hits[0] : [...hits].reverse().find(h => h < cur) ?? hits[hits.length - 1];
    go(n);
  };
  $("of").textContent = "of " + count;
  $("up").onclick = () => go(cur - 1); $("down").onclick = () => go(cur + 1);
  $("mnext").onclick = () => nextHit(1); $("mprev").onclick = () => nextHit(-1);
  $("num").onchange = e => { go((parseInt(e.target.value, 10) || 1) - 1); pages.focus(); };
  const setZoom = z => { zoom = Math.max(.25, Math.min(6, z)); size(); };
  $("in").onclick = () => setZoom(zoom * 1.2); $("out").onclick = () => setZoom(zoom / 1.2); $("fit").onclick = () => setZoom(1);
  $("side").onclick = () => { body.classList.toggle("noside"); size(); };
  $("notes").onclick = () => { const k = cur; $("notes").classList.toggle("on", body.classList.toggle("notes")); go(k); };
  const main = $("main");
  $("present").onclick = () => main.requestFullscreen && main.requestFullscreen();
  if (!main.requestFullscreen) $("present").hidden = true;
  document.addEventListener("fullscreenchange", () => { size(); go(cur); pages.focus(); });
  pages.addEventListener("click", () => { if (document.fullscreenElement && !String(getSelection())) go(cur + 1); });
  document.addEventListener("keydown", e => {
    if (e.target === $("num") || e.ctrlKey || e.altKey || e.metaKey) return;
    const k = e.key, big = !document.fullscreenElement && H * scale > pages.clientHeight;
    if (["ArrowRight", "PageDown"].includes(k) || k === "ArrowDown" && !big || k === " " && !e.shiftKey && e.target.tagName !== "BUTTON") go(cur + 1);
    else if (["ArrowLeft", "PageUp"].includes(k) || k === "ArrowUp" && !big || k === " " && e.shiftKey) go(cur - 1);
    else if (k === "Home") go(0);
    else if (k === "End") go(count - 1);
    else if (k === "n") nextHit(1);
    else if (k === "N" || k === "p") nextHit(-1);
    else if (k === "f") $("present").click();
    else if (k === "+" || k === "=") $("in").click();
    else if (k === "-") $("out").click();
    else if (k === "0") $("fit").click();
    else return;
    e.preventDefault();
  });
  size();
  new ResizeObserver(() => { cancelAnimationFrame(size.t); size.t = requestAnimationFrame(size); }).observe(pages);
  go(want.jump && want.page ? want.page - 1 : 0);
  const big = watch(pages, NEAR, "big", true), small = watch(thumbs, "300px", "small", false);
  list.forEach(it => { big.observe(it.pg); small.observe(it.th); });
  pages.focus();

  // what each slide says (and its speaker notes) decides which slides match, the same text search uses
  info = info || await infoReady;
  if (!info) return;
  let anyNotes = false;
  (info.slides || []).forEach((s, n) => {
    const it = list[n];
    if (!it) return;
    if (s.notes) { anyNotes = true; it.note.hidden = false; it.note.textContent = s.notes; highlight(it.note); }
    const found = t => !!has && !!t && has.test(t);
    if (found(s.text) || found(s.notes)) {
      hits.push(n); it.th.classList.add("hit");
      if (!found(s.text) && want.highlight) body.classList.add("notes");   // it's only in the notes: show them
    }
  });
  $("notes").hidden = !anyNotes; $("notes").classList.toggle("on", body.classList.contains("notes"));
  if (hits.length) { $("matches").hidden = false; matchLabel(); if (want.jump && !want.page) go(hits[0]); }
}

// ---- Word

async function showWord() {
  body.classList.add("word");
  const file = await download(want.file), box = document.createElement("div");
  box.id = "word";
  // web pages embedded in a document (altChunks) aren't drawn: they could run scripts
  await window.docx.renderAsync(file, box, box, { renderAltChunks: false, ignoreLastRenderedPageBreak: false, experimental: true });
  for (const a of box.querySelectorAll("a[href]")) {
    const h = a.getAttribute("href");
    if (h.startsWith("#")) continue;
    if (/^(https?|mailto):/i.test(h)) { a.target = "_blank"; a.rel = "noopener noreferrer"; } else a.removeAttribute("href");
  }
  pages.replaceChildren(box);
  let zoom = 1;
  const size = () => {
    const page = box.querySelector("section.docx");
    box.style.zoom = 1;
    box.style.zoom = zoom * (page ? Math.min(1, (pages.clientWidth - 8) / page.offsetWidth) : 1);
  };
  const setZoom = z => { zoom = Math.max(.25, Math.min(5, z)); size(); };
  $("in").onclick = () => setZoom(zoom * 1.2); $("out").onclick = () => setZoom(zoom / 1.2); $("fit").onclick = () => setZoom(1);
  addEventListener("resize", size); size();
  const marks = highlight(box), starts = marks.filter(m => m.dataset.start);
  let cur = -1;
  const go = n => {
    if (!starts.length) return;
    marks.forEach(m => m.classList.remove("cur"));
    cur = (n + starts.length) % starts.length;
    starts[cur].classList.add("cur"); starts[cur].scrollIntoView({ block: "center" });
    $("mcount").textContent = `${cur + 1} of ${starts.length}`;
  };
  $("mnext").onclick = () => go(cur + 1); $("mprev").onclick = () => go(cur - 1);
  document.addEventListener("keydown", e => {
    if (e.ctrlKey || e.altKey || e.metaKey) return;
    if (e.key === "n") go(cur + 1); else if (e.key === "N" || e.key === "p") go(cur - 1);
    else if (e.key === "+" || e.key === "=") $("in").click(); else if (e.key === "-") $("out").click(); else if (e.key === "0") $("fit").click();
  });
  pages.focus();
  if (!starts.length) return;
  $("matches").hidden = false; $("mcount").textContent = starts.length + " matches";
  if (want.jump) {                     // start where the most different search words are close together
    const tests = terms.map(t => new RegExp(termPattern(t), "i"));
    const which = starts.map(m => tests.findIndex(r => r.test(m.textContent))), top = starts.map(m => m.getBoundingClientRect().top);
    let best = 0, most = 0;
    starts.forEach((_, i) => {
      const seen = new Set();
      for (let j = i; j < starts.length && top[j] - top[i] < 250; j++) seen.add(which[j]);
      if (seen.size > most) { most = seen.size; best = i; }
    });
    go(best);
  }
}

(want.kind === "docx" ? showWord() : showSlides()).catch(e => { console.error(e); fail(e.message || "unknown problem"); });
