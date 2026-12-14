from __future__ import annotations

import pytest

from app.db import Database
from app.engines.fingerprint import FingerprintEngine
from app.engines.scanner import LibraryScanner
from app.engines.scraper.base import ScrapedCandidate
from app.engines.scraper.registry import ScrapeResult
from app.engines.tag_engine import TagEngine
from app.models import Track
from app.services.settings_service import RuntimeSettings
from tests.conftest import make_test_audio


@pytest.mark.asyncio
async def test_fingerprint_identify_and_cn_enrichment(tmp_env, monkeypatch) -> None:
    cfg, music, _inbox, _data = tmp_env
    db = Database(cfg.db_path)
    await db.init_schema()
    tag_engine = TagEngine(cfg.cover_cache_path)
    scanner = LibraryScanner(db, cfg, tag_engine)

    class FakeScraper:
        async def search(self, query, settings, fetch_lyrics=True):
            assert query.title == "青花"
            best = ScrapedCandidate(
                provider="netease",
                source_id="99",
                title="青花",
                artist="周传雄",
                album="蓝色土耳其",
                year="2007",
                cover_url="https://example.com/cover.jpg",
                cover_resolution=1000,
                lyrics_original="[00:01.000]三月走过",
                lyrics_merged="[00:01.000]三月走过",
                score=96.0,
                sources_used=["netease"],
            )
            return ScrapeResult(candidates=[best], best=best, best_score=96.0, ambiguous=False)

    fp_engine = FingerprintEngine(db, FakeScraper())

    audio = make_test_audio(music / "unknown_file.flac")
    track = await scanner.index_single_file(audio, music)
    assert track is not None

    async def fake_extract(path):
        return 297, "AQADFAKEFINGERPRINT123456"

    async def fake_lookup(duration_sec, fp, api_key, proxy=""):
        assert api_key == "test-acoustid-key"
        assert fp == "AQADFAKEFINGERPRINT123456"
        return [
            {
                "score": 0.94,
                "recordings": [
                    {
                        "id": "mbid-001",
                        "title": "青花",
                        "duration": 297,
                        "artists": [{"name": "周传雄"}],
                        "releasegroups": [{"title": "蓝色土耳其"}],
                    }
                ],
            }
        ]

    monkeypatch.setattr(fp_engine, "extract_fingerprint", fake_extract)
    monkeypatch.setattr(fp_engine, "lookup_acoustid", fake_lookup)

    settings = RuntimeSettings(acoustid_api_key="test-acoustid-key")
    res = await fp_engine.identify_track(track.id, settings, enrich_cn=True)
    assert res["best"] is not None
    assert res["best"]["title"] == "青花"
    assert res["best"]["cover_url"] == "https://example.com/cover.jpg"
    assert res["best"]["lyrics_merged"] == "[00:01.000]三月走过"
    assert "acoustid" in res["best"]["sources_used"]
    assert "netease" in res["best"]["sources_used"]

    # Confirm fingerprint was cached in SQLite
    async with db.session_factory() as sess:
        saved = await sess.get(Track, track.id)
        assert saved is not None
        assert saved.fingerprint == "AQADFAKEFINGERPRINT123456"

    await db.dispose()
