"""Narration for one episode with the own voice (AivisSpeech), one WAV per scene.

    python make_narration.py R01                       # all scenes -> <episode>/narration/myvoice/
    python make_narration.py R01 --check               # + Whisper check of every scene against the script
    python make_narration.py R01 --scenes 01,03 --speed 1.05 --out speed_test/x1.05 --check
    python make_narration.py R01 --scenes 11 --check   # redo single scenes (e.g. after a dictionary fix)

Scenes come from the episode's ナレーション台本.txt ("NN｜time　title" header, narration text below).
Readings are fixed in the AivisSpeech user dictionary (Drive voice/dictionary.json); characters the engine
drops (Þ, Ð ...) are handled by voice/text_rules.json before synthesis. The script text itself is not changed.
Icelandic in the native voice: 〔is:つづり|カタカナ〕 in the script is read by Piper (is_IS-salka-medium) instead of the
own voice, with 0.3 s of silence around it (0.5 s between two Icelandic parts) and the level matched to the own voice.
  〔is-letters:A Á B|ア アウ ベー〕  letters read by their Icelandic names one by one (0.4 s apart); screen: letter + kana
  〔is-table:A Á B|ア アウ ベー〕    same, the screen only lights the letters up in the scene's table
<episode>/narration_overrides.json {"05": [{"from": "...", "to": "..."}]} applies such marks at synthesis time without
changing the script. Spellings Piper says badly can be respelled for the voice only: voice/icelandic_respell.json.
manifest: scenes[].segments (Icelandic parts, times inside the scene), caption_text (marks -> kana); the Whisper check
covers the own-voice parts only.
Output: WAV 48 kHz / 24-bit / mono, manifest.json, and <name>_narration_full.wav (all scenes joined, for checking).
Run with the Style-Bert-VITS2 venv python (faster-whisper is needed for --check).
"""
from __future__ import annotations

import argparse
import datetime as dt
import difflib
import io
import json
import re
import subprocess
import sys
from pathlib import Path

import numpy as np
import requests
import soundfile as sf

sys.path.insert(0, str(Path(__file__).parent))
from voice_pipeline import DRIVE_VOICE, to_kana  # noqa: E402

AIVIS = "http://127.0.0.1:10101"
STYLE_ID = 1602557792            # 自分の声 (fixed id, see voice_pipeline.py adopt)
EPISODES_ROOT = Path(r"G:\マイドライブ\Iceland Channel")
RULES_FILE = DRIVE_VOICE / "text_rules.json"
GAP_SEC = 0.5                    # silence between scenes in the joined check file
SR_OUT = 48000
PIPER_PY = Path.home() / "voice-clone" / "piper" / "venv" / "Scripts" / "python.exe"
PIPER_VOICE = "Piper is_IS-salka-medium (Talrómur corpus, CC BY 4.0)"
RESPELL_FILE = DRIVE_VOICE / "icelandic_respell.json"
GAP_IS, GAP_IS_IS, GAP_LETTER = 0.3, 0.5, 0.4
MARK = re.compile(r"〔is(?:-(letters|table))?:([^|〕]+)\|([^〕]*)〕")
LETTER_NAMES = {"A": "a", "Á": "á", "B": "bé", "D": "dé", "Ð": "eð", "E": "e", "É": "é", "F": "eff", "G": "gé", "H": "há",
                "I": "i", "Í": "í", "J": "joð", "K": "ká", "L": "ell", "M": "emm", "N": "enn", "O": "o", "Ó": "ó", "P": "pé",
                "R": "err", "S": "ess", "T": "té", "U": "u", "Ú": "ú", "V": "vaff", "X": "ex", "Y": "ypsilon",
                "Ý": "ypsilon ý", "Þ": "þorn", "Æ": "æ", "Ö": "ö"}


def find_episode(key: str) -> Path:
    p = Path(key)
    if p.is_dir():
        return p
    hits = [d for d in EPISODES_ROOT.glob("*/*") if d.is_dir() and d.name.endswith(f"__{key}")]
    if len(hits) != 1:
        sys.exit(f"episode {key}: found {len(hits)} folders")
    return hits[0]


SCRIPT_NAMES = ("ナレーション台本_編集用.txt", "ナレーション台本.txt")   # first one found is used


def script_file(ep: Path) -> Path:
    for name in SCRIPT_NAMES:
        if (ep / name).exists():
            return ep / name
    sys.exit(f"no narration script ({' / '.join(SCRIPT_NAMES)}) in {ep}")


def read_scenes(ep: Path) -> list[tuple[str, str]]:
    """Scene header lines: "01｜00:00–00:11　title" or "01 | 00:00–00:16 | title"; only the text below is read."""
    txt = script_file(ep).read_text(encoding="utf-8-sig")
    secs = re.findall(r"^(\d\d)\s*[｜|][^\n]*\n(.*?)(?=\n\d\d\s*[｜|]|\Z)", txt, re.S | re.M)
    return [(n, " ".join(l.strip() for l in body.strip().splitlines() if l.strip())) for n, body in secs]


def load_rules() -> list[dict]:
    if RULES_FILE.exists():
        return json.loads(RULES_FILE.read_text(encoding="utf-8"))["rules"]
    return []


def apply_overrides(ep: Path, n: str, text: str) -> str:
    f = ep / "narration_overrides.json"
    if not f.exists():
        return text
    for o in json.loads(f.read_text(encoding="utf-8")).get(n, []):
        if o["from"] not in text:
            sys.exit(f"STOP: narration_overrides.json scene {n}: text not found: {o['from'][:40]}")
        text = text.replace(o["from"], o["to"])
    return text


def parse_marks(text: str) -> list[dict]:
    """-> [{"kind": "ja", "text"} | {"kind": "is", "mode": word|letters|table, "spelling", "kana", "letters"?}]"""
    segs, pos = [], 0
    for m in MARK.finditer(text):
        if m.start() > pos:
            segs.append({"kind": "ja", "text": text[pos:m.start()]})
        mode, sp, kn = m.group(1) or "word", m.group(2).strip(), m.group(3).strip()
        seg = {"kind": "is", "mode": mode, "spelling": sp, "kana": kn}
        if mode != "word":
            toks, kanas = sp.split(), kn.split()
            if len(toks) != len(kanas):
                sys.exit(f"STOP: {m.group(0)}: {len(toks)} letters but {len(kanas)} kana")
            seg["letters"] = [{"letter": t, "kana": k} for t, k in zip(toks, kanas)]
        segs.append(seg)
        pos = m.end()
    if pos < len(text):
        segs.append({"kind": "ja", "text": text[pos:]})
    return segs


def caption_text(text: str) -> str:
    """Marks -> kana (captions): words joined with ・, letters with 、."""
    def k(m):
        return "、".join(m.group(3).split()) if m.group(1) else "・".join(m.group(3).split())
    text = re.sub(r"〕\s*〔is", "〕、〔is", text)     # Icelandic parts back to back: 、 between them in the caption
    return MARK.sub(k, text).replace(" ", "")


def speakable(t: str) -> bool:
    return bool(re.search(r"[ぁ-んァ-ヶ一-龯A-Za-z0-9々]", t))


def respell(t: str) -> str:
    table = json.loads(RESPELL_FILE.read_text(encoding="utf-8")).get("respell", {}) if RESPELL_FILE.exists() else {}
    for a, b in table.items():
        t = re.sub(rf"(?<!\w){re.escape(a)}(?!\w)", b, t)
    return t


def piper(texts: list[str], work: Path) -> list[np.ndarray]:
    """Piper (Salka) -> float32 48 kHz arrays, leading/trailing silence trimmed (20 ms kept)."""
    import librosa
    work.mkdir(parents=True, exist_ok=True)
    jobs = [{"text": t, "out": str(work / f"is_{i:03d}.wav")} for i, t in enumerate(texts)]
    r = subprocess.run([str(PIPER_PY), "-X", "utf8", str(Path(__file__).parent / "icelandic_tts.py")],
                       input=json.dumps(jobs, ensure_ascii=False), capture_output=True, text=True, encoding="utf-8")
    if r.returncode:
        sys.exit(f"STOP: Piper failed: {r.stderr[-400:]}")
    out = []
    for j in jobs:
        x, sr = sf.read(j["out"], dtype="float32")
        x = librosa.resample(x, orig_sr=sr, target_sr=SR_OUT)
        db = 20 * np.log10(np.abs(x) + 1e-9)
        on = np.where(db > db.max() - 40)[0]
        pad = int(0.02 * SR_OUT)
        out.append(x[max(0, on[0] - pad): on[-1] + pad] if len(on) else x)
        Path(j["out"]).unlink()
    return out


def level(x: np.ndarray) -> float:
    """Active speech level: RMS of the 10 ms frames within 30 dB of the loudest one."""
    h = int(0.01 * SR_OUT)
    fr = x[: len(x) // h * h].reshape(-1, h)
    rms = np.sqrt((fr ** 2).mean(axis=1) + 1e-12)
    act = rms[rms > rms.max() * 10 ** (-30 / 20)]
    return float(np.sqrt((act ** 2).mean())) if len(act) else 1e-6


def decode(wav: bytes) -> np.ndarray:
    r = subprocess.run(["ffmpeg", "-v", "error", "-i", "pipe:0", "-ac", "1", "-ar", str(SR_OUT), "-f", "f32le", "pipe:1"],
                       input=wav, capture_output=True, check=True)
    return np.frombuffer(r.stdout, dtype=np.float32).copy()


def mixed_scene(segs, rules, speed, intonation, is_audio, out: Path, n: str):
    """One take of a scene with Icelandic parts -> (scene wav, Icelandic segments with times, own-voice-only wav,
    reference kana of the own-voice parts, synthesis params)."""
    sil = lambda s: np.zeros(int(round(s * SR_OUT)), dtype=np.float32)
    ja_parts, readings, params0 = {}, [], None
    for i, sg in enumerate(segs):
        if sg["kind"] == "ja" and speakable(sg["text"]):
            wav, params = synth(spoken_text(sg["text"], rules), speed, intonation)
            readings.append(params.pop("_reading"))
            params0 = params0 or params
            ja_parts[i] = decode(wav)
    target = level(np.concatenate(list(ja_parts.values()))) if ja_parts else 10 ** (-20 / 20)
    pieces, out_segs = [], []
    state = {"t": 0.0, "prev": None}

    def add(x):
        pieces.append(x)
        state["t"] += len(x) / SR_OUT

    def matched(x):
        return x * min(target / level(x), 0.89 / (np.abs(x).max() + 1e-9))

    ia = iter(is_audio)
    for i, sg in enumerate(segs):
        if sg["kind"] == "ja":
            if i in ja_parts:
                if state["prev"] == "is":
                    add(sil(GAP_IS))
                add(ja_parts[i]); state["prev"] = "ja"
            continue
        if state["prev"] == "ja":
            add(sil(GAP_IS))
        elif state["prev"] == "is":
            add(sil(GAP_IS_IS))
        rec = {k: v for k, v in sg.items() if k != "letters"}
        rec["start"] = round(state["t"], 3)
        if sg["mode"] == "word":
            add(matched(next(ia)))
        else:
            rec["letters"] = []
            for li, L in enumerate(sg["letters"]):
                if li:
                    add(sil(GAP_LETTER))
                s0 = state["t"]
                add(matched(next(ia)))
                rec["letters"].append({**L, "start": round(s0, 3), "end": round(state["t"], 3)})
        rec["end"] = round(state["t"], 3)
        out_segs.append(rec); state["prev"] = "is"
    f = out / f"_take_{n}.wav"
    sf.write(str(f), np.concatenate(pieces), SR_OUT, subtype="PCM_24")
    jf = out / f"_ja_{n}.wav"
    ja = [p for k in sorted(ja_parts) for p in (ja_parts[k], sil(0.3))]
    sf.write(str(jf), np.concatenate(ja) if ja else sil(0.5), SR_OUT, subtype="PCM_24")
    return f, out_segs, jf, kana("".join(readings)), params0 or {}


def spoken_text(text: str, rules) -> str:
    for r in rules:
        text = re.sub(r["pattern"], r["replace"], text)
    return text


def synth(text: str, speed: float, intonation: float) -> tuple[bytes, dict]:
    q = requests.post(f"{AIVIS}/audio_query", params={"text": text, "speaker": STYLE_ID}, timeout=600)
    q.raise_for_status()
    q = q.json()
    q["speedScale"] = speed
    q["intonationScale"] = intonation
    q["outputSamplingRate"] = SR_OUT
    q["outputStereo"] = False
    w = requests.post(f"{AIVIS}/synthesis", params={"speaker": STYLE_ID}, json=q, timeout=600)
    w.raise_for_status()
    params = {k: q[k] for k in ("speedScale", "intonationScale", "pitchScale", "volumeScale", "prePhonemeLength",
                                "postPhonemeLength", "pauseLengthScale", "tempoDynamicsScale") if k in q}
    # AivisSpeech passes "？" to the model as text (no is_interrogative flag): the model shapes the question itself
    reading = "".join(m["text"] for ap in q["accent_phrases"] for m in ap["moras"])   # with the user dictionary applied
    return w.content, {**params, "question_marks": text.count("？") + text.count("?"), "_reading": reading}


def to_24bit(wav_bytes: bytes, dst: Path) -> float:
    dst.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", "pipe:0", "-ac", "1", "-ar", str(SR_OUT), "-c:a", "pcm_s24le", str(dst)],
                   input=wav_bytes, check=True)
    return sf.info(str(dst)).duration


_wm = None


def asr(path: Path) -> str:
    global _wm
    if _wm is None:
        from faster_whisper import WhisperModel
        try:
            _wm = WhisperModel("large-v3", device="cuda", compute_type="int8_float16")
        except Exception:
            _wm = WhisperModel("large-v3", device="cpu", compute_type="int8")
    import librosa
    x, sr = sf.read(str(path), dtype="float32")
    x16 = librosa.resample(x, orig_sr=sr, target_sr=16000)
    return "".join(s.text for s in _wm.transcribe(x16, language="ja", beam_size=5)[0]).strip()


_ROW = {}
for _v, _ks in {"ア": "アカガサザタダナハバパマヤラワャァ", "イ": "イキギシジチヂニヒビピミリィ", "ウ": "ウクグスズツヅヌフブプムユルュゥヴ",
                "エ": "エケゲセゼテデネヘベペメレェ", "オ": "オコゴソゾトドノホボポモヨロヲョォ"}.items():
    for _k in _ks:
        _ROW[_k] = _v


def kana(text: str) -> str:
    """Comparable reading. を/ヂ/ヅ -> オ/ジ/ズ, and every long vowel written one way (ドオガ = ドウガ = ドーガ -> ドーガ,
    ケエ = ケイ = ケー -> ケー), so the engine's spelling and Whisper's text compare fairly."""
    k = to_kana(text).replace("ヲ", "オ").replace("ヂ", "ジ").replace("ヅ", "ズ")
    out = []
    for c in k:
        prev = _ROW.get(out[-1]) if out else None
        if prev and (c == prev or (prev == "オ" and c == "ウ") or (prev == "エ" and c == "イ")):
            out.append("ー")
        else:
            out.append(c)
    return "".join(out)


def diff_words(heard: str, ref_kana: str) -> list[str]:
    a, b = kana(heard), ref_kana
    out = []
    for op, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if op != "equal" and max(i2 - i1, j2 - j1) >= 2:
            out.append(f"script {b[max(0, j1 - 3):j2 + 3]} / heard {a[max(0, i1 - 3):i2 + 3]}")
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("episode", help="R01 or an episode folder")
    ap.add_argument("--scenes", default="", help="e.g. 01,03 (default: all)")
    ap.add_argument("--speed", type=float, default=1.0)
    ap.add_argument("--intonation", type=float, default=1.0)
    ap.add_argument("--out", default="", help="sub-folder of narration/myvoice (for test variants)")
    ap.add_argument("--check", action="store_true", help="Whisper check against the script")
    ap.add_argument("--takes", type=int, default=1, help="with --check: synthesize N takes per scene, keep the clearest")
    ap.add_argument("--rescore", action="store_true", help="only recompute the check scores from the saved Whisper text")
    a = ap.parse_args()

    ep = find_episode(a.episode)
    key = ep.name.rsplit("__", 1)[-1]
    out = ep / "narration" / "myvoice" / a.out if a.out else ep / "narration" / "myvoice"
    scenes = read_scenes(ep)
    want = {s.strip() for s in a.scenes.split(",") if s.strip()}
    rules = load_rules()
    mpath = out / "manifest.json"
    manifest = json.loads(mpath.read_text(encoding="utf-8")) if mpath.exists() else {"scenes": {}}
    engine = requests.get(f"{AIVIS}/version").json()
    model = next((m for m in requests.get(f"{AIVIS}/aivm_models").json().values()
                  if any(st["local_id"] is not None and sp["name"] == "自分の声" for sp in m["manifest"]["speakers"] for st in sp["styles"])), None)
    manifest.update({
        "episode": key, "folder": ep.name, "script": script_file(ep).name, "engine": f"AivisSpeech Engine {engine}", "style_id": STYLE_ID,
        "speaker": "自分の声", "model_uuid": model["manifest"]["uuid"] if model else None,
        "model_description": model["manifest"].get("description") if model else None,
        "format": "WAV 48 kHz / 24-bit PCM / mono", "dictionary": str(DRIVE_VOICE / "dictionary.json"),
        "text_rules": str(RULES_FILE), "updated": dt.datetime.now().isoformat(timespec="seconds"),
    })
    if a.rescore:
        for n, s in manifest["scenes"].items():
            if "check" in s and (not want or n in want):
                q = requests.post(f"{AIVIS}/audio_query", params={"text": s.get("check_spoken") or s.get("spoken_text") or s["text"], "speaker": STYLE_ID}).json()
                ref = kana("".join(m["text"] for ap in q["accent_phrases"] for m in ap["moras"]))
                heard = s["check"]["whisper"]
                s["check"]["match"] = round(difflib.SequenceMatcher(None, kana(heard), ref, autojunk=False).ratio(), 3)
                s["check"]["differences"] = diff_words(heard, ref)
                print(f"scene {n}: match {s['check']['match']:.3f}")
        mpath.write_text(json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8")
        return
    for n, text in scenes:
        if want and n not in want:
            continue
        marked = apply_overrides(ep, n, text)
        if MARK.search(marked):
            segs = parse_marks(marked)
            words = []
            for sg in segs:
                if sg["kind"] != "is":
                    continue
                if sg["mode"] == "word":
                    words.append(respell(sg["spelling"]))
                else:
                    words += [respell(LETTER_NAMES.get(L["letter"], L["letter"])) for L in sg["letters"]]
            is_audio = piper(words, out / "_piper")
            f = out / f"scene_{n}.wav"
            best = None
            for take in range(max(1, a.takes) if a.check else 1):
                tmp, out_segs, jf, ref, params = mixed_scene(segs, rules, a.speed, a.intonation, is_audio, out, n)
                ja_text = "".join(sg["text"] for sg in segs if sg["kind"] == "ja")
                entry = {"file": f.name, "text": text, "marked_text": marked if marked != text else None,
                         "caption_text": caption_text(marked), "spoken_text": None,
                         "check_spoken": spoken_text(ja_text, rules), "segments": out_segs,
                         "icelandic_voice": PIPER_VOICE, "icelandic_spoken": words,
                         "style_id": STYLE_ID, "params": params, "duration_sec": round(sf.info(str(tmp)).duration, 3)}
                if a.check:
                    heard = asr(jf)
                    m = difflib.SequenceMatcher(None, kana(heard), ref, autojunk=False).ratio()
                    entry["check"] = {"whisper": heard, "match": round(m, 3), "differences": diff_words(heard, ref),
                                      "takes": max(1, a.takes), "scope": "own voice only (Icelandic parts excluded)"}
                jf.unlink()
                if best is None or entry.get("check", {}).get("match", 0) > best[0].get("check", {}).get("match", 0):
                    if best:
                        best[1].unlink()
                    best = (entry, out / f"_best_{n}.wav")
                    tmp.replace(best[1])
                else:
                    tmp.unlink()
            entry, bf = best
            bf.replace(f)
            manifest["scenes"][n] = entry
            print(f"scene {n}: {entry['duration_sec']:5.1f}s  Icelandic parts {len(entry['segments'])}"
                  + (f"  match {entry['check']['match']:.3f} (own voice)" if a.check else ""), flush=True)
            continue
        said = spoken_text(text, rules)
        f = out / f"scene_{n}.wav"
        best = None
        for take in range(max(1, a.takes) if a.check else 1):
            wav, params = synth(said, a.speed, a.intonation)   # each synthesis differs slightly (sampling)
            ref = kana(params.pop("_reading"))   # what the engine was asked to say (dictionary readings included)
            tmp = out / f"_take_{n}.wav"
            dur = to_24bit(wav, tmp)
            entry = {"file": f.name, "text": text, "spoken_text": said if said != text else None,
                     "style_id": STYLE_ID, "params": params, "duration_sec": round(dur, 3)}
            if a.check:
                heard = asr(tmp)
                m = difflib.SequenceMatcher(None, kana(heard), ref, autojunk=False).ratio()
                entry["check"] = {"whisper": heard, "match": round(m, 3), "differences": diff_words(heard, ref),
                                  "takes": max(1, a.takes)}
            if best is None or entry.get("check", {}).get("match", 0) > best[0].get("check", {}).get("match", 0):
                if best:
                    best[1].unlink()
                best = (entry, out / f"_best_{n}.wav")
                tmp.replace(best[1])
            else:
                tmp.unlink()
        entry, bf = best
        bf.replace(f)
        dur = entry["duration_sec"]
        manifest["scenes"][n] = entry
        print(f"scene {n}: {dur:5.1f}s" + (f"  match {entry['check']['match']:.3f}" if a.check else ""), flush=True)
    manifest["scenes"] = dict(sorted(manifest["scenes"].items()))
    manifest["total_sec"] = round(sum(s["duration_sec"] for s in manifest["scenes"].values()), 2)
    manifest["icelandic_voice"] = PIPER_VOICE if any(s.get("segments") for s in manifest["scenes"].values()) else None
    mpath.parent.mkdir(parents=True, exist_ok=True)
    # joined check file (scene order, GAP_SEC of silence between scenes)
    parts = []
    for n, s in manifest["scenes"].items():
        x, sr = sf.read(str(out / s["file"]), dtype="float32")
        parts += [x, np.zeros(int(GAP_SEC * sr), dtype=np.float32)]
    full = out / f"{key}_narration_full.wav"
    if parts and not a.out:
        sf.write(str(full), np.concatenate(parts[:-1]), SR_OUT, subtype="PCM_24")
        manifest["full_file"] = {"file": full.name, "gap_between_scenes_sec": GAP_SEC,
                                 "duration_sec": round(sf.info(str(full)).duration, 2)}
    mpath.write_text(json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"{len(manifest['scenes'])} scenes, {manifest['total_sec']:.1f}s -> {out}")


if __name__ == "__main__":
    main()
