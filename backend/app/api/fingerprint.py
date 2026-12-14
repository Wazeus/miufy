from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from app.core.auth import require_auth
from app.services.settings_service import load_settings

router = APIRouter(prefix="/fingerprint", tags=["fingerprint"], dependencies=[Depends(require_auth)])


class FingerprintIdentifyRequest(BaseModel):
    track_id: str
    enrich_cn: bool = True


class FingerprintBatchRequest(BaseModel):
    track_ids: list[str] = Field(..., min_length=1)
    enrich_cn: bool = True
    auto_apply: bool = False


@router.get("/status")
async def fingerprint_status(request: Request) -> dict:
    fp_engine = request.app.state.fingerprint_engine
    settings = await load_settings(request.app.state.db)
    return {
        "fpcalc_available": fp_engine.is_available(),
        "has_api_key": bool((settings.acoustid_api_key or "").strip()),
    }


@router.post("/identify")
async def identify_single(payload: FingerprintIdentifyRequest, request: Request) -> dict:
    fp_engine = request.app.state.fingerprint_engine
    settings = await load_settings(request.app.state.db)
    try:
        return await fp_engine.identify_track(payload.track_id, settings, enrich_cn=payload.enrich_cn)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc))


@router.post("/batch")
async def identify_batch(payload: FingerprintBatchRequest, request: Request) -> dict:
    task_manager = request.app.state.task_manager
    task_id = await task_manager.enqueue(
        "fingerprint",
        {
            "track_ids": payload.track_ids,
            "enrich_cn": payload.enrich_cn,
            "auto_apply": payload.auto_apply,
        },
        message=f"音频指纹识别 {len(payload.track_ids)} 首曲目",
    )
    return {"task_id": task_id}
