from __future__ import annotations

import base64
from typing import Any, Optional

from app.engines.scraper.base import (
    BaseScraperProvider,
    LyricsBundle,
    ScrapedCandidate,
    SearchQuery,
)
from app.engines.tag_engine import format_artists


def _decode_b64_text(val: Any) -> str:
    if not val:
        return ""
    try:
        return base64.b64decode(str(val)).decode("utf-8", errors="ignore").strip()
    except Exception:
        return ""


class QQMusicProvider(BaseScraperProvider):
    """QQ Music provider using smartbox_new.fcg + batched musicu.fcg APIs.

    Tencent retired the legacy `c.y.qq.com/soso/fcgi-bin/client_search_cp` endpoint (HTTP 500).
    When a user supplies a Cookie, `DoSearchForQQMusicDesktop` is attempted first; otherwise
    (or if it returns empty), we fall back cleanly to `smartbox_new.fcg` + batched
    `get_song_detail_yqq` for full album/cover/year/duration/genre metadata.
    """

    name = "qq"
    capabilities = {"metadata", "cover", "lyrics", "artist_image"}

    def _headers(self) -> dict[str, str]:
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/126.0.0.0 Safari/537.36",
            "Referer": "https://y.qq.com/",
        }
        if self.config.cookie:
            headers["Cookie"] = self.config.cookie
        return headers

    def _map_track_info(self, s: dict[str, Any], genre: str = "") -> Optional[ScrapedCandidate]:
        songmid = str(s.get("mid") or s.get("songmid") or "").strip()
        if not songmid:
            return None
        singers = s.get("singer") or []
        artists = [str(sg.get("name", "")).strip() for sg in singers if isinstance(sg, dict) and sg.get("name")]
        singer_mid = str(singers[0].get("mid") or "").strip() if singers and isinstance(singers[0], dict) else ""
        artist_img = (
            f"https://y.gtimg.cn/music/photo_new/T001R800x800M000{singer_mid}.jpg"
            if singer_mid
            else ""
        )
        album_obj = s.get("album") or {}
        album_name = str(album_obj.get("name") or s.get("albumname") or "").strip()
        album_mid = str(album_obj.get("mid") or s.get("albummid") or "").strip()
        cover_url = (
            f"https://y.gtimg.cn/music/photo_new/T002R800x800M000{album_mid}.jpg"
            if album_mid
            else ""
        )
        pub_date = str(s.get("time_public") or album_obj.get("time_public") or "").strip()
        year_s = pub_date[:4] if len(pub_date) >= 4 and pub_date[:4].isdigit() else ""
        duration_s = int(s.get("interval") or 0)
        return ScrapedCandidate(
            provider=self.name,
            source_id=songmid,
            title=str(s.get("name") or s.get("songname") or "").strip(),
            artist=format_artists(artists),
            artists=artists,
            album=album_name,
            album_artist=artists[0] if artists else "",
            date=pub_date,
            year=year_s,
            track_number=str(s.get("index_album") or "") if s.get("index_album") else "",
            disc_number=str(s.get("index_cd") or "") if s.get("index_cd") else "",
            genre=genre,
            duration_ms=duration_s * 1000,
            cover_url=cover_url,
            cover_resolution=800 if cover_url else 0,
            artist_image_url=artist_img,
            sources_used=[self.name],
        )

    async def _search_desktop(self, client: Any, keyword: str, limit: int) -> list[ScrapedCandidate]:
        payload = {
            "comm": {"ct": "19", "cv": "1859", "uin": "0"},
            "req_0": {
                "module": "music.search.SearchCgiService",
                "method": "DoSearchForQQMusicDesktop",
                "param": {
                    "query": keyword,
                    "search_type": 0,
                    "page_num": 1,
                    "num_per_page": limit,
                    "remoteplace": "txt.yqq.center",
                    "searchid": "",
                },
            },
        }
        resp = await client.post(
            "https://u.y.qq.com/cgi-bin/musicu.fcg",
            json=payload,
            headers=self._headers(),
        )
        resp.raise_for_status()
        data = resp.json()
        songs = ((((data.get("req_0") or {}).get("data") or {}).get("body") or {}).get("song") or {}).get("list") or []
        out: list[ScrapedCandidate] = []
        for s in songs:
            if isinstance(s, dict):
                cand = self._map_track_info(s)
                if cand is not None:
                    out.append(cand)
        return out

    async def _search_smartbox(self, client: Any, keyword: str, limit: int) -> list[dict[str, Any]]:
        resp = await client.get(
            "https://c.y.qq.com/splcloud/fcgi-bin/smartbox_new.fcg",
            params={"format": "json", "key": keyword},
            headers=self._headers(),
        )
        resp.raise_for_status()
        data = resp.json()
        items = (((data.get("data") or {}).get("song")) or {}).get("itemlist") or []
        return [it for it in items[:limit] if isinstance(it, dict) and it.get("mid")]

    async def search_tracks(self, query: SearchQuery, limit: int = 8) -> list[ScrapedCandidate]:
        keyword = query.keyword
        if not keyword:
            return []

        async with self.make_client() as client:
            # Optional fast path when Cookie is configured
            if self.config.cookie:
                try:
                    desktop_res = await self._search_desktop(client, keyword, limit)
                    if desktop_res:
                        return desktop_res
                except Exception:
                    pass

            # Primary cookie-free path: smartbox_new.fcg + batched get_song_detail_yqq
            sb_items = await self._search_smartbox(client, keyword, limit)
            if not sb_items and query.title.strip() and query.title.strip() != keyword:
                sb_items = await self._search_smartbox(client, query.title.strip(), limit)
            if not sb_items:
                return []

            detail_payload: dict[str, Any] = {"comm": {"ct": 24, "cv": 0}}
            for idx, item in enumerate(sb_items):
                detail_payload[f"s{idx}"] = {
                    "module": "music.pf_song_detail_svr",
                    "method": "get_song_detail_yqq",
                    "param": {"song_mid": str(item["mid"])},
                }

            detail_data: dict[str, Any] = {}
            try:
                det_resp = await client.post(
                    "https://u.y.qq.com/cgi-bin/musicu.fcg",
                    json=detail_payload,
                    headers=self._headers(),
                )
                det_resp.raise_for_status()
                detail_data = det_resp.json()
            except Exception:
                detail_data = {}

            results: list[ScrapedCandidate] = []
            for idx, item in enumerate(sb_items):
                mid = str(item.get("mid") or "").strip()
                det_block = ((detail_data.get(f"s{idx}") or {}).get("data")) or {}
                track_info = det_block.get("track_info") or {}
                if isinstance(track_info, dict) and track_info.get("mid"):
                    info_block = det_block.get("info") or {}
                    genre_list = (info_block.get("genre") or {}).get("content") or []
                    genre = str(genre_list[0].get("value") or "").strip() if genre_list and isinstance(genre_list[0], dict) else ""
                    cand = self._map_track_info(track_info, genre=genre)
                    if cand is not None:
                        results.append(cand)
                        continue

                # Fallback to basic smartbox fields if detail fetch missed this entry
                singer = str(item.get("singer") or "").strip()
                artists = [a.strip() for a in singer.split("/") if a.strip()]
                results.append(
                    ScrapedCandidate(
                        provider=self.name,
                        source_id=mid,
                        title=str(item.get("name") or "").strip(),
                        artist=singer,
                        artists=artists,
                        album_artist=artists[0] if artists else "",
                        sources_used=[self.name],
                    )
                )
            return results

    async def get_lyrics(self, candidate: ScrapedCandidate) -> LyricsBundle:
        if not candidate.source_id:
            return LyricsBundle()
        async with self.make_client() as client:
            # Primary: musicu.fcg GetPlayLyricInfo
            try:
                payload = {
                    "comm": {"ct": 24, "cv": 0},
                    "req": {
                        "module": "music.musichallSong.PlayLyricInfo",
                        "method": "GetPlayLyricInfo",
                        "param": {"songMID": candidate.source_id, "trans": 1, "roma": 0},
                    },
                }
                resp = await client.post(
                    "https://u.y.qq.com/cgi-bin/musicu.fcg",
                    json=payload,
                    headers=self._headers(),
                )
                resp.raise_for_status()
                req_data = ((resp.json().get("req") or {}).get("data")) or {}
                orig = _decode_b64_text(req_data.get("lyric"))
                trans = _decode_b64_text(req_data.get("trans"))
                if orig:
                    return LyricsBundle(original=orig, translation=trans)
            except Exception:
                pass

            # Fallback: legacy fcg_query_lyric_new.fcg
            try:
                resp = await client.get(
                    "https://c.y.qq.com/lyric/fcgi-bin/fcg_query_lyric_new.fcg",
                    params={"songmid": candidate.source_id, "format": "json", "nobase64": 0},
                    headers=self._headers(),
                )
                resp.raise_for_status()
                data = resp.json()
                orig = _decode_b64_text(data.get("lyric"))
                trans = _decode_b64_text(data.get("trans"))
                return LyricsBundle(original=orig, translation=trans)
            except Exception:
                return LyricsBundle()

    async def get_artist_image(self, artist_name: str) -> Optional[str]:
        if not artist_name:
            return None
        try:
            async with self.make_client() as client:
                resp = await client.get(
                    "https://c.y.qq.com/splcloud/fcgi-bin/smartbox_new.fcg",
                    params={"format": "json", "key": artist_name},
                    headers=self._headers(),
                )
                resp.raise_for_status()
                singers = (((resp.json().get("data") or {}).get("singer")) or {}).get("itemlist") or []
                if singers and isinstance(singers[0], dict) and singers[0].get("mid"):
                    mid = str(singers[0]["mid"]).strip()
                    return f"https://y.gtimg.cn/music/photo_new/T001R800x800M000{mid}.jpg"
        except Exception:
            return None
        return None
