from __future__ import annotations

from typing import Literal, Optional

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.api.tasks import _serialize_task
from app.core.auth import require_auth
from app.engines.cover_optimizer import (
    DEFAULT_MAX_SIDE,
    DEFAULT_MAX_SIZE_KB,
    DEFAULT_QUALITY,
)
from app.models import Task

router = APIRouter(prefix="/covers", tags=["covers"], dependencies=[Depends(require_auth)])


class CoverScanRequest(BaseModel):
    scope: Literal["all", "selected"] = "all"
    track_ids: Optional[list[str]] = None
    max_side: int = Field(default=DEFAULT_MAX_SIDE, ge=300, le=4096)
    max_size_kb: int = Field(default=DEFAULT_MAX_SIZE_KB, ge=50, le=10240)
    quality: int = Field(default=DEFAULT_QUALITY, ge=60, le=95)
    convert_non_jpeg: bool = True


class CoverOptimizeRequest(BaseModel):
    track_ids: list[str] = Field(..., min_length=1)
    max_side: int = Field(default=DEFAULT_MAX_SIDE, ge=300, le=4096)
    max_size_kb: int = Field(default=DEFAULT_MAX_SIZE_KB, ge=50, le=10240)
    quality: int = Field(default=DEFAULT_QUALITY, ge=60, le=95)
    convert_non_jpeg: bool = True
    sync_sidecar: bool = True


@router.post("/scan")
async def start_cover_scan(payload: CoverScanRequest, request: Request) -> dict:
    task_manager = request.app.state.task_manager
    task_id = await task_manager.enqueue(
        "cover_scan",
        {
            "scope": payload.scope,
            "track_ids": payload.track_ids,
            "max_side": payload.max_side,
            "max_size_kb": payload.max_size_kb,
            "quality": payload.quality,
            "convert_non_jpeg": payload.convert_non_jpeg,
        },
        message=f"扫描内嵌封面（≤{payload.max_side}px / ≤{payload.max_size_kb}KB）",
    )
    return {"task_id": task_id}


@router.get("/report")
async def get_cover_report(request: Request) -> dict:
    optimizer = request.app.state.cover_optimizer
    report = await optimizer.get_latest_report()

    db = request.app.state.db
    active_task = None
    async with db.session_factory() as sess:
        row = (
            await sess.execute(
                select(Task)
                .where(
                    Task.type.in_(["cover_scan", "cover_optimize"]),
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
async def delete_cover_report(request: Request) -> dict:
    optimizer = request.app.state.cover_optimizer
    await optimizer.clear_report()
    return {"ok": True}


@router.post("/optimize")
async def start_cover_optimize(payload: CoverOptimizeRequest, request: Request) -> dict:
    task_manager = request.app.state.task_manager
    task_id = await task_manager.enqueue(
        "cover_optimize",
        {
            "track_ids": payload.track_ids,
            "max_side": payload.max_side,
            "max_size_kb": payload.max_size_kb,
            "quality": payload.quality,
            "convert_non_jpeg": payload.convert_non_jpeg,
            "sync_sidecar": payload.sync_sidecar,
        },
        message=f"批量压缩内嵌封面（{len(payload.track_ids)} 首）",
    )
    return {
        "ok": True,
        "task_id": task_id,
        "total": len(payload.track_ids),
    }
