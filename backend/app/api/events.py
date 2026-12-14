from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse

from app.core.auth import require_auth

router = APIRouter(tags=["events"])


@router.get("/events", dependencies=[Depends(require_auth)])
async def stream_events(request: Request) -> StreamingResponse:
    event_bus = request.app.state.event_bus
    return StreamingResponse(
        event_bus.subscribe(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
