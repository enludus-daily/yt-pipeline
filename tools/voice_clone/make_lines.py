"""Short narration lines with the own voice (AivisSpeech 「自分の声」), one WAV per line.

    python make_lines.py <lines.json> <out_dir> [--takes 3] [--only n04,n08]

lines.json: {"defaults": {"speedScale": 1.0, "intonationScale": 1.0, ...},
             "lines": [{"id": "n01", "text": "...", "spoken": "...(optional respelling)", "params": {...}}]}
Each line: N takes, Whisper check (large-v3) against the engine's reading, the clearest take is kept.
Silence at the head and tail is trimmed to TRIM_PAD (<= 0.1 s). Output: WAV 48 kHz / 24-bit / mono + voice.json.
Run with the Style-Bert-VITS2 venv python (faster-whisper).
"""
from __future__ import annotations

import argparse
import datetime as dt
import difflib
import json
import sys
from pathlib import Path

import numpy as np
import requests
import soundfile as sf

sys.path.insert(0, str(Path(__file__).parent))
from make_narration import AIVIS, STYLE_ID, SR_OUT, asr, decode, diff_words, kana  # noqa: E402

TRIM_PAD = 0.04      # seconds of silence kept at each end
TRIM_DB = 45         # frames quieter than (peak - TRIM_DB) count as silence


def synth(text: str, params: dict) -> tuple[np.ndarray, dict, str]:
    q = requests.post(f"{AIVIS}/audio_query", params={"text": text, "speaker": STYLE_ID}, timeout=600)
    q.raise_for_status()
    q = q.json()
    q.update(params)
    q["outputSamplingRate"] = SR_OUT
    q["outputStereo"] = False
    w = requests.post(f"{AIVIS}/synthesis", params={"speaker": STYLE_ID}, json=q, timeout=600)
    w.raise_for_status()
    used = {k: q[k] for k in ("speedScale", "intonationScale", "pitchScale", "volumeScale", "prePhonemeLength",
                              "postPhonemeLength", "pauseLengthScale", "tempoDynamicsScale") if k in q}
    reading = "".join(m["text"] for ap in q["accent_phrases"] for m in ap["moras"])
    return decode(w.content), used, reading


def trim(x: np.ndarray) -> np.ndarray:
    h = int(0.005 * SR_OUT)
    fr = x[: len(x) // h * h].reshape(-1, h)
    db = 20 * np.log10(np.sqrt((fr ** 2).mean(axis=1)) + 1e-9)
    on = np.where(db > db.max() - TRIM_DB)[0]
    if not len(on):
        return x
    pad = int(TRIM_PAD * SR_OUT)
    y = x[max(0, on[0] * h - pad): min(len(x), (on[-1] + 1) * h + pad)].copy()
    f = int(0.005 * SR_OUT)               # 5 ms fades so the cut is click-free
    y[:f] *= np.linspace(0, 1, f)
    y[-f:] *= np.linspace(1, 0, f)
    return y


def edge_silence(x: np.ndarray) -> tuple[float, float]:
    h = int(0.005 * SR_OUT)
    fr = x[: len(x) // h * h].reshape(-1, h)
    db = 20 * np.log10(np.sqrt((fr ** 2).mean(axis=1)) + 1e-9)
    on = np.where(db > db.max() - TRIM_DB)[0]
    return round(on[0] * h / SR_OUT, 3), round((len(fr) - 1 - on[-1]) * h / SR_OUT, 3)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("lines")
    ap.add_argument("out")
    ap.add_argument("--takes", type=int, default=3)
    ap.add_argument("--only", default="")
    a = ap.parse_args()
    spec = json.loads(Path(a.lines).read_text(encoding="utf-8-sig"))
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    only = {s for s in a.only.split(",") if s}
    vpath = out / "voice.json"
    old = json.loads(vpath.read_text(encoding="utf-8")) if vpath.exists() else {}
    done = {l["id"]: l for l in old.get("lines", [])}
    model = next((m for m in requests.get(f"{AIVIS}/aivm_models").json().values()
                  if any(st["local_id"] is not None and sp["name"] == "自分の声"
                         for sp in m["manifest"]["speakers"] for st in sp["styles"])), None)
    for ln in spec["lines"]:
        if only and ln["id"] not in only:
            continue
        params = {**spec.get("defaults", {}), **ln.get("params", {})}
        said = ln.get("spoken") or ln["text"]
        best = None
        for t in range(a.takes):
            x, used, reading = synth(said, params)
            x = trim(x)
            tmp = out / f"_take_{ln['id']}.wav"
            sf.write(str(tmp), x, SR_OUT, subtype="PCM_24")
            heard = asr(tmp)
            ref = kana(reading)
            m = difflib.SequenceMatcher(None, kana(heard), ref, autojunk=False).ratio()
            print(f"{ln['id']} take {t + 1}: {len(x) / SR_OUT:.2f}s match {m:.3f}  {heard}", flush=True)
            if best is None or m > best[0]:
                best = (m, x, used, heard, diff_words(heard, ref))
            tmp.unlink()
        m, x, used, heard, diffs = best
        f = out / f"{ln['id']}.wav"
        sf.write(str(f), x, SR_OUT, subtype="PCM_24")
        head, tail = edge_silence(x)
        done[ln["id"]] = {"id": ln["id"], "file": f.name, "text": ln["text"],
                          "spoken_text": said if said != ln["text"] else None,
                          "original_text": ln.get("original_text"), "change_note": ln.get("change_note"),
                          "params": used, "duration_sec": round(len(x) / SR_OUT, 3),
                          "lead_silence_sec": head, "tail_silence_sec": tail,
                          "check": {"whisper": heard, "match": round(m, 3), "differences": diffs, "takes": a.takes}}
    lines = [done[l["id"]] for l in spec["lines"] if l["id"] in done]
    voice = {
        "model": {"engine": f"AivisSpeech Engine {requests.get(f'{AIVIS}/version').json()}",
                  "speaker": "自分の声", "style": "ノーマル", "style_id": STYLE_ID,
                  "model_uuid": model["manifest"]["uuid"] if model else None,
                  "model_description": model["manifest"].get("description") if model else None,
                  "trained_with": "Style-Bert-VITS2 2.7.0 JP-Extra (model_assets/myvoice_v2_A), the channel owner's own recordings",
                  "same_as": "Iceland Channel narration (style id 1602557792)"},
        "format": "WAV 48 kHz / 24-bit PCM / mono, head/tail silence trimmed (<= 0.1 s)",
        "generated": dt.datetime.now().isoformat(timespec="seconds"),
        "total_sec": round(sum(l["duration_sec"] for l in lines), 2),
        "lines": lines,
    }
    vpath.write_text(json.dumps(voice, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"{len(lines)} lines, {voice['total_sec']:.2f}s -> {out}")


if __name__ == "__main__":
    main()
