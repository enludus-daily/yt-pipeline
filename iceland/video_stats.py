"""Read-only: privacy and view count of videos (Data API videos.list status,statistics), for daily_run's 進行表.

usage: python iceland/video_stats.py ID [ID ...]   ->  one JSON object {id: {"privacy": ..., "views": int}} on stdout
(ids that are gone are left out)."""
import json, os, sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "common"))
import channels, upload  # noqa: E402

CHANNEL_ID = "UCkqEt8iVfqKm3O92cLzewfg"


def main():
    ids = sys.argv[1:]
    yt = upload.youtube(channels.load("iceland"))
    out = {}
    for i in range(0, len(ids), 50):
        for v in yt.videos().list(part="snippet,status,statistics", id=",".join(ids[i:i + 50])).execute().get("items", []):
            if v["snippet"]["channelId"] != CHANNEL_ID:
                continue
            out[v["id"]] = {"privacy": v["status"]["privacyStatus"], "views": int(v.get("statistics", {}).get("viewCount", 0))}
    print(json.dumps(out))


if __name__ == "__main__":
    main()
