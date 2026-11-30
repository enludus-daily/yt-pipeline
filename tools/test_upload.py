"""Check that a channel's token posts to the right channel: upload a 3-second dummy video as PRIVATE,
compare the channel it landed on with channels.list(mine=true), then delete it.

usage: python tools/test_upload.py --channel iceland [--keep]

Needs a token with youtube.force-ssl (to read the channel and to delete). The default channel's token is
upload-only, so this tool refuses it (it would leave a private dummy video behind).
"""
import argparse, json, os, sys, tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "common"))
import channels  # noqa: E402
import upload as up  # noqa: E402

ap = argparse.ArgumentParser(); ap.add_argument("--channel", required=True); ap.add_argument("--keep", action="store_true"); a = ap.parse_args()
cfg = channels.load(a.channel)
if not any(s.endswith(("youtube.force-ssl", "/youtube")) for s in cfg["scopes"]):
    sys.exit(f"channel '{a.channel}' has an upload-only token; it can't check or delete. Use --whoami instead.")
mine = up.whoami(cfg)
meta = {"title": "テスト投稿（すぐ削除します）", "description": "API の接続テスト。非公開のまま削除します。",
        "privacyStatus": "private", "tags": [], "containsSyntheticMedia": False}
mp = os.path.join(tempfile.mkdtemp(), "test.json"); json.dump(meta, open(mp, "w", encoding="utf-8"), ensure_ascii=False)
r = up.upload(os.path.join(ROOT, "tools", "assets", "dummy-3s.mp4"), mp, cfg)
vid, cid = r["id"], r.get("snippet", {}).get("channelId")
ok = any(cid == m[1] for m in mine)
print(f"test video {vid} landed on channel {r['snippet'].get('channelTitle')} ({cid}) -> {'OK, same as channels.list' if ok else 'MISMATCH'}")
print(f"privacy={r['status'].get('privacyStatus')}")
if a.keep:
    print("kept (--keep). Delete it later: python common/upload.py --delete", vid, "--channel", a.channel)
else:
    up.youtube(cfg).videos().delete(id=vid).execute()
    print(f"deleted {vid}")
    up.log({"channel": cfg["key"], "deleted": vid, "note": "test upload"})
sys.exit(0 if ok else 1)
