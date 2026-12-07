"""Build an episode on the PC from scene_plan.json + narration + assets -> <code>_本編.mp4 (+ timeline, stems, captions).

usage (Style-Bert-VITS2 venv python):
  python iceland/render_episode.py "<episode folder>"                 # timeline + picture + mix + captions + checks
  python iceland/render_episode.py "<episode folder>" --only timeline  # just compute timeline.json (fast)
  python iceland/render_episode.py "<episode folder>" --shorts-plan    # shorts/plan.json from scene_plan "shorts"

Inputs (nothing is modified):
  scene_plan.json   ChatGPT's plan (format: 000_共通素材/ChatGPT_毎週の制作指示.md)
  narration/myvoice/scene_NN.wav + manifest.json, assets/*.png, 000_共通素材/design.json, intro.mp4 (12 s), outro.mp4 (20 s),
  000_共通素材/audio/bgm|se
Timeline rules: scenes back to back; after each scene its pause: none 0.6 s, look 2 s, learn 1.5 s, think 5 s
  (or the plan's "sec", e.g. 10 for the final question) with a countdown + quiz-tick; quiz_a scenes start with
  quiz-correct. intro section = intro.mp4 + 1 s hold (13 s) with the intro narration at its head; outro = outro.mp4
  (20 s) with the outro narration at its head. Starts are rounded up to frame boundaries.
Picture: every scene is drawn as still images (background, label, title, runes in Noto Sans Runic, table, overlays,
  countdown); a scene's elements appear only from its own narration start, so an answer can never come early.
  Icelandic parts (manifest scenes[].segments, read by Salka): while one is spoken, a card shows the spelling large
  with the kana below (design.json emphasis colour); letters (is-letters) light up in the scene's table and show the
  card, is-table letters only light up in the table.
Outputs: <code>_映像.mp4 (silent, H.264 High CBR 10 Mb/s), timeline.json (the old ChatGPT one is kept as
  timeline_旧ChatGPT.json), then via mix_episode.py <code>_本編.mp4 + mix/ stems, via make_subtitles.py <code>_字幕.srt,
  and mix/render_report.json with all checks (answer frames, think time, overlaps, length, loudness).
"""
from __future__ import annotations

import argparse
import json
import math
import re
import shutil
import subprocess
import sys
import tempfile
import unicodedata
from pathlib import Path

import numpy as np
import soundfile as sf
from PIL import Image, ImageDraw, ImageFont

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import glyphs  # noqa: E402
COMMON = Path(r"G:\マイドライブ\Iceland Channel\000_共通素材")
FONT_DIR = Path.home() / "voice-clone" / "fonts"
FPS, W, H = 30, 1920, 1080
PAUSE_DEFAULT = {"none": 0.6, "gap": 0.6, "look": 2.0, "learn": 1.5, "remember": 1.5, "think": 5.0}
INTRO_CLIP, INTRO_HOLD, OUTRO_SEC = 12.0, 1.0, 20.0
BGM = {"explainer": "bgm_02_explainer_loop.wav", "history": "bgm_03_history_myth_loop.wav",
       "mystery": "bgm_04_mystery_loop.wav", "quiz": "bgm_05_quiz_loop.wav",
       "intro": "bgm_01_opening_theme.wav", "outro": "bgm_06_ending_theme.wav"}
XFADE = 0.75


def asset(ep: Path, rel: str) -> Path:
    """'assets/x.png' -> <episode>/assets/x.png; '000_共通素材/assets/x.png' -> the channel's common folder."""
    rel = rel.replace("\\", "/")
    if "000_共通素材/" in rel:    # also "../../000_共通素材/assets/x.png"
        return COMMON.parent / rel[rel.index("000_共通素材/"):]
    return ep / rel


def ceil_frame(t: float) -> float:
    return math.ceil(round(t * FPS, 6)) / FPS


def frames(t: float) -> int:
    return int(round(t * FPS))


# ------------------------------------------------------------------ design / fonts
def load_design() -> dict:
    return json.loads((COMMON / "design.json").read_text(encoding="utf-8"))


def hexcol(c: str):
    c = c.lstrip("#")
    return tuple(int(c[i:i + 2], 16) for i in range(0, len(c), 2))


_fonts = {}


def font(size: int, weight="Bold", runic=False):
    key = (size, weight, runic)
    if key not in _fonts:
        if runic:
            _fonts[key] = ImageFont.truetype(str(FONT_DIR / "NotoSansRunic-Regular.ttf"), size)
        else:
            f = ImageFont.truetype(str(FONT_DIR / "NotoSansJP[wght].ttf"), size)
            f.set_variation_by_name(weight)
            _fonts[key] = f
    return _fonts[key]


def is_rune(c):
    return 0x16A0 <= ord(c) <= 0x16FF


def tw(s, size, weight="Bold"):
    return sum(glyphs.font_for(c, size, weight).getlength(c) for c in s)


def draw_text(d, x, y, s, size, fill, weight="Bold", stroke=None, sw=0, colors=None):
    for i, c in enumerate(s):
        f = glyphs.font_for(c, size, weight)    # Noto Sans JP, else Noto Sans / Symbols (fallback), runes: Runic
        d.text((x, y), c, font=f, fill=(colors[i] if colors and i < len(colors) and colors[i] else fill),
               stroke_width=sw, stroke_fill=stroke)
        x += f.getlength(c)


def centered(d, cx, y, s, size, fill, weight="Bold", sw=0, stroke=(0, 0, 0), colors=None):
    draw_text(d, cx - tw(s, size, weight) / 2, y, s, size, fill, weight, stroke, sw, colors)


# ------------------------------------------------------------------ timeline
def build_timeline(ep: Path, plan: dict, man: dict) -> dict:
    code = plan.get("code") or ep.name.rsplit("__", 1)[-1]
    scenes, narration, pauses = [], [], []
    thinks = [s["scene"] for s in plan["scenes"] if (s.get("pause_after") or {}).get("type") == "think"]
    t = 0.0
    for s in plan["scenes"]:
        n = s["scene"]
        if n not in man["scenes"]:
            raise SystemExit(f"STOP: scene {n} has no narration")
        f = ep / "narration" / "myvoice" / man["scenes"][n]["file"]
        dur = sf.info(str(f)).duration
        t = ceil_frame(t)
        sec = s.get("section", "main")
        rec = {"scene": n, "section": sec, "start": t, "narration_start": t, "narration_end": t + dur}
        iss = []
        for g in man["scenes"][n].get("segments") or []:
            g2 = {k: v for k, v in g.items() if k not in ("start", "end", "letters")}
            g2.update(start=round(t + g["start"], 3), end=round(t + g["end"], 3))
            if g.get("letters"):
                g2["letters"] = [{**L, "start": round(t + L["start"], 3), "end": round(t + L["end"], 3)} for L in g["letters"]]
            iss.append(g2)
        if iss:
            rec["icelandic"] = iss
        narration.append({"scene": n, "file": f"narration/myvoice/{f.name}", "start": round(t, 6)})
        if sec == "intro":
            end = t + INTRO_CLIP + INTRO_HOLD
            if t + dur > end - 0.3:
                raise SystemExit(f"STOP: intro narration {dur:.1f}s is longer than the intro ({end - t:.0f}s)")
            pauses.append({"after_scene": n, "type": "intro_hold", "sec": round(end - t - dur, 3), "countdown": False,
                           "start": round(t + dur, 6), "end": round(end, 6)})
        elif sec == "outro":
            end = t + OUTRO_SEC
            if t + dur > end:
                raise SystemExit(f"STOP: outro narration {dur:.1f}s is longer than the outro")
        else:
            p = s.get("pause_after") or {}
            typ = p.get("type") or "none"
            psec = float(p.get("sec") or 0) or PAUSE_DEFAULT.get(typ, 0.6)
            end = ceil_frame(t + dur + psec)
            pauses.append({"after_scene": n, "type": "gap" if typ == "none" else typ, "sec": round(psec, 3),
                           "countdown": typ == "think", "final": typ == "think" and n == thinks[-1],
                           "start": round(t + dur, 6), "end": round(end, 6)})
        rec["end"] = end
        scenes.append(rec)
        t = end
    total = t
    # ---- BGM: runs of the same music key, looped from the file start, 0.75 s crossfades at changes
    keys = []
    for s, r in zip(plan["scenes"], scenes):
        k = "intro" if r["section"] == "intro" else "outro" if r["section"] == "outro" else (s.get("bgm") or (keys[-1][0] if keys else "explainer"))
        if keys and keys[-1][0] == k:
            keys[-1][2] = r["end"]
        else:
            keys.append([k, r["start"], r["end"]])
    bgm = []
    for i, (k, a, b) in enumerate(keys):
        song = BGM.get(k, BGM["explainer"])
        L = sf.info(str(COMMON / "audio" / "bgm" / song)).duration
        b_ext = b + (XFADE if i + 1 < len(keys) else 0)
        pos = a
        while pos < b_ext - 1e-6:
            e = min(pos + L, b_ext)
            bgm.append({"file": song, "start": round(pos, 6), "end": round(e, 6),
                        "fade_in": XFADE if (pos == a and i > 0) else 0,
                        "fade_out": (1.0 if i + 1 == len(keys) else XFADE) if e >= b_ext - 1e-6 else 0})
            pos = e
            if k in ("intro", "outro"):
                break
    # ---- SE
    se = []
    for s, r in zip(plan["scenes"], scenes):
        pz = next((p for p in pauses if p["after_scene"] == r["scene"]), None)
        names = [x.get("name") for x in s.get("se", [])]
        for x in s.get("se", []):
            nm, at = x.get("name"), x.get("at", "start")
            if nm == "quiz-tick":
                if pz and pz["countdown"]:
                    se.append({"file": "se_quiz-tick_loop.wav", "start": pz["start"], "loop_until": pz["end"]})
                continue
            when = r["narration_start"] if at == "start" else r["narration_end"] if at == "end" else r["narration_start"] + float(at)
            se.append({"file": f"se_{nm}.wav", "start": round(when, 6)})
        if pz and pz["countdown"] and "quiz-tick" not in names:
            se.append({"file": "se_quiz-tick_loop.wav", "start": pz["start"], "loop_until": pz["end"]})
        if r["section"] == "quiz_a" and "quiz-correct" not in names:
            se.append({"file": "se_quiz-correct.wav", "start": r["narration_start"]})
    missing = [x["file"] for x in se if not (COMMON / "audio" / "se" / x["file"]).exists()]
    if missing:
        raise SystemExit(f"STOP: SE not found {sorted(set(missing))}")
    se.sort(key=lambda x: x["start"])
    return {"generator": "render_episode.py", "code": code, "fps": FPS, "total_sec": round(total, 6),
            "scenes": [{k: (round(v, 6) if isinstance(v, float) else v) for k, v in r.items()} for r in scenes],
            "narration": narration, "pauses": pauses, "bgm": bgm, "se": se}


# ------------------------------------------------------------------ pictures
def cover(img: Image.Image) -> Image.Image:
    r = max(W / img.width, H / img.height)
    img = img.resize((math.ceil(img.width * r), math.ceil(img.height * r)), Image.LANCZOS)
    x, y = (img.width - W) // 2, (img.height - H) // 2
    return img.crop((x, y, x + W, y + H))


def wrap(s, size, maxw, weight="Bold", max_lines=2):
    if tw(s, size, weight) <= maxw:
        return [s]
    for i in sorted(range(1, len(s)), key=lambda i: abs(i - len(s) / 2) + (0 if s[i - 1] in "、。：:？！ ）」" else 3)):
        a, b = s[:i].rstrip(), s[i:].lstrip()
        if tw(a, size, weight) <= maxw and tw(b, size, weight) <= maxw:
            return [a, b]
    return None


def scene_layers(ep, plan, s, r, D, idx, total_main, lit=None):
    """-> (background RGB, foreground RGBA with every text/rune/table element, motion strength 0..1).
    lit: a letter lit up (emphasis colour) in the table cells that hold single letters ("A Á B" / "a á b")."""
    c, L = D["colors"], D["layout"]
    v = s.get("visual") or {}
    bgp = v.get("background")
    has_bg = bool(bgp and asset(ep, bgp).exists())
    if has_bg:
        bg = cover(Image.open(asset(ep, bgp)).convert("RGB"))
        bg = Image.blend(bg, Image.new("RGB", (W, H), hexcol(c["background"])[:3]), float(c.get("dim_background", 0.45)))
    else:
        bg = Image.new("RGB", (W, H), hexcol(c["background"])[:3])
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(img, "RGBA")
    text, rune, accent, muted = hexcol(c["text"]), hexcol(c["rune"]), hexcol(c["accent"]), hexcol(c["muted"])
    lab = L["label"]
    lt = lab["text"].replace("{code}", plan.get("code", ""))
    draw_text(d, lab["x"], lab["y"], lt, lab["size"], muted, lab.get("weight", "Medium"))
    if lab.get("underline"):
        d.line([(lab["x"], lab["y"] + lab["size"] + 14), (lab["x"] + tw(lt, lab["size"], "Medium"), lab["y"] + lab["size"] + 14)], fill=accent, width=2)
    pg = L["page"]
    ps = f"{idx} / {total_main}"
    draw_text(d, pg["x"] - tw(ps, pg["size"], "Medium"), pg["y"], ps, pg["size"], muted, "Medium")
    # title
    ti = (v.get("title") or "").strip()
    y_after = L["title"]["y"]
    if ti:
        size = L["title"]["size"]
        lines = None
        while size >= 36 and not lines:
            lines = wrap(ti, size, L["title"]["max_width"])
            size -= 4 if not lines else 0
        lines = lines or [ti]
        y = L["title"]["y"]
        for ln in lines:
            centered(d, W / 2, y, ln, size, text, sw=3, stroke=(0, 0, 0))
            y += int(size * 1.3)
        y_after = y
    # runes (rows split by newline, glyphs by spaces); "先頭のN文字" in highlight colours the first N glyphs
    rs = (v.get("runes") or "").strip()
    table = v.get("table")
    hl = re.search(r"先頭の(\d+)文字", v.get("highlight") or "")
    if rs:
        RL = L["runes"]
        rows = [" ".join(x.split()) for x in rs.split("\n") if x.strip()]
        size = RL["size"]
        sp = lambda z: z * RL["letter_spacing"]
        width = lambda row, z: sum(font(z, runic=True).getlength(ch) for ch in row.replace(" ", "")) + sp(z) * (len(row.replace(" ", "")) - 1)
        while size > RL["min_size"] and (max(width(r_, size) for r_ in rows) > RL["max_width"] or size * RL["line_gap"] * len(rows) > (760 - y_after if table is None else 300)):
            size -= 6
        lh = size * RL["line_gap"]
        cy = RL["center_y"] if table is None else y_after + 40 + lh * len(rows) / 2
        y = cy - lh * len(rows) / 2
        k = 0
        for row in rows:
            glyphs = row.replace(" ", "")
            x = W / 2 - width(row, size) / 2
            for ch in glyphs:
                col = accent if (hl and k < int(hl.group(1))) else rune
                d.text((x, y), ch, font=font(size, runic=True), fill=col)
                x += font(size, runic=True).getlength(ch) + sp(size)
                k += 1
            y += lh
        y_after = y
    # table
    if table and table.get("rows"):
        T = L["table"]
        heads, rows = table.get("headers") or [], table["rows"]
        allrows = ([heads] if heads else []) + rows
        ncol = max(len(r_) for r_ in allrows)
        size = T["size"]
        def cell_w(cell, z): return max(tw(x, z) for x in str(cell).split("\n"))
        while True:
            cw = [max(cell_w(r_[i], size) if i < len(r_) else 0 for r_ in allrows) + T["pad"] * 2 for i in range(ncol)]
            if sum(cw) <= T["max_width"] or size <= 24:
                break
            size -= 2
        lines_in = lambda r_: max(len(str(x).split("\n")) for x in r_)
        rh = [size * T["row_height"] * lines_in(r_) for r_ in allrows]
        tot_h = sum(rh)
        top = max(y_after + 30, T["center_y"] - tot_h / 2)
        left = W / 2 - sum(cw) / 2
        d.rounded_rectangle([left - 20, top - 16, left + sum(cw) + 20, top + tot_h + 16], radius=18, fill=hexcol(c["panel"]))
        y = top
        for ri, r_ in enumerate(allrows):
            x = left
            for ci in range(ncol):
                cell = str(r_[ci]) if ci < len(r_) else ""
                lines = cell.split("\n")
                col = accent if (heads and ri == 0) else (rune if any(is_rune(ch) for ch in cell) else text)
                yy = y + (rh[ri] - len(lines) * size * 1.25) / 2
                for ln in lines:
                    colors = None
                    nfc = lambda z: unicodedata.normalize("NFC", z)
                    if lit and not (heads and ri == 0) and ln.split() and all(len(nfc(tok)) == 1 for tok in ln.split()):
                        colors = []
                        for tok in ln.split(" "):   # (a letter may be stored decomposed: E + combining accent)
                            colors += [emphasis(D) if nfc(tok) in (nfc(lit), nfc(lit).lower()) else None] * len(tok) + [None]
                    centered(d, x + cw[ci] / 2, yy, ln, size if not (heads and ri == 0) else T["header_size"], col,
                             weight="Bold" if heads and ri == 0 else "Medium", colors=colors)
                    yy += size * 1.25
                x += cw[ci]
            if ri == 0 and heads:
                d.line([(left, y + rh[0] - 2), (left + sum(cw), y + rh[0] - 2)], fill=accent + (160,), width=2)
            y += rh[ri]
    if has_bg:
        an = L["ai_note"]
        draw_text(d, an["x"], an["y"], an["text"], an["size"], muted, "Regular")
    # Ken Burns strength: full on plain pictures, weaker with a title, weakest under runes / tables (readability)
    k = 0.3 if (rs or (table and table.get("rows"))) else 0.6 if ti else 1.0
    if has_bg and k == 0.3:   # runes / tables on a detailed picture: darken the background a bit more
        bg = Image.blend(bg, Image.new("RGB", (W, H), hexcol(c["background"])[:3]), 0.3)
    return bg, img, (k if has_bg else 0.0)


def emphasis(D):
    return hexcol((D.get("thumbnail") or {}).get("main_text", {}).get("emphasis") or D["colors"]["rune"])


def is_card(img: Image.Image, D, spelling: str, kana: str, low: bool) -> Image.Image:
    """Icelandic part being spoken: spelling large (white), kana below (emphasis colour), on a dark panel.
    low=True (scene has a table / runes): in the lower part of the picture so the table stays visible."""
    img = img.copy()
    d = ImageDraw.Draw(img, "RGBA")
    size = 150
    while size > 60 and tw(spelling, size) > 1500:
        size -= 6
    ks = 64
    while ks > 32 and tw(kana, ks, "Medium") > 1500:
        ks -= 4
    wbox = max(tw(spelling, size), tw(kana, ks, "Medium")) + 120
    hbox = size * 1.25 + ks * 1.35 + 70
    cy = 855 if low else H / 2
    top = cy - hbox / 2
    d.rounded_rectangle([W / 2 - wbox / 2, top, W / 2 + wbox / 2, top + hbox], radius=26, fill=hexcol(D["colors"]["panel"]))
    centered(d, W / 2, top + 22, spelling, size, (255, 255, 255), sw=2, stroke=(0, 0, 0))
    centered(d, W / 2, top + 30 + size * 1.25, kana, ks, emphasis(D), weight="Medium")
    return img


def with_overlays(fg: Image.Image, ep: Path, files) -> Image.Image:
    img = fg.copy()
    for f in files:
        o = Image.open(asset(ep, f)).convert("RGBA")
        if o.size != (W, H):
            o = o.resize((W, H), Image.LANCZOS) if abs(o.width / o.height - W / H) < 0.01 else o
        img.alpha_composite(o, ((W - o.width) // 2, (H - o.height) // 2) if o.size != (W, H) else (0, 0))
    return img


def countdown(img: Image.Image, D, n: int, frac: float) -> Image.Image:
    C = D["layout"]["countdown"]
    img = img.copy()
    d = ImageDraw.Draw(img, "RGBA")
    cx, cy, R, wdt = C["center_x"], C["center_y"], C["radius"], C["width"]
    d.ellipse([cx - R, cy - R, cx + R, cy + R], fill=(0, 0, 0, 150), outline=(255, 255, 255, 70), width=wdt)
    d.arc([cx - R, cy - R, cx + R, cy + R], start=-90, end=-90 + 360 * frac, fill=hexcol(D["colors"]["rune"]), width=wdt)
    s = str(n)
    f = font(C["size"])
    bb = d.textbbox((0, 0), s, font=f)
    d.text((cx - (bb[2] - bb[0]) / 2 - bb[0], cy - (bb[3] - bb[1]) / 2 - bb[1]), s, font=f, fill=(255, 255, 255))
    draw_text(d, cx + R + 14, cy - C["unit_size"] / 2 - 6, C["unit"], C["unit_size"], (255, 255, 255), "Medium")
    return img


# ------------------------------------------------------------------ video
def x264_cbr():
    return ["-c:v", "libx264", "-profile:v", "high", "-preset", "medium", "-b:v", "10M", "-minrate", "10M", "-maxrate", "10M",
            "-bufsize", "10M", "-x264-params", "nal-hrd=cbr:force-cfr=1", "-pix_fmt", "yuv420p", "-r", str(FPS), "-g", "60"]


MOTIONS = ("zoom_in", "pan_right", "zoom_out", "pan_left")   # changes at every scene
ZOOM, PAN = 0.06, 0.04                                         # at strength 1: +6 % zoom, 4 % of the width


def moved(bg: Image.Image, mode: str, k: float, p: float) -> Image.Image:
    """Background at progress p (0..1) of its scene: slow zoom or pan, eased, sub-pixel (no jitter)."""
    if k <= 0:
        return bg.copy()
    e = 0.5 - 0.5 * math.cos(math.pi * min(1.0, max(0.0, p)))
    if mode in ("zoom_in", "zoom_out"):
        z = 1 + ZOOM * k * (e if mode == "zoom_in" else 1 - e)
        dx = 0.0
    else:
        z = 1 + (PAN * 1.25) * k
        dx = (e - 0.5) * PAN * W * k * (1 if mode == "pan_right" else -1)
    w, h = W / z, H / z
    x0, y0 = (W - w) / 2 + dx, (H - h) / 2
    return bg.transform((W, H), Image.AFFINE, (1 / z, 0, x0, 0, 1 / z, y0), resample=Image.BILINEAR)


def render_video(ep: Path, plan: dict, tl: dict, D: dict, work: Path) -> tuple[Path, dict]:
    """Silent video: every frame = moving background + the scene's foreground state. Returns checks and motions."""
    code = tl["code"]
    segs = []        # ("scene", scene_no, f0, f1) / ("clip", path, f0, f1)
    scenes = {}      # scene_no -> {"bg", "mode", "k", "start", "end", "states": [(t0, t1, png, kind)]}
    main_scenes = [r for r in tl["scenes"] if r["section"] not in ("intro", "outro")]
    total_main = len(main_scenes)
    for s, r in zip(plan["scenes"], tl["scenes"]):
        f0, f1 = frames(r["start"]), frames(r["end"])
        if r["section"] == "intro":
            segs.append(("clip", COMMON / "intro.mp4", f0, f1)); continue
        if r["section"] == "outro":
            segs.append(("clip", COMMON / "outro.mp4", f0, f1)); continue
        idx = [m["scene"] for m in main_scenes].index(r["scene"]) + 1
        bg, fg, k = scene_layers(ep, plan, s, r, D, idx, total_main)
        ovs = []
        for o in (s.get("visual") or {}).get("overlays") or []:
            o = o if isinstance(o, dict) else {"file": o, "at": "start"}
            at = o.get("at", "start")
            t_on = r["narration_start"] if at == "start" else r["narration_end"] if at == "end" else r["narration_start"] + float(at)
            ovs.append((max(r["start"], t_on), o["file"]))
        pz = next((p for p in tl["pauses"] if p["after_scene"] == r["scene"]), None)
        # Icelandic parts: (t0, t1, letter to light up or None, (spelling, kana) card or None)
        events = []
        iss = r.get("icelandic") or []
        for gi, g in enumerate(iss):
            nxt = iss[gi + 1]["start"] if gi + 1 < len(iss) else r["end"]
            if g["mode"] == "word":
                events.append((max(r["start"], g["start"] - 0.1), min(nxt - 0.05, g["end"] + 0.3), None, (g["spelling"], "・".join(g["kana"].split()))))
            else:
                Ls = g["letters"]
                for li, L in enumerate(Ls):
                    t1 = Ls[li + 1]["start"] if li + 1 < len(Ls) else min(nxt - 0.05, L["end"] + 0.3)
                    events.append((L["start"], t1, L["letter"], (L["letter"], L["kana"]) if g["mode"] == "letters" else None))
        low = bool((s.get("visual") or {}).get("table") or (s.get("visual") or {}).get("runes"))
        fg_hl = {}

        def fg_for(letter):
            if letter not in fg_hl:
                fg_hl[letter] = scene_layers(ep, plan, s, r, D, idx, total_main, lit=letter)[1]
            return fg_hl[letter]
        cuts = sorted({r["start"], *[t for t, _ in ovs if r["start"] < t < r["end"]], r["end"],
                       *[t for e in events for t in e[:2] if r["start"] < t < r["end"]]})
        if pz and pz["countdown"]:
            cs, ce = pz["start"], pz["end"]
            n = 1
            while cs + n < ce - 1e-6:
                cuts.append(cs + n); n += 1
            cuts.append(cs)
            cuts = sorted(set(cuts))
        bgp = work / f"bg{r['scene']}.png"
        bg.save(bgp)
        info = {"bg": bgp, "mode": MOTIONS[(idx - 1) % len(MOTIONS)], "k": k, "start": r["start"], "end": r["end"], "states": []}
        for a, b in zip(cuts, cuts[1:]):
            if frames(b) <= frames(a):
                continue
            ev = next((e for e in events if e[0] - 1e-6 <= a < e[1] - 1e-6), None)
            img = with_overlays(fg_for(ev[2]) if ev and ev[2] else fg, ep, [f for t, f in ovs if t <= a + 1e-6])
            kind = "scene"
            if ev:
                if ev[3]:
                    img = is_card(img, D, ev[3][0], ev[3][1], low)
                kind = "icelandic"
            if pz and pz["countdown"] and a >= pz["start"] - 1e-6:
                remain = pz["end"] - a
                img = countdown(img, D, int(math.ceil(remain - 1e-6)), max(0.0, remain / pz["sec"]))
                kind = "countdown"
            png = work / f"fg{r['scene']}_{frames(a):06d}.png"
            img.save(png)
            info["states"].append((a, b, png, kind))
        scenes[r["scene"]] = info
        segs.append(("scene", r["scene"], f0, f1))

    cache = {}

    def picture(scene: str, f: int) -> Image.Image:
        """The exact frame f of a drawn scene (also used by the answer check)."""
        sc = scenes[scene]
        t = f / FPS
        st = next((x for x in sc["states"] if frames(x[0]) <= f < frames(x[1])), sc["states"][-1])
        if sc["bg"] not in cache:
            cache.clear()
            cache[sc["bg"]] = Image.open(sc["bg"]).convert("RGB")
        if st[2] not in cache:
            cache[st[2]] = Image.open(st[2]).convert("RGBA")
        frame = moved(cache[sc["bg"]], sc["mode"], sc["k"], (t - sc["start"]) / max(1e-6, sc["end"] - sc["start"]))
        fg = cache[st[2]]
        frame.paste(fg, (0, 0), fg)
        return frame

    # encode: runs of drawn scenes are piped frame by frame; clips are trimmed/padded to their exact frame count
    parts, run = [], []

    def flush():
        if not run:
            return
        out = work / f"part{len(parts):03d}.mp4"
        proc = subprocess.Popen(["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}", "-r", str(FPS),
                                 "-i", "-", "-vf", "format=yuv420p", "-c:v", "libx264", "-preset", "veryfast", "-crf", "12", str(out)],
                                stdin=subprocess.PIPE)
        for _, scene, f0, f1 in run:
            for f in range(f0, f1):
                proc.stdin.write(picture(scene, f).tobytes())
        proc.stdin.close()
        if proc.wait():
            raise SystemExit("STOP: encoding failed")
        parts.append(out)
        run.clear()

    for sg in segs:
        if sg[0] == "scene":
            run.append(sg)
        else:
            flush()
            _, clip, f0, f1 = sg
            out = work / f"part{len(parts):03d}.mp4"
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(clip), "-vf", f"fps={FPS},scale={W}:{H},tpad=stop_mode=clone:stop_duration=5,format=yuv420p",
                            "-frames:v", str(f1 - f0), "-an", "-c:v", "libx264", "-preset", "veryfast", "-crf", "12", str(out)], check=True)
            parts.append(out)
    flush()
    lst = work / "parts.txt"
    lst.write_text("".join(f"file '{p.as_posix()}'\n" for p in parts), encoding="utf-8")
    video = ep / f"{code}_映像.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", str(lst), "-frames:v", str(frames(tl["total_sec"])),
                    *x264_cbr(), "-an", "-movflags", "+faststart", str(video)], check=True)

    # answer check: around every quiz_a start, compare the video with the expected pictures, only on the pixels
    # where "question + countdown" and "answer" differ
    checks = []
    small = lambda im: np.asarray(im.resize((480, 270), Image.BILINEAR), dtype=np.float32)
    for r in tl["scenes"]:
        if r["section"] != "quiz_a" or r["scene"] not in scenes:
            continue
        a = r["narration_start"]
        fa = frames(a)
        prev_no = next((no for no, sc in scenes.items() if frames(sc["start"]) <= fa - 2 < frames(sc["end"])), None)
        if prev_no is None:
            checks.append({"answer_scene": r["scene"], "ok": False, "why": "question picture not found"}); continue
        Q, A = small(picture(prev_no, fa - 2)), small(picture(r["scene"], fa + 3))
        mask = np.abs(Q - A).max(axis=2) > 40
        vb, va = frame_at(video, (fa - 2) / FPS), frame_at(video, (fa + 3) / FPS)
        dist = lambda f, ref: float(np.abs(f - ref)[mask].mean()) if mask.any() else 0.0
        b_q, b_a, a_a, a_q = dist(vb, Q), dist(vb, A), dist(va, A), dist(va, Q)
        kind_before = next((x[3] for x in scenes[prev_no]["states"] if frames(x[0]) <= fa - 2 < frames(x[1])), "")
        ok = bool(mask.sum() > 200 and b_q < b_a * 0.5 and a_a < a_q * 0.5 and kind_before == "countdown" and prev_no != r["scene"])
        checks.append({"answer_scene": r["scene"], "answer_narration_start": round(a, 3), "changed_pixels": int(mask.sum()),
                       "before_vs_question": round(b_q, 1), "before_vs_answer": round(b_a, 1),
                       "after_vs_answer": round(a_a, 1), "after_vs_question": round(a_q, 1),
                       "countdown_before": kind_before == "countdown", "ok": ok})
    motions = {no: [sc["mode"], sc["k"]] for no, sc in scenes.items()}
    return video, {"answer_frames": checks, "motion": motions}


def frame_at(video: Path, t: float) -> np.ndarray:
    import io
    png = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{t:.3f}", "-i", str(video), "-frames:v", "1", "-vf", "scale=480:270",
                          "-f", "image2pipe", "-vcodec", "png", "-"], capture_output=True, check=True).stdout
    return np.asarray(Image.open(io.BytesIO(png)).convert("RGB"), dtype=np.float32)


def yt_with_tags(ep, sh: dict) -> dict:
    """the Short's youtube fields, the title ending in two hashtags (hashtags.py adds them when missing)"""
    y = dict(sh.get("youtube") or {})
    if ep is not None and y.get("title"):
        import hashtags
        y["title"] = hashtags.with_hashtags(y["title"], hashtags.folder_title(Path(ep).name), sh)
    return y


def shorts_plan(ep: Path, plan: dict, tl: dict, long_url: str = "{LONG_URL}") -> dict:
    """shorts/plan.json (make_shorts.py format) from scene_plan "shorts" and the timeline."""
    by = {r["scene"]: r for r in tl["scenes"]}
    code = tl["code"]
    out = []
    for i, sh in enumerate(plan.get("shorts") or [], 1):
        sc = [by[n] for n in sh["scenes"]]
        start = sc[0]["narration_start"]
        last = sc[-1]
        cut = []
        for p in tl["pauses"]:   # quiz think time inside the short: keep 3 s
            if p["countdown"] and start < p["start"] < last["narration_start"] and p["sec"] > 3:
                cut.append([round(p["start"], 3), round(p["start"] + p["sec"] - 3, 3)])
        for k in sh.get("skip") or []:   # {"scene": "07", "from": 13.3, "to": 17.0 | omitted = to the scene's end}: s into its narration
            r = by[k["scene"]]
            b = r["narration_end"] if k.get("to") is None else r["narration_start"] + k["to"]
            cut.append([round(r["narration_start"] + k["from"], 3), round(b, 3)])
        end = last["narration_end"]
        for c in [c for c in cut if c[1] >= end - 0.01]:   # a skip to the very end shortens the short instead
            end = min(end, c[0]); cut.remove(c)
        sid = f"{code}_{sh.get('id') or 'S' + str(i)}"
        out.append({"id": sid, "start": round(start, 3), "end": round(end, 3), **({"cut": cut} if cut else {}),
                    "hook": sh.get("hook", ""), **({"table": sh["extra_overlay"]} if sh.get("extra_overlay") else {}),
                    "card": sh.get("end_question") or sh.get("end_card", ""), "thumb_at": 1.0, "publish_order": i,
                    "youtube": yt_with_tags(ep, sh), "instagram": sh.get("instagram", {}), "tiktok": sh.get("tiktok", {}), "x": sh.get("x", {})})
    return {"long_video_url": long_url, "note": "made by render_episode.py --shorts-plan from scene_plan.json", "shorts": out}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("folder")
    ap.add_argument("--only", choices=["timeline"], default=None)
    ap.add_argument("--shorts-plan", action="store_true")
    a = ap.parse_args()
    ep = Path(a.folder)
    plan = json.loads((ep / "scene_plan.json").read_text(encoding="utf-8-sig"))
    man = json.loads((ep / "narration" / "myvoice" / "manifest.json").read_text(encoding="utf-8"))
    sp = ep / "shorts" / "plan.json"
    miss = glyphs.plan_missing(plan, json.loads(sp.read_text(encoding="utf-8")) if sp.exists() else None)
    if miss:
        raise SystemExit("STOP: characters with no font: " + "; ".join(f"{k} in {', '.join(v)}" for k, v in miss.items()))
    tl = build_timeline(ep, plan, man)
    if a.shorts_plan:
        old = ep / "shorts" / "plan.json"
        url = json.loads(old.read_text(encoding="utf-8")).get("long_video_url", "{LONG_URL}") if old.exists() else "{LONG_URL}"
        p = shorts_plan(ep, plan, tl, url)
        (ep / "shorts").mkdir(exist_ok=True)
        old.write_text(json.dumps(p, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(json.dumps(p, ensure_ascii=False)[:400]); return
    tlp = ep / "timeline.json"
    old_tl = json.loads(tlp.read_text(encoding="utf-8-sig")) if tlp.exists() else None
    if old_tl is not None and not (isinstance(old_tl, dict) and old_tl.get("generator") == "render_episode.py"):
        bak = ep / "timeline_旧ChatGPT.json"
        if not bak.exists():
            shutil.copy2(tlp, bak)                 # the old one is kept (copy), ours replaces timeline.json
    tlp.write_text(json.dumps(tl, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"timeline: {len(tl['scenes'])} scenes, {tl['total_sec']:.1f}s, think {[(p['after_scene'], p['sec']) for p in tl['pauses'] if p['countdown']]}", flush=True)
    if a.only == "timeline":
        return
    D = load_design()
    report = {"episode": tl["code"], "total_sec": tl["total_sec"]}
    with tempfile.TemporaryDirectory() as td:
        video, vrep = render_video(ep, plan, tl, D, Path(td))
        print("picture done", flush=True)
        report["answer_frames"] = vrep["answer_frames"]
        report["ken_burns"] = vrep["motion"]
    sys.path.insert(0, str(HERE))
    import mix_episode
    rep = mix_episode.run(ep)
    report["mix"] = {"checks": rep["checks"], "levels": {k: rep["levels"][k] for k in ("final_lufs", "final_true_peak_db", "final_sec")},
                     "output": rep["output"]}
    sub = subprocess.run([sys.executable, "-X", "utf8", str(HERE / "make_subtitles.py"), str(ep)], capture_output=True, text=True, encoding="utf-8")
    report["subtitles"] = json.loads(sub.stdout[sub.stdout.index("{"):]) if "{" in sub.stdout else {"error": sub.stderr[-500:]}
    lv = report["mix"]["levels"]
    problems = []
    if not all(x["ok"] for x in report["answer_frames"]):
        problems.append("answer shown before its narration / countdown missing")
    if abs(lv["final_lufs"] + 14) > 0.5 or lv["final_true_peak_db"] > -1.0:
        problems.append(f"loudness {lv['final_lufs']} LUFS / {lv['final_true_peak_db']} dBTP")
    if abs(report["mix"]["output"]["duration_sec"] - tl["total_sec"]) > 1 / FPS:
        problems.append("video/audio length differ")
    report["ok"] = not problems
    report["problems"] = problems
    (ep / "mix" / "render_report.json").write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps({"ok": report["ok"], "problems": problems, "total_sec": tl["total_sec"], "levels": lv,
                      "answer_frames": report["answer_frames"]}, ensure_ascii=False, indent=1))
    if problems:
        sys.exit(2)


if __name__ == "__main__":
    main()
