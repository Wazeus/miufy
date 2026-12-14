from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy import func, select

from app.core.auth import require_auth
from app.engines.scraper.base import ScrapedCandidate
from app.engines.tag_engine import TrackMetadata
from app.engines.watcher import candidate_to_metadata
from app.models import ReviewItem, Track
from app.schemas.api import ReviewApproveRequest, ReviewBatchApproveRequest, ReviewLlmScrapeRequest
from app.services.settings_service import load_settings

router = APIRouter(prefix="/reviews", tags=["reviews"], dependencies=[Depends(require_auth)])


def _cover_provider_for(cand: ScrapedCandidate) -> str:
    if cand.provider == "llm":
        for src in cand.sources_used:
            if src and src != "llm":
                return src
        return ""
    return cand.provider


def _track_to_meta(track: Track) -> TrackMetadata:
    return TrackMetadata(
        title=track.title or "",
        artist=track.artist or "",
        album=track.album or "",
        album_artist=track.album_artist or "",
        date=track.date or "",
        year=track.year or "",
        track_number=track.track_number or "",
        track_total=track.track_total or "",
        disc_number=track.disc_number or "",
        disc_total=track.disc_total or "",
        genre=track.genre or "",
        comment=track.comment or "",
        isrc=track.isrc or "",
        musicbrainz_recording_id=track.musicbrainz_recording_id or "",
        has_cover=bool(track.has_cover),
    )


def _serialize_review(item: ReviewItem, track: Track | None = None) -> dict[str, Any]:
    try:
        candidates = json.loads(item.candidates_json or "[]")
    except json.JSONDecodeError:
        candidates = []
    return {
        "id": item.id,
        "track_id": item.track_id,
        "source_path": item.source_path,
        "reason": item.reason,
        "best_score": item.best_score,
        "candidates": candidates,
        "note": item.note,
        "status": item.status,
        "created_at": item.created_at,
        "resolved_at": item.resolved_at,
        "track": (
            {
                "id": track.id,
                "title": track.title,
                "artist": track.artist,
                "album": track.album,
                "duration_ms": track.duration_ms,
                "format": track.format,
            }
            if track is not None
            else None
        ),
    }


@router.get("")
async def list_reviews(
    request: Request,
    status: str = Query(default="open"),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=200),
) -> dict:
    db = request.app.state.db
    stmt = select(ReviewItem).order_by(ReviewItem.created_at.desc())
    count_stmt = select(func.count(ReviewItem.id))
    open_count_stmt = select(func.count(ReviewItem.id)).where(ReviewItem.status == "open")

    if status and status != "all":
        stmt = stmt.where(ReviewItem.status == status)
        count_stmt = count_stmt.where(ReviewItem.status == status)

    stmt = stmt.offset((page - 1) * page_size).limit(page_size)

    async with db.session_factory() as sess:
        total = int((await sess.scalar(count_stmt)) or 0)
        open_count = int((await sess.scalar(open_count_stmt)) or 0)
        rows = (await sess.execute(stmt)).scalars().all()
        track_ids = [r.track_id for r in rows if r.track_id]
        tracks_by_id: dict[str, Track] = {}
        if track_ids:
            t_rows = (await sess.execute(select(Track).where(Track.id.in_(track_ids)))).scalars().all()
            tracks_by_id = {t.id: t for t in t_rows}

    return {
        "items": [_serialize_review(r, tracks_by_id.get(r.track_id or "")) for r in rows],
        "total": total,
        "open_count": open_count,
        "page": page,
        "page_size": page_size,
    }


@router.post("/{review_id}/approve")
async def approve_review(review_id: str, payload: ReviewApproveRequest, request: Request) -> dict:
    db = request.app.state.db
    scraper = request.app.state.scraper
    organizer = request.app.state.organizer
    watcher = request.app.state.watcher
    settings = await load_settings(db)

    async with db.session_factory() as sess:
        item = await sess.get(ReviewItem, review_id)
        if item is None:
            raise HTTPException(status_code=404, detail="Review item not found")
        if not item.track_id:
            raise HTTPException(status_code=400, detail="Review item has no linked track")
        track_id = item.track_id

    cand = ScrapedCandidate.from_dict(payload.candidate)
    if not cand.lyrics_original and not cand.lyrics_merged:
        await scraper.enrich_lyrics(cand, [], settings)

    cover_bytes = await scraper.download_cover(
        cand.cover_url,
        settings,
        preferred_provider=_cover_provider_for(cand),
    )
    artist_img_bytes = None
    if settings.write_artist_images and (cand.artist or cand.album_artist):
        artist_img_bytes = await scraper.fetch_artist_image(
            cand.album_artist or (cand.artists[0] if cand.artists else cand.artist),
            settings,
        )

    selected = set(payload.selected_fields) if payload.selected_fields is not None else None
    try:
        org_res = await organizer.organize_track(
            track_id=track_id,
            settings=settings,
            updates=candidate_to_metadata(cand),
            cover_bytes=cover_bytes,
            artist_image_bytes=artist_img_bytes,
            mode=payload.mode,
            selected_fields=selected,
            move_file=payload.move_file,
            scrape_status="manual",
            suppress_fn=watcher.suppress_path,
        )
    except FileExistsError as exc:
        raise HTTPException(status_code=409, detail=str(exc))

    async with db.session_factory() as sess:
        item = await sess.get(ReviewItem, review_id)
        if item is not None:
            item.status = "approved"
            item.resolved_at = time.time()
            await sess.commit()

    return {"ok": True, "old_path": org_res.old_path, "new_path": org_res.new_path, "moved": org_res.moved}


@router.post("/{review_id}/skip")
async def skip_review(review_id: str, request: Request) -> dict:
    db = request.app.state.db
    async with db.session_factory() as sess:
        item = await sess.get(ReviewItem, review_id)
        if item is None:
            raise HTTPException(status_code=404, detail="Review item not found")
        item.status = "skipped"
        item.resolved_at = time.time()
        if item.track_id:
            track = await sess.get(Track, item.track_id)
            if track is not None and track.scrape_status == "review":
                track.scrape_status = "pending"
        await sess.commit()
    return {"ok": True}


@router.post("/{review_id}/llm-scrape")
async def llm_scrape_review(review_id: str, payload: ReviewLlmScrapeRequest, request: Request) -> dict:
    db = request.app.state.db
    llm_scraper = request.app.state.llm_scraper
    tag_engine = request.app.state.tag_engine
    settings = await load_settings(db)

    async with db.session_factory() as sess:
        item = await sess.get(ReviewItem, review_id)
        if item is None:
            raise HTTPException(status_code=404, detail="Review item not found")
        if not item.track_id:
            raise HTTPException(status_code=400, detail="Review item has no linked track")
        track = await sess.get(Track, item.track_id)
        if track is None:
            raise HTTPException(status_code=404, detail="Linked track not found")
        source_path = Path(track.path or item.source_path)
        rel_path = track.rel_path or source_path.name
        duration_ms = track.duration_ms
        audio_format = track.format
        current_meta = _track_to_meta(track)
        try:
            raw_cands = json.loads(item.candidates_json or "[]")
        except json.JSONDecodeError:
            raw_cands = []
        existing_cands = [ScrapedCandidate.from_dict(c) for c in raw_cands if isinstance(c, dict)]

    # Fallback to reading tags directly if track row is sparse and file exists
    if source_path.is_file() and not (current_meta.title and current_meta.artist and current_meta.album):
        try:
            read_res = await asyncio.to_thread(tag_engine.read, source_path, False)
            current_meta = read_res.metadata
            duration_ms = duration_ms or read_res.tech.duration_ms
            audio_format = audio_format or read_res.tech.format
        except Exception:
            pass

    try:
        res = await llm_scraper.scrape_metadata(
            file_path=source_path,
            rel_path=rel_path,
            current_meta=current_meta,
            duration_ms=duration_ms,
            audio_format=audio_format,
            existing_candidates=existing_cands,
            settings=settings,
            user_hint=payload.user_hint,
            enrich_online=payload.enrich_online,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc))

    # Persist AI candidate at front of list WITHOUT modifying audio file or approving review
    kept = [c.to_dict() for c in existing_cands if c.provider != "llm"]
    updated_cands = [res.candidate.to_dict(), *kept[:7]]

    async with db.session_factory() as sess:
        item = await sess.get(ReviewItem, review_id)
        if item is not None:
            item.candidates_json = json.dumps(updated_cands, ensure_ascii=False)
            item.best_score = max(float(item.best_score or 0.0), float(res.candidate.score))
            summary = f"AI 建议（{res.model}，{res.candidate.score:.1f} 分）"
            if res.reasoning:
                summary += f"：{res.reasoning}"
            item.note = summary
            await sess.commit()

    return {
        "review_id": review_id,
        "candidate": res.candidate.to_dict(),
        "reasoning": res.reasoning,
        "model": res.model,
        "elapsed_ms": res.elapsed_ms,
        "enriched_online": res.enriched_online,
        "tool_trace": res.tool_trace,
        "current_meta": current_meta.to_snapshot_dict(),
    }


@router.post("/batch-approve")
async def batch_approve_reviews(payload: ReviewBatchApproveRequest, request: Request) -> dict:
    db = request.app.state.db
    scraper = request.app.state.scraper
    organizer = request.app.state.organizer
    watcher = request.app.state.watcher
    settings = await load_settings(db)

    approved = 0
    errors: list[dict[str, str]] = []

    for rid in payload.review_ids:
        try:
            async with db.session_factory() as sess:
                item = await sess.get(ReviewItem, rid)
                if item is None or item.status != "open" or not item.track_id:
                    continue
                cands = json.loads(item.candidates_json or "[]")
                if not cands:
                    errors.append({"review_id": rid, "error": "No candidate available"})
                    continue
                best = ScrapedCandidate.from_dict(cands[0])
                track_id = item.track_id

            if not best.lyrics_original and not best.lyrics_merged:
                await scraper.enrich_lyrics(best, [], settings)
            cover_bytes = await scraper.download_cover(
                best.cover_url,
                settings,
                preferred_provider=_cover_provider_for(best),
            )
            await organizer.organize_track(
                track_id=track_id,
                settings=settings,
                updates=candidate_to_metadata(best),
                cover_bytes=cover_bytes,
                mode=payload.mode,
                move_file=payload.move_file,
                scrape_status="manual",
                suppress_fn=watcher.suppress_path,
            )
            async with db.session_factory() as sess:
                item = await sess.get(ReviewItem, rid)
                if item is not None:
                    item.status = "approved"
                    item.resolved_at = time.time()
                    await sess.commit()
            approved += 1
        except Exception as exc:
            errors.append({"review_id": rid, "error": str(exc)})

    return {"approved": approved, "errors": errors}
