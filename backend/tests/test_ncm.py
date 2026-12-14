from __future__ import annotations

import base64
import json
import struct
import time
from pathlib import Path
from typing import Optional

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.config import AppConfig
from app.db import Database
from app.engines.ncm_engine import (
    InvalidNcmError,
    NCM_CORE_KEY,
    NCM_MAGIC,
    NCM_META_KEY,
    NcmService,
    _build_ncm_keystream,
    aes_ecb_decrypt,
    aes_ecb_encrypt,
    decrypt_ncm_file,
    peek_ncm_header,
)
from app.engines.organizer import Organizer
from app.engines.scanner import LibraryScanner
from app.engines.tag_engine import TagEngine
from app.main import create_app
from app.models import Track, TrashItem
from app.services.settings_service import RuntimeSettings
from app.services.trash_service import TrashService
from tests.conftest import make_test_audio, make_test_jpeg


def build_synthetic_ncm(
    dest: Path,
    audio_bytes: bytes,
    meta: Optional[dict] = None,
    cover_bytes: Optional[bytes] = None,
    image_space_pad: int = 0,
    rc4_key: bytes = b"0123456789abcdef0123456789abcdef",
) -> Path:
    """Create a valid .ncm container for unit/integration testing."""
    key_plain = b"neteasecloudmusic" + rc4_key
    key_enc = aes_ecb_encrypt(key_plain, NCM_CORE_KEY, pad=True)
    key_xored = bytes(b ^ 0x64 for b in key_enc)

    meta_xored = b""
    if meta is not None:
        meta_json = b"music:" + json.dumps(meta, ensure_ascii=False).encode("utf-8")
        meta_enc = aes_ecb_encrypt(meta_json, NCM_META_KEY, pad=True)
        meta_b64 = b"163 key(Don't modify):" + base64.b64encode(meta_enc)
        meta_xored = bytes(b ^ 0x63 for b in meta_b64)

    img = cover_bytes or b""
    img_len = len(img)
    img_space = img_len + image_space_pad

    ks = _build_ncm_keystream(rc4_key)
    enc_audio = bytes(b ^ ks[i & 0xFF] for i, b in enumerate(audio_bytes))

    buf = bytearray()
    buf.extend(NCM_MAGIC)
    buf.extend(b"\x01\x70")
    buf.extend(struct.pack("<I", len(key_xored)))
    buf.extend(key_xored)
    buf.extend(struct.pack("<I", len(meta_xored)))
    buf.extend(meta_xored)
    buf.extend(struct.pack("<I", 0))  # CRC32 placeholder
    buf.extend(b"\x00")  # version gap
    buf.extend(struct.pack("<I", img_space))
    buf.extend(struct.pack("<I", img_len))
    buf.extend(img)
    if image_space_pad > 0:
        buf.extend(b"\x00" * image_space_pad)
    buf.extend(enc_audio)

    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(bytes(buf))
    return dest


def test_aes_128_ecb_nist_vector() -> None:
    """Verify pure-Python AES-128-ECB against NIST FIPS-197 Appendix B test vector."""
    key = bytes.fromhex("2b7e151628aed2a6abf7158809cf4f3c")
    pt = bytes.fromhex("3243f6a8885a308d313198a2e0370734")
    expected_ct = bytes.fromhex("3925841d02dc09fbdc118597196a0b32")

    ct = aes_ecb_encrypt(pt, key, pad=False)
    assert ct == expected_ct
    assert aes_ecb_decrypt(ct, key, unpad=False) == pt


def test_decrypt_synthetic_ncm_variants(tmp_path: Path) -> None:
    tag_engine = TagEngine()
    cover_jpg = make_test_jpeg()
    src_flac = make_test_audio(tmp_path / "src.flac")
    src_mp3 = make_test_audio(tmp_path / "src.mp3")

    # 1. Standard FLAC with JPEG cover
    ncm_flac = build_synthetic_ncm(
        tmp_path / "standard.ncm",
        src_flac.read_bytes(),
        meta={
            "musicId": "1001",
            "musicName": "测试歌曲",
            "artist": [["歌手A", "1"], ["歌手B", "2"]],
            "album": "测试专辑",
            "format": "flac",
            "duration": 1500,
        },
        cover_bytes=cover_jpg,
    )
    info = peek_ncm_header(ncm_flac, "standard.ncm")
    assert info.has_cover is True
    assert info.meta.title == "测试歌曲"
    assert info.meta.artist == "歌手A; 歌手B"

    res1 = decrypt_ncm_file(ncm_flac, tmp_path / "out1", tag_engine, "output")
    assert res1.audio_format == "flac"
    assert res1.warning == ""
    read1 = tag_engine.read(res1.output_path, include_cover=True)
    assert read1.metadata.title == "测试歌曲"
    assert read1.metadata.artist == "歌手A; 歌手B"
    from mutagen.flac import FLAC

    assert FLAC(str(res1.output_path))["artist"] == ["歌手A", "歌手B"]
    assert read1.metadata.album == "测试专辑"
    assert read1.metadata.has_cover is True
    assert read1.cover_bytes == cover_jpg

    # 2. Padded image_space_size > image_size
    ncm_pad = build_synthetic_ncm(
        tmp_path / "padded.ncm",
        src_flac.read_bytes(),
        meta={"musicName": "填充封面偏移", "artist": [["测试", "1"]], "album": "A", "format": "flac"},
        cover_bytes=cover_jpg,
        image_space_pad=128,
    )
    res2 = decrypt_ncm_file(ncm_pad, tmp_path / "out2", tag_engine, "output")
    assert res2.audio_format == "flac"
    read2 = tag_engine.read(res2.output_path, include_cover=False)
    assert read2.tech.sample_rate_hz == 44100
    assert read2.metadata.has_cover is True

    # 3. Empty metadata (meta_len == 0) MP3
    ncm_nometa = build_synthetic_ncm(
        tmp_path / "nometa.ncm",
        src_mp3.read_bytes(),
        meta=None,
        cover_bytes=None,
    )
    res3 = decrypt_ncm_file(ncm_nometa, tmp_path / "out3", tag_engine, "output")
    assert res3.audio_format == "mp3"
    assert res3.warning == ""

    # 4. AV3A spatial audio warning
    fake_av3a = b"\x00\x00\x00\x20ftypav3a\x00\x00\x00\x00av3amp41" + b"\x00" * 512
    ncm_av3a = build_synthetic_ncm(
        tmp_path / "spatial.ncm",
        fake_av3a,
        meta={"musicName": "超清母带", "artist": [["测试", "1"]], "format": "av3a"},
    )
    res4 = decrypt_ncm_file(ncm_av3a, tmp_path / "out4", tag_engine, "output")
    assert res4.audio_format == "av3a"
    assert "av3a" in res4.warning.lower()

    # 5. Invalid magic bytes
    bad_file = tmp_path / "bad.ncm"
    bad_file.write_bytes(b"NOT_AN_NCM_FILE_HEADER")
    with pytest.raises(InvalidNcmError):
        decrypt_ncm_file(bad_file, tmp_path / "out_bad", tag_engine, "output")


def test_ncm_api_scan_and_decrypt(tmp_env, tmp_path: Path) -> None:
    cfg, music, _inbox, _data = tmp_env
    cfg = AppConfig(
        music_dir=cfg.music_dir,
        inbox_dir=cfg.inbox_dir,
        data_dir=cfg.data_dir,
        auth_disabled=True,
        log_level="WARNING",
    )
    src_flac = make_test_audio(tmp_path / "api_src.flac")
    cover_jpg = make_test_jpeg()
    ncm_path = build_synthetic_ncm(
        music / "测试目录" / "api_test.ncm",
        src_flac.read_bytes(),
        meta={
            "musicId": "2026",
            "musicName": "API测试曲",
            "artist": [["测试歌手", "1"]],
            "album": "测试专辑",
            "format": "flac",
        },
        cover_bytes=cover_jpg,
    )

    app = create_app(config=cfg, start_watcher=False)
    with TestClient(app) as client:
        # Old upload endpoints removed
        assert client.get("/api/ncm/items").status_code == 404

        # Scan discovers mounted .ncm
        r_scan = client.get("/api/ncm/scan")
        assert r_scan.status_code == 200, r_scan.text
        scan_data = r_scan.json()
        assert scan_data["total"] == 1
        assert scan_data["ffmpeg_available"] is True
        assert scan_data["items"][0]["meta"]["title"] == "API测试曲"

        # Enqueue batch decrypt task
        r_dec = client.post(
            "/api/ncm/decrypt",
            json={
                "paths": [str(ncm_path)],
                "auto_mp3": False,
                "trash_source": True,
                "organize": False,
            },
        )
        assert r_dec.status_code == 200, r_dec.text
        task_id = r_dec.json()["task_id"]

        # Poll task until completed
        status = ""
        for _ in range(50):
            r_task = client.get(f"/api/tasks/{task_id}")
            assert r_task.status_code == 200
            status = r_task.json()["status"]
            if status in ("succeeded", "failed", "cancelled"):
                break
            time.sleep(0.1)
        assert status == "succeeded"

        assert not ncm_path.exists()
        out_flac = music / "测试目录" / "api_test.flac"
        assert out_flac.is_file()
        read_res = app.state.tag_engine.read(out_flac, include_cover=True)
        assert read_res.metadata.has_cover is True
        assert read_res.metadata.title == "API测试曲"


@pytest.mark.asyncio
async def test_ncm_library_scan_and_batch_decrypt(tmp_env, tmp_path: Path) -> None:
    cfg, music, _inbox, _data = tmp_env
    cfg.ensure_dirs()
    db = Database(cfg.db_path)
    await db.init_schema()
    tag_engine = TagEngine(cover_cache_dir=cfg.cover_cache_path)
    scanner = LibraryScanner(db, cfg, tag_engine)
    organizer = Organizer(db, cfg, tag_engine)
    trash_service = TrashService(db, cfg, scanner)
    svc = NcmService(db, cfg, tag_engine, scanner, organizer, trash_service)

    src_flac = make_test_audio(tmp_path / "lib_src.flac")
    cover_jpg = make_test_jpeg()
    ncm_in_place = build_synthetic_ncm(
        music / "待解密" / "曲目1.ncm",
        src_flac.read_bytes(),
        meta={
            "musicName": "库内测试",
            "artist": [["库内歌手", "1"]],
            "album": "库内专辑",
            "format": "flac",
        },
        cover_bytes=cover_jpg,
    )
    ncm_mp3_org = build_synthetic_ncm(
        music / "待解密" / "曲目2.ncm",
        src_flac.read_bytes(),
        meta={
            "musicName": "整理测试",
            "artist": [["归档歌手", "2"]],
            "album": "归档专辑",
            "format": "flac",
        },
        cover_bytes=cover_jpg,
    )

    settings = RuntimeSettings()
    found = svc.scan_library_ncm(settings)
    assert len(found) == 2

    # 1. In-place lossless decrypt
    res1 = await svc.decrypt_library_ncm(
        paths=[str(ncm_in_place)],
        settings=settings,
        auto_mp3=False,
        trash_source=True,
        organize=False,
    )
    assert res1["converted"] == 1
    assert res1["trashed"] == 1
    assert not ncm_in_place.exists()
    assert (music / "待解密" / "曲目1.flac").is_file()

    # 2. Transcode to MP3 320k + organize + sidecars
    res2 = await svc.decrypt_library_ncm(
        paths=[str(ncm_mp3_org)],
        settings=settings,
        auto_mp3=True,
        trash_source=True,
        organize=True,
    )
    assert res2["converted"] == 1
    assert res2["trashed"] == 1
    assert not ncm_mp3_org.exists()
    expected_mp3 = music / "归档歌手" / "归档专辑" / "整理测试.mp3"
    assert expected_mp3.is_file()
    assert (music / "归档歌手" / "归档专辑" / "cover.jpg").is_file()
    assert (music / "归档歌手" / "归档专辑" / "album.jpg").is_file()
    mp3_read = tag_engine.read(expected_mp3, include_cover=True)
    assert mp3_read.metadata.has_cover is True
    assert mp3_read.metadata.title == "整理测试"

    async with db.session_factory() as sess:
        tracks = (await sess.execute(select(Track))).scalars().all()
        assert len(tracks) == 2
        trashed = (await sess.execute(select(TrashItem))).scalars().all()
        assert len(trashed) == 2
        assert all(t.reason == "ncm_source" for t in trashed)

    await db.dispose()


@pytest.mark.asyncio
async def test_real_cloudmusic_ncm_samples(tmp_env) -> None:
    """Read-only integration check against real NetEase .ncm samples in C:\\CloudMusic\\VipSongsDownload."""
    sample_dir = Path(r"C:\CloudMusic\VipSongsDownload")
    if not sample_dir.is_dir():
        pytest.skip("C:\\CloudMusic\\VipSongsDownload not available")

    samples = sorted(sample_dir.glob("*.ncm"))
    if not samples:
        pytest.skip("No .ncm samples found in C:\\CloudMusic\\VipSongsDownload")

    cfg, music, _inbox, _data = tmp_env
    cfg.ensure_dirs()
    db = Database(cfg.db_path)
    await db.init_schema()
    tag_engine = TagEngine(cover_cache_dir=cfg.cover_cache_path)
    scanner = LibraryScanner(db, cfg, tag_engine)
    organizer = Organizer(db, cfg, tag_engine)
    trash_service = TrashService(db, cfg, scanner)
    svc = NcmService(db, cfg, tag_engine, scanner, organizer, trash_service)
    settings = RuntimeSettings()

    # Copy read-only samples into temp music dir
    copied: list[Path] = []
    for sample in samples:
        dst = music / sample.name
        dst.write_bytes(sample.read_bytes())
        copied.append(dst)

    scanned = svc.scan_library_ncm(settings)
    assert len(scanned) == len(samples)

    # First sample: lossless FLAC
    res1 = await svc.decrypt_library_ncm(
        paths=[str(copied[0])],
        settings=settings,
        auto_mp3=False,
        trash_source=False,
        organize=False,
    )
    assert res1["converted"] == 1
    out1 = Path(res1["created_paths"][0])
    assert out1.suffix.lower() == ".flac"
    r1 = tag_engine.read(out1, include_cover=True)
    assert r1.tech.sample_rate_hz == 96000
    assert r1.tech.bit_depth == 24
    assert r1.metadata.has_cover is True
    assert r1.cover_mime == "image/png"

    # Second sample (if present): transcode to 320k MP3
    if len(copied) >= 2:
        res2 = await svc.decrypt_library_ncm(
            paths=[str(copied[1])],
            settings=settings,
            auto_mp3=True,
            trash_source=False,
            organize=False,
        )
        assert res2["converted"] == 1
        out2 = Path(res2["created_paths"][0])
        assert out2.suffix.lower() == ".mp3"
        r2 = tag_engine.read(out2, include_cover=True)
        assert r2.metadata.has_cover is True
        assert "冬眠" in r2.metadata.title

    await db.dispose()
