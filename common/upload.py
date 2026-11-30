"""Upload one video to one of our YouTube channels (YouTube Data API v3).

usage:
  python common/upload.py <video.mp4> <meta.json> [--channel KEY] [--captions x.srt] [--thumbnail x.jpg] [--dry-run]
  python common/upload.py --auth --channel KEY [--no-browser]   # sign in once for that channel and save its token
  python common/upload.py --whoami --channel KEY                # which channel does this token post to?
  python common/upload.py --attach VIDEO_ID --channel KEY [--captions x.srt] [--thumbnail x.jpg]   # retry extras
  python common/upload.py --delete VIDEO_ID --channel KEY       # needs a token with youtube.force-ssl (iceland)

--channel: a key from config/channels/ (enludus-apps, iceland). Without it: enludus-apps, the channel we have
always posted to, with the same settings as before (see common/channels.py).

meta.json (see examples/): title, description, tags[], categoryId, privacyStatus (private/unlisted/public),
  publishAt (optional, RFC3339; needs privacyStatus "private"), madeForKids (bool),
  containsSyntheticMedia (bool: realistic altered/synthetic content), defaultLanguage, defaultAudioLanguage,
  captions (optional .srt path, relative to the meta file), thumbnail (optional image path, relative to the meta file).
  Anything left out comes from the channel's "defaults" (config/channels/<key>.json).

Captions (captions.insert) and the thumbnail (thumbnails.set) are extras: if one fails (a new channel can't set
custom thumbnails until its phone number is verified), the upload still counts, a warning is printed and logged,
and --attach VIDEO_ID retries them later.

privacyStatus is honoured as is. YouTube confirmed on 2026-11-11 (reply to our audit form) that videos uploaded
via the API are NOT automatically made private.

Files (never commit them; .cache/ is git-ignored):
  .cache/client_secret.json      OAuth client (Desktop app), shared by all channels
  .cache/tokens/<channel>.json   one token per channel (the default channel falls back to .cache/youtube-token.json)
"""
import argparse
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import channels  # noqa: E402

ROOT = channels.ROOT
CLIENT = os.environ.get("YT_CLIENT_SECRET", os.path.join(ROOT, ".cache", "client_secret.json"))
LOG = os.path.join(ROOT, "output", "uploads.jsonl")


def credentials(cfg, no_browser=False, force=False):
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    from google_auth_oauthlib.flow import InstalledAppFlow

    scopes = cfg["scopes"]
    token = channels.token_path(cfg)
    creds = None
    if os.path.exists(token) and not force:
        creds = Credentials.from_authorized_user_file(token, scopes)
    if creds and creds.valid:
        return creds
    if creds and creds.expired and creds.refresh_token:
        creds.refresh(Request())
    else:
        if not force:
            sys.exit(f"no token for channel '{cfg['key']}' ({token}). Sign in first: python common/upload.py --auth --channel {cfg['key']}")
        if not os.path.exists(CLIENT):
            sys.exit(f"OAuth client not found: {CLIENT} (download it from Google Cloud Console > Credentials)")
        flow = InstalledAppFlow.from_client_secrets_file(CLIENT, scopes)
        print(f"Signing in for channel '{cfg['key']}' ({cfg.get('title_hint', '')}). "
              f"On Google's screen, pick the account, then the channel '{cfg.get('title_hint', cfg['key'])}'.")
        if no_browser:
            # For a machine without a browser: open the URL elsewhere, then paste the
            # address the browser lands on (http://localhost:8080/?code=...), even if the page fails to load.
            os.environ.setdefault("OAUTHLIB_INSECURE_TRANSPORT", "1")
            flow.redirect_uri = "http://localhost:8080/"
            url, _ = flow.authorization_url(access_type="offline", prompt="consent select_account")
            print("Open this URL, then paste the final address:\n" + url)
            flow.fetch_token(authorization_response=input("> ").strip())
            creds = flow.credentials
        else:
            creds = flow.run_local_server(port=0, access_type="offline", prompt="consent select_account")
        token = channels.token_path(cfg, for_write=True)  # a new sign-in always goes to .cache/tokens/<key>.json
    os.makedirs(os.path.dirname(token), exist_ok=True)
    with open(token, "w") as f:
        f.write(creds.to_json())
    return creds


def youtube(cfg):
    from googleapiclient.discovery import build
    return build("youtube", "v3", credentials=credentials(cfg))


def body_from(meta):
    for key in ("title", "description"):
        if not meta.get(key):
            sys.exit(f"meta.json: '{key}' is required")
    if len(meta["title"]) > 100:
        sys.exit(f"meta.json: title is {len(meta['title'])} characters (max 100)")
    if len(meta["description"].encode("utf-8")) > 5000:
        sys.exit("meta.json: description is over 5000 bytes")
    if any(c in meta["title"] + meta["description"] for c in "<>"):
        sys.exit("meta.json: '<' and '>' are not allowed in title or description")
    tags = meta.get("tags", [])
    if sum(len(t) + 2 for t in tags) > 500:
        sys.exit("meta.json: tags are over 500 characters in total")
    status = {
        "privacyStatus": meta.get("privacyStatus", "private"),
        "selfDeclaredMadeForKids": bool(meta.get("madeForKids", False)),
        "containsSyntheticMedia": bool(meta.get("containsSyntheticMedia", False)),
    }
    if meta.get("publishAt"):
        if status["privacyStatus"] != "private":
            sys.exit("meta.json: publishAt needs privacyStatus 'private'")
        status["publishAt"] = meta["publishAt"]
    snippet = {
        "title": meta["title"],
        "description": meta["description"],
        "tags": tags,
        "categoryId": str(meta.get("categoryId", "20")),
        "defaultLanguage": meta.get("defaultLanguage", "en"),
        "defaultAudioLanguage": meta.get("defaultAudioLanguage", "en"),
    }
    return {"snippet": snippet, "status": status}


def log(entry):
    os.makedirs(os.path.dirname(LOG), exist_ok=True)
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(json.dumps({"time": time.strftime("%Y-%m-%dT%H:%M:%S%z"), **entry}, ensure_ascii=False) + "\n")


def attach(yt, cfg, vid, captions=None, thumbnail=None):
    """Captions and thumbnail. Failures are warnings: the video is already up, so we never fail the whole post."""
    from googleapiclient.errors import HttpError
    from googleapiclient.http import MediaFileUpload
    warnings = []
    if captions:
        cap = cfg.get("captions", {})
        try:
            yt.captions().insert(
                part="snippet",
                body={"snippet": {"videoId": vid, "language": cap.get("language", "en"), "name": cap.get("name", ""), "isDraft": False}},
                media_body=MediaFileUpload(captions, mimetype="application/octet-stream", resumable=False),
            ).execute()
            print(f"captions: {os.path.basename(captions)} ({cap.get('language', 'en')})")
        except HttpError as e:
            warnings.append(f"captions failed ({e.resp.status}): {e._get_reason() if hasattr(e, '_get_reason') else e}")
    if thumbnail:
        try:
            mime = "image/png" if thumbnail.lower().endswith(".png") else "image/jpeg"
            yt.thumbnails().set(videoId=vid, media_body=MediaFileUpload(thumbnail, mimetype=mime)).execute()
            print(f"thumbnail: {os.path.basename(thumbnail)}")
        except HttpError as e:
            hint = " (a new channel needs phone verification at https://www.youtube.com/verify before custom thumbnails)" if e.resp.status == 403 else ""
            warnings.append(f"thumbnail failed ({e.resp.status}){hint}: {e._get_reason() if hasattr(e, '_get_reason') else e}")
    for w in warnings:
        print(f"WARNING: {w}  -> retry later: python common/upload.py --attach {vid} --channel {cfg['key']} ...", file=sys.stderr)
        log({"channel": cfg["key"], "id": vid, "warning": w})
    return warnings


def extra_path(meta_path, meta, key, cli):
    p = cli or meta.get(key)
    if not p:
        return None
    p = p if os.path.isabs(p) else os.path.join(os.path.dirname(os.path.abspath(meta_path)), p)
    if not os.path.exists(p):
        print(f"WARNING: {key} not found, skipped: {p}", file=sys.stderr)
        return None
    return p


def upload(video, meta_path, cfg, dry_run=False, captions=None, thumbnail=None):
    with open(meta_path, encoding="utf-8") as f:
        meta = channels.apply_defaults(json.load(f), cfg)
    body = body_from(meta)
    if not os.path.exists(video):
        sys.exit(f"video not found: {video}")
    captions = extra_path(meta_path, meta, "captions", captions)
    thumbnail = extra_path(meta_path, meta, "thumbnail", thumbnail)
    if dry_run:
        print(json.dumps(body, ensure_ascii=False, indent=2))
        print(f"OK (dry run): channel={cfg['key']} token={channels.token_path(cfg)} video={video} captions={captions} thumbnail={thumbnail}")
        return None
    from googleapiclient.errors import HttpError
    from googleapiclient.http import MediaFileUpload

    yt = youtube(cfg)
    media = MediaFileUpload(video, mimetype="video/mp4", chunksize=8 * 1024 * 1024, resumable=True)
    req = yt.videos().insert(part="snippet,status", body=body, media_body=media, notifySubscribers=True)
    response, tries = None, 0
    while response is None:
        try:
            progress, response = req.next_chunk()
            if progress:
                print(f"uploading {int(progress.progress() * 100)}%")
        except HttpError as e:
            if e.resp.status in (500, 502, 503, 504) and tries < 5:
                tries += 1
                time.sleep(2 ** tries)
                continue
            raise
    vid = response["id"]
    st, sn = response.get("status", {}), response.get("snippet", {})
    print(f"uploaded: https://youtu.be/{vid}  channel={sn.get('channelTitle')} ({sn.get('channelId')})  "
          f"privacy={st.get('privacyStatus')}  publishAt={st.get('publishAt')}  upload={st.get('uploadStatus')}")
    log({"channel": cfg["key"], "channelId": sn.get("channelId"), "video": os.path.basename(video), "id": vid,
         "title": meta["title"], "privacy": st.get("privacyStatus"), "publishAt": st.get("publishAt")})
    attach(yt, cfg, vid, captions, thumbnail)
    return response


def whoami(cfg):
    """channels.list(mine=true). Needs a token with youtube.readonly/youtube/force-ssl. An upload-only token
    (the default channel) can't call it, so for that one we show the channel of its last upload (public oEmbed)."""
    from googleapiclient.errors import HttpError
    token = channels.token_path(cfg)
    try:
        r = youtube(cfg).channels().list(part="id,snippet", mine=True).execute()
        for it in r.get("items", []):
            print(f"{cfg['key']}: {it['snippet']['title']}  id={it['id']}  (channels.list, token {token})")
        return [(it["snippet"]["title"], it["id"]) for it in r.get("items", [])]
    except HttpError as e:
        if e.resp.status != 403:
            raise
        print(f"{cfg['key']}: this token can only upload (scope youtube.upload), so channels.list is not allowed. "
              f"Checking the channel of its last upload instead.")
    import urllib.request
    ups = []
    if os.path.exists(LOG):
        for line in open(LOG, encoding="utf-8"):
            e = json.loads(line)
            if e.get("id") and not e.get("warning") and e.get("channel", channels.DEFAULT) == cfg["key"]:
                ups.append(e)
    # newest first; scheduled/private videos are invisible to oEmbed, so walk back to the newest public one
    for e in reversed(ups[-30:]):
        url = "https://www.youtube.com/oembed?format=json&url=https://www.youtube.com/watch?v=" + e["id"]
        try:
            o = json.load(urllib.request.urlopen(url, timeout=15))
        except Exception:
            continue
        cid = ""
        try:  # the channel page carries its UC... id
            import re
            req = urllib.request.Request(o.get("author_url", ""), headers={"User-Agent": "Mozilla/5.0", "Accept-Language": "en"})
            m = re.search(r'"(?:externalId|channelId)":"(UC[\w-]{22})"', urllib.request.urlopen(req, timeout=15).read().decode("utf-8", "ignore"))
            cid = m.group(1) if m else ""
        except Exception:
            pass
        print(f"{cfg['key']}: {o.get('author_name')}  id={cid or '?'}  {o.get('author_url')}  "
              f"(channel of upload {e['id']} '{e.get('title')}', made with token {token})")
        return [(o.get("author_name"), cid or o.get("author_url"))]
    print("  no public upload of this channel found in output/uploads.jsonl")
    return []


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("video", nargs="?")
    ap.add_argument("meta", nargs="?")
    ap.add_argument("--channel", default=None, help=f"channel key ({', '.join(channels.keys())}); default {channels.DEFAULT}")
    ap.add_argument("--captions")
    ap.add_argument("--thumbnail")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--auth", action="store_true", help="sign in for --channel and save its token, then exit")
    ap.add_argument("--no-browser", action="store_true")
    ap.add_argument("--whoami", action="store_true")
    ap.add_argument("--attach", metavar="VIDEO_ID")
    ap.add_argument("--delete", metavar="VIDEO_ID")
    a = ap.parse_args()
    cfg = channels.load(a.channel)
    if a.auth:
        if not a.channel:
            sys.exit("--auth needs --channel (so one channel's sign-in never overwrites another's token)")
        credentials(cfg, no_browser=a.no_browser, force=True)
        print(f"saved token: {channels.token_path(cfg, for_write=True)}")
        whoami(cfg)
    elif a.whoami:
        whoami(cfg)
    elif a.attach:
        attach(youtube(cfg), cfg, a.attach, a.captions, a.thumbnail)
    elif a.delete:
        youtube(cfg).videos().delete(id=a.delete).execute()
        print(f"deleted {a.delete} from channel {cfg['key']}")
        log({"channel": cfg["key"], "deleted": a.delete})
    elif a.video and a.meta:
        upload(a.video, a.meta, cfg, a.dry_run, a.captions, a.thumbnail)
    else:
        ap.print_help()
