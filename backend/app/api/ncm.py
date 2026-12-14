from __future__ import annotations

import asyncio
import shutil

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field

from app.core.auth import require_auth
from app.engines.ncm_engine import NcmService
from app.services.settings_service import load_settings

router = APIRouter(prefix="/ncm", tags=["ncm"], dependencies=[Depends(require_auth)])


class LibraryDecryptRequest(BaseModel):
    paths: list[str] = Field(..., min_length=1)
    auto_mp3: bool = False
    trash_source: bool = True
    organize: bool = False


@router.get("/scan")
async def scan_library_ncm(request: Request) -> dict:
    svc: NcmService = request.app.state.ncm_service
    settings = await load_settings(request.app.state.db)
    items = await asyncio.to_thread(svc.scan_library_ncm, settings)
    return {
        "items": items,
        "total": len(items),
        "ffmpeg_available": bool(shutil.which("ffmpeg")),
    }


@router.post("/decrypt")
async def start_library_ncm_decrypt(payload: LibraryDecryptRequest, request: Request) -> dict:
    task_manager = request.app.state.task_manager
    task_id = await task_manager.enqueue(
        "ncm_decrypt",
        {
            "paths": payload.paths,
            "auto_mp3": payload.auto_mp3,
            "trash_source": payload.trash_source,
            "organize": payload.organize,
        },
        message=f"批量解密曲库 .ncm 文件（{len(payload.paths)} 首）",
    )
    return {"task_id": task_id}
