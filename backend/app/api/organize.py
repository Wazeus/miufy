from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, Request
from sqlalchemy import select

from app.core.auth import require_auth
from app.engines.tag_engine import TrackMetadata
from app.models import Track
from app.schemas.api import OrganizeExecuteRequest, OrganizePreviewRequest
from app.services.settings_service import load_settings

router = APIRouter(prefix="/organize", tags=["organize"], dependencies=[Depends(require_auth)])


@router.post("/preview")
async def preview_organize(payload: OrganizePreviewRequest, request: Request) -> dict:
    db = request.app.state.db
    organizer = request.app.state.organizer
    settings = await load_settings(db)
    if payload.template and payload.template.strip():
        settings = settings.model_copy(update={"organize_template": payload.template.strip()})

    items: list[dict[str, Any]] = []
    async with db.session_factory() as sess:
        unique_ids = list(dict.fromkeys(payload.track_ids))
        tracks_by_id: dict[str, Track] = {}
        for i in range(0, len(unique_ids), 500):
            chunk = unique_ids[i : i + 500]
            rows = (await sess.execute(select(Track).where(Track.id.in_(chunk)))).scalars().all()
            for t in rows:
                tracks_by_id[t.id] = t

        for tid in payload.track_ids:
            track = tracks_by_id.get(tid)
            if track is None:
                continue
            src = Path(track.path)
            meta = TrackMetadata(
                title=track.title,
                artist=track.artist,
                album=track.album,
                album_artist=track.album_artist,
                date=track.date,
                year=track.year,
                track_number=track.track_number,
                disc_number=track.disc_number,
            )
            dst = organizer.render_target_path(meta, src.suffix, settings, fallback_stem=src.stem)
            same = src.resolve() == dst.resolve()
            conflict = (not same) and dst.exists() and (str(src.resolve()).lower() != str(dst.resolve()).lower())
            items.append(
                {
                    "track_id": tid,
                    "title": track.title or src.stem,
                    "artist": track.artist,
                    "old_path": str(src),
                    "new_path": str(dst),
                    "will_move": not same,
                    "conflict": conflict,
                }
            )
    return {"items": items, "template": settings.organize_template}


@router.post("/execute")
async def execute_organize(payload: OrganizeExecuteRequest, request: Request) -> dict:
    task_manager = request.app.state.task_manager
    task_id = await task_manager.enqueue(
        "organize",
        {"track_ids": payload.track_ids, "write_sidecars": payload.write_sidecars},
        message=f"批量整理 {len(payload.track_ids)} 首曲目",
    )
    return {"task_id": task_id}
