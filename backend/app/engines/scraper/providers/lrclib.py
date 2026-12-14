from __future__ import annotations

from app.engines.scraper.base import (
    BaseScraperProvider,
    LyricsBundle,
    ScrapedCandidate,
    SearchQuery,
)


class LRCLIBProvider(BaseScraperProvider):
    """LRCLIB open-source synced lyrics fallback provider."""

    name = "lrclib"
    capabilities = {"lyrics"}

    async def search_tracks(self, query: SearchQuery, limit: int = 5) -> list[ScrapedCandidate]:
        params: dict[str, str] = {}
        if query.title:
            params["track_name"] = query.title
        if query.artist:
            params["artist_name"] = query.artist
        if query.album:
            params["album_name"] = query.album
        if not params:
            return []

        url = "https://lrclib.net/api/search"
        async with self.make_client() as client:
            resp = await client.get(url, params=params)
            resp.raise_for_status()
            items = resp.json()

        if not isinstance(items, list):
            return []

        results: list[ScrapedCandidate] = []
        for s in items[:limit]:
            sid = str(s.get("id") or "")
            if not sid:
                continue
            synced = str(s.get("syncedLyrics") or "").strip()
            plain = str(s.get("plainLyrics") or "").strip()
            dur_s = float(s.get("duration") or 0)
            artist = str(s.get("artistName") or "").strip()
            results.append(
                ScrapedCandidate(
                    provider=self.name,
                    source_id=sid,
                    title=str(s.get("trackName") or "").strip(),
                    artist=artist,
                    artists=[artist] if artist else [],
                    album=str(s.get("albumName") or "").strip(),
                    duration_ms=int(round(dur_s * 1000)),
                    lyrics_original=synced or plain,
                    sources_used=[self.name],
                )
            )
        return results

    async def get_lyrics(self, candidate: ScrapedCandidate) -> LyricsBundle:
        if candidate.lyrics_original:
            return LyricsBundle(original=candidate.lyrics_original)
        return LyricsBundle()
