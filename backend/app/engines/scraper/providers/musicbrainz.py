from __future__ import annotations

from app.engines.scraper.base import (
    BaseScraperProvider,
    ScrapedCandidate,
    SearchQuery,
)
from app.engines.tag_engine import format_artists


class MusicBrainzProvider(BaseScraperProvider):
    """MusicBrainz WS2 recording search provider (canonical metadata, ISRC, Cover Art Archive)."""

    name = "musicbrainz"
    capabilities = {"metadata", "cover"}

    async def search_tracks(self, query: SearchQuery, limit: int = 6) -> list[ScrapedCandidate]:
        parts: list[str] = []
        if query.musicbrainz_recording_id:
            parts.append(f'rid:"{query.musicbrainz_recording_id}"')
        elif query.isrc:
            parts.append(f'isrc:"{query.isrc}"')
        else:
            if query.title:
                parts.append(f'recording:"{query.title}"')
            if query.artist:
                parts.append(f'artist:"{query.artist}"')
            if query.album:
                parts.append(f'release:"{query.album}"')
        if not parts:
            return []

        url = "https://musicbrainz.org/ws/2/recording"
        params = {"query": " AND ".join(parts), "fmt": "json", "limit": limit}
        headers = {"User-Agent": "Miufy/0.1 (https://github.com/miufy/miufy)"}
        async with self.make_client() as client:
            resp = await client.get(url, params=params, headers=headers)
            resp.raise_for_status()
            data = resp.json()

        recordings = data.get("recordings") or []
        results: list[ScrapedCandidate] = []
        for rec in recordings:
            rid = str(rec.get("id") or "")
            if not rid:
                continue
            credits = rec.get("artist-credit") or []
            artists = [
                str(c.get("name") or (c.get("artist") or {}).get("name") or "").strip()
                for c in credits
                if isinstance(c, dict)
            ]
            artists = [a for a in artists if a]
            releases = rec.get("releases") or []
            rel = releases[0] if releases else {}
            rel_id = str(rel.get("id") or "")
            date_s = str(rel.get("date") or rec.get("first-release-date") or "")
            year_s = date_s[:4] if len(date_s) >= 4 and date_s[:4].isdigit() else ""
            isrcs = rec.get("isrcs") or []
            cover_url = f"https://coverartarchive.org/release/{rel_id}/front-500" if rel_id else ""
            results.append(
                ScrapedCandidate(
                    provider=self.name,
                    source_id=rid,
                    title=str(rec.get("title") or "").strip(),
                    artist=format_artists(artists),
                    artists=artists,
                    album=str(rel.get("title") or "").strip(),
                    album_artist=artists[0] if artists else "",
                    date=date_s,
                    year=year_s,
                    duration_ms=int(rec.get("length") or 0),
                    isrc=str(isrcs[0]) if isrcs else "",
                    musicbrainz_recording_id=rid,
                    cover_url=cover_url,
                    cover_resolution=500 if cover_url else 0,
                    sources_used=[self.name],
                )
            )
        return results
