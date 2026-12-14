from __future__ import annotations

from typing import Any, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.api.tasks import _serialize_task
from app.core.auth import require_auth
from app.engines.netease_playlist import NetEasePlaylistEngine, render_playlist_export
from app.models import Task
from app.services.settings_service import load_settings

router = APIRouter(
    prefix="/netease-playlist",
    tags=["netease-playlist"],
    dependencies=[Depends(require_auth)],
)


class NetEaseScopePreviewRequest(BaseModel):
    scope: Literal["all", "selected"] = "all"
    track_ids: Optional[list[str]] = None
    folder: str = ""


class NetEasePlaylistScanRequest(BaseModel):
    scope: Literal["all", "selected"] = "all"
    track_ids: Optional[list[str]] = None
    folder: str = ""
    quality_filter: Literal["all", "non_lossless", "below_320", "below_192"] = "all"
    min_score: float = Field(default=80.0, ge=50.0, le=98.0)
    force_refresh: bool = False


class NetEasePlaylistExportRequest(BaseModel):
    track_ids: Optional[list[str]] = None
    format: Literal[
        "numbered_space",
        "title_space_artist",
        "title_dash_artist",
        "artist_dash_title",
        "netease_links",
        "csv",
    ] = "numbered_space"
    use_netease_names: bool = True
    dedup_by_netease_id: bool = True
    exclude_paid_album: bool = True
    only_upgrade: bool = False
    min_netease_quality: Literal["any", "exhigh", "lossless", "hires"] = "any"
    chunk_size: int = Field(default=0, ge=0, le=1000)


@router.post("/preview-scope")
async def preview_scope(payload: NetEaseScopePreviewRequest, request: Request) -> dict[str, Any]:
    engine: NetEasePlaylistEngine = request.app.state.netease_playlist_engine
    settings = await load_settings(request.app.state.db)
    return await engine.preview_scope(
        settings,
        scope=payload.scope,
        track_ids=payload.track_ids,
        folder=payload.folder,
    )


@router.post("/scan")
async def start_netease_playlist_scan(
    payload: NetEasePlaylistScanRequest,
    request: Request,
) -> dict[str, Any]:
    if payload.scope == "selected" and not payload.track_ids:
        raise HTTPException(status_code=400, detail="请先在曲库工作台勾选至少一首曲目")

    engine: NetEasePlaylistEngine = request.app.state.netease_playlist_engine
    settings = await load_settings(request.app.state.db)
    preview = await engine.preview_scope(
        settings,
        scope=payload.scope,
        track_ids=payload.track_ids,
        folder=payload.folder,
    )
    target_count = int(preview["counts"].get(payload.quality_filter, 0))
    if target_count <= 0:
        raise HTTPException(status_code=400, detail="当前筛选条件下没有可扫描的曲目")

    task_manager = request.app.state.task_manager
    task_id = await task_manager.enqueue(
        "netease_playlist_scan",
        {
            "scope": payload.scope,
            "track_ids": payload.track_ids,
            "folder": payload.folder,
            "quality_filter": payload.quality_filter,
            "min_score": payload.min_score,
            "force_refresh": payload.force_refresh,
        },
        message=f"匹配网易云曲库（{target_count} 首）",
    )
    return {"task_id": task_id, "target_count": target_count}


@router.get("/report")
async def get_netease_playlist_report(request: Request) -> dict[str, Any]:
    engine: NetEasePlaylistEngine = request.app.state.netease_playlist_engine
    report = await engine.get_latest_report()

    db = request.app.state.db
    active_task = None
    async with db.session_factory() as sess:
        row = (
            await sess.execute(
                select(Task)
                .where(
                    Task.type == "netease_playlist_scan",
                    Task.status.in_(["queued", "running"]),
                )
                .order_by(Task.created_at.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        if row is not None:
            active_task = _serialize_task(row)

    return {**report, "active_task": active_task}


@router.delete("/report")
async def clear_netease_playlist_report(request: Request) -> dict[str, Any]:
    engine: NetEasePlaylistEngine = request.app.state.netease_playlist_engine
    await engine.clear_report()
    return {"ok": True}


@router.post("/export")
async def export_netease_playlist(
    payload: NetEasePlaylistExportRequest,
    request: Request,
) -> dict[str, Any]:
    engine: NetEasePlaylistEngine = request.app.state.netease_playlist_engine
    report = await engine.get_latest_report()
    return render_playlist_export(
        list(report.get("matched") or []),
        track_ids=payload.track_ids,
        fmt=payload.format,
        use_netease_names=payload.use_netease_names,
        dedup_by_netease_id=payload.dedup_by_netease_id,
        exclude_paid_album=payload.exclude_paid_album,
        only_upgrade=payload.only_upgrade,
        min_netease_quality=payload.min_netease_quality,
        chunk_size=payload.chunk_size,
    )


@router.post("/export/download")
async def download_netease_playlist(
    payload: NetEasePlaylistExportRequest,
    request: Request,
) -> Response:
    engine: NetEasePlaylistEngine = request.app.state.netease_playlist_engine
    report = await engine.get_latest_report()
    result = render_playlist_export(
        list(report.get("matched") or []),
        track_ids=payload.track_ids,
        fmt=payload.format,
        use_netease_names=payload.use_netease_names,
        dedup_by_netease_id=payload.dedup_by_netease_id,
        exclude_paid_album=payload.exclude_paid_album,
        only_upgrade=payload.only_upgrade,
        min_netease_quality=payload.min_netease_quality,
        chunk_size=payload.chunk_size,
    )
    media_type = (
        "text/csv; charset=utf-8"
        if payload.format == "csv"
        else "text/plain; charset=utf-8"
    )
    return Response(
        content=result["text"].encode("utf-8"),
        media_type=media_type,
        headers={
            "Content-Disposition": f'attachment; filename="{result["filename"]}"',
        },
    )
