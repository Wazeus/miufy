from __future__ import annotations

from collections import defaultdict
from typing import Any, Optional

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import func, or_, select

from app.core.auth import require_auth
from app.models import Track
from app.schemas.api import ScanRequest

router = APIRouter(prefix="/files", tags=["files"], dependencies=[Depends(require_auth)])


def serialize_track(t: Track) -> dict[str, Any]:
    return {
        "id": t.id,
        "path": t.path,
        "rel_path": t.rel_path,
        "library_root": t.library_root,
        "file_size": t.file_size,
        "mtime_ns": t.mtime_ns,
        "format": t.format,
        "duration_ms": t.duration_ms,
        "bitrate_kbps": t.bitrate_kbps,
        "sample_rate_hz": t.sample_rate_hz,
        "bit_depth": t.bit_depth,
        "channels": t.channels,
        "lossless": t.lossless,
        "title": t.title,
        "artist": t.artist,
        "album": t.album,
        "album_artist": t.album_artist,
        "date": t.date,
        "year": t.year,
        "track_number": t.track_number,
        "track_total": t.track_total,
        "disc_number": t.disc_number,
        "disc_total": t.disc_total,
        "genre": t.genre,
        "comment": t.comment,
        "isrc": t.isrc,
        "musicbrainz_recording_id": t.musicbrainz_recording_id,
        "has_cover": t.has_cover,
        "has_embedded_lyrics": t.has_embedded_lyrics,
        "has_sidecar_lrc": t.has_sidecar_lrc,
        "scrape_status": t.scrape_status,
        "last_op_id": t.last_op_id,
        "updated_at": t.updated_at,
    }


@router.get("/tree")
async def get_folder_tree(request: Request) -> dict:
    db = request.app.state.db
    async with db.session_factory() as sess:
        rows = (await sess.execute(select(Track.rel_path, Track.scrape_status, Track.has_cover, Track.has_embedded_lyrics, Track.has_sidecar_lrc))).all()

    root_node: dict[str, Any] = {"key": "", "label": "全部曲目", "count": 0, "children": {}}
    stats = {
        "total": 0,
        "missing_tags": 0,
        "missing_cover": 0,
        "missing_lyrics": 0,
        "review": 0,
    }

    for rel_path, status, has_cover, has_emb_lrc, has_side_lrc in rows:
        stats["total"] += 1
        root_node["count"] += 1
        if not has_cover:
            stats["missing_cover"] += 1
        if not (has_emb_lrc or has_side_lrc):
            stats["missing_lyrics"] += 1
        if status == "review":
            stats["review"] += 1

        parts = (rel_path or "").replace("\\", "/").split("/")[:-1]
        curr = root_node
        path_acc = ""
        for part in parts:
            if not part:
                continue
            path_acc = f"{path_acc}/{part}" if path_acc else part
            child = curr["children"].get(part)
            if child is None:
                child = {"key": path_acc, "label": part, "count": 0, "children": {}}
                curr["children"][part] = child
            child["count"] += 1
            curr = child

    def _to_list(node: dict[str, Any]) -> dict[str, Any]:
        children_sorted = sorted(node["children"].values(), key=lambda c: c["label"].lower())
        return {
            "key": node["key"],
            "label": node["label"],
            "count": node["count"],
            "children": [_to_list(c) for c in children_sorted],
        }

    # Count missing_tags separately
    async with db.session_factory() as sess:
        missing_tags_cnt = await sess.scalar(
            select(func.count(Track.id)).where(
                or_(Track.title == "", Track.artist == "", Track.album == "")
            )
        )
        stats["missing_tags"] = int(missing_tags_cnt or 0)

    return {"tree": _to_list(root_node), "stats": stats}


def _build_track_conditions(
    *,
    search: str,
    folder: str,
    filter_type: str,
    status_filter: str,
) -> list[Any]:
    conditions: list[Any] = []
    if folder:
        prefix = folder.strip("/")
        if prefix:
            conditions.append(
                or_(Track.rel_path.startswith(prefix + "/"), Track.rel_path == prefix)
            )

    if search.strip():
        kw = f"%{search.strip()}%"
        conditions.append(
            or_(
                Track.title.ilike(kw),
                Track.artist.ilike(kw),
                Track.album.ilike(kw),
                Track.rel_path.ilike(kw),
            )
        )

    if filter_type == "missing_tags":
        conditions.append(or_(Track.title == "", Track.artist == "", Track.album == ""))
    elif filter_type == "missing_cover":
        conditions.append(Track.has_cover == False)  # noqa: E712
    elif filter_type == "missing_lyrics":
        conditions.append(Track.has_embedded_lyrics == False)  # noqa: E712
        conditions.append(Track.has_sidecar_lrc == False)  # noqa: E712
    elif filter_type == "review":
        conditions.append(Track.scrape_status == "review")

    if status_filter:
        conditions.append(Track.scrape_status == status_filter)

    return conditions


def _resolve_track_order(sort_by: str, sort_dir: str) -> tuple[Any, Any]:
    sort_map = {
        "rel_path": Track.rel_path,
        "title": Track.title,
        "artist": Track.artist,
        "album": Track.album,
        "format": Track.format,
        "bitrate_kbps": Track.bitrate_kbps,
        "duration_ms": Track.duration_ms,
        "scrape_status": Track.scrape_status,
        "updated_at": Track.updated_at,
    }
    col = sort_map.get(sort_by, Track.rel_path)
    order_col = col.desc() if sort_dir.lower() == "desc" else col.asc()
    return order_col, Track.id.asc()


@router.get("/list")
async def list_tracks(
    request: Request,
    search: str = Query(default=""),
    folder: str = Query(default=""),
    filter_type: str = Query(default="all"),
    status_filter: str = Query(default=""),
    sort_by: str = Query(default="rel_path"),
    sort_dir: str = Query(default="asc"),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=100, ge=1, le=500),
) -> dict:
    db = request.app.state.db
    stmt = select(Track)
    count_stmt = select(func.count(Track.id))

    conditions = _build_track_conditions(
        search=search,
        folder=folder,
        filter_type=filter_type,
        status_filter=status_filter,
    )
    for cond in conditions:
        stmt = stmt.where(cond)
        count_stmt = count_stmt.where(cond)

    order_cols = _resolve_track_order(sort_by, sort_dir)
    stmt = stmt.order_by(*order_cols).offset((page - 1) * page_size).limit(page_size)

    async with db.session_factory() as sess:
        total = int((await sess.scalar(count_stmt)) or 0)
        rows = (await sess.execute(stmt)).scalars().all()

    return {
        "items": [serialize_track(t) for t in rows],
        "total": total,
        "page": page,
        "page_size": page_size,
    }


@router.get("/ids")
async def list_track_ids(
    request: Request,
    search: str = Query(default=""),
    folder: str = Query(default=""),
    filter_type: str = Query(default="all"),
    status_filter: str = Query(default=""),
    sort_by: str = Query(default="rel_path"),
    sort_dir: str = Query(default="asc"),
) -> dict:
    db = request.app.state.db
    stmt = select(Track.id)
    conditions = _build_track_conditions(
        search=search,
        folder=folder,
        filter_type=filter_type,
        status_filter=status_filter,
    )
    for cond in conditions:
        stmt = stmt.where(cond)

    order_cols = _resolve_track_order(sort_by, sort_dir)
    stmt = stmt.order_by(*order_cols)

    async with db.session_factory() as sess:
        ids = list((await sess.execute(stmt)).scalars().all())

    return {
        "ids": ids,
        "total": len(ids),
    }


@router.post("/scan")
async def trigger_scan(payload: ScanRequest, request: Request) -> dict:
    task_manager = request.app.state.task_manager
    task_id = await task_manager.enqueue(
        "scan",
        {"force": payload.force},
        message="全量重新扫描曲库" if payload.force else "增量扫描曲库",
    )
    return {"task_id": task_id}
