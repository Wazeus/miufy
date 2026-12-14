from __future__ import annotations

import asyncio
import io
import time

import httpx
import pytest
from PIL import Image

from app.engines.cover_optimizer import inspect_cover_bytes, optimize_cover_bytes
from app.engines.tag_engine import TrackMetadata
from app.main import create_app
from tests.conftest import make_test_audio


def _make_image_bytes(
    size: tuple[int, int],
    *,
    fmt: str = "JPEG",
    mode: str = "RGB",
    progressive: bool = False,
    quality: int = 92,
    noisy: bool = False,
) -> bytes:
    if noisy:
        import os

        raw = os.urandom(size[0] * size[1] * (4 if mode == "RGBA" else 3))
        img = Image.frombytes(mode, size, raw)
    else:
        color = (180, 90, 60, 255) if mode == "RGBA" else (180, 90, 60) if mode == "RGB" else (20, 40, 60, 80)
        img = Image.new(mode, size, color)
    buf = io.BytesIO()
    if fmt == "JPEG":
        img.save(buf, format="JPEG", quality=quality, progressive=progressive)
    else:
        img.save(buf, format=fmt)
    return buf.getvalue()


async def _wait_task(client: httpx.AsyncClient, task_id: str, timeout: float = 15.0) -> dict:
    deadline = time.time() + timeout
    while time.time() < deadline:
        resp = await client.get(f"/api/tasks/{task_id}")
        assert resp.status_code == 200
        data = resp.json()
        if data["status"] in ("succeeded", "failed", "cancelled"):
            return data
        await asyncio.sleep(0.05)
    raise AssertionError(f"Task {task_id} did not finish within {timeout}s")


def test_inspect_and_optimize_cover_bytes() -> None:
    # 1. Oversize JPEG (2400x2400)
    big_jpg = _make_image_bytes((2400, 2400), fmt="JPEG", mode="RGB")
    info_big = inspect_cover_bytes(big_jpg, max_side=1200, max_size_kb=500)
    assert info_big["needs_optimize"] is True
    assert "oversize_dim" in info_big["reasons"]

    opt_bytes, opt_mime, stats = optimize_cover_bytes(big_jpg, max_side=1200, max_size_kb=500, quality=88)
    assert opt_mime == "image/jpeg"
    assert stats["changed"] is True
    assert stats["after_width"] == 1200 and stats["after_height"] == 1200
    with Image.open(io.BytesIO(opt_bytes)) as im:
        assert im.format == "JPEG" and im.mode == "RGB" and not im.info.get("progressive")

    # 2. RGBA PNG (1000x1000)
    rgba_png = _make_image_bytes((1000, 1000), fmt="PNG", mode="RGBA")
    info_png = inspect_cover_bytes(rgba_png, max_side=1200, max_size_kb=500)
    assert info_png["needs_optimize"] is True
    assert "non_jpeg" in info_png["reasons"]
    assert "non_rgb_mode" in info_png["reasons"]
    opt_png, _, st_png = optimize_cover_bytes(rgba_png, max_side=1200, max_size_kb=500)
    assert st_png["changed"] is True
    with Image.open(io.BytesIO(opt_png)) as im:
        assert im.format == "JPEG" and im.mode == "RGB"

    # 3. CMYK JPEG (800x800)
    cmyk_jpg = _make_image_bytes((800, 800), fmt="JPEG", mode="CMYK")
    info_cmyk = inspect_cover_bytes(cmyk_jpg, max_side=1200, max_size_kb=500)
    assert info_cmyk["needs_optimize"] is True
    assert "non_rgb_mode" in info_cmyk["reasons"]
    opt_cmyk, _, st_cmyk = optimize_cover_bytes(cmyk_jpg, max_side=1200, max_size_kb=500)
    assert st_cmyk["changed"] is True
    with Image.open(io.BytesIO(opt_cmyk)) as im:
        assert im.format == "JPEG" and im.mode == "RGB"

    # 4. Progressive JPEG (800x800)
    prog_jpg = _make_image_bytes((800, 800), fmt="JPEG", mode="RGB", progressive=True)
    info_prog = inspect_cover_bytes(prog_jpg, max_side=1200, max_size_kb=500)
    assert info_prog["needs_optimize"] is True
    assert "progressive_jpeg" in info_prog["reasons"]
    opt_prog, _, st_prog = optimize_cover_bytes(prog_jpg, max_side=1200, max_size_kb=500)
    assert st_prog["changed"] is True
    with Image.open(io.BytesIO(opt_prog)) as im:
        assert im.format == "JPEG" and im.mode == "RGB" and not im.info.get("progressive")

    # 5. Clean small Baseline RGB JPEG (500x500)
    clean_jpg = _make_image_bytes((500, 500), fmt="JPEG", mode="RGB", progressive=False)
    info_clean = inspect_cover_bytes(clean_jpg, max_side=1200, max_size_kb=500)
    assert info_clean["needs_optimize"] is False
    assert info_clean["corrupted"] is False
    assert info_clean["reasons"] == []

    # 6. Corrupted bytes
    info_bad = inspect_cover_bytes(b"not-an-image", max_side=1200, max_size_kb=500)
    assert info_bad["corrupted"] is True
    assert info_bad["needs_optimize"] is False
    assert info_bad["reasons"] == ["unreadable"]

    # 7. Adaptive quality step-down when max_size_kb is tight
    noisy_jpg = _make_image_bytes((600, 600), fmt="JPEG", mode="RGB", quality=95, noisy=True)
    _, _, st_tight = optimize_cover_bytes(noisy_jpg, max_side=600, max_size_kb=80, quality=92)
    assert st_tight["changed"] is True
    assert st_tight["quality_used"] <= 82


@pytest.mark.asyncio
async def test_cover_optimizer_scan_optimize_sidecar_and_batch_rollback(tmp_env) -> None:
    cfg, music, _inbox, _data = tmp_env
    cfg.auth_disabled = True
    app = create_app(config=cfg, start_watcher=False)

    async with app.router.lifespan_context(app):
        tag_engine = app.state.tag_engine
        scanner = app.state.scanner

        big_jpg = _make_image_bytes((2400, 2400), fmt="JPEG", mode="RGB", noisy=True)
        rgba_png = _make_image_bytes((1000, 1000), fmt="PNG", mode="RGBA")
        clean_jpg = _make_image_bytes((500, 500), fmt="JPEG", mode="RGB")

        p_big = make_test_audio(music / "ArtistA" / "AlbumBig" / "01 - Big.flac", duration_sec=2.0)
        p_big_sidecar = p_big.parent / "cover.jpg"
        p_big_sidecar.write_bytes(big_jpg)
        tag_engine.write(
            p_big,
            TrackMetadata(title="Big", artist="ArtistA", album="AlbumBig", lyrics="[00:01.00]Hello"),
            cover_bytes=big_jpg,
            cover_mime="image/jpeg",
            mode="overwrite_all",
        )

        p_png = make_test_audio(music / "ArtistB" / "AlbumPng" / "01 - Png.flac", duration_sec=2.0)
        tag_engine.write(
            p_png,
            TrackMetadata(title="Png", artist="ArtistB", album="AlbumPng"),
            cover_bytes=rgba_png,
            cover_mime="image/png",
            mode="overwrite_all",
        )

        p_clean = make_test_audio(music / "ArtistC" / "AlbumClean" / "01 - Clean.flac", duration_sec=2.0)
        tag_engine.write(
            p_clean,
            TrackMetadata(title="Clean", artist="ArtistC", album="AlbumClean"),
            cover_bytes=clean_jpg,
            cover_mime="image/jpeg",
            mode="overwrite_all",
        )

        t_big = await scanner.index_single_file(p_big, music, force=True)
        t_png = await scanner.index_single_file(p_png, music, force=True)
        t_clean = await scanner.index_single_file(p_clean, music, force=True)
        assert t_big and t_png and t_clean

        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            # 1. Scan
            s_resp = await client.post(
                "/api/covers/scan",
                json={"scope": "all", "max_side": 1000, "max_size_kb": 500, "quality": 88, "convert_non_jpeg": True},
            )
            assert s_resp.status_code == 200
            s_task = await _wait_task(client, s_resp.json()["task_id"])
            assert s_task["status"] == "succeeded"

            rep = (await client.get("/api/covers/report")).json()
            assert rep["scanned_tracks"] == 3
            assert rep["with_cover_count"] == 3
            assert rep["affected_count"] == 2
            by_id = {it["track_id"]: it for it in rep["items"]}
            assert t_big.id in by_id and "oversize_dim" in by_id[t_big.id]["reasons"]
            assert t_png.id in by_id and "non_jpeg" in by_id[t_png.id]["reasons"]
            assert t_clean.id not in by_id

            # 2. Optimize both flagged tracks
            o_resp = await client.post(
                "/api/covers/optimize",
                json={
                    "track_ids": [t_big.id, t_png.id],
                    "max_side": 1000,
                    "max_size_kb": 500,
                    "quality": 88,
                    "convert_non_jpeg": True,
                    "sync_sidecar": True,
                },
            )
            assert o_resp.status_code == 200
            opt_task_id = o_resp.json()["task_id"]
            o_task = await _wait_task(client, opt_task_id)
            assert o_task["status"] == "succeeded"
            assert o_task["result_summary"]["optimized"] == 2
            assert o_task["result_summary"]["sidecars_updated"] == 1

            # Verify tags/lyrics preserved & embedded covers normalized
            res_big = tag_engine.read(p_big, include_cover=True)
            assert res_big.metadata.title == "Big"
            assert res_big.metadata.lyrics == "[00:01.00]Hello"
            assert res_big.cover_bytes is not None
            with Image.open(io.BytesIO(res_big.cover_bytes)) as im:
                assert im.format == "JPEG" and im.mode == "RGB" and max(im.size) <= 1000
                assert not im.info.get("progressive")
            assert p_big_sidecar.stat().st_size < len(big_jpg)

            res_png = tag_engine.read(p_png, include_cover=True)
            assert res_png.metadata.title == "Png"
            assert res_png.cover_bytes is not None
            with Image.open(io.BytesIO(res_png.cover_bytes)) as im:
                assert im.format == "JPEG" and im.mode == "RGB"

            # Report pruned to 0
            rep_after = (await client.get("/api/covers/report")).json()
            assert rep_after["affected_count"] == 0

            # 3. Batch rollback restores original 2400px JPEG and 1000px PNG
            rb_resp = await client.post(f"/api/history/batch/{opt_task_id}/rollback")
            assert rb_resp.status_code == 200
            assert rb_resp.json()["reverted"] == 2

            res_big_rb = tag_engine.read(p_big, include_cover=True)
            assert res_big_rb.cover_bytes == big_jpg
            res_png_rb = tag_engine.read(p_png, include_cover=True)
            assert res_png_rb.cover_bytes == rgba_png

            # 4. Delete report resets cleanly
            del_resp = await client.delete("/api/covers/report")
            assert del_resp.status_code == 200
            rep_cleared = (await client.get("/api/covers/report")).json()
            assert rep_cleared["generated_at"] is None
            assert rep_cleared["items"] == []
