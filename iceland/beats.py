"""Scene "beats": what appears on screen, on which word of the narration (render_v2.py).

scene_plan.json, per scene (next to "visual"):
  "beats": [
    {"at": "<words of the narration>", "show": "text",  "text": "...", "style": "head|key|example|note|arrow"},
    {"at": "...", "show": "runes", "runes": "ᛏᛅᚱᚢ", "size": "big|mid|small",
         "gloss": ["t","a","r","o"], "label": "...", "step": 0.4 | "at_each": ["ティー", ...], "letters": true},
    {"at": "...", "show": "table", "headers": [...], "rows": [[...], ...], "step": 0.9 | "row_at": ["...", ...]},
    {"at": "...", "show": "mark",  "target": <index of an earlier beat>, "index": <letter in it>, "kind": "ring|underline|strike"},
    {"at": "...", "show": "read",  "target": <index of a runes beat>, "readings": [["t","d"], ...], "step": 0.75},
    {"at": "...", "show": "circle", "runes": "ᛁᛋ", "step": 0.4, "label": "氷", "upright": false},
    {"at": "...", "show": "swap",  "target": <index of a circle beat>, "runes": "ᛏᚱᛁᚠᛅ", "step": 0.3, "label": "降雪"},
    {"at": "...", "show": "clear"}                       # a new page: what is on screen goes away
  ]
  "at": a piece of the narration text, exactly as written; the beat appears when it is said (Whisper word times),
        searching after the previous beat. "delay": seconds after that. "row": true = on the same line as the
        previous beat. "cell": [row, column | "all"] = a grid page (two or three columns to compare).
  "circle": the channel's own plain ring (one thin line, a small start mark at the top); the runes go round it from the
        top, clockwise, one by one ("step"), each turned with the ring (bottom toward the centre; "upright": true keeps
        them upright); "label" in the middle. "mark" with "index" rings one letter of it (the word shown at that time).
        "swap": the letters of the circle go away and the new runes come in one by one on the same ring.
  Items of a page are laid out together (centred, above the caption area) and appear one by one.

Every scene except intro / outro should show something new at least every 4 s (gaps() measures it).
"""
from __future__ import annotations

import math

from PIL import Image, ImageDraw, ImageFilter

import glyphs
from render_episode import W, H, hexcol, tw, draw_text

TOP, BOTTOM = 70, 815             # drawing area; the captions and the AI note are below BOTTOM
STYLE = {"head": (50, "accent", "Bold"), "key": (84, "text", "Bold"), "example": (62, "text", "Bold"),
         "note": (46, "note", "Medium"), "arrow": (64, "accent", "Bold")}
RUNE_SIZE = {"big": 300, "mid": 190, "small": 110}
GAP_Y, GAP_X = 24, 48


def layer(s: str, size: int, fill, weight="Bold") -> Image.Image:
    pad = max(16, size // 4)
    w, h = int(tw(s, size, weight)) + pad * 2, int(size * 1.45) + pad * 2
    im = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    sh = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    draw_text(ImageDraw.Draw(sh), pad, pad, s, size, (0, 0, 0, 230), weight)
    sh = sh.filter(ImageFilter.GaussianBlur(max(3, size // 12)))
    im.alpha_composite(sh, (2, 3)); im.alpha_composite(sh, (0, 0))
    draw_text(ImageDraw.Draw(im), pad, pad, s, size, fill, weight)
    return im


def tight(im: Image.Image, m=10, box=None) -> Image.Image:
    b = box or im.getchannel("A").point(lambda v: 255 if v > 40 else 0).getbbox() or (0, 0, im.width, im.height)
    return im.crop((max(0, b[0] - m), max(0, b[1] - m), min(im.width, b[2] + m), min(im.height, b[3] + m)))


class Item:
    def __init__(self, beat, idx):
        self.b, self.idx, self.parts, self.w, self.h = beat, idx, [], 0, 0
        self.glyph_boxes = []        # runes: (x0, y0, x1, y1) relative to the item, per letter
        self.reading_y = None


def colors(D):
    c = D["colors"]
    return {"text": hexcol(c["text"]), "accent": hexcol(c["accent"]), "rune": hexcol(c["rune"]),
            "note": tuple(int(v * 0.86 + 255 * 0.0) for v in hexcol(c["text"])[:3]) + (255,), "strike": (235, 96, 80, 255)}


def measure(it: Item, k: float, C, reads):
    """Make the item's images at scale k; parts = [(dx, dy, img, which)] relative to the item's top-left."""
    b = it.b; it.parts = []; it.glyph_boxes = []
    kind = b["show"]
    if kind == "text":
        size, col, wt = STYLE[b.get("style", "example")]
        im = tight(layer(b["text"], max(26, int(size * k)), C[col], wt))
        it.parts = [(0, 0, im, "all")]; it.w, it.h = im.width, im.height
    elif kind == "runes":
        g = list(b["runes"])
        size = int(RUNE_SIZE.get(b.get("size", "mid"), 190) * k)
        if len(g) > 1:
            size = min(size, int(1650 / (len(g) * 0.95)))
        col = C["text"] if b.get("letters") else C["rune"]
        ims = [layer(x, size, col, "Bold") for x in g]
        hmax = max(i.height for i in ims)
        un = None
        for i in ims:                                  # one vertical crop for all (same baseline)
            bb = i.getchannel("A").point(lambda v: 255 if v > 40 else 0).getbbox()
            if bb:
                un = bb if un is None else (min(un[0], bb[0]), min(un[1], bb[1]), max(un[2], bb[2]), max(un[3], bb[3]))
        y0, y1 = (un[1] - 8, un[3] + 8) if un else (0, hmax)
        adv = max(size * 0.62, max(i.width for i in ims) * 0.62) + size * 0.25
        x = 0; gl = []
        for i in ims:
            bb = i.getchannel("A").getbbox() or (0, 0, i.width, i.height)
            c = i.crop((bb[0], y0, bb[2], y1)); gl.append(c)
        cell = max(c.width for c in gl) + size * 0.18
        cell = max(cell, adv * 0.8)
        y = 0
        for n, c in enumerate(gl):
            cx = cell * n + cell / 2
            it.parts.append((int(cx - c.width / 2), 0, c, ("glyph", n)))
            it.glyph_boxes.append((cx - c.width / 2, 0, cx + c.width / 2, c.height))
        y = max(c.height for c in gl)
        wtot = cell * len(gl)
        if b.get("gloss"):
            gs = max(30, int(size * 0.26))
            for n, s in enumerate(b["gloss"]):
                im = tight(layer(s, gs, C["accent"], "Bold"))
                cx = cell * n + cell / 2
                it.parts.append((int(cx - im.width / 2), int(y + 6), im, ("gloss", n)))
            y += int(gs * 1.35) + 6
        if it.idx in reads:
            it.reading_y = y + 8
            y += int(max(34, size * 0.2) * 1.5) + 16
        if b.get("label"):
            im = tight(layer(b["label"], max(30, int(44 * k)), C["text"], "Bold"))
            if im.width > wtot:                                 # a wide label: the letters move to its middle
                off = (im.width - wtot) / 2
                it.parts = [(dx + int(off), dy, img, w) for dx, dy, img, w in it.parts]
                it.glyph_boxes = [(a + off, b2, c + off, d) for a, b2, c, d in it.glyph_boxes]
                wtot = im.width
            it.parts.append((int(wtot / 2 - im.width / 2), int(y + 10), im, "label"))
            y += im.height + 10
        it.w, it.h = int(wtot), int(y)
    elif kind == "circle":
        R = int(225 * k)
        words = [(b["runes"], b.get("label"))] + [(w["runes"], w.get("label")) for w in getattr(it, "swaps", [])]
        size = int(min(150, 2 * math.pi * R / max(6, max(len(w[0]) for w in words)) * 0.62) * max(k, 0.5))
        half = R + 50
        it.w = it.h = 2 * half
        c = half
        ringim = Image.new("RGBA", (2 * half, 2 * half), (0, 0, 0, 0))
        sh = Image.new("RGBA", ringim.size, (0, 0, 0, 0))
        ImageDraw.Draw(sh).ellipse([c - R, c - R, c + R, c + R], outline=(0, 0, 0, 200), width=12)
        ringim.alpha_composite(sh.filter(ImageFilter.GaussianBlur(6)))
        dr = ImageDraw.Draw(ringim)
        dr.ellipse([c - R, c - R, c + R, c + R], outline=C["text"][:3] + (215,), width=max(3, int(5 * k)))
        m = max(10, int(16 * k))                       # the start mark: a small triangle on the ring, pointing down
        dr.polygon([(c - m, c - R - m * 2 - 4), (c + m, c - R - m * 2 - 4), (c, c - R - 4)], fill=C["accent"])
        it.parts = [(0, 0, ringim, "ring")]
        rg = R - size * 0.62                            # letters inside the ring
        it.words = []
        for runes, label in words:
            parts, boxes = [], []
            g = list(runes)
            for n, ch in enumerate(g):
                th = 2 * math.pi * n / len(g)
                gi = tight(layer(ch, size, C["rune"], "Bold"))
                if not b.get("upright"):
                    gi = gi.rotate(-math.degrees(th), resample=Image.BICUBIC, expand=True)
                x, y = c + rg * math.sin(th), c - rg * math.cos(th)
                parts.append((int(x - gi.width / 2), int(y - gi.height / 2), gi, ("glyph", n)))
                boxes.append((x - gi.width / 2, y - gi.height / 2, x + gi.width / 2, y + gi.height / 2))
            if label:
                li = tight(layer(label, max(30, int(56 * k)), C["text"], "Bold"))
                parts.append((int(c - li.width / 2), int(c - li.height / 2), li, "label"))
            it.words.append((parts, boxes))
        it.parts += it.words[0][0]
        it.glyph_boxes = it.words[0][1]
    elif kind == "table":
        heads, rows = b.get("headers") or [], b["rows"]
        ncol = max(len(x) for x in ([heads] if heads else []) + rows)
        size = max(28, int(54 * k)); hs = max(24, int(38 * k))
        cells = [[tight(layer(str(c), size, C["rune"] if any(glyphs.is_rune(ch) for ch in str(c)) else C["text"], "Medium"))
                  for c in row] for row in rows]
        hims = [tight(layer(str(h), hs, C["accent"], "Bold")) for h in heads]
        cw = [max([cells[r][i].width for r in range(len(rows)) if i < len(cells[r])] + ([hims[i].width] if i < len(hims) else [0])) + int(60 * k)
              for i in range(ncol)]
        rh = int(size * 1.32)
        y = 0
        if hims:
            x = 0
            for i, im in enumerate(hims):
                it.parts.append((int(x + cw[i] / 2 - im.width / 2), 0, im, "head")); x += cw[i]
            y = int(hs * 1.4)
        wtot = sum(cw)
        band = Image.new("RGBA", (wtot + 40, rh - 6), (0, 0, 0, 0))
        ImageDraw.Draw(band).rectangle([12, 4, wtot + 28, rh - 10], fill=(0, 0, 0, 80))
        band = band.filter(ImageFilter.GaussianBlur(8))
        for r, row in enumerate(cells):
            it.parts.append((-20, y + 3, band, ("row", r)))
            x = 0
            for i, im in enumerate(row):
                it.parts.append((int(x + cw[i] / 2 - im.width / 2), int(y + rh / 2 - im.height / 2), im, ("row", r))); x += cw[i]
            y += rh
        it.w, it.h = wtot, y
    else:
        it.w = it.h = 0


def circled(r):
    """a row with one circle and other items: (circle, the others) -- they stand in a column right of it"""
    cs = [i for i in r if i.b["show"] == "circle"]
    if len(cs) == 1 and len(r) > 1:
        return cs[0], [i for i in r if i is not cs[0]]
    return None


def row_w(r):
    if circled(r):
        ci, col = circled(r)
        return ci.w + GAP_X + max(i.w for i in col)
    return sum(i.w for i in r) + GAP_X * (len(r) - 1)


def row_h(r):
    if circled(r):
        ci, col = circled(r)
        return max(ci.h, sum(i.h for i in col) + GAP_Y * (len(col) - 1))
    return max([i.h for i in r] + [0])


def layout(page, k, C, reads):
    """page: [Item] (text / runes / table) -> positions (x, y) per item, total height; at scale k."""
    for it in page:
        measure(it, k, C, reads)
    grid = any("cell" in it.b for it in page)
    rows = []
    if grid:
        nrow = max(it.b["cell"][0] for it in page) + 1
        ncol = max([it.b["cell"][1] for it in page if it.b["cell"][1] != "all"] + [0]) + 1
        colw = min(1700 / ncol, 840)
        rows = [[it for it in page if it.b["cell"][0] == r] for r in range(nrow)]
        too_wide = any(it.w > (1700 if it.b["cell"][1] == "all" else colw - 30) for it in page)
    else:
        for it in page:
            if it.b.get("row") and rows:
                rows[-1].append(it)
            else:
                rows.append([it])
        too_wide = any(row_w(r) > 1700 for r in rows)
    heights = [row_h(r) for r in rows]
    total = sum(heights) + GAP_Y * max(0, len([h for h in heights if h]) - 1)
    pos = {}
    top = max(TOP, min(440 - total / 2, BOTTOM - total))
    y = top
    for r, hgt in zip(rows, heights):
        if grid:
            for it in r:
                c = it.b["cell"][1]
                cx = W / 2 if c == "all" else W / 2 + (c - (ncol - 1) / 2) * colw
                pos[it.idx] = (int(cx - it.w / 2), int(y + hgt / 2 - it.h / 2))
        elif circled(r):                                  # a circle with its text items in one column to its right
            ci, col = circled(r)
            x = W / 2 - row_w(r) / 2
            pos[ci.idx] = (int(x), int(y + hgt / 2 - ci.h / 2))
            ch = sum(i.h for i in col) + GAP_Y * (len(col) - 1)
            yy = y + hgt / 2 - ch / 2
            for it in col:
                pos[it.idx] = (int(x + ci.w + GAP_X), int(yy)); yy += it.h + GAP_Y
        else:
            wsum = sum(i.w for i in r) + GAP_X * (len(r) - 1)
            x = W / 2 - wsum / 2
            for it in r:
                pos[it.idx] = (int(x), int(y + hgt / 2 - it.h / 2)); x += it.w + GAP_X
        y += hgt + (GAP_Y if hgt else 0)
    return pos, total, too_wide


def ring(box, col, pad=16, width=7):
    x0, y0, x1, y1 = box
    w, h = int(x1 - x0 + pad * 2 + width * 2), int(y1 - y0 + pad * 2 + width * 2)
    im = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    ImageDraw.Draw(im).ellipse([width, width, w - width, h - width], outline=col, width=width)
    return im, (int(x0 - pad - width), int(y0 - pad - width))


def build(scene_no, beats, r, D, clock):
    """-> (elements [(t_on, t_off, img, (x, y))], warnings [str]). Times are absolute (episode seconds)."""
    C = colors(D)
    ns = r["narration_start"]
    warn = []
    # 1) times
    times, cursor = [], ns
    for i, b in enumerate(beats):
        t = None
        if b.get("at"):
            rel = clock(scene_no)(b["at"], cursor - ns)
            if rel is None:
                warn.append(f"scene {scene_no} beat {i}: 「{b['at']}」 not found in the narration after {cursor - ns:.1f}s")
            else:
                t = ns + rel
        if t is None:
            t = cursor + 0.8
        cursor = t
        times.append(max(r["start"], t + float(b.get("delay", 0))))

    def seq(b, t0, n):
        """times of the n parts of a beat (letters / rows)"""
        if b.get("at_each") or b.get("row_at"):
            out, cur = [], t0
            for frag in (b.get("at_each") or b.get("row_at")):
                rel = clock(scene_no)(frag, cur - ns)
                if rel is None:
                    warn.append(f"scene {scene_no}: 「{frag}」 not found"); t = cur + 0.6
                else:
                    t = ns + rel
                out.append(max(t, cur)); cur = out[-1]
            return (out + [out[-1]] * n)[:n]
        st = float(b.get("step", 0.35))
        return [t0 + st * j for j in range(n)]
    # 2) pages
    pages, cur = [], []
    for i, b in enumerate(beats):
        if b["show"] == "clear":
            pages.append((cur, times[i])); cur = []
        else:
            cur.append(i)
    pages.append((cur, None))
    reads = {b["target"] for b in beats if b["show"] == "read"}
    el = []
    for idxs, t_end in pages:
        items = {i: Item(beats[i], i) for i in idxs if beats[i]["show"] in ("text", "runes", "table", "circle")}
        swaps = {}                                      # circle index -> [swap beat indices] (this page, in order)
        for i in idxs:
            if beats[i]["show"] == "swap":
                if beats[i].get("target") in items and beats[beats[i]["target"]]["show"] == "circle":
                    swaps.setdefault(beats[i]["target"], []).append(i)
                else:
                    warn.append(f"scene {scene_no} beat {i}: swap target {beats[i].get('target')} is not a circle on this page")
        for ci, sw in swaps.items():
            items[ci].swaps = [beats[j] for j in sw]

        def word_at(ci, t):                             # which word of circle ci is shown at time t
            w = 0
            for n, j in enumerate(swaps.get(ci, [])):
                if times[j] <= t + 1e-6:
                    w = n + 1
            return w
        k = 1.0
        for _ in range(6):
            pos, total, wide = layout(list(items.values()), k, C, reads)
            if total <= BOTTOM - TOP and not wide:
                break
            k *= min(0.92, (BOTTOM - TOP) / max(1, total)) if total > BOTTOM - TOP else 0.9
        if total > BOTTOM - TOP or wide:
            warn.append(f"scene {scene_no}: a page does not fit even at scale {k:.2f}")
        for i in idxs:
            b, t0 = beats[i], times[i]
            if i in items:
                it = items[i]; ox, oy = pos[i]
                n = len(b.get("runes", "")) if b["show"] in ("runes", "circle") else len(b.get("rows", []))
                ts = seq(b, t0, n) if b["show"] in ("runes", "table", "circle") and (b.get("step", None) != 0 or b.get("row_at")) else [t0] * max(1, n)
                last = ts[-1] if ts else t0
                off = times[swaps[i][0]] if swaps.get(i) else t_end    # a circle's first word goes at its first swap
                for dx, dy, img, which in it.parts:
                    if b["show"] == "circle" and which != "ring":
                        ton = ts[which[1]] if isinstance(which, tuple) else last
                        el.append((ton, off, img, (ox + dx, oy + dy)))
                        continue
                    if isinstance(which, tuple) and which[0] in ("glyph", "gloss", "row"):
                        ton = ts[which[1]]
                    elif which == "label":
                        ton = last
                    else:
                        ton = t0
                    el.append((ton, t_end, img, (ox + dx, oy + dy)))
                it.pos = (ox, oy)
            elif b["show"] == "mark":
                tgt = items.get(b["target"])
                if not tgt:
                    warn.append(f"scene {scene_no} beat {i}: mark target {b['target']} is not on this page"); continue
                ox, oy = tgt.pos
                kind = b.get("kind", "ring" if "index" in b else "underline")
                boxes = tgt.words[word_at(tgt.idx, t0)][1] if getattr(tgt, "words", None) else tgt.glyph_boxes
                if kind == "ring" and boxes:
                    gb = boxes[min(int(b.get("index", 0)), len(boxes) - 1)]
                    im, (dx, dy) = ring(gb, C["accent"])
                    el.append((t0, t_end, im, (ox + dx, oy + dy)))
                elif kind == "strike":
                    im = Image.new("RGBA", (tgt.w + 20, tgt.h + 20), (0, 0, 0, 0))
                    ImageDraw.Draw(im).line([(10, tgt.h // 2 + 10), (tgt.w + 10, tgt.h // 2 + 10)], fill=C["strike"], width=8)
                    el.append((t0, t_end, im, (ox - 10, oy - 10)))
                else:
                    im = Image.new("RGBA", (tgt.w, 14), (0, 0, 0, 0))
                    ImageDraw.Draw(im).rounded_rectangle([6, 2, tgt.w - 6, 12], radius=5, fill=C["accent"])
                    el.append((t0, t_end, im, (ox, oy + tgt.h - 4)))
            elif b["show"] == "swap":
                ci = b.get("target")
                if ci not in swaps or i not in swaps[ci]:
                    continue
                tgt = items[ci]
                ox, oy = tgt.pos
                n_sw = swaps[ci].index(i)
                parts, _ = tgt.words[n_sw + 1]
                nxt = swaps[ci][n_sw + 1] if n_sw + 1 < len(swaps[ci]) else None
                off = times[nxt] if nxt is not None else t_end
                ts = seq(b, t0 + 0.25, len(b["runes"]))
                for dx, dy, img, which in parts:
                    ton = ts[which[1]] if isinstance(which, tuple) else ts[-1]
                    el.append((ton, off, img, (ox + dx, oy + dy)))
            elif b["show"] == "read":
                tgt = items.get(b["target"])
                if not tgt or not tgt.glyph_boxes:
                    warn.append(f"scene {scene_no} beat {i}: read target {b['target']} is not runes on this page"); continue
                ox, oy = tgt.pos
                n = len(tgt.glyph_boxes)
                order = range(n - 1, -1, -1) if b.get("dir") == "rtl" else range(n)
                st = float(b.get("step", 0.75))
                for j, g in enumerate(order):
                    tj = t0 + st * j
                    nxt = t0 + st * (j + 1) if j < n - 1 else tj + 1.2
                    im, (dx, dy) = ring(tgt.glyph_boxes[g], C["accent"])
                    el.append((tj, nxt, im, (ox + dx, oy + dy)))
                    rd = (b.get("readings") or [])[g] if g < len(b.get("readings") or []) else []
                    if rd:
                        size = max(34, int((tgt.glyph_boxes[g][3] - tgt.glyph_boxes[g][1]) * 0.2))
                        im2 = tight(layer(" / ".join(rd), size, C["accent"], "Bold"))
                        cx = (tgt.glyph_boxes[g][0] + tgt.glyph_boxes[g][2]) / 2
                        el.append((tj + 0.1, t_end, im2, (int(ox + cx - im2.width / 2), int(oy + (tgt.reading_y or tgt.h) ))))
    # nothing below the drawing area
    for t_on, _, im, (x, y) in el:
        if y + im.height > BOTTOM + 12 or y < TOP - 30:
            warn.append(f"scene {scene_no}: an element reaches y {y}..{y + im.height} (allowed {TOP}..{BOTTOM})"); break
    return el, warn


def gaps(tl, scene_events):
    """-> {scene: (longest time with nothing new, from, to)}; the countdown of a quiz counts as something happening."""
    out = {}
    for r in tl["scenes"]:
        if r["section"] in ("intro", "outro") or r["scene"] not in scene_events:
            continue
        end = r["end"]
        pz = next((p for p in tl["pauses"] if p["after_scene"] == r["scene"] and p.get("countdown")), None)
        if pz:
            end = pz["start"]
        ev = sorted({round(t, 3) for t in scene_events[r["scene"]] if r["start"] - 1e-3 <= t < end} | {r["start"]})
        pts = ev + [end]
        best = max(((b - a, a, b) for a, b in zip(pts, pts[1:])), default=(0, r["start"], end))
        out[r["scene"]] = tuple(round(x, 2) for x in best)
    return out
