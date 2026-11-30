"""One-time move to per-channel tokens (2026-11-30). Safe to run more than once. Run on the uploading computer.

  python tools/migrate_tokens.py            # report + backup + copy
  python tools/migrate_tokens.py --check    # report only, change nothing

1. Reports every token-like file it finds (.cache/*.json, .cache/tokens/*.json, token.json in the repo root).
2. Backs up the old token .cache/youtube-token.json to .cache/backup/youtube-token.<time>.json (never deleted).
3. Copies it (does NOT move it) to .cache/tokens/enludus-apps.json, so the default channel keeps posting
   with exactly the same sign-in. The old file stays where it was as a second copy.
Nothing is printed from inside the tokens (no access/refresh tokens), only file names, sizes and scopes.
"""
import glob, json, os, shutil, sys, time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "common"))
import channels  # noqa: E402

check = "--check" in sys.argv
cache = os.path.join(ROOT, ".cache")
found = sorted(set(glob.glob(os.path.join(cache, "*.json")) + glob.glob(os.path.join(cache, "tokens", "*.json"))
                   + glob.glob(os.path.join(ROOT, "token*.json"))))
print("token-like files:")
for f in found:
    if os.path.basename(f) == "client_secret.json":
        print(f"  {os.path.relpath(f, ROOT)}  (OAuth client, shared by all channels)"); continue
    try:
        d = json.load(open(f)); scopes = d.get("scopes") or d.get("scope")
    except Exception:
        scopes = "?"
    print(f"  {os.path.relpath(f, ROOT)}  {os.path.getsize(f)} bytes  scopes={scopes}  modified={time.strftime('%Y-%m-%d %H:%M', time.localtime(os.path.getmtime(f)))}")

cfg = channels.load(channels.DEFAULT)
legacy = channels.rel(cfg["legacy_token"]); new = os.path.join(channels.TOKEN_DIR, f"{channels.DEFAULT}.json")
print(f"default channel '{channels.DEFAULT}' currently reads: {os.path.relpath(channels.token_path(cfg), ROOT)}")
if check:
    sys.exit(0)
if not os.path.exists(legacy):
    sys.exit(f"old token not found ({legacy}); nothing to migrate")
bak_dir = os.path.join(cache, "backup"); os.makedirs(bak_dir, exist_ok=True)
bak = os.path.join(bak_dir, f"youtube-token.{time.strftime('%Y%m%d-%H%M%S')}.json")
shutil.copy2(legacy, bak)
print(f"backup: {os.path.relpath(bak, ROOT)}")
if os.path.exists(new):
    print(f"{os.path.relpath(new, ROOT)} already exists; left as is")
else:
    os.makedirs(channels.TOKEN_DIR, exist_ok=True)
    shutil.copy2(legacy, new)
    print(f"copied to {os.path.relpath(new, ROOT)} (the old file is kept)")
print(f"default channel now reads: {os.path.relpath(channels.token_path(cfg), ROOT)}")
