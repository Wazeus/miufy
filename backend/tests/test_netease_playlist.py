from __future__ import annotations

import time
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.config import AppConfig
from app.db import Database
from app.engines.netease_playlist import (
    NETEASE_AVAIL_CACHE_PROVIDER,
    NetEasePlaylistEngine,
    evaluate_netease_candidate,
    render_playlist_export,
)
from app.engines.scraper.base import SearchQuery
from app.engines.scraper.providers.netease import parse_netease_song_availability
from app.engines.scraper.registry import ScraperEngine
from app.main import create_app
from app.models import Track
from app.services.settings_service import RuntimeSettings


def _make_raw_song(
    *,
    song_id: int,
    name: str,
    artists: list[str],
    album: str = "测试专辑",
    dt: int = 240_000,
    st: int = 0,
    fee: int = 1,
    max_br: int = 999_000,
    max_br_level: str = "lossless",
    no_copyright_rcmd: Any = None,
    alias: list[str] | None = None,
    hr: dict[str, Any] | None = None,
    sq: dict[str, Any] | None = None,
    h: dict[str, Any] | None = None,
) -> dict[str, Any]:
    ar = []
    for a in artists:
        entry: dict[str, Any] = {"name": a}
        if alias:
            entry["alias"] = alias
            entry["alia"] = alias
        ar.append(entry)
    return {
        "id": song_id,
        "name": name,
        "ar": ar,
        "al": {"name": album},
        "dt": dt,
        "fee": fee,
        "noCopyrightRcmd": no_copyright_rcmd,
        "hr": hr,
        "sq": sq,
        "h": h,
        "privilege": {
            "st": st,
            "fee": fee,
            "dl": 0,  # unauthenticated requests return dl=0 even when downloadable
            "pl": 0,
            "maxbr": max_br,
            "downloadMaxbr": max_br,
            "maxBrLevel": max_br_level,
            "downloadMaxBrLevel": max_br_level,
        },
    }


def test_parse_netease_song_availability() -> None:
    vip_lossless = parse_netease_song_availability(
        _make_raw_song(
            song_id=189602,
            name="青花",
            artists=["周传雄"],
            st=0,
            fee=1,
            max_br=999000,
            max_br_level="lossless",
            sq={"br": 993732},
        )
    )
    assert vip_lossless is not None
    assert vip_lossless["available"] is True
    assert vip_lossless["fee_type"] == "vip"
    assert vip_lossless["quality_tier"] == "lossless"
    assert vip_lossless["quality_rank"] == 3
    assert vip_lossless["max_kbps"] == 993

    hires_song = parse_netease_song_availability(
        _make_raw_song(
            song_id=200001,
            name="测试 Hi-Res",
            artists=["歌手A"],
            st=0,
            fee=8,
            max_br=999000,
            max_br_level="hires",
            hr={"br": 1765313},
        )
    )
    assert hires_song is not None
    assert hires_song["available"] is True
    assert hires_song["fee_type"] == "vip_hq"
    assert hires_song["quality_tier"] == "hires"
    assert hires_song["quality_rank"] == 4

    grey_song = parse_netease_song_availability(
        _make_raw_song(
            song_id=200002,
            name="下架歌曲",
            artists=["歌手B"],
            st=-200,
            fee=0,
            max_br=320000,
            max_br_level="exhigh",
        )
    )
    assert grey_song is not None
    assert grey_song["available"] is False

    rcmd_grey = parse_netease_song_availability(
        _make_raw_song(
            song_id=200003,
            name="无版权歌曲",
            artists=["歌手C"],
            st=0,
            fee=0,
            no_copyright_rcmd={"type": 1},
        )
    )
    assert rcmd_grey is not None
    assert rcmd_grey["available"] is False

    paid_album = parse_netease_song_availability(
        _make_raw_song(
            song_id=200004,
            name="数字专辑单曲",
            artists=["歌手D"],
            st=0,
            fee=4,
            max_br=999000,
            max_br_level="lossless",
        )
    )
    assert paid_album is not None
    assert paid_album["available"] is True
    assert paid_album["fee_type"] == "paid_album"

    # Spam alias must never leak into artists
    spam = parse_netease_song_availability(
        _make_raw_song(
            song_id=3440441479,
            name="晴天",
            artists=["Jay"],
            alias=["周杰伦", "林俊杰"],
        )
    )
    assert spam is not None
    assert spam["artists"] == ["Jay"]
    assert "周杰伦" not in spam["artist"]


def test_strict_matching_rejects_covers_and_wrong_artists() -> None:
    jay_query = SearchQuery(title="晴天", artist="周杰伦", duration_ms=269_000)

    cover_item = parse_netease_song_availability(
        _make_raw_song(
            song_id=2668397359,
            name="晴天 (原唱 周杰伦)",
            artists=["RyaVocal"],
            dt=270_000,
        )
    )
    spam_item = parse_netease_song_availability(
        _make_raw_song(
            song_id=3440441479,
            name="晴天",
            artists=["Jay"],
            alias=["周杰伦"],
            dt=112_000,
        )
    )
    assert cover_item is not None and spam_item is not None
    _, cover_valid = evaluate_netease_candidate(jay_query, "晴天 叶惠美", cover_item)
    _, spam_valid = evaluate_netease_candidate(jay_query, "晴天 叶惠美", spam_item)
    assert cover_valid is False
    assert spam_valid is False

    # Studio preferred over Live when duration is identical
    jj_query = SearchQuery(title="江南", artist="林俊杰", duration_ms=268_000)
    studio = parse_netease_song_availability(
        _make_raw_song(song_id=108914, name="江南", artists=["林俊杰"], dt=268_000)
    )
    live = parse_netease_song_availability(
        _make_raw_song(song_id=108779, name="江南 (Live)", artists=["林俊杰"], dt=268_000)
    )
    assert studio is not None and live is not None
    s_studio, v_studio = evaluate_netease_candidate(jj_query, "江南 第二天堂", studio)
    s_live, v_live = evaluate_netease_candidate(jj_query, "江南 第二天堂", live)
    assert v_studio is True and v_live is True
    assert s_studio > s_live

    # G.E.M.邓紫棋 matches 邓紫棋
    gem_query = SearchQuery(title="泡沫", artist="邓紫棋", duration_ms=258_000)
    gem_item = parse_netease_song_availability(
        _make_raw_song(song_id=233931, name="泡沫", artists=["G.E.M.邓紫棋"], dt=258_866)
    )
    assert gem_item is not None
    s_gem, v_gem = evaluate_netease_candidate(gem_query, "泡沫 Xposed", gem_item)
    assert v_gem is True
    assert s_gem >= 80.0


@pytest.mark.asyncio
async def test_netease_playlist_engine_scan_cache_and_quality_filters(tmp_env, monkeypatch) -> None:
    cfg, music, _inbox, _data = tmp_env
    db = Database(cfg.db_path)
    await db.init_schema()
    scraper = ScraperEngine(db)
    engine = NetEasePlaylistEngine(db, scraper)
    settings = RuntimeSettings()

    tracks = [
        Track(
            id="t1",
            path=str(music / "周传雄 - 青花.mp3"),
            rel_path="周传雄 - 青花.mp3",
            title="青花",
            artist="周传雄",
            album="蓝色土耳其",
            format="mp3",
            bitrate_kbps=128,
            duration_ms=297_500,
            lossless=False,
        ),
        Track(
            id="t2",
            path=str(music / "林俊杰 - 江南.flac"),
            rel_path="林俊杰 - 江南.flac",
            title="江南",
            artist="林俊杰",
            album="第二天堂",
            format="flac",
            bitrate_kbps=980,
            duration_ms=267_900,
            lossless=True,
        ),
        Track(
            id="t3",
            path=str(music / "灰色 - 下架.mp3"),
            rel_path="灰色 - 下架.mp3",
            title="下架",
            artist="灰色",
            format="mp3",
            bitrate_kbps=320,
            duration_ms=200_000,
            lossless=False,
        ),
        Track(
            id="t4",
            path=str(music / "周杰伦 - 晴天.mp3"),
            rel_path="周杰伦 - 晴天.mp3",
            title="晴天",
            artist="周杰伦",
            format="mp3",
            bitrate_kbps=192,
            duration_ms=269_000,
            lossless=False,
        ),
        Track(
            id="t5",
            path=str(music / "付费 - 专辑.mp3"),
            rel_path="付费 - 专辑.mp3",
            title="专辑",
            artist="付费",
            format="mp3",
            bitrate_kbps=128,
            duration_ms=210_000,
            lossless=False,
        ),
    ]
    async with db.session_factory() as sess:
        sess.add_all(tracks)
        await sess.commit()

    preview = await engine.preview_scope(settings, scope="all")
    assert preview["counts"] == {
        "all": 5,
        "non_lossless": 4,
        "below_320": 3,
        "below_192": 2,
    }

    calls = {"count": 0}

    async def fake_search(self, query: SearchQuery, limit: int = 8):
        calls["count"] += 1
        if "青花" in query.title:
            return [
                parse_netease_song_availability(
                    _make_raw_song(
                        song_id=189602,
                        name="青花",
                        artists=["周传雄"],
                        album="蓝色土耳其",
                        dt=297_506,
                        st=0,
                        fee=1,
                        max_br=999_000,
                        max_br_level="lossless",
                        sq={"br": 993732},
                    )
                )
            ]
        if "江南" in query.title:
            return [
                parse_netease_song_availability(
                    _make_raw_song(
                        song_id=108914,
                        name="江南",
                        artists=["林俊杰"],
                        album="第二天堂",
                        dt=267_946,
                        st=0,
                        fee=1,
                        max_br=999_000,
                        max_br_level="lossless",
                        sq={"br": 900000},
                    )
                )
            ]
        if "下架" in query.title:
            return [
                parse_netease_song_availability(
                    _make_raw_song(
                        song_id=900001,
                        name="下架",
                        artists=["灰色"],
                        dt=200_000,
                        st=-200,
                        fee=0,
                    )
                )
            ]
        if "晴天" in query.title:
            return [
                parse_netease_song_availability(
                    _make_raw_song(
                        song_id=2668397359,
                        name="晴天 (原唱 周杰伦)",
                        artists=["RyaVocal"],
                        dt=269_000,
                        st=0,
                        fee=8,
                    )
                )
            ]
        if "专辑" in query.title:
            return [
                parse_netease_song_availability(
                    _make_raw_song(
                        song_id=900002,
                        name="专辑",
                        artists=["付费"],
                        dt=210_000,
                        st=0,
                        fee=4,
                        max_br=999_000,
                        max_br_level="lossless",
                    )
                )
            ]
        return []

    monkeypatch.setattr(
        "app.engines.scraper.providers.netease.NetEaseProvider.search_tracks_with_availability",
        fake_search,
    )

    report = await engine.scan(settings, scope="all", quality_filter="all", min_score=80.0)
    assert report["scanned_tracks"] == 5
    assert report["matched_count"] == 3  # 青花, 江南, 付费专辑
    assert report["upgradeable_count"] == 2  # 青花, 付费专辑 (江南 already lossless)
    assert report["no_copyright_count"] == 1  # 下架
    assert report["not_found_count"] == 1  # 晴天 (rejected cover)
    assert calls["count"] == 5

    by_id = {it["track_id"]: it for it in report["matched"]}
    assert by_id["t1"]["can_upgrade"] is True
    assert by_id["t2"]["can_upgrade"] is False
    assert by_id["t5"]["netease_fee"] == 4

    # Persisted report round-trip
    loaded = await engine.get_latest_report()
    assert loaded["matched_count"] == 3

    # Second scan hits ScraperCache (provider=netease_avail) with 0 live calls
    await engine.scan(settings, scope="all", quality_filter="all", min_score=80.0)
    assert calls["count"] == 5

    # force_refresh bypasses cache
    await engine.scan(
        settings, scope="all", quality_filter="all", min_score=80.0, force_refresh=True
    )
    assert calls["count"] == 10

    # Verify cache provider isolation
    async with db.session_factory() as sess:
        from sqlalchemy import select
        from app.models import ScraperCache

        providers = list((await sess.execute(select(ScraperCache.provider))).scalars().all())
        assert providers and all(p == NETEASE_AVAIL_CACHE_PROVIDER for p in providers)

    await db.dispose()


def test_render_playlist_export_formats_dedup_and_chunks() -> None:
    matched = [
        {
            "track_id": "1",
            "rel_path": "a.mp3",
            "title": "青花 (old)",
            "artist": "周传雄",
            "local_quality_label": "MP3 128kbps",
            "netease_id": "189602",
            "netease_title": "青花",
            "netease_artist": "周传雄",
            "netease_artists": ["周传雄"],
            "netease_album": "蓝色土耳其",
            "netease_quality_label": "无损 SQ",
            "netease_quality_rank": 3,
            "netease_fee": 1,
            "netease_fee_type": "vip",
            "can_upgrade": True,
            "match_score": 98.0,
            "netease_url": "https://music.163.com/#/song?id=189602",
        },
        {
            "track_id": "2",
            "rel_path": "a_dup.mp3",
            "title": "青花",
            "artist": "周传雄",
            "local_quality_label": "MP3 192kbps",
            "netease_id": "189602",  # duplicate netease_id
            "netease_title": "青花",
            "netease_artist": "周传雄",
            "netease_artists": ["周传雄"],
            "netease_album": "蓝色土耳其",
            "netease_quality_label": "无损 SQ",
            "netease_quality_rank": 3,
            "netease_fee": 1,
            "netease_fee_type": "vip",
            "can_upgrade": True,
            "match_score": 99.0,
            "netease_url": "https://music.163.com/#/song?id=189602",
        },
        {
            "track_id": "3",
            "rel_path": "b.mp3",
            "title": "泡沫",
            "artist": "邓紫棋",
            "local_quality_label": "MP3 128kbps",
            "netease_id": "233931",
            "netease_title": "泡沫",
            "netease_artist": "G.E.M.邓紫棋",
            "netease_artists": ["G.E.M.邓紫棋"],
            "netease_album": "Xposed",
            "netease_quality_label": "无损 SQ",
            "netease_quality_rank": 3,
            "netease_fee": 1,
            "netease_fee_type": "vip",
            "can_upgrade": True,
            "match_score": 96.0,
            "netease_url": "https://music.163.com/#/song?id=233931",
        },
        {
            "track_id": "4",
            "rel_path": "c.mp3",
            "title": "数字专辑",
            "artist": "歌手X",
            "local_quality_label": "MP3 128kbps",
            "netease_id": "400001",
            "netease_title": "数字专辑",
            "netease_artist": "歌手X",
            "netease_artists": ["歌手X"],
            "netease_album": "付费专辑",
            "netease_quality_label": "极高 320k",
            "netease_quality_rank": 2,
            "netease_fee": 4,
            "netease_fee_type": "paid_album",
            "can_upgrade": True,
            "match_score": 95.0,
            "netease_url": "https://music.163.com/#/song?id=400001",
        },
        {
            "track_id": "5",
            "rel_path": "d.flac",
            "title": "江南",
            "artist": "林俊杰",
            "local_quality_label": "FLAC 无损",
            "netease_id": "108914",
            "netease_title": "江南",
            "netease_artist": "林俊杰",
            "netease_artists": ["林俊杰"],
            "netease_album": "第二天堂",
            "netease_quality_label": "无损 SQ",
            "netease_quality_rank": 3,
            "netease_fee": 1,
            "netease_fee_type": "vip",
            "can_upgrade": False,
            "match_score": 99.0,
            "netease_url": "https://music.163.com/#/song?id=108914",
        },
    ]

    res = render_playlist_export(
        matched,
        fmt="numbered_space",
        use_netease_names=True,
        dedup_by_netease_id=True,
        exclude_paid_album=True,
        only_upgrade=True,
        min_netease_quality="lossless",
    )
    assert res["count"] == 2
    assert res["duplicate_removed"] == 1
    assert res["text"] == "1. 青花 周传雄\n2. 泡沫 G.E.M.邓紫棋"

    res_dash = render_playlist_export(matched, fmt="title_dash_artist", exclude_paid_album=True)
    assert "青花 - 周传雄" in res_dash["text"]

    res_artist = render_playlist_export(matched, fmt="artist_dash_title", exclude_paid_album=True)
    assert "周传雄 - 青花" in res_artist["text"]

    res_links = render_playlist_export(matched, fmt="netease_links", exclude_paid_album=True)
    assert res_links["text"].splitlines()[0] == "https://music.163.com/song?id=189602"

    res_csv = render_playlist_export(matched, fmt="csv", exclude_paid_album=True)
    assert res_csv["text"].startswith("\ufeff")
    assert res_csv["filename"].endswith(".csv")
    assert "网易云ID" in res_csv["text"]

    res_chunks = render_playlist_export(
        matched,
        fmt="numbered_space",
        exclude_paid_album=True,
        only_upgrade=False,
        chunk_size=2,
    )
    assert res_chunks["count"] == 3
    assert len(res_chunks["chunks"]) == 2
    assert res_chunks["chunks"][0]["text"] == "1. 青花 周传雄\n2. 泡沫 G.E.M.邓紫棋"
    assert res_chunks["chunks"][1]["text"] == "1. 江南 林俊杰"


def test_netease_playlist_api_endpoints(tmp_env, monkeypatch) -> None:
    cfg, music, inbox, data = tmp_env
    app_cfg = AppConfig(
        music_dir=str(music),
        inbox_dir=str(inbox),
        data_dir=str(data),
        auth_disabled=True,
        log_level="WARNING",
    )

    async def fake_search(self, query: SearchQuery, limit: int = 8):
        return [
            parse_netease_song_availability(
                _make_raw_song(
                    song_id=189602,
                    name="青花",
                    artists=["周传雄"],
                    album="蓝色土耳其",
                    dt=297_506,
                    st=0,
                    fee=1,
                    max_br=999_000,
                    max_br_level="lossless",
                    sq={"br": 993732},
                )
            )
        ]

    monkeypatch.setattr(
        "app.engines.scraper.providers.netease.NetEaseProvider.search_tracks_with_availability",
        fake_search,
    )

    app = create_app(app_cfg, start_watcher=False)
    with TestClient(app) as client:
        import asyncio

        async def _seed():
            async with app.state.db.session_factory() as sess:
                sess.add(
                    Track(
                        id="api-t1",
                        path=str(music / "周传雄 - 青花.mp3"),
                        rel_path="周传雄 - 青花.mp3",
                        title="青花",
                        artist="周传雄",
                        album="蓝色土耳其",
                        format="mp3",
                        bitrate_kbps=128,
                        duration_ms=297_500,
                        lossless=False,
                    )
                )
                await sess.commit()

        asyncio.run(_seed())

        r_prev = client.post("/api/netease-playlist/preview-scope", json={"scope": "all"})
        assert r_prev.status_code == 200
        assert r_prev.json()["counts"]["all"] == 1
        assert r_prev.json()["counts"]["below_192"] == 1

        r_scan = client.post(
            "/api/netease-playlist/scan",
            json={"scope": "all", "quality_filter": "non_lossless", "min_score": 80},
        )
        assert r_scan.status_code == 200
        task_id = r_scan.json()["task_id"]

        # Wait briefly for in-process task worker
        deadline = time.time() + 5.0
        status = ""
        while time.time() < deadline:
            rt = client.get(f"/api/tasks/{task_id}")
            status = rt.json()["status"]
            if status in ("succeeded", "failed", "cancelled"):
                break
            time.sleep(0.05)
        assert status == "succeeded"

        r_rep = client.get("/api/netease-playlist/report")
        assert r_rep.status_code == 200
        rep = r_rep.json()
        assert rep["matched_count"] == 1
        assert rep["active_task"] is None

        r_exp = client.post(
            "/api/netease-playlist/export",
            json={"format": "numbered_space"},
        )
        assert r_exp.status_code == 200
        assert r_exp.json()["text"] == "1. 青花 周传雄"

        r_dl = client.post(
            "/api/netease-playlist/export/download",
            json={"format": "numbered_space"},
        )
        assert r_dl.status_code == 200
        assert "attachment;" in r_dl.headers.get("content-disposition", "")
        assert r_dl.content.decode("utf-8") == "1. 青花 周传雄"

        r_del = client.delete("/api/netease-playlist/report")
        assert r_del.status_code == 200
        assert r_del.json() == {"ok": True}

        r_after = client.get("/api/netease-playlist/report")
        assert r_after.status_code == 200
        assert r_after.json()["generated_at"] is None
        assert r_after.json()["matched_count"] == 0
