from __future__ import annotations

import asyncio
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from app.core.auth import require_auth
from app.core.path_guard import PathSecurityError
from app.engines.cleaner import CLEAN_PRESETS, DEFAULT_CLEAN_FIELDS, OPENCC_MODES
from app.services.settings_service import load_settings

router = APIRouter(prefix="/clean", tags=["clean"], dependencies=[Depends(require_auth)])


class OpenCCRequest(BaseModel):
    track_ids: Optional[list[str]] = None
    mode: str = "t2s"
    fields: list[str] = Field(default_factory=lambda: list(DEFAULT_CLEAN_FIELDS))
    skip_japanese: bool = True


class RegexCleanRequest(BaseModel):
    track_ids: Optional[list[str]] = None
    preset_ids: list[str] = Field(default_factory=list)
    custom_pattern: str = ""
    custom_replacement: str = ""
    fields: list[str] = Field(default_factory=lambda: list(DEFAULT_CLEAN_FIELDS))


class CaseMergeRequest(BaseModel):
    parent_dir: str
    source_names: list[str] = Field(..., min_length=1)
    target_name: str


@router.get("/presets")
async def get_clean_presets() -> dict:
    return {
        "opencc_modes": [{"id": k, "name": v} for k, v in OPENCC_MODES.items()],
        "regex_presets": [
            {"id": p["id"], "name": p["name"], "description": p["description"]}
            for p in CLEAN_PRESETS
        ],
    }


@router.post("/opencc/preview")
async def opencc_preview(payload: OpenCCRequest, request: Request) -> dict:
    cleaner = request.app.state.cleaner
    try:
        items = await cleaner.preview_opencc(
            payload.track_ids,
            mode=payload.mode,
            fields=payload.fields,
            skip_japanese=payload.skip_japanese,
        )
        return {"items": items, "total_affected": len(items)}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/opencc/execute")
async def opencc_execute(payload: OpenCCRequest, request: Request) -> dict:
    task_manager = request.app.state.task_manager
    task_id = await task_manager.enqueue(
        "clean_opencc",
        {
            "track_ids": payload.track_ids,
            "mode": payload.mode,
            "fields": payload.fields,
            "skip_japanese": payload.skip_japanese,
        },
        message=f"繁简转换 ({payload.mode})",
    )
    return {"task_id": task_id}


@router.post("/regex/preview")
async def regex_preview(payload: RegexCleanRequest, request: Request) -> dict:
    cleaner = request.app.state.cleaner
    try:
        items = await cleaner.preview_regex(
            payload.track_ids,
            preset_ids=payload.preset_ids,
            custom_pattern=payload.custom_pattern,
            custom_replacement=payload.custom_replacement,
            fields=payload.fields,
        )
        return {"items": items, "total_affected": len(items)}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/regex/execute")
async def regex_execute(payload: RegexCleanRequest, request: Request) -> dict:
    task_manager = request.app.state.task_manager
    task_id = await task_manager.enqueue(
        "clean_regex",
        {
            "track_ids": payload.track_ids,
            "preset_ids": payload.preset_ids,
            "custom_pattern": payload.custom_pattern,
            "custom_replacement": payload.custom_replacement,
            "fields": payload.fields,
        },
        message="正则脏标签清洗",
    )
    return {"task_id": task_id}


@router.get("/case-conflicts")
async def list_case_conflicts(request: Request) -> dict:
    cleaner = request.app.state.cleaner
    settings = await load_settings(request.app.state.db)
    conflicts = await asyncio.to_thread(cleaner.detect_case_conflicts, settings)
    return {"items": conflicts, "total": len(conflicts)}


@router.post("/case-merge")
async def merge_case_conflict(payload: CaseMergeRequest, request: Request) -> dict:
    cleaner = request.app.state.cleaner
    watcher = request.app.state.watcher
    try:
        res = await cleaner.merge_case_conflict(
            parent_dir=payload.parent_dir,
            source_names=payload.source_names,
            target_name=payload.target_name,
            suppress_fn=watcher.suppress_path,
        )
        await request.app.state.event_bus.publish("library_updated", res)
        return res
    except PathSecurityError as exc:
        raise HTTPException(status_code=403, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))
