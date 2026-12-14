from __future__ import annotations

import httpx
import pytest

from app.db import Database
from app.engines.organizer import Organizer
from app.engines.scanner import LibraryScanner
from app.engines.tag_engine import TagEngine, TrackMetadata
from app.main import create_app
from app.services.history_service import HistoryService
from tests.conftest import make_test_audio, make_test_jpeg


@pytest.mark.asyncio
async def test_history_rollback_restores_tags_cover_and_path(tmp_env) -> None:
    cfg, music, _inbox, _data = tmp_env
    db = Database(cfg.db_path)
    await db.init_schema()
    tag_engine = TagEngine(cfg.cover_cache_path)
    scanner = LibraryScanner(db, cfg, tag_engine)
    organizer = Organizer(db, cfg, tag_engine)
    history = HistoryService(db, cfg, tag_engine, organizer)

    orig_path = make_test_audio(music / "old_song.flac")
    orig_cover = make_test_jpeg((30, 80, 180))
    tag_engine.write(
        orig_path,
        TrackMetadata(title="Original Title", artist="Original Artist", album="Original Album"),
        cover_bytes=orig_cover,
        mode="overwrite_all",
    )
    track = await scanner.index_single_file(orig_path, music, force=True)
    assert track is not None

    from app.services.settings_service import RuntimeSettings

    new_cover = make_test_jpeg((220, 40, 40))
    org_res = await organizer.organize_track(
        track_id=track.id,
        settings=RuntimeSettings(),
        updates=TrackMetadata(title="New Title", artist="New Artist", album="New Album"),
        cover_bytes=new_cover,
        mode="overwrite_all",
        move_file=True,
        batch_task_id="batch-1",
    )
    assert org_res.moved is True
    assert org_res.operation_log_id is not None
    assert not orig_path.exists()

    # Rollback
    rb = await history.rollback_batch("batch-1")
    assert rb["reverted"] == 1
    assert orig_path.is_file()
    restored = tag_engine.read(orig_path, include_cover=True)
    assert restored.metadata.title == "Original Title"
    assert restored.metadata.artist == "Original Artist"
    assert restored.cover_bytes == orig_cover

    await db.dispose()


@pytest.mark.asyncio
async def test_trash_delete_restore_purge_and_streaming(tmp_env) -> None:
    cfg, music, _inbox, _data = tmp_env
    cfg.auth_disabled = True
    audio = make_test_audio(music / "Artist" / "Album" / "song.flac", duration_sec=1.5)

    app = create_app(config=cfg, start_watcher=False)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            track = await app.state.scanner.index_single_file(audio, music)
            assert track is not None

            # HTTP Range streaming (206 Partial Content)
            r_range = await client.get(
                f"/api/tracks/{track.id}/stream",
                headers={"Range": "bytes=0-1023"},
            )
            assert r_range.status_code == 206
            assert len(r_range.content) == 1024
            assert r_range.headers["accept-ranges"] == "bytes"
            assert r_range.headers["content-range"].startswith("bytes 0-1023/")

            # On-demand FFmpeg MP3 transcode streaming
            r_tc = await client.get(f"/api/tracks/{track.id}/stream?transcode=1")
            assert r_tc.status_code == 200
            assert "audio/mpeg" in r_tc.headers["content-type"]
            assert len(r_tc.content) > 1000

            # Soft-delete to /data/trash
            d = await client.delete(f"/api/tracks/{track.id}")
            assert d.status_code == 200
            trash_id = d.json()["trash_id"]
            assert not audio.exists()

            # Restore back to original path
            rst = await client.post(f"/api/trash/{trash_id}/restore")
            assert rst.status_code == 200
            assert audio.is_file()
            new_track_id = rst.json()["track_id"]
            assert new_track_id is not None

            # Soft-delete again and permanently purge
            d2 = await client.delete(f"/api/tracks/{new_track_id}")
            trash_id_2 = d2.json()["trash_id"]
            p = await client.delete(f"/api/trash/{trash_id_2}")
            assert p.status_code == 200
            listing = (await client.get("/api/trash")).json()
            assert listing["total"] == 0


@pytest.mark.asyncio
async def test_history_track_groups_and_search(tmp_env) -> None:
    cfg, music, _inbox, _data = tmp_env
    cfg.auth_disabled = True
    app = create_app(config=cfg, start_watcher=False)

    async with app.router.lifespan_context(app):
        scanner = app.state.scanner
        db = app.state.db

        p_a = make_test_audio(music / "Jay" / "song_a.flac", duration_sec=2.0)
        p_b = make_test_audio(music / "Eason" / "song_b.flac", duration_sec=2.0)
        app.state.tag_engine.write(p_a, TrackMetadata(title="七里香", artist="周杰伦", album="七里香"), mode="overwrite_all")
        app.state.tag_engine.write(p_b, TrackMetadata(title="浮夸", artist="陈奕迅", album="U87"), mode="overwrite_all")
        t_a = await scanner.index_single_file(p_a, music, force=True)
        t_b = await scanner.index_single_file(p_b, music, force=True)
        assert t_a and t_b

        from app.models import OperationLog

        async with db.session_factory() as sess:
            sess.add_all(
                [
                    OperationLog(
                        track_id=t_a.id,
                        op_type="tag_write",
                        old_path=str(p_a),
                        new_path=str(p_a),
                        before_meta_json='{"title":"旧歌名"}',
                        after_meta_json='{"title":"七里香","artist":"周杰伦"}',
                        created_at=100.0,
                    ),
                    OperationLog(
                        track_id=t_a.id,
                        op_type="move",
                        old_path=str(p_a),
                        new_path="/music/周杰伦/七里香.flac",
                        before_meta_json='{"title":"七里香"}',
                        after_meta_json='{"title":"七里香"}',
                        created_at=200.0,
                    ),
                    OperationLog(
                        track_id=t_b.id,
                        op_type="cover_optimize",
                        old_path=str(p_b),
                        new_path=str(p_b),
                        before_meta_json='{"title":"浮夸"}',
                        after_meta_json='{"title":"浮夸"}',
                        before_cover_hash="aaa",
                        after_cover_hash="bbb",
                        created_at=300.0,
                    ),
                ]
            )
            await sess.commit()

        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            r_all = await client.get("/api/history/tracks")
            assert r_all.status_code == 200
            data = r_all.json()
            assert data["total"] == 2
            assert data["total_logs"] == 3
            # Ordered newest-first: Eason (300.0) then Jay (200.0)
            assert data["items"][0]["title"] == "浮夸"
            assert data["items"][0]["op_count"] == 1
            assert data["items"][1]["title"] == "七里香"
            assert data["items"][1]["op_count"] == 2
            assert data["items"][1]["active_count"] == 2
            assert set(data["items"][1]["op_types"]) == {"tag_write", "move"}

            # Multi-token search by artist + title
            r_s1 = (await client.get("/api/history/tracks?search=周杰伦 七里香")).json()
            assert r_s1["total"] == 1
            assert r_s1["items"][0]["track_id"] == t_a.id

            # Search by old/new path
            r_s2 = (await client.get("/api/history/tracks?search=Eason")).json()
            assert r_s2["total"] == 1
            assert r_s2["items"][0]["track_id"] == t_b.id

            # Fetch timeline for Song A
            r_logs = (await client.get(f"/api/history?track_id={t_a.id}")).json()
            assert r_logs["total"] == 2
            assert [it["op_type"] for it in r_logs["items"]] == ["move", "tag_write"]


@pytest.mark.asyncio
async def test_history_batches_task_counts_and_batch_rollback(tmp_env) -> None:
    cfg, music, _inbox, _data = tmp_env
    cfg.auth_disabled = True
    app = create_app(config=cfg, start_watcher=False)

    async with app.router.lifespan_context(app):
        scanner = app.state.scanner
        db = app.state.db
        tag_engine = app.state.tag_engine
        organizer = app.state.organizer

        p_a = make_test_audio(music / "Jay" / "song_a.flac", duration_sec=2.0)
        p_b = make_test_audio(music / "Eason" / "song_b.flac", duration_sec=2.0)
        tag_engine.write(p_a, TrackMetadata(title="晴天", artist="周杰伦", album="叶惠美"), mode="overwrite_all")
        tag_engine.write(p_b, TrackMetadata(title="十年", artist="陈奕迅", album="黑白灰"), mode="overwrite_all")
        t_a = await scanner.index_single_file(p_a, music, force=True)
        t_b = await scanner.index_single_file(p_b, music, force=True)
        assert t_a and t_b

        from app.models import Task
        from app.services.settings_service import RuntimeSettings

        settings = RuntimeSettings()
        await organizer.organize_track(
            track_id=t_a.id,
            settings=settings,
            updates=TrackMetadata(title="晴天", artist="周杰伦", album="叶惠美"),
            mode="overwrite_all",
            move_file=True,
            batch_task_id="task-batch-1",
        )
        await organizer.organize_track(
            track_id=t_b.id,
            settings=settings,
            updates=TrackMetadata(title="十年", artist="陈奕迅", album="黑白灰"),
            mode="overwrite_all",
            move_file=True,
            batch_task_id="task-batch-1",
        )

        async with db.session_factory() as sess:
            sess.add_all(
                [
                    Task(id="task-batch-1", type="organize", status="succeeded", message="整理进度 2/2", created_at=200.0),
                    Task(id="task-scan-1", type="scan", status="succeeded", message="扫描完成", created_at=300.0),
                ]
            )
            await sess.commit()

        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            # Verify /api/tasks exposes edit_log_count
            r_tasks = await client.get("/api/tasks")
            assert r_tasks.status_code == 200
            task_map = {t["id"]: t for t in r_tasks.json()["items"]}
            assert task_map["task-batch-1"]["edit_log_count"] == 2
            assert task_map["task-scan-1"]["edit_log_count"] == 0

            r_single_task = await client.get("/api/tasks/task-batch-1")
            assert r_single_task.status_code == 200
            assert r_single_task.json()["edit_log_count"] == 2

            # Verify /api/history/batches grouping and metadata
            r_batches = await client.get("/api/history/batches")
            assert r_batches.status_code == 200
            bdata = r_batches.json()
            assert bdata["total"] == 1
            assert bdata["total_revertible"] == 2
            b0 = bdata["items"][0]
            assert b0["batch_task_id"] == "task-batch-1"
            assert b0["task_type"] == "organize"
            assert b0["track_count"] == 2
            assert b0["total_logs"] == 2
            assert b0["revertible_count"] == 2

            # Verify Chinese task-type search and track search
            r_s_type = (await client.get("/api/history/batches?search=目录整理")).json()
            assert r_s_type["total"] == 1
            r_s_track = (await client.get("/api/history/batches?search=陈奕迅 十年")).json()
            assert r_s_track["total"] == 1

            # Verify exact task_type filter
            r_f_ok = (await client.get("/api/history/batches?task_type=organize")).json()
            assert r_f_ok["total"] == 1
            r_f_miss = (await client.get("/api/history/batches?task_type=scrape_batch")).json()
            assert r_f_miss["total"] == 0

            # Verify /api/history?batch_task_id=... includes enriched track info
            r_blog = (await client.get("/api/history?batch_task_id=task-batch-1")).json()
            assert r_blog["total"] == 2
            titles = {it["title"] for it in r_blog["items"]}
            assert titles == {"晴天", "十年"}
            assert all(it.get("artist") and it.get("rel_path") for it in r_blog["items"])

            # Trigger batch rollback and verify status filters update
            r_rb = await client.post("/api/history/batch/task-batch-1/rollback")
            assert r_rb.status_code == 200
            assert r_rb.json()["reverted"] == 2

            r_rev = (await client.get("/api/history/batches?status=revertible")).json()
            assert r_rev["total"] == 0
            r_done = (await client.get("/api/history/batches?status=reverted")).json()
            assert r_done["total"] == 1
            assert r_done["items"][0]["revertible_count"] == 0
            assert r_done["items"][0]["reverted_count"] == 2
