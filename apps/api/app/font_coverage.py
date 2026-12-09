"""Read installed faces using the same resolution policy as local rendering."""
from collections.abc import Iterator
from functools import lru_cache
from pathlib import Path
from typing import Literal
import unicodedata

from fontTools.ttLib import TTFont, TTLibError
from PIL import ImageFont
from pydantic import BaseModel, ConfigDict, Field, model_validator


class FontQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: Literal["installed", "coverage"]
    family: str | None = Field(default=None, min_length=1, max_length=120)
    text: str | None = Field(default=None, min_length=1, max_length=4000)
    prefix: str | None = Field(default=None, max_length=120)
    offset: int | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def query_matches_mode(self):
        if self.mode == "installed" and self.family is None and self.text is None:
            return self
        if self.mode == "coverage" and self.family and self.family.strip() and self.text is not None and self.prefix is None and self.offset is None:
            return self
        raise ValueError("请查询安装字体目录，或提供指定字体和待检查文字。")


def read_font_query(task_id: str, query: FontQuery) -> dict:
    result = {"task_id": task_id, "font_query": query.mode}
    if query.mode == "coverage":
        return {**result, "font_coverage": inspect_font_coverage(query.family, query.text)}
    prefix = (query.prefix or "").strip().casefold()
    families = [family for family in installed_font_families() if family.casefold().startswith(prefix)]
    offset = query.offset or 0
    return {**result, "families": families[offset:offset + 40], "total_count": len(families),
            "next_offset": offset + 40 if offset + 40 < len(families) else None}


def _installed_faces() -> Iterator[tuple[str, str, str, int]]:
    roots = (
        Path("/System/Library/Fonts"), Path("/Library/Fonts"),
        Path.home() / "Library/Fonts", Path("/usr/share/fonts"),
        Path("/usr/local/share/fonts"), Path.home() / ".local/share/fonts",
        Path("C:/Windows/Fonts"),
    )
    candidates = sorted({
        path for root in roots if root.is_dir() for path in root.rglob("*")
        if path.suffix.lower() in {".ttf", ".ttc", ".otf"}
    })
    candidates.extend(sorted(Path("/System/Library/AssetsV2").glob(
        "com_apple_MobileAsset_Font*/*.asset/AssetData/*.[to]t[fc]"
    )))
    for path in candidates:
        index = 0
        while True:
            try:
                font = ImageFont.truetype(str(path), size=40, index=index)
            except OSError:
                break
            family, face = font.getname()
            yield family, face, str(path), index
            if path.suffix.lower() != ".ttc":
                break
            index += 1


@lru_cache(maxsize=32)
def resolve_subtitle_font(family: str) -> tuple[str, int]:
    match = None
    for actual_family, face, path, index in _installed_faces():
        if actual_family.casefold() == family.casefold():
            match = (path, index)
            if face.casefold() in {"regular", "normal", "book"}:
                return match
    if match is not None:
        return match
    raise OSError(f"字幕字体“{family}”未安装或无法读取；请安装该字体或选择已安装字体后重试")


def installed_font_families() -> list[str]:
    families = {family.casefold(): family for family, _, _, _ in _installed_faces()}
    return [families[name] for name in sorted(families)]


def inspect_font_coverage(family: str, text: str) -> dict:
    """Check Unicode mappings in the selected face, without fallback glyphs."""
    family = family.strip()
    result = {"requested_family": family, "scope": "unicode_character_mapping"}
    try:
        path, index = resolve_subtitle_font(family)
    except OSError:
        return {**result, "status": "font_unavailable", "reason": "未找到可用于排版的指定字体。"}
    try:
        actual_family, face = ImageFont.truetype(path, size=40, index=index).getname()
        with TTFont(path, fontNumber=index, lazy=True) as font:
            cmap = font.getBestCmap()
            if cmap is None:
                return {**result, "status": "coverage_unavailable", "reason": "字体没有可读取的 Unicode 字符映射。"}
            # Line breaks and shaping controls are not expected to have a
            # visible glyph. Variation selectors are checked with their base.
            characters = dict.fromkeys(char for char in text if unicodedata.category(char) not in {"Cc", "Cf", "Cs"}
                                        and not _is_variation_selector(ord(char)))
            missing = [char for char in characters if ord(char) not in cmap or font.getGlyphID(cmap[ord(char)]) == 0]
            variants = {text[i - 1:i + 1] for i in range(1, len(text)) if _is_variation_selector(ord(text[i]))}
            variation_map = next((table.uvsDict for table in font["cmap"].tables if table.format == 14), {})
            unknown_variants = sorted(pair for pair in variants if not any(
                codepoint == ord(pair[0]) and (glyph is None or font.getGlyphID(glyph) != 0)
                for codepoint, glyph in variation_map.get(ord(pair[1]), ())
            ))
    except (OSError, TTLibError):
        return {**result, "status": "coverage_unavailable", "reason": "已解析字体，但无法读取该字面的字符映射。"}
    return {**result, "status": ("missing_glyphs" if missing else "variation_unverified" if unknown_variants else "covered"),
            "family": actual_family, "face": face, "face_index": index, "character_count": len(characters),
            "missing": [{"character": char, "codepoint": f"U+{ord(char):04X}"} for char in missing],
            "unverified_variations": unknown_variants}


def _is_variation_selector(codepoint: int) -> bool:
    return 0xFE00 <= codepoint <= 0xFE0F or 0xE0100 <= codepoint <= 0xE01EF
