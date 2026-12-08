"""Daily automation for "アイスランドのふしぎ帖": move every episode one stage forward, keep YouTube 7 days ahead.

usage (Style-Bert-VITS2 venv python; the Windows task runs it every day at 10:00):
  python iceland/daily_run.py                 # normal run
  python iceland/daily_run.py --dry-run       # show what would be done, change nothing
  python iceland/daily_run.py --only R02      # one episode
  python iceland/daily_run.py --report        # only rewrite the progress table
  python iceland/daily_run.py --retry         # (11:00 task) run only if today's 10:00 run did not finish

Stages (<episode>/status.json "stage"; one step per episode per run):
  waiting_script -> script     ナレーション台本_編集用.txt exists
  script    -> narration       読み注意.txt words into the AivisSpeech dictionary, narration + Whisper check
                               (mean >= 0.95; scenes < 0.85 are re-made, still < 0.85 -> blocked)
  narration -> assets          scene_plan.json + every asset it names exist (scene numbers = narration)
  assets    -> rendered        render_episode.py: picture, mix, captions; checks (think time, answer frames,
                               overlaps, length, -14 LUFS / -1 dBTP)
  rendered  -> ready           make_shorts.py from scene_plan "shorts" (4); checks (20-40 s, loudness, text area)
  ready     -> scheduled       only when config/channels/iceland.json "auto_publish" is true: upload in publish
                               order (episode 19:00, its 4 shorts the next day 10:00/12:15/17:30/21:30) until
                               the episodes are scheduled 7 days ahead; URLs and times written back
status.json "hold": "<reason>" builds the episode up to ready but never schedules it (e.g. R41 until its letters are
checked against the film); "publish_first": true schedules it before the other ready episodes, on the earliest free
day, even past the 7-day horizon.
A failed check stops only that episode ("blocked" + reason); remove "blocked" from status.json (or fix the input
and run again: inputs newer than the block are retried automatically). GPU steps (Whisper) wait for the GPU when
another program (Enludus image generation) computes on it, and are postponed to the next run if it stays busy.
At the end: Drive 000_共通素材/status/進行表.json + 進行表.md, log in ~/voice-clone/logs/daily and status/log/.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import shutil
import subprocess
import sys
import time
import traceback
from pathlib import Path
from zoneinfo import ZoneInfo

REPO = Path(__file__).resolve().parents[1]
HERE = REPO / "iceland"
VC = REPO / "tools" / "voice_clone"
DRIVE = Path(r"G:\マイドライブ\Iceland Channel")
EPISODE_GLOB = "[0-9][0-9][0-9]_公開順v4_*"     # 010_公開順v4_第01〜20回, 011_公開順v4_第21〜40回, 012 ... (all of them)
COMMON = DRIVE / "000_共通素材"
STATUS_DIR = COMMON / "status"
HOME = Path.home()
PY = HOME / "voice-clone" / "Style-Bert-VITS2" / "venv" / "Scripts" / "python.exe"     # heavy work
PY_REPO = REPO / ".venv" / "Scripts" / "python.exe"                                    # YouTube API
LOG_DIR = HOME / "voice-clone" / "logs" / "daily"
LOCK = HOME / "voice-clone" / "daily_run.lock"
CHANNEL_ID = "UCkqEt8iVfqKm3O92cLzewfg"
JST = ZoneInfo("Asia/Tokyo")
DAYS_AHEAD = 7
HEAVY_BUDGET_H = 6.0
SETTLE_MIN = 30          # scene_plan/assets must be unchanged this long before an episode is (re)built     # no new heavy step (narration / render / shorts) starts after this many hours of a run
ORDER = ["waiting_script", "script", "narration", "assets", "rendered", "ready", "scheduled"]
GPU_ALLOWED = ("voicevox_engine", "AivisSpeech-Engine")
OWN_JOBS = ("voice-clone", "/tools/voice_clone/", "/yt-pipeline/iceland/")   # our own Whisper / training jobs (command line)

_log_lines: list[str] = []


def log(msg: str):
    line = f"[{dt.datetime.now(JST):%H:%M:%S}] {msg}"
    print(line, flush=True)
    _log_lines.append(line)


def run(cmd, timeout=None, py=None) -> subprocess.CompletedProcess:
    env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUTF8="1")
    r = subprocess.run([str(py or PY), "-X", "utf8", *map(str, cmd)], capture_output=True, text=True, encoding="utf-8",
                       errors="replace", env=env, timeout=timeout, cwd=str(REPO))
    out = "\n".join(l for l in (r.stdout + r.stderr).splitlines() if "pkg_resources" not in l and "resource_filename" not in l)
    for l in out.splitlines()[-12:]:
        log("    " + l[:240])
    r.out = out
    return r


# ------------------------------------------------------------------ episodes / status
def episodes():
    """Episode folders (NNN_<title>__<code>; code R01, 036 ...) in every 0XX_公開順v4_... folder; publish order = NNN."""
    out = []
    for base in sorted(p for p in DRIVE.glob(EPISODE_GLOB) if p.is_dir()):
        for d in base.iterdir():
            m = re.match(r"^(\d{3})_.+__([A-Za-z0-9]+)$", d.name)
            if d.is_dir() and m:
                out.append({"num": m.group(1), "code": m.group(2), "dir": d, "group": base.name})
    out.sort(key=lambda e: (int(e["num"]), e["group"]))
    return out


def load_status(ep) -> dict:
    p = ep["dir"] / "status.json"
    if p.exists():
        return json.loads(p.read_text(encoding="utf-8"))
    sched = json.loads((REPO / "publish" / "scheduled-iceland.json").read_text()) if (REPO / "publish" / "scheduled-iceland.json").exists() else {}
    stage = "scheduled" if f"{ep['num']}_{ep['code']}" in sched else ("script" if (ep["dir"] / "ナレーション台本_編集用.txt").exists() else "waiting_script")
    return {"code": ep["code"], "folder": ep["dir"].name, "stage": stage, "blocked": None, "history": []}


def save_status(ep, st, dry):
    st["updated"] = dt.datetime.now(JST).isoformat(timespec="seconds")
    if not dry:
        (ep["dir"] / "status.json").write_text(json.dumps(st, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


def advance(st, to, note=""):
    st["history"].append({"at": dt.datetime.now(JST).isoformat(timespec="seconds"), "from": st["stage"], "to": to, "note": note})
    st["stage"], st["blocked"] = to, None


def block(st, reason):
    st["blocked"] = {"reason": reason, "at": dt.datetime.now(JST).isoformat(timespec="seconds"), "stage": st["stage"]}
    log(f"  BLOCKED: {reason}")


def inputs_newer_than_block(ep, st) -> bool:
    if not st.get("blocked"):
        return True
    t = dt.datetime.fromisoformat(st["blocked"]["at"]).timestamp()
    names = ["ナレーション台本_編集用.txt", "読み注意.txt", "scene_plan.json"]
    files = [ep["dir"] / n for n in names] + (list((ep["dir"] / "assets").glob("*")) if (ep["dir"] / "assets").exists() else [])
    files += [ep["dir"] / n for n in ("概要欄.txt", "タイトル.txt", "サムネイル.jpg")]
    return any(f.exists() and f.stat().st_mtime > t for f in files)


# ------------------------------------------------------------------ helpers
def gpu_busy() -> str | None:
    try:
        smi = subprocess.run(["nvidia-smi"], capture_output=True, text=True).stdout
    except FileNotFoundError:
        return None
    pids = [int(m.group(1)) for m in re.finditer(r"^\|\s+\d+\s+\S+\s+\S+\s+(\d+)\s+C\s+", smi, re.M)]
    busy = []
    for pid in pids:
        q = subprocess.run(["powershell", "-NoProfile", "-Command",
                            f"$p = Get-CimInstance Win32_Process -Filter 'ProcessId={pid}'; \"$($p.ExecutablePath)|$($p.CommandLine)\""],
                           capture_output=True, text=True, encoding="utf-8", errors="replace").stdout.strip()
        path, _, cmdline = q.partition("|")
        norm = cmdline.replace("\\", "/").lower()
        if any(a in path for a in GPU_ALLOWED) or any(j in norm for j in OWN_JOBS):
            continue
        busy.append(path or f"pid {pid}")
    return ", ".join(busy) or None


def wait_gpu(max_min=30) -> bool:
    for i in range(max_min + 1):
        b = gpu_busy()
        if not b:
            return True
        if i == 0:
            log(f"  GPU busy ({b}): waiting up to {max_min} min (Enludus image generation?)")
        time.sleep(60)
    log("  GPU still busy: GPU step postponed to the next run")
    return False


def aivis_up() -> bool:
    import urllib.request
    for i in range(40):
        try:
            urllib.request.urlopen("http://127.0.0.1:10101/version", timeout=3)
            return True
        except Exception:
            if i == 0:
                subprocess.run(["powershell", "-NoProfile", "-Command", "Start-ScheduledTask -TaskName 'AivisSpeech Engine'"], capture_output=True)
            time.sleep(5)
    return False


def manifest(ep):
    p = ep["dir"] / "narration" / "myvoice" / "manifest.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None


def narration_score(ep):
    m = manifest(ep)
    if not m or not m.get("scenes"):
        return None
    scenes = re.findall(r"^(\d\d)\s*[｜|]", (ep["dir"] / "ナレーション台本_編集用.txt").read_text(encoding="utf-8-sig"), re.M)
    got = {n: s.get("check", {}).get("match") for n, s in m["scenes"].items()}
    missing = [n for n in scenes if n not in got or got[n] is None]
    vals = [got[n] for n in scenes if n in got and got[n] is not None]
    return {"mean": round(sum(vals) / len(vals), 3) if vals else 0, "low": sorted(n for n in scenes if n in got and (got[n] or 0) < 0.85),
            "missing": missing, "n": len(scenes)}


# ------------------------------------------------------------------ steps
def step_script(ep, st, dry):
    """読み注意 -> dictionary, narration, Whisper check."""
    sc = narration_score(ep)
    if sc and not sc["missing"] and sc["mean"] >= 0.95 and not sc["low"]:
        advance(st, "narration", f"narration already there: mean {sc['mean']}"); return
    if dry:
        log("  would: dictionary + make_narration --check --takes 3"); return
    if not aivis_up():
        block(st, "AivisSpeech Engine が起動しない"); return
    yomi = ep["dir"] / "読み注意.txt"
    if yomi.exists():
        words = []
        for line in yomi.read_text(encoding="utf-8-sig").splitlines():
            m = re.match(r"^\s*([^:：]+?)\s*[:：]\s*(.+?)\s*$", line)
            if m and m.group(1) != m.group(2):
                kata = "".join(chr(ord(c) + 0x60) if "ぁ" <= c <= "ゖ" else c for c in m.group(2))
                words.append([m.group(1), kata, "PROPER_NOUN" if re.search(r"[ァ-ヴ]", m.group(1)) else "COMMON_NOUN"])
        if words:
            log(f"  dictionary: {len(words)} words from 読み注意.txt")
            run([VC / "dictionary.py", "add", json.dumps(words, ensure_ascii=False)])
            run([VC / "dictionary.py", "export"])
    if not wait_gpu():
        return
    r = run([VC / "make_narration.py", ep["code"], "--check", "--takes", "3"], timeout=4 * 3600)
    if r.returncode:
        block(st, f"ナレーション作成でエラー: {r.out[-300:]}"); return
    for attempt in range(2):
        sc = narration_score(ep)
        if not sc["low"]:
            break
        log(f"  re-making scenes {sc['low']} (attempt {attempt + 1})")
        run([VC / "make_narration.py", ep["code"], "--scenes", ",".join(sc["low"]), "--check", "--takes", "6"], timeout=3 * 3600)
    sc = narration_score(ep)
    st["checks"] = {**st.get("checks", {}), "narration": sc}
    if sc["missing"]:
        block(st, f"ナレーションが無いシーン: {sc['missing']}")
    elif sc["low"]:
        block(st, f"Whisper の一致が 0.85 未満のシーンが残った: {sc['low']}（数回作り直し済み。読み・台本を確認）")
    elif sc["mean"] < 0.95:
        block(st, f"Whisper の一致の平均が {sc['mean']}（0.95 未満）")
    else:
        advance(st, "narration", f"mean {sc['mean']}")


def asset_path(ep, rel: str) -> Path:
    rel = rel.replace("\\", "/")
    if is_common(rel):    # "000_共通素材/assets/x.png" or "../../000_共通素材/assets/x.png"
        return DRIVE / rel[rel.index("000_共通素材/"):]
    return ep["dir"] / rel


def is_common(rel: str) -> bool:
    return "000_共通素材/" in rel.replace("\\", "/")


def plan_assets(ep) -> list[str]:
    try:
        plan = json.loads((ep["dir"] / "scene_plan.json").read_text(encoding="utf-8-sig"))
    except Exception:
        return []
    out = []
    for s in plan.get("scenes", []):
        v = s.get("visual") or {}
        for f in [v.get("background")] + [o.get("file") if isinstance(o, dict) else o for o in v.get("overlays") or []]:
            if f and f not in out:
                out.append(f)
    return out


_dhash_cache: dict = {}


def dhash(path: Path) -> int:
    """64-bit difference hash: the same picture re-saved or resized gives (almost) the same value."""
    key = (str(path), path.stat().st_mtime)
    if key not in _dhash_cache:
        from PIL import Image
        im = Image.open(path).convert("L").resize((9, 8))
        px = list(im.getdata())
        _dhash_cache[key] = sum(1 << i for i in range(64) if px[(i // 8) * 9 + i % 8] > px[(i // 8) * 9 + i % 8 + 1])
    return _dhash_cache[key]


def reused_from_other_episodes(ep) -> list[str]:
    """Backgrounds / overlays this episode's scene_plan uses that are the same picture as one another episode's
    scene_plan uses. Only pictures in use count (old files left in assets/ do not); 000_共通素材/assets is shared."""
    mine = [asset_path(ep, f) for f in plan_assets(ep) if not is_common(f)]
    mine = [p for p in mine if p.exists() and p.suffix.lower() in (".png", ".jpg", ".jpeg")]
    if not mine:
        return []
    # a copy of a common background (000_共通素材/assets/: quiz / table / rune pages) is meant to be shared
    common_dir = COMMON / "assets"
    common = {dhash(p) for p in common_dir.iterdir() if p.suffix.lower() in (".png", ".jpg", ".jpeg")} if common_dir.exists() else set()
    mine = [p for p in mine if not any(bin(dhash(p) ^ c).count("1") <= 4 for c in common)]
    others = []
    for e in episodes():
        if e["dir"] != ep["dir"]:
            others += [q for q in (asset_path(e, f) for f in plan_assets(e) if not is_common(f))
                       if q.exists() and q.suffix.lower() in (".png", ".jpg", ".jpeg")]
    hits = []
    for p in mine:
        h = dhash(p)
        for o in others:
            if bin(h ^ dhash(o)).count("1") <= 4:
                hits.append(f"{p.name} = {o.parent.parent.name[:3]}/{o.name}"); break
    return hits


AB_FILES = ("サムネイル_B.jpg", "サムネイル_C.jpg", "タイトル案.txt")


def ab_file(f) -> bool:
    """A/B test material for Studio's "Test & compare" (set by hand; never uploaded, never part of the picture)"""
    return f.name in AB_FILES or f.name.startswith("サムネイル_") or f.name.startswith("タイトル案")


def ab_info(ep, st=None) -> str:
    """what the episode folder has for the title / thumbnail A/B test (進行表 column); status "ab_test_set": "<date>"
    once the test is registered in Studio"""
    have = [n for n, f in (("サムネイルB", "サムネイル_B.jpg"), ("サムネイルC", "サムネイル_C.jpg"), ("タイトル案", "タイトル案.txt"))
            if (ep["dir"] / f).exists()]
    done = (st or {}).get("ab_test_set")
    if done:
        return f"テスト設定済み（{done}）"
    return "あり" if len(have) == 3 else "・".join(have) + ("のみ" if have else "")


def inputs_mtime(ep) -> float:
    """Newest change of what the picture is built from (scene_plan.json + assets/)."""
    d = ep["dir"]
    files = [d / "scene_plan.json"] + ([f for f in (d / "assets").rglob("*") if "旧版" not in f.parts and not ab_file(f)]
                                        if (d / "assets").exists() else [])
    files += [asset_path(ep, f) for f in plan_assets(ep) if is_common(f)]
    return max((f.stat().st_mtime for f in files if f.exists() and f.is_file()), default=0.0)


def settling(ep) -> bool:
    return time.time() - inputs_mtime(ep) < SETTLE_MIN * 60


def plan_problems(ep) -> list[str]:
    d = ep["dir"]
    p = d / "scene_plan.json"
    if not p.exists():
        return ["scene_plan.json がまだない"]
    try:
        plan = json.loads(p.read_text(encoding="utf-8-sig"))
    except Exception as e:
        return [f"scene_plan.json が読めない: {e}"]
    probs = []
    m = manifest(ep) or {"scenes": {}}
    sc = [s.get("scene") for s in plan.get("scenes", [])]
    if sc != sorted(m["scenes"]):
        probs.append(f"scene_plan のシーン番号がナレーションと一致しない（plan {len(sc)} / narration {len(m['scenes'])}）")
    for s in plan.get("scenes", []):
        v = s.get("visual") or {}
        for f in [v.get("background")] + [o.get("file") if isinstance(o, dict) else o for o in v.get("overlays") or []]:
            if f and not asset_path(ep, f).exists():
                probs.append(f"素材がない: {f}")
    import glyphs
    sp = ep["dir"] / "shorts" / "plan.json"
    try:
        miss = glyphs.plan_missing(plan, json.loads(sp.read_text(encoding="utf-8")) if sp.exists() else None)
    except Exception:
        miss = {}
    if miss:   # a character no font has would be drawn as a box: stop the build
        probs.append("表示できない文字（どのフォントにもない）: " + "；".join(f"{k} → {'、'.join(v)}" for k, v in miss.items()))
    if not probs:
        same = reused_from_other_episodes(ep)
        if same:
            probs.append("別の回と同じ背景画像: " + ", ".join(same[:4]))
    # scenes with no beats do not stop the episode: auto_beats.py writes them from the script (step_assets)
    return probs


def step_narration(ep, st, dry):
    probs = plan_problems(ep)
    if not probs:
        advance(st, "assets", "scene_plan.json + assets complete")
    elif probs == ["scene_plan.json がまだない"]:
        st["waiting"] = "ChatGPT の scene_plan.json と assets 待ち"
    else:
        block(st, "; ".join(probs[:5]))


def step_assets(ep, st, dry):
    if settling(ep):
        st["waiting"] = f"scene_plan.json / assets が更新中（{SETTLE_MIN}分変化がなければ組み立て）"; return
    probs = plan_problems(ep)
    if probs:
        block(st, "組み立て中止: " + "; ".join(probs[:5])); return
    built_from = inputs_mtime(ep)
    if dry:
        log("  would: render_episode.py"); return
    if not aivis_up() or not wait_gpu():
        return
    # beats: missing scenes written from the script, more added until nothing waits more than 4 s (only additions)
    ra = run([HERE / "auto_beats.py", ep["dir"], "--write"], timeout=3600)
    ab_p = ep["dir"] / "mix" / "auto_beats_report.json"
    ab = json.loads(ab_p.read_text(encoding="utf-8")) if ab_p.exists() else {}
    st["checks"] = {**st.get("checks", {}), "auto_beats": {"started_scenes": ab.get("started_scenes"), "added": len(ab.get("added") or []),
                                                          "left": (ab.get("left") or [])[:6], "exit": ra.returncode}}
    built_from = inputs_mtime(ep)          # the plan auto_beats wrote is what this build is made from
    r = run([HERE / "render_episode.py", ep["dir"]], timeout=6 * 3600)
    rep_p = ep["dir"] / "mix" / "render_report.json"
    rep = json.loads(rep_p.read_text(encoding="utf-8")) if rep_p.exists() else {}
    st["checks"] = {**st.get("checks", {}), "render": {k: rep.get(k) for k in ("ok", "problems", "total_sec")} |
                    {"levels": (rep.get("mix") or {}).get("levels"), "answer_frames": rep.get("answer_frames"),
                     "quiz_gaps": ((rep.get("mix") or {}).get("checks") or {}).get("quiz_gaps")}}
    st["render_inputs_mtime"] = built_from
    if r.returncode or not rep.get("ok"):
        block(st, "本編のチェック不合格: " + ("; ".join(rep.get("problems") or []) or r.out[-400:])); return
    # the picture in the edit style of 2026-12-02 (beats on the narration's words; nothing new for > 4 s stops it)
    r2 = run([HERE / "render_v2.py", ep["dir"], "--replace"], timeout=6 * 3600)
    v2_p = ep["dir"] / "mix" / "v2_report.json"
    v2 = json.loads(v2_p.read_text(encoding="utf-8")) if v2_p.exists() else {}
    longest = v2.get("longest_still") or {}
    st["checks"]["picture"] = {"ok": v2.get("ok"), "over_4s": v2.get("over_4s"), "warnings": (v2.get("warnings") or [])[:10],
                               "longest_still_sec": max((x["sec"] for x in longest.values()), default=None)}
    if r2.returncode or not v2.get("ok"):
        why = []
        if v2.get("over_4s"):
            why.append("4秒を超えて新しいものが出ない場面: " + "、".join(v2["over_4s"]))
        if v2.get("warnings"):
            why.append("beats の問題: " + "；".join(v2["warnings"][:6]))
        bad = [c["answer_scene"] for c in v2.get("answer_checks") or [] if not c.get("ok")]
        if bad:
            why.append(f"クイズの答えが早く出る: {bad}")
        block(st, "画面のチェック不合格: " + ("; ".join(why) or r2.out[-400:])); return
    advance(st, "rendered", f"{rep['total_sec']:.0f}s")


def step_rendered(ep, st, dry):
    plan = json.loads((ep["dir"] / "scene_plan.json").read_text(encoding="utf-8-sig"))
    shorts = plan.get("shorts") or []
    if len(shorts) != 4:
        block(st, f"scene_plan.json の shorts が {len(shorts)} 本（4本必要）。ChatGPT に shorts の指定を依頼"); return
    if dry:
        log("  would: shorts plan + make_shorts.py"); return
    r = run([HERE / "render_episode.py", ep["dir"], "--shorts-plan"])
    if r.returncode:
        block(st, f"ショートの計画を作れない: {r.out[-300:]}"); return
    r = run([HERE / "make_shorts.py", ep["dir"]], timeout=3 * 3600)
    res = [json.loads(l) for l in r.out.splitlines() if l.strip().startswith("{\"id\"")]
    probs = []
    if r.returncode or len(res) != 4:
        probs.append(f"ショートの書き出しエラー: {r.out[-300:]}")
    for x in res:
        if not 20 <= x["duration_sec"] <= 40:
            probs.append(f"{x['id']} の長さ {x['duration_sec']}s（20〜40秒）")
        if abs(x["lufs"] + 14) > 0.5 or x["true_peak_db"] > -1:
            probs.append(f"{x['id']} の音量 {x['lufs']} LUFS / {x['true_peak_db']} dBTP")
        bb = x.get("text_bbox")
        if bb and (bb[2] > 930 or bb[3] > 1570):
            probs.append(f"{x['id']} の文字がボタンの位置にかかる（{bb}）")
    st["checks"] = {**st.get("checks", {}), "shorts": res}
    # what make_post.py needs for the upload
    d = ep["dir"]
    if not (d / "概要欄.txt").exists():
        probs.append("概要欄.txt がない（ChatGPT に依頼）")
    if not (d / "タイトル.txt").exists():
        probs.append("タイトル.txt がない（ChatGPT に依頼）")
    if not (d / "サムネイル.jpg").exists():
        st["waiting"] = "サムネイル.jpg がまだない（置けば予約済みの動画に自動で反映）"
    if probs:
        block(st, "ショートのチェック不合格: " + "; ".join(probs))
    else:
        advance(st, "ready", "4 shorts ok")


def publish(eps, statuses, cfg, dry):
    """auto_publish: schedule ready episodes (publish order) until 7 days ahead."""
    sched_p = REPO / "publish" / "scheduled-iceland.json"
    sched = json.loads(sched_p.read_text()) if sched_p.exists() else {}
    def last_main():
        mains = [dt.datetime.fromisoformat(v) for k, v in sched.items() if not re.search(r"_S\d+$", k)]
        return max(mains).date() if mains else None
    horizon = dt.datetime.now(JST).date() + dt.timedelta(days=DAYS_AHEAD)
    todo = [e for e in eps if statuses[e["code"]]["stage"] == "ready" and not statuses[e["code"]].get("blocked")
            and not statuses[e["code"]].get("hold")]
    todo.sort(key=lambda e: not statuses[e["code"]].get("publish_first"))     # stable: publish order otherwise
    first = any(statuses[e["code"]].get("publish_first") for e in todo)
    if not todo or (last_main() and last_main() >= horizon and not first):
        log(f"publish: nothing to do (ready {len(todo)}, scheduled until {last_main()}, horizon {horizon})"); return
    if dry:
        log(f"publish: would schedule {[e['code'] for e in todo]} up to {horizon}"); return
    who = run([REPO / "common" / "upload.py", "--whoami", "--channel", "iceland"], py=PY_REPO)
    if CHANNEL_ID not in who.out:
        log(f"publish STOP: the iceland token does not post to {CHANNEL_ID}"); return
    uploads = REPO / "output" / "uploads.jsonl"
    def upload_id(name):
        for line in reversed(uploads.read_text(encoding="utf-8").splitlines() if uploads.exists() else []):
            e = json.loads(line)
            if e.get("channel") == "iceland" and e.get("video") == name and e.get("id"):
                return e
        return None
    for ep in todo:
        st = statuses[ep["code"]]
        if last_main() and last_main() >= horizon and not st.get("publish_first"):
            break
        name = f"{ep['num']}_{ep['code']}"
        log(f"publish {name}")
        thumb = ep["dir"] / "サムネイル.jpg"
        thumb_sha = file_sha(thumb) if thumb.exists() else None
        r = run([HERE / "make_post.py", ep["dir"]], py=PY_REPO)
        if r.returncode:
            block(st, f"make_post.py: {r.out[-300:]}"); save_status(ep, st, dry); continue
        run([REPO / "publish" / "schedule.py", "--channel", "iceland"], py=PY_REPO)
        r = run([REPO / "publish" / "upload_queue.py", "--channel", "iceland"], py=PY_REPO, timeout=3 * 3600)
        e = upload_id(f"{name}.mp4")
        if r.returncode or not e:
            block(st, f"本編のアップロード失敗: {r.out[-300:]}"); save_status(ep, st, dry); continue
        long_url = f"https://youtu.be/{e['id']}"
        # a newer file is pushed by sync_thumbnail on the next run; "(none)": uploaded without one, push when it comes
        st["thumbnail_sha"] = thumb_sha or "(none)"
        main_at = dt.datetime.fromisoformat(e["publishAt"].replace("Z", "+00:00")).astimezone(JST)
        sched = json.loads(sched_p.read_text())
        # shorts: long URL into their json, queue, schedule the day after the episode, upload, record
        import hashtags
        sp_shorts = {s.get("id"): s for s in (json.loads((ep["dir"] / "scene_plan.json").read_text(encoding="utf-8-sig")).get("shorts") or [])}
        for f in sorted((ep["dir"] / "shorts").glob(f"{ep['code']}_S*.json")):
            m = json.loads(f.read_text(encoding="utf-8"))
            m["long_video_url"] = long_url
            if (m.get("youtube") or {}).get("title"):   # Shorts made before titles got hashtags get them now
                sh = sp_shorts.get(m["id"].rsplit("_", 1)[-1], {})
                m["youtube"]["title"] = hashtags.with_hashtags(m["youtube"]["title"], hashtags.folder_title(ep["dir"].name), sh)
            for k in ("youtube", "instagram", "tiktok", "x"):
                for kk, vv in (m.get(k) or {}).items():
                    if isinstance(vv, str):
                        m[k][kk] = vv.replace("{LONG_URL}", long_url)
            f.write_text(json.dumps(m, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        run([HERE / "queue_shorts.py", ep["dir"]], py=PY_REPO)
        run([REPO / "publish" / "schedule.py", "--channel", "iceland", "--start", (main_at.date() + dt.timedelta(days=1)).isoformat()], py=PY_REPO)
        r = run([REPO / "publish" / "upload_queue.py", "--channel", "iceland"], py=PY_REPO, timeout=3 * 3600)
        run([HERE / "queue_shorts.py", ep["dir"], "--record"], py=PY_REPO)
        sched = json.loads(sched_p.read_text())
        st["youtube"] = {"url": long_url, "publish_at": main_at.isoformat(),
                         "shorts": {k: v for k, v in sched.items() if k.startswith(name + "_S")}}
        if r.returncode:
            block(st, f"ショートのアップロード失敗: {r.out[-300:]}")
        else:
            advance(st, "scheduled", f"{main_at:%m/%d %H:%M}")
        save_status(ep, st, dry)
    # records into git (json only) -- the shared repo: only iceland files are added
    subprocess.run(["git", "add", "publish/scheduled-iceland.json", "publish/done/iceland/*.json"], cwd=str(REPO), capture_output=True)
    if subprocess.run(["git", "diff", "--cached", "--quiet"], cwd=str(REPO)).returncode:
        subprocess.run(["git", "commit", "-q", "-m", f"iceland: scheduled uploads {dt.date.today()} (daily_run)\n\nCo-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"], cwd=str(REPO))
        subprocess.run(["git", "push", "-q", "origin", "main"], cwd=str(REPO))


# ------------------------------------------------------------------ thumbnails of scheduled episodes
def file_sha(p: Path) -> str:
    import hashlib
    return hashlib.sha256(p.read_bytes()).hexdigest()


def video_id(ep, st) -> str | None:
    url = (st.get("youtube") or {}).get("url") or ""
    if url:
        return url.rsplit("/", 1)[-1]
    up = REPO / "output" / "uploads.jsonl"
    for line in reversed(up.read_text(encoding="utf-8").splitlines() if up.exists() else []):
        e = json.loads(line)
        if e.get("channel") == "iceland" and e.get("video") == f"{ep['num']}_{ep['code']}.mp4" and e.get("id"):
            return e["id"]
    return None


_dest_ok = None


def sync_thumbnail(ep, st, dry):
    """サムネイル.jpg changed after the upload -> replace the YouTube thumbnail only (thumbnails.set)."""
    global _dest_ok
    f = ep["dir"] / "サムネイル.jpg"
    if not f.exists():
        return
    sha = file_sha(f)
    if not st.get("thumbnail_sha"):          # first time: what is on YouTube is the file as it was uploaded
        st["thumbnail_sha"] = sha; return
    if sha == st["thumbnail_sha"]:
        return
    if time.time() - f.stat().st_mtime < 10 * 60:
        st["waiting"] = "サムネイル.jpg が更新された（10分変化がなければ YouTube のサムネイルを差し替え）"; return
    from PIL import Image
    im = Image.open(f)
    if im.size != (1280, 720) or f.stat().st_size > 2 * 1024 * 1024:
        st["waiting"] = (f"新しいサムネイル.jpg が仕様外（{im.size[0]}x{im.size[1]}、{f.stat().st_size // 1024}KB。1280x720・2MB以下）。YouTube は前のまま"); return
    vid = video_id(ep, st)
    if not vid:
        st["waiting"] = "サムネイルの差し替え先の動画IDが分からない"; return
    if dry:
        log(f"  would replace the thumbnail of {vid}"); return
    if _dest_ok is None:
        who = run([REPO / "common" / "upload.py", "--whoami", "--channel", "iceland"], py=PY_REPO)
        _dest_ok = CHANNEL_ID in who.out
    if not _dest_ok:
        log("  thumbnail STOP: the iceland token does not post to the expected channel"); return
    r = run([REPO / "common" / "upload.py", "--attach", vid, "--channel", "iceland", "--thumbnail", f], py=PY_REPO)
    if r.returncode == 0 and "thumbnail:" in r.out and "WARNING" not in r.out:
        st["thumbnail_sha"] = sha
        st.setdefault("thumbnail_history", []).append({"at": dt.datetime.now(JST).isoformat(timespec="seconds"), "video": vid, "sha": sha[:12]})
        log(f"  thumbnail of {vid} replaced with the new サムネイル.jpg")
    else:
        st["waiting"] = f"サムネイルの差し替えに失敗（次の実行で再試行）: {r.out[-200:]}"


def short_metas(ep):
    d = ep["dir"] / "shorts"
    return [json.loads(f.read_text(encoding="utf-8")) for f in sorted(d.glob(f"{ep['code']}_S*.json"))] if d.exists() else []


def sync_short_links(ep, st, dry):
    """Uploaded shorts whose description does not start with "▶ 本編はこちら：<episode URL>" -> short_links.py (description only)."""
    from short_links import HEAD
    long_url = (st.get("youtube") or {}).get("url") or next(
        (m["long_video_url"] for m in short_metas(ep) if str(m.get("long_video_url", "")).startswith("http")), None)
    if not long_url:
        return
    todo = [m["id"] for m in short_metas(ep) if m.get("youtube_url")
            and not (m.get("youtube") or {}).get("description", "").startswith(HEAD + long_url)]
    if not todo:
        return
    if dry:
        log(f"  would add the episode link to {todo}"); return
    for m in short_metas(ep):   # shorts uploaded before the episode URL was known
        if m.get("youtube_url") and m.get("long_video_url") != long_url:
            m["long_video_url"] = long_url
            (ep["dir"] / "shorts" / f"{m['id']}.json").write_text(json.dumps(m, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    r = run([HERE / "short_links.py", "--channel", "iceland", "--expect", CHANNEL_ID, ep["dir"]], py=PY_REPO)
    log(f"  short descriptions {todo}: {'updated' if r.returncode == 0 else 'FAILED ' + r.out[-200:]}")


ZERO_VIEW_HOURS = 12


def zero_view_shorts(eps):
    """Public Shorts with 0 views ZERO_VIEW_HOURS after their publish time (published within the last 7 days).
    Only listed in 進行表 "要対応": whether to re-upload is decided by hand (iceland/reupload_short.py, with a new
    hook or title - never the same content again)."""
    from short_links import short_id
    now = dt.datetime.now(JST)
    cand = []
    for e in eps:
        for m in short_metas(e):
            if not (m.get("youtube_url") and m.get("publish_at")):
                continue
            t = dt.datetime.fromisoformat(m["publish_at"])
            if now - dt.timedelta(days=7) <= t <= now - dt.timedelta(hours=ZERO_VIEW_HOURS):
                cand.append({"short": m["id"], "url": m["youtube_url"], "id": short_id(m["youtube_url"]), "publish_at": m["publish_at"]})
    if not cand:
        return []
    r = run([HERE / "video_stats.py", *[c["id"] for c in cand]], py=PY_REPO)
    try:
        line = next(l for l in reversed(r.out.splitlines()) if '{"' in l)     # the log lines carry a time prefix
        stats = json.loads(line[line.index("{"):])
    except Exception:
        log(f"  view counts not read: {r.out[-200:]}"); return []
    return [c for c in cand if stats.get(c["id"], {}).get("privacy") == "public" and stats[c["id"]]["views"] == 0]


def related_pending(eps, statuses):
    """Shorts whose related video must be set by hand in Studio (the API cannot), minus those listed as done."""
    from short_links import short_id
    done_f = STATUS_DIR / "関連動画_設定済み.txt"
    done = {short_id(l.strip()) for l in done_f.read_text(encoding="utf-8").splitlines() if l.strip() and not l.startswith("#")}         if done_f.exists() else set()
    out = []
    for e in eps:
        st_url = (statuses[e["code"]].get("youtube") or {}).get("url")
        for m in short_metas(e):
            long_url = st_url or (m.get("long_video_url") if str(m.get("long_video_url", "")).startswith("http") else None)
            if m.get("youtube_url") and long_url and short_id(m["youtube_url"]) not in done:
                out.append({"code": e["code"], "short": m["id"], "short_url": m["youtube_url"], "long_url": long_url,
                            "publish_at": m.get("publish_at")})
    return out


# ------------------------------------------------------------------ progress table
THUMB_MISSING = "サムネイル.jpg がまだない"


def stale_waiting(ep, st):
    """a "waiting" note that no longer holds: the サムネイル.jpg note was written when the episode reached ready and
    nothing re-checked it after the file came (ready episodes have no step of their own)"""
    w = st.get("waiting")
    if w and w.startswith(THUMB_MISSING) and (ep["dir"] / "サムネイル.jpg").exists():
        st.pop("waiting", None)
        return True
    return False


def write_report(eps, statuses, cfg, dry):
    sched_p = REPO / "publish" / "scheduled-iceland.json"
    sched = json.loads(sched_p.read_text()) if sched_p.exists() else {}
    mains = sorted(v for k, v in sched.items() if not re.search(r"_S\d+$", k))
    rows = []
    for e in eps:
        st = statuses[e["code"]]
        stale_waiting(e, st)
        rows.append({"code": e["code"], "num": e["num"], "group": e["group"], "folder": e["dir"].name, "stage": st["stage"],
                     "blocked": (st.get("blocked") or {}).get("reason"),
                     "waiting": " / ".join(x for x in (f"保留（予約しない）：{st['hold']}" if st.get("hold") else "", st.get("waiting") or "") if x) or None,
                     "publish_at": sched.get(f"{e['num']}_{e['code']}"), "url": (st.get("youtube") or {}).get("url"),
                     "updated": st.get("updated"), "ab_test": ab_info(e, st)})
    data = {"updated": dt.datetime.now(JST).isoformat(timespec="seconds"), "auto_publish": bool(cfg.get("auto_publish")),
            "last_scheduled_episode": mains[-1] if mains else None, "days_ahead_target": DAYS_AHEAD,
            "ready_not_scheduled": [r["code"] for r in rows if r["stage"] == "ready" and not r["blocked"] and not statuses[r["code"]].get("hold")],
            "blocked": [{"code": r["code"], "reason": r["blocked"]} for r in rows if r["blocked"]], "episodes": rows}
    def played(code):
        """views / average view percentage of the published episode (status/analytics/episodes/<code>.json)."""
        f = STATUS_DIR / "analytics" / "episodes" / f"{code}.json"
        if not f.exists():
            return ""
        ev = (json.loads(f.read_text(encoding="utf-8")).get("episode_video") or {})
        sp = ev.get("since_publish") or {}
        if not sp:
            return "集計待ち"
        avp = sp.get("averageViewPercentage")
        return f"{int(sp.get('views', 0))}回／{'' if avp is None else f'{float(avp):.1f}%'}{'（暫定）' if ev.get('provisional') else ''}"
    md = [f"# 進行表（アイスランドのふしぎ帖）", "", f"更新：{data['updated']}　自動予約：{'オン' if data['auto_publish'] else 'オフ（公開開始の合図待ち）'}",
          f"予約済みの最後の本編：{data['last_scheduled_episode'] or 'なし'}（目標：{DAYS_AHEAD}日先まで）", "",
          "| 回 | 段階 | 止まっている理由 / 待ち | 公開予定 | A/B 案 | 再生数／平均視聴率 |", "|---|---|---|---|---|---|"]
    for r in rows:
        pub = r["publish_at"] and r["publish_at"] <= dt.datetime.now(JST).isoformat()
        md.append(f"| {r['code']} | {r['stage']} | {r['blocked'] or r['waiting'] or ''} | {r['publish_at'] or ''} | {r['ab_test']} | {played(r['code']) if pub else ''} |")
    data["related_video_todo"] = rel = related_pending(eps, statuses)
    md += ["", "## Studio で関連動画を手動設定してほしいショート",
           "（API では設定できないため。設定したら、ショートの URL を 000_共通素材/status/関連動画_設定済み.txt に1行ずつ書くと、ここから消えます）", ""]
    md += (["| ショート | ショートの URL | 関連動画に設定する本編 | 公開予定 |", "|---|---|---|---|"]
           + [f"| {x['short']} | {x['short_url']} | {x['long_url']} | {x['publish_at'] or ''} |" for x in rel]) if rel else ["なし"]
    data["zero_view_shorts"] = zero = zero_view_shorts(eps)
    if data["blocked"] or zero:
        md += ["", "## 要対応"]
    if data["blocked"]:
        md += ["", "### 止まっている回"] + [f"- {b['code']}: {b['reason']}" for b in data["blocked"]]
    if zero:
        md += ["", f"### 公開から{ZERO_VIEW_HOURS}時間たっても再生0回のショート（上げ直すかは本人が決める。上げ直すときは見出しかタイトルを変える）"]
        md += [f"- {z['short']}：{z['url']}（公開 {z['publish_at'][:16].replace('T', ' ')}）" for z in zero]
    if dry:
        log("report (dry run):\n" + "\n".join(md)); return
    STATUS_DIR.mkdir(parents=True, exist_ok=True)
    (STATUS_DIR / "進行表.json").write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    (STATUS_DIR / "進行表.md").write_text("\n".join(md) + "\n", encoding="utf-8")


# ------------------------------------------------------------------ main
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--only", default="")
    ap.add_argument("--report", action="store_true")
    ap.add_argument("--retry", action="store_true", help="11:00 task: run only if today's run did not finish")
    a = ap.parse_args()
    ok_mark = HOME / "voice-clone" / "daily_run.ok"
    today = dt.datetime.now(JST).date().isoformat()
    if a.retry and ok_mark.exists() and ok_mark.read_text().strip() == today:
        print("today's run finished normally: no retry needed"); return 0
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    stamp = dt.datetime.now(JST).strftime("%Y%m%d_%H%M")
    if LOCK.exists() and time.time() - LOCK.stat().st_mtime < 8 * 3600 and not a.dry_run:
        print("another daily_run is running (lock)"); return 0
    if not a.dry_run:
        LOCK.write_text(str(os.getpid()))
    code = 0
    try:
        cfg = json.loads((REPO / "config" / "channels" / "iceland.json").read_text(encoding="utf-8"))
        eps = episodes()
        statuses = {e["code"]: load_status(e) for e in eps}
        log(f"daily_run start{' (dry run)' if a.dry_run else ''}: {len(eps)} episodes, auto_publish={cfg.get('auto_publish')}")
        steps = {"script": step_script, "narration": step_narration, "assets": step_assets, "rendered": step_rendered}
        heavy = {"script", "assets", "rendered"}
        t_start = time.time()
        if not a.report:
            for e in eps:
                st = statuses[e["code"]]
                if a.only and e["code"] != a.only:
                    continue
                if stale_waiting(e, st):
                    log(f"{e['code']}: サムネイル.jpg is there now (the waiting note is cleared)")
                    save_status(e, st, a.dry_run)
                if st["stage"] == "waiting_script" and (e["dir"] / "ナレーション台本_編集用.txt").exists():
                    advance(st, "script")
                if st["stage"] in ("rendered", "ready") and inputs_mtime(e) > st.get("render_inputs_mtime", 0) + 1:
                    if settling(e):
                        st["waiting"] = f"組み立て後に scene_plan.json / assets が更新された（{SETTLE_MIN}分変化がなければ組み立て直し）"
                        save_status(e, st, a.dry_run); continue
                    log(f"{e['code']}: scene_plan.json / assets changed after the build -> rebuild")
                    advance(st, "assets", "scene_plan.json / assets updated after rendering: rebuild (picture + shorts)")
                if st["stage"] == "scheduled":
                    st.pop("waiting", None); st.pop("blocked", None)
                    if inputs_mtime(e) > st.get("render_inputs_mtime", 9e18) + 1:
                        st["waiting"] = "予約済みの後に scene_plan.json / assets が更新された（自動では上げ直さない。確認が必要）"
                    try:
                        sync_short_links(e, st, a.dry_run)
                    except Exception as ex:
                        log(f"{e['code']}: short link check failed: {ex}")
                    try:
                        sync_thumbnail(e, st, a.dry_run)
                    except Exception as ex:
                        log(f"{e['code']}: thumbnail check failed: {ex}")
                    save_status(e, st, a.dry_run)
                    continue
                if st.get("blocked") and not inputs_newer_than_block(e, st):
                    log(f"{e['code']}: blocked ({st['blocked']['reason'][:80]}) - skipped"); continue
                fn = steps.get(st["stage"])
                if not fn:
                    continue
                if st["stage"] in heavy and time.time() - t_start > HEAVY_BUDGET_H * 3600:
                    log(f"{e['code']}: {st['stage']} - time budget used, next run"); continue
                log(f"{e['code']}: {st['stage']}")
                st.pop("waiting", None)
                try:
                    fn(e, st, a.dry_run)
                except Exception as ex:
                    block(st, f"例外: {ex}")
                    log(traceback.format_exc())
                save_status(e, st, a.dry_run)
            if cfg.get("auto_publish"):
                publish(eps, statuses, cfg, a.dry_run)
            else:
                log("auto_publish is false: ready episodes wait for 公開開始")
        if not a.dry_run:   # a long run must not write the state it read hours ago: re-read every status.json now
            statuses = {e["code"]: load_status(e) for e in eps}
        write_report(eps, statuses, cfg, a.dry_run)
        if not a.dry_run and not a.report:
            ok_mark.write_text(today)
    except Exception:
        log(traceback.format_exc())
        code = 1
    finally:
        if not a.dry_run:
            LOCK.unlink(missing_ok=True)
            p = LOG_DIR / f"daily_{stamp}.log"
            p.write_text("\n".join(_log_lines) + "\n", encoding="utf-8")
            try:
                (STATUS_DIR / "log").mkdir(parents=True, exist_ok=True)
                shutil.copy2(p, STATUS_DIR / "log" / p.name)
            except Exception as ex:
                print("could not copy the log to Drive:", ex)
    return code


if __name__ == "__main__":
    sys.exit(main())
