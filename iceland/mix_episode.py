"""Mix one episode's audio from timeline.json and put it on the silent video -> <code>_本編.mp4.

usage (Style-Bert-VITS2 venv python: numpy / scipy / soundfile / pyloudnorm):
  python iceland/mix_episode.py "<episode folder>" [--check-only]

Reads (nothing is modified):
  <code>_映像.mp4        silent video, 1920x1080 / 30 fps / H.264 (copied as is, not re-encoded)
  timeline.json           narration [{file, start}], pauses [{after_scene, type, countdown, start, end}],
                          bgm [{file, start, end, fade_in, fade_out}] (each file used from its beginning),
                          se [{file, start, loop_until?}]
  narration/myvoice/scene_XX.wav, Drive 000_共通素材/audio/bgm|se/
Writes:
  <code>_本編.mp4         video copied + AAC 48 kHz stereo (narration in the centre)
  mix/<code>_narration.wav, mix/<code>_bgm.wav, mix/<code>_se.wav   stems after all gains (their sum = the mix
                          before the final peak limiter), mix/<code>_mix.wav, mix/mix_report.json
Checks (stop before writing anything if one fails): video length = timeline length (1 frame tolerance),
narration does not overlap, "think" pauses after quiz scenes are long enough (countdown pauses).
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

import numpy as np
import pyloudnorm as pyln
import soundfile as sf
from scipy.signal import butter, sosfilt, sosfiltfilt

SR = 48000
AUDIO = Path(r"G:\マイドライブ\Iceland Channel\000_共通素材\audio")

# ---- levels (relative to the narration, which is normalized to NARR_LUFS before the master gain)
NARR_LUFS = -18.0
BGM_UNDER_VOICE_DB = -22.0     # BGM loudness relative to the voice while someone speaks
BGM_FREE_DB = -12.0            # ... where nobody speaks (intro/outro music, think time)
SE_FREE_DB = -6.0              # SE peak-loudness relative to the voice when no voice at that moment
SE_UNDER_VOICE_DB = -14.0      # ... when it plays over the voice
TICK_DB = -14.0                # quiz tick loop (continuous) relative to the voice
DUCK_ATTACK, DUCK_RELEASE = 0.25, 0.60   # s: BGM goes down before speech, comes back after
TARGET_LUFS, TP_LIMIT = -14.0, -1.0
VOICE_CREST_DB = 12.0          # narration peaks kept this far above its loudness (before the master gain)
THINK_MIN = {"default": 5.0, "final": 10.0}   # countdown pauses: minimum silence before the answer


def load(path: Path, mono=False) -> np.ndarray:
    x, sr = sf.read(str(path), dtype="float64", always_2d=True)
    if sr != SR:
        raise SystemExit(f"{path.name}: {sr} Hz (expected {SR})")
    return x.mean(axis=1, keepdims=True) if mono else (np.repeat(x, 2, axis=1) if x.shape[1] == 1 else x[:, :2])


def place(track: np.ndarray, x: np.ndarray, start: float):
    i = int(round(start * SR))
    n = min(len(x), len(track) - i)
    if n > 0:
        track[i:i + n] += x[:n]


def fade(x: np.ndarray, fin: float, fout: float) -> np.ndarray:
    x = x.copy()
    for sec, head in ((fin, True), (fout, False)):
        n = min(int(sec * SR), len(x))
        if n > 0:
            ramp = np.sin(np.linspace(0, np.pi / 2, n)) ** 2   # equal-power style curve
            if head:
                x[:n] *= ramp[:, None]
            else:
                x[-n:] *= ramp[::-1][:, None]
    return x


def voice_eq(x: np.ndarray) -> np.ndarray:
    """Light clarity EQ: 80 Hz high-pass, -2.5 dB around 250 Hz (boxiness), +1.5 dB around 3.5 kHz (presence)."""
    y = sosfiltfilt(butter(2, 80, "highpass", fs=SR, output="sos"), x, axis=0)
    def peaking(sig, f0, gain_db, q):
        a = 10 ** (gain_db / 40); w = 2 * np.pi * f0 / SR; al = np.sin(w) / (2 * q)
        b = np.array([1 + al * a, -2 * np.cos(w), 1 - al * a]); aa = np.array([1 + al / a, -2 * np.cos(w), 1 - al / a])
        sos = np.concatenate([b / aa[0], aa / aa[0]])[None, :]
        return sosfilt(sos, sig, axis=0)
    return peaking(peaking(y, 250, -2.5, 0.8), 3500, 1.5, 0.9)


def voice_dynamics(vo: np.ndarray):
    """Narration only: gentle compression (3:1 above -26 dBFS after normalization) and a peak limiter
    VOICE_CREST_DB above the voice loudness, so the final mix reaches -14 LUFS without hard limiting."""
    import tempfile
    vo = vo * 10 ** ((NARR_LUFS - lufs(vo)) / 20)
    pk_in = 20 * np.log10(np.abs(vo).max())
    tmp = Path(tempfile.gettempdir())
    a, b = tmp / "vo_in.wav", tmp / "vo_out.wav"
    sf.write(str(a), vo, SR, subtype="FLOAT")
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(a), "-af",
                    "acompressor=threshold=-26dB:ratio=3:attack=4:release=120:knee=4:makeup=1", "-c:a", "pcm_f32le", str(b)], check=True)
    y, _ = sf.read(str(b), dtype="float64", always_2d=True)
    y = y * 10 ** ((NARR_LUFS - lufs(y)) / 20)
    lim = 10 ** ((NARR_LUFS + VOICE_CREST_DB) / 20)
    sf.write(str(a), y, SR, subtype="FLOAT")
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(a), "-af",
                    f"aresample=192000,alimiter=limit={lim:.5f}:attack=1:release=60:level=false,aresample=48000",
                    "-c:a", "pcm_f32le", str(b)], check=True)
    z, _ = sf.read(str(b), dtype="float64", always_2d=True)
    z = z[:len(vo)]
    if len(z) < len(vo):
        z = np.pad(z, ((0, len(vo) - len(z)), (0, 0)))
    over = np.abs(y) > lim
    info = {"lufs_target_mono": NARR_LUFS, "peak_before_db": round(pk_in, 2),
            "compressor": "3:1 above -26 dBFS, 4/120 ms", "limiter_ceiling_db": round(NARR_LUFS + VOICE_CREST_DB, 2),
            "share_of_samples_limited_pct": round(100 * over.mean(), 3), "lufs_after": round(lufs(z), 2)}
    a.unlink(); b.unlink()
    return z, info


def lufs(x: np.ndarray) -> float:
    return pyln.Meter(SR).integrated_loudness(x)


def peak_loudness(x: np.ndarray) -> float:
    """Max momentary (400 ms) loudness, for short sounds where integrated loudness is meaningless."""
    m = pyln.Meter(SR, block_size=0.4)
    best = -120.0
    for i in range(0, max(1, len(x) - int(0.4 * SR)), int(0.1 * SR)):
        seg = x[i:i + int(0.4 * SR)]
        if len(seg) >= int(0.4 * SR):
            v = m.integrated_loudness(seg)
            best = max(best, v if np.isfinite(v) else -120.0)
    return best if best > -120 else lufs(np.pad(x, ((0, int(0.5 * SR)), (0, 0))))


def true_peak_db(x: np.ndarray) -> float:
    from scipy.signal import resample_poly
    return 20 * np.log10(np.max(np.abs(resample_poly(x, 4, 1, axis=0))) + 1e-12)


def smooth_gain(active: np.ndarray, low_db: float, high_db: float) -> np.ndarray:
    """active: bool per sample (voice). Gain in dB that is low_db while active, with attack/release ramps."""
    n = len(active)
    hop = int(0.01 * SR)
    a = active[::hop].astype(float)
    att, rel = int(DUCK_ATTACK / 0.01), int(DUCK_RELEASE / 0.01)
    # look ahead for the attack, hold for the release
    dil = a.copy()
    for k in range(1, att + 1):
        dil[:-k] = np.maximum(dil[:-k], a[k:])
    for k in range(1, rel + 1):
        dil[k:] = np.maximum(dil[k:], a[:-k])
    ker = np.ones(max(1, att)) / max(1, att)
    g = np.convolve(dil, ker, "same")
    g = np.clip(g, 0, 1)
    db = high_db + (low_db - high_db) * g
    return np.interp(np.arange(n), np.arange(len(db)) * hop, db)


class MixError(Exception):
    pass


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("folder")
    ap.add_argument("--check-only", action="store_true")
    a = ap.parse_args()
    try:
        run(Path(a.folder), a.check_only)
    except MixError as e:
        sys.exit(str(e))


def run(ep: Path, check_only: bool = False) -> dict:
    """Checks, mix, mux. Raises MixError("STOP: ...") on a failed check. Returns the report."""
    a = argparse.Namespace(check_only=check_only)
    sys_exit = lambda msg: (_ for _ in ()).throw(MixError(msg))
    code = ep.name.rsplit("__", 1)[-1]
    tl = json.loads((ep / "timeline.json").read_text(encoding="utf-8"))
    video = ep / f"{code}_映像.mp4"
    total = tl["total_sec"]
    N = int(round(total * SR))
    rep = {"episode": code, "timeline_total_sec": total, "checks": {}, "levels": {}}

    # ---------- checks
    vdur = float(json.loads(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "json", str(video)],
                                           capture_output=True, text=True, check=True).stdout)["format"]["duration"])
    rep["checks"]["video_sec"] = vdur
    if abs(vdur - total) > 1 / tl.get("fps", 30):
        sys_exit(f"STOP: video {vdur:.3f}s vs timeline {total:.3f}s (difference {vdur - total:+.3f}s)")
    narr = []
    for n in tl["narration"]:
        x = load(ep / n["file"], mono=True)
        narr.append({"scene": n["scene"], "start": n["start"], "end": n["start"] + len(x) / SR, "x": x})
    overlaps = [(p["scene"], q["scene"], round(p["end"] - q["start"], 3)) for p, q in zip(narr, narr[1:]) if p["end"] > q["start"] + 1e-6]
    if overlaps:
        sys_exit(f"STOP: narration overlaps {overlaps}")
    if narr[-1]["end"] > total:
        sys_exit(f"STOP: narration ends at {narr[-1]['end']:.3f}s after the video ({total:.3f}s)")
    by = {n["scene"]: n for n in narr}
    order = [n["scene"] for n in narr]
    quiz = []
    think = [p for p in tl.get("pauses", []) if p.get("countdown")]
    for i, p in enumerate(think):
        q = by[p["after_scene"]]
        nxt = by[order[order.index(p["after_scene"]) + 1]]
        need = p.get("sec") or (THINK_MIN["final"] if i == len(think) - 1 else THINK_MIN["default"])
        gap = nxt["start"] - q["end"]
        quiz.append({"question": q["scene"], "answer": nxt["scene"], "gap_sec": round(gap, 3), "need_sec": need,
                     "countdown": [p["start"], p["end"]], "ok": gap >= need - 0.005})
    rep["checks"]["quiz_gaps"] = quiz
    bad = [q for q in quiz if not q["ok"]]
    if bad:
        sys_exit(f"STOP: think time too short {bad}")
    print(json.dumps(rep["checks"], ensure_ascii=False, indent=1))
    if a.check_only:
        return rep

    # ---------- narration (mono, centre)
    vo = np.zeros((N, 1))
    for n in narr:
        place(vo, n["x"], n["start"])
    vo = voice_eq(vo)
    vo, vo_info = voice_dynamics(vo)
    rep["levels"]["narration"] = vo_info
    active = np.zeros(N, dtype=bool)
    hop = int(0.01 * SR)
    for n in narr:   # voiced span of each scene (the files have ~0.1 s of silence at both ends)
        i0, i1 = int(n["start"] * SR), min(N, int(n["end"] * SR))
        seg = vo[i0:i1, 0]
        rms = np.sqrt(np.convolve(seg ** 2, np.ones(hop) / hop, "same")[::hop] + 1e-12)
        on = np.flatnonzero(20 * np.log10(rms / rms.max()) > -40)
        if len(on):
            active[i0 + on[0] * hop:i0 + (on[-1] + 1) * hop] = True

    # ---------- BGM
    bgm = np.zeros((N, 2))
    song_gain = {}
    for b in tl["bgm"]:
        x = load(AUDIO / "bgm" / b["file"])
        song = re.sub(r"_part\d+of\d+$", "", Path(b["file"]).stem)
        if song not in song_gain:   # every song at the same loudness (opening/ending themes are quieter tracks)
            whole = AUDIO / "bgm" / f"{song}.wav"
            ref = load(whole) if whole.exists() else x
            song_gain[song] = -23.0 - lufs(ref)
        x = x * 10 ** (song_gain[song] / 20)
        need = int(round((b["end"] - b["start"]) * SR))
        if len(x) < need:
            print(f"note: {b['file']} is {len(x) / SR:.3f}s, timeline wants {need / SR:.3f}s (used as is)")
        x = fade(x[:need], b.get("fade_in", 0), b.get("fade_out", 0))
        place(bgm, x, b["start"])
    base = NARR_LUFS - (-23.0)   # songs are at -23 LUFS each
    rep["levels"]["bgm_song_gain_db"] = {k: round(v, 2) for k, v in song_gain.items()}
    gdb = smooth_gain(active, BGM_UNDER_VOICE_DB, BGM_FREE_DB) + base
    bgm *= (10 ** (gdb / 20))[:, None]
    rep["levels"]["bgm_under_voice_db"] = BGM_UNDER_VOICE_DB
    rep["levels"]["bgm_free_db"] = BGM_FREE_DB

    # ---------- SE
    se = np.zeros((N, 2))
    se_log = []
    for s in tl["se"]:
        x = load(AUDIO / "se" / s["file"])
        if s.get("loop_until"):
            n = int(round((s["loop_until"] - s["start"]) * SR))
            x = np.tile(x, (int(np.ceil(n / len(x))) + 1, 1))[:n]
            x = fade(x, 0, 0.05)
            rel = TICK_DB
        else:
            i0, i1 = int(s["start"] * SR), min(N, int(s["start"] * SR) + len(x))
            rel = SE_UNDER_VOICE_DB if active[i0:i1].any() else SE_FREE_DB
        gain = NARR_LUFS + rel - peak_loudness(x)
        place(se, x * 10 ** (gain / 20), s["start"])
        se_log.append({"file": s["file"], "start": s["start"], "relative_to_voice_db": rel})
    rep["levels"]["se"] = se_log

    # ---------- master: gain to TARGET_LUFS, then keep true peak <= TP_LIMIT
    vo2 = np.repeat(vo, 2, axis=1)
    mix = vo2 + bgm + se
    mg = TARGET_LUFS - lufs(mix)
    vo2, bgm, se, mix = (t * 10 ** (mg / 20) for t in (vo2, bgm, se, mix))
    tp = true_peak_db(mix)
    rep["levels"]["master_gain_db"] = round(mg, 2)
    rep["levels"]["true_peak_before_limiter_db"] = round(tp, 2)
    out_dir = ep / "mix"
    out_dir.mkdir(exist_ok=True)
    import tempfile
    raw = Path(tempfile.gettempdir()) / f"{code}_mix_prelimit.wav"   # local temp, not on Drive
    sf.write(str(raw), mix, SR, subtype="FLOAT")
    final = out_dir / f"{code}_mix.wav"
    # transparent peak control only if needed: oversampled limiter 0.5 dB under the limit
    if tp > TP_LIMIT - 0.3:
        lim = 10 ** ((TP_LIMIT - 0.5) / 20)
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(raw), "-af",
                        f"aresample=192000,alimiter=limit={lim:.4f}:attack=1:release=50:level=false,aresample=48000",
                        "-c:a", "pcm_s24le", str(final)], check=True)
    else:
        sf.write(str(final), mix, SR, subtype="PCM_24")
    raw.unlink()
    y, _ = sf.read(str(final), dtype="float64")
    rep["levels"]["final_lufs"] = round(lufs(y), 2)
    rep["levels"]["final_true_peak_db"] = round(true_peak_db(y), 2)
    rep["levels"]["final_sec"] = round(len(y) / SR, 3)
    for name, t in (("narration", vo2[:, :1]), ("bgm", bgm), ("se", se)):   # float: no clipping in the stems
        sf.write(str(out_dir / f"{code}_{name}.wav"), t, SR, subtype="FLOAT")
    # ---------- video: copy picture, AAC 48 kHz stereo
    out = ep / f"{code}_本編.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(video), "-i", str(final), "-map", "0:v:0", "-map", "1:a:0",
                    "-c:v", "copy", "-c:a", "aac", "-b:a", "320k", "-ar", "48000", "-ac", "2", "-movflags", "+faststart",
                    "-shortest", str(out)], check=True)
    pr = json.loads(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,codec_name,width,height,avg_frame_rate,sample_rate,channels:format=duration",
                                    "-of", "json", str(out)], capture_output=True, text=True, check=True).stdout)
    rep["output"] = {"file": out.name, "duration_sec": float(pr["format"]["duration"]),
                     "streams": [{k: v for k, v in s.items() if k != "index"} for s in pr["streams"]]}
    (out_dir / "mix_report.json").write_text(json.dumps(rep, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps({"levels": rep["levels"] | {"se": len(se_log)}, "output": rep["output"]}, ensure_ascii=False, indent=1))
    return rep


if __name__ == "__main__":
    main()
