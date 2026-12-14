from __future__ import annotations

import base64

from app.engines.scraper.base import (
    BaseScraperProvider,
    LyricsBundle,
    ScrapedCandidate,
    SearchQuery,
)
from app.engines.tag_engine import format_artists


class KugouProvider(BaseScraperProvider):
    """Kugou Music provider (fallback for older Chinese tracks and synced LRC)."""

    name = "kugou"
    capabilities = {"metadata", "cover", "lyrics"}

    def _headers(self) -> dict[str, str]:
        headers = {
            "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/126.0.0.0 Safari/537.36",
        }
        if self.config.cookie:
            headers["Cookie"] = self.config.cookie
        return headers

    async def search_tracks(self, query: SearchQuery, limit: int = 8) -> list[ScrapedCandidate]:
        keyword = query.keyword
        if not keyword:
            return []
        url = "http://mobilecdn.kugou.com/api/v3/search/song"
        params = {"format": "json", "keyword": keyword, "page": 1, "pagesize": limit}
        async with self.make_client() as client:
            resp = await client.get(url, params=params, headers=self._headers())
            resp.raise_for_status()
            data = resp.json()

        info = ((data.get("data") or {}).get("info")) or []
        results: list[ScrapedCandidate] = []
        for s in info:
            song_hash = str(s.get("hash") or "")
            if not song_hash:
                continue
            artist_name = str(s.get("singername") or "").strip()
            artists = [a.strip() for a in artist_name.split("、") if a.strip()]
            duration_s = int(s.get("duration") or 0)
            results.append(
                ScrapedCandidate(
                    provider=self.name,
                    source_id=song_hash,
                    title=str(s.get("songname") or "").strip(),
                    artist=format_artists(artists) or artist_name,
                    artists=artists,
                    album=str(s.get("album_name") or "").strip(),
                    album_artist=artists[0] if artists else "",
                    duration_ms=duration_s * 1000,
                    sources_used=[self.name],
                )
            )
        return results

    async def get_lyrics(self, candidate: ScrapedCandidate) -> LyricsBundle:
        if not candidate.source_id:
            return LyricsBundle()
        try:
            async with self.make_client() as client:
                s_resp = await client.get(
                    "http://krcs.kugou.com/search",
                    params={
                        "ver": 1,
                        "man": "yes",
                        "client": "mobi",
                        "hash": candidate.source_id,
                        "duration": candidate.duration_ms or 0,
                        "keyword": f"{candidate.artist} - {candidate.title}",
                    },
                    headers=self._headers(),
                )
                s_resp.raise_for_status()
                s_data = s_resp.json()
                cands = s_data.get("candidates") or []
                if not cands:
                    return LyricsBundle()
                c0 = cands[0]
                dl_resp = await client.get(
                    "http://lyrics.kugou.com/download",
                    params={
                        "ver": 1,
                        "client": "pc",
                        "id": c0.get("id"),
                        "accesskey": c0.get("accesskey"),
                        "fmt": "lrc",
                        "charset": "utf8",
                    },
                    headers=self._headers(),
                )
                dl_resp.raise_for_status()
                dl_data = dl_resp.json()
                content_b64 = dl_data.get("content") or ""
                if not content_b64:
                    return LyricsBundle()
                text = base64.b64decode(content_b64).decode("utf-8", errors="ignore").strip()
                return LyricsBundle(original=text)
        except Exception:
            return LyricsBundle()
