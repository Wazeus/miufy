from __future__ import annotations

import asyncio

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field

from app.core.auth import require_auth
from app.services.settings_service import load_settings

router = APIRouter(prefix="/ffmpeg", tags=["ffmpeg"], dependencies=[Depends(require_auth)])


class CueSplitRequest(BaseModel):
    cue_path: str
    target_format: str = "flac"
    trash_source: bool = True
    encoding_override: str = ""


class TranscodeRequest(BaseModel):
    track_ids: list[str] = Field(..., min_length=1)
    target_format: str = "flac"
    trash_source: bool = True


@router.get("/profiles")
async def get_transcode_profiles(request: Request) -> dict:
    tools = request.app.state.ffmpeg_tools
    return {"items": tools.list_profiles()}


@router.get("/cues")
async def scan_cues(request: Request) -> dict:
    tools = request.app.state.ffmpeg_tools
    settings = await load_settings(request.app.state.db)
    items = await asyncio.to_thread(tools.scan_cue_sheets, settings)
    return {"items": items, "total": len(items)}


@router.post("/cue-split")
async def start_cue_split(payload: CueSplitRequest, request: Request) -> dict:
    task_manager = request.app.state.task_manager
    task_id = await task_manager.enqueue(
        "cue_split",
        {
            "cue_path": payload.cue_path,
            "target_format": payload.target_format,
            "trash_source": payload.trash_source,
            "encoding_override": payload.encoding_override,
        },
        message=f"CUE 无损分轨：{payload.cue_path}",
    )
    return {"task_id": task_id}


@router.post("/transcode")
async def start_transcode(payload: TranscodeRequest, request: Request) -> dict:
    task_manager = request.app.state.task_manager
    task_id = await task_manager.enqueue(
        "transcode",
        {
            "track_ids": payload.track_ids,
            "target_format": payload.target_format,
            "trash_source": payload.trash_source,
        },
        message=f"批量转码 {len(payload.track_ids)} 首 -> {payload.target_format}",
    )
    return {"task_id": task_id}
