from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import time
from dataclasses import dataclass, field
from typing import Optional

from sqlalchemy import delete

from app.db import Database
from app.engines.scraper.base import BaseScraperProvider, ScrapedCandidate, SearchQuery
from app.engines.scraper.lyrics import merge_bilingual_lrc
from app.engines.scraper.providers.itunes import ITunesProvider
from app.engines.scraper.providers.kugou import KugouProvider
from app.engines.scraper.providers.lrclib import LRCLIBProvider
from app.engines.scraper.providers.musicbrainz import MusicBrainzProvider
from app.engines.scraper.providers.netease import NetEaseProvider
from app.engines.scraper.providers.qq import QQMusicProvider
from app.engines.scraper.scoring import fuse_candidates, is_ambiguous, score_candidate
from app.models import ScraperCache
from app.services.settings_service import RuntimeSettings, SourceConfig

logger = logging.getLogger(__name__)

PROVIDER_CLASSES: dict[str, type[BaseScraperProvider]] = {
    "netease": NetEaseProvider,
    "qq": QQMusicProvider,
    "kugou": KugouProvider,
    "itunes": ITunesProvider,
    "musicbrainz": MusicBrainzProvider,
    "lrclib": LRCLIBProvider,
}


@dataclass
class ScrapeResult:
    candidates: list[ScrapedCandidate] = field(default_factory=list)
    best: Optional[ScrapedCandidate] = None
    best_score: float = 0.0
    ambiguous: bool = False
    errors: dict[str, str] = field(default_factory=dict)


class _RateLimiter:
    def __init__(self) -> None:
        self._locks: dict[str, asyncio.Lock] = {}
        self._last_ts: dict[str, float] = {}

    async def acquire(self, key: str, qps: float) -> None:
        lock = self._locks.setdefault(key, asyncio.Lock())
        min_interval = 1.0 / max(0.05, qps)
        async with lock:
            now = time.monotonic()
            last = self._last_ts.get(key, 0.0)
            wait = min_interval - (now - last)
            if wait > 0:
                await asyncio.sleep(wait)
            self._last_ts[key] = time.monotonic()


class ScraperEngine:
    """Multi-source pluggable scraper with SQLite caching, rate limiting, scoring and fusion."""

    def __init__(self, db: Database) -> None:
        self.db = db
        self._rate_limiter = _RateLimiter()

    def build_provider(self, source_cfg: SourceConfig, global_proxy: str = "") -> BaseScraperProvider:
        cls = PROVIDER_CLASSES.get(source_cfg.name)
        if cls is None:
            raise ValueError(f"Unknown scraper provider: {source_cfg.name}")
        return cls(config=source_cfg, global_proxy=global_proxy)

    @staticmethod
    def _cache_key(provider_name: str, query: SearchQuery) -> str:
        raw = json.dumps(
            {
                "p": provider_name,
                "t": query.title.strip().lower(),
                "a": query.artist.strip().lower(),
                "al": query.album.strip().lower(),
                "isrc": query.isrc.strip().upper(),
                "mbid": query.musicbrainz_recording_id.strip(),
            },
            sort_keys=True,
            ensure_ascii=False,
        )
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    async def _get_cached(self, key: str) -> Optional[list[ScrapedCandidate]]:
        async with self.db.session_factory() as sess:
            row = await sess.get(ScraperCache, key)
            if row is None:
                return None
            if row.expires_at < time.time():
                await sess.delete(row)
                await sess.commit()
                return None
            try:
                data = json.loads(row.response_json)
                return [ScrapedCandidate.from_dict(item) for item in data]
            except Exception:
                return None

    async def _set_cached(
        self, key: str, provider_name: str, candidates: list[ScrapedCandidate], ttl_days: int
    ) -> None:
        if ttl_days <= 0:
            return
        expires = time.time() + ttl_days * 86400
        payload = json.dumps([c.to_dict() for c in candidates], ensure_ascii=False)
        async with self.db.session_factory() as sess:
            existing = await sess.get(ScraperCache, key)
            if existing is None:
                sess.add(
                    ScraperCache(
                        cache_key=key,
                        provider=provider_name,
                        response_json=payload,
                        expires_at=expires,
                        created_at=time.time(),
                    )
                )
            else:
                existing.response_json = payload
                existing.expires_at = expires
            await sess.commit()

    async def purge_expired_cache(self) -> int:
        async with self.db.session_factory() as sess:
            res = await sess.execute(delete(ScraperCache).where(ScraperCache.expires_at < time.time()))
            await sess.commit()
            return int(res.rowcount or 0)

    async def _search_one(
        self,
        source_cfg: SourceConfig,
        query: SearchQuery,
        settings: RuntimeSettings,
        force_refresh: bool,
        limit: int,
    ) -> tuple[str, list[ScrapedCandidate], Optional[str]]:
        key = self._cache_key(source_cfg.name, query)
        if not force_refresh and settings.cache_ttl_days > 0:
            cached = await self._get_cached(key)
            if cached is not None:
                return source_cfg.name, cached, None

        try:
            provider = self.build_provider(source_cfg, settings.global_proxy)
            await self._rate_limiter.acquire(source_cfg.name, source_cfg.rate_limit_qps)
            items = await provider.search_tracks(query, limit=limit)
            await self._set_cached(key, source_cfg.name, items, settings.cache_ttl_days)
            return source_cfg.name, items, None
        except Exception as exc:
            logger.warning("Provider %s search failed: %s", source_cfg.name, exc)
            return source_cfg.name, [], str(exc)

    async def search(
        self,
        query: SearchQuery,
        settings: RuntimeSettings,
        providers_override: Optional[list[str]] = None,
        force_refresh: bool = False,
        fetch_lyrics: bool = True,
        limit_per_source: int = 6,
    ) -> ScrapeResult:
        enabled = settings.sorted_enabled_sources()
        if providers_override:
            wanted = {p.lower() for p in providers_override}
            enabled = [s for s in enabled if s.name in wanted]

        if not enabled:
            return ScrapeResult()

        tasks = [
            self._search_one(src, query, settings, force_refresh, limit_per_source)
            for src in enabled
        ]
        raw_results = await asyncio.gather(*tasks)

        all_candidates: list[ScrapedCandidate] = []
        errors: dict[str, str] = {}
        priority_map = {s.name: s.priority for s in settings.sources}

        for name, items, err in raw_results:
            if err:
                errors[name] = err
            for c in items:
                score_candidate(query, c)
                all_candidates.append(c)

        all_candidates.sort(
            key=lambda c: (-c.score, priority_map.get(c.provider, 999))
        )

        if not all_candidates:
            return ScrapeResult(candidates=[], best=None, best_score=0.0, ambiguous=False, errors=errors)

        ambiguous = is_ambiguous(all_candidates)
        best = fuse_candidates(
            all_candidates,
            provider_priority=priority_map,
            bilingual=settings.bilingual_lyrics,
            tolerance_ms=settings.bilingual_tolerance_ms,
        )

        if fetch_lyrics and best is not None and not best.lyrics_original:
            await self.enrich_lyrics(best, all_candidates, settings)

        return ScrapeResult(
            candidates=all_candidates[:20],
            best=best,
            best_score=best.score if best else 0.0,
            ambiguous=ambiguous,
            errors=errors,
        )

    async def enrich_lyrics(
        self,
        target: ScrapedCandidate,
        peers: list[ScrapedCandidate],
        settings: RuntimeSettings,
    ) -> None:
        """Fetch synced lyrics (with optional translation) from primary or matching peer providers."""
        ordered: list[ScrapedCandidate] = [target]
        for p in peers:
            if p.provider == target.provider and p.source_id == target.source_id:
                continue
            if p.score >= max(60.0, target.score - 20.0):
                ordered.append(p)

        for cand in ordered:
            src_cfg = settings.get_source(cand.provider)
            if src_cfg is None:
                continue
            provider = self.build_provider(src_cfg, settings.global_proxy)
            if "lyrics" not in provider.capabilities:
                continue
            if cand.lyrics_original:
                target.lyrics_original = cand.lyrics_original
                target.lyrics_translation = cand.lyrics_translation or target.lyrics_translation
                break
            await self._rate_limiter.acquire(cand.provider, src_cfg.rate_limit_qps)
            bundle = await provider.get_lyrics(cand)
            if bundle.has_content:
                target.lyrics_original = bundle.original
                if bundle.translation:
                    target.lyrics_translation = bundle.translation
                if cand.provider not in target.sources_used:
                    target.sources_used.append(cand.provider)
                break

        if target.lyrics_original:
            target.lyrics_merged = merge_bilingual_lrc(
                target.lyrics_original,
                target.lyrics_translation,
                tolerance_ms=settings.bilingual_tolerance_ms,
                bilingual=settings.bilingual_lyrics,
            )

    async def download_cover(self, cover_url: str, settings: RuntimeSettings, preferred_provider: str = "") -> Optional[bytes]:
        if not cover_url:
            return None
        src_cfg = settings.get_source(preferred_provider) or (settings.sources[0] if settings.sources else None)
        if src_cfg is None:
            return None
        provider = self.build_provider(src_cfg, settings.global_proxy)
        return await provider.get_cover_bytes(cover_url)

    async def fetch_artist_image(self, artist_name: str, settings: RuntimeSettings) -> Optional[bytes]:
        if not artist_name:
            return None
        for src_cfg in settings.sorted_enabled_sources():
            provider = self.build_provider(src_cfg, settings.global_proxy)
            if "artist_image" not in provider.capabilities:
                continue
            url = await provider.get_artist_image(artist_name)
            if url:
                return await provider.get_cover_bytes(url)
        return None

    async def test_source(self, source_name: str, settings: RuntimeSettings) -> tuple[bool, str]:
        src_cfg = settings.get_source(source_name)
        if src_cfg is None:
            return False, f"Unknown source: {source_name}"
        provider = self.build_provider(src_cfg, settings.global_proxy)
        return await provider.health_check()
