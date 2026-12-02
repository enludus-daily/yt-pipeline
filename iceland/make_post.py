"""Turn one episode folder of 'Iceland Channel' (Google Drive) into an upload in publish/queue/iceland/.

usage:
  python iceland/make_post.py "<episode folder>" [--dry-run]
  e.g. python iceland/make_post.py "G:/マイドライブ/Iceland Channel/010_公開順v4_第01〜20回/001_ルーン文字って実は読めるんです_古代北欧の文字を解読してみよう__R01"

Run it where the Drive folder is synced (Google Drive for desktop). It reads, from the episode folder:
  <code>_本編.mp4        the finished video (code = the part after "__" in the folder name, e.g. R01)   [required]
  概要欄.txt           the episode's description, written from the script (1-3 short paragraphs)         [required]
  タイトル.txt         the YouTube title (one line). If missing: the folder name without number and code
  出典と編集メモ.txt    sources: only lines "name: URL" are used; lines with 候補/未使用 and bare URLs are skipped
                       (出典.txt, if present, is used as is instead)
  <code>_字幕.srt      final captions (uploaded with captions.insert). 仮字幕.srt is NOT uploaded (draft)
  サムネイル.jpg        thumbnail (thumbnails.set; a failure is only a warning)
  narration/myvoice/manifest.json   if a scene has Icelandic parts (Piper / Salka), the CC BY 4.0 credit is added
                       as the last line of the description
and writes publish/queue/iceland/<NNN>_<code>.{mp4,json,srt,jpg}. Then:
  python publish/schedule.py --channel iceland && python publish/upload_queue.py --channel iceland
"""
import argparse, json, os, re, shutil, sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "common"))
import channels  # noqa: E402

ICELANDIC_CREDIT = "アイスランド語の発音：Piper（Talrómur 音声コーパス、CC BY 4.0）https://creativecommons.org/licenses/by/4.0/"

ap = argparse.ArgumentParser(); ap.add_argument("folder"); ap.add_argument("--dry-run", action="store_true"); a = ap.parse_args()
cfg = channels.load("iceland")
ep = os.path.normpath(a.folder)
name = os.path.basename(ep)
m = re.match(r"^(\d+)_(.+?)__([A-Za-z0-9]+)$", name)
if not m:
    sys.exit(f"folder name should look like 001_<title>__R01: {name}")
num, slug_title, code = m.groups()


def read(fname):
    p = os.path.join(ep, fname)
    return open(p, encoding="utf-8-sig").read().strip() if os.path.exists(p) else None


video = os.path.join(ep, f"{code}_本編.mp4")
if not os.path.exists(video):
    sys.exit(f"finished video not found: {video}\n(files in the folder: {', '.join(sorted(os.listdir(ep)))})")
summary = read("概要欄.txt")
if not summary:
    sys.exit(f"概要欄.txt (the episode description) is missing in {ep}")
title = (read("タイトル.txt") or slug_title.replace("_", " ")).splitlines()[0].strip()

sources = read("出典.txt")  # 2026-11-30 本人：出典は回フォルダの 出典.txt に書く（これが正）
if sources is None:
    print("WARNING: 出典.txt が無いので 出典と編集メモ.txt から「名前: URL」の行だけを拾います", file=sys.stderr)
    lines = []
    for ln in (read("出典と編集メモ.txt") or "").splitlines():
        ln = ln.replace("\\&", "&").replace("\\_", "_").strip()
        if "http" not in ln or re.search(r"候補|未使用", ln):
            continue
        mm = re.match(r"^(.+?)\s*[:：]\s*(https?://\S+)$", ln)
        if mm and mm.group(2) not in "".join(lines):
            lines.append(f"・{mm.group(1).strip()}: {mm.group(2)}")
    sources = "\n".join(lines) or "（なし）"

tpl = open(channels.rel(cfg["description_template"]), encoding="utf-8").read()
desc = tpl.format(summary=summary, sources=sources, **cfg["vars"]).strip() + "\n"
# Icelandic parts read by Piper (Salka): the CC BY 4.0 credit as the last line of the description
mpath = os.path.join(ep, "narration", "myvoice", "manifest.json")
if os.path.exists(mpath) and any(s.get("segments") for s in json.load(open(mpath, encoding="utf-8"))["scenes"].values()):
    desc = desc.rstrip("\n") + "\n\n" + ICELANDIC_CREDIT + "\n"

meta = {"title": title, "description": desc}
out_dir = channels.rel(cfg["queue"]); base = os.path.join(out_dir, f"{num}_{code}")
caps = os.path.join(ep, f"{code}_字幕.srt"); thumb = os.path.join(ep, "サムネイル.jpg")
print(json.dumps(meta, ensure_ascii=False, indent=2))
print(f"video {video}\ncaptions {caps if os.path.exists(caps) else '(none: ' + code + '_字幕.srt not found)'}\nthumbnail {thumb if os.path.exists(thumb) else '(none)'}")
if a.dry_run:
    sys.exit(0)
os.makedirs(out_dir, exist_ok=True)
json.dump(meta, open(base + ".json", "w", encoding="utf-8"), ensure_ascii=False, indent=2)
shutil.copy2(video, base + ".mp4")
if os.path.exists(caps): shutil.copy2(caps, base + ".srt")
if os.path.exists(thumb): shutil.copy2(thumb, base + ".jpg")
print(f"queued: {base}.*")
