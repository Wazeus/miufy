from __future__ import annotations

import asyncio
import time

import httpx
import pytest

from app.db import Database
from app.engines.dedup import (
    DedupEngine,
    _is_near_identical_base_title,
    compute_quality_score,
    extract_base_title,
    extract_variant_artists,
)
from app.engines.ffmpeg_tools import FFmpegTools, decode_cue_bytes, parse_cue_file
from app.engines.fingerprint import FingerprintEngine
from app.engines.scanner import LibraryScanner
from app.engines.tag_engine import TagEngine, TrackMetadata
from app.main import create_app
from app.services.settings_service import RuntimeSettings
from app.services.trash_service import TrashService
from tests.conftest import make_test_audio, make_test_jpeg


def test_cue_encoding_detection_gb18030_and_shift_jis(tmp_path) -> None:
    zh_cue = 'PERFORMER "周传雄"\nTITLE "蓝色土耳其"\nFILE "disc.flac" WAVE\n  TRACK 01 AUDIO\n    TITLE "青花"\n    INDEX 01 00:00:00\n'
    text_zh, enc_zh = decode_cue_bytes(zh_cue.encode("gb18030"))
    assert "蓝色土耳其" in text_zh and "青花" in text_zh
    assert enc_zh.lower() in ("gb18030", "gbk", "gb2312", "cp936")

    jp_cue = 'PERFORMER "宇多田ヒカル"\nTITLE "First Love"\nFILE "disc.flac" WAVE\n  TRACK 01 AUDIO\n    TITLE "初恋"\n    INDEX 01 00:00:00\n'
    text_jp, enc_jp = decode_cue_bytes(jp_cue.encode("shift_jis"))
    assert "宇多田ヒカル" in text_jp and "初恋" in text_jp
    assert enc_jp


@pytest.mark.asyncio
async def test_cue_split_and_source_quarantine(tmp_env) -> None:
    cfg, music, _inbox, _data = tmp_env
    db = Database(cfg.db_path)
    await db.init_schema()
    tag_engine = TagEngine(cfg.cover_cache_path)
    scanner = LibraryScanner(db, cfg, tag_engine)
    trash = TrashService(db, cfg, scanner)
    tools = FFmpegTools(db, cfg, tag_engine, scanner, trash)

    album_dir = music / "WholeDisc"
    disc = make_test_audio(album_dir / "disc.flac", duration_sec=4.0)
    (album_dir / "cover.jpg").write_bytes(make_test_jpeg((20, 140, 90)))
    cue_text = (
        'PERFORMER "周传雄"\n'
        'TITLE "蓝色土耳其"\n'
        'REM GENRE Pop\n'
        'REM DATE 2007\n'
        'FILE "disc.flac" WAVE\n'
        '  TRACK 01 AUDIO\n'
        '    TITLE "青花"\n'
        '    INDEX 01 00:00:00\n'
        '  TRACK 02 AUDIO\n'
        '    TITLE "蓝色土耳其"\n'
        '    INDEX 01 00:02:00\n'
    )
    cue_path = album_dir / "disc.cue"
    cue_path.write_bytes(cue_text.encode("gb18030"))

    res = await tools.split_cue_sheet(str(cue_path), RuntimeSettings(), target_format="flac", trash_source=True)
    assert res["ok"] is True
    assert res["created_count"] == 2
    assert not disc.exists()
    assert not cue_path.exists()

    t1_path = album_dir / "周传雄 - 青花.flac"
    t2_path = album_dir / "周传雄 - 蓝色土耳其.flac"
    assert t1_path.is_file() and t2_path.is_file()
    r1 = tag_engine.read(t1_path, include_cover=True)
    assert r1.metadata.title == "青花"
    assert r1.metadata.artist == "周传雄"
    assert r1.metadata.album == "蓝色土耳其"
    assert r1.metadata.year == "2007"
    assert r1.metadata.track_number == "1"
    assert r1.metadata.has_cover is True

    trash_list = await trash.list_trash()
    assert trash_list["total"] == 2
    assert {i["reason"] for i in trash_list["items"]} == {"cue_source"}

    await db.dispose()


@pytest.mark.asyncio
async def test_transcode_preserves_tags_cover_and_quarantines_source(tmp_env) -> None:
    cfg, music, _inbox, _data = tmp_env
    db = Database(cfg.db_path)
    await db.init_schema()
    tag_engine = TagEngine(cfg.cover_cache_path)
    scanner = LibraryScanner(db, cfg, tag_engine)
    trash = TrashService(db, cfg, scanner)
    tools = FFmpegTools(db, cfg, tag_engine, scanner, trash)

    src = make_test_audio(music / "阿兰" / "花千骨" / "阿兰 - 千古.flac", duration_sec=1.5)
    cover = make_test_jpeg((200, 100, 50))
    tag_engine.write(
        src,
        TrackMetadata(title="千古", artist="阿兰", album="花千骨", year="2015", lyrics="[00:01.000]test"),
        cover_bytes=cover,
        mode="overwrite_all",
    )
    track = await scanner.index_single_file(src, music, force=True)
    assert track is not None

    res = await tools.transcode_tracks([track.id], "mp3_320", RuntimeSettings(), trash_source=True)
    assert res["converted"] == 1
    assert not src.exists()

    dst = src.with_suffix(".mp3")
    assert dst.is_file()
    rb = tag_engine.read(dst, include_cover=True)
    assert rb.metadata.title == "千古"
    assert rb.metadata.artist == "阿兰"
    assert rb.metadata.album == "花千骨"
    assert rb.metadata.lyrics == "[00:01.000]test"
    assert rb.metadata.has_cover is True

    trash_list = await trash.list_trash()
    assert trash_list["total"] == 1
    assert trash_list["items"][0]["reason"] == "transcode_source"

    await db.dispose()


async def _wait_task(client: httpx.AsyncClient, task_id: str, timeout: float = 10.0) -> dict:
    deadline = time.time() + timeout
    while time.time() < deadline:
        resp = await client.get(f"/api/tasks/{task_id}")
        assert resp.status_code == 200
        data = resp.json()
        if data["status"] in ("succeeded", "failed", "cancelled"):
            return data
        await asyncio.sleep(0.05)
    raise AssertionError(f"Task {task_id} did not finish within {timeout}s")


@pytest.mark.asyncio
async def test_dedup_hash_metadata_quality_and_quarantine(tmp_env) -> None:
    cfg, music, _inbox, _data = tmp_env
    cfg.auth_disabled = True
    app = create_app(config=cfg, start_watcher=False)

    async with app.router.lifespan_context(app):
        tag_engine = app.state.tag_engine
        scanner = app.state.scanner
        dedup = app.state.dedup_engine

        # Lossless FLAC + lower-quality MP3 of same song + exact duplicate FLAC copy
        f_flac = make_test_audio(music / "A" / "Album" / "song.flac", duration_sec=2.0)
        f_flac_dup = music / "A" / "Copy" / "song_copy.flac"
        f_flac_dup.parent.mkdir(parents=True, exist_ok=True)
        f_mp3 = make_test_audio(music / "A" / "MP3" / "song.mp3", duration_sec=2.0)

        meta = TrackMetadata(title="Blue Flower", artist="Steve", album="Test")
        tag_engine.write(f_flac, meta, mode="overwrite_all")
        tag_engine.write(f_mp3, meta, mode="overwrite_all")
        f_flac_dup.write_bytes(f_flac.read_bytes())

        t_flac = await scanner.index_single_file(f_flac, music, force=True)
        t_dup = await scanner.index_single_file(f_flac_dup, music, force=True)
        t_mp3 = await scanner.index_single_file(f_mp3, music, force=True)
        assert t_flac and t_dup and t_mp3

        # Quality ranking prefers lossless over lossy
        q_flac, _ = compute_quality_score(t_flac)
        q_mp3, _ = compute_quality_score(t_mp3)
        assert q_flac > q_mp3

        # Scan must detect all 3 as one merged duplicate group & NEVER auto-delete
        report = await dedup.scan(modes=["hash", "metadata"])
        assert report["group_count"] == 1
        grp = report["groups"][0]
        assert len(grp["members"]) == 3
        assert grp["members"][0]["recommended_keep"] is True
        assert grp["members"][0]["lossless"] is True
        assert f_mp3.is_file() and f_flac_dup.is_file()

        # User-confirmed quarantine via async task API
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            q_resp = await client.post("/api/dedup/quarantine", json={"track_ids": [t_mp3.id]})
            assert q_resp.status_code == 200
            task_id = q_resp.json()["task_id"]
            task = await _wait_task(client, task_id)
            assert task["status"] == "succeeded"
            assert task["result_summary"]["quarantined"] == 1
            assert not f_mp3.exists()
            assert f_flac.is_file()

            # Group updated in persisted report
            rep2 = (await client.get("/api/dedup/groups")).json()
            assert rep2["group_count"] == 1
            assert len(rep2["groups"][0]["members"]) == 2


@pytest.mark.asyncio
async def test_dedup_quarantine_inherits_metadata_cover_lyrics_fill_missing_and_rollback(tmp_env) -> None:
    cfg, music, _inbox, _data = tmp_env
    cfg.auth_disabled = True
    app = create_app(config=cfg, start_watcher=False)

    async with app.router.lifespan_context(app):
        tag_engine = app.state.tag_engine
        scanner = app.state.scanner
        dedup = app.state.dedup_engine
        history = app.state.history_service

        # High-quality FLAC missing album/year/genre/comment/cover/lyrics
        f_flac = make_test_audio(music / "New" / "song.flac", duration_sec=2.0)
        tag_engine.write(f_flac, TrackMetadata(title="青花", artist="周传雄"), mode="overwrite_all")

        # Lower-quality MP3 with curated metadata, cover, and sidecar .lrc
        f_mp3 = make_test_audio(music / "Old" / "song.mp3", duration_sec=2.0)
        cover = make_test_jpeg((30, 120, 200))
        tag_engine.write(
            f_mp3,
            TrackMetadata(
                title="青花",
                artist="周传雄",
                album="蓝色土耳其",
                year="2007",
                genre="Pop",
                comment="精修标签",
            ),
            cover_bytes=cover,
            mode="overwrite_all",
        )
        lrc_text = "[00:01.00]三月走过 柳絮散落"
        f_mp3.with_suffix(".lrc").write_text(lrc_text, encoding="utf-8")

        t_flac = await scanner.index_single_file(f_flac, music, force=True)
        t_mp3 = await scanner.index_single_file(f_mp3, music, force=True)
        assert t_flac and t_mp3

        report = await dedup.scan(modes=["metadata"])
        assert report["group_count"] == 1
        assert report["groups"][0]["members"][0]["track_id"] == t_flac.id

        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            q_resp = await client.post(
                "/api/dedup/quarantine",
                json={
                    "track_ids": [t_mp3.id],
                    "inherit_metadata": True,
                    "inherit_mode": "fill_missing",
                },
            )
            assert q_resp.status_code == 200
            task = await _wait_task(client, q_resp.json()["task_id"])
            assert task["status"] == "succeeded"
            assert task["result_summary"]["quarantined"] == 1
            assert task["result_summary"]["metadata_inherited"] == 1

        assert not f_mp3.exists()
        after_read = tag_engine.read(f_flac, include_cover=True)
        assert after_read.metadata.album == "蓝色土耳其"
        assert after_read.metadata.year == "2007"
        assert after_read.metadata.genre == "Pop"
        assert after_read.metadata.comment == "精修标签"
        assert after_read.metadata.has_cover is True
        assert lrc_text in after_read.metadata.lyrics
        assert f_flac.with_suffix(".lrc").is_file()
        assert (f_flac.parent / "cover.jpg").is_file()

        from app.models import Track

        async with app.state.db.session_factory() as sess:
            row = await sess.get(Track, t_flac.id)
            assert row is not None
            assert row.album == "蓝色土耳其"
            assert row.has_cover is True
            assert row.has_embedded_lyrics is True
            assert row.has_sidecar_lrc is True
            op_id = row.last_op_id
        assert op_id

        rb = await history.rollback_log(op_id)
        assert rb["ok"] is True
        rolled = tag_engine.read(f_flac, include_cover=True)
        assert rolled.metadata.album == ""
        assert rolled.metadata.has_cover is False


@pytest.mark.asyncio
async def test_dedup_quarantine_prefer_discarded_overwrites_kept_tags(tmp_env) -> None:
    cfg, music, _inbox, _data = tmp_env
    cfg.auth_disabled = True
    app = create_app(config=cfg, start_watcher=False)

    async with app.router.lifespan_context(app):
        tag_engine = app.state.tag_engine
        scanner = app.state.scanner
        dedup = app.state.dedup_engine

        f_flac = make_test_audio(music / "New" / "song.flac", duration_sec=2.0)
        tag_engine.write(
            f_flac,
            TrackMetadata(title="青花", artist="周传雄", album="网易云合集", year="2024"),
            mode="overwrite_all",
        )
        f_mp3 = make_test_audio(music / "Old" / "song.mp3", duration_sec=2.0)
        tag_engine.write(
            f_mp3,
            TrackMetadata(
                title="青花",
                artist="周传雄",
                album="蓝色土耳其",
                year="2007",
                lyrics="[00:01.00]三月走过",
            ),
            cover_bytes=make_test_jpeg((80, 180, 100)),
            mode="overwrite_all",
        )

        t_flac = await scanner.index_single_file(f_flac, music, force=True)
        t_mp3 = await scanner.index_single_file(f_mp3, music, force=True)
        assert t_flac and t_mp3

        await dedup.scan(modes=["metadata"])
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            resp = await client.post(
                "/api/dedup/quarantine",
                json={
                    "track_ids": [t_mp3.id],
                    "inherit_metadata": True,
                    "inherit_mode": "prefer_discarded",
                },
            )
            assert resp.status_code == 200
            task = await _wait_task(client, resp.json()["task_id"])
            assert task["status"] == "succeeded"
            assert task["result_summary"]["metadata_inherited"] == 1

        after = tag_engine.read(f_flac, include_cover=True)
        assert after.metadata.album == "蓝色土耳其"
        assert after.metadata.year == "2007"
        assert after.metadata.lyrics == "[00:01.00]三月走过"
        assert after.metadata.has_cover is True


@pytest.mark.asyncio
async def test_dedup_quarantine_inherit_metadata_false_leaves_kept_untouched(tmp_env) -> None:
    cfg, music, _inbox, _data = tmp_env
    cfg.auth_disabled = True
    app = create_app(config=cfg, start_watcher=False)

    async with app.router.lifespan_context(app):
        tag_engine = app.state.tag_engine
        scanner = app.state.scanner
        dedup = app.state.dedup_engine

        f_flac = make_test_audio(music / "New" / "song.flac", duration_sec=2.0)
        tag_engine.write(f_flac, TrackMetadata(title="青花", artist="周传雄"), mode="overwrite_all")
        f_mp3 = make_test_audio(music / "Old" / "song.mp3", duration_sec=2.0)
        tag_engine.write(
            f_mp3,
            TrackMetadata(
                title="青花",
                artist="周传雄",
                album="蓝色土耳其",
                lyrics="[00:01.00]三月走过",
            ),
            cover_bytes=make_test_jpeg((200, 80, 60)),
            mode="overwrite_all",
        )

        t_flac = await scanner.index_single_file(f_flac, music, force=True)
        t_mp3 = await scanner.index_single_file(f_mp3, music, force=True)
        assert t_flac and t_mp3

        await dedup.scan(modes=["metadata"])
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            resp = await client.post(
                "/api/dedup/quarantine",
                json={
                    "track_ids": [t_mp3.id],
                    "inherit_metadata": False,
                },
            )
            assert resp.status_code == 200
            task = await _wait_task(client, resp.json()["task_id"])
            assert task["status"] == "succeeded"
            assert task["result_summary"]["metadata_inherited"] == 0

        after = tag_engine.read(f_flac, include_cover=True)
        assert after.metadata.album == ""
        assert after.metadata.has_cover is False
        assert after.metadata.lyrics == ""


def test_dedup_quality_score_audio_first_and_tie_breakers() -> None:
    from app.engines.dedup import _dedup_member_sort_key
    from app.models import Track

    flac_hires_3116_no_lrc = Track(
        format="flac",
        lossless=True,
        bit_depth=24,
        sample_rate_hz=96000,
        bitrate_kbps=3116,
        has_cover=True,
        has_embedded_lyrics=False,
        has_sidecar_lrc=False,
        title="灰色轨迹",
        artist="Beyond",
        album="港乐好声音",
    )
    flac_hires_2776_with_lrc = Track(
        format="flac",
        lossless=True,
        bit_depth=24,
        sample_rate_hz=96000,
        bitrate_kbps=2776,
        has_cover=True,
        has_embedded_lyrics=True,
        has_sidecar_lrc=True,
        title="灰色轨迹",
        artist="Beyond",
        album="Beyond 24K Gold",
    )
    flac_cd = Track(
        format="flac",
        lossless=True,
        bit_depth=16,
        sample_rate_hz=44100,
        bitrate_kbps=980,
    )
    wav_cd = Track(
        format="wav",
        lossless=True,
        bit_depth=16,
        sample_rate_hz=44100,
        bitrate_kbps=1411,
    )
    mp3_320 = Track(
        format="mp3",
        lossless=False,
        sample_rate_hz=44100,
        bitrate_kbps=320,
        has_cover=False,
    )
    mp3_128_rich = Track(
        format="mp3",
        lossless=False,
        sample_rate_hz=44100,
        bitrate_kbps=128,
        has_cover=True,
        has_embedded_lyrics=True,
        title="T",
        artist="A",
        album="B",
    )
    m4a_128_rich = Track(
        format="m4a",
        lossless=False,
        sample_rate_hz=44100,
        bitrate_kbps=128,
        has_cover=True,
        has_embedded_lyrics=True,
    )

    s_3116, _ = compute_quality_score(flac_hires_3116_no_lrc)
    s_2776, _ = compute_quality_score(flac_hires_2776_with_lrc)
    s_flac_cd, _ = compute_quality_score(flac_cd)
    s_wav_cd, _ = compute_quality_score(wav_cd)
    s_mp3_320, _ = compute_quality_score(mp3_320)
    s_mp3_128, _ = compute_quality_score(mp3_128_rich)
    s_m4a_128, _ = compute_quality_score(m4a_128_rich)

    assert s_3116 > s_2776
    assert s_2776 > s_flac_cd
    assert s_2776 > s_wav_cd
    assert s_flac_cd > s_mp3_320
    assert s_mp3_320 > s_mp3_128
    assert s_mp3_320 > s_m4a_128

    # Identical audio quality & bitrate: tie-break prefers metadata & organized subdir
    m_root = {
        "quality_score": s_3116,
        "bitrate_kbps": 3217,
        "has_cover": True,
        "has_embedded_lyrics": False,
        "has_sidecar_lrc": False,
        "title": "Song",
        "artist": "Artist",
        "album": "Album",
        "rel_path": "Artist - Song.flac",
        "file_size": 120_234_239,
    }
    m_organized = {
        "quality_score": s_3116,
        "bitrate_kbps": 3217,
        "has_cover": True,
        "has_embedded_lyrics": True,
        "has_sidecar_lrc": True,
        "title": "Song",
        "artist": "Artist",
        "album": "Album",
        "rel_path": "Artist/Album/01 - Song.flac",
        "file_size": 120_185_255,
    }
    ranked = sorted([m_root, m_organized], key=_dedup_member_sort_key)
    assert ranked[0]["rel_path"] == "Artist/Album/01 - Song.flac"


def test_dedup_variant_title_and_artist_helpers() -> None:
    assert extract_base_title("单车(Live)") == "单车"
    assert extract_base_title("泡沫 (G.E.M.重生版)") == "泡沫"
    assert extract_base_title("State Of Grace (Taylor's Version)") == "state of grace"
    assert extract_base_title("蜗牛-《一万公里的约定》电影主题曲") == "蜗牛"
    assert extract_base_title("手写的从前-优酸乳为爱告白广告曲") == "手写的从前"
    assert extract_base_title("《悟空》-7分22秒最初完整版") == "悟空"
    assert extract_base_title("crossing field -Instrumental-") == "crossing field"
    assert extract_base_title("如果当时2020") == "如果当时"
    assert extract_base_title("單車 (Live)") == extract_base_title("单车")

    # Edge preservations
    assert extract_base_title("Butter-Fly") == "butter fly"
    assert extract_base_title("(Everything I Do)") == "everything i do"
    assert extract_base_title("1973") == "1973"
    assert extract_base_title("Summer of 1969") == "summer of 1969"

    # Artist normalization & overlap
    assert extract_variant_artists("Boy'z; Twins") & extract_variant_artists("Boy'z")
    assert extract_variant_artists("冯沁苑(买辣椒也用券)") & extract_variant_artists("买辣椒也用券")
    assert extract_variant_artists("G.E.M.邓紫棋") & extract_variant_artists("邓紫棋")
    assert extract_variant_artists("G.E.M.邓紫棋") & extract_variant_artists("G.E.M. 邓紫棋")
    assert extract_variant_artists("周杰倫") == extract_variant_artists("周杰伦")
    assert extract_variant_artists("群星") == set()
    assert extract_variant_artists("Various Artists") == set()
    assert extract_variant_artists("未知艺术家") == set()

    # Near-identical long base title matching
    assert _is_near_identical_base_title("亲爱的你怎么不在身边", "亲爱的你怎么不在我身边") is True
    assert _is_near_identical_base_title("symphony no 1", "symphony no 2") is False
    assert _is_near_identical_base_title("第一乐章幻想曲", "第二乐章幻想曲") is False


@pytest.mark.asyncio
async def test_dedup_variants_mode_manual_review_and_quarantine(tmp_env) -> None:
    cfg, music, _inbox, _data = tmp_env
    cfg.auth_disabled = True
    app = create_app(config=cfg, start_watcher=False)

    async with app.router.lifespan_context(app):
        tag_engine = app.state.tag_engine
        scanner = app.state.scanner
        dedup = app.state.dedup_engine

        async def _add_track(rel: str, dur: float, title: str, artist: str, album: str = ""):
            p = make_test_audio(music / rel, duration_sec=dur)
            tag_engine.write(
                p,
                TrackMetadata(title=title, artist=artist, album=album),
                mode="overwrite_all",
            )
            t = await scanner.index_single_file(p, music, force=True)
            assert t is not None
            return p, t

        # Exact duplicate pair (metadata, same 2.0s duration)
        await _add_track("Exact/song.flac", 2.0, "Blue Flower", "Steve", "Test")
        await _add_track("Exact/song.mp3", 2.0, "Blue Flower", "Steve", "Test")

        # Multi-version pair 1: Studio vs Live (>3s duration diff + bracket)
        await _add_track("Eason/bike_studio.flac", 2.0, "单车", "陈奕迅", "Sound & Sight")
        p_live, t_live = await _add_track("Eason/bike_live.flac", 6.0, "单车(Live)", "陈奕迅", "DUO")

        # Multi-version pair 2: OST suffix
        await _add_track("Jay/juhua_orig.flac", 2.0, "菊花台", "周杰伦", "依然范特西")
        await _add_track("Jay/juhua_ost.flac", 2.0, "菊花台-《满城尽带黄金甲》电影片尾曲", "周杰伦", "K情歌9")

        # Multi-version pair 3: Solo vs duet + >3s duration diff
        await _add_track("Boyz/solo.flac", 2.0, "死性不改", "Boy'z", "一起喝采")
        await _add_track("Boyz/duet.flac", 6.0, "死性不改", "Boy'z; Twins", "A Year To Remember")

        # Negative control: different artists with identical title
        await _add_track("Other/a.flac", 2.0, "同名歌", "歌手甲", "A")
        await _add_track("Other/b.flac", 2.0, "同名歌", "歌手乙", "B")

        report = await dedup.scan(modes=["hash", "metadata", "variants"])
        assert report["group_count"] == 4
        assert report["exact_group_count"] == 1
        assert report["variant_group_count"] == 3

        exact_groups = [g for g in report["groups"] if not g["manual_review"]]
        variant_groups = [g for g in report["groups"] if g["manual_review"]]
        assert len(exact_groups) == 1
        assert "variants" not in exact_groups[0]["match_reasons"]
        assert len(variant_groups) == 3
        for g in variant_groups:
            assert g["match_reasons"] == ["variants"]

        all_member_artists = {m["artist"] for g in report["groups"] for m in g["members"]}
        assert "歌手甲" not in all_member_artists
        assert "歌手乙" not in all_member_artists

        # Running variants mode alone flags all 4 groups for manual review
        report_only_v = await dedup.scan(modes=["variants"])
        assert report_only_v["group_count"] == 4
        assert report_only_v["exact_group_count"] == 0
        assert report_only_v["variant_group_count"] == 4
        assert all(g["manual_review"] is True for g in report_only_v["groups"])

        # Re-run combined scan and manually quarantine one variant member via API
        await dedup.scan(modes=["hash", "metadata", "variants"])
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            q_resp = await client.post("/api/dedup/quarantine", json={"track_ids": [t_live.id]})
            assert q_resp.status_code == 200
            task = await _wait_task(client, q_resp.json()["task_id"])
            assert task["status"] == "succeeded"
            assert task["result_summary"]["quarantined"] == 1
            assert not p_live.exists()

            rep_after = (await client.get("/api/dedup/groups")).json()
            assert rep_after["group_count"] == 3
            assert rep_after["exact_group_count"] == 1
            assert rep_after["variant_group_count"] == 2
