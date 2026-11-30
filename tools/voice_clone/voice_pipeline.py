"""Own-voice narration model: recordings -> dataset -> Style-Bert-VITS2 (JP-Extra) -> AIVMX -> AivisSpeech.

Run with the Style-Bert-VITS2 venv python (see run_voice_pipeline.ps1, which also checks the GPU first).

    python voice_pipeline.py data            # convert + slice + transcribe + match to the script
    python voice_pipeline.py train           # preprocess + train (new run number)
    python voice_pipeline.py export          # checkpoints of the latest run -> .aivmx -> install in AivisSpeech
    python voice_pipeline.py samples         # sample wavs for every installed model of the latest run
    python voice_pipeline.py adopt <step>    # make a checkpoint the fixed "main" voice (stable style id)
    python voice_pipeline.py status

PRIVACY: everything this script writes (converted audio, clips, models, logs with transcripts) goes to
WORK_ROOT outside the git repo, or to the private Drive voice/ folder. Never move it into yt-pipeline.
"""
from __future__ import annotations

import argparse
import datetime as dt
import difflib
import json
import os
import re
import shutil
import subprocess
import sys
import time
import uuid
from pathlib import Path

import numpy as np
import soundfile as sf

# ---------------------------------------------------------------- paths / settings
HOME = Path(os.environ["USERPROFILE"])
WORK_ROOT = Path(os.environ.get("VOICE_WORK_ROOT", HOME / "voice-clone"))
SBV2 = WORK_ROOT / "Style-Bert-VITS2"
SBV2_PY = SBV2 / "venv" / "Scripts" / "python.exe"
WORK = WORK_ROOT / "work"
DRIVE_VOICE = Path(os.environ.get(
    "VOICE_DRIVE_DIR", r"G:\マイドライブ\Iceland Channel\000_共通素材\voice"))
REC_DIR = DRIVE_VOICE / "recordings"
SCRIPT_MD = DRIVE_VOICE / "声の録音台本_30分.md"
SAMPLES_DIR = DRIVE_VOICE / "samples"
AIVIS_URL = os.environ.get("AIVIS_URL", "http://127.0.0.1:10101")
MODEL_NAME = "myvoice"           # Style-Bert-VITS2 model folder name
SPEAKER_NAME = "自分の声"          # name shown in AivisSpeech
UUID_NS = uuid.UUID("6f1b3c2e-8a51-4c0e-9d7a-3b6f0e1d2c4a")
MAIN_MODEL_UUID = uuid.uuid5(UUID_NS, "main-model")
MAIN_SPEAKER_UUID = uuid.uuid5(UUID_NS, "main-speaker")

SR = 44100
HIGHPASS = "highpass=f=80:poles=2,highpass=f=80"   # measured: noise is sub-100 Hz rumble
MIN_CLIP, MAX_CLIP = 1.5, 14.0
MATCH_MIN = 0.90                 # kana similarity between ASR and script
CLIP_MATCH_MIN = 0.90            # same, for each finished clip transcribed on its own
RATE_RANGE = (0.75, 1.30)        # speaking rate vs. median (catches stumbles ASR silently cleaned up)

SAMPLE_TEXTS = {
    "scene01": "突然ですが、これ、読めますか？ 六文字あります。実は、動画の最後には自分で読めるようになります。",
    "scene03": "ゲームや映画で見かける、不思議な角ばった記号。魔法の呪文に見えますよね。でも、実際には人が言葉を書き残すために使った文字なんです。",
    # not in any recording / not in the 30-minute script (R04-style opening)
    "unseen": "今回は、本物のルーン石碑を一緒に読んでみます。石に刻まれた短い文から、千年前に生きた人たちの名前や家族のことが見えてきます。",
}

KANA_RE = re.compile(r"[ァ-ヴー]")
HINT_RE = re.compile(r"([一-龥々〆ヵヶ]+)（([ぁ-ゖー]+)）")


def log(*a):
    print(*a, flush=True)


def jdump(obj, path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=1), encoding="utf-8")


def jload(path: Path, default=None):
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else default


# ---------------------------------------------------------------- script (台本)
def apply_hints(text: str) -> str:
    """古（こ）フサルク -> こフサルク : the spoken reading replaces the kanji, the hint itself is not read."""
    return HINT_RE.sub(lambda m: m.group(2), text)


def split_sentences(par: str) -> list[str]:
    out = [s.strip() for s in re.findall(r"[^。？！?!]+[。？！?!]*", par)]
    return [s for s in out if s]


def parse_script() -> dict[str, list[list[str]]]:
    """{'rec_part01': [[sentence, ...] per paragraph, ...]}"""
    parts: dict[str, list[list[str]]] = {}
    cur = None
    for line in SCRIPT_MD.read_text(encoding="utf-8").splitlines():
        m = re.match(r"^## パート(\d+)", line)
        if m:
            cur = f"rec_part{int(m.group(1)):02d}"
            parts[cur] = []
            continue
        if line.startswith("#"):
            cur = None
            continue
        s = line.strip()
        if cur and s and not s.startswith(("---", "-", ">", "|", "*")):
            parts[cur].append(split_sentences(apply_hints(s)))
    return parts


def script_for(stem: str, parts) -> list[list[str]] | None:
    if stem in parts and parts[stem]:
        return parts[stem]
    for ext in (".txt", ".md"):   # later recordings: put the text next to the audio with the same name
        p = REC_DIR / f"{stem}{ext}"
        if p.exists():
            pars = [l.strip() for l in p.read_text(encoding="utf-8").split("\n\n") if l.strip()]
            return [split_sentences(apply_hints(" ".join(x.split()))) for x in pars]
    return None


_kana_cache: dict[str, str] = {}


def to_kana(text: str) -> str:
    if text not in _kana_cache:
        import pyopenjtalk
        _kana_cache[text] = "".join(KANA_RE.findall(pyopenjtalk.g2p(text, kana=True)))
    return _kana_cache[text]


def mora_count(kana: str) -> int:
    return len(re.sub(r"[ァィゥェォャュョヮ]", "", kana))


# ---------------------------------------------------------------- audio
def list_recordings() -> list[Path]:
    recs = {}
    for p in sorted(REC_DIR.glob("rec_*")):
        if p.suffix.lower() in (".wav", ".m4a", ".mp3", ".flac", ".aac", ".ogg"):
            recs.setdefault(p.stem, p)        # one source per stem; if both exist, the wav is used
            if p.suffix.lower() == ".wav":
                recs[p.stem] = p
    return [recs[k] for k in sorted(recs)]


def convert(src: Path) -> Path:
    """-> 44.1 kHz mono 16-bit wav with the 80 Hz high-pass (source on Drive is only read)."""
    dst = WORK / "converted" / f"{src.stem}.wav"
    stamp = WORK / "converted" / f"{src.stem}.src.json"
    sig = {"src": src.name, "size": src.stat().st_size, "mtime": src.stat().st_mtime, "af": HIGHPASS}
    if dst.exists() and jload(stamp) == sig:
        return dst
    dst.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(src), "-ac", "1", "-ar", str(SR),
                    "-af", HIGHPASS, "-c:a", "pcm_s16le", str(dst)], check=True)
    jdump(sig, stamp)
    return dst


def frame_db(x: np.ndarray, hop=441, win=882) -> np.ndarray:
    n = max(1, (len(x) - win) // hop + 1)
    idx = np.arange(win)[None, :] + hop * np.arange(n)[:, None]
    rms = np.sqrt(np.mean(x[idx] ** 2, axis=1) + 1e-12)
    return 20 * np.log10(rms + 1e-12)


def speech_chunks(x: np.ndarray, min_sil=0.18, min_speech=0.15):
    """Split on pauses. Returns (chunks [(start,end) s], threshold dB, noise floor dB)."""
    db = frame_db(x)
    hop = 0.01
    noise = float(np.percentile(db, 5))
    thr = max(-40.0, noise + 12.0)
    voiced = db > thr
    chunks, i, n = [], 0, len(voiced)
    while i < n:
        if voiced[i]:
            j = i
            while j < n and voiced[j]:
                j += 1
            chunks.append([i * hop, j * hop + 0.02])
            i = j
        else:
            i += 1
    merged = []
    for c in chunks:
        if merged and c[0] - merged[-1][1] < min_sil:
            merged[-1][1] = c[1]
        else:
            merged.append(c)
    return [tuple(c) for c in merged if c[1] - c[0] >= min_speech], thr, noise


# ---------------------------------------------------------------- ASR
_whisper = None


def asr(x16: np.ndarray) -> tuple[str, float]:
    global _whisper
    if _whisper is None:
        from faster_whisper import WhisperModel
        log("loading faster-whisper large-v3 ...")
        _whisper = WhisperModel("large-v3", device="cuda", compute_type="int8_float16")
    # whole recording at once (context makes short phrases and letter names far more accurate);
    # word timestamps are mapped back onto the pause-split chunks afterwards
    segs, _ = _whisper.transcribe(
        x16, language="ja", beam_size=5, condition_on_previous_text=False, vad_filter=False,
        word_timestamps=True,
        # generic prompt (NOT the script): keeps punctuation and fillers, does not hide stumbles
        initial_prompt="えーと、はい。こんにちは、元気ですか？ うーん、そうですね。")
    return [[w.start, w.end, w.word, w.probability] for s in segs for w in (s.words or [])]


def words_to_chunks(words, chunks) -> list[tuple[str, float]]:
    buckets = [[] for _ in chunks]
    for ws, we, wt, wp in words:
        mid = (ws + we) / 2
        k = min(range(len(chunks)), key=lambda i: 0 if chunks[i][0] <= mid <= chunks[i][1]
                else min(abs(mid - chunks[i][0]), abs(mid - chunks[i][1])))
        buckets[k].append((wt, wp))
    out = []
    for b in buckets:
        text = "".join(t for t, _ in b).strip()
        lp = float(np.mean([np.log(max(p, 1e-6)) for _, p in b])) if b else -9.0
        out.append((text, lp))
    return out


def resample16(x: np.ndarray) -> np.ndarray:
    import librosa
    return librosa.resample(x, orig_sr=SR, target_sr=16000).astype(np.float32)


# ---------------------------------------------------------------- data stage
def build_part(rec: Path, parts) -> dict:
    wav = convert(rec)
    x, sr = sf.read(wav, dtype="float32")
    assert sr == SR
    chunks, thr, noise = speech_chunks(x)
    cache = WORK / "asr" / f"{rec.stem}.json"
    sig = jload(WORK / "converted" / f"{rec.stem}.src.json")
    c = jload(cache, {})
    if c.get("sig") == sig and "words" in c:
        words = c["words"]
    else:
        words = asr(resample16(x))
        jdump({"sig": sig, "words": words}, cache)
    texts = words_to_chunks(words, chunks)

    script = script_for(rec.stem, parts)
    report = {"part": rec.stem, "source": rec.name, "duration": len(x) / SR, "noise_db": noise,
              "threshold_db": thr, "chunks": len(chunks), "kept": [], "rejected": []}

    # candidate units: runs of consecutive chunks that match runs of consecutive script sentences
    sent_runs = []
    if script:
        for pi, par in enumerate(script):
            for s in range(len(par)):
                for e in range(s + 1, min(len(par), s + 3) + 1):
                    txt = "".join(par[s:e])
                    sent_runs.append({"key": [(pi, k) for k in range(s, e)], "text": txt, "kana": to_kana(txt)})

    cands = []
    for i in range(len(chunks)):
        for j in range(i, min(len(chunks), i + 12)):
            a, b = chunks[i][0], chunks[j][1]
            if b - a > MAX_CLIP:
                break
            if b - a < MIN_CLIP:
                continue
            hyp = "".join(texts[k][0] for k in range(i, j + 1))
            hk = to_kana(hyp) if hyp else ""
            if not hk:
                continue
            if script:
                best = max(sent_runs, key=lambda r: difflib.SequenceMatcher(None, hk, r["kana"], autojunk=False).ratio(),
                           default=None)
                ratio = difflib.SequenceMatcher(None, hk, best["kana"], autojunk=False).ratio() if best else 0
                if ratio >= MATCH_MIN:
                    cands.append({"i": i, "j": j, "a": a, "b": b, "ratio": ratio, "text": best["text"],
                                  "kana": best["kana"], "key": best["key"], "asr": hyp})
            else:
                lp = min(texts[k][1] for k in range(i, j + 1))
                if lp > -0.35:
                    cands.append({"i": i, "j": j, "a": a, "b": b, "ratio": 1.0, "text": hyp, "kana": hk,
                                  "key": [("asr", i, j)], "asr": hyp})

    # choose from the END of the recording backwards: when a paragraph was re-read after a stumble,
    # the later (clean) take wins and the earlier take is dropped.
    used_chunks, used_sents, chosen = set(), set(), []
    by_end = {}
    for cd in cands:
        by_end.setdefault(cd["j"], []).append(cd)
    for j in range(len(chunks) - 1, -1, -1):
        if j in used_chunks:
            continue
        opts = [cd for cd in by_end.get(j, [])
                if not any(k in used_chunks for k in range(cd["i"], cd["j"] + 1))
                and not any(tuple(k) in used_sents for k in cd["key"])]
        if not opts:
            continue
        top = max(o["ratio"] for o in opts)
        cd = max([o for o in opts if o["ratio"] >= top - 0.02], key=lambda o: (len(o["key"]), o["ratio"]))
        chosen.append(cd)
        used_chunks.update(range(cd["i"], cd["j"] + 1))
        used_sents.update(tuple(k) for k in cd["key"])
    chosen.sort(key=lambda c: c["a"])

    for k in range(len(chunks)):
        if k not in used_chunks:
            a, b = chunks[k]
            report["rejected"].append({"t": [round(a, 2), round(b, 2)], "why": "no clean match (stumble / retake / noise)",
                                       "asr": texts[k][0]})

    # quality checks and cutting
    for cd in chosen:
        pre = cd["a"] - (chunks[cd["i"] - 1][1] if cd["i"] > 0 else 0)
        post = (chunks[cd["j"] + 1][0] if cd["j"] + 1 < len(chunks) else len(x) / SR) - cd["b"]
        a = max(0.0, cd["a"] - min(0.15, pre / 2))
        b = min(len(x) / SR, cd["b"] + min(0.15, post / 2))
        seg = x[int(a * SR):int(b * SR)]
        speech_time = sum(min(cb, cd["b"]) - max(ca, cd["a"]) for ca, cb in chunks[cd["i"]:cd["j"] + 1])
        cd.update(start=a, end=b, peak_db=float(20 * np.log10(np.max(np.abs(seg)) + 1e-9)),
                  rate=mora_count(cd["kana"]) / max(speech_time, 0.1), seg=seg)
    rates = [c["rate"] for c in chosen]
    med = float(np.median(rates)) if rates else 1.0
    # verification: transcribe every finished clip on its own; word timestamps of the whole-file pass can
    # drift across pauses, so a clip must still match its text when heard alone (no extra / missing words)
    clip_cache = jload(cache, {})
    clip_asr = clip_cache.get("clips", {})
    for cd in chosen:
        key = f"{cd['start']:.2f}-{cd['end']:.2f}"
        if key not in clip_asr:
            ws = asr(resample16(cd["seg"]))
            # drop Whisper's well-known silence hallucination
            clip_asr[key] = re.sub(r"ご視聴(いただき)?ありがとうございました。?", "", "".join(w[2] for w in ws)).strip()
        cd["clip_asr"] = clip_asr[key]
        hk = to_kana(cd["clip_asr"]) if cd["clip_asr"] else ""
        sm = difflib.SequenceMatcher(None, hk, cd["kana"], autojunk=False)
        cd["clip_match"] = sm.ratio() if hk else 0.0
        blocks = [b for b in sm.get_matching_blocks() if b.size]
        if blocks:   # unmatched kana at the edges = words from a neighbouring sentence, or a cut-off word
            f, l = blocks[0], blocks[-1]
            cd["edge"] = max(f.a, f.b, len(hk) - (l.a + l.size), len(cd["kana"]) - (l.b + l.size))
        else:
            cd["edge"] = 99
    clip_cache["clips"] = clip_asr
    jdump(clip_cache, cache)
    for cd in chosen:
        why = None
        if cd["peak_db"] > -0.3:
            why = f"clipping (peak {cd['peak_db']:.1f} dBFS)"
        elif not (RATE_RANGE[0] <= cd["rate"] / med <= RATE_RANGE[1]):
            why = f"speaking rate {cd['rate'] / med:.2f}x median (possible stumble/pause)"
        elif cd["clip_match"] < CLIP_MATCH_MIN:
            why = f"clip heard alone does not match its text ({cd['clip_match']:.2f})"
        elif cd["edge"] > 2:
            why = f"extra or missing words at the clip edge ({cd['edge']} kana)"
        info = {"t": [round(cd["start"], 2), round(cd["end"], 2)], "text": cd["text"], "asr": cd["clip_asr"],
                "match": round(cd["clip_match"], 3), "rate": round(cd["rate"] / med, 2)}
        if why:
            report["rejected"].append({**info, "why": why})
        else:
            report["kept"].append({**info, "seg": cd["seg"]})
    report["rejected"].sort(key=lambda r: r["t"][0])
    return report


def stage_data():
    parts = parse_script()
    recs = list_recordings()
    if not recs:
        sys.exit(f"no recordings in {REC_DIR}")
    ds = SBV2 / "Data" / MODEL_NAME
    raw = ds / "raw"
    if ds.exists():
        shutil.rmtree(ds)            # rebuilt from scratch every time (recordings are the source of truth)
    raw.mkdir(parents=True)
    lines, summary = [], {"built": dt.datetime.now().isoformat(timespec="seconds"), "parts": []}
    total = 0.0
    for rec in recs:
        log(f"== {rec.name}")
        r = build_part(rec, parts)
        for n, k in enumerate(r["kept"], 1):
            name = f"{rec.stem}_{n:03d}.wav"
            sf.write(raw / name, k.pop("seg"), SR, subtype="PCM_16")
            k["file"] = name
            total += k["t"][1] - k["t"][0]
            text = k["text"].replace("|", " ")
            lines.append(f"{name}|{MODEL_NAME}|JP|{text}")
        kept_s = sum(k["t"][1] - k["t"][0] for k in r["kept"])
        log(f"   kept {len(r['kept'])} clips ({kept_s / 60:.1f} min of {r['duration'] / 60:.1f}), "
            f"rejected {len(r['rejected'])}, noise floor {r['noise_db']:.1f} dB")
        summary["parts"].append(r)
    (ds / "esd.list").write_text("\n".join(lines) + "\n", encoding="utf-8")
    summary.update(clips=len(lines), minutes=round(total / 60, 2), recordings=[r.name for r in recs])
    jdump(summary, WORK / "dataset_report.json")
    log(f"dataset: {len(lines)} clips, {total / 60:.2f} min -> {ds}")


# ---------------------------------------------------------------- training
def runs() -> list[dict]:
    return jload(WORK / "runs.json", [])


def save_runs(r):
    jdump(r, WORK / "runs.json")


def sbv2(*args, **kw):
    env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUTF8="1")
    return subprocess.run([str(SBV2_PY), *map(str, args)], cwd=SBV2, env=env, check=True, **kw)


def stage_train(batch: int, epochs: int | None, save_every: int | None):
    rep = jload(WORK / "dataset_report.json")
    if not rep:
        sys.exit("run `data` first")
    n = rep["clips"]
    steps_per_epoch = max(1, int(n * 0.67) // batch)   # SBV2's length bucketing uses about 2/3 of the clips per epoch
    if epochs is None:   # ~100 epochs, capped so a run stays within a few hours on the RTX 3050
        epochs = max(30, min(100, 8000 // steps_per_epoch))
    total = steps_per_epoch * epochs
    if save_every is None:   # ~6 checkpoints to compare (small data overfits easily)
        save_every = max(200, int(round(total / 6 / 100.0)) * 100)
    rs = runs()
    run_no = (rs[-1]["run"] + 1) if rs else 1
    assets = SBV2 / "model_assets" / MODEL_NAME
    if assets.exists():
        if rs and any(assets.glob("*.safetensors")):   # keep the previous run's checkpoints under their run number
            shutil.move(str(assets), str(SBV2 / "model_assets" / f"{MODEL_NAME}_r{run_no - 1:02d}"))
        else:                                          # leftovers of an aborted attempt
            shutil.rmtree(assets)
    # 2 data-loader workers instead of 16: the default used ~12 GB of RAM and made the PC sluggish
    cfg = SBV2 / "config.yml"
    cfg.write_text(re.sub(r"(?m)^(\s*num_workers:)\s*\d+", r"\1 2", cfg.read_text(encoding="utf-8")), encoding="utf-8")
    log(f"run {run_no}: {n} clips / {rep['minutes']} min, batch {batch}, epochs {epochs}, ~{total} steps, save every {save_every}")
    t0 = time.time()
    sbv2("preprocess_all.py", "-m", MODEL_NAME, "--use_jp_extra", "-b", batch, "-e", epochs,
         "-s", save_every, "--normalize", "--yomi_error", "skip", "--num_processes", 4)
    t1 = time.time()
    sbv2("train_ms_jp_extra.py")
    t2 = time.time()
    ckpts = sorted(p.name for p in assets.glob(f"{MODEL_NAME}_e*_s*.safetensors"))
    rs.append({"run": run_no, "date": dt.datetime.now().isoformat(timespec="seconds"), "clips": n,
               "minutes": rep["minutes"], "recordings": rep["recordings"], "batch": batch, "epochs": epochs,
               "save_every": save_every, "preprocess_min": round((t1 - t0) / 60, 1),
               "train_min": round((t2 - t1) / 60, 1), "checkpoints": ckpts})
    save_runs(rs)
    log(f"run {run_no} done: preprocess {(t1 - t0) / 60:.1f} min, training {(t2 - t1) / 60:.1f} min, {len(ckpts)} checkpoints")


# ---------------------------------------------------------------- export to AivisSpeech
def http(method: str, path: str, **kw):
    import requests
    r = requests.request(method, AIVIS_URL + path, timeout=600, **kw)
    r.raise_for_status()
    return r


def step_of(name: str) -> int:
    return int(re.search(r"_s(\d+)", name).group(1))


def make_aivmx(ckpt: Path, model_uuid: uuid.UUID, speaker_uuid: uuid.UUID, label: str, run: dict) -> Path:
    import aivmlib
    from aivmlib.schemas.aivm_manifest import ModelArchitecture
    onnx = ckpt.with_suffix(".onnx")
    if not onnx.exists():
        sbv2("convert_onnx.py", "--model", ckpt)
    with open(ckpt.parent / "config.json", "rb") as hp, open(ckpt.parent / "style_vectors.npy", "rb") as sv:
        meta = aivmlib.generate_aivm_metadata(ModelArchitecture.StyleBertVITS2JPExtra, hp, sv)
    m = meta.manifest
    m.name = label
    m.description = f"run {run['run']}, {run['minutes']} min / {run['clips']} clips, step {step_of(ckpt.name)}"
    m.license = "Private. Own voice for the channel narration only. Do not share or redistribute."
    m.uuid = model_uuid
    m.training_steps = step_of(ckpt.name)
    m.training_epochs = int(re.search(r"_e(\d+)", ckpt.name).group(1))
    sp = m.speakers[0]
    sp.name = label
    sp.uuid = speaker_uuid
    sp.styles[0].name = "ノーマル"
    aivmlib.apply_aivm_manifest_to_hyper_parameters(meta)   # speaker name / model name into config, drops local paths
    out = WORK / "aivmx" / f"{label.replace(' ', '_')}.aivmx"
    out.parent.mkdir(parents=True, exist_ok=True)
    with open(onnx, "rb") as f:
        data = aivmlib.write_aivmx_metadata(f, meta)
    out.write_bytes(data)
    return out


def install(aivmx: Path, model_uuid: uuid.UUID):
    installed = http("GET", "/aivm_models").json()
    if str(model_uuid) in installed:
        http("DELETE", f"/aivm_models/{model_uuid}/uninstall")
    with open(aivmx, "rb") as f:
        http("POST", "/aivm_models/install", files={"file": (aivmx.name, f, "application/octet-stream")})


def cand_uuids(run_no: int, step: int):
    return uuid.uuid5(UUID_NS, f"model-r{run_no}-s{step}"), uuid.uuid5(UUID_NS, f"speaker-r{run_no}-s{step}")


def stage_export():
    rs = runs()
    if not rs:
        sys.exit("no training run yet")
    run = rs[-1]
    assets = SBV2 / "model_assets" / MODEL_NAME
    # remove the candidate models of older runs from AivisSpeech (the adopted "main" model stays)
    installed = http("GET", "/aivm_models").json()
    for old in rs[:-1]:
        for c in old.get("checkpoints", []):
            mu, _ = cand_uuids(old["run"], step_of(c))
            if str(mu) in installed:
                http("DELETE", f"/aivm_models/{mu}/uninstall")
    for c in run["checkpoints"]:
        st = step_of(c)
        label = f"{SPEAKER_NAME} r{run['run']:02d} s{st}"
        mu, su = cand_uuids(run["run"], st)
        log(f"export {c} -> {label}")
        install(make_aivmx(assets / c, mu, su, label, run), mu)
    if not run.get("adopted") and run["checkpoints"]:
        log("no checkpoint adopted for this run yet: listen to the samples, then `adopt <step>`")


def stage_adopt(step: int):
    rs = runs()
    run = rs[-1]
    c = next(c for c in run["checkpoints"] if step_of(c) == step)
    f = make_aivmx(SBV2 / "model_assets" / MODEL_NAME / c, MAIN_MODEL_UUID, MAIN_SPEAKER_UUID, SPEAKER_NAME, run)
    install(f, MAIN_MODEL_UUID)
    run["adopted"] = c
    save_runs(rs)
    log(f"adopted {c} as '{SPEAKER_NAME}' (style id: {style_ids().get(SPEAKER_NAME)})")


def style_ids() -> dict[str, int]:
    return {sp["name"]: sp["styles"][0]["id"] for sp in http("GET", "/speakers").json()}


def synth(text: str, style_id: int) -> bytes:
    q = http("POST", "/audio_query", params={"text": text, "speaker": style_id}).json()
    return http("POST", "/synthesis", params={"speaker": style_id}, json=q).content


def stage_samples():
    run = runs()[-1]
    ids = style_ids()
    SAMPLES_DIR.mkdir(parents=True, exist_ok=True)
    mins = f"{run['minutes']:.0f}min"
    targets = []
    for c in run["checkpoints"]:
        st = step_of(c)
        name = f"{SPEAKER_NAME} r{run['run']:02d} s{st}"
        if name in ids:
            ep = int(re.search(r"_e(\d+)", c).group(1))
            targets.append((f"r{run['run']:02d}_{mins}_e{ep:03d}_s{st:05d}", ids[name]))
    made = []
    for tag, sid in targets:
        for key, text in SAMPLE_TEXTS.items():
            p = SAMPLES_DIR / f"{tag}_{key}.wav"
            p.write_bytes(synth(text, sid))
            made.append(p.name)
    log(f"{len(made)} samples -> {SAMPLES_DIR}")
    for m in made:
        log("  ", m)


def stage_status():
    rep = jload(WORK / "dataset_report.json", {})
    log(json.dumps({k: rep.get(k) for k in ("built", "clips", "minutes", "recordings")}, ensure_ascii=False))
    for r in runs():
        log(json.dumps({k: v for k, v in r.items() if k != "checkpoints"}, ensure_ascii=False),
            "checkpoints:", [step_of(c) for c in r["checkpoints"]])
    try:
        log("AivisSpeech:", style_ids())
    except Exception as e:
        log("AivisSpeech not reachable:", e)



if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("data")
    t = sub.add_parser("train")
    t.add_argument("--batch", type=int, default=1)   # RTX 3050 6 GB: batch 2 spills into shared memory (3x slower)
    t.add_argument("--epochs", type=int)
    t.add_argument("--save-every", type=int)
    sub.add_parser("export")
    sub.add_parser("samples")
    a = sub.add_parser("adopt")
    a.add_argument("step", type=int)
    sub.add_parser("status")
    args = ap.parse_args()
    WORK.mkdir(parents=True, exist_ok=True)
    {"data": stage_data, "export": stage_export, "samples": stage_samples, "status": stage_status}.get(
        args.cmd, lambda: None)()
    if args.cmd == "train":
        stage_train(args.batch, args.epochs, args.save_every)
    elif args.cmd == "adopt":
        stage_adopt(args.step)
