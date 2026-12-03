"""Episode picture, edit style v2 (2026-12-02) - for review next to the current style (render_episode.py).

usage (Style-Bert-VITS2 venv python):
  python iceland/render_v2.py "<episode folder>" [--clip 30-90]
  -> <episode>/確認用_v2/<code>_本編_v2.mp4 (this picture + the audio of <code>_本編.mp4, same timeline) and,
     with --clip, <code>_旧_<a>-<b>.mp4 / <code>_新_<a>-<b>.mp4 (the same part of both versions). Nothing else is changed.

Style (the owner's notes, 2026-12-02):
  - no scene counter, no "channel / code" label (the channel name is in the intro and the outro only)
  - no black rounded panels: text and tables sit on the picture with a soft shadow or a faint band
  - a scene with nothing to show (title only) shows no heading: the background large, slowly zooming, captions only
  - things appear when the narration says them (Whisper word times): runes / words one by one, tables row by row
  - the thing to show is large and in the middle; the heading is short (parentheses dropped) and small, next to it
  - layouts change with the content: background only / one big thing / table / split (picture + text side) /
    zoom on a part of the picture with a circle (scene_plan visual.focus: {"x": 0..1, "y": 0..1, "r": 0..1})
  - backgrounds move differently every scene; scene changes mix cuts, fades and slides (the answer of a quiz: cut)
  - nothing is drawn in the caption area (y > 840) while the narration runs
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import subprocess
import sys
import tempfile
from pathlib import Path

import numpy as np
import soundfile as sf
from PIL import Image, ImageDraw, ImageFilter

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import render_episode as R  # noqa: E402
from render_episode import FPS, W, H, frames, hexcol, tw, draw_text, asset, moved, countdown, x264_cbr  # noqa: E402
import glyphs  # noqa: E402

SAFE_BOTTOM = 840            # captions live below this line
FADE_IN = 0.35               # an element fades in (and rises 14 px) over this time
LETTER_SAY = {"a": "エー", "b": "ビー", "d": "ディー", "e": "イー", "f": "エフ", "g": "ジー", "h": "エイチ", "i": "アイ",
              "k": "ケー", "l": "エル", "m": "エム", "n": "エヌ", "o": "オー", "p": "ピー", "r": "アール", "s": "エス",
              "t": "ティー", "u": "ユー", "v": "ブイ"}
TRANSITIONS = ["cut", "fade", "cut", "slide_l", "cut", "fade", "slide_r"]
TRANS_SEC = {"fade": 0.45, "slide_l": 0.4, "slide_r": 0.4}


# ------------------------------------------------------------------ when words are said
def word_clock(ep: Path, man: dict, cache: dict):
    """-> clock(scene, fragment, after=0.0) -> seconds into the scene's narration where the script says fragment
    (first occurrence after `after`), or None. Whisper word times aligned to the script kana; cached in mix/."""
    import difflib
    import make_subtitles as MS
    from make_subtitles import kana
    clocks = {}

    def get(n):
        if n in clocks:
            return clocks[n]
        sc = man["scenes"][n]
        text = sc.get("caption_text") or sc["text"]
        wav = ep / "narration" / "myvoice" / sc["file"]
        key = hashlib.md5((text + str(wav.stat().st_mtime)).encode()).hexdigest()[:12]
        if cache.get(n, {}).get("key") != key:
            x, sr = sf.read(str(wav), dtype="float64")
            cache[n] = {"key": key, "words": [list(w) for w in MS.whisper(MS.to16(x if x.ndim == 1 else x.mean(1), sr))]}
        wk, wt = [], []
        for s, e, w in cache[n]["words"]:
            k = kana(w)
            for j in range(len(k)):
                wk.append(k[j]); wt.append(s + (e - s) * (j + 0.5) / max(1, len(k)))
        rk = kana(text)
        sm = difflib.SequenceMatcher(None, rk, "".join(wk), autojunk=False)
        pts = [(b.a + i, b.b + i) for b in sm.get_matching_blocks() for i in range(b.size)]

        def time_at(idx):
            if not pts:
                return None
            before = [p for p in pts if p[0] <= idx]; after = [p for p in pts if p[0] > idx]
            if before and after:
                (a0, b0), (a1, b1) = before[-1], after[0]
                return wt[b0] + (wt[b1] - wt[b0]) * (idx - a0) / max(1, a1 - a0)
            return wt[before[-1][1]] if before else wt[after[0][1]]

        def clock(fragment, after=0.0):
            pos = 0
            while True:
                i = text.find(fragment, pos)
                if i < 0 or not fragment:
                    return None
                t = time_at(len(kana(text[:i])))
                if t is not None and t >= after - 1e-3:
                    return t
                pos = i + 1
        clock.text = text                                           # auto_beats.py: which words are said when
        clock.index_time = lambda i: time_at(len(kana(text[:i])))
        clocks[n] = clock
        return clock
    return get


# ------------------------------------------------------------------ drawing helpers
def text_layer(s: str, size: int, fill, weight="Bold", shadow=True) -> Image.Image:
    """Text on a transparent crop with a soft dark shadow (no panel)."""
    pad = max(18, size // 4)
    w, h = int(tw(s, size, weight)) + pad * 2, int(size * 1.45) + pad * 2
    im = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    if shadow:
        sh = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        draw_text(ImageDraw.Draw(sh), pad, pad, s, size, (0, 0, 0, 220), weight)
        sh = sh.filter(ImageFilter.GaussianBlur(max(3, size // 14)))
        im.alpha_composite(sh, (2, 3))
    draw_text(ImageDraw.Draw(im), pad, pad, s, size, fill, weight)
    return im


def band(w: int, h: int, alpha=120, soft=40) -> Image.Image:
    """A faint dark band with blurred edges, behind text on a busy picture."""
    im = Image.new("RGBA", (w + soft * 2, h + soft * 2), (0, 0, 0, 0))
    ImageDraw.Draw(im).rectangle([soft, soft, soft + w, soft + h], fill=(0, 0, 0, alpha))
    return im.filter(ImageFilter.GaussianBlur(soft / 2))


def side_gradient(right: bool, alpha=185) -> Image.Image:
    g = np.zeros((H, W, 4), dtype=np.uint8)
    x = np.arange(W, dtype=np.float32)
    ramp = np.clip(((x - W * 0.40) if right else (W * 0.60 - x)) / (W * 0.18), 0, 1) * alpha
    g[..., 3] = ramp[None, :].astype(np.uint8)
    return Image.fromarray(g, "RGBA")


def fit_lines(s: str, size: int, maxw: int, weight="Bold", max_lines=3):
    while size > 30:
        lines = R.wrap(s, size, maxw, weight, max_lines=2) if tw(s, size, weight) > maxw else [s]
        if lines and all(tw(l, size, weight) <= maxw for l in lines):
            return lines, size
        size -= 4
    return [s], size


def short_label(t: str) -> str:
    return re.sub(r"（[^）]*）|\([^)]*\)", "", t or "").strip()


# ------------------------------------------------------------------ one scene -> elements
class Scene:
    """bg (RGB), k (motion strength), mode, elements [(t_on, t_off|None, RGBA, (x, y))], focus (zoom target)."""


def build_scene(ep, plan, s, r, D, clock, layout_count, shown_tables=None) -> Scene:
    shown_tables = set() if shown_tables is None else shown_tables
    c = D["colors"]
    v = s.get("visual") or {}
    sc = Scene()
    bgp = v.get("background")
    has_bg = bool(bgp and asset(ep, bgp).exists())
    bg = R.cover(Image.open(asset(ep, bgp)).convert("RGB")) if has_bg else Image.new("RGB", (W, H), hexcol(c["background"])[:3])
    title = (v.get("title") or "").strip()
    runes = "".join((v.get("runes") or "").split())
    table = v.get("table") if (v.get("table") or {}).get("rows") else None
    hl = (v.get("highlight") or "").strip()
    if re.search(r"先頭の\d+文字", hl):
        hl = ""
    sec = r["section"]
    ns, ne = r["narration_start"], r["narration_end"]
    dur = max(0.5, ne - ns)
    el = []
    rune_col, text_col, accent = hexcol(c["rune"]), hexcol(c["text"]), hexcol(c["accent"])
    focus = v.get("focus")

    def at(fragment, after_abs=None, default=None):
        t = clock(r["scene"])(fragment, (after_abs - ns) if after_abs else 0.0) if fragment else None
        return ns + t if t is not None else default

    def place(img, cx, cy):
        return (int(cx - img.width / 2), int(cy - img.height / 2))

    if s.get("beats"):               # what the narration says, on its words (beats.py)
        import beats as BT
        sc.layout, sc.k = "beats", (0.55 if has_bg else 0.0)
        sc.bg = Image.blend(bg, Image.new("RGB", (W, H), hexcol(c["background"])[:3]), 0.42)
        sc.el, sc.warn = BT.build(r["scene"], s["beats"], r, D, clock)
        sc.has_bg = has_bg
        sc.note = ai_note(D) if has_bg else None
        return sc
    sc.warn = [f"scene {r['scene']}: no beats in scene_plan (old layout)"] if sec not in ("intro", "outro") else []
    if table:
        layout = "table"
    elif runes:
        layout = "big"
    elif sec in ("hook", "next", "conclusion", "quiz_q", "quiz_a") and title:
        layout = "statement"
    elif focus:
        layout = "focus"
    elif hl and has_bg:
        layout = "split"
    else:
        layout = "plain"
    sc.layout = layout
    sc.k = {"plain": 1.3, "focus": 0.0, "split": 0.8, "statement": 0.7, "big": 0.45, "table": 0.3}[layout] if has_bg else 0.0
    dim = {"plain": 0.15, "focus": 0.15, "split": 0.25, "statement": 0.45, "big": 0.5, "table": 0.55}[layout]
    bg = Image.blend(bg, Image.new("RGB", (W, H), hexcol(c["background"])[:3]), dim)
    label = short_label(title) if sec not in ("quiz_q",) else title

    if layout == "table":
        heads, rows = table.get("headers") or [], table["rows"]
        ncol = max(len(x) for x in ([heads] if heads else []) + rows)
        size = 56
        while True:
            cw = [max([tw(str(x[i]) if i < len(x) else "", size, "Medium") for x in rows] +
                      [tw(str(heads[i]), 40, "Bold") if heads and i < len(heads) else 0]) + 70 for i in range(ncol)]
            rh = size * 1.55
            total_h = rh * len(rows) + (60 if heads else 0) + (90 if label else 0)
            if (sum(cw) <= 1560 and total_h <= SAFE_BOTTOM - 70) or size <= 30:
                break
            size -= 2
        left = W / 2 - sum(cw) / 2
        top = (SAFE_BOTTOM - total_h) / 2 + 20
        t0 = ns + 0.2
        row_band = band(int(sum(cw)) + 40, int(rh) - 6, alpha=78, soft=24)   # a faint band per row, with the row
        y = top
        if label:
            lab = text_layer(label, 54 if len(label) <= 12 else 46, text_col)
            el.append((t0, None, lab, place(lab, W / 2, y + 36))); y += 90
        if heads:
            x = left
            for i in range(ncol):
                hd = text_layer(str(heads[i]) if i < len(heads) else "", 38, accent, shadow=False)
                el.append((t0, None, hd, place(hd, x + cw[i] / 2, y + 26))); x += cw[i]
            y += 60
        # rows appear when one of their (non-rune) cells is said; otherwise spread over the narration
        cursor = ns
        seen_before = json.dumps(rows) in shown_tables
        shown_tables.add(json.dumps(rows))
        even = [ns + (0.5 if seen_before else 0.5 + i * (dur * 0.75 / max(1, len(rows)))) for i in range(len(rows))]
        for ri, row in enumerate(rows):
            cand = [re.sub(r"（[^）]*）", "", str(x)).strip() for x in row if str(x).strip() and not any(glyphs.is_rune(ch) for ch in str(x))]
            cand += [LETTER_SAY[x.lower()] for x in cand if x.lower() in LETTER_SAY]   # t -> ティー (as said)
            if seen_before:                      # the same table again (a reference): all of it at once
                cand = []
            hits = [at(cnd, cursor) for cnd in cand if len(cnd) >= 1]
            hits = [h for h in hits if h is not None and h <= cursor + dur * 0.5]
            t_on = min(hits) if hits else max(even[ri], cursor)
            t_on = max(t_on, cursor)
            cursor = t_on
            el.append((t_on, None, row_band, (int(left - 20 - 24), int(y + 3 - 24))))
            x = left
            for i in range(ncol):
                cell = str(row[i]) if i < len(row) else ""
                col = rune_col if any(glyphs.is_rune(ch) for ch in cell) else text_col
                im = text_layer(cell, size, col, "Medium")
                el.append((t_on, None, im, place(im, x + cw[i] / 2, y + rh / 2))); x += cw[i]
            y += rh
    elif layout == "big":
        n = len(runes)
        size = 360 if n == 1 else 300 if n <= 3 else 230
        while size > 120 and (size * 0.9) * n > 1600:
            size -= 10
        gap = size * 0.9
        cy = 430
        x0 = W / 2 - gap * (n - 1) / 2
        quiz_a = sec == "quiz_a"
        start = ns + (0.0 if quiz_a else 0.35)
        for i, g in enumerate(runes):
            t_on = start + (i * min(0.7, dur * 0.5 / max(1, n)) if n > 1 else 0.0)
            im = text_layer(g, size, rune_col)
            el.append((t_on, None, im, place(im, x0 + gap * i, cy)))
        if label:
            lab = text_layer(label, 50 if len(label) <= 12 else 42, text_col)
            el.append((start, None, lab, place(lab, W / 2, cy + size * 0.62 + 40)))
        if hl:
            h2 = text_layer(hl, 44, accent)
            el.append((ns + dur * 0.4, None, h2, place(h2, W / 2, cy + size * 0.62 + 110)))
    elif layout == "statement":
        parts = [p.strip() for p in title.split("→")] if "→" in title else [title]
        if len(parts) > 1:
            size = 84
            while size > 44 and tw("  →  ".join(parts), size) > 1600:
                size -= 4
            pieces = []
            for i, p in enumerate(parts):
                pieces.append(p)
                if i < len(parts) - 1:
                    pieces.append("→")
            widths = [tw(p, size) + 30 for p in pieces]
            x = W / 2 - sum(widths) / 2
            cursor = ns + 0.2
            for i, p in enumerate(pieces):
                if p != "→":
                    t = at(p, cursor) or cursor + (0.8 if i else 0)
                    cursor = max(cursor, t)
                im = text_layer(p, size, accent if p == "→" else text_col)
                el.append((cursor, None, im, place(im, x + widths[i] / 2, 420))); x += widths[i]
        else:
            lines, size = fit_lines(title, 92 if sec != "quiz_q" else 76, 1500)
            y = 420 - (len(lines) - 1) * size * 0.65
            for li, ln in enumerate(lines):
                im = text_layer(ln, size, text_col)
                el.append((ns + 0.25 + li * 0.25, None, im, place(im, W / 2, y))); y += size * 1.3
        if hl and sec != "quiz_q":
            h2 = text_layer(hl, 46, accent)
            el.append((ns + dur * 0.4, None, h2, place(h2, W / 2, 620)))
    elif layout == "split":
        right = layout_count.get("split", 0) % 2 == 0
        layout_count["split"] = layout_count.get("split", 0) + 1
        el.append((ns, None, side_gradient(right), (0, 0)))
        cx = W * 0.75 if right else W * 0.25
        y = 300
        if label:
            lab = text_layer(label, 44, accent)
            el.append((ns + 0.2, None, lab, place(lab, cx, y))); y += 110
        parts = [p.strip() for p in hl.split("→")]
        cursor = ns + 0.6
        for i, p in enumerate(parts):
            lines, size = fit_lines(p, 72, 760)
            t = at(p, cursor) or (cursor + (dur * 0.25 if i else 0))
            cursor = max(cursor, t)
            if i:
                ar = text_layer("↓", 56, accent)
                el.append((cursor, None, ar, place(ar, cx, y))); y += 80
            for ln in lines:
                im = text_layer(ln, size, text_col)
                el.append((cursor, None, im, place(im, cx, y))); y += size * 1.3
    elif layout == "focus":
        fx, fy, fr = float(focus.get("x", 0.5)), float(focus.get("y", 0.5)), float(focus.get("r", 0.12))
        sc.focus = (fx, fy)
        t_c = ns + min(1.5, dur * 0.3)
        ring = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        # drawn at the zoomed position: zoom 1.35 toward the point, see moved_focus
        z = 1.35
        px = W / 2 + (fx * W - W / 2) * 0   # the point ends in the middle of the frame
        rad = fr * W * z
        ImageDraw.Draw(ring).ellipse([W / 2 - rad, H / 2 - rad * 0.8, W / 2 + rad, H / 2 + rad * 0.8], outline=rune_col + (255,), width=6)
        el.append((t_c, None, ring, (0, 0)))
        if label:
            lab = text_layer(label, 46, text_col)
            el.append((t_c, None, lab, place(lab, W / 2, max(80, H / 2 - rad * 0.8 - 60))))
    sc.bg, sc.el, sc.has_bg = bg, el, has_bg
    sc.note = ai_note(D) if has_bg else None
    return sc


def ai_note(D):
    an = D["layout"]["ai_note"]
    note = text_layer(an["text"], an["size"], hexcol(D["colors"]["muted"]), "Regular", shadow=False)
    return (note, (an["x"] - 18, an["y"] - 18))


def moved_focus(bg, focus, p):
    """Zoom from the whole picture to focus (x, y in 0..1), ending with that point in the middle at 1.35x."""
    e = 0.5 - 0.5 * math.cos(math.pi * min(1.0, max(0.0, p * 1.6)))
    z = 1 + 0.35 * e
    cx = W / 2 + (focus[0] * W - W / 2) * e
    cy = H / 2 + (focus[1] * H - H / 2) * e
    w, h = W / z, H / z
    x0 = min(max(0, cx - w / 2), W - w); y0 = min(max(0, cy - h / 2), H - h)
    return bg.transform((W, H), Image.AFFINE, (1 / z, 0, x0, 0, 1 / z, y0), resample=Image.BILINEAR)


# ------------------------------------------------------------------ the whole picture
def render_video(ep: Path, plan: dict, tl: dict, man: dict, D: dict, out: Path, stills=None, check_only=False, gate=False) -> dict:
    cache_f = ep / "mix" / "word_times.json"
    cache = json.loads(cache_f.read_text(encoding="utf-8")) if cache_f.exists() else {}
    clock = word_clock(ep, man, cache)
    main = [r for r in tl["scenes"] if r["section"] not in ("intro", "outro")]
    segs, scenes, layout_count, used, shown_tables = [], {}, {}, {}, set()
    for idx, (s, r) in enumerate(zip(plan["scenes"], tl["scenes"])):
        f0, f1 = frames(r["start"]), frames(r["end"])
        if r["section"] in ("intro", "outro"):
            segs.append(("clip", R.COMMON / f"{r['section']}.mp4", f0, f1)); continue
        sc = build_scene(ep, plan, s, r, D, clock, layout_count, shown_tables)
        sc.r = r
        sc.mode = R.MOTIONS[len(scenes) % len(R.MOTIONS)]
        sc.pause = next((p for p in tl["pauses"] if p["after_scene"] == r["scene"]), None)
        sc.trans = "cut" if (r["section"] == "quiz_a" or not scenes) else TRANSITIONS[len(scenes) % len(TRANSITIONS)]
        # Icelandic parts (Salka): the card of render_episode, as an element
        for g in r.get("icelandic") or []:
            card = R.is_card(Image.new("RGBA", (W, H), (0, 0, 0, 0)), D, g["spelling"], "・".join(g["kana"].split()), sc.layout in ("table", "big"))
            sc.el.append((g["start"] - 0.1, g["end"] + 0.3, card, (0, 0)))
        used[sc.layout] = used.get(sc.layout, 0) + 1
        scenes[r["scene"]] = sc
        segs.append(("scene", r["scene"], f0, f1))
    cache_f.parent.mkdir(exist_ok=True)
    cache_f.write_text(json.dumps(cache, ensure_ascii=False), encoding="utf-8")
    order = [sg[1] for sg in segs if sg[0] == "scene"]
    import beats as BT
    gp = BT.gaps(tl, {no: [e[0] for e in sc.el] for no, sc in scenes.items()})
    quality = {"longest_still": {no: {"sec": g[0], "from": g[1], "to": g[2]} for no, g in gp.items()},
               "over_4s": [f"{no}: {g[0]}s ({g[1]}–{g[2]})" for no, g in gp.items() if g[0] > 4.0],
               "warnings": [w for sc in scenes.values() for w in getattr(sc, "warn", [])]}
    if check_only or (gate and (quality["over_4s"] or quality["warnings"])):
        return {**quality, "stopped_before_render": not check_only}

    def picture(no: str, f: int) -> Image.Image:
        sc = scenes[no]; r = sc.r
        t = f / FPS
        p = (t - r["start"]) / max(1e-6, r["end"] - r["start"])
        if getattr(sc, "focus", None):
            img = moved_focus(sc.bg, sc.focus, p)
        else:
            img = moved(sc.bg, sc.mode, sc.k, p)
            if getattr(sc, "shift", 0):
                img = img.transform((W, H), Image.AFFINE, (1, 0, -sc.shift * W * 0.5, 0, 1, 0), resample=Image.BILINEAR)
        img = img.convert("RGBA")
        if sc.note:
            img.alpha_composite(sc.note[0], sc.note[1])
        for t_on, t_off, im, (x, y) in sc.el:
            if t < t_on - 1e-6 or (t_off is not None and t >= t_off):
                continue
            a = min(1.0, (t - t_on) / FADE_IN)
            if a >= 1.0:
                img.alpha_composite(im, (x, y)) if x >= 0 and y >= 0 else img.paste(im, (x, y), im)
            else:
                im2 = im.copy()
                im2.putalpha(im.getchannel("A").point(lambda v, a=a: int(v * a)))
                dy = int(14 * (1 - a))
                img.paste(im2, (x, y + dy), im2)
        pz = sc.pause
        if pz and pz["countdown"] and t >= pz["start"] - 1e-6:
            remain = pz["end"] - math.floor((t - pz["start"]) + 1e-6) - pz["start"]
            remain = pz["end"] - (pz["start"] + math.floor(t - pz["start"] + 1e-6))
            img = countdown(img, D, int(math.ceil(remain - 1e-6)), max(0.0, remain / pz["sec"]))
        return img.convert("RGB")

    last_pic = {}

    def frame(no: str, f: int) -> Image.Image:
        sc = scenes[no]; r = sc.r
        cur = picture(no, f)
        i = order.index(no)
        if i == 0 or sc.trans == "cut":
            return cur
        prev = order[i - 1]
        if scenes[prev].r["end"] < r["start"] - 1e-6:
            return cur
        dt = f / FPS - r["start"]
        T = TRANS_SEC[sc.trans]
        if dt >= T:
            return cur
        if prev not in last_pic:
            last_pic[prev] = picture(prev, frames(scenes[prev].r["end"]) - 1)
        old = last_pic[prev]
        e = 0.5 - 0.5 * math.cos(math.pi * dt / T)
        if sc.trans == "fade":
            return Image.blend(old, cur, e)
        dx = int(W * e)
        canvas = Image.new("RGB", (W, H))
        if sc.trans == "slide_l":
            canvas.paste(old, (-dx, 0)); canvas.paste(cur, (W - dx, 0))
        else:
            canvas.paste(old, (dx, 0)); canvas.paste(cur, (dx - W, 0))
        return canvas

    if stills:                       # only these moments, as PNG (a look before the whole render)
        for t in stills:
            f = frames(t)
            sg = next((x for x in segs if x[0] == "scene" and x[2] <= f < x[3]), None)
            if sg:
                frame(sg[1], f).save(out / f"still_{t:07.2f}.png")
        return quality
    parts, run = [], []
    work = Path(tempfile.mkdtemp(prefix="v2_"))

    def flush():
        if not run:
            return
        p = work / f"part{len(parts):03d}.mp4"
        proc = subprocess.Popen(["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}", "-r", str(FPS),
                                 "-i", "-", "-vf", "format=yuv420p", "-c:v", "libx264", "-preset", "veryfast", "-crf", "12", str(p)],
                                stdin=subprocess.PIPE)
        for _, no, f0, f1 in run:
            for f in range(f0, f1):
                proc.stdin.write(frame(no, f).tobytes())
        proc.stdin.close()
        if proc.wait():
            raise SystemExit("STOP: encoding failed")
        parts.append(p); run.clear()

    for sg in segs:
        if sg[0] == "scene":
            run.append(sg)
        else:
            flush()
            _, clip, f0, f1 = sg
            p = work / f"part{len(parts):03d}.mp4"
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(clip), "-vf", f"fps={FPS},scale={W}:{H},tpad=stop_mode=clone:stop_duration=5,format=yuv420p",
                            "-frames:v", str(f1 - f0), "-an", "-c:v", "libx264", "-preset", "veryfast", "-crf", "12", str(p)], check=True)
            parts.append(p)
    flush()
    lst = work / "parts.txt"
    lst.write_text("".join(f"file '{p.as_posix()}'\n" for p in parts), encoding="utf-8")
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", str(lst), "-frames:v", str(frames(tl["total_sec"])),
                    *x264_cbr(), "-an", "-movflags", "+faststart", str(out)], check=True)
    # quiz answers: nothing of the answer scene before its narration starts (it is its own scene, cut in)
    checks = []
    for r in tl["scenes"]:
        if r["section"] == "quiz_a" and r["scene"] in scenes:
            first = min((e[0] for e in scenes[r["scene"]].el), default=r["narration_start"])
            prev = order[order.index(r["scene"]) - 1] if order.index(r["scene"]) else None
            pz = scenes[prev].pause if prev else None
            checks.append({"answer_scene": r["scene"], "first_element_at": round(first, 3), "narration_start": r["narration_start"],
                           "cut_in": scenes[r["scene"]].trans == "cut", "countdown_before": bool(pz and pz["countdown"]),
                           "ok": first >= r["narration_start"] - 1e-3 and scenes[r["scene"]].trans == "cut" and bool(pz and pz["countdown"])})
    lay = {no: sc.layout for no, sc in scenes.items()}
    return {**quality, "answer_checks": checks, "layouts": lay, "layout_counts": used,
            "transitions": {no: sc.trans for no, sc in scenes.items()}}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("folder")
    ap.add_argument("--clip", default="", help="e.g. 30-90: also cut this part of the old and the new version")
    ap.add_argument("--stills", default="", help="e.g. 30,44.5: only PNG frames at these seconds (into 確認用_v2/stills)")
    ap.add_argument("--check", action="store_true", help="only the beat times / longest still time per scene, no picture")
    ap.add_argument("--replace", action="store_true",
                    help="daily_run: after render_episode.py, replace <code>_映像.mp4 / <code>_本編.mp4 with this picture "
                         "(audio kept); stops before drawing when a scene has no beats, a beat is not found or nothing new "
                         "appears for more than 4 s. Report: mix/v2_report.json")
    a = ap.parse_args()
    ep = Path(a.folder)
    code = ep.name.rsplit("__", 1)[-1]
    plan = json.loads((ep / "scene_plan.json").read_text(encoding="utf-8-sig"))
    man = json.loads((ep / "narration" / "myvoice" / "manifest.json").read_text(encoding="utf-8"))
    sp = ep / "shorts" / "plan.json"
    miss = glyphs.plan_missing(plan, json.loads(sp.read_text(encoding="utf-8")) if sp.exists() else None)
    if miss:
        raise SystemExit("STOP: characters with no font: " + "; ".join(f"{k} in {', '.join(v)}" for k, v in miss.items()))
    tl = R.build_timeline(ep, plan, man)
    old = ep / f"{code}_本編.mp4"
    D = R.load_design()
    outd = ep / "確認用_v2"
    outd.mkdir(exist_ok=True)
    if a.replace:
        rp = ep / "mix" / "v2_report.json"
        silent = ep / f"{code}_映像_v2tmp.mp4"
        rep = render_video(ep, plan, tl, man, D, silent, gate=True)
        if rep.get("stopped_before_render"):
            rep["ok"] = False
        else:
            final = ep / f"{code}_本編_v2tmp.mp4"
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(silent), "-i", str(old), "-map", "0:v", "-map", "1:a", "-c", "copy",
                            "-shortest", "-movflags", "+faststart", str(final)], check=True)
            silent.replace(ep / f"{code}_映像.mp4")
            final.replace(old)
            rep["ok"] = all(c["ok"] for c in rep["answer_checks"])
        rp.write_text(json.dumps(rep, ensure_ascii=False, indent=1), encoding="utf-8")
        print(json.dumps({k: rep.get(k) for k in ("ok", "over_4s", "warnings", "answer_checks")}, ensure_ascii=False, indent=1))
        sys.exit(0 if rep["ok"] else 3)
    if a.check:
        print(json.dumps(render_video(ep, plan, tl, man, D, outd, check_only=True), ensure_ascii=False, indent=1)); return
    if a.stills:
        sd = outd / "stills"; sd.mkdir(exist_ok=True)
        q = render_video(ep, plan, tl, man, D, sd, stills=[float(x) for x in a.stills.split(",")])
        print(json.dumps({k: q[k] for k in ("over_4s", "warnings")}, ensure_ascii=False, indent=1))
        print("stills ->", sd); return
    silent = outd / f"{code}_映像_v2.mp4"
    rep = render_video(ep, plan, tl, man, D, silent)
    final = outd / f"{code}_本編_v2.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(silent), "-i", str(old), "-map", "0:v", "-map", "1:a", "-c", "copy",
                    "-shortest", "-movflags", "+faststart", str(final)], check=True)
    silent.unlink()
    if a.clip:
        t0, t1 = (float(x) for x in a.clip.split("-"))
        for name, src in (("旧", old), ("新", final)):
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", str(t0), "-i", str(src), "-t", str(t1 - t0), "-c:v", "libx264",
                            "-preset", "medium", "-crf", "18", "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart",
                            str(outd / f"{code}_{name}_{int(t0)//60}m{int(t0)%60:02d}s-{int(t1)//60}m{int(t1)%60:02d}s.mp4")], check=True)
    rep["output"] = str(final)
    (outd / "v2_report.json").write_text(json.dumps(rep, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(rep, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
