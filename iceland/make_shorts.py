"""Vertical shorts (1080x1920) cut from an episode, "band" layout, audio rebuilt from the mix stems.

usage (Style-Bert-VITS2 venv python: numpy, soundfile, pyloudnorm, Pillow):
  python iceland/make_shorts.py "<episode folder>" [--only R01_S2]

Reads <episode>/shorts/plan.json:
  {"long_video_url": "...", "shorts": [{"id": "R01_S1", "start": 23.83, "end": 61.97, "cut": [[233.1, 235.1]],
    "hook": "...", "table": "ᚠ=F ...", "card": "...", "thumb_at": 2.0, "publish_order": 1,
    "youtube": {...}, "instagram": {...}, "tiktok": {...}, "x": {...}}]}
and <code>_映像.mp4 (silent picture), mix/<code>_narration|bgm|se.wav (stems), <code>_字幕.srt, timeline.json.
Writes shorts/<id>.mp4 (H.264 High 10 Mb/s, AAC 48 kHz stereo, -14 LUFS / <= -1 dBTP), <id>.json, <id>_thumb.jpg
(cover: the moment whose picture shows the most drawn content -- runes, tables, words -- before a quiz answer, with the
hook and no captions; --cover-only remakes just the covers).

Layout: top 0-180 empty (app UI), hook 180-560 (S2: hook + rune table), source video 16:9 at 600-1208,
captions 1260-1560 (burned in), nothing below 1570 or in the right 150 px (text kept inside x 150-930),
blurred source as background. Last 2.2 s (1.5 s when the short would pass 39.8 s): end card = a question
only the main video answers (scene_plan shorts end_question, else end_card) and "→ 本編で". Fonts: Noto Sans JP + Noto Sans Runic (SIL OFL 1.1).
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import tempfile
from pathlib import Path

import numpy as np
import pyloudnorm as pyln
import soundfile as sf
from PIL import Image, ImageDraw, ImageFilter, ImageFont

FONT_DIR = Path.home() / "voice-clone" / "fonts"
JP = FONT_DIR / "NotoSansJP[wght].ttf"
RUNIC = FONT_DIR / "NotoSansRunic-Regular.ttf"
import sys  # noqa: E402
sys.path.insert(0, str(Path(__file__).resolve().parent))
import glyphs  # noqa: E402
W, H, FPS, SR = 1080, 1920, 30, 48000
SAFE_X0, SAFE_X1 = 150, 930           # text area (symmetric margins; right 150 px kept free)
HOOK_Y0, HOOK_Y1 = 180, 560
VID_Y = 600                            # 1080x608 video band: 600-1208
SUB_Y0, SUB_Y1 = 1260, 1560
CARD_SEC, CARD_LONG, BGM_FADE = 1.5, 2.2, 0.5   # the end card: 2.2 s when the short stays under 39.8 s
HEAD_PAD, TAIL_PAD = 0.05, 0.35        # around the first/last voice of the cut
FOOTER = "→ 本編で"   # under the card's question (a question only the main video answers)


# ---------------------------------------------------------------- text images
def font(size, weight="Bold", runic=False):
    if runic:
        return ImageFont.truetype(str(RUNIC), size)
    f = ImageFont.truetype(str(JP), size)
    f.set_variation_by_name(weight)
    return f


def pick(c, f, fr):
    """Runes: Runic; characters Noto Sans JP lacks (ą ʀ ...): the fallback font (glyphs.py); else f."""
    if 0x16A0 <= ord(c) <= 0x16FF:
        return fr
    p = glyphs.font_file(c)
    return f if p is None or p == JP else glyphs.font_for(c, f.size, "Bold")


def text_w(s, f, fr):
    return sum(pick(c, f, fr).getlength(c) for c in s)


def draw_line(d, xy, s, f, fr, fill, stroke, sw):
    x, y = xy
    for c in s:
        ff = pick(c, f, fr)
        d.text((x, y), c, font=ff, fill=fill, stroke_width=sw, stroke_fill=stroke)
        x += ff.getlength(c)


def break_cost(s, i):
    """Cost of a line break before s[i]: low after punctuation / particles, high inside words."""
    a, b = s[i - 1], s[i]
    kata = r"[ァ-ヴー]"
    if re.match(kata, a) and re.match(kata, b):
        return 99                                   # inside a katakana word
    if b in "、。？！」）ー":
        return 99                                   # punctuation never starts a line
    if a in "、。？！＝」）":
        return 0
    if a in "はがをにでともへかてのや" and not re.match(r"[ぁ-ゖ]", b):
        return 1                                    # particle, next word starts with kanji/katakana
    if a in "はがをにでともへかてのや":
        return 4                                    # particle followed by more hiragana (のに, とは ...)
    if re.match(r"[ぁ-ゖ]", a) and re.match(r"[一-龥々ァ-ヴ]", b):
        return 2                                    # end of an inflection before a new word
    if re.match(r"[一-龥々]", a) and re.match(r"[一-龥々]", b):
        return 8                                    # between two kanji (often one word)
    return 5


def wrap_lines(s, f, fr, width, max_lines, strict=False):
    """1 or 2 lines that fit `width`, choosing the most natural break; None if impossible at this size."""
    s = s.strip()
    if text_w(s, f, fr) <= width:
        return [s]
    if max_lines < 2:
        return None
    best = None
    for i in range(1, len(s)):
        a, b = s[:i], s[i:]
        wa, wb = text_w(a, f, fr), text_w(b, f, fr)
        if wa > width or wb > width:
            continue
        c = break_cost(s, i)
        if c >= 99 or (strict and c > 2):
            continue
        score = c * 3 + abs(wa - wb) / max(1, f.size) * 0.6
        if best is None or score < best[0]:
            best = (score, [a, b])
    return best[1] if best else None


def text_png(path, lines_or_text, size, y0, y1, max_lines=2, color=(255, 255, 255), weight="Bold",
             stroke=(0, 0, 0), sw=6, panel=None, fit=True, valign="center"):
    """Full-frame transparent PNG with centred text inside x SAFE_X0..SAFE_X1 and y0..y1."""
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    width = SAFE_X1 - SAFE_X0 - 2 * sw - 8
    start = size
    for strict in (True, False):                 # natural breaks first (shrinking the font), then any break
        size = start
        while True:
            f, fr = font(size, weight), font(size, runic=True)
            lines = lines_or_text if isinstance(lines_or_text, list) else wrap_lines(lines_or_text, f, fr, width, max_lines, strict)
            lh = int(size * 1.32)
            ok = lines and all(text_w(l, f, fr) <= width for l in lines) and lh * len(lines) <= (y1 - y0)
            if ok or not fit or size <= (int(start * 0.68) if strict else 30):
                break
            size -= 4
        if ok:
            break
    lines = lines or [str(lines_or_text)]
    total = lh * len(lines)
    y = y0 + ((y1 - y0 - total) // 2 if valign == "center" else 0)
    if panel:
        pw = max(text_w(l, f, fr) for l in lines) + 60
        d.rounded_rectangle([540 - pw / 2, y - 24, 540 + pw / 2, y + total + 16], radius=24, fill=panel)
    for l in lines:
        draw_line(d, (540 - text_w(l, f, fr) / 2, y), l, f, fr, color, stroke, sw)
        y += lh
    if not inside(img) and size > 30:          # the drawn glyphs (accents, stroke) reach past the safe area: smaller
        return text_png(path, lines_or_text, size - 4, y0, y1, max_lines, color, weight, stroke, sw, panel, True, valign)
    img.save(path)
    return size, lines


def inside(img):
    """the opaque pixels (the text; panels are translucent) are inside x SAFE_X0..SAFE_X1"""
    xs = np.nonzero((np.asarray(img.getchannel("A")) >= 250).any(axis=0))[0]
    return not len(xs) or (xs.min() >= SAFE_X0 and xs.max() + 1 <= SAFE_X1)


NOTE = re.compile(r"\s*[（(][^）)]*(強調|表示|伏せ|ハイライト|目立た)[^）)]*[）)]")


def table_text(t: str) -> str:
    """the extra_overlay as shown: notes to the editor in brackets ("（強調なし）", "（正解表示なし）") are not drawn"""
    return NOTE.sub("", t).strip()


def card_png(path, main, footer, shrink=0):
    img = Image.new("RGBA", (W, H), (8, 12, 20, 244))      # nearly opaque: the frozen frame's text must not show through
    d = ImageDraw.Draw(img)
    for txt, size, y0, y1, color, weight in ((main, 76, 620, 980, (255, 236, 170), "Bold"),
                                             (footer, 48, 1040, 1220, (255, 255, 255), "Medium")):
        width = SAFE_X1 - SAFE_X0 - 16
        s = size - shrink
        while True:
            f, fr = font(s, weight), font(s, runic=True)
            parts = txt.split("｜")
            lines = []
            for p in parts:
                w = wrap_lines(p, f, fr, width, 2, strict=s > 50) or wrap_lines(p, f, fr, width, 2)
                lines += w if w else [p]
            lh = int(s * 1.35)
            if all(text_w(l, f, fr) <= width for l in lines) and lh * len(lines) <= y1 - y0 or s <= 30:
                break
            s -= 4
        y = y0 + (y1 - y0 - lh * len(lines)) // 2
        for l in lines:
            draw_line(d, (540 - text_w(l, f, fr) / 2, y), l, f, fr, color, (0, 0, 0), 4)
            y += lh
    if not inside(img) and shrink < 40:
        return card_png(path, main, footer, shrink + 4)
    img.save(path)


# ---------------------------------------------------------------- timing helpers
def srt(path):
    cues = []
    for b in Path(path).read_text(encoding="utf-8-sig").strip().split("\n\n"):
        l = b.split("\n")
        a, z = l[1].split(" --> ")
        t = lambda s: int(s[:2]) * 3600 + int(s[3:5]) * 60 + int(s[6:8]) + int(s[9:]) / 1000
        cues.append({"start": t(a), "end": t(z), "text": "".join(l[2:])})
    return cues


def voiced_span(nar, t0, t1):
    seg = nar[int(t0 * SR):int(t1 * SR)]
    hop = int(0.01 * SR)
    rms = np.sqrt(np.convolve(seg ** 2, np.ones(hop) / hop, "same")[::hop] + 1e-12)
    on = np.flatnonzero(20 * np.log10(rms / (rms.max() + 1e-12)) > -40)
    return t0 + on[0] * 0.01, t0 + (on[-1] + 1) * 0.01


def pieces_for(s):
    """Source ranges kept, in order (the plan's 'cut' ranges are removed)."""
    out, cur = [], s["start"]
    for c0, c1 in sorted(s.get("cut", [])):     # cuts may touch or overlap (a skipped sentence next to think time)
        if c0 - cur > 0.05:
            out.append((cur, c0))
        cur = max(cur, c1)
    out.append((cur, s["end"]))
    return out


def to_short(t, pieces):
    acc = 0.0
    for a, b in pieces:
        if a <= t <= b:
            return acc + t - a
        acc += b - a
    return None


# ---------------------------------------------------------------- cover image (<id>_thumb.jpg)
def static_overlays(s, work, body):
    """hook (+ table) pngs, shown from 0 to the card"""
    ov = []
    hook_y1 = 400 if s.get("table") else HOOK_Y1
    p = work / f"{s['id']}_hook.png"
    text_png(p, s["hook"], 88, HOOK_Y0, hook_y1, max_lines=2, color=(255, 236, 170))
    ov.append((p, 0, body))
    if s.get("table"):
        p = work / f"{s['id']}_table.png"
        items = table_text(s["table"]).split()
        text_png(p, ["　".join(items[:3]), "　".join(items[3:])], 52, 410, 575, color=(255, 255, 255),
                 weight="Medium", sw=4, panel=(0, 0, 0, 140), fit=True)
        ov.append((p, 0, body))
    return ov


def answer_in_short(tl, s, pieces):
    """short time where a quiz answer starts (the cover must come before it), or None"""
    think_after = {p["after_scene"] for p in tl.get("pauses", []) if p.get("countdown")}
    order = [n["scene"] for n in tl["narration"]]
    ts = [to_short(n["start"], pieces) for i, n in enumerate(tl["narration"])
          if i and order[i - 1] in think_after and s["start"] < n["start"] < s["end"]]
    ts = [t for t in ts if t is not None]
    return min(ts) if ts else None


def cover_time(src, pieces, body, before=None):
    """the moment of the short whose source picture shows the most drawn content (runes, tables, words): sharp edges
    in the drawing area, held for at least ~0.5 s (not a fade); never after `before` (a quiz answer)"""
    fps, sw, sh = 4, 480, 270
    y0, y1 = int(70 * sh / 1080), int(815 * sh / 1080)
    scores, acc = [], 0.0
    for a, b in pieces:
        raw = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{a:.3f}", "-t", f"{b - a:.3f}", "-i", str(src),
                              "-vf", f"fps={fps},scale={sw}:{sh},format=gray", "-f", "rawvideo", "-"], capture_output=True).stdout
        fr = np.frombuffer(raw, dtype=np.uint8)
        n = len(fr) // (sw * sh)
        fr = fr[:n * sw * sh].reshape(n, sh, sw).astype(np.int16)[:, y0:y1]
        for i in range(n):
            g = fr[i]
            e = (np.abs(np.diff(g, axis=1)) > 45).sum() + (np.abs(np.diff(g, axis=0)) > 45).sum()
            scores.append((acc + (i + 0.5) / fps, a + (i + 0.5) / fps, int(e)))
        acc += b - a
    lim = min(body - 0.3, before - 0.15 if before is not None else 1e9)
    ok = [x for x in scores if 0.5 <= x[0] <= lim] or scores[:1]
    held = [(min(y[2] for y in scores if abs(y[0] - x[0]) <= 0.26), x) for x in ok]
    best = max(held, key=lambda h: (h[0], -h[1][0]))[1]
    return best[0], best[1]


def make_cover(src, src_t, static, out):
    """cover = the short's frame at src_t with hook / table, without captions or the card"""
    ins = ["-ss", f"{src_t:.3f}", "-i", str(src)] + sum([["-i", str(o[0])] for o in static], [])
    g = [f"[0:v]split[a][b]",
         f"[a]scale=-2:{H},crop={W}:{H},boxblur=40:2,eq=brightness=-0.18:saturation=0.8[bg]",
         f"[b]scale={W}:-2[fg]",
         f"[bg][fg]overlay=0:{VID_Y}[l0]"]
    for i in range(1, len(static) + 1):
        g.append(f"[l{i - 1}][{i}:v]overlay=0:0[l{i}]")
    subprocess.run(["ffmpeg", "-v", "error", "-y", *ins, "-filter_complex", ";".join(g), "-map", f"[l{len(static)}]",
                    "-frames:v", "1", "-q:v", "2", str(out)], check=True)


# ---------------------------------------------------------------- one short
def make(ep: Path, plan: dict, s: dict, work: Path, cover_only=False):
    code = ep.name.rsplit("__", 1)[-1]
    out_dir = ep / "shorts"
    nar, _ = sf.read(str(ep / "mix" / f"{code}_narration.wav"), dtype="float64")
    nar = nar if nar.ndim == 1 else nar[:, 0]
    bgm, _ = sf.read(str(ep / "mix" / f"{code}_bgm.wav"), dtype="float64", always_2d=True)
    se, _ = sf.read(str(ep / "mix" / f"{code}_se.wav"), dtype="float64", always_2d=True)
    tl = json.loads((ep / "timeline.json").read_text(encoding="utf-8"))
    # trim the head silence / tail of the cut to the voice (first second = the question)
    v0, _ = voiced_span(nar, s["start"], s["start"] + 3)
    _, v1 = voiced_span(nar, s["end"] - 3, s["end"])
    s = dict(s, start=max(s["start"], v0 - HEAD_PAD), end=min(s["end"], v1 + TAIL_PAD))
    pieces = pieces_for(s)
    body = sum(b - a for a, b in pieces)
    card_sec = CARD_LONG if body + CARD_LONG <= 39.8 else CARD_SEC
    total = body + card_sec
    src = ep / f"{code}_映像.mp4"
    if cover_only:
        thumb = ep / "shorts" / f"{s['id']}_thumb.jpg"
        t, src_t = cover_time(src, pieces, body, answer_in_short(tl, s, pieces))
        make_cover(src, src_t, static_overlays(s, work, body), thumb)
        return {"id": s["id"], "cover_at": round(t, 2), "cover": str(thumb)}

    # ---------- audio from the stems
    def cut(x):
        parts = []
        for a, b in pieces:
            p = x[int(a * SR):int(b * SR)].copy()
            n = int(0.03 * SR)                     # 30 ms ramps at joins (no clicks)
            ramp = np.linspace(0, 1, n)[:, None] if p.ndim == 2 else np.linspace(0, 1, n)
            if len(parts):
                p[:n] *= ramp
            parts.append(p)
        for i in range(len(parts) - 1):
            parts[i][-int(0.03 * SR):] *= (np.linspace(1, 0, int(0.03 * SR))[:, None] if parts[i].ndim == 2 else np.linspace(1, 0, int(0.03 * SR)))
        return np.concatenate(parts)
    vo = cut(nar)[:, None].repeat(2, axis=1)
    fx = cut(se)
    bg = cut(bgm)
    tail = bgm[int(s["end"] * SR):int((s["end"] + card_sec) * SR)].copy()   # BGM goes on under the card
    bg = np.concatenate([bg, tail])
    n = len(bg)
    vo = np.pad(vo, ((0, n - len(vo)), (0, 0))); fx = np.pad(fx, ((0, n - len(fx)), (0, 0)))
    fi = int(0.15 * SR); bg[:fi] *= np.linspace(0, 1, fi)[:, None]
    fo = int(BGM_FADE * SR); bg[-fo:] *= np.linspace(1, 0, fo)[:, None]
    mix = vo + bg + fx
    meter = pyln.Meter(SR)
    mix *= 10 ** ((-14.0 - meter.integrated_loudness(mix)) / 20)
    wav_raw, wav = work / f"{s['id']}_raw.wav", work / f"{s['id']}.wav"
    sf.write(str(wav_raw), mix, SR, subtype="FLOAT")
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(wav_raw), "-af",
                    "aresample=192000,alimiter=limit=0.8414:attack=1:release=60:level=false,aresample=48000",
                    "-c:a", "pcm_f32le", str(wav)], check=True)   # ceiling -1.5 dBFS at 4x oversampling

    # ---------- overlays
    ov = static_overlays(s, work, body)   # (png, t0, t1)
    static = list(ov)
    # captions, re-wrapped for the vertical frame
    think_after = {p["after_scene"] for p in tl.get("pauses", []) if p.get("countdown")}
    order = [n["scene"] for n in tl["narration"]]
    answer_starts = [n["start"] for i, n in enumerate(tl["narration"]) if i and order[i - 1] in think_after]
    k = 0
    for c in srt(ep / f"{code}_字幕.srt"):
        if c["end"] <= s["start"] or c["start"] >= s["end"]:
            continue
        cs, ce = max(c["start"], s["start"]), min(c["end"], s["end"])
        for a in answer_starts:                 # never show the answer before its narration starts
            if cs < a <= ce:
                cs = a
        t0, t1 = to_short(cs, pieces), to_short(ce, pieces)
        if t0 is None or t1 is None or t1 <= t0:
            continue
        cw = SAFE_X1 - SAFE_X0 - 2 * 7 - 8
        size = next((z for z in (56, 52, 48) if wrap_lines(c["text"], font(z), font(z, runic=True), cw, 2, strict=True)), None)
        chunks = [c["text"]] if size else re.findall(r"[^、]+、?", c["text"])
        size = size or 56
        if len(chunks) == 1 and not wrap_lines(c["text"], font(48), font(48, runic=True), cw, 2, strict=True):
            t = c["text"]                        # no 、 and too long: split at the most natural break near the middle
            i = min(range(1, len(t)), key=lambda i: break_cost(t, i) * 3 + abs(i - len(t) / 2) * 0.5)
            chunks = [t[:i], t[i:]]
        dur = t1 - t0
        tot = sum(len(x) for x in chunks)
        tt = t0
        for ch in chunks:                        # long captions: shown in parts, time by length
            te = tt + dur * len(ch) / tot
            k += 1
            p = work / f"{s['id']}_sub{k:02d}.png"
            text_png(p, ch, size, SUB_Y0, SUB_Y1, max_lines=2, sw=7, weight="Bold")
            ov.append((p, round(tt, 3), round(te, 3)))
            tt = te
    p = work / f"{s['id']}_card.png"
    card_png(p, s["card"], FOOTER)
    ov.append((p, body, total + 1))

    # ---------- picture: source pieces + frozen last frame for the card, band layout
    src = ep / f"{code}_映像.mp4"
    base = work / f"{s['id']}_base.mp4"
    fc, ins = [], []
    for i, (a, b) in enumerate(pieces):
        ins += ["-ss", f"{a:.3f}", "-t", f"{b - a:.3f}", "-i", str(src)]
        fc.append(f"[{i}:v]setpts=PTS-STARTPTS,fps={FPS}[p{i}]")
    fc.append("".join(f"[p{i}]" for i in range(len(pieces))) + f"concat=n={len(pieces)}:v=1:a=0,tpad=stop_mode=clone:stop_duration={card_sec}[v]")
    subprocess.run(["ffmpeg", "-v", "error", "-y", *ins, "-filter_complex", ";".join(fc), "-map", "[v]",
                    "-c:v", "libx264", "-preset", "veryfast", "-crf", "12", "-pix_fmt", "yuv420p", str(base)], check=True)
    ins = ["-i", str(base)] + sum([["-loop", "1", "-i", str(o[0])] for o in ov], []) + ["-i", str(wav)]
    g = [f"[0:v]split[a][b]",
         f"[a]scale=-2:{H},crop={W}:{H},boxblur=40:2,eq=brightness=-0.18:saturation=0.8[bg]",
         f"[b]scale={W}:-2[fg]",
         f"[bg][fg]overlay=0:{VID_Y}[l0]"]
    for i, (png, t0, t1) in enumerate(ov, 1):
        g.append(f"[l{i - 1}][{i}:v]overlay=0:0:enable='between(t,{t0},{t1})':shortest=1[l{i}]")
    out = out_dir / f"{s['id']}.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-y", *ins, "-filter_complex", ";".join(g),
                    "-map", f"[l{len(ov)}]", "-map", f"{len(ov) + 1}:a", "-t", f"{total:.3f}",
                    "-c:v", "libx264", "-profile:v", "high", "-preset", "slow", "-b:v", "10M", "-minrate", "10M",
                    "-maxrate", "10M", "-bufsize", "10M", "-x264-params", "nal-hrd=cbr:force-cfr=1", "-pix_fmt", "yuv420p", "-r", str(FPS), "-g", "60",
                    "-c:a", "aac", "-b:a", "320k", "-ar", "48000", "-ac", "2", "-movflags", "+faststart", str(out)], check=True)
    # ---------- check, thumbnail, metadata
    pr = json.loads(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,codec_name,profile,width,height,avg_frame_rate,sample_rate,channels,bit_rate:format=duration,bit_rate",
                                    "-of", "json", str(out)], capture_output=True, text=True, check=True).stdout)
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(out), "-vn", "-f", "f32le", "-ac", "2", "-ar", str(SR), "-"], capture_output=True).stdout
    y = np.frombuffer(raw, dtype=np.float32).reshape(-1, 2).astype(np.float64)
    from scipy.signal import resample_poly
    lufs, tp = meter.integrated_loudness(y), 20 * np.log10(np.abs(resample_poly(y, 4, 1, axis=0)).max())
    thumb = out_dir / f"{s['id']}_thumb.jpg"
    cover_at, src_t = cover_time(src, pieces, body, answer_in_short(tl, s, pieces))   # content on screen, no captions
    make_cover(src, src_t, static, thumb)
    dur = float(pr["format"]["duration"])
    meta_path = out_dir / f"{s['id']}.json"
    old = json.loads(meta_path.read_text(encoding="utf-8")) if meta_path.exists() else {}
    meta = {"id": s["id"], "source": {"episode": code, "start": round(s["start"], 2), "end": round(s["end"], 2),
                                      **({"cut": s["cut"]} if s.get("cut") else {})},
            "duration_sec": round(dur, 2), "long_video_url": plan["long_video_url"],
            "youtube": s["youtube"], "instagram": s["instagram"], "tiktok": s["tiktok"], "x": s["x"],
            "publish_order": s["publish_order"]}
    for k_ in ("youtube_url", "publish_at"):
        if k_ in old:
            meta[k_] = old[k_]
    meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    # bounding box of all burned-in text (opaque pixels of the overlays; panels are translucent)
    bb = [W, H, 0, 0]
    for png, _, _ in ov:
        al = np.asarray(Image.open(png).getchannel("A")) >= 250
        ys, xs = np.nonzero(al)
        if len(xs):
            bb = [min(bb[0], int(xs.min())), min(bb[1], int(ys.min())), max(bb[2], int(xs.max()) + 1), max(bb[3], int(ys.max()) + 1)]
    v = next(x for x in pr["streams"] if x["codec_type"] == "video")
    return {"id": s["id"], "duration_sec": round(dur, 2), "lufs": round(lufs, 2), "true_peak_db": round(tp, 2),
            "video": f"{v['width']}x{v['height']} {v['avg_frame_rate']} {v['codec_name']} {v.get('profile')} {int(v.get('bit_rate', 0)) / 1e6:.1f} Mb/s",
            "captions": k, "source": meta["source"], "text_bbox": bb, "cover_at": round(cover_at, 2)}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("folder")
    ap.add_argument("--only", default="")
    ap.add_argument("--cover-only", action="store_true", help="only remake <id>_thumb.jpg (the mp4 and json stay)")
    a = ap.parse_args()
    ep = Path(a.folder)
    plan = json.loads((ep / "shorts" / "plan.json").read_text(encoding="utf-8"))
    with tempfile.TemporaryDirectory() as td:
        for s in plan["shorts"]:
            if a.only and s["id"] != a.only:
                continue
            print(json.dumps(make(ep, plan, s, Path(td), a.cover_only), ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
