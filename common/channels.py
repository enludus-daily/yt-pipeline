"""Per-channel settings and tokens (2026-11-30: a second channel, "iceland", under the same Google account).

Settings: config/channels/<key>.json (scopes, queue, schedule rules, defaults for the metadata, description template).
Tokens:   .cache/tokens/<key>.json  (git-ignored, like everything in .cache/). One file per channel, so signing in to
          one channel never overwrites another channel's token.

DEFAULT is the channel used when --channel is not given. It is the channel we have always posted to, so every
command keeps working as before. Until tools/migrate_tokens.py has copied its old token to .cache/tokens/, the
default channel still reads its token from the old place (.cache/youtube-token.json) — so pulling this code on
the uploading computer does not stop the uploads.
"""
import glob
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONFIG_DIR = os.path.join(ROOT, "config", "channels")
TOKEN_DIR = os.path.join(ROOT, ".cache", "tokens")
DEFAULT = "enludus-apps"


def keys():
    return sorted(os.path.basename(p)[:-5] for p in glob.glob(os.path.join(CONFIG_DIR, "*.json")))


def load(key=None):
    key = key or DEFAULT
    path = os.path.join(CONFIG_DIR, f"{key}.json")
    if not os.path.exists(path):
        sys.exit(f"unknown channel '{key}' (known: {', '.join(keys())})")
    with open(path, encoding="utf-8") as f:
        cfg = json.load(f)
    cfg["key"] = key
    return cfg


def rel(path):
    """Repo-relative path from the config ("/" separators) to a real path on this OS (Windows too)."""
    return os.path.normpath(path if os.path.isabs(path) else os.path.join(ROOT, *path.split("/")))


def token_path(cfg, for_write=False):
    """Where this channel's token lives. YT_TOKEN still overrides (as before) for the default channel only."""
    new = os.path.join(TOKEN_DIR, f"{cfg['key']}.json")
    if cfg["key"] == DEFAULT and os.environ.get("YT_TOKEN"):
        return os.environ["YT_TOKEN"]
    if for_write or os.path.exists(new):
        return new
    legacy = cfg.get("legacy_token")
    if legacy and os.path.exists(rel(legacy)):
        return rel(legacy)
    return new


def apply_defaults(meta, cfg):
    """Channel defaults fill in what a video's metadata leaves out. Tags are merged (video's own first)."""
    out = dict(cfg.get("defaults", {}))
    out.update({k: v for k, v in meta.items() if v is not None})
    tags = list(meta.get("tags") or [])
    for t in cfg.get("defaults", {}).get("tags", []):
        # YouTube's limit is 500 characters in total (each tag counted with 2 extra); skip defaults that don't fit
        if t not in tags and sum(len(x) + 2 for x in tags) + len(t) + 2 <= 500:
            tags.append(t)
    out["tags"] = tags
    return out
