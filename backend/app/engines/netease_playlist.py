from __future__ import annotations

import csv
import datetime
import io
import json
import logging
import re
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any, Optional

from sqlalchemy import or_, select

from app.db import Database
from app.engines.scraper.base import ScrapedCandidate, SearchQuery
from app.engines.scraper.providers.netease import NetEaseProvider
from app.engines.scraper.registry import ScraperEngine
from app.engines.scraper.scoring import _artist_similarity, _similarity, score_candidate
from app.engines.tag_engine import parse_filename_clues
from app.models import ScraperCache, Setting, Track
from app.services.settings_service import RuntimeSettings, SourceConfig

logger = logging.getLogger(__name__)

NETEASE_PLAYLIST_REPORT_KEY = "netease_playlist.latest_report"
NETEASE_AVAIL_CACHE_PROVIDER = "netease_avail"

QUALITY_TIER_RANK: dict[str, int] = {
    "any": 0,
    "unknown": 0,
    "standard": 1,
    "exhigh": 2,
    "lossless": 3,
    "hires": 4,
}

_STRONG_VARIANT_RE = re.compile(
    r"原唱|翻唱|\bcover\b|伴奏|纯音乐|\binstrumental\b|\bkaraoke\b|\bktv\b|"
    r"钢琴版|吉他版|八音盒|\bdj版?\b|铃声|片段|热播版|变速|"
    r"sped\s*up|slowed|0\.[789]x|1\.[123]x",
    re.IGNORECASE,
)

_SOFT_VARIANT_RE = re.compile(
    r"\blive\b|现场|\bremix\b|\bacoustic\b|mv版|\bconcert\b|演唱会|\bdemo\b",
    re.IGNORECASE,
)

_MULTI_ARTIST_SEP_RE = re.compile(r"[;/、,，]+")
_WHITESPACE_CTRL_RE = re.compile(r"[\r\n\t]+")


def _clean_text(value: str) -> str:
    return _WHITESPACE_CTRL_RE.sub(" ", (value or "")).strip()


def classify_local_quality(track: Track) -> tuple[str, int, str]:
    """Classify a local Track into (tier, rank, human_label)."""
    fmt = (track.format or "").lower()
    fmt_upper = fmt.upper() if fmt else "AUDIO"
    is_lossless = bool(track.lossless) or fmt in (
        "flac",
        "wav",
        "aiff",
        "aif",
        "wv",
        "ape",
        "alac",
        "dsf",
        "dff",
    )
    bit_depth = int(track.bit_depth or 0)
    sample_rate = int(track.sample_rate_hz or 0)
    bitrate = int(track.bitrate_kbps or 0)

    if fmt in ("dsf", "dff") or (is_lossless and (bit_depth >= 24 or sample_rate > 48000)):
        tier = "hires"
        rank = 4
        if bit_depth and sample_rate:
            label = f"{fmt_upper} {bit_depth}bit/{sample_rate / 1000:.1f}kHz"
        elif sample_rate:
            label = f"{fmt_upper} {sample_rate / 1000:.1f}kHz"
        else:
            label = f"{fmt_upper} Hi-Res"
    elif is_lossless:
        tier = "lossless"
        rank = 3
        label = f"{fmt_upper} 无损"
    elif bitrate >= 256:
        tier = "exhigh"
        rank = 2
        label = f"{fmt_upper} {bitrate}kbps"
    elif bitrate > 0:
        tier = "standard"
        rank = 1
        label = f"{fmt_upper} {bitrate}kbps"
    else:
        tier = "unknown"
        rank = 0
        label = fmt_upper

    return tier, rank, label


def matches_local_quality_filter(track: Track, quality_filter: str) -> bool:
    """Return True if track matches the requested local quality filter."""
    if quality_filter == "all":
        return True
    _, rank, _ = classify_local_quality(track)
    bitrate = int(track.bitrate_kbps or 0)
    if quality_filter == "non_lossless":
        return rank < 3
    if quality_filter == "below_320":
        return rank < 3 and (bitrate == 0 or bitrate < 320)
    if quality_filter == "below_192":
        return rank < 3 and (bitrate == 0 or bitrate < 192)
    return True


def evaluate_netease_candidate(
    query: SearchQuery,
    local_context_text: str,
    raw_item: dict[str, Any],
) -> tuple[float, bool]:
    """Score a NetEase candidate strictly to reject covers and wrong-artist uploads.

    Returns ``(adjusted_score, is_valid_match)``.
    """
    cand = ScrapedCandidate(
        provider="netease",
        source_id=str(raw_item.get("source_id") or ""),
        title=str(raw_item.get("title") or ""),
        artist=str(raw_item.get("artist") or ""),
        artists=list(raw_item.get("artists") or []),
        album=str(raw_item.get("album") or ""),
        duration_ms=int(raw_item.get("duration_ms") or 0),
    )
    adj_score = score_candidate(query, cand)

    title_sim = _similarity(query.title, cand.title)
    if title_sim < 0.65:
        return round(max(0.0, min(100.0, adj_score)), 2), False

    if (query.artist or "").strip():
        artist_sim = _artist_similarity(query.artist, cand.artist)
        if artist_sim < 0.65:
            return round(max(0.0, min(100.0, adj_score)), 2), False

    ctx = local_context_text or ""
    if _STRONG_VARIANT_RE.search(cand.title) and not _STRONG_VARIANT_RE.search(ctx):
        adj_score -= 35.0
    elif _SOFT_VARIANT_RE.search(cand.title) and not _SOFT_VARIANT_RE.search(ctx):
        adj_score -= 12.0

    if (
        query.duration_ms > 0
        and cand.duration_ms > 0
        and abs(query.duration_ms - cand.duration_ms) > 25_000
    ):
        adj_score -= 15.0

    adj_score = round(max(0.0, min(100.0, adj_score)), 2)
    return adj_score, True


def _empty_report() -> dict[str, Any]:
    return {
        "generated_at": None,
        "partial": False,
        "scope": "all",
        "quality_filter": "all",
        "min_score": 80.0,
        "scanned_tracks": 0,
        "matched_count": 0,
        "upgradeable_count": 0,
        "no_copyright_count": 0,
        "not_found_count": 0,
        "matched": [],
        "no_copyright": [],
        "not_found": [],
    }


def _fee_label(fee_type: str) -> str:
    return {
        "free": "免费",
        "vip": "VIP",
        "vip_hq": "高音质VIP",
        "paid_album": "数字专辑",
        "other": "受限",
    }.get(fee_type, fee_type)


class NetEasePlaylistEngine:
    """Checks local tracks against NetEase Cloud Music availability & exports importable playlists."""

    def __init__(self, db: Database, scraper: ScraperEngine) -> None:
        self.db = db
        self.scraper = scraper

    async def query_scope_tracks(
        self,
        *,
        scope: str = "all",
        track_ids: Optional[list[str]] = None,
        folder: str = "",
    ) -> list[Track]:
        stmt = select(Track).order_by(Track.rel_path.asc(), Track.id.asc())
        if scope == "selected":
            ids = [str(tid) for tid in (track_ids or []) if tid]
            if not ids:
                return []
            stmt = stmt.where(Track.id.in_(ids))

        prefix = (folder or "").strip("/")
        if prefix:
            stmt = stmt.where(
                or_(Track.rel_path.startswith(prefix + "/"), Track.rel_path == prefix)
            )

        async with self.db.session_factory() as sess:
            return list((await sess.execute(stmt)).scalars().all())

    async def preview_scope(
        self,
        settings: RuntimeSettings,
        *,
        scope: str = "all",
        track_ids: Optional[list[str]] = None,
        folder: str = "",
    ) -> dict[str, Any]:
        tracks = await self.query_scope_tracks(scope=scope, track_ids=track_ids, folder=folder)
        counts = {
            "all": len(tracks),
            "non_lossless": sum(1 for t in tracks if matches_local_quality_filter(t, "non_lossless")),
            "below_320": sum(1 for t in tracks if matches_local_quality_filter(t, "below_320")),
            "below_192": sum(1 for t in tracks if matches_local_quality_filter(t, "below_192")),
        }
        src_cfg = settings.get_source("netease") or SourceConfig(
            name="netease",
            display_name="网易云音乐",
            enabled=True,
            priority=1,
            rate_limit_qps=2.0,
        )
        return {
            "counts": counts,
            "netease_qps": src_cfg.rate_limit_qps,
            "netease_has_cookie": bool((src_cfg.cookie or "").strip()),
        }

    async def _get_cached_availability(self, cache_key: str) -> Optional[list[dict[str, Any]]]:
        async with self.db.session_factory() as sess:
            row = await sess.get(ScraperCache, cache_key)
            if row is None:
                return None
            if row.expires_at < time.time():
                await sess.delete(row)
                await sess.commit()
                return None
            try:
                data = json.loads(row.response_json)
                if isinstance(data, list):
                    return data
            except Exception:
                return None
            return None

    async def _set_cached_availability(
        self,
        cache_key: str,
        items: list[dict[str, Any]],
        ttl_days: int,
    ) -> None:
        if ttl_days <= 0:
            return
        expires = time.time() + ttl_days * 86400
        payload = json.dumps(items, ensure_ascii=False)
        async with self.db.session_factory() as sess:
            existing = await sess.get(ScraperCache, cache_key)
            if existing is None:
                sess.add(
                    ScraperCache(
                        cache_key=cache_key,
                        provider=NETEASE_AVAIL_CACHE_PROVIDER,
                        response_json=payload,
                        expires_at=expires,
                        created_at=time.time(),
                    )
                )
            else:
                existing.provider = NETEASE_AVAIL_CACHE_PROVIDER
                existing.response_json = payload
                existing.expires_at = expires
            await sess.commit()

    async def _search_netease_cached(
        self,
        query: SearchQuery,
        settings: RuntimeSettings,
        force_refresh: bool = False,
    ) -> list[dict[str, Any]]:
        key = self.scraper._cache_key(NETEASE_AVAIL_CACHE_PROVIDER, query)
        if not force_refresh and settings.cache_ttl_days > 0:
            cached = await self._get_cached_availability(key)
            if cached is not None:
                return cached

        src_cfg = settings.get_source("netease") or SourceConfig(
            name="netease",
            display_name="网易云音乐",
            enabled=True,
            priority=1,
            rate_limit_qps=2.0,
        )
        await self.scraper._rate_limiter.acquire("netease", src_cfg.rate_limit_qps)
        provider = NetEaseProvider(config=src_cfg, global_proxy=settings.global_proxy)
        items = await provider.search_tracks_with_availability(query, limit=8)
        await self._set_cached_availability(key, items, settings.cache_ttl_days)
        return items

    async def scan(
        self,
        settings: RuntimeSettings,
        *,
        scope: str = "all",
        track_ids: Optional[list[str]] = None,
        folder: str = "",
        quality_filter: str = "all",
        min_score: float = 80.0,
        force_refresh: bool = False,
        progress_cb: Optional[Callable[[int, int, str], Awaitable[None]]] = None,
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> dict[str, Any]:
        scope_tracks = await self.query_scope_tracks(
            scope=scope, track_ids=track_ids, folder=folder
        )
        target_tracks = [
            t for t in scope_tracks if matches_local_quality_filter(t, quality_filter)
        ]
        total = len(target_tracks)

        matched: list[dict[str, Any]] = []
        no_copyright: list[dict[str, Any]] = []
        not_found: list[dict[str, Any]] = []
        partial = False
        last_progress_ts = 0.0

        for idx, track in enumerate(target_tracks, start=1):
            if cancel_check is not None and cancel_check():
                partial = True
                break

            clues = parse_filename_clues(Path(track.path))
            local_title = (track.title or clues.title or "").strip()
            local_artist = (track.artist or clues.artist or "").strip()
            local_album = (track.album or clues.album or "").strip()
            local_tier, local_rank, local_label = classify_local_quality(track)

            base_info: dict[str, Any] = {
                "track_id": track.id,
                "path": track.path,
                "rel_path": track.rel_path,
                "title": local_title,
                "artist": local_artist,
                "album": local_album,
                "format": track.format,
                "bitrate_kbps": int(track.bitrate_kbps or 0),
                "sample_rate_hz": int(track.sample_rate_hz or 0),
                "bit_depth": int(track.bit_depth or 0),
                "duration_ms": int(track.duration_ms or 0),
                "file_size": int(track.file_size or 0),
                "lossless": bool(track.lossless),
                "has_cover": bool(track.has_cover),
                "has_embedded_lyrics": bool(track.has_embedded_lyrics),
                "has_sidecar_lrc": bool(track.has_sidecar_lrc),
                "local_quality_tier": local_tier,
                "local_quality_rank": local_rank,
                "local_quality_label": local_label,
            }

            if not local_title:
                not_found.append({**base_info, "reason": "missing_title"})
            else:
                search_artist = re.sub(r"\s+", " ", _MULTI_ARTIST_SEP_RE.sub(" ", local_artist)).strip()
                search_query = SearchQuery(
                    title=local_title,
                    artist=search_artist,
                    album=local_album,
                    duration_ms=int(track.duration_ms or 0),
                    isrc=track.isrc or "",
                )
                score_query = SearchQuery(
                    title=local_title,
                    artist=local_artist,
                    album=local_album,
                    duration_ms=int(track.duration_ms or 0),
                    isrc=track.isrc or "",
                )
                local_ctx = f"{local_title} {local_album} {track.rel_path}"

                try:
                    candidates = await self._search_netease_cached(
                        search_query, settings, force_refresh=force_refresh
                    )
                except Exception as exc:
                    logger.warning("NetEase playlist search failed for %s: %s", track.rel_path, exc)
                    not_found.append(
                        {
                            **base_info,
                            "reason": "search_error",
                            "error": str(exc),
                        }
                    )
                else:
                    if not candidates:
                        not_found.append({**base_info, "reason": "no_results"})
                    else:
                        valid_available: list[tuple[float, dict[str, Any]]] = []
                        valid_unavailable: list[tuple[float, dict[str, Any]]] = []
                        best_rejected_score = -1.0
                        best_rejected_item: Optional[dict[str, Any]] = None

                        for item in candidates:
                            adj_score, is_valid = evaluate_netease_candidate(
                                score_query, local_ctx, item
                            )
                            if adj_score > best_rejected_score:
                                best_rejected_score = adj_score
                                best_rejected_item = item
                            if is_valid and adj_score >= min_score:
                                if item.get("available"):
                                    valid_available.append((adj_score, item))
                                else:
                                    valid_unavailable.append((adj_score, item))

                        if valid_available:
                            valid_available.sort(
                                key=lambda pair: (
                                    -round(pair[0] / 2.0),
                                    1 if pair[1].get("fee") == 4 else 0,
                                    -int(pair[1].get("quality_rank") or 0),
                                    -pair[0],
                                )
                            )
                            best_score, best_item = valid_available[0]
                            ne_rank = int(best_item.get("quality_rank") or 0)
                            ne_id = str(best_item["source_id"])
                            matched.append(
                                {
                                    **base_info,
                                    "match_score": best_score,
                                    "netease_id": ne_id,
                                    "netease_title": best_item.get("title", ""),
                                    "netease_artist": best_item.get("artist", ""),
                                    "netease_artists": list(best_item.get("artists") or []),
                                    "netease_album": best_item.get("album", ""),
                                    "netease_duration_ms": int(best_item.get("duration_ms") or 0),
                                    "netease_fee": int(best_item.get("fee") or 0),
                                    "netease_fee_type": best_item.get("fee_type", "other"),
                                    "netease_max_kbps": int(best_item.get("max_kbps") or 0),
                                    "netease_quality_tier": best_item.get("quality_tier", "unknown"),
                                    "netease_quality_rank": ne_rank,
                                    "netease_quality_label": best_item.get("quality_label", "未知"),
                                    "can_upgrade": ne_rank > local_rank,
                                    "netease_url": f"https://music.163.com/#/song?id={ne_id}",
                                }
                            )
                        elif valid_unavailable:
                            valid_unavailable.sort(key=lambda pair: -pair[0])
                            best_score, best_item = valid_unavailable[0]
                            ne_id = str(best_item["source_id"])
                            no_copyright.append(
                                {
                                    **base_info,
                                    "reason": "no_copyright",
                                    "match_score": best_score,
                                    "netease_id": ne_id,
                                    "netease_title": best_item.get("title", ""),
                                    "netease_artist": best_item.get("artist", ""),
                                    "netease_artists": list(best_item.get("artists") or []),
                                    "netease_album": best_item.get("album", ""),
                                    "netease_fee": int(best_item.get("fee") or 0),
                                    "netease_fee_type": best_item.get("fee_type", "other"),
                                    "netease_quality_tier": best_item.get("quality_tier", "unknown"),
                                    "netease_quality_rank": int(best_item.get("quality_rank") or 0),
                                    "netease_quality_label": best_item.get("quality_label", "未知"),
                                    "netease_url": f"https://music.163.com/#/song?id={ne_id}",
                                }
                            )
                        else:
                            not_found.append(
                                {
                                    **base_info,
                                    "reason": "below_threshold",
                                    "best_score": round(max(0.0, best_rejected_score), 2),
                                    "best_candidate_title": (best_rejected_item or {}).get("title", ""),
                                    "best_candidate_artist": (best_rejected_item or {}).get("artist", ""),
                                }
                            )

            if progress_cb is not None:
                now_mono = time.monotonic()
                if (
                    idx == 1
                    or idx == total
                    or (idx % 10 == 0)
                    or (now_mono - last_progress_ts >= 0.25)
                ):
                    last_progress_ts = now_mono
                    await progress_cb(
                        idx,
                        total,
                        f"匹配网易云曲库 {idx}/{total}（命中 {len(matched)}）",
                    )

        report = {
            "generated_at": time.time(),
            "partial": partial,
            "scope": scope,
            "quality_filter": quality_filter,
            "min_score": float(min_score),
            "scanned_tracks": len(matched) + len(no_copyright) + len(not_found),
            "matched_count": len(matched),
            "upgradeable_count": sum(1 for item in matched if item.get("can_upgrade")),
            "no_copyright_count": len(no_copyright),
            "not_found_count": len(not_found),
            "matched": matched,
            "no_copyright": no_copyright,
            "not_found": not_found,
        }

        async with self.db.session_factory() as sess:
            existing = await sess.get(Setting, NETEASE_PLAYLIST_REPORT_KEY)
            serialized = json.dumps(report, ensure_ascii=False)
            if existing is None:
                sess.add(
                    Setting(
                        key=NETEASE_PLAYLIST_REPORT_KEY,
                        value_json=serialized,
                        updated_at=time.time(),
                    )
                )
            else:
                existing.value_json = serialized
                existing.updated_at = time.time()
            await sess.commit()

        return report

    async def clear_report(self) -> None:
        async with self.db.session_factory() as sess:
            row = await sess.get(Setting, NETEASE_PLAYLIST_REPORT_KEY)
            if row is not None:
                await sess.delete(row)
                await sess.commit()

    async def get_latest_report(self) -> dict[str, Any]:
        async with self.db.session_factory() as sess:
            row = await sess.get(Setting, NETEASE_PLAYLIST_REPORT_KEY)
            if row is None:
                return _empty_report()
            try:
                data = json.loads(row.value_json)
                if isinstance(data, dict):
                    return data
            except json.JSONDecodeError:
                pass
            return _empty_report()


def _extract_names(item: dict[str, Any], use_netease_names: bool) -> tuple[str, str, str]:
    if use_netease_names:
        title = _clean_text(item.get("netease_title") or item.get("title") or "")
        artists_raw = item.get("netease_artists") or (
            [item["netease_artist"]] if item.get("netease_artist") else []
        )
        artists = [_clean_text(str(a)) for a in artists_raw if _clean_text(str(a))]
    else:
        title = _clean_text(item.get("title") or item.get("netease_title") or "")
        raw_artist = _clean_text(item.get("artist") or "")
        artists = [
            _clean_text(p)
            for p in _MULTI_ARTIST_SEP_RE.split(raw_artist)
            if _clean_text(p)
        ]

    artist_space = " ".join(artists)
    artist_slash = " / ".join(artists)
    return title, artist_space, artist_slash


def _format_lines(
    items: list[dict[str, Any]],
    *,
    fmt: str,
    use_netease_names: bool,
) -> list[str]:
    lines: list[str] = []
    for idx, item in enumerate(items, start=1):
        title, artist_space, artist_slash = _extract_names(item, use_netease_names)
        if fmt == "numbered_space":
            line = f"{idx}. {title} {artist_space}".strip()
        elif fmt == "title_space_artist":
            line = f"{title} {artist_space}".strip()
        elif fmt == "title_dash_artist":
            line = f"{title} - {artist_slash}" if artist_slash else title
        elif fmt == "artist_dash_title":
            line = f"{artist_slash} - {title}" if artist_slash else title
        elif fmt == "netease_links":
            ne_id = str(item.get("netease_id") or "").strip()
            line = f"https://music.163.com/song?id={ne_id}"
        else:
            line = f"{idx}. {title} {artist_space}".strip()
        lines.append(line)
    return lines


def _render_csv(items: list[dict[str, Any]]) -> str:
    buf = io.StringIO()
    buf.write("\ufeff")
    writer = csv.writer(buf)
    writer.writerow(
        [
            "序号",
            "本地路径",
            "本地歌名",
            "本地歌手",
            "本地音质",
            "网易云ID",
            "网易云歌名",
            "网易云歌手",
            "网易云专辑",
            "网易云最高音质",
            "付费类型",
            "可升级音质",
            "匹配置信度",
            "网易云链接",
        ]
    )
    for idx, item in enumerate(items, start=1):
        writer.writerow(
            [
                idx,
                item.get("rel_path", ""),
                item.get("title", ""),
                item.get("artist", ""),
                item.get("local_quality_label", ""),
                item.get("netease_id", ""),
                item.get("netease_title", ""),
                item.get("netease_artist", ""),
                item.get("netease_album", ""),
                item.get("netease_quality_label", ""),
                _fee_label(str(item.get("netease_fee_type") or "")),
                "是" if item.get("can_upgrade") else "否",
                item.get("match_score", ""),
                item.get("netease_url", ""),
            ]
        )
    return buf.getvalue()


def render_playlist_export(
    matched_items: list[dict[str, Any]],
    *,
    track_ids: Optional[list[str]] = None,
    fmt: str = "numbered_space",
    use_netease_names: bool = True,
    dedup_by_netease_id: bool = True,
    exclude_paid_album: bool = True,
    only_upgrade: bool = False,
    min_netease_quality: str = "any",
    chunk_size: int = 0,
) -> dict[str, Any]:
    """Filter, deduplicate, format and optionally chunk matched items for export."""
    id_set = set(track_ids) if track_ids is not None else None
    min_rank = QUALITY_TIER_RANK.get(min_netease_quality, 0)

    filtered: list[dict[str, Any]] = []
    for item in matched_items:
        if id_set is not None and item.get("track_id") not in id_set:
            continue
        if exclude_paid_album and int(item.get("netease_fee") or 0) == 4:
            continue
        if only_upgrade and not bool(item.get("can_upgrade")):
            continue
        if int(item.get("netease_quality_rank") or 0) < min_rank:
            continue
        filtered.append(item)

    total_before_dedup = len(filtered)
    items: list[dict[str, Any]] = []
    seen_ne_ids: set[str] = set()
    for item in filtered:
        ne_id = str(item.get("netease_id") or "")
        if dedup_by_netease_id and ne_id:
            if ne_id in seen_ne_ids:
                continue
            seen_ne_ids.add(ne_id)
        items.append(item)

    duplicate_removed = total_before_dedup - len(items)
    ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")

    if fmt == "csv":
        text = _render_csv(items)
        filename = f"netease_download_playlist_{ts}.csv"
        chunks = (
            [
                {
                    "index": 1,
                    "start": 1,
                    "end": len(items),
                    "count": len(items),
                    "text": text,
                }
            ]
            if items
            else []
        )
    else:
        all_lines = _format_lines(items, fmt=fmt, use_netease_names=use_netease_names)
        text = "\n".join(all_lines)
        filename = f"netease_download_playlist_{ts}.txt"
        chunks = []
        if items:
            if chunk_size and chunk_size > 0 and len(items) > chunk_size:
                for batch_idx, offset in enumerate(range(0, len(items), chunk_size), start=1):
                    sub = items[offset : offset + chunk_size]
                    sub_lines = _format_lines(sub, fmt=fmt, use_netease_names=use_netease_names)
                    chunks.append(
                        {
                            "index": batch_idx,
                            "start": offset + 1,
                            "end": offset + len(sub),
                            "count": len(sub),
                            "text": "\n".join(sub_lines),
                        }
                    )
            else:
                chunks.append(
                    {
                        "index": 1,
                        "start": 1,
                        "end": len(items),
                        "count": len(items),
                        "text": text,
                    }
                )

    return {
        "format": fmt,
        "count": len(items),
        "total_before_dedup": total_before_dedup,
        "duplicate_removed": duplicate_removed,
        "filename": filename,
        "text": text,
        "chunks": chunks,
    }
