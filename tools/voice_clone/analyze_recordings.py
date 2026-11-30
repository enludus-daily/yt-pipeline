"""Recording quality report: format, loudness, peaks/clipping, noise, SNR, muffledness.

    python analyze_recordings.py rec_part0[1-5] -- rec_v2_full      # groups separated by "--"

Reads the recordings on Drive (read only) and prints a JSON report per group. Nothing is written.
"""
from __future__ import annotations

import fnmatch
import json
import re
import subprocess
import sys

import numpy as np

sys.path.insert(0, __file__.rsplit("\\", 1)[0].rsplit("/", 1)[0])
from voice_pipeline import REC_DIR, frame_db  # noqa: E402

SR = 44100


def decode(path, af=None) -> np.ndarray:
    cmd = ["ffmpeg", "-v", "error", "-i", str(path), "-ac", "1", "-ar", str(SR)]
    if af:
        cmd += ["-af", af]
    cmd += ["-f", "f32le", "-"]
    return np.frombuffer(subprocess.run(cmd, check=True, capture_output=True).stdout, dtype=np.float32)


def probe(path) -> dict:
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_name,sample_rate,channels,bits_per_sample:format=duration",
                          "-of", "json", str(path)], capture_output=True, text=True, check=True).stdout
    j = json.loads(out)
    s = j["streams"][0]
    return {"codec": s.get("codec_name"), "sample_rate": int(s.get("sample_rate", 0)), "channels": s.get("channels"),
            "bits": s.get("bits_per_sample"), "minutes": round(float(j["format"]["duration"]) / 60, 2)}


def ebur128(path) -> dict:
    err = subprocess.run(["ffmpeg", "-hide_banner", "-nostats", "-i", str(path), "-af", "ebur128=peak=true:framelog=quiet",
                          "-f", "null", "-"], capture_output=True, text=True, encoding="utf-8", errors="replace").stderr
    summ = err.split("Summary:")[-1]
    g = lambda pat: float(re.search(pat, summ, re.S).group(1))
    return {"lufs": g(r"I:\s+(-?[\d.]+) LUFS"), "lra": g(r"LRA:\s+(-?[\d.]+) LU"), "true_peak_dbfs": g(r"True peak:\s+Peak:\s+(-?[\d.]+)")}


def db(x):
    return float(10 * np.log10(np.mean(np.asarray(x, dtype=np.float64) ** 2) + 1e-20))


def band_db(spec, freqs, lo, hi):
    m = (freqs >= lo) & (freqs < hi)
    return 10 * np.log10(spec[:, m].sum(axis=1) + 1e-20)


def analyse(path) -> dict:
    raw = decode(path)
    hp = decode(path, "highpass=f=80:poles=2,highpass=f=80")
    fd = frame_db(hp)                     # 20 ms windows, 10 ms hop
    noise_p5 = float(np.percentile(fd, 5))
    thr = max(-40.0, noise_p5 + 12.0)
    speech = fd > thr
    pause = fd < noise_p5 + 6            # clearly silent frames
    hop = 441
    frames = lambda mask, x: np.concatenate([x[i * hop:i * hop + 882] for i in np.flatnonzero(mask)[:200000]])
    sp, pa = frames(speech, hp), frames(pause, hp)
    pa_raw = frames(pause, raw)
    # spectrum of speech frames (up to 3000 frames, evenly spread)
    idx = np.flatnonzero(speech)
    idx = idx[np.linspace(0, len(idx) - 1, min(3000, len(idx))).astype(int)]
    win = np.hanning(2048)
    segs = np.stack([hp[i * hop:i * hop + 2048] for i in idx if i * hop + 2048 <= len(hp)]) * win
    spec = np.abs(np.fft.rfft(segs, axis=1)) ** 2
    freqs = np.fft.rfftfreq(2048, 1 / SR)
    tot = spec[:, freqs >= 80].sum(axis=1)
    centroid = float(np.median((spec[:, freqs >= 80] * freqs[freqs >= 80]).sum(axis=1) / (tot + 1e-20)))
    cum = np.cumsum(spec.mean(axis=0))
    rolloff95 = float(freqs[np.searchsorted(cum, 0.95 * cum[-1])])
    hf_ratio = float(np.median(band_db(spec, freqs, 4000, 8000) - band_db(spec, freqs, 300, 4000)))
    presence = float(np.median(band_db(spec, freqs, 2000, 4000) - band_db(spec, freqs, 300, 2000)))
    first5 = hp[:5 * SR]
    lows = decode(path, "lowpass=f=100,lowpass=f=100")
    return {
        **probe(path), **ebur128(path),
        "sample_peak_dbfs": round(20 * np.log10(np.max(np.abs(raw)) + 1e-12), 1),
        "clipped_samples": int(np.sum(np.abs(raw) >= 0.999)),
        "noise_first5s_db": round(db(first5), 1),
        "noise_pauses_db": round(db(pa), 1),
        "noise_pauses_raw_db": round(db(pa_raw), 1),
        "noise_pauses_below100hz_db": round(db(np.concatenate([lows[i * hop:i * hop + 882] for i in np.flatnonzero(pause)[:200000]])), 1),
        "speech_level_db": round(db(sp), 1),
        "snr_db": round(db(sp) - db(pa), 1),
        "speech_share": round(float(speech.mean()), 2),
        "centroid_hz": round(centroid),
        "rolloff95_hz": round(rolloff95),
        "hf_4_8k_vs_0.3_4k_db": round(hf_ratio, 1),
        "presence_2_4k_vs_0.3_2k_db": round(presence, 1),
    }


if __name__ == "__main__":
    groups, cur = [], []
    for a in sys.argv[1:] + ["--"]:
        if a == "--":
            if cur:
                groups.append(cur)
            cur = []
        else:
            cur.append(a)
    files = sorted(p for p in REC_DIR.glob("rec_*") if p.suffix.lower() in (".wav", ".m4a"))
    for pats in groups:
        sel = [p for p in files if any(fnmatch.fnmatch(p.stem, pat) for pat in pats)]
        res = {p.name: analyse(p) for p in sel}
        print(json.dumps({"group": pats, "files": res}, ensure_ascii=False, indent=1), flush=True)
