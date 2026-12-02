"""Delete uploaded videos that are still private / scheduled (e.g. a scheduled episode replaced by a fixed build).

usage:
  python publish/delete_scheduled.py --channel iceland --expect UCkqEt8iVfqKm3O92cLzewfg ID [ID ...] [--dry-run]

- Stops unless the token's channel (channels.list mine=true) is --expect.
- Each video must belong to that channel and be private (never deletes a public or unlisted video).
- Reads every id back afterwards: it must be gone. Needs youtube.force-ssl.
"""
import argparse, os, sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "common"))
import channels  # noqa: E402
import upload  # noqa: E402

ap = argparse.ArgumentParser()
ap.add_argument("--channel", required=True); ap.add_argument("--expect", required=True)
ap.add_argument("ids", nargs="+"); ap.add_argument("--dry-run", action="store_true")
a = ap.parse_args()
yt = upload.youtube(channels.load(a.channel))
me = yt.channels().list(part="snippet", mine=True).execute()["items"]
if [c["id"] for c in me] != [a.expect]:
    sys.exit(f"STOP: the token posts to {[(c['id'], c['snippet']['title']) for c in me]}, not {a.expect}")
print(f"channel OK: {me[0]['snippet']['title']} ({a.expect})")
items = {v["id"]: v for v in yt.videos().list(part="snippet,status", id=",".join(a.ids)).execute()["items"]}
for vid in a.ids:
    v = items.get(vid)
    if not v:
        sys.exit(f"STOP: {vid} not found")
    if v["snippet"]["channelId"] != a.expect or v["status"]["privacyStatus"] != "private":
        sys.exit(f"STOP: {vid} is {v['status']['privacyStatus']} on {v['snippet']['channelId']}: not deleted")
for vid in a.ids:
    v = items[vid]
    print(f"{'would delete' if a.dry_run else 'delete'} {vid}  {v['snippet']['title']}  publishAt={v['status'].get('publishAt')}")
    if not a.dry_run:
        yt.videos().delete(id=vid).execute()
if not a.dry_run:
    import time
    for _ in range(8):          # the read-back can lag a few seconds behind a delete
        left = yt.videos().list(part="id", id=",".join(a.ids)).execute()["items"]
        if not left:
            break
        time.sleep(10)
    print("still there:", [x["id"] for x in left] or "none")
    if left:
        sys.exit(1)
