from __future__ import annotations

import re

from app.engines.scraper.base import (
    BaseScraperProvider,
    ScrapedCandidate,
    SearchQuery,
)

_SIZE_RE = re.compile(r"\d+x\d+bb\.jpg$")


class ITunesProvider(BaseScraperProvider):
    """iTunes Search API provider (strong for Western/JP tracks and high-res covers)."""

    name = "itunes"
    capabilities = {"metadata", "cover"}

    async def search_tracks(self, query: SearchQuery, limit: int = 8) -> list[ScrapedCandidate]:
        keyword = query.keyword
        if not keyword:
            return []
        url = "https://itunes.apple.com/search"
        params = {
            "term": keyword,
            "media": "music",
            "entity": "song",
            "limit": limit,
        }
        async with self.make_client() as client:
            resp = await client.get(url, params=params)
            resp.raise_for_status()
            data = resp.json()

        items = data.get("results") or []
        results: list[ScrapedCandidate] = []
        for s in items:
            track_id = str(s.get("trackId") or "")
            if not track_id:
                continue
            art = str(s.get("artworkUrl100") or "")
            cover_url = _SIZE_RE.sub("1200x1200bb.jpg", art) if art else ""
            release = str(s.get("releaseDate") or "")
            date_s = release[:10] if len(release) >= 10 else ""
            year_s = release[:4] if len(release) >= 4 and release[:4].isdigit() else ""
            artist = str(s.get("artistName") or "").strip()
            results.append(
                ScrapedCandidate(
                    provider=self.name,
                    source_id=track_id,
                    title=str(s.get("trackName") or "").strip(),
                    artist=artist,
                    artists=[artist] if artist else [],
                    album=str(s.get("collectionName") or "").strip(),
                    album_artist=str(s.get("collectionArtistName") or artist).strip(),
                    date=date_s,
                    year=year_s,
                    track_number=str(s.get("trackNumber") or "") if s.get("trackNumber") else "",
                    track_total=str(s.get("trackCount") or "") if s.get("trackCount") else "",
                    disc_number=str(s.get("discNumber") or "") if s.get("discNumber") else "",
                    disc_total=str(s.get("discCount") or "") if s.get("discCount") else "",
                    genre=str(s.get("primaryGenreName") or "").strip(),
                    duration_ms=int(s.get("trackTimeMillis") or 0),
                    cover_url=cover_url,
                    cover_resolution=1200 if cover_url else 0,
                    sources_used=[self.name],
                )
            )
        return results
