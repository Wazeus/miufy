from __future__ import annotations

import shutil
from fastapi import APIRouter, Request
from sqlalchemy import text

router = APIRouter(tags=["health"])


@router.get("/health")
async def health_check(request: Request) -> dict:
    db = request.app.state.db
    task_manager = request.app.state.task_manager
    watcher = request.app.state.watcher

    db_ok = False
    try:
        async with db.session_factory() as sess:
            await sess.execute(text("SELECT 1"))
            db_ok = True
    except Exception:
        db_ok = False

    return {
        "status": "healthy" if db_ok else "degraded",
        "version": "0.1.0",
        "db_ok": db_ok,
        "queue_running": task_manager.is_running,
        "queue_pending": task_manager.pending_count,
        "watcher_running": watcher.is_running,
        "ffmpeg_available": shutil.which("ffmpeg") is not None,
        "fpcalc_available": shutil.which("fpcalc") is not None,
    }
