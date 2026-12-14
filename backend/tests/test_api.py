from __future__ import annotations

import asyncio

import httpx
import pytest

from app.main import create_app
from app.models import Track
from app.services.settings_service import MASK_PLACEHOLDER
from tests.conftest import make_test_audio


@pytest.mark.asyncio
async def test_api_auth_flow_scan_edit_and_settings(tmp_env) -> None:
    cfg, music, _inbox, _data = tmp_env
    make_test_audio(music / "阿兰" / "花千骨" / "阿兰 - 千古.flac")
    make_test_audio(music / "attachments" / "ignored.flac")

    app = create_app(config=cfg, start_watcher=False)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            # Public health
            h = await client.get("/api/health")
            assert h.status_code == 200
            assert h.json()["status"] == "healthy"

            # Needs setup initially
            me = await client.get("/api/auth/me")
            assert me.json()["needs_setup"] is True

            # Unauthenticated access rejected
            assert (await client.get("/api/files/tree")).status_code == 401

            # Setup admin
            s = await client.post("/api/auth/setup", json={"username": "admin", "password": "secret-password"})
            assert s.status_code == 200

            # Logout then test bad login
            await client.post("/api/auth/logout")
            bad = await client.post("/api/auth/login", json={"username": "admin", "password": "wrong"})
            assert bad.status_code == 401

            # Login success
            ok = await client.post("/api/auth/login", json={"username": "admin", "password": "secret-password"})
            assert ok.status_code == 200

            # Trigger scan and wait for completion
            scan_resp = await client.post("/api/files/scan", json={"force": False})
            assert scan_resp.status_code == 200
            task_id = scan_resp.json()["task_id"]

            for _ in range(40):
                t = await client.get(f"/api/tasks/{task_id}")
                if t.json()["status"] in ("succeeded", "failed"):
                    break
                await asyncio.sleep(0.1)
            assert t.json()["status"] == "succeeded"

            # attachments/ignored.flac must be excluded
            lst = await client.get("/api/files/list")
            assert lst.status_code == 200
            items = lst.json()["items"]
            assert len(items) == 1
            track_id = items[0]["id"]

            # Patch track tags
            patch = await client.patch(
                f"/api/tracks/{track_id}",
                json={"title": "千古", "artist": "阿兰", "album": "花千骨 电视原声带", "lyrics": "[00:01.000]test"},
            )
            assert patch.status_code == 200
            assert patch.json()["title"] == "千古"

            # Organize dry-run preview
            prev = await client.post("/api/organize/preview", json={"track_ids": [track_id]})
            assert prev.status_code == 200
            assert len(prev.json()["items"]) == 1

            # Settings secret masking
            cur = (await client.get("/api/settings")).json()
            cur["acoustid_api_key"] = "my-secret-acoustid"
            cur["sources"][0]["cookie"] = "MUSIC_U=abcdef"
            saved = await client.put("/api/settings", json=cur)
            assert saved.status_code == 200
            assert saved.json()["acoustid_api_key"] == MASK_PLACEHOLDER
            assert saved.json()["sources"][0]["cookie"] == MASK_PLACEHOLDER


@pytest.mark.asyncio
async def test_api_auth_disabled_mode(tmp_env) -> None:
    cfg, _music, _inbox, _data = tmp_env
    cfg.auth_disabled = True
    app = create_app(config=cfg, start_watcher=False)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            me = await client.get("/api/auth/me")
            assert me.json()["auth_disabled"] is True
            assert me.json()["authenticated"] is True
            assert (await client.get("/api/files/tree")).status_code == 200


@pytest.mark.asyncio
async def test_files_ids_pagination_and_large_selection(tmp_env) -> None:
    cfg, music, _inbox, _data = tmp_env
    cfg.auth_disabled = True
    app = create_app(config=cfg, start_watcher=False)
    async with app.router.lifespan_context(app):
        tracks_to_insert: list[Track] = []
        expected_ids: list[str] = []
        for idx in range(250):
            tid = f"t{idx:04d}"
            folder = "Alpha" if idx < 150 else "Beta"
            artist = "Shared Artist A" if idx % 2 == 0 else "Shared Artist B"
            title = f"SpecialSong {idx}" if idx < 12 else f"Track {idx:03d}"
            rel = f"{folder}/{title}.flac"
            tracks_to_insert.append(
                Track(
                    id=tid,
                    path=str(music / folder / f"{title}.flac"),
                    rel_path=rel,
                    library_root=str(music),
                    format="flac",
                    title=title,
                    artist=artist,
                    album="Test Album",
                    has_cover=(idx % 3 != 0),
                    has_embedded_lyrics=(idx % 5 != 0),
                    has_sidecar_lrc=False,
                    scrape_status="review" if idx % 7 == 0 else "pending",
                )
            )
            expected_ids.append(tid)

        async with app.state.db.session_factory() as sess:
            sess.add_all(tracks_to_insert)
            await sess.commit()

        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            # Deterministic pagination with duplicate sort values
            p1 = await client.get("/api/files/list?page=1&page_size=200&sort_by=artist")
            p2 = await client.get("/api/files/list?page=2&page_size=200&sort_by=artist")
            assert p1.status_code == 200
            assert p2.status_code == 200
            p1_items = p1.json()["items"]
            p2_items = p2.json()["items"]
            assert len(p1_items) == 200
            assert len(p2_items) == 50
            combined_ids = [t["id"] for t in p1_items] + [t["id"] for t in p2_items]
            assert len(set(combined_ids)) == 250

            # /files/ids returns all 250 IDs in the exact same order
            ids_resp = await client.get("/api/files/ids?sort_by=artist")
            assert ids_resp.status_code == 200
            ids_data = ids_resp.json()
            assert ids_data["total"] == 250
            assert ids_data["ids"] == combined_ids

            # Filter support
            alpha_resp = await client.get("/api/files/ids?folder=Alpha")
            assert alpha_resp.status_code == 200
            assert alpha_resp.json()["total"] == 150

            search_resp = await client.get("/api/files/ids?search=SpecialSong")
            assert search_resp.status_code == 200
            assert search_resp.json()["total"] == 12

            cover_resp = await client.get("/api/files/ids?filter_type=missing_cover")
            assert cover_resp.status_code == 200
            assert cover_resp.json()["total"] == sum(1 for i in range(250) if i % 3 == 0)

            lyrics_resp = await client.get("/api/files/ids?filter_type=missing_lyrics")
            assert lyrics_resp.status_code == 200
            assert lyrics_resp.json()["total"] == sum(1 for i in range(250) if i % 5 == 0)

            review_resp = await client.get("/api/files/ids?filter_type=review")
            assert review_resp.status_code == 200
            assert review_resp.json()["total"] == sum(1 for i in range(250) if i % 7 == 0)

            # Chunked query in CleanerEngine handles > 1,000 IDs + duplicates
            synthetic = [f"missing_{i:04d}" for i in range(900)]
            big_list = expected_ids + expected_ids[:10] + synthetic
            loaded = await app.state.cleaner._load_tracks_for_scope(big_list)
            assert len(loaded) == 250
            assert {t.id for t in loaded} == set(expected_ids)

            # Organize preview batches > 200 track IDs and preserves request order
            reversed_ids = list(reversed(expected_ids))
            prev_resp = await client.post("/api/organize/preview", json={"track_ids": reversed_ids})
            assert prev_resp.status_code == 200
            prev_items = prev_resp.json()["items"]
            assert len(prev_items) == 250
            assert [it["track_id"] for it in prev_items] == reversed_ids


@pytest.mark.asyncio
async def test_database_init_does_not_create_dir_before_init_schema(tmp_path) -> None:
    from app.db import Database

    db_dir = tmp_path / "lazy_data"
    db_path = db_dir / "miufy.db"
    db = Database(db_path)
    assert not db_dir.exists()

    await db.init_schema()
    assert db_path.is_file()
    await db.dispose()


def test_create_app_has_no_disk_side_effects_before_lifespan(tmp_path) -> None:
    from app.config import AppConfig

    base = tmp_path / "never_created"
    cfg = AppConfig(data_dir=str(base / "data"), music_dir=str(base / "music"))
    create_app(config=cfg, start_watcher=False)
    assert not base.exists()
