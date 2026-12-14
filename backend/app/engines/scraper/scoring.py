from __future__ import annotations

import re
from difflib import SequenceMatcher
from typing import Iterable

from app.engines.scraper.base import ScrapedCandidate, SearchQuery
from app.engines.scraper.lyrics import merge_bilingual_lrc

_BRACKET_NOISE_RE = re.compile(
    r"[\(\[（【]\s*(?:live|remix|ver\.?|version|instrumental|伴奏|纯音乐|电影.*|电视.*|theme.*|电视剧.*|原声.*|feat\.?[^)\]）】]*|ft\.?[^)\]）】]*)\s*[\)\]）】]",
    re.IGNORECASE,
)
_PUNCT_RE = re.compile(r"[^\w\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af]+", re.UNICODE)
_ARTIST_SPLIT_RE = re.compile(r"\s*[/&,、，;；|×]\s*|\s+feat\.?\s+|\s+ft\.?\s+", re.IGNORECASE)


def normalize_text(text: str, strip_brackets: bool = True) -> str:
    s = (text or "").strip().lower()
    if strip_brackets:
        s = _BRACKET_NOISE_RE.sub(" ", s)
    s = _PUNCT_RE.sub(" ", s)
    return re.sub(r"\s+", " ", s).strip()


def split_artists(artist_str: str) -> set[str]:
    if not artist_str:
        return set()
    parts = _ARTIST_SPLIT_RE.split(artist_str)
    return {normalize_text(p, strip_brackets=False) for p in parts if normalize_text(p, strip_brackets=False)}


def _similarity(a: str, b: str) -> float:
    na = normalize_text(a)
    nb = normalize_text(b)
    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0
    # Token overlap boost for reordered phrases
    ratio = SequenceMatcher(None, na, nb).ratio()
    if na in nb or nb in na:
        ratio = max(ratio, 0.86)
    return ratio


def _artist_similarity(query_artist: str, cand_artist: str) -> float:
    qa = split_artists(query_artist)
    ca = split_artists(cand_artist)
    if not qa or not ca:
        return 0.0
    if qa == ca:
        return 1.0
    overlap = len(qa & ca)
    if overlap > 0:
        return min(1.0, 0.78 + 0.22 * (overlap / max(len(qa), len(ca))))
    return _similarity(query_artist, cand_artist)


def score_candidate(query: SearchQuery, cand: ScrapedCandidate) -> float:
    """Compute 0-100 confidence score per DESIGN.md section 4.2."""
    # Title (35)
    title_sim = _similarity(query.title, cand.title)
    title_pts = 35.0 * title_sim

    # Artist (25)
    if query.artist:
        artist_sim = _artist_similarity(query.artist, cand.artist)
        artist_pts = 25.0 * artist_sim
    else:
        artist_pts = 12.5  # neutral when missing

    # Duration (20)
    if query.duration_ms > 0 and cand.duration_ms > 0:
        diff_s = abs(query.duration_ms - cand.duration_ms) / 1000.0
        if diff_s <= 2.0:
            dur_pts = 20.0
        elif diff_s <= 5.0:
            dur_pts = 16.0
        elif diff_s <= 10.0:
            dur_pts = 10.0
        elif diff_s <= 15.0:
            dur_pts = 5.0
        else:
            dur_pts = 0.0
    else:
        dur_pts = 12.0  # neutral when missing

    # Album (12)
    if query.album and cand.album:
        album_sim = _similarity(query.album, cand.album)
        album_pts = 12.0 * album_sim
    else:
        album_pts = 7.0  # neutral when no album clue

    # ISRC / MusicBrainz ID bonus (8)
    id_pts = 0.0
    if query.isrc and cand.isrc and query.isrc.upper() == cand.isrc.upper():
        id_pts = 8.0
    elif (
        query.musicbrainz_recording_id
        and cand.musicbrainz_recording_id
        and query.musicbrainz_recording_id == cand.musicbrainz_recording_id
    ):
        id_pts = 8.0
    elif title_sim >= 0.98 and (not query.artist or _artist_similarity(query.artist, cand.artist) >= 0.95):
        # High-confidence exact title+artist match gets partial certainty bonus
        id_pts = 5.0

    total = round(min(100.0, title_pts + artist_pts + dur_pts + album_pts + id_pts), 2)
    cand.score = total
    cand.score_breakdown = {
        "title": round(title_pts, 2),
        "artist": round(artist_pts, 2),
        "duration": round(dur_pts, 2),
        "album": round(album_pts, 2),
        "identity": round(id_pts, 2),
    }
    return total


def is_ambiguous(ranked: list[ScrapedCandidate], gap_threshold: float = 3.0) -> bool:
    """Detect whether the top 2 distinct songs are too close in score to auto-apply."""
    if len(ranked) < 2:
        return False
    top1 = ranked[0]
    top2 = ranked[1]
    if (top1.score - top2.score) > gap_threshold:
        return False
    # If they represent effectively the same song (same normalized title+artist), not ambiguous
    same_title = normalize_text(top1.title) == normalize_text(top2.title)
    same_artist = _artist_similarity(top1.artist, top2.artist) >= 0.85
    if same_title and same_artist:
        return False
    return True


def fuse_candidates(
    ranked: Iterable[ScrapedCandidate],
    provider_priority: dict[str, int],
    bilingual: bool = True,
    tolerance_ms: int = 300,
) -> ScrapedCandidate | None:
    """Fuse best candidate with missing fields enriched from other matching high-score candidates."""
    items = list(ranked)
    if not items:
        return None

    primary = ScrapedCandidate.from_dict(items[0].to_dict())
    used = {primary.provider}

    # Only borrow fields from other candidates representing the same song
    matching_peers = [
        c
        for c in items[1:]
        if c.score >= max(65.0, primary.score - 15.0)
        and _similarity(primary.title, c.title) >= 0.82
        and (not primary.artist or not c.artist or _artist_similarity(primary.artist, c.artist) >= 0.72)
    ]
    # Sort peers by provider priority
    matching_peers.sort(key=lambda c: provider_priority.get(c.provider, 999))

    for peer in matching_peers:
        borrowed = False
        for fld in ("album", "album_artist", "date", "year", "track_number", "track_total", "disc_number", "disc_total", "genre", "isrc", "musicbrainz_recording_id"):
            if not getattr(primary, fld) and getattr(peer, fld):
                setattr(primary, fld, getattr(peer, fld))
                borrowed = True
        if peer.cover_url and (not primary.cover_url or peer.cover_resolution > primary.cover_resolution):
            primary.cover_url = peer.cover_url
            primary.cover_resolution = peer.cover_resolution
            borrowed = True
        if not primary.artist_image_url and peer.artist_image_url:
            primary.artist_image_url = peer.artist_image_url
            borrowed = True
        if not primary.lyrics_original and peer.lyrics_original:
            primary.lyrics_original = peer.lyrics_original
            primary.lyrics_translation = peer.lyrics_translation
            borrowed = True
        elif not primary.lyrics_translation and peer.lyrics_translation:
            primary.lyrics_translation = peer.lyrics_translation
            borrowed = True
        if borrowed:
            used.add(peer.provider)

    primary.sources_used = list(dict.fromkeys(list(primary.sources_used) + list(used)))
    if primary.lyrics_original:
        primary.lyrics_merged = merge_bilingual_lrc(
            primary.lyrics_original,
            primary.lyrics_translation,
            tolerance_ms=tolerance_ms,
            bilingual=bilingual,
        )
    return primary
