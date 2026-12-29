"""Makes the viewers in this folder from the published packages, with fetchthing's fixes.
    python patch.py <@aiden0z/pptx-renderer 1.4.0 package> <docx-preview 0.4.1 package> <jszip 3.10.1 package>
Every fix must match exactly once, so a newer version that changed can't be patched wrongly."""
import os
import shutil
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
NOTE = ("/*! %s, changed by fetchthing (see patch.py): %s. Licence: %s */\n")

# Bullets from symbol fonts (Wingdings and friends) that most devices don't have -> normal characters
SYMBOLS = r'''
const FT_SYM = { 0x6c: "●", 0x6e: "■", 0x6f: "□", 0x71: "❑", 0x72: "❒", 0x75: "◆", 0x76: "❖", 0x77: "⬥", 0x9f: "•", 0xa7: "▪", 0xa8: "◻",
  0xb7: "•", 0xd8: "➢", 0xe0: "→", 0xe8: "➔", 0xf0: "⇨", 0xfb: "✗", 0xfc: "✓", 0xfd: "☒", 0xfe: "☑" };
function ftSymbolFont(f) { return /^(wingdings|webdings|symbol|monotype sorts|zapf ?dingbats)/i.test(f || ""); }
function ftBullet(c, f) {
  const n = c.charCodeAt(0), low = n >= 0xf000 && n <= 0xf0ff ? n - 0xf000 : n;
  if (!ftSymbolFont(f)) return n >= 0xf000 && n <= 0xf0ff ? "•" : c;
  if (/^wingdings 3/i.test(f)) return "▶";
  if (/^wingdings 2/i.test(f)) return low >= 0x9e && low <= 0xa7 ? "▪" : "●";
  return low < 0x100 ? FT_SYM[low] || "•" : c;
}
// A font this device doesn't have: use a similar kind, not whatever comes next. Decks list Asian fonts
// after the Latin one, and those would otherwise draw the English text too.
function ftAsian(f) {
  return /[^\x00-\x7f]/.test(f) || /^(ms p?(gothic|mincho)|simsun|nsimsun|simhei|kaiti|fangsong|microsoft (yahei|jhenghei)|p?mingliu|dfkai|yu |meiryo|malgun|gulim|dotum|batang|dengxian|pingfang|hiragino|heiti|noto (sans|serif) (cjk|kr|jp|sc|tc)|source han)/i.test(f.trim());
}
function ftStack(names) {
  if (names.some((o) => V3.has(pf(o)))) return names;
  const asian = names.findIndex(ftAsian), latin = asian < 0 ? names : names.slice(0, asian), rest = asian < 0 ? [] : names.slice(asian);
  const s = latin.join(" ").toLowerCase();
  let like = ["Segoe UI", "Carlito", "Arial", "Helvetica"], last = "sans-serif";
  if (/mono|consol|courier|menlo|terminal/.test(s)) like = ["Consolas", "Liberation Mono"], last = "monospace";
  else if (/times|georgia|garamond|cambria|palatino|bookman|century schoolbook/.test(s)) like = ["Cambria", "Georgia", "Liberation Serif"], last = "serif";
  return latin.length ? [...latin, ...like, ...rest, last] : [...rest, last];
}
// A picture background that comes from the theme itself, in the theme's two colours if it asks for that
function ftThemeBackground(ref, ctx, el) {
  const idx = ref.numAttr("idx") ?? 0, fill = (ctx.theme.bgFillStyles || [])[idx - 1001];
  if (!fill || fill.localName !== "blipFill" || !ctx.theme.ftRels || !fill.element) return false;
  const copy = fill.element.cloneNode(true), own = ref.allChildren()[0];
  if (own && own.localName === "schemeClr")
    for (const c of copy.getElementsByTagName("*"))
      if (c.localName === "schemeClr" && c.getAttribute("val") === "phClr") c.setAttribute("val", own.attr("val"));
  const node = new Yn(copy), duo = node.child("blip").child("duotone");
  k3(node, ctx, el, ctx.theme.ftRels);
  const paint = () => {
    const url = (el.style.backgroundImage.match(/^url\("?(.*?)"?\)$/) || [])[1];
    if (!url) return;
    el.style.backgroundSize = "100% 100%"; el.style.backgroundRepeat = "no-repeat";
    if (!duo.exists() || el.dataset.ftDuo) return;
    el.dataset.ftDuo = "1";
    const img = new Image();
    img.addEventListener("load", () => {
      if (img.src.startsWith("data:")) el.style.backgroundImage = `url("${img.src}")`;
    });
    oR(duo, ctx, img); img.src = url;
  };
  paint();
  if (ctx.asyncTasks && ctx.asyncTasks.length) Promise.allSettled([...ctx.asyncTasks]).then(paint);
  return true;
}
'''

PPTX = [
    # tables: PowerPoint lets rows grow with their text; don't cut the end off
    ('i.style.width = `${t.size.w}px`, i.style.height = `${t.size.h}px`, i.style.overflow = "hidden";\n  const a = [];',
     'i.style.width = `${t.size.w}px`, i.style.height = `${t.size.h}px`, i.style.overflow = "visible";\n  const a = [];'),
    # fonts and bullets
    ("  ) ? [...e, ...Y3] : e, i = /* @__PURE__ */ new Set();",
     "  ) ? [...e, ...Y3] : ftStack(e), i = /* @__PURE__ */ new Set();"),
    ("        De = E.bulletChar;\n", "        De = ftBullet(E.bulletChar, E.bulletFont);\n"),
    ("E.bulletFont && (ee.style.fontFamily", "E.bulletFont && !ftSymbolFont(E.bulletFont) && (ee.style.fontFamily"),
    # theme backgrounds: keep the theme's own file links, then draw its picture
    ("    if (/^ppt\\/theme\\/themeOverride[^/]*\\.xml$/.test(m)) {",
     "    if (/^ppt\\/theme\\/_rels\\/[^/]+\\.xml\\.rels$/.test(m)) {\n"
     "      (u.themes.ftRels ?? (u.themes.ftRels = new Map())).set(m, await bn(m, f, d));\n      return;\n    }\n"
     "    if (/^ppt\\/theme\\/themeOverride[^/]*\\.xml$/.test(m)) {"),
    ("    c.set(w, U1(D));", "    const ftT = U1(D), ftR = t.themes.ftRels && t.themes.ftRels.get($d(w));\n"
                              "    ftR && (ftT.ftRels = Ds(ftR)), c.set(w, ftT);"),
    ("function x3(t, e, n) {\n  var l, s;\n", SYMBOLS + "function x3(t, e, n) {\n  var l, s;\n  if (ftThemeBackground(t, e, n)) return;\n"),
]
DOCX = [
    # a style that only names an East Asian font must not change the font of everything else
    ("var fonts = [ascii, asciiTheme, eastAsia].filter(x => x)",
     "var fonts = (ascii || asciiTheme ? [ascii, asciiTheme, eastAsia] : []).filter(x => x)"),
]


def make(src, dest, fixes, name, what, licence):
    with open(src, encoding="utf-8") as f:
        text = f.read()
    for old, new in fixes:
        if text.count(old) != 1:
            sys.exit("%s: a fix matches %d times: %s" % (name, text.count(old), old[:70]))
        text = text.replace(old, new)
    with open(os.path.join(HERE, dest), "w", encoding="utf-8", newline="\n") as f:
        f.write(NOTE % (name, what, licence) + text)


if __name__ == "__main__":
    pptx, docx, jszip = sys.argv[1:4]
    make(os.path.join(pptx, "dist/aiden0z-pptx-renderer.browser.es.js"), "pptx-renderer.js", PPTX,
         "@aiden0z/pptx-renderer 1.4.0", "tables, fonts, bullets, theme backgrounds", "LICENSE-pptx-renderer.txt")
    make(os.path.join(docx, "dist/docx-preview.js"), "docx-preview.js", DOCX,
         "docx-preview 0.4.1", "fonts", "LICENSE-docx-preview.txt")
    shutil.copyfile(os.path.join(jszip, "dist/jszip.min.js"), os.path.join(HERE, "jszip.min.js"))
