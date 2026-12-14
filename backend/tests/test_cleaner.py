from __future__ import annotations

import os
from pathlib import Path

import pytest

from app.db import Database
from app.engines.cleaner import LibraryCleaner
from app.engines.organizer import Organizer
from app.engines.scanner import LibraryScanner
from app.engines.tag_engine import TagEngine, TrackMetadata
from app.services.settings_service import RuntimeSettings
from app.services.trash_service import TrashService
from tests.conftest import make_test_audio


@pytest.mark.asyncio
async def test_opencc_and_regex_clean_preview_execute(tmp_env) -> None:
    cfg, music, _inbox, _data = tmp_env
    db = Database(cfg.db_path)
    await db.init_schema()
    tag_engine = TagEngine(cfg.cover_cache_path)
    scanner = LibraryScanner(db, cfg, tag_engine)
    organizer = Organizer(db, cfg, tag_engine)
    trash = TrashService(db, cfg, scanner)
    cleaner = LibraryCleaner(db, cfg, tag_engine, organizer, trash)
    settings = RuntimeSettings()

    f = make_test_audio(music / "test.flac")
    tag_engine.write(
        f,
        TrackMetadata(title="01. 藍色土耳其 [MP3]  ", artist="周傳雄", album="藍色土耳其"),
        mode="overwrite_all",
    )
    track = await scanner.index_single_file(f, music, force=True)
    assert track is not None

    # OpenCC t2s preview & execute
    diff_t2s = await cleaner.preview_opencc([track.id], mode="t2s", fields=["title", "artist", "album"])
    assert len(diff_t2s) == 1
    assert any(c["field"] == "artist" and c["after"] == "周传雄" for c in diff_t2s[0]["changes"])

    exec_t2s = await cleaner.execute_opencc([track.id], mode="t2s", fields=["title", "artist", "album"], settings=settings)
    assert exec_t2s["updated"] == 1
    assert tag_engine.read(f, include_cover=False).metadata.artist == "周传雄"

    # Regex presets preview & execute
    diff_re = await cleaner.preview_regex(
        [track.id],
        preset_ids=["strip_site_ads", "strip_track_prefix_in_title", "normalize_whitespace"],
        fields=["title"],
    )
    assert len(diff_re) == 1
    assert diff_re[0]["changes"][0]["after"] == "蓝色土耳其"

    exec_re = await cleaner.execute_regex(
        [track.id],
        preset_ids=["strip_site_ads", "strip_track_prefix_in_title", "normalize_whitespace"],
        custom_pattern="",
        custom_replacement="",
        fields=["title"],
        settings=settings,
    )
    assert exec_re["updated"] == 1
    assert tag_engine.read(f, include_cover=False).metadata.title == "蓝色土耳其"

    # normalize_separators writes native multi-value tags while protecting AC/DC
    from mutagen.flac import FLAC

    f_multi = make_test_audio(music / "multi_sep.flac")
    laf = FLAC(str(f_multi))
    laf["ARTIST"] = ["伍佰/China Blue"]
    laf.save()
    t_multi = await scanner.index_single_file(f_multi, music, force=True)
    assert t_multi is not None

    f_acdc = make_test_audio(music / "acdc.flac")
    ac = FLAC(str(f_acdc))
    ac["ARTIST"] = ["AC/DC"]
    ac.save()
    t_acdc = await scanner.index_single_file(f_acdc, music, force=True)
    assert t_acdc is not None

    exec_sep = await cleaner.execute_regex(
        [t_multi.id, t_acdc.id],
        preset_ids=["normalize_separators"],
        custom_pattern="",
        custom_replacement="",
        fields=["artist"],
        settings=settings,
    )
    assert exec_sep["updated"] == 1
    assert FLAC(str(f_multi))["artist"] == ["伍佰", "China Blue"]
    assert FLAC(str(f_acdc))["artist"] == ["AC/DC"]

    await db.dispose()


@pytest.mark.asyncio
async def test_case_conflict_detection_and_merge(tmp_env, monkeypatch) -> None:
    cfg, music, _inbox, _data = tmp_env
    db = Database(cfg.db_path)
    await db.init_schema()
    tag_engine = TagEngine(cfg.cover_cache_path)
    scanner = LibraryScanner(db, cfg, tag_engine)
    organizer = Organizer(db, cfg, tag_engine)
    trash = TrashService(db, cfg, scanner)
    cleaner = LibraryCleaner(db, cfg, tag_engine, organizer, trash)
    settings = RuntimeSettings()

    # Mock os.scandir to test case-insensitive detection cleanly on NTFS
    class FakeEntry:
        def __init__(self, name: str, path: Path):
            self.name = name
            self.path = str(path)

        def is_dir(self, follow_symlinks=False):
            return True

    class FakeScanCtx:
        def __init__(self, entries):
            self._entries = entries
            self._it = iter(entries)

        def __enter__(self):
            return iter(self._entries)

        def __exit__(self, *args):
            pass

        def __iter__(self):
            return self._it

        def __next__(self):
            return next(self._it)

        def close(self):
            pass

    monkeypatch.setattr(
        os,
        "scandir",
        lambda p: FakeScanCtx(
            [FakeEntry("Beyond", music / "Beyond"), FakeEntry("BEYOND", music / "BEYOND")]
            if Path(p) == music.resolve()
            else []
        ),
    )
    conflicts = cleaner.detect_case_conflicts(settings)
    assert len(conflicts) == 1
    assert conflicts[0]["level"] == "artist"
    assert {v["name"] for v in conflicts[0]["variants"]} == {"Beyond", "BEYOND"}
    monkeypatch.undo()

    # Test real merge with two distinct dirs on NTFS (unique track + colliding track + sidecar)
    src_dir = music / "ArtistUpper"
    dst_dir = music / "ArtistCanon"
    a_unique = make_test_audio(src_dir / "Album1" / "unique.flac")
    a_dup_src = make_test_audio(src_dir / "Album1" / "dup.flac")
    a_dup_dst = make_test_audio(dst_dir / "Album1" / "dup.flac")
    (src_dir / "Album1" / "cover.jpg").write_bytes(b"IMG")

    await scanner.index_single_file(a_unique, music)
    await scanner.index_single_file(a_dup_src, music)
    await scanner.index_single_file(a_dup_dst, music)

    res = await cleaner.merge_case_conflict(
        parent_dir=str(music),
        source_names=["ArtistUpper"],
        target_name="ArtistCanon",
    )
    assert res["moved_files"] == 1
    assert res["trashed_conflicts"] == 1
    assert res["sidecars_merged"] == 1
    assert (dst_dir / "Album1" / "unique.flac").is_file()
    assert (dst_dir / "Album1" / "dup.flac").is_file()
    assert (dst_dir / "Album1" / "cover.jpg").is_file()
    assert not src_dir.exists()

    trash_listing = await trash.list_trash()
    assert trash_listing["total"] == 1
    assert trash_listing["items"][0]["reason"] == "merge_conflict"

    await db.dispose()


@pytest.mark.asyncio
async def test_opencc_preview_non_blocking_and_prefers_sidecar_lrc(tmp_env, monkeypatch) -> None:
    import asyncio
    import time

    cfg, music, _inbox, _data = tmp_env
    db = Database(cfg.db_path)
    await db.init_schema()
    tag_engine = TagEngine(cfg.cover_cache_path)
    scanner = LibraryScanner(db, cfg, tag_engine)
    organizer = Organizer(db, cfg, tag_engine)
    trash = TrashService(db, cfg, scanner)
    cleaner = LibraryCleaner(db, cfg, tag_engine, organizer, trash)

    # Track 1: has sidecar .lrc -> should read .lrc, NOT tag_engine.read
    f1 = make_test_audio(music / "with_lrc.flac")
    f1.with_suffix(".lrc").write_text("[00:01.000]藍色土耳其", encoding="utf-8")
    t1 = await scanner.index_single_file(f1, music, force=True)
    # Track 2: no lyrics at all -> should skip both .lrc and tag_engine.read
    f2 = make_test_audio(music / "no_lrc.flac")
    t2 = await scanner.index_single_file(f2, music, force=True)
    assert t1 is not None and t2 is not None

    read_calls = 0

    def fail_if_called(*args, **kwargs):
        nonlocal read_calls
        read_calls += 1
        raise AssertionError("tag_engine.read should not be called when sidecar exists or no lyrics")

    monkeypatch.setattr(tag_engine, "read", fail_if_called)

    # Prove event loop stays responsive while preview runs in worker thread
    orig_apply = cleaner._apply_transform_preview

    def slow_apply(*args, **kwargs):
        time.sleep(0.15)
        return orig_apply(*args, **kwargs)

    monkeypatch.setattr(cleaner, "_apply_transform_preview", slow_apply)

    heartbeat_ticks = 0

    async def heartbeat():
        nonlocal heartbeat_ticks
        for _ in range(4):
            await asyncio.sleep(0.025)
            heartbeat_ticks += 1

    preview_task = asyncio.create_task(cleaner.preview_opencc([t1.id, t2.id], mode="t2s", fields=["title", "lyrics"]))
    hb_task = asyncio.create_task(heartbeat())
    res, _ = await asyncio.gather(preview_task, hb_task)

    assert read_calls == 0
    assert heartbeat_ticks == 4
    assert len(res) == 1
    assert res[0]["track_id"] == t1.id
    assert res[0]["changes"][0]["after"] == "[00:01.000]蓝色土耳其"

    await db.dispose()


@pytest.mark.asyncio
async def test_opencc_skips_japanese_tracks_by_default(tmp_env) -> None:
    cfg, music, _inbox, _data = tmp_env
    db = Database(cfg.db_path)
    await db.init_schema()
    tag_engine = TagEngine(cfg.cover_cache_path)
    scanner = LibraryScanner(db, cfg, tag_engine)
    organizer = Organizer(db, cfg, tag_engine)
    trash = TrashService(db, cfg, scanner)
    cleaner = LibraryCleaner(db, cfg, tag_engine, organizer, trash)
    settings = RuntimeSettings()

    # 1. Japanese track with Kana
    f_kana = make_test_audio(music / "jp_kana.mp3")
    tag_engine.write(
        f_kana,
        TrackMetadata(title="僕が死のうと思ったのは", artist="中島美嘉", album="僕が死のうと思ったのは"),
        mode="overwrite_all",
    )
    # 2. Pure-Kanji/English Japanese track detected via sidecar .lrc Kana
    f_lrc = make_test_audio(music / "jp_lrc.flac")
    tag_engine.write(
        f_lrc,
        TrackMetadata(title="Lemon", artist="米津玄師", album="Lemon"),
        mode="overwrite_all",
    )
    f_lrc.with_suffix(".lrc").write_text("[00:01.00]夢ならばどれほどよかったでしょう", encoding="utf-8")

    # 3. Pure-Kanji Japanese track detected via genre="J-Pop"
    f_genre = make_test_audio(music / "jp_genre.flac")
    tag_engine.write(
        f_genre,
        TrackMetadata(title="夢笑顔", artist="茶太", album="Works Best", genre="J-Pop"),
        mode="overwrite_all",
    )

    # 4. Pure-Kanji Japanese artist with JP-only Shinjitai '歩' and no lyrics
    f_kanji = make_test_audio(music / "jp_kanji.flac")
    tag_engine.write(
        f_kanji,
        TrackMetadata(title="Break up!", artist="宮崎歩", album="DIGIMON"),
        mode="overwrite_all",
    )

    # 5. Traditional Chinese track using middle dot '・' MUST still be converted
    f_zh = make_test_audio(music / "zh_trad.flac")
    tag_engine.write(
        f_zh,
        TrackMetadata(title="藍色土耳其", artist="周傳雄・小剛", album="藍色土耳其"),
        mode="overwrite_all",
    )

    ids = []
    for p in (f_kana, f_lrc, f_genre, f_kanji, f_zh):
        tr = await scanner.index_single_file(p, music, force=True)
        assert tr is not None
        ids.append(tr.id)

    diff_default = await cleaner.preview_opencc(ids, mode="t2s", fields=["title", "artist", "album"])
    assert len(diff_default) == 1
    assert diff_default[0]["track_id"] == ids[4]
    assert any(c["field"] == "artist" and c["after"] == "周传雄・小刚" for c in diff_default[0]["changes"])

    # Execute with default skip_japanese=True -> only Chinese track modified
    exec_res = await cleaner.execute_opencc(
        ids, mode="t2s", fields=["title", "artist", "album"], settings=settings
    )
    assert exec_res["updated"] == 1
    assert tag_engine.read(f_kana, include_cover=False).metadata.artist == "中島美嘉"
    assert tag_engine.read(f_lrc, include_cover=False).metadata.artist == "米津玄師"
    assert tag_engine.read(f_genre, include_cover=False).metadata.title == "夢笑顔"
    assert tag_engine.read(f_kanji, include_cover=False).metadata.artist == "宮崎歩"
    assert tag_engine.read(f_zh, include_cover=False).metadata.title == "蓝色土耳其"
    assert tag_engine.read(f_zh, include_cover=False).metadata.artist == "周传雄・小刚"

    # Explicit skip_japanese=False still allows converting when user unchecks it
    diff_all = await cleaner.preview_opencc(
        [ids[0]], mode="t2s", fields=["title", "artist"], skip_japanese=False
    )
    assert len(diff_all) == 1

    await db.dispose()
