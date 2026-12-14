from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from app.core.auth import require_auth

router = APIRouter(prefix="/history", tags=["history"], dependencies=[Depends(require_auth)])


@router.get("/tracks")
async def list_history_tracks(
    request: Request,
    search: str = Query(default=""),
    op_type: str = Query(default=""),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=30, ge=1, le=200),
) -> dict:
    history = request.app.state.history_service
    return await history.list_track_groups(
        search=search,
        op_type=op_type,
        page=page,
        page_size=page_size,
    )


@router.get("/batches")
async def list_history_batches(
    request: Request,
    search: str = Query(default=""),
    status: str = Query(default=""),
    task_type: str = Query(default=""),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=30, ge=1, le=200),
) -> dict:
    history = request.app.state.history_service
    return await history.list_batches(
        search=search,
        status=status,
        task_type=task_type,
        page=page,
        page_size=page_size,
    )


@router.get("")
async def list_history(
    request: Request,
    op_type: str = Query(default=""),
    reverted: Optional[bool] = Query(default=None),
    track_id: str = Query(default=""),
    path: str = Query(default=""),
    batch_task_id: str = Query(default=""),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=200),
) -> dict:
    history = request.app.state.history_service
    return await history.list_logs(
        page=page,
        page_size=page_size,
        op_type=op_type,
        reverted=reverted,
        track_id=track_id,
        path=path,
        batch_task_id=batch_task_id,
    )


@router.post("/{log_id}/rollback")
async def rollback_single(log_id: str, request: Request) -> dict:
    history = request.app.state.history_service
    watcher = request.app.state.watcher
    try:
        res = await history.rollback_log(log_id, suppress_fn=watcher.suppress_path)
        await request.app.state.event_bus.publish("library_updated", res)
        return res
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except FileExistsError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/batch/{batch_task_id}/rollback")
async def rollback_batch(batch_task_id: str, request: Request) -> dict:
    history = request.app.state.history_service
    watcher = request.app.state.watcher
    res = await history.rollback_batch(batch_task_id, suppress_fn=watcher.suppress_path)
    await request.app.state.event_bus.publish("library_updated", res)
    return res
