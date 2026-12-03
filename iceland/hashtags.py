"""Two hashtags at the end of a Short's YouTube title (ChatGPT writes them in scene_plan shorts[].youtube.title;
a title with fewer than two gets them here, when the shorts plan is made).

  first:  the topic, from the episode folder title and the Short's title / hook (ルーン -> #ルーン文字, 神話 -> #北欧神話, サガ / 文学 -> #サガ,
          language -> #アイスランド語, else #北欧史)
  second: #クイズ for a quiz Short (end card "答え…"), else #アイスランド
A trailing "｜アイスランドのふしぎ帖" is dropped when tags are added. Titles stay within 100 characters (the title text is shortened, never the tags)."""
from __future__ import annotations

import re

TOPICS = [
    ("#ルーン文字", r"ルーン"),
    ("#北欧神話", r"神話|オーディン|ラグナロク|ユグドラシル|巫女の予言|竜を倒した"),
    ("#サガ", r"サガ|文学|写本|グレティル|エギル|ニャール|古事記|平家物語|物語"),
    ("#アイスランド語", r"アイスランド語|発音|Þ|文字|読め|読ん|地名|自己紹介|言葉|言語|外来語|名前|名字|文章"),
]
MAX = 100


SUFFIX = re.compile(r"\s*[｜|]\s*アイスランドのふしぎ帖\s*$")


def tags_for(folder_title: str, short: dict) -> list[str]:
    text = folder_title + " " + str((short.get("youtube") or {}).get("title", "")) + " " + str(short.get("hook", ""))
    # ルーン anywhere wins; otherwise the episode's own topic (folder title) before what one Short mentions
    first = ("#ルーン文字" if "ルーン" in text else
             next((t for t, rx in TOPICS if re.search(rx, folder_title)), None) or
             next((t for t, rx in TOPICS if re.search(rx, text)), "#北欧史"))
    quiz = str(short.get("end_card", "")).startswith("答え")
    return [first, "#クイズ" if quiz else "#アイスランド"]


def with_hashtags(title: str, folder_title: str, short: dict) -> str:
    have = re.findall(r"#\S+", title)
    if len(have) >= 2:
        return title
    add = [t for t in tags_for(folder_title, short) if t not in have]
    if len(have) + len(add) > 2:
        add = add[:2 - len(have)]
    if not add:
        return title
    tail = " " + " ".join(add)
    body = SUFFIX.sub("", title).rstrip()      # the channel name is not repeated in a Short title (tags instead)
    if len(body) + len(tail) > MAX:
        body = body[:MAX - len(tail) - 1].rstrip() + "…"
    return body + tail


def folder_title(folder_name: str) -> str:
    """'010_ルーン文字はなぜ…__002' -> 'ルーン文字はなぜ…'"""
    return folder_name.split("_", 1)[-1].rsplit("__", 1)[0]
