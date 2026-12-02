"""Captions (<code>_字幕.srt) timed to the real narration.

usage (Style-Bert-VITS2 venv python: faster-whisper, numpy, soundfile, pyopenjtalk via voice_pipeline):
  python iceland/make_subtitles.py "<episode folder>" [--out <name>.srt]

- Scene positions: timeline.json narration[].start. Text: narration/myvoice/manifest.json scenes[].caption_text
  (Icelandic marks as kana) or scenes[].text (the script; no reading hints). Whisper text is never used for the captions, only for timing.
- Inside a scene, sentence/phrase boundaries come from Whisper word timestamps aligned to the script (kana),
  snapped to the nearest pause in the audio.
- One caption: max 2 lines, ~20 full-width characters per line; long sentences are split at 、.
- Shown from 0.1 s before the voice starts until 0.3 s after it ends, never overlapping the next caption,
  never inside a countdown ("think") pause.
- Check: every caption's audio is transcribed again on its own and compared with its text; timing deviation =
  difference between the caption's voice span and the speech detected in the audio around it.
"""
from __future__ import annotations

import argparse
import difflib
import json
import re
import sys
from pathlib import Path

import numpy as np
import soundfile as sf

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools" / "voice_clone"))
from make_narration import kana  # noqa: E402  (to_kana + long-vowel normalisation)

LEAD, TAIL = 0.1, 0.3
MAX_LINE, MAX_LINES = 20, 2
PARTICLES = "はがをにでとのもへやか"


def fmt(t: float) -> str:
    t = max(0.0, t)
    ms = int(round(t * 1000))
    return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}"


def split_units(text: str) -> list[str]:
    """Sentences, and long sentences split at 、 so that a caption fits in 2 lines."""
    units = []
    for s in re.findall(r"[^。？！?!]+[。？！?!]*", text.replace(" ", "").replace("　", "")):
        if len(s) <= MAX_LINE * MAX_LINES:
            units.append(s); continue
        parts = re.findall(r"[^、]+、?", s)
        cur = ""
        for p in parts:
            if cur and len(cur) + len(p) > MAX_LINE * MAX_LINES:
                units.append(cur); cur = p
            else:
                cur += p
        while len(cur) > MAX_LINE * MAX_LINES:   # no 、 to split at: cut near the middle
            units.append(cur[:len(cur) // 2]); cur = cur[len(cur) // 2:]
        if cur:
            units.append(cur)
    return units


def wrap(s: str) -> str:
    if len(s) <= MAX_LINE:
        return s
    mid = len(s) / 2
    best, score = None, 1e9
    for i in range(1, len(s)):
        a, b = s[:i], s[i:]
        if len(a) > MAX_LINE + 2 or len(b) > MAX_LINE + 2:
            continue
        good = 0 if s[i - 1] in "、。？！" else (1 if s[i - 1] in PARTICLES and not re.match(r"[ァ-ヴー]", s[i]) else 3)
        if re.match(r"[ァ-ヴー]", s[i - 1]) and re.match(r"[ァ-ヴー]", s[i]):
            good = 9                                   # never inside a katakana word
        sc = good * 4 + abs(i - mid)
        if sc < score:
            best, score = i, sc
    return s if best is None else s[:best] + "\n" + s[best:]


def voiced(x: np.ndarray, sr: int, rel_db=-40.0, hop_s=0.01):
    hop = int(sr * hop_s)
    rms = np.sqrt(np.convolve(x ** 2, np.ones(hop) / hop, "same")[::hop] + 1e-12)
    return 20 * np.log10(rms / rms.max()) > rel_db, hop_s


def pauses(v: np.ndarray, hop_s: float, min_gap=0.12):
    out, i = [], 0
    while i < len(v):
        if not v[i]:
            j = i
            while j < len(v) and not v[j]:
                j += 1
            if (j - i) * hop_s >= min_gap and i > 0 and j < len(v):
                out.append((i * hop_s, j * hop_s))
            i = j
        else:
            i += 1
    return out


_wm = None


def whisper(x16: np.ndarray, words=True):
    global _wm
    if _wm is None:
        from faster_whisper import WhisperModel
        try:
            _wm = WhisperModel("large-v3", device="cuda", compute_type="int8_float16")
        except Exception:
            _wm = WhisperModel("large-v3", device="cpu", compute_type="int8")
    segs, _ = _wm.transcribe(x16, language="ja", beam_size=5, word_timestamps=words, condition_on_previous_text=False)
    segs = list(segs)
    if not words:
        return "".join(s.text for s in segs)
    return [(w.start, w.end, w.word) for s in segs for w in (s.words or [])]


def to16(x, sr):
    import librosa
    return librosa.resample(x.astype(np.float32), orig_sr=sr, target_sr=16000)


def scene_cues(x: np.ndarray, sr: int, text: str):
    units = split_units(text)
    v, hop_s = voiced(x, sr)
    on = np.flatnonzero(v)
    vs, ve = on[0] * hop_s, (on[-1] + 1) * hop_s
    if len(units) == 1:
        return [(units[0], vs, ve)], []
    # Whisper kana with a time per kana
    wk, wt = [], []
    for s, e, w in whisper(to16(x, sr)):
        k = kana(w)
        for j, c in enumerate(k):
            wk.append(c); wt.append(s + (e - s) * (j + 0.5) / max(1, len(k)))
    ref = [kana(u) for u in units]
    rk = "".join(ref)
    sm = difflib.SequenceMatcher(None, rk, "".join(wk), autojunk=False)
    pts = [(b.a + i, b.b + i) for b in sm.get_matching_blocks() for i in range(b.size)]
    def time_at(idx):   # script kana index -> time, interpolating between matched kana
        before = [p for p in pts if p[0] <= idx]; after = [p for p in pts if p[0] > idx]
        if before and after:
            (a0, b0), (a1, b1) = before[-1], after[0]
            t0, t1 = wt[b0], wt[b1]
            return t0 + (t1 - t0) * (idx - a0) / max(1, a1 - a0)
        return wt[before[-1][1]] if before else (wt[after[0][1]] if after else vs)
    gaps = pauses(v, hop_s)
    cues, notes = [], []
    pos, start = 0, vs
    for i, u in enumerate(units):
        pos += len(ref[i])
        if i == len(units) - 1:
            cues.append((u, start, ve)); break
        t = (time_at(pos - 1) + time_at(pos)) / 2
        near = [g for g in gaps if g[0] - 0.6 <= t <= g[1] + 0.6 and g[0] > start]
        if near:
            g = min(near, key=lambda g: abs((g[0] + g[1]) / 2 - t))
            cues.append((u, start, g[0])); start = g[1]
        else:
            notes.append(f"no pause near boundary {i + 1}/{len(units)} ({t:.2f}s): split at the aligned time")
            cues.append((u, start, t)); start = t
    return cues, notes


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("folder")
    ap.add_argument("--out", default="")
    a = ap.parse_args()
    ep = Path(a.folder)
    code = ep.name.rsplit("__", 1)[-1]
    tl = json.loads((ep / "timeline.json").read_text(encoding="utf-8"))
    man = json.loads((ep / "narration" / "myvoice" / "manifest.json").read_text(encoding="utf-8"))
    think = [(p["start"], p["end"]) for p in tl.get("pauses", []) if p.get("countdown")]
    allc, notes = [], []
    for n in tl["narration"]:
        x, sr = sf.read(str(ep / n["file"]), dtype="float64")
        x = x if x.ndim == 1 else x.mean(1)
        sc = man["scenes"][n["scene"]]
        cues, nt = scene_cues(x, sr, sc.get("caption_text") or sc["text"])   # Icelandic parts: kana
        notes += [f"scene {n['scene']}: {m}" for m in nt]
        for u, s, e in cues:
            allc.append({"scene": n["scene"], "text": u, "vs": n["start"] + s, "ve": n["start"] + e,
                         "file": ep / n["file"], "off": n["start"]})
    # display times
    for i, c in enumerate(allc):
        c["start"] = c["vs"] - LEAD
        c["end"] = c["ve"] + TAIL
    for i, c in enumerate(allc):
        if i + 1 < len(allc) and c["end"] > allc[i + 1]["start"]:
            c["end"] = allc[i + 1]["start"]
        for t0, t1 in think:                      # never inside a countdown
            if c["start"] < t1 and c["end"] > t0:
                c["end"] = min(c["end"], t0)
        if i > 0:
            c["start"] = max(c["start"], allc[i - 1]["end"])
    # checks: text of each caption heard alone, and timing vs speech detected around it
    worst_t, worst_m = 0.0, 1.0
    for c in allc:
        x, sr = sf.read(str(c["file"]), dtype="float64")
        x = x if x.ndim == 1 else x.mean(1)
        i0, i1 = int(max(0, c["vs"] - c["off"]) * sr), int((c["ve"] - c["off"]) * sr)
        seg = x[i0:i1]
        heard = whisper(to16(seg, sr), words=False) if len(seg) > sr * 0.2 else ""
        c["match"] = round(difflib.SequenceMatcher(None, kana(heard), kana(c["text"]), autojunk=False).ratio(), 3)
        c["heard"] = heard
        # timing: speech detected in the audio (levels relative to the whole scene) vs. the caption's voice span.
        # onset = first voiced frame within ±0.3 s of the caption start, offset = last voiced frame within ±0.3 s of its end
        v, hop_s = voiced(x, sr)
        def near(t, first):
            k0, k1 = int(max(0, t - c["off"] - 0.3) / hop_s), int(min(len(x) / sr, t - c["off"] + 0.3) / hop_s)
            idx = np.flatnonzero(v[k0:k1])
            if not len(idx):
                return t
            return c["off"] + (k0 + (idx[0] if first else idx[-1] + 1)) * hop_s
        c["dev"] = round(max(abs(near(c["vs"], True) - c["vs"]), abs(near(c["ve"], False) - c["ve"])), 3)
        worst_t, worst_m = max(worst_t, c["dev"]), min(worst_m, c["match"])
    out = ep / (a.out or f"{code}_字幕.srt")
    lines = []
    for i, c in enumerate(allc, 1):
        lines += [str(i), f"{fmt(c['start'])} --> {fmt(c['end'])}", wrap(c["text"]), ""]
    out.write_text("\n".join(lines), encoding="utf-8")
    lead = [round(c["vs"] - c["start"], 3) for c in allc]
    tail = [round(c["end"] - c["ve"], 3) for c in allc]
    rep = {"captions": len(allc), "file": out.name, "max_timing_deviation_sec": worst_t, "min_text_match": worst_m,
           "lead_sec_min_max": [min(lead), max(lead)], "tail_sec_min_max": [min(tail), max(tail)],
           "max_line_chars": max(len(l) for c in allc for l in wrap(c["text"]).split("\n")),
           "max_lines": max(wrap(c["text"]).count("\n") + 1 for c in allc),
           "inside_countdown": [c["text"] for c in allc for t0, t1 in think if c["start"] < t1 and c["end"] > t0],
           "overlaps": sum(1 for p, q in zip(allc, allc[1:]) if p["end"] > q["start"] + 1e-6),
           "low_match": [{"scene": c["scene"], "text": c["text"], "heard": c["heard"], "match": c["match"]} for c in allc if c["match"] < 0.85],
           "notes": notes}
    (ep / "mix" / f"{code}_字幕_report.json").write_text(json.dumps(rep, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(rep, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
