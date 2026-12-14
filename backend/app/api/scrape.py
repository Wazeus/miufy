from __future__ import annotations

import asyncio
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request

from app.core.auth import require_auth
from app.engines.scraper.base import ScrapedCandidate, SearchQuery
from app.engines.tag_engine import TrackMetadata, parse_filename_clues
from app.engines.watcher import candidate_to_metadata
from app.models import Track
from app.schemas.api import ScrapeApplyRequest, ScrapeBatchRequest, ScrapeLlmRequest, ScrapeSearchRequest
from app.services.settings_service import load_settings

router = APIRouter(prefix="/scrape", tags=["scrape"], dependencies=[Depends(require_auth)])


def _cover_provider_for(cand: ScrapedCandidate) -> str:
    if cand.provider == "llm":
        for src in cand.sources_used:
            if src and src != "llm":
                return src
        return ""
    return cand.provider


@router.post("/search")
async def scrape_search(payload: ScrapeSearchRequest, request: Request) -> dict:
    db = request.app.state.db
    scraper = request.app.state.scraper
    settings = await load_settings(db)

    title = payload.title.strip()
    artist = payload.artist.strip()
    album = payload.album.strip()
    duration_ms = payload.duration_ms
    isrc = ""
    mbid = ""

    if payload.track_id:
        async with db.session_factory() as sess:
            track = await sess.get(Track, payload.track_id)
            if track is None:
                raise HTTPException(status_code=404, detail="Track not found")
            clues = parse_filename_clues(Path(track.path))
            title = title or track.title or clues.title
            artist = artist or track.artist or clues.artist
            album = album or track.album or clues.album
            duration_ms = duration_ms or track.duration_ms
            isrc = track.isrc
            mbid = track.musicbrainz_recording_id

    query = SearchQuery(
        title=title,
        artist=artist,
        album=album,
        duration_ms=duration_ms,
        isrc=isrc,
        musicbrainz_recording_id=mbid,
    )
    res = await scraper.search(
        query,
        settings,
        providers_override=payload.providers,
        force_refresh=payload.force_refresh,
        fetch_lyrics=True,
    )
    return {
        "query": {"title": title, "artist": artist, "album": album, "duration_ms": duration_ms},
        "best": res.best.to_dict() if res.best else None,
        "best_score": res.best_score,
        "ambiguous": res.ambiguous,
        "candidates": [c.to_dict() for c in res.candidates],
        "errors": res.errors,
    }


@router.post("/llm")
async def scrape_llm(payload: ScrapeLlmRequest, request: Request) -> dict:
    db = request.app.state.db
    llm_scraper = request.app.state.llm_scraper
    tag_engine = request.app.state.tag_engine
    settings = await load_settings(db)

    async with db.session_factory() as sess:
        track = await sess.get(Track, payload.track_id)
        if track is None:
            raise HTTPException(status_code=404, detail="Track not found")
        source_path = Path(track.path)
        rel_path = track.rel_path or source_path.name
        duration_ms = track.duration_ms
        audio_format = track.format
        current_meta = TrackMetadata(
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

    if source_path.is_file() and not (current_meta.title and current_meta.artist and current_meta.album):
        try:
            read_res = await asyncio.to_thread(tag_engine.read, source_path, False)
            current_meta = read_res.metadata
            duration_ms = duration_ms or read_res.tech.duration_ms
            audio_format = audio_format or read_res.tech.format
        except Exception:
            pass

    existing_cands = [
        ScrapedCandidate.from_dict(c) for c in payload.existing_candidates if isinstance(c, dict)
    ]

    # Incorporate user-edited search box hints into prompt if provided
    hint_parts = []
    if payload.user_hint.strip():
        hint_parts.append(payload.user_hint.strip())
    if payload.title.strip() and payload.title.strip() != current_meta.title:
        hint_parts.append(f"搜索标题线索: {payload.title.strip()}")
    if payload.artist.strip() and payload.artist.strip() != current_meta.artist:
        hint_parts.append(f"搜索歌手线索: {payload.artist.strip()}")
    if payload.album.strip() and payload.album.strip() != current_meta.album:
        hint_parts.append(f"搜索专辑线索: {payload.album.strip()}")

    try:
        res = await llm_scraper.scrape_metadata(
            file_path=source_path,
            rel_path=rel_path,
            current_meta=current_meta,
            duration_ms=duration_ms,
            audio_format=audio_format,
            existing_candidates=existing_cands,
            settings=settings,
            user_hint="; ".join(hint_parts),
            enrich_online=payload.enrich_online,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc))

    return {
        "track_id": payload.track_id,
        "candidate": res.candidate.to_dict(),
        "reasoning": res.reasoning,
        "model": res.model,
        "elapsed_ms": res.elapsed_ms,
        "enriched_online": res.enriched_online,
        "tool_trace": res.tool_trace,
        "current_meta": current_meta.to_snapshot_dict(),
    }


@router.post("/apply")
async def scrape_apply(payload: ScrapeApplyRequest, request: Request) -> dict:
    db = request.app.state.db
    scraper = request.app.state.scraper
    organizer = request.app.state.organizer
    watcher = request.app.state.watcher
    settings = await load_settings(db)

    cand = ScrapedCandidate.from_dict(payload.candidate)
    if not cand.lyrics_original and not cand.lyrics_merged:
        await scraper.enrich_lyrics(cand, [], settings)

    cover_bytes = None
    if cand.cover_url and (
        payload.selected_fields is None or "cover" in payload.selected_fields or payload.mode != "overwrite_selected"
    ):
        cover_bytes = await scraper.download_cover(
            cand.cover_url,
            settings,
            preferred_provider=_cover_provider_for(cand),
        )

    artist_img_bytes = None
    if settings.write_artist_images and payload.organize_after and (cand.artist or cand.album_artist):
        artist_img_bytes = await scraper.fetch_artist_image(
            cand.album_artist or (cand.artists[0] if cand.artists else cand.artist),
            settings,
        )

    selected = set(payload.selected_fields) if payload.selected_fields is not None else None
    try:
        org_res = await organizer.organize_track(
            track_id=payload.track_id,
            settings=settings,
            updates=candidate_to_metadata(cand),
            cover_bytes=cover_bytes,
            artist_image_bytes=artist_img_bytes,
            mode=payload.mode,
            selected_fields=selected,
            move_file=payload.organize_after,
            scrape_status="manual",
            suppress_fn=watcher.suppress_path,
        )
        return {
            "ok": True,
            "old_path": org_res.old_path,
            "new_path": org_res.new_path,
            "moved": org_res.moved,
            "applied_fields": org_res.applied_fields,
            "sidecars_written": org_res.sidecars_written,
            "operation_log_id": org_res.operation_log_id,
        }
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except FileExistsError as exc:
        raise HTTPException(status_code=409, detail=str(exc))


@router.post("/batch")
async def scrape_batch(payload: ScrapeBatchRequest, request: Request) -> dict:
    task_manager = request.app.state.task_manager
    task_id = await task_manager.enqueue(
        "scrape_batch",
        {
            "track_ids": payload.track_ids,
            "mode": payload.mode,
            "organize_after": payload.organize_after,
        },
        message=f"批量刮削 {len(payload.track_ids)} 首曲目",
    )
    return {"task_id": task_id}
