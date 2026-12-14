from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import asdict, dataclass, field
from typing import Any, Optional

import httpx

from app.services.settings_service import SourceConfig


@dataclass
class SearchQuery:
    title: str = ""
    artist: str = ""
    album: str = ""
    duration_ms: int = 0
    isrc: str = ""
    musicbrainz_recording_id: str = ""

    @property
    def keyword(self) -> str:
        parts = [p.strip() for p in (self.artist, self.title) if p and p.strip()]
        return " ".join(parts).strip() or self.album.strip()


@dataclass
class LyricsBundle:
    original: str = ""
    translation: str = ""

    @property
    def has_content(self) -> bool:
        return bool((self.original or "").strip())


@dataclass
class ScrapedCandidate:
    provider: str
    source_id: str
    title: str = ""
    artist: str = ""
    artists: list[str] = field(default_factory=list)
    album: str = ""
    album_artist: str = ""
    date: str = ""
    year: str = ""
    track_number: str = ""
    track_total: str = ""
    disc_number: str = ""
    disc_total: str = ""
    genre: str = ""
    duration_ms: int = 0
    isrc: str = ""
    musicbrainz_recording_id: str = ""
    cover_url: str = ""
    cover_resolution: int = 0
    artist_image_url: str = ""
    lyrics_original: str = ""
    lyrics_translation: str = ""
    lyrics_merged: str = ""
    score: float = 0.0
    score_breakdown: dict[str, float] = field(default_factory=dict)
    sources_used: list[str] = field(default_factory=list)
    llm_reasoning: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ScrapedCandidate:
        return cls(
            provider=str(data.get("provider", "")),
            source_id=str(data.get("source_id", "")),
            title=str(data.get("title", "")),
            artist=str(data.get("artist", "")),
            artists=list(data.get("artists") or []),
            album=str(data.get("album", "")),
            album_artist=str(data.get("album_artist", "")),
            date=str(data.get("date", "")),
            year=str(data.get("year", "")),
            track_number=str(data.get("track_number", "")),
            track_total=str(data.get("track_total", "")),
            disc_number=str(data.get("disc_number", "")),
            disc_total=str(data.get("disc_total", "")),
            genre=str(data.get("genre", "")),
            duration_ms=int(data.get("duration_ms") or 0),
            isrc=str(data.get("isrc", "")),
            musicbrainz_recording_id=str(data.get("musicbrainz_recording_id", "")),
            cover_url=str(data.get("cover_url", "")),
            cover_resolution=int(data.get("cover_resolution") or 0),
            artist_image_url=str(data.get("artist_image_url", "")),
            lyrics_original=str(data.get("lyrics_original", "")),
            lyrics_translation=str(data.get("lyrics_translation", "")),
            lyrics_merged=str(data.get("lyrics_merged", "")),
            score=float(data.get("score") or 0.0),
            score_breakdown=dict(data.get("score_breakdown") or {}),
            sources_used=list(data.get("sources_used") or []),
            llm_reasoning=str(data.get("llm_reasoning") or ""),
        )


class BaseScraperProvider(ABC):
    """Abstract contract for pluggable music metadata providers."""

    name: str = ""
    capabilities: set[str] = set()  # metadata, cover, lyrics, artist_image

    def __init__(self, config: SourceConfig, global_proxy: str = "") -> None:
        self.config = config
        self.global_proxy = global_proxy

    @property
    def proxy(self) -> Optional[str]:
        p = (self.config.proxy or self.global_proxy or "").strip()
        return p or None

    def make_client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            timeout=httpx.Timeout(self.config.timeout_sec),
            proxy=self.proxy,
            follow_redirects=True,
            headers={"User-Agent": "Miufy/0.1 (+https://github.com/miufy/miufy)"},
        )

    @abstractmethod
    async def search_tracks(self, query: SearchQuery, limit: int = 8) -> list[ScrapedCandidate]:
        """Search candidate tracks matching `query`."""

    async def get_lyrics(self, candidate: ScrapedCandidate) -> LyricsBundle:
        """Fetch original + optional translation lyrics for a candidate."""
        return LyricsBundle()

    async def get_cover_bytes(self, cover_url: str) -> Optional[bytes]:
        """Download cover image bytes from URL."""
        if not cover_url:
            return None
        try:
            async with self.make_client() as client:
                resp = await client.get(cover_url)
                if resp.status_code == 200 and resp.content:
                    return resp.content
        except Exception:
            return None
        return None

    async def get_artist_image(self, artist_name: str) -> Optional[str]:
        """Optionally return an artist portrait image URL."""
        return None

    async def health_check(self) -> tuple[bool, str]:
        """Perform a lightweight connectivity check."""
        try:
            results = await self.search_tracks(SearchQuery(artist="周传雄", title="青花"), limit=1)
            return True, f"Connected ({len(results)} result(s))"
        except Exception as exc:
            return False, str(exc)
