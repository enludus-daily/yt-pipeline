"""Daily YouTube numbers for "アイスランドのふしぎ帖" (read only) -> Drive 000_共通素材/status/analytics/.

usage (repo .venv python):
  python iceland/analytics.py --auth-url                 # 1) prints the sign-in URL (choose the channel アイスランドのふしぎ帖)
  python iceland/analytics.py --auth-code "<address>"    # 2) the address the browser ends on (http://localhost:8080/?...code=...)
  python iceland/analytics.py --auth                     #    (or both in one go, with a browser on this PC)
  python iceland/analytics.py                            # daily run (Windows task 06:00)
  python iceland/analytics.py --date 2026-12-03          # as of another day (data up to the day before)

Token: .cache/tokens/iceland-analytics.json, its own sign-in, read-only scopes (yt-analytics.readonly +
youtube.readonly). The upload token .cache/tokens/iceland.json is never used or changed. Nothing on YouTube is
modified. One run a day (the Data API quota is shared with the uploads; this uses a few units).

Per published video (episodes and shorts; ids from output/uploads.jsonl, times from publish/scheduled-iceland.json):
  totals since publishing and the previous day: views, estimatedMinutesWatched, averageViewDuration,
  averageViewPercentage, likes, comments, shares, subscribersGained / subscribersLost
  episodes only: audience retention (elapsedVideoTimeRatio -> audienceWatchRatio, relativeRetentionPerformance),
  matched with timeline.json -> per scene: retention at its start / end and the drop; quiz think times; first 30 s
  traffic sources (insightTrafficSourceType) and YouTube search terms (insightTrafficSourceDetail)
Channel: subscribers (Data API), views / watch time of the previous day.
Not available from the APIs: impressions, impression click-through rate (only in YouTube Studio) -> marked so.
Videos published less than 48 hours before are marked "暫定" (provisional).
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import sys
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
CLIENT = ROOT / ".cache" / "client_secret.json"
TOKEN = ROOT / ".cache" / "tokens" / "iceland-analytics.json"
PENDING = ROOT / ".cache" / "tokens" / "iceland-analytics.pending.json"
SCOPES = ["https://www.googleapis.com/auth/yt-analytics.readonly", "https://www.googleapis.com/auth/youtube.readonly"]
CHANNEL_ID = "UCkqEt8iVfqKm3O92cLzewfg"
DRIVE = Path(r"G:\マイドライブ\Iceland Channel")
OUT = DRIVE / "000_共通素材" / "status" / "analytics"
JST = ZoneInfo("Asia/Tokyo")
REDIRECT = "http://localhost:8080/"
METRICS = "views,estimatedMinutesWatched,averageViewDuration,averageViewPercentage,likes,comments,shares,subscribersGained,subscribersLost"
NOT_AVAILABLE = {
    "impressions": "YouTube Analytics API に指標がない（YouTube Studio のみ）",
    "impressionClickThroughRate": "同上（クリック率は API で取得できない）",
}


# ------------------------------------------------------------------ auth (own token, read only)
def flow():
    from google_auth_oauthlib.flow import Flow
    return Flow.from_client_secrets_file(str(CLIENT), scopes=SCOPES, redirect_uri=REDIRECT)


def auth_url():
    f = flow()
    url, state = f.authorization_url(access_type="offline", prompt="consent select_account", include_granted_scopes="false")
    PENDING.write_text(json.dumps({"state": state, "code_verifier": f.code_verifier}), encoding="utf-8")
    print("Open this URL, choose the account and then the channel 「アイスランドのふしぎ帖」.\n"
          "The browser ends on http://localhost:8080/?... (the page may not load) - copy that whole address.\n\n" + url)


def auth_code(address: str):
    os.environ.setdefault("OAUTHLIB_INSECURE_TRANSPORT", "1")
    p = json.loads(PENDING.read_text(encoding="utf-8"))
    from google_auth_oauthlib.flow import Flow
    f = Flow.from_client_secrets_file(str(CLIENT), scopes=SCOPES, redirect_uri=REDIRECT, state=p["state"])
    f.code_verifier = p["code_verifier"]
    f.fetch_token(authorization_response=address.strip())
    save_and_check(f.credentials)
    PENDING.unlink(missing_ok=True)


def auth_local():
    from google_auth_oauthlib.flow import InstalledAppFlow
    f = InstalledAppFlow.from_client_secrets_file(str(CLIENT), SCOPES)
    save_and_check(f.run_local_server(port=0, access_type="offline", prompt="consent select_account"))


def save_and_check(creds):
    from googleapiclient.discovery import build
    me = build("youtube", "v3", credentials=creds).channels().list(part="snippet", mine=True).execute().get("items", [])
    if [c["id"] for c in me] != [CHANNEL_ID]:
        sys.exit(f"STOP: this sign-in is for {[(c['id'], c['snippet']['title']) for c in me]}, not アイスランドのふしぎ帖 "
                 f"({CHANNEL_ID}). Nothing was saved - run --auth-url again and pick that channel.")
    TOKEN.parent.mkdir(parents=True, exist_ok=True)
    TOKEN.write_text(creds.to_json(), encoding="utf-8")
    print(f"saved {TOKEN} for {me[0]['snippet']['title']} ({CHANNEL_ID})")


def creds():
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    if not TOKEN.exists():
        sys.exit(f"no analytics token ({TOKEN}): run python iceland/analytics.py --auth-url")
    c = Credentials.from_authorized_user_file(str(TOKEN), SCOPES)
    if not c.valid:
        c.refresh(Request())
        TOKEN.write_text(c.to_json(), encoding="utf-8")
    return c


# ------------------------------------------------------------------ what is published
def published(now: dt.datetime) -> list[dict]:
    sched = json.loads((ROOT / "publish" / "scheduled-iceland.json").read_text())
    ids = {}
    up = ROOT / "output" / "uploads.jsonl"
    for line in up.read_text(encoding="utf-8").splitlines() if up.exists() else []:
        e = json.loads(line)
        if e.get("channel") == "iceland" and e.get("id") and e.get("video"):
            ids[e["video"][:-4]] = e["id"]
    out = []
    for name, when in sched.items():
        t = dt.datetime.fromisoformat(when)
        if t <= now and name in ids:
            m = re.match(r"^(\d{3})_(.+?)(?:_(S\d+))?$", name)
            out.append({"name": name, "id": ids[name], "publish_at": t.isoformat(), "episode": m.group(2),
                        "kind": "short" if m.group(3) else "episode", "short": m.group(3)})
    return sorted(out, key=lambda v: v["publish_at"])


def episode_dir(code: str) -> Path | None:
    for base in DRIVE.glob("[0-9][0-9][0-9]_公開順v4_*"):
        for d in base.glob(f"*__{code}"):
            return d
    return None


# ------------------------------------------------------------------ queries
def q(ya, start, end, metrics, dims=None, filters=None, sort=None, max_results=None):
    kw = {"ids": "channel==MINE", "startDate": start, "endDate": end, "metrics": metrics}
    if dims: kw["dimensions"] = dims
    if filters: kw["filters"] = filters
    if sort: kw["sort"] = sort
    if max_results: kw["maxResults"] = max_results
    try:
        r = ya.reports().query(**kw).execute()
    except Exception as e:
        return {"error": str(e)[:400]}
    cols = [h["name"] for h in r.get("columnHeaders", [])]
    return {"rows": [dict(zip(cols, row)) for row in r.get("rows", [])]}


def rows_by_video(res):
    return {r["video"]: {k: v for k, v in r.items() if k != "video"} for r in res.get("rows", [])} if "rows" in res else {}


def at_ratio(curve, x):
    """Retention at position x (0..1) by linear interpolation."""
    pts = sorted((float(r["elapsedVideoTimeRatio"]), float(r["audienceWatchRatio"])) for r in curve)
    if not pts:
        return None
    if x <= pts[0][0]:
        return pts[0][1]
    for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
        if x0 <= x <= x1:
            return y0 + (y1 - y0) * (x - x0) / max(1e-9, x1 - x0)
    return pts[-1][1]


def scenes_from_timeline(tl: dict) -> list[dict]:
    if isinstance(tl, dict) and tl.get("scenes"):
        return [{"scene": s["scene"], "start": s["start"], "end": s["end"]} for s in tl["scenes"]]
    nar = tl.get("narration", []) if isinstance(tl, dict) else []
    out = []
    for i, n in enumerate(nar):
        end = nar[i + 1]["start"] if i + 1 < len(nar) else tl.get("total_sec")
        out.append({"scene": n["scene"], "start": n["start"], "end": end})
    return out


def retention_tables(curve, tl: dict, length: float):
    sc = []
    for s in scenes_from_timeline(tl):
        a, b = at_ratio(curve, s["start"] / length), at_ratio(curve, min(s["end"], length) / length)
        sc.append({"scene": s["scene"], "start_sec": round(s["start"], 1), "end_sec": round(s["end"], 1),
                   "retention_in": None if a is None else round(a, 3), "retention_out": None if b is None else round(b, 3),
                   "drop": None if a is None or b is None else round(a - b, 3)})
    quiz = []
    for p in tl.get("pauses", []) if isinstance(tl, dict) else []:
        if p.get("countdown"):
            a, b = at_ratio(curve, p["start"] / length), at_ratio(curve, p["end"] / length)
            quiz.append({"after_scene": p["after_scene"], "start_sec": round(p["start"], 1), "end_sec": round(p["end"], 1),
                         "retention_before": None if a is None else round(a, 3), "retention_after": None if b is None else round(b, 3),
                         "drop": None if a is None or b is None else round(a - b, 3)})
    first30 = {"retention_at_0s": at_ratio(curve, 0.0), "retention_at_30s": at_ratio(curve, min(1.0, 30 / length))}
    return sc, quiz, {k: (None if v is None else round(v, 3)) for k, v in first30.items()}


# ------------------------------------------------------------------ main
def run(as_of: dt.date | None):
    from googleapiclient.discovery import build
    c = creds()
    yt = build("youtube", "v3", credentials=c)
    ya = build("youtubeAnalytics", "v2", credentials=c)
    now = dt.datetime.now(JST)
    today = as_of or now.date()
    yday = (today - dt.timedelta(days=1)).isoformat()
    me = yt.channels().list(part="snippet,statistics", mine=True).execute()["items"]
    if [x["id"] for x in me] != [CHANNEL_ID]:
        sys.exit(f"STOP: the analytics token is for {[x['id'] for x in me]}, not {CHANNEL_ID}")
    vids = published(now)
    raw = {"date": today.isoformat(), "fetched_at": now.isoformat(timespec="seconds"), "data_until": yday,
           "note": "YouTube Analytics は通常 1〜2 日遅れ。data_until までの値。", "not_available": NOT_AVAILABLE,
           "channel": {"id": CHANNEL_ID, "title": me[0]["snippet"]["title"], "statistics": me[0]["statistics"],
                       "yesterday": q(ya, yday, yday, "views,estimatedMinutesWatched,subscribersGained,subscribersLost")},
           "videos": []}
    no_data_yet = [v for v in vids if v["publish_at"][:10] > yday]   # published after the last day with data
    for v in no_data_yet:
        raw["videos"].append(dict(v, provisional=True, since_publish={}, previous_day={}, data_api_statistics={}, length_sec=None,
                                  note=f"公開日 {v['publish_at'][:10]} はまだ集計期間（{yday} まで）に入っていない"))
    vids = [v for v in vids if v["publish_at"][:10] <= yday]
    if vids:
        first = min(v["publish_at"][:10] for v in vids)
        ids = ",".join(v["id"] for v in vids)
        total = rows_by_video(q(ya, first, yday, METRICS, dims="video", filters=f"video=={ids}"))
        day = rows_by_video(q(ya, yday, yday, METRICS, dims="video", filters=f"video=={ids}"))
        stats = {x["id"]: x for x in yt.videos().list(part="statistics,contentDetails", id=ids).execute().get("items", [])}
        for v in vids:
            vid = v["id"]
            rec = dict(v)
            age_h = (now - dt.datetime.fromisoformat(v["publish_at"])).total_seconds() / 3600
            rec["provisional"] = age_h < 48
            rec["since_publish"] = total.get(vid, {})
            rec["previous_day"] = day.get(vid, {})
            st = stats.get(vid, {})
            rec["data_api_statistics"] = st.get("statistics", {})
            m = re.match(r"PT(?:(\d+)M)?(?:(\d+)S)?", st.get("contentDetails", {}).get("duration", ""))
            rec["length_sec"] = (int(m.group(1) or 0) * 60 + int(m.group(2) or 0)) if m else None
            rec["traffic_sources"] = q(ya, v["publish_at"][:10], yday, "views,estimatedMinutesWatched", dims="insightTrafficSourceType",
                                       filters=f"video=={vid}", sort="-views")
            rec["search_terms"] = q(ya, v["publish_at"][:10], yday, "views", dims="insightTrafficSourceDetail",
                                    filters=f"video=={vid};insightTrafficSourceType==YT_SEARCH", sort="-views", max_results=25)
            if v["kind"] == "episode":
                rec["retention_curve"] = q(ya, v["publish_at"][:10], yday, "audienceWatchRatio,relativeRetentionPerformance",
                                           dims="elapsedVideoTimeRatio", filters=f"video=={vid};audienceType==ORGANIC")
            raw["videos"].append(rec)
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "daily").mkdir(exist_ok=True)
    (OUT / "daily" / f"{today.isoformat()}.json").write_text(json.dumps(raw, ensure_ascii=False, indent=1), encoding="utf-8")
    episodes = build_episodes(raw)
    write_summary(raw, episodes)
    errors = sum(1 for v in raw["videos"] for k in ("traffic_sources", "search_terms", "retention_curve") if isinstance(v.get(k), dict) and "error" in v[k])
    errors += 1 if "error" in (raw["channel"].get("yesterday") or {}) else 0
    print(f"analytics {today}: {len(raw['videos'])} videos, channel subscribers {raw['channel']['statistics'].get('subscriberCount')}, query errors {errors}")
    if errors:
        sys.exit(1)   # the 06:00 task retries (twice, every 30 min); the error is in summary.md


def num(d, k):
    try:
        return float(d.get(k))
    except (TypeError, ValueError):
        return None


def build_episodes(raw) -> dict:
    eps = {}
    for v in raw["videos"]:
        e = eps.setdefault(v["episode"], {"episode": v["episode"], "updated": raw["fetched_at"], "data_until": raw["data_until"],
                                           "episode_video": None, "shorts": []})
        item = {k: v.get(k) for k in ("name", "id", "publish_at", "provisional", "since_publish", "previous_day",
                                      "data_api_statistics", "length_sec")}
        item["traffic_sources"] = v.get("traffic_sources", {}).get("rows", v.get("traffic_sources"))
        item["search_terms"] = v.get("search_terms", {}).get("rows", v.get("search_terms"))
        if v["kind"] == "episode":
            curve = (v.get("retention_curve") or {}).get("rows", [])
            item["retention_curve_points"] = len(curve)
            if "error" in (v.get("retention_curve") or {}):
                item["retention_error"] = v["retention_curve"]["error"]
            d = episode_dir(v["episode"])
            tl = json.loads((d / "timeline.json").read_text(encoding="utf-8-sig")) if d and (d / "timeline.json").exists() else {}
            length = v.get("length_sec") or (tl.get("total_sec") if isinstance(tl, dict) else None)
            if curve and length:
                sc, quiz, first30 = retention_tables(curve, tl, length)
                item["scenes"] = sc
                item["quiz_think"] = quiz
                item["first_30s"] = first30
                item["biggest_drops"] = sorted([s for s in sc if s["drop"] is not None], key=lambda s: -s["drop"])[:5]
            else:
                item["scenes"] = []
                item["retention_note"] = "視聴維持率のデータがまだない（公開直後・再生が少ない場合は YouTube が返さない）"
            e["episode_video"] = item
        else:
            e["shorts"].append(item)
    (OUT / "episodes").mkdir(parents=True, exist_ok=True)
    for code, e in eps.items():
        (OUT / "episodes" / f"{code}.json").write_text(json.dumps(e, ensure_ascii=False, indent=1), encoding="utf-8")
    return eps


def write_summary(raw, eps):
    ch = raw["channel"]
    y = (ch.get("yesterday") or {}).get("rows") or [{}]
    lines = ["# 再生データの要約（アイスランドのふしぎ帖）", "",
             f"取得：{raw['fetched_at']}　データは {raw['data_until']} まで（YouTube Analytics は通常1〜2日遅れ）", "",
             "## チャンネル全体",
             f"- 登録者数：{ch['statistics'].get('subscriberCount', '非公開')}　総再生数：{ch['statistics'].get('viewCount')}　動画数：{ch['statistics'].get('videoCount')}",
             f"- 前日：再生 {y[0].get('views', 0)} 回、総再生時間 {y[0].get('estimatedMinutesWatched', 0)} 分、登録 +{y[0].get('subscribersGained', 0)} / -{y[0].get('subscribersLost', 0)}",
             "", "## 推移（チャンネル）", "| 日付 | 登録者数 | 前日の再生数 | 前日の総再生時間（分） |", "|---|---|---|---|"]
    for f in sorted((OUT / "daily").glob("*.json"))[-14:]:
        d = json.loads(f.read_text(encoding="utf-8"))
        yy = ((d["channel"].get("yesterday") or {}).get("rows") or [{}])[0]
        lines.append(f"| {d['date']} | {d['channel']['statistics'].get('subscriberCount', '')} | {yy.get('views', 0)} | {yy.get('estimatedMinutesWatched', 0)} |")
    cutoff = (dt.datetime.fromisoformat(raw["fetched_at"]) - dt.timedelta(days=7)).isoformat()
    lines += ["", "## 直近7日に公開した動画", "| 公開 | 回 | 種類 | 再生数 | 平均視聴率 | 冒頭30秒の維持率 | 状態 |", "|---|---|---|---|---|---|---|"]
    for v in sorted(raw["videos"], key=lambda v: v["publish_at"], reverse=True):
        if v["publish_at"] < cutoff:
            continue
        sp = v.get("since_publish") or {}
        e = eps.get(v["episode"], {})
        f30 = ((e.get("episode_video") or {}).get("first_30s") or {}).get("retention_at_30s") if v["kind"] == "episode" else None
        avp = num(sp, "averageViewPercentage")
        lines.append(f"| {v['publish_at'][5:16].replace('T', ' ')} | {v['episode']} | {'本編' if v['kind'] == 'episode' else 'ショート ' + v['short']} | "
                     f"{int(num(sp, 'views') or 0)} | {'' if avp is None else f'{avp:.1f}%'} | {'' if f30 is None else f'{f30 * 100:.0f}%'} | "
                     f"{'暫定（48時間未満）' if v['provisional'] else ''} |")
    drops = []
    for code, e in eps.items():
        ev = e.get("episode_video") or {}
        for s in ev.get("scenes", []):
            if s.get("drop") is not None:
                drops.append((s["drop"], code, s, ev.get("provisional")))
    lines += ["", "## 離脱が大きいシーン（上位10）"]
    if drops:
        lines += ["| 回 | シーン | 時刻 | 入った時 | 出た時 | 下がった幅 |", "|---|---|---|---|---|---|"]
        for dr, code, s, prov in sorted(drops, key=lambda x: -x[0])[:10]:
            lines.append(f"| {code}{'（暫定）' if prov else ''} | {s['scene']} | {s['start_sec']:.0f}〜{s['end_sec']:.0f}秒 | "
                         f"{s['retention_in'] * 100:.0f}% | {s['retention_out'] * 100:.0f}% | {dr * 100:.1f}pt |")
    else:
        lines.append("- まだ視聴維持率のデータがない")
    errs = set()
    for x in [ch.get("yesterday")] + [v.get(k) for v in raw["videos"] for k in ("traffic_sources", "search_terms", "retention_curve")]:
        if isinstance(x, dict) and "error" in x:
            errs.add("YouTube Analytics API が無効（Google Cloud で有効にする必要あり）" if "has not been used" in x["error"] or "disabled" in x["error"] else x["error"][:200])
    if errs:
        lines[2:2] = ["**取得エラー：** " + " / ".join(sorted(errs)), ""]
    lines += ["", "## 取得できない指標", *[f"- {k}：{v}" for k, v in NOT_AVAILABLE.items()]]
    (OUT / "summary.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--auth", action="store_true")
    ap.add_argument("--auth-url", action="store_true")
    ap.add_argument("--auth-code")
    ap.add_argument("--date")
    a = ap.parse_args()
    if a.auth_url:
        auth_url()
    elif a.auth_code:
        auth_code(a.auth_code)
    elif a.auth:
        auth_local()
    else:
        run(dt.date.fromisoformat(a.date) if a.date else None)


if __name__ == "__main__":
    main()
