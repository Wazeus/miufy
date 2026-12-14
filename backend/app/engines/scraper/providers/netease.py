from __future__ import annotations

import datetime
from typing import Any, Optional

from app.engines.scraper.base import (
    BaseScraperProvider,
    LyricsBundle,
    ScrapedCandidate,
    SearchQuery,
)
from app.engines.tag_engine import format_artists


def _ms_to_date_year(ts_ms: Any) -> tuple[str, str]:
    try:
        val = int(ts_ms)
        if val <= 0:
            return "", ""
        dt = datetime.datetime.fromtimestamp(val / 1000.0, tz=datetime.timezone.utc)
        return dt.strftime("%Y-%m-%d"), str(dt.year)
    except Exception:
        return "", ""


_FEE_TYPE_MAP = {
    0: "free",
    1: "vip",
    4: "paid_album",
    8: "vip_hq",
}

_HIRES_LEVELS = {"jymaster", "sky", "jyeffect", "hires", "dolby"}


def parse_netease_song_availability(song: dict[str, Any]) -> Optional[dict[str, Any]]:
    """Parse a raw NetEase cloudsearch song dict into availability & quality metadata.

    NOTE: Only reads ``ar[].name`` and intentionally ignores ``alias``/``alia``
    because unofficial cover uploads often stuff popular singer names into aliases.
    """
    song_id = str(song.get("id") or "")
    if not song_id:
        return None

    title = str(song.get("name") or "").strip()
    ar_list = song.get("ar") or song.get("artists") or []
    artists = [str(a.get("name", "")).strip() for a in ar_list if a.get("name")]
    al = song.get("al") or song.get("album") or {}
    album = str(al.get("name") or "").strip()
    duration_ms = int(song.get("dt") or song.get("duration") or 0)

    privilege = song.get("privilege") or {}
    st_raw = privilege.get("st")
    st = int(st_raw) if st_raw is not None else 0
    fee_raw = privilege.get("fee")
    if fee_raw is None:
        fee_raw = song.get("fee") or 0
    fee = int(fee_raw)
    no_copyright_rcmd = song.get("noCopyrightRcmd")

    max_br = int(
        privilege.get("downloadMaxbr")
        or privilege.get("maxbr")
        or privilege.get("playMaxbr")
        or 0
    )
    max_br_level = str(
        privilege.get("downloadMaxBrLevel")
        or privilege.get("maxBrLevel")
        or privilege.get("playMaxBrLevel")
        or ""
    ).lower()

    hr_obj = song.get("hr")
    sq_obj = song.get("sq")
    h_obj = song.get("h")
    m_obj = song.get("m")
    l_obj = song.get("l")
    has_any_quality_obj = any(obj is not None for obj in (hr_obj, sq_obj, h_obj, m_obj, l_obj))

    available = (st >= 0) and (no_copyright_rcmd is None)
    if max_br <= 0 and not max_br_level and not has_any_quality_obj:
        available = False

    fee_type = _FEE_TYPE_MAP.get(fee, "other")

    if max_br_level in _HIRES_LEVELS or hr_obj is not None or max_br > 999000:
        quality_tier = "hires"
        quality_rank = 4
        quality_label = "超清母带" if max_br_level == "jymaster" else "Hi-Res"
    elif max_br_level == "lossless" or sq_obj is not None or max_br >= 999000:
        quality_tier = "lossless"
        quality_rank = 3
        quality_label = "无损 SQ"
    elif max_br_level == "exhigh" or h_obj is not None or max_br >= 320000:
        quality_tier = "exhigh"
        quality_rank = 2
        quality_label = "极高 320k"
    elif max_br_level in ("higher", "standard") or m_obj is not None or l_obj is not None or max_br >= 128000:
        quality_tier = "standard"
        quality_rank = 1
        quality_label = "较高 192k" if (max_br_level == "higher" or max_br >= 192000) else "标准 128k"
    else:
        quality_tier = "unknown"
        quality_rank = 0
        quality_label = "未知"

    best_obj_br = 0
    for obj in (hr_obj, sq_obj, h_obj, m_obj, l_obj):
        if isinstance(obj, dict) and obj.get("br"):
            best_obj_br = int(obj["br"])
            break
    max_kbps = (best_obj_br or max_br) // 1000

    return {
        "source_id": song_id,
        "title": title,
        "artist": format_artists(artists),
        "artists": artists,
        "album": album,
        "duration_ms": duration_ms,
        "st": st,
        "fee": fee,
        "fee_type": fee_type,
        "available": available,
        "max_br": max_br,
        "max_kbps": max_kbps,
        "max_br_level": max_br_level,
        "quality_tier": quality_tier,
        "quality_rank": quality_rank,
        "quality_label": quality_label,
    }


class NetEaseProvider(BaseScraperProvider):
    """NetEase Cloud Music provider (metadata, cover, bilingual lyrics, artist image)."""

    name = "netease"
    capabilities = {"metadata", "cover", "lyrics", "artist_image"}

    def _headers(self) -> dict[str, str]:
        headers = {
            "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/126.0.0.0 Safari/537.36",
            "Referer": "https://music.163.com/",
        }
        if self.config.cookie:
            headers["Cookie"] = self.config.cookie
        return headers

    async def _raw_search_songs(self, keyword: str, limit: int = 8) -> list[dict[str, Any]]:
        if not keyword:
            return []
        url = "https://music.163.com/api/cloudsearch/pc"
        params = {"s": keyword, "type": 1, "limit": limit, "offset": 0}
        async with self.make_client() as client:
            resp = await client.post(url, data=params, headers=self._headers())
            resp.raise_for_status()
            data = resp.json()
        return ((data.get("result") or {}).get("songs")) or []

    async def search_tracks(self, query: SearchQuery, limit: int = 8) -> list[ScrapedCandidate]:
        songs = await self._raw_search_songs(query.keyword, limit=limit)
        results: list[ScrapedCandidate] = []
        for s in songs:
            song_id = str(s.get("id") or "")
            if not song_id:
                continue
            ar_list = s.get("ar") or s.get("artists") or []
            artists = [str(a.get("name", "")).strip() for a in ar_list if a.get("name")]
            al = s.get("al") or s.get("album") or {}
            cover_url = str(al.get("picUrl") or "")
            date_s, year_s = _ms_to_date_year(s.get("publishTime") or al.get("publishTime"))
            artist_img = ""
            if ar_list and ar_list[0].get("picUrl"):
                artist_img = str(ar_list[0]["picUrl"])
            results.append(
                ScrapedCandidate(
                    provider=self.name,
                    source_id=song_id,
                    title=str(s.get("name") or "").strip(),
                    artist=format_artists(artists),
                    artists=artists,
                    album=str(al.get("name") or "").strip(),
                    album_artist=artists[0] if artists else "",
                    date=date_s,
                    year=year_s,
                    track_number=str(s.get("no") or "") if s.get("no") else "",
                    disc_number=str(s.get("cd") or "") if s.get("cd") else "",
                    duration_ms=int(s.get("dt") or s.get("duration") or 0),
                    cover_url=cover_url,
                    cover_resolution=1000 if cover_url else 0,
                    artist_image_url=artist_img,
                    sources_used=[self.name],
                )
            )
        return results

    async def search_tracks_with_availability(
        self, query: SearchQuery, limit: int = 8
    ) -> list[dict[str, Any]]:
        songs = await self._raw_search_songs(query.keyword, limit=limit)
        results: list[dict[str, Any]] = []
        for s in songs:
            parsed = parse_netease_song_availability(s)
            if parsed is not None:
                results.append(parsed)
        return results

    async def get_lyrics(self, candidate: ScrapedCandidate) -> LyricsBundle:
        if not candidate.source_id:
            return LyricsBundle()
        url = "https://music.163.com/api/song/lyric"
        params = {"id": candidate.source_id, "lv": -1, "tv": -1, "kv": -1}
        try:
            async with self.make_client() as client:
                resp = await client.get(url, params=params, headers=self._headers())
                resp.raise_for_status()
                data = resp.json()
            orig = str(((data.get("lrc") or {}).get("lyric")) or "").strip()
            trans = str(((data.get("tlyric") or {}).get("lyric")) or "").strip()
            return LyricsBundle(original=orig, translation=trans)
        except Exception:
            return LyricsBundle()

    async def get_artist_image(self, artist_name: str) -> Optional[str]:
        if not artist_name:
            return None
        try:
            async with self.make_client() as client:
                resp = await client.post(
                    "https://music.163.com/api/cloudsearch/pc",
                    data={"s": artist_name, "type": 100, "limit": 1},
                    headers=self._headers(),
                )
                resp.raise_for_status()
                data = resp.json()
            artists = ((data.get("result") or {}).get("artists")) or []
            if artists:
                return str(artists[0].get("picUrl") or artists[0].get("img1v1Url") or "") or None
        except Exception:
            return None
        return None
