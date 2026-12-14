from __future__ import annotations

import asyncio
import json
import logging
import shutil
import time
from pathlib import Path
from typing import Any, Optional

import httpx

from app.db import Database
from app.engines.scraper.base import ScrapedCandidate, SearchQuery
from app.engines.scraper.registry import ScraperEngine
from app.engines.tag_engine import format_artists
from app.models import Track
from app.services.settings_service import RuntimeSettings

logger = logging.getLogger(__name__)


class FingerprintEngine:
    """Chromaprint (fpcalc) + AcoustID lookup with CN multi-source metadata enrichment."""

    def __init__(self, db: Database, scraper: ScraperEngine) -> None:
        self.db = db
        self.scraper = scraper
        self._lock = asyncio.Lock()
        self._last_ts = 0.0

    @staticmethod
    def is_available() -> bool:
        return shutil.which("fpcalc") is not None

    async def extract_fingerprint(self, path: Path) -> tuple[int, str]:
        fpcalc = shutil.which("fpcalc")
        if not fpcalc:
            raise RuntimeError("fpcalc is not installed on this system (install libchromaprint-tools)")
        if not path.is_file():
            raise FileNotFoundError(f"Audio file not found: {path}")

        proc = await asyncio.create_subprocess_exec(
            fpcalc,
            "-json",
            str(path),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await proc.communicate()
        if proc.returncode != 0:
            err_msg = stderr.decode("utf-8", errors="ignore").strip()
            raise RuntimeError(f"fpcalc failed (exit {proc.returncode}): {err_msg}")
        data = json.loads(stdout.decode("utf-8", errors="ignore"))
        duration = int(round(float(data.get("duration") or 0)))
        fp = str(data.get("fingerprint") or "").strip()
        if not fp:
            raise RuntimeError("fpcalc returned an empty fingerprint")
        return duration, fp

    async def _rate_limit(self) -> None:
        # AcoustID recommends <= 3 req/sec
        async with self._lock:
            now = time.monotonic()
            wait = 0.35 - (now - self._last_ts)
            if wait > 0:
                await asyncio.sleep(wait)
            self._last_ts = time.monotonic()

    async def lookup_acoustid(
        self,
        duration_sec: int,
        fingerprint: str,
        api_key: str,
        proxy: str = "",
    ) -> list[dict[str, Any]]:
        if not api_key or not api_key.strip():
            raise ValueError("AcoustID API Key is not configured")
        await self._rate_limit()
        url = "https://api.acoustid.org/v2/lookup"
        data = {
            "client": api_key.strip(),
            "meta": "recordings releasegroups compress",
            "duration": str(int(duration_sec)),
            "fingerprint": fingerprint,
        }
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(15.0),
            proxy=proxy.strip() or None,
            headers={"User-Agent": "Miufy/0.1 (+https://github.com/miufy/miufy)"},
        ) as client:
            resp = await client.post(url, data=data)
            resp.raise_for_status()
            payload = resp.json()

        if payload.get("status") != "ok":
            err = (payload.get("error") or {}).get("message") or "Unknown AcoustID error"
            raise RuntimeError(f"AcoustID error: {err}")
        return list(payload.get("results") or [])

    @staticmethod
    def _acoustid_results_to_candidates(results: list[dict[str, Any]]) -> list[ScrapedCandidate]:
        candidates: list[ScrapedCandidate] = []
        seen_ids: set[str] = set()
        for res in results:
            score_pct = round(float(res.get("score") or 0.0) * 100.0, 2)
            for rec in res.get("recordings") or []:
                rid = str(rec.get("id") or "").strip()
                if not rid or rid in seen_ids:
                    continue
                seen_ids.add(rid)
                title = str(rec.get("title") or "").strip()
                artists_raw = rec.get("artists") or []
                artists = [str(a.get("name") or "").strip() for a in artists_raw if isinstance(a, dict) and a.get("name")]
                rgs = rec.get("releasegroups") or []
                album = ""
                if rgs and isinstance(rgs[0], dict):
                    album = str(rgs[0].get("title") or "").strip()
                dur_s = float(rec.get("duration") or 0.0)
                candidates.append(
                    ScrapedCandidate(
                        provider="acoustid",
                        source_id=rid,
                        title=title,
                        artist=format_artists(artists),
                        artists=artists,
                        album=album,
                        album_artist=artists[0] if artists else "",
                        duration_ms=int(round(dur_s * 1000)) if dur_s else 0,
                        musicbrainz_recording_id=rid,
                        score=score_pct,
                        score_breakdown={"fingerprint": score_pct},
                        sources_used=["acoustid"],
                    )
                )
        candidates.sort(key=lambda c: -c.score)
        return candidates[:10]

    async def identify_track(
        self,
        track_id: str,
        settings: RuntimeSettings,
        enrich_cn: bool = True,
    ) -> dict[str, Any]:
        api_key = (settings.acoustid_api_key or "").strip()
        if not api_key:
            raise ValueError("请先在「系统设置」中配置 AcoustID API Key（可在 acoustid.org 免费申请）")

        async with self.db.session_factory() as sess:
            track = await sess.get(Track, track_id)
            if track is None:
                raise LookupError("Track not found")
            path = Path(track.path)
            cached_fp = track.fingerprint or ""
            dur_sec = int(round(track.duration_ms / 1000.0)) if track.duration_ms else 0

        if not path.is_file():
            raise FileNotFoundError(f"Audio file not found: {path}")

        if cached_fp and dur_sec > 0:
            duration_sec, fp = dur_sec, cached_fp
        else:
            duration_sec, fp = await self.extract_fingerprint(path)
            async with self.db.session_factory() as sess:
                t = await sess.get(Track, track_id)
                if t is not None:
                    t.fingerprint = fp
                    t.updated_at = time.time()
                    await sess.commit()

        raw_results = await self.lookup_acoustid(
            duration_sec,
            fp,
            api_key=api_key,
            proxy=settings.global_proxy,
        )
        candidates = self._acoustid_results_to_candidates(raw_results)
        best: Optional[ScrapedCandidate] = candidates[0] if candidates else None

        # Secondary CN source enrichment for high-res covers & bilingual lyrics
        if enrich_cn and best is not None and best.title:
            try:
                q = SearchQuery(
                    title=best.title,
                    artist=best.artist,
                    album=best.album,
                    duration_ms=best.duration_ms or duration_sec * 1000,
                    musicbrainz_recording_id=best.musicbrainz_recording_id,
                )
                enrich_res = await self.scraper.search(q, settings, fetch_lyrics=True)
                if enrich_res.best is not None and enrich_res.best_score >= 75:
                    enriched = enrich_res.best
                    if not best.cover_url and enriched.cover_url:
                        best.cover_url = enriched.cover_url
                        best.cover_resolution = enriched.cover_resolution
                    if not best.album and enriched.album:
                        best.album = enriched.album
                    if not best.year and enriched.year:
                        best.year = enriched.year
                        best.date = enriched.date or enriched.year
                    if not best.lyrics_original and enriched.lyrics_original:
                        best.lyrics_original = enriched.lyrics_original
                        best.lyrics_translation = enriched.lyrics_translation
                        best.lyrics_merged = enriched.lyrics_merged
                    if not best.artist_image_url and enriched.artist_image_url:
                        best.artist_image_url = enriched.artist_image_url
                    for src in enriched.sources_used:
                        if src not in best.sources_used:
                            best.sources_used.append(src)
                    candidates = [best] + [c for c in enrich_res.candidates[:5] if c.source_id != best.source_id]
            except Exception as exc:
                logger.warning("CN enrichment after AcoustID failed: %s", exc)

        return {
            "track_id": track_id,
            "duration_sec": duration_sec,
            "fingerprint_prefix": fp[:32],
            "best": best.to_dict() if best else None,
            "candidates": [c.to_dict() for c in candidates],
        }
