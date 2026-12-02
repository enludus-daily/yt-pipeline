"""Queue an episode's shorts for YouTube (publish/queue/iceland/<NNN>_<id>.mp4 + .json).

usage:
  python iceland/queue_shorts.py "<episode folder>" [--dry-run]
  then: python publish/schedule.py --channel iceland --start <day after the episode's publish date>
        python publish/upload_queue.py --channel iceland
        python iceland/queue_shorts.py "<episode folder>" --record     # writes youtube_url / publish_at (JST) into shorts/<id>.json

Reads <episode>/shorts/<id>.json (made by make_shorts.py): youtube.title / youtube.description ({LONG_URL} is
replaced by long_video_url; the description always starts with "▶ 本編はこちら：<long URL>"). Queue names end in _S<n>, so the iceland schedule rule "*_S[0-9]*" puts the 4 shorts on
the --start day at 07:30 / 12:15 / 17:30 / 21:30 JST (start = the day after the episode is published).
Captions are burned in (no .srt); no custom thumbnail (YouTube does not use API thumbnails for Shorts).
"""
import argparse, datetime as dt, glob, json, os, re, shutil, sys
from zoneinfo import ZoneInfo

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "common"))
import channels  # noqa: E402
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from short_links import with_long_link  # noqa: E402

ap = argparse.ArgumentParser(); ap.add_argument("folder"); ap.add_argument("--dry-run", action="store_true")
ap.add_argument("--record", action="store_true"); a = ap.parse_args()
cfg = channels.load("iceland")
ep = os.path.normpath(a.folder)
m = re.match(r"^(\d+)_.+__([A-Za-z0-9]+)$", os.path.basename(ep))
if not m:
    sys.exit(f"folder name should look like 001_<title>__R01: {ep}")
num, code = m.groups()
shorts = sorted(glob.glob(os.path.join(ep, "shorts", f"{code}_S*.json")))
if not shorts:
    sys.exit("no shorts/<code>_S*.json (run make_shorts.py first)")

if a.record:   # after upload: copy the video URL and publish time (JST) back into each short's json
    uploads = os.path.join(ROOT, "output", "uploads.jsonl")
    log = [json.loads(l) for l in open(uploads, encoding="utf-8")] if os.path.exists(uploads) else []
    for f in shorts:
        meta = json.load(open(f, encoding="utf-8"))
        hit = [e for e in log if e.get("channel") == "iceland" and e.get("video") == f"{num}_{meta['id']}.mp4" and e.get("id")]
        if not hit:
            print(f"{meta['id']}: not uploaded yet"); continue
        e = hit[-1]
        meta["youtube_url"] = f"https://youtube.com/shorts/{e['id']}"
        meta["publish_at"] = dt.datetime.fromisoformat(e["publishAt"].replace("Z", "+00:00")).astimezone(ZoneInfo("Asia/Tokyo")).isoformat()
        with open(f, "w", encoding="utf-8") as o:
            json.dump(meta, o, ensure_ascii=False, indent=2); o.write("\n")
        print(f"{meta['id']}: {meta['youtube_url']}  {meta['publish_at']}")
    sys.exit(0)

out_dir = channels.rel(cfg["queue"])
for f in shorts:
    meta = json.load(open(f, encoding="utf-8"))
    long_url = meta.get("long_video_url") or ""
    if "{LONG_URL}" in long_url or not long_url.startswith("http"):
        sys.exit(f"{meta['id']}: long_video_url is not set")
    yt = meta["youtube"]
    q = {"title": yt["title"].replace("{LONG_URL}", long_url), "description": with_long_link(yt["description"].replace("{LONG_URL}", long_url), long_url) + "\n"}
    mp4 = os.path.join(ep, "shorts", f"{meta['id']}.mp4")
    base = os.path.join(out_dir, f"{num}_{meta['id']}")
    print(f"{os.path.basename(base)}: {q['title']}  ({meta.get('duration_sec')}s)")
    if a.dry_run:
        continue
    os.makedirs(out_dir, exist_ok=True)
    with open(base + ".json", "w", encoding="utf-8") as o:
        json.dump(q, o, ensure_ascii=False, indent=2); o.write("\n")
    shutil.copy2(mp4, base + ".mp4")
print("queued" if not a.dry_run else "dry run")
