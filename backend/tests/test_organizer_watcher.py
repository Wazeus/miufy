from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy import select

from app.core.events import EventBus
from app.db import Database
from app.engines.organizer import Organizer
from app.engines.scanner import LibraryScanner, is_excluded_path
from app.engines.scraper.base import ScrapedCandidate
from app.engines.scraper.registry import ScrapeResult
from app.engines.tag_engine import TagEngine, TrackMetadata
from app.engines.watcher import HybridWatcher
from app.models import ReviewItem, Track
from app.services.settings_service import RuntimeSettings
from tests.conftest import make_test_audio, make_test_jpeg


@pytest.mark.asyncio
async def test_exclude_rules_and_case_insensitive_reuse(tmp_env) -> None:
    cfg, music, _inbox, _data = tmp_env
    settings = RuntimeSettings()

    assert is_excluded_path(music / "attachments" / "a" / "song.flac", music, settings) is True
    assert is_excluded_path(music / "_cleanup_report" / "report.flac", music, settings) is True
    assert is_excluded_path(music / "Artist" / ".hidden.flac", music, settings) is True
    assert is_excluded_path(music / "Artist" / "downloading.part", music, settings) is True
    assert is_excluded_path(music / "周传雄" / "蓝色土耳其" / "青花.flac", music, settings) is False

    # Existing "Beyond" directory should be reused when tag says "BEYOND"
    existing_artist_dir = music / "Beyond"
    existing_artist_dir.mkdir(parents=True)

    db = Database(cfg.db_path)
    await db.init_schema()
    org = Organizer(db, cfg, TagEngine(cfg.cover_cache_path))
    target = org.render_target_path(
        TrackMetadata(artist="BEYOND", album="乐与怒", title="海阔天空"),
        ".flac",
        settings,
    )
    assert target.parent.parent.name == "Beyond"
    assert target.name == "海阔天空.flac"
    await db.dispose()


@pytest.mark.asyncio
async def test_standard_three_level_template_and_fallbacks(tmp_env) -> None:
    cfg, music, _inbox, _data = tmp_env
    settings = RuntimeSettings()
    db = Database(cfg.db_path)
    await db.init_schema()
    org = Organizer(db, cfg, TagEngine(cfg.cover_cache_path))

    # Full example: 周杰伦/[2001] 范特西/01 - 爱在西元前.flac
    t1 = org.render_target_path(
        TrackMetadata(title="爱在西元前", artist="周杰伦", album_artist="周杰伦", album="范特西", year="2001", track_number="1"),
        ".flac",
        settings,
    )
    assert t1.relative_to(music).as_posix() == "周杰伦/[2001] 范特西/01 - 爱在西元前.flac"

    # Missing album_artist falls back to primary artist
    t2 = org.render_target_path(
        TrackMetadata(title="因为爱情", artist="陈奕迅; 王菲", album="Stranger Under My Skin", year="2011", track_number="3"),
        ".flac",
        settings,
    )
    assert t2.relative_to(music).as_posix() == "陈奕迅/[2011] Stranger Under My Skin/03 - 因为爱情.flac"

    # Explicit Various Artists compilation
    t3 = org.render_target_path(
        TrackMetadata(title="千古", artist="阿兰", album_artist="Various Artists", album="花千骨 电视原声带", year="2015", track_number="2"),
        ".flac",
        settings,
    )
    assert t3.relative_to(music).as_posix() == "Various Artists/[2015] 花千骨 电视原声带/02 - 千古.flac"

    # Missing year and track_number omit wrappers cleanly while preserving real brackets/hyphens
    t4 = org.render_target_path(
        TrackMetadata(title="Song - Live", artist="Artist A", album="Album [Deluxe]"),
        ".flac",
        settings,
    )
    assert t4.relative_to(music).as_posix() == "Artist A/Album [Deluxe]/Song - Live.flac"

    await db.dispose()


@pytest.mark.asyncio
async def test_watcher_auto_organize_and_review_routing(tmp_env) -> None:
    cfg, music, inbox, _data = tmp_env
    db = Database(cfg.db_path)
    await db.init_schema()
    bus = EventBus()
    tag_engine = TagEngine(cfg.cover_cache_path)
    scanner = LibraryScanner(db, cfg, tag_engine)
    organizer = Organizer(db, cfg, tag_engine)

    class FakeScraper:
        async def search(self, query, settings, **kwargs):
            if "青花" in query.title:
                best = ScrapedCandidate(
                    provider="netease",
                    source_id="1",
                    title="青花",
                    artist="周传雄",
                    album="蓝色土耳其",
                    year="2007",
                    cover_url="http://example.com/c.jpg",
                    lyrics_original="[00:01.000]三月走过",
                    lyrics_merged="[00:01.000]三月走过",
                    score=96.0,
                )
                return ScrapeResult(candidates=[best], best=best, best_score=96.0, ambiguous=False)
            low = ScrapedCandidate(
                provider="netease",
                source_id="2",
                title="Unknown Match",
                artist="Someone",
                score=42.0,
            )
            return ScrapeResult(candidates=[low], best=low, best_score=42.0, ambiguous=False)

        async def download_cover(self, url, settings, preferred_provider=""):
            return make_test_jpeg()

        async def fetch_artist_image(self, artist_name, settings):
            return make_test_jpeg((80, 80, 200))

    watcher = HybridWatcher(db, cfg, bus, tag_engine, FakeScraper(), scanner, organizer)
    settings = RuntimeSettings(write_artist_images=True, confidence_threshold=85)

    # 1. High-score track -> auto-organized with cover.jpg, album.jpg, .lrc & artist images
    good_file = make_test_audio(inbox / "周传雄 - 青花.flac")
    outcome_good = await watcher.process_new_file(good_file, inbox, settings)
    assert outcome_good == "auto_organized"
    expected_audio = music / "周传雄" / "[2007] 蓝色土耳其" / "青花.flac"
    assert expected_audio.is_file()
    assert not good_file.exists()
    assert (expected_audio.parent / "cover.jpg").is_file()
    assert (expected_audio.parent / "album.jpg").is_file()
    assert expected_audio.with_suffix(".lrc").is_file()
    assert (expected_audio.parent.parent / "artist.jpg").is_file()
    assert (expected_audio.parent.parent / "folder.jpg").is_file()

    # 2. Low-score track -> untouched on disk, pushed into review queue
    bad_file = make_test_audio(inbox / "mystery_track.mp3")
    outcome_bad = await watcher.process_new_file(bad_file, inbox, settings)
    assert outcome_bad == "review"
    assert bad_file.is_file()

    async with db.session_factory() as sess:
        reviews = (await sess.execute(select(ReviewItem))).scalars().all()
        assert len(reviews) == 1
        assert reviews[0].reason == "low_score"
        assert reviews[0].status == "open"
        tracks = (await sess.execute(select(Track))).scalars().all()
        assert len(tracks) == 2

    # 3. Duplicate check on already organized file returns skipped
    assert await watcher.process_new_file(expected_audio, music, settings) == "skipped"

    await db.dispose()


@pytest.mark.asyncio
async def test_watcher_ignores_preexisting_files_on_poll_and_catches_new_file(tmp_env) -> None:
    import asyncio

    cfg, music, _inbox, _data = tmp_env
    cfg.inbox_dir = ""
    db = Database(cfg.db_path)
    await db.init_schema()
    bus = EventBus()
    tag_engine = TagEngine(cfg.cover_cache_path)
    scanner = LibraryScanner(db, cfg, tag_engine)
    organizer = Organizer(db, cfg, tag_engine)

    class FakeScraper:
        async def search(self, query, settings, **kwargs):
            if "青花" in query.title:
                best = ScrapedCandidate(
                    provider="netease",
                    source_id="1",
                    title="青花",
                    artist="周传雄",
                    album="蓝色土耳其",
                    year="2007",
                    cover_url="http://example.com/c.jpg",
                    lyrics_original="[00:01.000]三月走过",
                    lyrics_merged="[00:01.000]三月走过",
                    score=96.0,
                )
                return ScrapeResult(candidates=[best], best=best, best_score=96.0, ambiguous=False)
            return ScrapeResult(candidates=[], best=None, best_score=0.0, ambiguous=False)

        async def download_cover(self, url, settings, preferred_provider=""):
            return make_test_jpeg()

        async def fetch_artist_image(self, artist_name, settings):
            return None

    # Create pre-existing file in music BEFORE watcher.start()
    existing_file = make_test_audio(music / "OldArtist" / "OldAlbum" / "OldArtist - Existing.flac")
    existing_bytes = existing_file.read_bytes()

    settings = RuntimeSettings(watcher_enabled=True, watch_music_root=True, watcher_debounce_sec=0.5)
    from app.services.settings_service import save_settings

    await save_settings(db, settings)
    watcher = HybridWatcher(db, cfg, bus, tag_engine, FakeScraper(), scanner, organizer)
    await watcher.start(settings)
    try:
        # Poll should ignore pre-existing baseline track
        await watcher._poll_once(settings)
        if watcher._pending_tasks:
            await asyncio.gather(*list(watcher._pending_tasks), return_exceptions=True)

        assert existing_file.is_file()
        assert existing_file.read_bytes() == existing_bytes
        async with db.session_factory() as sess:
            reviews = (await sess.execute(select(ReviewItem))).scalars().all()
            assert len(reviews) == 0

        # Drop a brand-new file AFTER start; poll should detect & auto-organize it
        new_file = make_test_audio(music / "周传雄 - 青花.flac")
        await watcher._poll_once(settings)
        if watcher._pending_tasks:
            await asyncio.gather(*list(watcher._pending_tasks), return_exceptions=True)

        organized = music / "周传雄" / "[2007] 蓝色土耳其" / "青花.flac"
        assert organized.is_file()
        assert not new_file.exists()
        assert existing_file.is_file()
        assert existing_file.read_bytes() == existing_bytes
    finally:
        await watcher.stop()
        await db.dispose()
