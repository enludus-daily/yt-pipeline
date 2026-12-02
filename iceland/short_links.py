"""Shorts -> episode link.

The YouTube Data API has no field for a Short's "related video" (videos.update can set only snippet.title /
description / tags / categoryId / defaultLanguage, status.*, recordingDetails.recordingDate, localizations), so:
  - every Short's description starts with "▶ 本編はこちら：<episode URL>" (with_long_link, used by queue_shorts.py)
  - the related video is set by hand in Studio; daily_run lists the Shorts still to do (pending_related).
    Done ones are listed (one short URL or id per line) in 000_共通素材/status/関連動画_設定済み.txt.

usage (Shorts already uploaded -> rewrite the description only):
  python iceland/short_links.py --channel iceland --expect UCkqEt8iVfqKm3O92cLzewfg "<episode folder>" [...] [--dry-run]
"""
import re

HEAD = "▶ 本編はこちら："


def with_long_link(desc: str, long_url: str) -> str:
    """First line = HEAD + long_url; older link forms to the same URL ("▶本編 URL", "本編はこちら：URL") are removed."""
    u = re.escape(long_url)
    body = re.sub(rf"[ \t]*(?:▶\s*)?本編(?:はこちら)?\s*[:：]?\s*{u}[ \t]*", "", desc)
    body = "\n".join(l.rstrip() for l in body.strip().splitlines()).strip()
    return f"{HEAD}{long_url}" + (f"\n\n{body}" if body else "")


def short_id(url: str) -> str:
    return url.rstrip("/").rsplit("/", 1)[-1]


if __name__ == "__main__":
    import argparse, json, os, sys, time
    from pathlib import Path
    ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    sys.path.insert(0, os.path.join(ROOT, "common"))
    import channels, upload  # noqa: E402
    ap = argparse.ArgumentParser()
    ap.add_argument("--channel", required=True); ap.add_argument("--expect", required=True)
    ap.add_argument("folders", nargs="+"); ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    cfg = channels.load(a.channel)
    yt = upload.youtube(cfg)
    me = yt.channels().list(part="snippet", mine=True).execute()["items"]
    if [c["id"] for c in me] != [a.expect]:
        sys.exit(f"STOP: the token posts to {[(c['id'], c['snippet']['title']) for c in me]}, not {a.expect}")
    print(f"channel OK: {me[0]['snippet']['title']} ({a.expect})")
    rows = []
    for folder in a.folders:
        for f in sorted(Path(folder, "shorts").glob("*_S*.json")):
            m = json.loads(f.read_text(encoding="utf-8"))
            if not m.get("youtube_url") or not str(m.get("long_video_url", "")).startswith("http"):
                print(f"{m.get('id')}: not uploaded / no episode URL, skipped"); continue
            vid = short_id(m["youtube_url"])
            v = yt.videos().list(part="snippet,status", id=vid).execute()["items"][0]
            if v["snippet"]["channelId"] != a.expect:
                sys.exit(f"STOP: {vid} belongs to {v['snippet']['channelId']}")
            sn = v["snippet"]
            new = with_long_link(sn["description"], m["long_video_url"])
            before = {"title": sn["title"], "tags": sn.get("tags"), "cat": sn["categoryId"], "status": v["status"]}
            if new != sn["description"] and not a.dry_run:
                body = {k: sn[k] for k in ("title", "categoryId", "tags", "defaultLanguage", "defaultAudioLanguage") if k in sn}
                body["description"] = new
                yt.videos().update(part="snippet", body={"id": vid, "snippet": body}).execute()
            if a.dry_run:
                print(f"{m['id']} {vid}: would set\n  {new!r}"); continue
            for _ in range(6):   # the read right after an update can still return the old snippet
                v2 = yt.videos().list(part="snippet,status", id=vid).execute()["items"][0]
                if v2["snippet"]["description"] == new:
                    break
                time.sleep(3)
            after = {"title": v2["snippet"]["title"], "tags": v2["snippet"].get("tags"), "cat": v2["snippet"]["categoryId"], "status": v2["status"]}
            rows.append({"short": m["id"], "id": vid, "first_line": v2["snippet"]["description"].splitlines()[0],
                         "first_line_ok": v2["snippet"]["description"].startswith(HEAD + m["long_video_url"]),
                         "others_unchanged": before == after, "publishAt": v2["status"].get("publishAt"),
                         "privacy": v2["status"]["privacyStatus"]})
            m["youtube"]["description"] = v2["snippet"]["description"]
            f.write_text(json.dumps(m, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(rows, ensure_ascii=False, indent=1))
