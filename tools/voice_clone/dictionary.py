"""AivisSpeech user dictionary for the narration (Drive voice/dictionary.json is the exported copy).

    python dict_tool.py add            # register WORDS (accent taken from the engine's own reading of the kana)
    python dict_tool.py check "text"   # show how the engine reads a text
    python dict_tool.py export         # write the dictionary to Drive voice/dictionary.json
"""
import json
import re
import sys
import unicodedata

import requests

B = "http://127.0.0.1:10101"
DRIVE_DICT = r"G:\マイドライブ\Iceland Channel\000_共通素材\voice\dictionary.json"
TEXT_RULES = DRIVE_DICT.replace("dictionary.json", "text_rules.json")
STYLE = 1602557792

# surface, reading (hiragana or katakana), word type
WORDS = [
    ("千年前", "せんねんまえ", "COMMON_NOUN"),
    ("古フサルク", "こフサルク", "PROPER_NOUN"),
    ("新フサルク", "しんフサルク", "PROPER_NOUN"),
    ("転写", "てんしゃ", "COMMON_NOUN"),
    ("字形", "じけい", "COMMON_NOUN"),
    ("碑文", "ひぶん", "COMMON_NOUN"),
    ("語彙", "ごい", "COMMON_NOUN"),
    ("長枝型", "ちょうしがた", "COMMON_NOUN"),
    ("綴り", "つづり", "COMMON_NOUN"),
    ("近似", "きんじ", "COMMON_NOUN"),
    ("ヴァイキング", "ヴァイキング", "PROPER_NOUN"),   # accent set to 1 by hand afterwards (ヴァ'イキング)
]
# Þ / Ð cannot be fixed here: the engine drops them before the dictionary -> Drive voice/text_rules.json


def kata(s: str) -> str:
    return "".join(chr(ord(c) + 0x60) if "ぁ" <= c <= "ゖ" else c for c in s)


def clean_yomi(s: str) -> str:
    """Reading as written in 読み注意.txt -> what the engine accepts: notes in brackets such as （近似） / (approx.)
    / 【…】 / ［…］ are dropped, and half- or full-width spaces are closed up."""
    s = re.sub(r"[（(【\[［〔][^）)】\]］〕]*[）)】\]］〕]", "", s)
    return re.sub(r"[\s　]+", "", s)


def reading(text: str):
    q = requests.post(B + "/audio_query", params={"text": text, "speaker": STYLE}).json()
    return [("".join(m["text"] for m in ap["moras"]), ap["accent"]) for ap in q["accent_phrases"]]


def nk(s: str) -> str:
    return unicodedata.normalize("NFKC", s)


def space_rule(spaced: str, compact: str):
    """The engine never matches a dictionary surface that contains spaces -> the surface is registered without them,
    and text_rules.json closes up the spaces in the narration text before synthesis (the script is not changed)."""
    rules = json.load(open(TEXT_RULES, encoding="utf-8"))
    pat = r"\s*".join(re.escape(part) for part in spaced.split())
    if not any(r["pattern"] == pat for r in rules["rules"]):
        rules["rules"].append({"pattern": pat, "replace": compact, "why": "dictionary word with spaces"})
        with open(TEXT_RULES, "w", encoding="utf-8") as f:
            json.dump(rules, f, ensure_ascii=False, indent=1)
        print(f"  text rule: {spaced!r} -> {compact!r}")


def add(words):
    have = {nk(w["surface"]): (u, w) for u, w in requests.get(B + "/user_dict").json().items()}
    for surface, yomi, wtype in words:
        if re.search(r"\s", surface):
            compact = re.sub(r"\s+", "", surface)
            space_rule(surface, compact)
            surface = compact
        k = kata(clean_yomi(yomi))
        if not k:
            print(f"{surface}: empty reading after cleaning {yomi!r}, skipped"); continue
        aps = reading(k)                    # engine's own accent for the plain reading
        accent = aps[0][1] if len(aps) == 1 else 0
        params = {"surface": surface, "pronunciation": k, "accent_type": accent, "word_type": wtype, "priority": 8}
        # the engine rewrites stored surfaces (e.g. "to" -> "トゥー"), so an entry with the same reading is the same word
        same = have.get(nk(surface)) or next(((u, w) for u, w in have.values() if w["pronunciation"] == k), None)
        if same:
            r = requests.put(f"{B}/user_dict_word/{same[0]}", params=params)
        else:
            r = requests.post(B + "/user_dict_word", params=params)
        print(f"{surface} -> {k} (accent {accent}) {r.status_code} {'' if r.ok else r.text[:200]}")


def export():
    d = requests.get(B + "/user_dict").json()
    with open(DRIVE_DICT, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False, indent=1)
    print(f"{len(d)} words -> {DRIVE_DICT}")


if __name__ == "__main__":
    cmd = sys.argv[1]
    if cmd == "add":
        extra = json.loads(sys.argv[2]) if len(sys.argv) > 2 else None
        add([tuple(x) for x in extra] if extra else WORDS)
    elif cmd == "check":
        for t in sys.argv[2:]:
            print(t, "->", " | ".join(f"{m}({a})" for m, a in reading(t)))
    elif cmd == "export":
        export()
