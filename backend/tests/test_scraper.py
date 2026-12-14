from __future__ import annotations

import pytest

from app.db import Database
from app.engines.scraper.base import LyricsBundle, ScrapedCandidate, SearchQuery
from app.engines.scraper.lyrics import is_foreign_lyrics, merge_bilingual_lrc
from app.engines.scraper.registry import ScraperEngine
from app.engines.scraper.scoring import fuse_candidates, is_ambiguous, score_candidate
from app.services.settings_service import RuntimeSettings


def test_bilingual_lrc_merge_and_foreign_detection() -> None:
    orig = "[00:10.000]Hello world\n[00:15.200]Second line"
    trans = "[00:10.150]你好世界\n[00:15.050]第二行"
    assert is_foreign_lyrics(orig) is True
    assert is_foreign_lyrics("[00:10.000]三月走过 柳絮散落") is False

    merged = merge_bilingual_lrc(orig, trans, tolerance_ms=300, bilingual=True)
    assert "[00:10.000]Hello world\n[00:10.000]你好世界" in merged
    assert "[00:15.200]Second line\n[00:15.200]第二行" in merged

    orig_only = merge_bilingual_lrc(orig, trans, bilingual=False)
    assert "你好世界" not in orig_only


def test_scoring_ambiguity_and_fusion() -> None:
    q = SearchQuery(title="青花", artist="周传雄", album="蓝色土耳其", duration_ms=267000)

    c_netease = ScrapedCandidate(
        provider="netease",
        source_id="1",
        title="青花",
        artist="周传雄",
        album="蓝色土耳其",
        duration_ms=267500,
        cover_url="http://example.com/small.jpg",
        cover_resolution=500,
        lyrics_original="[00:01.000]三月走过",
    )
    c_itunes = ScrapedCandidate(
        provider="itunes",
        source_id="2",
        title="青花",
        artist="周传雄",
        album="蓝色土耳其",
        year="2007",
        duration_ms=267000,
        cover_url="http://example.com/1200.jpg",
        cover_resolution=1200,
    )
    c_wrong = ScrapedCandidate(
        provider="qq",
        source_id="3",
        title="青花瓷",
        artist="周杰伦",
        album="我很忙",
        duration_ms=239000,
    )

    s1 = score_candidate(q, c_netease)
    s2 = score_candidate(q, c_itunes)
    s3 = score_candidate(q, c_wrong)
    assert s1 >= 90
    assert s2 >= 90
    assert s3 < 60

    ranked = sorted([c_netease, c_itunes, c_wrong], key=lambda c: -c.score)
    assert is_ambiguous(ranked) is False

    fused = fuse_candidates(ranked, {"netease": 1, "itunes": 4, "qq": 2}, bilingual=True)
    assert fused is not None
    assert fused.cover_url == "http://example.com/1200.jpg"
    assert fused.lyrics_original == "[00:01.000]三月走过"
    assert fused.year == "2007"
    assert "netease" in fused.sources_used and "itunes" in fused.sources_used


def test_ambiguous_distinct_songs() -> None:
    c1 = ScrapedCandidate(provider="netease", source_id="1", title="Love Story", artist="Artist A", score=80.0)
    c2 = ScrapedCandidate(provider="qq", source_id="2", title="Love Story B", artist="Artist B", score=78.5)
    assert is_ambiguous([c1, c2]) is True


@pytest.mark.asyncio
async def test_scraper_engine_cache_and_orchestration(tmp_env, monkeypatch) -> None:
    cfg, _music, _inbox, _data = tmp_env
    db = Database(cfg.db_path)
    await db.init_schema()
    engine = ScraperEngine(db)
    settings = RuntimeSettings()
    for s in settings.sources:
        s.enabled = s.name in ("netease", "lrclib")

    call_count = {"netease": 0}

    class FakeNetEase:
        name = "netease"
        capabilities = {"metadata", "cover", "lyrics"}

        def __init__(self, config, global_proxy=""):
            pass

        async def search_tracks(self, query, limit=6):
            call_count["netease"] += 1
            return [
                ScrapedCandidate(
                    provider="netease",
                    source_id="100",
                    title="千古",
                    artist="阿兰",
                    album="花千骨 电视原声带",
                    duration_ms=225000,
                    cover_url="https://example.com/cover.jpg",
                    cover_resolution=1000,
                )
            ]

        async def get_lyrics(self, cand):
            return LyricsBundle(original="[00:01.000]夏日的午后")

    class FakeLrcLib:
        name = "lrclib"
        capabilities = {"lyrics"}

        def __init__(self, config, global_proxy=""):
            pass

        async def search_tracks(self, query, limit=6):
            return []

        async def get_lyrics(self, cand):
            return LyricsBundle()

    monkeypatch.setattr(
        "app.engines.scraper.registry.PROVIDER_CLASSES",
        {"netease": FakeNetEase, "lrclib": FakeLrcLib},
    )

    q = SearchQuery(title="千古", artist="阿兰", duration_ms=225000)
    r1 = await engine.search(q, settings)
    assert r1.best is not None
    assert r1.best_score >= 85
    assert r1.best.lyrics_merged == "[00:01.000]夏日的午后"
    assert call_count["netease"] == 1

    # Second call should hit SQLite scraper_cache
    r2 = await engine.search(q, settings)
    assert r2.best is not None
    assert call_count["netease"] == 1

    await db.dispose()


@pytest.mark.asyncio
async def test_qq_provider_smartbox_and_musicu_parsing(monkeypatch) -> None:
    import base64
    from app.engines.scraper.providers.qq import QQMusicProvider
    from app.services.settings_service import SourceConfig

    class FakeResponse:
        def __init__(self, data):
            self._data = data

        def raise_for_status(self):
            pass

        def json(self):
            return self._data

    class FakeClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def get(self, url, params=None, headers=None):
            assert "smartbox_new.fcg" in url
            return FakeResponse(
                {
                    "code": 0,
                    "data": {
                        "song": {
                            "itemlist": [
                                {"mid": "002MFDAV3rPFlo", "name": "青花", "singer": "周传雄"}
                            ]
                        },
                        "singer": {"itemlist": [{"mid": "001ABC", "name": "周传雄"}]},
                    },
                }
            )

        async def post(self, url, json=None, headers=None):
            assert "musicu.fcg" in url
            if "s0" in (json or {}):
                return FakeResponse(
                    {
                        "code": 0,
                        "s0": {
                            "code": 0,
                            "data": {
                                "track_info": {
                                    "mid": "002MFDAV3rPFlo",
                                    "name": "青花",
                                    "singer": [{"mid": "001ABC", "name": "周传雄"}],
                                    "album": {"mid": "001Vj7aX0PixwV", "name": "蓝色土耳其"},
                                    "time_public": "2007-10-24",
                                    "interval": 297,
                                    "index_album": 8,
                                    "index_cd": 0,
                                },
                                "info": {"genre": {"content": [{"value": "Pop"}]}},
                            },
                        },
                    }
                )
            return FakeResponse(
                {
                    "code": 0,
                    "req": {
                        "data": {
                            "lyric": base64.b64encode("[00:01.000]三月走过".encode("utf-8")).decode("ascii"),
                            "trans": base64.b64encode("[00:01.000]March passes".encode("utf-8")).decode("ascii"),
                        }
                    },
                }
            )

    provider = QQMusicProvider(SourceConfig(name="qq", display_name="QQ音乐"))
    monkeypatch.setattr(provider, "make_client", lambda: FakeClient())

    results = await provider.search_tracks(SearchQuery(artist="周传雄", title="青花"), limit=3)
    assert len(results) == 1
    c = results[0]
    assert c.source_id == "002MFDAV3rPFlo"
    assert c.album == "蓝色土耳其"
    assert c.year == "2007"
    assert c.duration_ms == 297000
    assert c.genre == "Pop"
    assert c.cover_url == "https://y.gtimg.cn/music/photo_new/T002R800x800M000001Vj7aX0PixwV.jpg"
    assert c.artist_image_url == "https://y.gtimg.cn/music/photo_new/T001R800x800M000001ABC.jpg"

    lrc = await provider.get_lyrics(c)
    assert lrc.original == "[00:01.000]三月走过"
    assert lrc.translation == "[00:01.000]March passes"

    art_url = await provider.get_artist_image("周传雄")
    assert art_url == "https://y.gtimg.cn/music/photo_new/T001R800x800M000001ABC.jpg"
