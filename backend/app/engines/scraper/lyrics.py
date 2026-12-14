from __future__ import annotations

import re
from dataclasses import dataclass

_LRC_TAG_RE = re.compile(r"\[(\d{1,3}):(\d{2})(?:[.:](\d{1,3}))?\]")
_META_TAG_RE = re.compile(r"^\[[a-zA-Z]+:.*\]$")
_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
_LATIN_OR_JP_KR_RE = re.compile(r"[A-Za-z\u3040-\u30ff\uac00-\ud7af]")


@dataclass
class LrcLine:
    time_ms: int
    timestamp: str
    text: str


def _format_timestamp(ms: int) -> str:
    ms = max(0, int(ms))
    minutes = ms // 60000
    seconds = (ms % 60000) // 1000
    millis = ms % 1000
    return f"[{minutes:02d}:{seconds:02d}.{millis:03d}]"


def parse_lrc(raw: str) -> list[LrcLine]:
    """Parse LRC text into sorted timestamped lines."""
    if not raw or not raw.strip():
        return []
    lines: list[LrcLine] = []
    for raw_line in raw.splitlines():
        s = raw_line.strip()
        if not s or _META_TAG_RE.match(s):
            continue
        matches = list(_LRC_TAG_RE.finditer(s))
        if not matches:
            continue
        text = _LRC_TAG_RE.sub("", s).strip()
        if not text:
            continue
        for m in matches:
            mins = int(m.group(1))
            secs = int(m.group(2))
            frac_s = m.group(3) or "0"
            if len(frac_s) == 1:
                millis = int(frac_s) * 100
            elif len(frac_s) == 2:
                millis = int(frac_s) * 10
            else:
                millis = int(frac_s[:3])
            t_ms = mins * 60000 + secs * 1000 + millis
            lines.append(LrcLine(time_ms=t_ms, timestamp=_format_timestamp(t_ms), text=text))
    lines.sort(key=lambda x: x.time_ms)
    return lines


def is_foreign_lyrics(text: str) -> bool:
    """Heuristic detecting whether lyrics are predominantly non-Chinese (EN/JP/KR)."""
    if not text:
        return False
    cjk_count = len(_CJK_RE.findall(text))
    foreign_count = len(_LATIN_OR_JP_KR_RE.findall(text))
    if foreign_count == 0:
        return False
    if cjk_count == 0:
        return True
    # Japanese often mixes Kanji + Kana
    jp_kana = len(re.findall(r"[\u3040-\u30ff]", text))
    if jp_kana >= 5:
        return True
    return foreign_count > cjk_count * 1.2


def merge_bilingual_lrc(
    original_lrc: str,
    translation_lrc: str,
    tolerance_ms: int = 300,
    bilingual: bool = True,
) -> str:
    """Align original LRC lines with Chinese translation lines within `tolerance_ms`."""
    orig_text = (original_lrc or "").strip()
    trans_text = (translation_lrc or "").strip()
    if not orig_text:
        return ""
    if not bilingual or not trans_text:
        return orig_text

    orig_lines = parse_lrc(orig_text)
    trans_lines = parse_lrc(trans_text)
    if not orig_lines or not trans_lines:
        return orig_text

    trans_idx = 0
    merged_out: list[str] = []

    for o_line in orig_lines:
        merged_out.append(f"{o_line.timestamp}{o_line.text}")
        # Advance pointer to nearest translation line within tolerance
        while trans_idx < len(trans_lines) and trans_lines[trans_idx].time_ms < o_line.time_ms - tolerance_ms:
            trans_idx += 1
        best_match: LrcLine | None = None
        best_diff = tolerance_ms + 1
        probe = trans_idx
        while probe < len(trans_lines) and trans_lines[probe].time_ms <= o_line.time_ms + tolerance_ms:
            diff = abs(trans_lines[probe].time_ms - o_line.time_ms)
            if diff < best_diff:
                best_diff = diff
                best_match = trans_lines[probe]
            probe += 1
        if best_match and best_match.text and best_match.text != o_line.text:
            # Skip duplicate "//" placeholder translations
            if best_match.text.strip() != "//":
                merged_out.append(f"{o_line.timestamp}{best_match.text}")

    return "\n".join(merged_out)
