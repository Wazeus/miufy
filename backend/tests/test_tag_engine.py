from __future__ import annotations

from pathlib import Path

from app.engines.tag_engine import (
    TagEngine,
    TrackMetadata,
    format_artists,
    load_cached_cover,
    parse_filename_clues,
    primary_artist,
    split_artists,
)
from tests.conftest import make_test_audio, make_test_jpeg


def test_parse_filename_clues() -> None:
    c1 = parse_filename_clues(Path("/music/周传雄/蓝色土耳其/周传雄 - 青花.flac"))
    assert c1.artist == "周传雄"
    assert c1.title == "青花"
    assert c1.album == "蓝色土耳其"

    c2 = parse_filename_clues(Path("/music/Artist/Album/02 - My Song.mp3"))
    assert c2.track_number == "2"
    assert c2.artist == "Artist"
    assert c2.title == "My Song"

    c3 = parse_filename_clues(Path("/music/周杰伦/[2001] 范特西/01 - 爱在西元前.flac"))
    assert c3.artist == "周杰伦"
    assert c3.album == "范特西"
    assert c3.track_number == "1"
    assert c3.title == "爱在西元前"


def test_flac_tag_write_modes_and_cover_cache(tmp_path: Path) -> None:
    cache_dir = tmp_path / "cover_cache"
    engine = TagEngine(cover_cache_dir=cache_dir)
    flac_path = make_test_audio(tmp_path / "sample.flac")
    cover1 = make_test_jpeg((10, 120, 200))
    cover2 = make_test_jpeg((200, 50, 60))

    # Write initial metadata + cover
    res1 = engine.write(
        flac_path,
        TrackMetadata(title="青花", artist="周传雄", album="蓝色土耳其", year="2007", lyrics="[00:01.000]三月走过"),
        cover_bytes=cover1,
        mode="fill_missing",
    )
    assert "title" in res1.applied_fields
    assert "cover" in res1.applied_fields
    assert res1.after_cover_hash is not None
    assert load_cached_cover(cache_dir, res1.after_cover_hash) == cover1

    # fill_missing must NOT overwrite existing non-empty title/artist/cover
    res2 = engine.write(
        flac_path,
        TrackMetadata(title="WRONG", artist="WRONG", genre="Pop"),
        cover_bytes=cover2,
        mode="fill_missing",
    )
    assert "title" not in res2.applied_fields
    assert "artist" not in res2.applied_fields
    assert "cover" not in res2.applied_fields
    assert "genre" in res2.applied_fields

    # overwrite_selected updates only selected fields
    res3 = engine.write(
        flac_path,
        TrackMetadata(title="青花 (Remastered)", artist="SHOULD_NOT_CHANGE"),
        mode="overwrite_selected",
        selected_fields={"title"},
        update_cover=False,
    )
    assert res3.applied_fields == ["title"]
    read_back = engine.read(flac_path, include_cover=True)
    assert read_back.metadata.title == "青花 (Remastered)"
    assert read_back.metadata.artist == "周传雄"
    assert read_back.metadata.genre == "Pop"
    assert read_back.metadata.lyrics == "[00:01.000]三月走过"
    assert read_back.cover_bytes == cover1
    assert read_back.tech.lossless is True


def test_mp3_tag_read_write_id3v23(tmp_path: Path) -> None:
    cache_dir = tmp_path / "cover_cache"
    engine = TagEngine(cover_cache_dir=cache_dir)
    mp3_path = make_test_audio(tmp_path / "sample.mp3")
    cover = make_test_jpeg((220, 180, 40))

    engine.write(
        mp3_path,
        TrackMetadata(
            title="千古",
            artist="阿兰",
            album="花千骨 电视原声带",
            album_artist="阿兰",
            year="2015",
            track_number="1",
            track_total="10",
            lyrics="[00:05.000]夏日的午后",
        ),
        cover_bytes=cover,
        mode="overwrite_all",
    )
    read_back = engine.read(mp3_path, include_cover=True)
    assert read_back.metadata.title == "千古"
    assert read_back.metadata.artist == "阿兰"
    assert read_back.metadata.album == "花千骨 电视原声带"
    assert read_back.metadata.year == "2015"
    assert read_back.metadata.track_number == "1"
    assert read_back.metadata.track_total == "10"
    assert read_back.metadata.lyrics == "[00:05.000]夏日的午后"
    assert read_back.metadata.has_cover is True
    assert read_back.cover_bytes == cover
    assert read_back.tech.lossless is False


def test_multi_artist_native_tags_and_fallback(tmp_path: Path) -> None:
    from mutagen.apev2 import APEv2
    from mutagen.flac import FLAC
    from mutagen.mp3 import MP3

    # Helper splitting, formatting, primary artist, and AC/DC protection
    assert split_artists("AC/DC") == ["AC/DC"]
    assert split_artists("AC/DC; Metallica") == ["AC/DC", "Metallica"]
    assert split_artists("伍佰/China Blue") == ["伍佰", "China Blue"]
    assert split_artists("陈奕迅；王菲") == ["陈奕迅", "王菲"]
    assert format_artists(["周杰伦", "费玉清"]) == "周杰伦; 费玉清"
    assert primary_artist("陈奕迅; 王菲") == "陈奕迅"

    engine = TagEngine(cover_cache_dir=tmp_path / "cover_cache")

    # 1. FLAC native multi-value write & read-back
    flac_path = make_test_audio(tmp_path / "multi.flac")
    engine.write(
        flac_path,
        TrackMetadata(title="千里之外", artist="周杰伦/费玉清", album="依然范特西", album_artist="周杰伦"),
        mode="overwrite_all",
    )
    af = FLAC(str(flac_path))
    assert af["artist"] == ["周杰伦", "费玉清"]
    assert af["albumartist"] == ["周杰伦"]
    rb_flac = engine.read(flac_path, include_cover=False)
    assert rb_flac.metadata.artist == "周杰伦; 费玉清"
    assert rb_flac.artist_multivalue_packed is False

    # 2. Upgrade legacy single-packed FLAC string to native multi-value
    legacy_flac = make_test_audio(tmp_path / "legacy.flac")
    laf = FLAC(str(legacy_flac))
    laf["ARTIST"] = ["陈奕迅; 王菲"]
    laf.save()
    pre_read = engine.read(legacy_flac, include_cover=False)
    assert pre_read.artist_multivalue_packed is True
    assert pre_read.metadata.artist == "陈奕迅; 王菲"
    res_up = engine.write(
        legacy_flac,
        TrackMetadata(artist="陈奕迅; 王菲"),
        mode="overwrite_selected",
        selected_fields={"artist"},
        update_cover=False,
    )
    assert "artist" in res_up.applied_fields
    assert FLAC(str(legacy_flac))["artist"] == ["陈奕迅", "王菲"]

    # 3. MP3 ID3v2.4 native multi-value write & read-back
    mp3_path = make_test_audio(tmp_path / "multi.mp3")
    engine.write(
        mp3_path,
        TrackMetadata(title="千里之外", artist="周杰伦; 费玉清", album="依然范特西", album_artist="周杰伦"),
        mode="overwrite_all",
    )
    am = MP3(str(mp3_path))
    assert am.tags is not None
    assert am.tags.version == (2, 4, 0)
    assert am.tags["TPE1"].text == ["周杰伦", "费玉清"]
    rb_mp3 = engine.read(mp3_path, include_cover=False)
    assert rb_mp3.metadata.artist == "周杰伦; 费玉清"
    assert rb_mp3.artist_multivalue_packed is False

    # 4. APEv2 native multi-value write & read-back
    ape_path = tmp_path / "multi.ape"
    ape_path.write_bytes(b"\x00" * 128)
    ape_tags = APEv2()
    engine._write_ape(
        ape_tags,
        TrackMetadata(title="千里之外", artist="周杰伦; 费玉清", album="依然范特西", album_artist="周杰伦"),
        cover_bytes=None,
    )
    ape_tags.save(str(ape_path))
    at = APEv2(str(ape_path))
    assert list(at["Artist"]) == ["周杰伦", "费玉清"]
    meta_ape, _, _, packed_ape, _ = engine._read_ape(at, include_cover=False)
    assert meta_ape.artist == "周杰伦; 费玉清"
    assert packed_ape is False

    # 5. MP4 fallback "; " + freeform multi-value roundtrip
    mp4_tags: dict = {}
    engine._write_mp4(
        mp4_tags,
        TrackMetadata(title="千里之外", artist="周杰伦/费玉清", album="依然范特西", album_artist="周杰伦"),
        cover_bytes=None,
        cover_mime="",
    )
    assert mp4_tags["\xa9ART"] == ["周杰伦; 费玉清"]
    assert [bytes(x).decode("utf-8") for x in mp4_tags["----:com.apple.iTunes:ARTISTS"]] == ["周杰伦", "费玉清"]
    meta_mp4, _, _, packed_mp4, _ = engine._read_mp4(mp4_tags, include_cover=False)
    assert meta_mp4.artist == "周杰伦; 费玉清"
    assert packed_mp4 is False
