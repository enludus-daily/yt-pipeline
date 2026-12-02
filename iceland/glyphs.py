"""Fonts for drawn text, with fallback, and the "every character has a glyph" check.

Each character is drawn with the first font in FONT_CHAIN that has it:
  Noto Sans JP (main) -> Noto Sans (Latin extended, IPA: ą ʀ ð þ ...) -> Noto Sans Symbols -> Noto Sans Symbols 2
Runes (U+16A0-16FF) always use Noto Sans Runic. All fonts: SIL Open Font License (~/voice-clone/fonts).
missing(text) lists characters no font has; render_episode.py / daily_run.py stop the build on them.
"""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from fontTools.ttLib import TTFont
from PIL import ImageFont

FONT_DIR = Path.home() / "voice-clone" / "fonts"
RUNIC = FONT_DIR / "NotoSansRunic-Regular.ttf"
FONT_CHAIN = [FONT_DIR / "NotoSansJP[wght].ttf", FONT_DIR / "NotoSans[wdth,wght].ttf",
              FONT_DIR / "NotoSansSymbols[wght].ttf", FONT_DIR / "NotoSansSymbols2-Regular.ttf"]


def is_rune(c: str) -> bool:
    return 0x16A0 <= ord(c) <= 0x16FF


@lru_cache(maxsize=None)
def cmap(path: Path) -> frozenset:
    return frozenset(TTFont(str(path), lazy=True).getBestCmap())


def font_file(c: str) -> Path | None:
    """The font that draws c (None: no font has it). Whitespace / control characters: the main font."""
    if is_rune(c):
        return RUNIC if ord(c) in cmap(RUNIC) else None
    if c.isspace() or ord(c) < 0x20:
        return FONT_CHAIN[0]
    return next((p for p in FONT_CHAIN if ord(c) in cmap(p)), None)


@lru_cache(maxsize=None)
def _font(path: Path, size: int, weight: str):
    f = ImageFont.truetype(str(path), size)
    try:
        f.set_variation_by_name(weight)
    except Exception:     # static font, or no instance with that name
        pass
    return f


def font_for(c: str, size: int, weight: str = "Bold"):
    return _font(font_file(c) or FONT_CHAIN[0], int(size), weight)


def missing(text: str) -> list[str]:
    return sorted({c for c in text if font_file(c) is None})


def strings(o):
    """Every string inside a json value."""
    if isinstance(o, str):
        yield o
    elif isinstance(o, dict):
        for v in o.values():
            yield from strings(v)
    elif isinstance(o, list):
        for v in o:
            yield from strings(v)


def plan_missing(plan: dict, shorts_plan: dict | None = None, extra: list[str] = ()) -> dict[str, list[str]]:
    """{character (U+XXXX name): [where]} for the drawn text of a scene_plan (visual) and shorts plan (hook/card/table)."""
    import unicodedata
    out = {}

    def add(t, where):
        for c in missing(t):
            out.setdefault(f"{c} (U+{ord(c):04X} {unicodedata.name(c, '?')})", []).append(where)
    for s in plan.get("scenes", []):
        for t in strings(s.get("visual") or {}):
            add(t, f"scene {s.get('scene')}")
        for bt in s.get("beats") or []:          # drawn parts of the beats (not "at": that is narration)
            for t in strings({k: v for k, v in bt.items() if k in ("text", "runes", "gloss", "label", "headers", "rows", "readings")}):
                add(t, f"scene {s.get('scene')} beats")
    for sh in (shorts_plan or {}).get("shorts", []):
        for k in ("hook", "card", "table"):
            for t in strings(sh.get(k)):
                add(t, sh.get("id", "short"))
    for t in extra:
        add(t, "caption")
    return {k: sorted(set(v)) for k, v in out.items()}
