"""Change the titles of Shorts already uploaded (scheduled or public); nothing else of the video changes.

usage:
  python iceland/short_titles.py --channel iceland --expect UCkqEt8iVfqKm3O92cLzewfg titles.json [--dry-run]
titles.json: {"<episode folder>": {"S1": "new title", ...}, ...}

For each Short: the video is checked to belong to --expect, snippet.title is set (description / tags / category /
status kept), read back, and the new title is written to <episode>/shorts/<id>.json, the scene_plan.json shorts
entry (so a rebuild keeps it) and publish/done/iceland/<folder number>_<id>.json."""
import argparse, json, os, sys, time
from pathlib import Path

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "common"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import channels, upload  # noqa: E402
from short_links import short_id  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--channel", required=True); ap.add_argument("--expect", required=True)
    ap.add_argument("titles"); ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    todo = json.loads(Path(a.titles).read_text(encoding="utf-8"))
    yt = upload.youtube(channels.load(a.channel))
    me = yt.channels().list(part="snippet", mine=True).execute()["items"]
    if [c["id"] for c in me] != [a.expect]:
        sys.exit(f"STOP: the token posts to {[(c['id'], c['snippet']['title']) for c in me]}, not {a.expect}")
    print(f"channel OK: {me[0]['snippet']['title']} ({a.expect})")
    rows = []
    for folder, titles in todo.items():
        ep = Path(folder)
        code = ep.name.rsplit("__", 1)[-1]
        num = ep.name.split("_", 1)[0]
        sp = ep / "scene_plan.json"
        plan = json.loads(sp.read_text(encoding="utf-8-sig"))
        for sid, title in titles.items():
            f = ep / "shorts" / f"{code}_{sid}.json"
            m = json.loads(f.read_text(encoding="utf-8"))
            vid = short_id(m["youtube_url"])
            v = yt.videos().list(part="snippet,status", id=vid).execute()["items"][0]
            if v["snippet"]["channelId"] != a.expect:
                sys.exit(f"STOP: {vid} belongs to {v['snippet']['channelId']}")
            sn = v["snippet"]
            if a.dry_run:
                print(f"{code}_{sid} {vid}: {sn['title']!r} -> {title!r}"); continue
            if sn["title"] != title:
                body = {k: sn[k] for k in ("categoryId", "tags", "defaultLanguage", "defaultAudioLanguage", "description") if k in sn}
                body["title"] = title
                yt.videos().update(part="snippet", body={"id": vid, "snippet": body}).execute()
            for _ in range(8):   # the read right after an update can still return the old snippet
                v2 = yt.videos().list(part="snippet,status", id=vid).execute()["items"][0]
                if v2["snippet"]["title"] == title:
                    break
                time.sleep(3)
            same = (v2["snippet"]["description"] == sn["description"] and v2["snippet"].get("tags") == sn.get("tags")
                    and v2["status"] == v["status"])
            rows.append({"short": f"{code}_{sid}", "id": vid, "title": v2["snippet"]["title"], "title_ok": v2["snippet"]["title"] == title,
                         "others_unchanged": same, "publishAt": v2["status"].get("publishAt"), "privacy": v2["status"]["privacyStatus"]})
            m.setdefault("youtube", {})["title"] = title
            f.write_text(json.dumps(m, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            for s in plan.get("shorts") or []:
                if s.get("id") == sid:
                    s.setdefault("youtube", {})["title"] = title
            rec = Path(ROOT) / "publish" / "done" / "iceland" / f"{num}_{code}_{sid}.json"
            if rec.exists():
                r = json.loads(rec.read_text(encoding="utf-8")); r["title"] = title
                rec.write_text(json.dumps(r, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        if not a.dry_run:
            sp.write_text(json.dumps(plan, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(json.dumps(rows, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
