"""Change the scheduled publish time of videos that are already uploaded (no re-upload).

usage:
  python publish/reschedule.py --channel iceland --expect UCkqEt8iVfqKm3O92cLzewfg \
      TxbxFR0oqYg=2026-12-02T07:30+09:00 Zjus5MmN3Z4=2026-12-02T12:15+09:00 [--dry-run]

- Stops unless the token's channel (channels.list mine=true) is --expect, and unless every video belongs to it.
- Only the "status" part is updated: privacyStatus stays "private", publishAt is the new time; the other status
  settings (made for kids, synthetic media, embeddable, license, public stats) are copied from the current values.
- Reads every video back afterwards and prints the publish time YouTube now has. Needs youtube.force-ssl (iceland).
"""
import argparse, datetime as dt, json, os, sys
from zoneinfo import ZoneInfo

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "common"))
import channels  # noqa: E402
import upload  # noqa: E402

ap = argparse.ArgumentParser()
ap.add_argument("--channel", required=True)
ap.add_argument("--expect", required=True, help="channel id the token must belong to")
ap.add_argument("items", nargs="+", help="VIDEO_ID=ISO time with offset")
ap.add_argument("--dry-run", action="store_true")
a = ap.parse_args()
cfg = channels.load(a.channel)
yt = upload.youtube(cfg)
me = yt.channels().list(part="snippet", mine=True).execute()["items"]
if [c["id"] for c in me] != [a.expect]:
    sys.exit(f"STOP: token {channels.token_path(cfg)} posts to {[(c['id'], c['snippet']['title']) for c in me]}, not {a.expect}")
print(f"channel: {me[0]['snippet']['title']} ({me[0]['id']})")
JST = ZoneInfo("Asia/Tokyo")
todo = []
for it in a.items:
    vid, when = it.split("=", 1)
    t = dt.datetime.fromisoformat(when)
    if t.tzinfo is None:
        sys.exit(f"{it}: give the time with its offset, e.g. +09:00")
    if t <= dt.datetime.now(dt.timezone.utc) + dt.timedelta(minutes=15):
        sys.exit(f"{it}: must be at least 15 minutes in the future")
    todo.append((vid, t.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")))
cur = {v["id"]: v for v in yt.videos().list(part="snippet,status", id=",".join(v for v, _ in todo)).execute()["items"]}
for vid, _ in todo:
    if vid not in cur:
        sys.exit(f"STOP: {vid} not found")
    if cur[vid]["snippet"]["channelId"] != a.expect:
        sys.exit(f"STOP: {vid} belongs to {cur[vid]['snippet']['channelId']}")
    if cur[vid]["status"]["privacyStatus"] != "private":
        sys.exit(f"STOP: {vid} is already {cur[vid]['status']['privacyStatus']} (only scheduled private videos are changed)")
for vid, utc in todo:
    st = cur[vid]["status"]
    keep = {k: st[k] for k in ("embeddable", "license", "publicStatsViewable", "selfDeclaredMadeForKids", "containsSyntheticMedia") if k in st}
    body = {"id": vid, "status": {**keep, "privacyStatus": "private", "publishAt": utc}}
    print(f"{vid}: {st.get('publishAt')} -> {utc}  {cur[vid]['snippet']['title'][:40]}")
    if not a.dry_run:
        yt.videos().update(part="status", body=body).execute()
        upload.log({"channel": cfg["key"], "id": vid, "reschedule": {"from": st.get("publishAt"), "to": utc}})
if a.dry_run:
    sys.exit(0)
print("read back from YouTube:")
for v in yt.videos().list(part="snippet,status", id=",".join(v for v, _ in todo)).execute()["items"]:
    p = v["status"].get("publishAt")
    jst = dt.datetime.fromisoformat(p.replace("Z", "+00:00")).astimezone(JST).strftime("%m/%d %H:%M JST") if p else "-"
    print(f"  {v['id']}: {v['status']['privacyStatus']}  publishAt {p} ({jst})  {v['snippet']['channelTitle']}")
