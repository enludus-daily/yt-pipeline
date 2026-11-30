"""Upload every video in a channel's queue (<name>.mp4 + <name>.json, optional <name>.srt / <name>.jpg|.png)
with common/upload.py, then move the files to the channel's done/ folder. Run on the computer that holds the tokens.

usage: python publish/upload_queue.py [--channel KEY] [--dry-run]

Queues: config/channels/<key>.json "queue" — enludus-apps (default): publish/queue/ (as before),
        iceland: publish/queue/iceland/. done/ is next to the queue (publish/done/, publish/done/iceland/).
A <name>.srt next to the video is uploaded as captions, a <name>.jpg/.png as the thumbnail
(or set "captions"/"thumbnail" in the .json).
"""
import argparse, glob, os, shutil, subprocess, sys
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "common"))
import channels  # noqa: E402

ap = argparse.ArgumentParser(); ap.add_argument("--channel"); ap.add_argument("--dry-run", action="store_true"); a = ap.parse_args()
cfg = channels.load(a.channel)
Q = channels.rel(cfg["queue"])
DONE = channels.rel(cfg.get("done") or cfg["queue"].replace("queue", "done", 1))
os.makedirs(DONE, exist_ok=True)
for mp4 in sorted(glob.glob(os.path.join(Q, "*.mp4"))):
    base = mp4[:-4]; meta = base + ".json"
    if not os.path.exists(meta):
        print(f"skip (no metadata): {mp4}"); continue
    extras = []
    if os.path.exists(base + ".srt"): extras += ["--captions", base + ".srt"]
    for ext in (".jpg", ".jpeg", ".png"):
        if os.path.exists(base + ext): extras += ["--thumbnail", base + ext]; break
    args = [sys.executable, os.path.join(ROOT, "common", "upload.py"), mp4, meta] + extras \
        + (["--channel", a.channel] if a.channel else []) + (["--dry-run"] if a.dry_run else [])
    print("$", " ".join(os.path.relpath(x, ROOT) if x.startswith(ROOT) else x for x in args[1:]))
    subprocess.run(args, check=True)
    if not a.dry_run:
        for f in [mp4, meta] + [x for x in extras if x.startswith(Q)]:
            shutil.move(f, os.path.join(DONE, os.path.basename(f)))
