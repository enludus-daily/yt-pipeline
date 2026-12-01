"""AivisSpeech user dictionary for the narration (Drive voice/dictionary.json is the exported copy).

    python dict_tool.py add            # register WORDS (accent taken from the engine's own reading of the kana)
    python dict_tool.py check "text"   # show how the engine reads a text
    python dict_tool.py export         # write the dictionary to Drive voice/dictionary.json
"""
import json
import sys

import requests

B = "http://127.0.0.1:10101"
DRIVE_DICT = r"G:\マイドライブ\Iceland Channel\000_共通素材\voice\dictionary.json"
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


def reading(text: str):
    q = requests.post(B + "/audio_query", params={"text": text, "speaker": STYLE}).json()
    return [("".join(m["text"] for m in ap["moras"]), ap["accent"]) for ap in q["accent_phrases"]]


def add(words):
    have = {w["surface"]: (u, w) for u, w in requests.get(B + "/user_dict").json().items()}
    for surface, yomi, wtype in words:
        k = kata(yomi)
        aps = reading(k)                    # engine's own accent for the plain reading
        accent = aps[0][1] if len(aps) == 1 else 0
        params = {"surface": surface, "pronunciation": k, "accent_type": accent, "word_type": wtype, "priority": 8}
        if surface in have:
            r = requests.put(f"{B}/user_dict_word/{have[surface][0]}", params=params)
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
