from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.api.tasks import _serialize_task
from app.core.auth import require_auth
from app.models import Task

router = APIRouter(prefix="/dedup", tags=["dedup"], dependencies=[Depends(require_auth)])


DedupMode = Literal["hash", "metadata", "fingerprint", "variants"]

_MODE_LABELS: dict[str, str] = {
    "hash": "哈希",
    "metadata": "元数据+时长",
    "fingerprint": "声纹",
    "variants": "同歌手多版本",
}


class DedupScanRequest(BaseModel):
    modes: list[DedupMode] = Field(default_factory=lambda: ["hash", "metadata"])
    extract_missing_fp: bool = False


class DedupQuarantineRequest(BaseModel):
    track_ids: list[str] = Field(..., min_length=1)
    inherit_metadata: bool = True
    inherit_mode: Literal["fill_missing", "prefer_discarded"] = "fill_missing"


@router.post("/scan")
async def start_dedup_scan(payload: DedupScanRequest, request: Request) -> dict:
    task_manager = request.app.state.task_manager
    mode_text = ", ".join(_MODE_LABELS.get(m, m) for m in payload.modes)
    task_id = await task_manager.enqueue(
        "dedup",
        {
            "modes": payload.modes,
            "extract_missing_fp": payload.extract_missing_fp,
        },
        message=f"曲库去重扫描 ({mode_text})",
    )
    return {"task_id": task_id}


@router.get("/groups")
async def get_dedup_groups(request: Request) -> dict:
    dedup = request.app.state.dedup_engine
    report = await dedup.get_latest_report()

    db = request.app.state.db
    active_task = None
    async with db.session_factory() as sess:
        row = (
            await sess.execute(
                select(Task)
                .where(
                    Task.type.in_(["dedup", "dedup_quarantine"]),
                    Task.status.in_(["queued", "running"]),
                )
                .order_by(Task.created_at.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        if row is not None:
            active_task = _serialize_task(row)

    return {**report, "active_task": active_task}


@router.post("/quarantine")
async def quarantine_duplicates(payload: DedupQuarantineRequest, request: Request) -> dict:
    task_manager = request.app.state.task_manager
    task_id = await task_manager.enqueue(
        "dedup_quarantine",
        {
            "track_ids": payload.track_ids,
            "inherit_metadata": payload.inherit_metadata,
            "inherit_mode": payload.inherit_mode,
        },
        message=f"隔离重复文件（{len(payload.track_ids)} 首）",
    )
    return {
        "ok": True,
        "task_id": task_id,
        "total": len(payload.track_ids),
    }
