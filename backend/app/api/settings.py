from __future__ import annotations

from fastapi import APIRouter, Depends, Request

from app.core.auth import require_auth
from app.schemas.api import LlmTestRequest
from app.services.settings_service import MASK_PLACEHOLDER, RuntimeSettings, load_settings, save_settings

router = APIRouter(prefix="/settings", tags=["settings"], dependencies=[Depends(require_auth)])


@router.get("")
async def get_settings(request: Request) -> dict:
    db = request.app.state.db
    watcher = request.app.state.watcher
    cfg = await load_settings(db)
    data = cfg.masked()
    data["watcher_status"] = {
        "running": watcher.is_running,
        "roots": watcher.watch_roots,
    }
    return data


@router.put("")
async def update_settings(payload: RuntimeSettings, request: Request) -> dict:
    db = request.app.state.db
    watcher = request.app.state.watcher
    saved = await save_settings(db, payload)
    await watcher.restart(settings=saved)
    data = saved.masked()
    data["watcher_status"] = {
        "running": watcher.is_running,
        "roots": watcher.watch_roots,
    }
    return data


@router.post("/sources/{source_name}/test")
async def test_source_connectivity(source_name: str, request: Request) -> dict:
    db = request.app.state.db
    scraper = request.app.state.scraper
    cfg = await load_settings(db)
    ok, detail = await scraper.test_source(source_name, cfg)
    return {"source": source_name, "ok": ok, "detail": detail}


@router.post("/llm/test")
async def test_llm_connectivity(payload: LlmTestRequest, request: Request) -> dict:
    db = request.app.state.db
    llm_scraper = request.app.state.llm_scraper
    cfg = await load_settings(db)

    base_url = (payload.base_url or cfg.llm_base_url).strip()
    raw_key = (payload.api_key or "").strip()
    api_key = cfg.llm_api_key if (not raw_key or raw_key == MASK_PLACEHOLDER) else raw_key
    model = (payload.model or cfg.llm_model).strip()
    proxy = (payload.proxy or cfg.llm_proxy or cfg.global_proxy).strip()
    timeout_sec = float(payload.timeout_sec or cfg.llm_timeout_sec)

    ok, detail, latency_ms = await llm_scraper.test_connection(
        base_url=base_url,
        api_key=api_key,
        model=model,
        proxy=proxy,
        timeout_sec=timeout_sec,
    )
    return {"ok": ok, "detail": detail, "model": model, "latency_ms": latency_ms}


@router.post("/watcher/restart")
async def restart_watcher(request: Request) -> dict:
    db = request.app.state.db
    watcher = request.app.state.watcher
    cfg = await load_settings(db)
    await watcher.restart(settings=cfg)
    return {"ok": True, "running": watcher.is_running, "roots": watcher.watch_roots}
