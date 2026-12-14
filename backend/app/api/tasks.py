from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy import func, select

from app.core.auth import require_auth
from app.models import OperationLog, Task

router = APIRouter(prefix="/tasks", tags=["tasks"], dependencies=[Depends(require_auth)])


def _serialize_task(t: Task, edit_log_count: int = 0) -> dict[str, Any]:
    try:
        summary = json.loads(t.result_summary_json or "{}")
    except json.JSONDecodeError:
        summary = {}
    return {
        "id": t.id,
        "type": t.type,
        "status": t.status,
        "progress_current": t.progress_current,
        "progress_total": t.progress_total,
        "message": t.message,
        "result_summary": summary,
        "error_message": t.error_message,
        "edit_log_count": edit_log_count,
        "created_at": t.created_at,
        "started_at": t.started_at,
        "finished_at": t.finished_at,
    }


@router.get("")
async def list_tasks(
    request: Request,
    limit: int = Query(default=50, ge=1, le=200),
) -> dict:
    db = request.app.state.db
    async with db.session_factory() as sess:
        rows = (await sess.execute(select(Task).order_by(Task.created_at.desc()).limit(limit))).scalars().all()
        task_ids = [t.id for t in rows]
        count_map: dict[str, int] = {}
        if task_ids:
            counts = (
                await sess.execute(
                    select(OperationLog.batch_task_id, func.count(OperationLog.id))
                    .where(
                        OperationLog.batch_task_id.in_(task_ids),
                        OperationLog.op_type != "rollback",
                    )
                    .group_by(OperationLog.batch_task_id)
                )
            ).all()
            count_map = {str(bid): int(cnt) for bid, cnt in counts if bid}
    return {"items": [_serialize_task(t, count_map.get(t.id, 0)) for t in rows]}


@router.get("/{task_id}")
async def get_task(task_id: str, request: Request) -> dict:
    db = request.app.state.db
    async with db.session_factory() as sess:
        task = await sess.get(Task, task_id)
        if task is None:
            raise HTTPException(status_code=404, detail="Task not found")
        edit_log_count = int(
            (
                await sess.scalar(
                    select(func.count(OperationLog.id)).where(
                        OperationLog.batch_task_id == task.id,
                        OperationLog.op_type != "rollback",
                    )
                )
            )
            or 0
        )
        return _serialize_task(task, edit_log_count)


@router.post("/{task_id}/cancel")
async def cancel_task(task_id: str, request: Request) -> dict:
    task_manager = request.app.state.task_manager
    ok = await task_manager.cancel(task_id)
    if not ok:
        raise HTTPException(status_code=400, detail="Task cannot be cancelled")
    return {"ok": True}
