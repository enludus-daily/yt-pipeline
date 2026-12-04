"""Replace an uploaded Short with a fixed build: remake its mp4, upload it with the same title / description / tags /
publishAt, then delete the old video. YouTube cannot swap the file of an uploaded video.

usage:
  python iceland/reupload_short.py --channel iceland --expect UCkqEt8iVfqKm3O92cLzewfg "<episode folder>" S4 [S2 ...] [--dry-run]

For each Short: the old video must belong to --expect and be private with a publishAt (never deletes a public one).
shorts/<code>_<sid>.mp4 is remade (make_shorts.py --only; the json keeps its YouTube fields), the new video is
uploaded and read back (same channel, private, the publish time), then the old one is deleted and read back (gone).
shorts/<code>_<sid>.json gets the new youtube_url (the old one under "replaced"); output/uploads.jsonl gets the
upload line. The related video of a Short is set by hand in Studio: the new one shows up again in 進行表.

A public Short that got no views (one sid at a time): --keep-old-private makes the old video private instead of
deleting it, --publish-at a new time (ISO with offset), --title a new title, --hook a new hook text (the first frame
changes; written to shorts/plan.json)."""
import argparse, datetime as dt, json, os, subprocess, sys, time
from pathlib import Path

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "common"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import channels, upload  # noqa: E402
from short_links import short_id  # noqa: E402

RENDER_PY = Path.home() / "voice-clone" / "Style-Bert-VITS2" / "venv" / "Scripts" / "python.exe"
JST = dt.timezone(dt.timedelta(hours=9))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--channel", required=True); ap.add_argument("--expect", required=True)
    ap.add_argument("folder"); ap.add_argument("sids", nargs="+"); ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--keep-old-private", action="store_true"); ap.add_argument("--publish-at"); ap.add_argument("--title")
    ap.add_argument("--hook")
    a = ap.parse_args()
    if (a.keep_old_private or a.publish_at or a.title or a.hook) and len(a.sids) != 1:
        sys.exit("--keep-old-private / --publish-at / --title / --hook: one Short at a time")
    ep = Path(a.folder)
    code = ep.name.rsplit("__", 1)[-1]
    num = ep.name.split("_", 1)[0]
    cfg = channels.load(a.channel)
    yt = upload.youtube(cfg)
    me = yt.channels().list(part="snippet", mine=True).execute()["items"]
    if [c["id"] for c in me] != [a.expect]:
        sys.exit(f"STOP: the token posts to {[(c['id'], c['snippet']['title']) for c in me]}, not {a.expect}")
    print(f"channel OK: {me[0]['snippet']['title']} ({a.expect})", flush=True)
    from googleapiclient.http import MediaFileUpload
    out = []
    for sid in a.sids:
        name = f"{code}_{sid}"
        mf = ep / "shorts" / f"{name}.json"
        meta = json.loads(mf.read_text(encoding="utf-8"))
        old = short_id(meta["youtube_url"])
        v = yt.videos().list(part="snippet,status", id=old).execute()["items"][0]
        sn, st = v["snippet"], v["status"]
        if sn["channelId"] != a.expect:
            sys.exit(f"STOP: {name} {old} belongs to {sn['channelId']}")
        if not a.keep_old_private and (st["privacyStatus"] != "private" or not st.get("publishAt")):
            sys.exit(f"STOP: {name} {old} is not a private scheduled video (a public one: --keep-old-private): {st}")
        at = (dt.datetime.fromisoformat(a.publish_at).astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
              if a.publish_at else st.get("publishAt"))
        if not at or at <= dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"):
            sys.exit(f"STOP: the publish time {at} is not in the future")
        title = a.title or sn["title"]
        if st["privacyStatus"] == "public" and title == sn["title"] and not a.hook:
            sys.exit(f"STOP: {name} is public: re-upload it only with a new --title or --hook (never the same content again)")
        print(f"{name}: old {old} ({st['privacyStatus']}) -> new at {at} title {title!r}" + (f" hook {a.hook!r}" if a.hook else ""), flush=True)
        if a.dry_run:
            continue
        # remake the mp4 (the json written by make_shorts is put back: it carries the uploaded YouTube fields)
        if a.hook:
            pp = ep / "shorts" / "plan.json"
            plan = json.loads(pp.read_text(encoding="utf-8"))
            for x in plan["shorts"]:
                if x["id"] == name:
                    x["hook"] = a.hook
            pp.write_text(json.dumps(plan, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        r = subprocess.run([str(RENDER_PY), "-X", "utf8", os.path.join(ROOT, "iceland", "make_shorts.py"), str(ep), "--only", name],
                           capture_output=True, text=True, encoding="utf-8", errors="replace")
        res = [json.loads(l) for l in r.stdout.splitlines() if l.strip().startswith('{"id"')]
        if r.returncode or not res:
            mf.write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            sys.exit(f"STOP: make_shorts failed for {name}: {(r.stdout + r.stderr)[-500:]}")
        x = res[0]
        bb = x.get("text_bbox")
        if not 20 <= x["duration_sec"] <= 40 or (bb and (bb[2] > 930 or bb[3] > 1570)):
            mf.write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            sys.exit(f"STOP: remade {name} fails the checks: {x['duration_sec']}s bbox {bb}")
        meta["duration_sec"] = x["duration_sec"]
        mf.write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        body = {"snippet": {**{k: sn[k] for k in ("description", "tags", "categoryId", "defaultLanguage", "defaultAudioLanguage") if k in sn},
                            "title": title},
                "status": {"privacyStatus": "private", "publishAt": at,
                           "selfDeclaredMadeForKids": st.get("selfDeclaredMadeForKids", st.get("madeForKids", False)),
                           **({"containsSyntheticMedia": st["containsSyntheticMedia"]} if "containsSyntheticMedia" in st else {})}}
        media = MediaFileUpload(str(ep / "shorts" / f"{name}.mp4"), mimetype="video/mp4", chunksize=8 * 1024 * 1024, resumable=True)
        req = yt.videos().insert(part="snippet,status", body=body, media_body=media, notifySubscribers=False)
        resp = None
        while resp is None:
            _, resp = req.next_chunk()
        new = resp["id"]
        upload.log({"channel": cfg["key"], "channelId": resp["snippet"].get("channelId"), "video": f"{num}_{name}.mp4", "id": new,
                    "title": title, "privacy": resp["status"].get("privacyStatus"), "publishAt": resp["status"].get("publishAt"),
                    "replaces": old})
        n = yt.videos().list(part="snippet,status", id=new).execute()["items"][0]
        if n["snippet"]["channelId"] != a.expect or n["status"]["privacyStatus"] != "private" or n["status"].get("publishAt") != at:
            sys.exit(f"STOP: new upload {new} does not read back as expected: {n['status']} (old {old} kept)")
        meta.setdefault("replaced", []).append({"youtube_url": meta["youtube_url"], "publish_at": meta.get("publish_at"),
                                                "how": "made private" if a.keep_old_private else "deleted"})
        meta["youtube_url"] = f"https://youtube.com/shorts/{new}"
        meta.setdefault("youtube", {})["title"] = title
        meta["publish_at"] = dt.datetime.fromisoformat(at.replace("Z", "+00:00")).astimezone(JST).isoformat()
        mf.write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        if a.keep_old_private:
            ost = {k: st[k] for k in ("embeddable", "license", "publicStatsViewable", "selfDeclaredMadeForKids", "containsSyntheticMedia") if k in st}
            yt.videos().update(part="status", body={"id": old, "status": {**ost, "privacyStatus": "private"}}).execute()
            done = yt.videos().list(part="status", id=old).execute()["items"][0]["status"]["privacyStatus"] == "private"
        else:
            yt.videos().delete(id=old).execute()
            done = False
            for _ in range(6):
                if not yt.videos().list(part="id", id=old).execute()["items"]:
                    done = True; break
                time.sleep(3)
        out.append({"short": name, "old": old, "new": new, "publishAt": at, "title": n["snippet"]["title"],
                    ("old_private" if a.keep_old_private else "old_deleted"): done, "duration_sec": x["duration_sec"]})
        print(json.dumps(out[-1], ensure_ascii=False), flush=True)
    print(json.dumps(out, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
