from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from app.core.auth import require_auth

router = APIRouter(prefix="/trash", tags=["trash"], dependencies=[Depends(require_auth)])


@router.get("")
async def list_trash(
    request: Request,
    status: str = Query(default="trashed"),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=200),
) -> dict:
    trash = request.app.state.trash_service
    return await trash.list_trash(status=status, page=page, page_size=page_size)


@router.post("/{trash_id}/restore")
async def restore_trash(trash_id: str, request: Request) -> dict:
    trash = request.app.state.trash_service
    watcher = request.app.state.watcher
    try:
        res = await trash.restore_item(trash_id, suppress_fn=watcher.suppress_path)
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


@router.delete("/{trash_id}")
async def purge_trash_item(trash_id: str, request: Request) -> dict:
    trash = request.app.state.trash_service
    try:
        return await trash.purge_item(trash_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@router.post("/empty")
async def empty_trash(request: Request) -> dict:
    trash = request.app.state.trash_service
    return await trash.empty_trash()
