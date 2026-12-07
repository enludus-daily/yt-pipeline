"""Beats written by the PC from the script, and the 4-second rule made to hold (daily_run, before render_v2 --replace).

usage (Style-Bert-VITS2 venv python; needs narration/myvoice):
  python iceland/auto_beats.py "<episode folder>" [--write] [--limit 3.8]

1) a scene with no beats (not intro / outro) gets a start: its visual title (head) on its first words, the visual
   runes / table if it has them;
2) then, until no scene has more than LIMIT s with nothing new (at most 15 rounds):
   - a gap while the narration runs: the clause said in the middle of the gap is shown (text, "note"), on its words;
     a page with 5 items gets a new page first; a grid page gets an underline on its last item instead;
   - a gap after the narration (the pause before the next scene): an underline on the last item of the page;
   - a beat whose words are not found loses "at" (it comes 0.8 s after the one before); a page that does not fit is
     split with a clear; a mark whose target is not on its page is dropped.
Beats already written stay as they are (only things are added). With --write: scene_plan.json is rewritten (the
first time, scene_plan_before_auto_beats.json keeps the version before) and mix/auto_beats_report.json says what was
added. Exit 0 = no gap over 4 s and no warning left, 3 = something is left (render_v2 --replace will stop on it)."""
from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import render_episode as R  # noqa: E402
import render_v2 as V  # noqa: E402
import beats as BT  # noqa: E402

CONTENT = ("text", "runes", "table", "circle")
PUNCT = "。、！？!?「」『』（）()…・"


def clause_at(text: str, i: int) -> tuple[int, str]:
    """-> (start index, shown text) of the clause around index i of the narration."""
    a = max([text.rfind(p, 0, i + 1) for p in "。、！？"] + [-1]) + 1
    while a < len(text) and text[a] in PUNCT + " 　":
        a += 1
    b = min([j for j in (text.find(p, a) for p in "。、！？") if j >= 0] + [len(text)])
    s = text[a:b].strip()
    if len(s) > 26:                                    # long: up to the next natural break
        cut = max(s.rfind(x, 0, 26) for x in ("て", "が", "は", "を", "に", "で", "と"))
        s = s[:cut + 1] if cut >= 10 else s[:26]
    return a, s


def fragment(text: str, a: int) -> str:
    """the words to find a clause by: its first characters (without punctuation)"""
    f = ""
    for ch in text[a:]:
        if ch in PUNCT:
            if len(f) >= 4:
                break
            continue
        f += ch
        if len(f) >= 7:
            break
    return f


def beat_times(sc_no, beats, r, clock):
    """the anchor time (absolute) of every beat, as beats.build computes it"""
    ns, cursor, out = r["narration_start"], r["narration_start"], []
    for b in beats:
        t = None
        if b.get("at"):
            rel = clock(sc_no)(b["at"], cursor - ns)
            t = None if rel is None else ns + rel
        if t is None:
            t = cursor + 0.8
        cursor = t
        out.append(max(r["start"], t + float(b.get("delay", 0))))
    return out


def pages(beats):
    """-> list of (first index, last index) of every page"""
    out, s = [], 0
    for i, b in enumerate(beats):
        if b["show"] == "clear":
            out.append((s, i - 1)); s = i
    out.append((s, len(beats) - 1))
    return out


def page_of(beats, i):
    return next((a, b) for a, b in pages(beats) if a <= i <= b)


def start_beats(s, clock_n):
    """first beats of a scene that has none: its title, its runes / table (scene_plan visual)"""
    v = s.get("visual") or {}
    text = clock_n.text
    first = fragment(text, 0)
    out = []
    title = re.sub(r"[（(].*?[）)]", "", (v.get("title") or "")).strip()
    if title:
        out.append({"at": first, "show": "text", "text": title, "style": "head"})
    runes = (v.get("runes") or "").replace("\n", " ").strip()
    if runes:
        rows = [x for x in re.split(r"\s{2,}|\n", v.get("runes")) if x.strip()]
        for j, rw in enumerate(rows[:3]):
            out.append({"at": first, "delay": 0.6 + 0.5 * j, "show": "runes", "runes": rw.replace(" ", ""),
                        "size": "small" if len(rw.replace(" ", "")) > 6 else "mid", "step": 0.12})
    tb = v.get("table")
    if tb and tb.get("rows"):
        if out:
            out.append({"at": first, "delay": 2.5, "show": "clear"})
        out.append({"at": first, "delay": 2.6, "show": "table", "headers": tb.get("headers") or [], "rows": tb["rows"], "step": 1.2})
    if not out:
        _, s0 = clause_at(text, 0)
        out.append({"at": first, "show": "text", "text": s0, "style": "example"})
    return out


def fix_scene(s, r, D, clock, limit, log):
    """one round on one scene; -> True if something was changed"""
    beats = s["beats"]
    no = r["scene"]
    cl = clock(no)
    el, warn = BT.build(no, beats, r, D, clock)
    # warnings first
    for w in warn:
        m = re.search(r"beat (\d+): 「(.*?)」 not found", w)
        if m:
            i = int(m.group(1)); beats[i].pop("at", None); log.append(f"{no}: 「{m.group(2)}」 not in the narration -> after the beat before"); return True
        m = re.search(r"beat (\d+): (mark|read|swap) target", w)
        if m:
            i = int(m.group(1)); beats.pop(i); fix_targets(beats, i, -1); log.append(f"{no}: mark {i} dropped (target not on its page)"); return True
        if "does not fit" in w or "reaches y" in w:
            for i, b in enumerate(beats):      # a long row of letters / runes: rows of 8 (one item each, same timing)
                g = b.get("runes", "").replace(" ", "") if b["show"] == "runes" and "cell" not in b else ""
                if len(g) > 12:
                    step, d0 = b.get("step", 0.3), b.get("delay", 0)
                    parts = []
                    for n in range(0, len(g), 8):
                        p = {**b, "runes": g[n:n + 8], "delay": round(d0 + n * step, 2), "size": "small"}
                        if n:
                            p.pop("row", None)
                        parts.append(p)
                    beats[i:i + 1] = parts
                    for _ in parts[1:]:
                        fix_targets(beats, i + 1, +1)
                    log.append(f"{no}: a row of {len(g)} letters split into rows of 8 (did not fit)"); return True
            for a, b in pages(beats):
                items = [i for i in range(a, b + 1) if beats[i]["show"] in CONTENT]
                if len(items) >= 2 and not any("cell" in beats[i] for i in items):
                    k = items[len(items) // 2]
                    if beats[k].get("row"):
                        beats[k].pop("row")
                    beats.insert(k, {"at": beats[k].get("at", ""), "show": "clear", **({"delay": beats[k]["delay"]} if beats[k].get("delay") else {})})
                    if not beats[k]["at"]:
                        beats[k].pop("at")
                    fix_targets(beats, k, +1)
                    log.append(f"{no}: page split (did not fit)"); return True
    # the longest gap
    end = r["end"]
    tl_pause = getattr(fix_scene, "pause_end", {}).get(no)
    if tl_pause:
        end = tl_pause
    ev = sorted({round(e[0], 3) for e in el if r["start"] - 1e-3 <= e[0] < end} | {r["start"]}) + [end]
    gaps = [(b - a, a, b) for a, b in zip(ev, ev[1:]) if b - a > limit]
    if not gaps:
        return False
    g, a, b = max(gaps)
    times = beat_times(no, beats, r, clock)
    ns, ne = r["narration_start"], r["narration_end"]
    target = a + min(g / 2, 3.0)
    if target < ne - 0.4:
        # the clause said around the target time, starting inside the gap
        best = None
        for i in range(len(cl.text)):
            if i and cl.text[i - 1] not in "。、！？":
                continue
            t = cl.index_time(i)
            if t is None:
                continue
            t += ns
            if a + 0.4 <= t <= b - 0.4:
                d = abs(t - target)
                if best is None or d < best[0]:
                    best = (d, i, t)
        mid = best is None
        if mid:                                        # no clause starts in the gap: a word in the middle of it
            for i in range(len(cl.text)):
                t = cl.index_time(i)
                if t is not None and cl.text[i] not in PUNCT and a + 0.4 <= t + ns <= b - 0.4:
                    d = abs(t + ns - target)
                    if best is None or d < best[0]:
                        best = (d, i, t + ns)
        if best:
            _, i, t = best
            st, shown = clause_at(cl.text, i)
            if mid:                                    # the rest of the clause, from the word said then
                shown = cl.text[i:st + len(shown)] if i < st + len(shown) else shown
                shown = shown.strip(PUNCT + " 　")
                if len(shown) < 6:                     # "です" alone says nothing: the whole clause
                    shown = clause_at(cl.text, i)[1]
            frag = fragment(cl.text, i)
            pos = sum(1 for x in times if x <= t + 1e-3)          # after the beats already on screen by then
            found = beat_times(no, beats[:pos] + [{"at": frag}], r, clock)[-1]
            if abs(found - t) > 0.6 and pos and beats[pos - 1].get("at"):   # the words are not distinctive: anchor + delay
                anc = beats[pos - 1]["at"]
                base = beat_times(no, beats[:pos] + [{"at": anc}], r, clock)[-1]
                frag = None
                timing = {"at": anc, "delay": round(max(0.2, t - base), 2)}
            else:
                timing = {"at": frag}
            pa, pb = page_of(beats, max(0, pos - 1)) if beats else (0, -1)
            items = [k for k in range(pa, min(pb, pos - 1) + 1) if beats[k]["show"] in CONTENT]
            grid = any("cell" in beats[k] for k in range(pa, pb + 1))
            shown_now = [beats[k].get("text", "") for k in items]
            dup = [k for k in items if shown and beats[k].get("text") and (shown in beats[k]["text"] or beats[k]["text"] in shown)]
            if dup and not grid:                       # already on screen: underline it instead of showing it twice
                tgt = dup[-1]
                beats.insert(pos, {**timing, "show": "mark", "target": tgt, "kind": "underline"}); fix_targets(beats, pos, +1)
                log.append(f"{no}: underline 「{beats[tgt]['text']}」 at {t:.1f}s"); return True
            if grid and items:
                nb = {**timing, "show": "mark", "target": items[-1], "kind": "underline"}
                beats.insert(pos, nb); fix_targets(beats, pos, +1)
                log.append(f"{no}: underline at {t:.1f}s (grid page)"); return True
            if len(items) >= 5:
                beats.insert(pos, {**timing, "show": "clear"}); fix_targets(beats, pos, +1); pos += 1
            beats.insert(pos, {**timing, "show": "text", "text": shown or frag or "…", "style": "note"})
            fix_targets(beats, pos, +1)
            log.append(f"{no}: 「{shown}」 at {t:.1f}s")
            return True
    # after the narration (or nothing to say in the gap): underline the last thing on the page
    pos = sum(1 for x in times if x <= a + 1e-3)
    pa, pb = page_of(beats, max(0, pos - 1))
    items = [k for k in range(pa, min(pb, pos - 1) + 1) if beats[k]["show"] in CONTENT]
    marked = {bb.get("target") for bb in beats[pa:pb + 1] if bb["show"] == "mark"}
    cand = [k for k in reversed(items) if k not in marked] or items[-1:]
    if not cand:
        return False
    tgt = cand[0]
    last = times[pos - 1] if pos else ns
    nb = {"show": "mark", "target": tgt, "kind": "underline"}
    anchor = beats[pos - 1].get("at") if pos else None
    if anchor:
        nb["at"] = anchor
        base = beat_times(no, beats[:pos] + [{"at": anchor}], r, clock)[-1]
        nb["delay"] = round(max(0.3, target - base), 2)
    else:
        nb["delay"] = round(max(0.3, target - last), 2)
    beats.insert(pos, nb); fix_targets(beats, pos, +1)
    log.append(f"{no}: underline at {target:.1f}s (after the words)")
    return True


def fix_targets(beats, at, d):
    """mark / read targets after inserting (d=+1: the new beat is beats[at]) or removing (d=-1) the beat at `at`"""
    for j, b in enumerate(beats):
        if b["show"] in ("mark", "read", "swap") and isinstance(b.get("target"), int) and not (d > 0 and j == at):
            if (d > 0 and b["target"] >= at) or (d < 0 and b["target"] > at):
                b["target"] += d


def grow_short(sh, p, body, by, order, clock, log, least, most):
    """a Short under ~20 s: the next scene is added, up to the end of its first sentence(s) that reach ~22 s"""
    last = sh["scenes"][-1]
    k = order.index(last) + 1
    if k >= len(order) or by[order[k]]["section"] in ("intro", "outro"):
        log.append(f"short {sh.get('id')}: {body + 1.4:.1f}s, too short and no next scene to add"); return
    nxt = by[order[k]]
    gap = nxt["narration_start"] - p["end"]
    cl = clock(nxt["scene"])
    dur = nxt["narration_end"] - nxt["narration_start"]
    for i, ch in enumerate(cl.text):
        if ch not in "。！？":
            continue
        t = cl.index_time(i + 1)
        if t is None:
            continue
        t = min(t + 0.4, dur)
        total = body + gap + t + 1.4
        if total + 1.1 > most:
            break
        if total >= least + 2:
            sh["scenes"] = sh["scenes"] + [nxt["scene"]]
            if dur - t > 0.3:
                sh["skip"] = [{"scene": nxt["scene"], "from": round(t, 2), "note": f"「{cl.text[i - 11:i + 1]}」まで（20秒以上にする）"}]
            log.append(f"short {sh.get('id')}: {body + 1.4:.1f}s -> + scene {nxt['scene']} up to 「{cl.text[max(0, i - 11):i + 1]}」 (~{total:.1f}s)")
            return
    log.append(f"short {sh.get('id')}: {body + 1.4:.1f}s, too short and the next scene does not fit")


def fit_shorts(plan, tl, clock, log, most=38.5, least=20.0):
    """a Short longer than ~40 s: its last scene ends a sentence earlier (scene_plan shorts "skip"), until it fits;
    a Short under ~20 s gets the start of the next scene (grow_short)"""
    by = {r["scene"]: r for r in tl["scenes"]}
    order = [r["scene"] for r in tl["scenes"]]
    for sh in plan.get("shorts") or []:
        if sh.get("skip"):
            continue
        p = R.shorts_plan(None, {"shorts": [sh]}, tl)["shorts"][0]
        body = p["end"] - p["start"] - sum(b - a for a, b in p.get("cut", []))
        length = body + 2.5     # + the end card (upper estimate; the made Short is about body + 1.4 s)
        if body + 1.4 < least:
            grow_short(sh, p, body, by, order, clock, log, least, most)
            continue
        if length <= most:
            continue
        last = by[sh["scenes"][-1]]
        cl = clock(last["scene"])
        ends = [i for i, ch in enumerate(cl.text) if ch in "。！？" and i < len(cl.text) - 1]
        starts = [(i + 1, cl.index_time(i + 1)) for i in ends]
        need = length - most
        dur = last["narration_end"] - last["narration_start"]
        for i, t in reversed(starts):
            if t is None or t < 2.0:
                continue
            if dur - t >= need:
                sh["skip"] = [{"scene": last["scene"], "from": round(t - 0.1, 2), "note": f"「{cl.text[i:i + 12]}…」から後（40秒に収める）"}]
                log.append(f"short {sh.get('id')}: {length:.1f}s -> ends before 「{cl.text[i:i + 12]}…」")
                break


def run(ep: Path, write: bool, limit: float):
    plan = json.loads((ep / "scene_plan.json").read_text(encoding="utf-8-sig"))
    man = json.loads((ep / "narration" / "myvoice" / "manifest.json").read_text(encoding="utf-8"))
    tl = R.build_timeline(ep, plan, man)
    D = R.load_design()
    cf = ep / "mix" / "word_times.json"
    cache = json.loads(cf.read_text(encoding="utf-8")) if cf.exists() else {}
    clock = V.word_clock(ep, man, cache)
    fix_scene.pause_end = {p["after_scene"]: p["start"] for p in tl["pauses"] if p.get("countdown")}
    log, started = [], []
    for s, r in zip(plan["scenes"], tl["scenes"]):
        if r["section"] in ("intro", "outro"):
            continue
        if not s.get("beats"):
            s["beats"] = start_beats(s, clock(r["scene"])); started.append(r["scene"])
        for _ in range(40):
            if not fix_scene(s, r, D, clock, limit, log):
                break
    fit_shorts(plan, tl, clock, log)
    # what is left
    left = []
    for s, r in zip(plan["scenes"], tl["scenes"]):
        if r["section"] in ("intro", "outro"):
            continue
        el, warn = BT.build(r["scene"], s["beats"], r, D, clock)
        g = BT.gaps(tl, {r["scene"]: [e[0] for e in el]})[r["scene"]]
        if g[0] > 4.0:
            left.append(f"{r['scene']}: {g[0]}s ({g[1]}–{g[2]})")
        left += warn
    (ep / "mix").mkdir(exist_ok=True)
    cf.write_text(json.dumps(cache, ensure_ascii=False), encoding="utf-8")
    rep = {"started_scenes": started, "added": log, "left": left}
    if write and (log or started):
        keep = ep / "scene_plan_before_auto_beats.json"
        if not keep.exists():
            shutil.copy2(ep / "scene_plan.json", keep)
        (ep / "scene_plan.json").write_text(json.dumps(plan, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    if write:
        (ep / "mix" / "auto_beats_report.json").write_text(json.dumps(rep, ensure_ascii=False, indent=1), encoding="utf-8")
    return rep


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("folder"); ap.add_argument("--write", action="store_true"); ap.add_argument("--limit", type=float, default=3.8)
    a = ap.parse_args()
    rep = run(Path(a.folder), a.write, a.limit)
    print(json.dumps({"started_scenes": rep["started_scenes"], "added": rep["added"], "left": rep["left"]}, ensure_ascii=False, indent=1))
    sys.exit(3 if rep["left"] else 0)


if __name__ == "__main__":
    main()
