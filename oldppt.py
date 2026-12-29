"""Old PowerPoint 97-2003 .ppt files, slide by slide: where each text and picture sits, its size and
colors. Enough to draw the slides in the browser without LibreOffice or PowerPoint. What isn't read:
animations, WordArt effects, charts and drawings kept only as Windows metafiles (shown as a frame)."""
import struct
from collections import namedtuple

import olefile

UNIT = 6                              # PowerPoint's own unit is 1/576 inch; pages use 1/96
EMU = 9525                            # EMUs per 1/96 inch
Rec = namedtuple("Rec", "ver inst type start end")     # start/end: the record's contents
PICTURES = {0xF01A: "emf", 0xF01B: "wmf", 0xF01C: "pict", 0xF01D: "image/jpeg", 0xF01E: "image/png",
            0xF01F: "bmp", 0xF029: "tiff", 0xF02A: "image/jpeg"}
SHAPES = {1: "rect", 2: "round", 3: "ellipse", 4: "diamond", 5: "triangle", 13: "right", 66: "left", 67: "down",
          68: "up", 20: "line", 32: "line", 33: "line", 34: "line", 38: "line", 75: "rect", 202: "rect", 109: "rect"}
TITLES = (0, 6)
BASE_TYPE = {5: 1, 6: 0, 7: 1, 8: 1}  # text types that start from another one's style


def u16(b, o): return struct.unpack_from("<H", b, o)[0]
def i16(b, o): return struct.unpack_from("<h", b, o)[0]
def u32(b, o): return struct.unpack_from("<I", b, o)[0]
def i32(b, o): return struct.unpack_from("<i", b, o)[0]


def records(b, start, end):
    pos = start
    while pos + 8 <= end:
        head, kind, size = struct.unpack_from("<HHI", b, pos)
        yield Rec(head & 15, head >> 4, kind, pos + 8, min(pos + 8 + size, end))
        pos += 8 + size


def find(b, rec, *kinds):
    """The first record at this path of types below `rec`, or None."""
    for kind in kinds:
        rec = next((r for r in records(b, rec.start, rec.end) if r.type == kind), None)
        if rec is None:
            return None
    return rec


class OldPpt:
    def __init__(self, path):
        with olefile.OleFileIO(path) as ole:
            if not ole.exists("PowerPoint Document"):
                raise RuntimeError("not a PowerPoint 97-2003 file")
            self.b = ole.openstream("PowerPoint Document").read()
            self.pics = ole.openstream("Pictures").read() if ole.exists("Pictures") else b""
        b = self.b
        persist, doc = {}, None
        for r in records(b, 0, len(b)):
            if r.type == 0x1772:                                   # where each slide starts (later ones win)
                p = r.start
                while p + 4 <= r.end:
                    head = u32(b, p)
                    first, count = head & 0xFFFFF, head >> 20
                    for k in range(count):
                        if p + 8 + 4 * k <= r.end:
                            persist[first + k] = u32(b, p + 4 + 4 * k)
                    p += 4 + 4 * count
            elif r.type == 1000:
                doc = r
        if doc is None:
            raise RuntimeError("no slides found in it")
        self.persist = persist
        atom = find(b, doc, 1001)
        self.width, self.height = (i32(b, atom.start) / UNIT, i32(b, atom.start + 4) / UNIT) if atom else (960, 720)
        self.fonts = {}
        env = find(b, doc, 1010)
        fonts = env and find(b, env, 2005)
        if fonts:
            for r in records(b, fonts.start, fonts.end):
                if r.type == 4023:
                    self.fonts[r.inst] = b[r.start:r.start + 64].decode("utf-16-le", "replace").split("\0")[0]
        other = env and next((r for r in records(b, env.start, env.end) if r.type == 4003), None)
        self.default_style = {4: self.master_style(other)} if other else {}
        self.blips = []
        store = find(b, doc, 1035, 0xF000, 0xF001)
        if store:
            for r in records(b, store.start, store.end):
                self.blips.append(u32(b, r.start + 28) if r.type == 0xF007 and r.end - r.start >= 36 else None)
        self.masters, self.slides = {}, []
        for r in records(b, doc.start, doc.end):
            if r.type != 0x0FF0 or r.inst not in (0, 1):
                continue
            texts = None
            for t in records(b, r.start, r.end):
                if t.type == 0x03F3:
                    pid, slide_id = u32(b, t.start), u32(b, t.start + 12)
                    texts = []
                    if r.inst == 1:
                        self.masters[slide_id] = pid
                    else:
                        self.slides.append((pid, texts))
                elif texts is not None:
                    if t.type == 0x0F9F:
                        texts.append([])
                    if texts:
                        texts[-1].append(t)
        self.cache = {}

    def container(self, pid):
        """A slide or master by its persist id."""
        pos = self.persist.get(pid)
        if pos is None or pos + 8 > len(self.b):
            return None
        return next(records(self.b, pos, len(self.b)), None)

    # ---- pictures

    def picture(self, n):
        """(kind, bytes) of picture n (counted from 1). kind is an image type the browser knows, or a name."""
        if not 0 < n <= len(self.blips) or self.blips[n - 1] is None or self.blips[n - 1] + 8 > len(self.pics):
            return None
        r = next(records(self.pics, self.blips[n - 1], len(self.pics)), None)
        if r is None or r.type not in PICTURES:
            return None
        kind = PICTURES[r.type]
        if not kind.startswith("image/"):
            return kind, b""
        skip = 17 if r.inst & 1 == 0 else 33               # an odd number means it has two ids
        return kind, self.pics[r.start + skip:r.end]

    # ---- styles

    def paragraph_style(self, p, end):
        b, out = self.b, {}
        mask = u32(b, p)
        p += 4
        if mask & 0xF:
            flags = u16(b, p)
            p += 2
            if mask & 1:
                out["bullet"] = bool(flags & 1)
        if mask & 0x80:
            out["char"] = chr(u16(b, p))
            p += 2
        if mask & 0x10:
            out["bfont"] = self.fonts.get(u16(b, p), "")
            p += 2
        if mask & 0x40:
            out["bsize"] = i16(b, p)
            p += 2
        if mask & 0x20:
            out["bcolor"] = b[p:p + 4]
            p += 4
        if mask & 0x800:
            out["align"] = u16(b, p)
            p += 2
        for bit, name in ((0x1000, "line"), (0x2000, "before"), (0x4000, "after"), (0x100, "left"), (0x400, "indent")):
            if mask & bit:
                out[name] = i16(b, p)
                p += 2
        if mask & 0x8000:
            p += 2
        if mask & 0x100000:
            p += 2 + 4 * u16(b, p)
        for bit in (0x10000, 0xE0000, 0x200000):
            if mask & bit:
                p += 2
        return out, p

    def character_style(self, p, end):
        b, out = self.b, {}
        mask = u32(b, p)
        p += 4
        if mask & 0xFFFF:
            style = u16(b, p)
            p += 2
            for bit, name in ((1, "bold"), (2, "italic"), (4, "under")):
                if mask & bit:
                    out[name] = bool(style & bit)
        if mask & 0x10000:
            out["font"] = self.fonts.get(u16(b, p), "")
            p += 2
        for bit in (0x200000, 0x400000, 0x800000):
            if mask & bit:
                p += 2
        if mask & 0x20000:
            out["size"] = u16(b, p)
            p += 2
        if mask & 0x40000:
            out["color"] = b[p:p + 4]
            p += 4
        if mask & 0x80000:
            out["raise"] = i16(b, p)
            p += 2
        return out, p

    def master_style(self, r):
        """A TxMasterStyleAtom -> one (paragraph, character) style for each indent level."""
        levels, p = [], r.start + 2
        try:
            for _ in range(min(u16(self.b, r.start), 5)):
                if r.inst >= 5:
                    p += 2
                para, p = self.paragraph_style(p, r.end)
                char, p = self.character_style(p, r.end)
                levels.append((para, char))
        except struct.error:
            pass
        return levels

    def text_styles(self, atom, length):
        """A StyleTextPropAtom -> ([(length, level, style)], [(length, style)])."""
        b, p, paras, chars = self.b, atom.start, [], []
        try:
            done = 0
            while done < length and p + 10 <= atom.end:
                count, level = u32(b, p), u16(b, p + 4)
                style, p = self.paragraph_style(p + 6, atom.end)
                paras.append((count, min(level, 4), style))
                done += max(count, 1)
            done = 0
            while done < length and p + 8 <= atom.end:
                count = u32(b, p)
                style, p = self.character_style(p + 4, atom.end)
                chars.append((count, style))
                done += max(count, 1)
        except struct.error:
            pass
        return paras, chars

    # ---- colors

    def scheme(self, rec):
        best = None
        for r in records(self.b, rec.start, rec.end):
            if r.type == 2032 and r.end - r.start >= 32 and (best is None or r.inst == 1):
                best = ["#%02x%02x%02x" % tuple(self.b[r.start + 4 * i:r.start + 4 * i + 3]) for i in range(8)]
        return best

    @staticmethod
    def text_color(raw, scheme):
        r, g, b, idx = raw
        return scheme[idx] if idx < 8 else "#%02x%02x%02x" % (r, g, b)

    @staticmethod
    def fill_color(value, scheme):
        if value >> 24 == 8:
            return scheme[value & 7]
        if value >> 24 & 0x10:                              # worked out from other colors: leave it out
            return None
        return "#%02x%02x%02x" % (value & 255, value >> 8 & 255, value >> 16 & 255)

    # ---- shapes

    def options(self, sp):
        props = {}
        for r in records(self.b, sp.start, sp.end):
            if r.type == 0xF00B:
                for i in range(r.inst):
                    if r.start + 6 * i + 6 <= r.end:
                        key, value = struct.unpack_from("<HI", self.b, r.start + 6 * i)
                        props[key & 0x3FFF] = value
        return props

    def paint(self, props, scheme, kind, is_text):
        """Fill and outline of a shape."""
        out = {}
        bools = props.get(447, 0)
        filled = bool(bools & 0x10) if bools & 0x100000 else not is_text and kind not in ("line", None)
        if filled:
            if props.get(384) in (2, 3) and props.get(390):
                out["fillpic"] = props[390]
            else:
                color = self.fill_color(props.get(385, 0x08000004), scheme)
                if color:
                    out["fill"] = color
                if props.get(384, 0) >= 4 and color:
                    back = self.fill_color(props.get(387, 0x08000000), scheme)
                    if back:
                        out["fill2"] = back
                        out["angle"] = struct.unpack("<i", struct.pack("<I", props.get(395, 0)))[0] / 65536
                if props.get(386, 65536) < 65536:
                    out["opacity"] = round(props[386] / 65536, 2)
        bools = props.get(511, 0)
        lined = bool(bools & 8) if bools & 0x80000 else not is_text and kind is not None
        if lined:
            color = self.fill_color(props.get(448, 0x08000001), scheme)
            if color:
                out["line"], out["lw"] = color, round(props.get(459, 9525) / EMU, 2)
        return out

    def anchor(self, sp, transform):
        b = self.b
        for r in records(b, sp.start, sp.end):
            if r.type == 0xF010:
                if r.end - r.start >= 16:
                    top, left, right, bottom = struct.unpack_from("<4i", b, r.start)
                elif r.end - r.start >= 8:
                    top, left, right, bottom = struct.unpack_from("<4h", b, r.start)
                else:
                    continue
                return [left / UNIT, top / UNIT, right / UNIT, bottom / UNIT]
            if r.type == 0xF00F and r.end - r.start >= 16 and transform:
                x1, y1, x2, y2 = struct.unpack_from("<4i", b, r.start)
                sx, sy, dx, dy = transform
                return [x1 * sx + dx, y1 * sy + dy, x2 * sx + dx, y2 * sy + dy]
        return None

    def shapes(self, group, transform):
        """Every shape in a group, with groups inside it, as (record, id/flags/type, box)."""
        first = True
        inner = transform
        for r in records(self.b, group.start, group.end):
            if r.type == 0xF004:
                fsp = find(self.b, r, 0xF00A)
                if not fsp:
                    continue
                flags = u32(self.b, fsp.start + 4)
                box = self.anchor(r, transform)
                if first:                                    # the group's own coordinates
                    first = False
                    space = find(self.b, r, 0xF009)
                    if space and box and not flags & 4:
                        x1, y1, x2, y2 = struct.unpack_from("<4i", self.b, space.start)
                        if x2 != x1 and y2 != y1:
                            sx, sy = (box[2] - box[0]) / (x2 - x1), (box[3] - box[1]) / (y2 - y1)
                            inner = (sx, sy, box[0] - x1 * sx, box[1] - y1 * sy)
                    continue
                if not flags & 8:
                    yield r, fsp, flags, self.anchor(r, inner)
            elif r.type == 0xF003:
                yield from self.shapes(r, inner)

    def text(self, recs, styles, scheme, kind_of_text, box_props):
        """Text records -> paragraphs [{align, level, bullet, runs: [{t, size, color, ...}]}]."""
        body, kind, style_atom = None, kind_of_text, None
        for r in recs:
            if r.type == 0x0F9F and kind is None:
                kind = u32(self.b, r.start)
            elif r.type == 0x0FA0:
                body = self.b[r.start:r.end].decode("utf-16-le", "replace")
            elif r.type == 0x0FA8:
                body = self.b[r.start:r.end].decode("cp1252", "replace")
            elif r.type == 0x0FA1:
                style_atom = r
        if not body or not body.strip("\r\x0b "):
            return [], kind
        kind = 4 if kind is None else kind
        paras, chars = self.text_styles(style_atom, len(body) + 1) if style_atom else ([], [])

        def base(level):
            para, char = {}, {}
            for k in (4, BASE_TYPE.get(kind), kind):
                for lv in range(level + 1) if k is not None else ():
                    got = styles.get(k) or self.default_style.get(k) or []
                    if lv < len(got):
                        para.update(got[lv][0])
                        char.update(got[lv][1])
            return para, char

        ends, at = [], 0
        for count, style in chars:
            at += count
            ends.append((at, style))
        out, pos, p_i, p_end = [], 0, 0, paras[0][0] if paras else len(body) + 1
        for line in body.split("\r"):
            while p_i < len(paras) - 1 and pos >= p_end:
                p_i += 1
                p_end += paras[p_i][0]
            level, own = (paras[p_i][1], paras[p_i][2]) if paras else (0, {})
            para, char = base(level)
            para.update(own)
            runs, i = [], pos
            stop = pos + len(line)
            while i < stop:
                hit = next(((e, s) for e, s in ends if e > i), (stop, {}))
                j = min(max(hit[0], i + 1), stop)
                c = {**char, **hit[1]}
                run = {"t": line[i - pos:j - pos].replace("\x0b", "\n"), "size": c.get("size", 18),
                       "color": self.text_color(c["color"], scheme) if "color" in c else scheme[1]}
                for name in ("bold", "italic", "under", "font", "raise"):
                    if c.get(name):
                        run[name] = c[name]
                runs.append(run)
                i = j
            item = {"runs": runs, "size": char.get("size", 18)}
            if para.get("align"):
                item["align"] = {1: "center", 2: "right", 3: "justify"}.get(para["align"], "left")
            if para.get("bullet") and line.strip():
                item["bullet"] = para.get("char", "\u2022")
                item["bfont"] = para.get("bfont", "")
                if "bcolor" in para:
                    item["bcolor"] = self.text_color(para["bcolor"], scheme)
                if para.get("bsize", 0) > 0:
                    item["bsize"] = para["bsize"]
            for name in ("left", "indent"):
                if para.get(name):
                    item[name] = round(para[name] / UNIT, 1)
            for name in ("line", "before", "after"):           # above 0: percent; below 0: master units
                if para.get(name):
                    item[name] = para[name] if para[name] > 0 else round(para[name] / UNIT, 1)
            out.append(item)
            pos = stop + 1
        while out and not out[-1]["runs"]:
            out.pop()
        return out, kind

    def draw(self, rec, styles, scheme, texts, from_master, number):
        """The shapes of a slide (or of its master, without the placeholders) -> list of boxes."""
        out = []
        dg = find(self.b, rec, 1036, 0xF002)
        group = dg and find(self.b, dg, 0xF003)
        if not group:
            return out
        for sp, fsp, flags, box in self.shapes(group, None):
            if box is None or flags & 0x400:
                continue
            data = find(self.b, sp, 0xF011)
            holder = data and find(self.b, data, 3011)
            place = self.b[holder.start + 4] if holder and holder.end - holder.start >= 5 else 0
            if from_master and place:
                continue
            props = self.options(sp)
            kind = SHAPES.get(fsp.inst)
            box_text = find(self.b, sp, 0xF00D)
            recs = list(records(self.b, box_text.start, box_text.end)) if box_text else []
            outline = next((r for r in recs if r.type == 0x0F9E), None)
            if outline and texts:
                n = u32(self.b, outline.start)
                recs = texts[n] + recs if 0 <= n < len(texts) else recs
            item = {"x": min(box[0], box[2]), "y": min(box[1], box[3]), "w": abs(box[2] - box[0]), "h": abs(box[3] - box[1])}
            if flags & 0x40:
                item["fx"] = 1
            if flags & 0x80:
                item["fy"] = 1
            turn = struct.unpack("<i", struct.pack("<I", props.get(4, 0)))[0] / 65536
            if turn:
                item["turn"] = round(turn, 1)
                if 45 <= turn % 180 < 135:                   # kept as if it were lying on its side
                    cx, cy = item["x"] + item["w"] / 2, item["y"] + item["h"] / 2
                    item["w"], item["h"] = item["h"], item["w"]
                    item["x"], item["y"] = cx - item["w"] / 2, cy - item["h"] / 2
            paras, text_kind = self.text(recs, styles, scheme, None, props)
            item.update(self.paint(props, scheme, kind or ("free" if fsp.inst == 0 else "rect"),
                                   fsp.inst == 202 or bool(place)))
            if fsp.inst == 0 and "fillpic" not in item:       # a free drawing: its outline isn't read
                item.pop("fill", None)
                item.pop("line", None)
            if kind and kind != "rect":
                item["shape"] = kind
            if props.get(260) and fsp.inst in (75, 1, 201, 0):
                item["pic"] = props[260]
                crop = [struct.unpack("<i", struct.pack("<I", props.get(k, 0)))[0] / 65536 for k in (256, 257, 258, 259)]
                if any(crop):
                    item["crop"] = [round(c, 4) for c in crop]   # top, bottom, left, right
            if paras:
                item["text"] = paras
                default = "middle" if text_kind == 6 else "top"
                item["valign"] = {0: "top", 1: "middle", 2: "bottom", 3: "top", 4: "middle", 5: "bottom"}.get(props.get(135), default)
                item["title"] = text_kind in TITLES
                pad = [props.get(k, d) / EMU for k, d in ((129, 91440), (130, 45720), (131, 91440), (132, 45720))]
                item["pad"] = [round(x, 1) for x in pad]
                if props.get(133) == 2:
                    item["nowrap"] = 1
                for para in paras:                            # the slide-number field
                    for run in para["runs"]:
                        if run["t"] == "*" and any(r.type == 4056 for r in recs):
                            run["t"] = str(number)
            if any(k in item for k in ("pic", "text", "fill", "fillpic", "line")):
                for k in "xywh":
                    item[k] = round(item[k], 1)
                out.append(item)
        return out

    def background(self, rec, scheme):
        dg = find(self.b, rec, 1036, 0xF002)
        for r in records(self.b, dg.start, dg.end) if dg else ():
            if r.type == 0xF004:
                fsp = find(self.b, r, 0xF00A)
                if fsp and u32(self.b, fsp.start + 4) & 0x400:
                    got = self.paint(self.options(r), scheme, "rect", False)
                    return {k: got[k] for k in ("fill", "fill2", "angle", "fillpic") if k in got}
        return {}

    def slide(self, n):
        """Slide n (from 1): {"bg": {...}, "items": [...]}, positions in 1/96 inch."""
        pid, texts = self.slides[n - 1]
        rec = self.container(pid)
        if rec is None:
            return {"bg": {}, "items": []}
        atom = find(self.b, rec, 1007)
        master_id, flags = (u32(self.b, atom.start + 12), u16(self.b, atom.start + 20)) if atom else (0, 7)
        chain, seen = [], set()                              # its master, and that one's master
        while master_id in self.masters and master_id not in seen:
            seen.add(master_id)
            m = self.container(self.masters[master_id])
            if m is None:
                break
            chain.append(m)
            up = find(self.b, m, 1007) if m.type == 1006 else None
            master_id = u32(self.b, up.start + 12) if up else 0
        own = self.scheme(rec)
        scheme = (None if flags & 2 and chain else own) or next(filter(None, map(self.scheme, chain)), None) or own \
            or ["#ffffff", "#000000", "#808080", "#000000", "#bbe0e3", "#333399", "#009999", "#99cc00"]
        styles = dict(self.default_style)
        for m in reversed(chain):
            for r in records(self.b, m.start, m.end):
                if r.type == 4003:
                    styles[r.inst] = self.master_style(r)
        bg = self.background(chain[0] if flags & 4 and chain else rec, scheme)
        items = self.draw(chain[0], styles, scheme, None, True, n) if flags & 1 and chain else []
        return {"bg": bg or {"fill": scheme[0]}, "items": items + self.draw(rec, styles, scheme, texts, False, n)}

    def hidden(self, n):
        rec = self.container(self.slides[n - 1][0])
        info = rec and find(self.b, rec, 1017)
        return bool(info and info.end - info.start >= 12 and u16(self.b, info.start + 10) & 4)


def slides(path):
    """Everything the viewer needs: {"w", "h", "slides": [...]}"""
    deck = OldPpt(path)
    return {"w": deck.width, "h": deck.height, "slides": [deck.slide(n) for n in range(1, len(deck.slides) + 1)]}


def text_of(slide):
    return ["".join(r["t"] for r in p["runs"]) for item in slide["items"] for p in item.get("text", [])]


def images(path):
    """The pictures on each slide, for picture search: [{blob, page, alt, title, body}]"""
    deck, out = OldPpt(path), []
    for n in range(1, len(deck.slides) + 1):
        slide = deck.slide(n)
        lines = [t for t in text_of(slide) if t.strip()]
        title = next(("".join(r["t"] for p in i["text"] for r in p["runs"]) for i in slide["items"] if i.get("title")), "")
        for item in slide["items"]:
            got = deck.picture(item["pic"]) if item.get("pic") else None
            if got and got[1]:
                out.append({"blob": got[1], "page": n, "alt": "", "title": title.strip() or (lines[0] if lines else ""),
                            "body": "\n".join(lines)[:6000]})
    return out
