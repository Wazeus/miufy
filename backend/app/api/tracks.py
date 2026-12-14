from __future__ import annotations

import asyncio
import json
import mimetypes
import shutil
import time
import uuid
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, Response, UploadFile
from fastapi.responses import StreamingResponse

from app.api.files import serialize_track
from app.core.auth import require_auth
from app.engines.tag_engine import CORE_META_FIELDS, TrackMetadata, normalize_cover_bytes
from app.models import OperationLog, Track
from app.schemas.api import BatchEditRequest, TrackUpdateRequest
from app.services.settings_service import load_settings

router = APIRouter(prefix="/tracks", tags=["tracks"], dependencies=[Depends(require_auth)])


@router.get("/{track_id}")
async def get_track_detail(track_id: str, request: Request) -> dict:
    db = request.app.state.db
    tag_engine = request.app.state.tag_engine
    async with db.session_factory() as sess:
        track = await sess.get(Track, track_id)
        if track is None:
            raise HTTPException(status_code=404, detail="Track not found")
        data = serialize_track(track)

    path = Path(track.path)
    lyrics = ""
    if path.is_file():
        try:
            read_res = tag_engine.read(path, include_cover=False)
            lyrics = read_res.metadata.lyrics
            if not lyrics and path.with_suffix(".lrc").is_file():
                lyrics = path.with_suffix(".lrc").read_text(encoding="utf-8", errors="ignore")
        except Exception:
            pass
    data["lyrics"] = lyrics
    return data


@router.patch("/{track_id}")
async def update_track(track_id: str, payload: TrackUpdateRequest, request: Request) -> dict:
    db = request.app.state.db
    tag_engine = request.app.state.tag_engine
    organizer = request.app.state.organizer
    watcher = request.app.state.watcher

    async with db.session_factory() as sess:
        track = await sess.get(Track, track_id)
        if track is None:
            raise HTTPException(status_code=404, detail="Track not found")
        path = Path(track.path)

    if not path.is_file():
        raise HTTPException(status_code=404, detail="Audio file not found on disk")

    raw_updates = payload.model_dump(exclude_none=True, exclude={"write_sidecar_lrc"})
    selected = {k for k in raw_updates.keys() if k in CORE_META_FIELDS}
    meta = TrackMetadata.from_dict(raw_updates)

    watcher.suppress_path(path)
    write_res = tag_engine.write(
        path,
        meta,
        mode="overwrite_selected",
        selected_fields=selected,
        update_cover=False,
    )

    settings = await load_settings(db)
    if payload.write_sidecar_lrc and "lyrics" in raw_updates and settings.write_sidecar_lrc:
        latest_meta = TrackMetadata.from_dict(write_res.after_meta)
        organizer.write_sidecars(
            path,
            latest_meta,
            cover_bytes=None,
            settings=settings,
            overwrite_existing=True,
            suppress_fn=watcher.suppress_path,
        )

    op_id: Optional[str] = None
    if write_res.applied_fields:
        op = OperationLog(
            track_id=track_id,
            op_type="tag_write",
            old_path=str(path),
            new_path=str(path),
            before_meta_json=json.dumps(write_res.before_meta, ensure_ascii=False),
            after_meta_json=json.dumps(write_res.after_meta, ensure_ascii=False),
            before_cover_hash=write_res.before_cover_hash,
            after_cover_hash=write_res.after_cover_hash,
            created_at=time.time(),
        )
        async with db.session_factory() as sess:
            sess.add(op)
            await sess.commit()
            await sess.refresh(op)
            op_id = op.id

    stat = path.stat()
    after = write_res.after_meta
    async with db.session_factory() as sess:
        t = await sess.get(Track, track_id)
        if t is not None:
            for fld in ("title", "artist", "album", "album_artist", "date", "year", "track_number", "track_total", "disc_number", "disc_total", "genre", "comment", "isrc", "musicbrainz_recording_id"):
                setattr(t, fld, str(after.get(fld, "") or ""))
            t.has_embedded_lyrics = bool((after.get("lyrics") or "").strip())
            t.has_sidecar_lrc = path.with_suffix(".lrc").is_file()
            t.file_size = stat.st_size
            t.mtime_ns = stat.st_mtime_ns
            t.scrape_status = "manual"
            if op_id:
                t.last_op_id = op_id
            t.updated_at = time.time()
            await sess.commit()
            await sess.refresh(t)
            result = serialize_track(t)
            result["lyrics"] = after.get("lyrics", "")
            return result

    return {"ok": True, "applied_fields": write_res.applied_fields}


@router.post("/batch-edit")
async def batch_edit_tracks(payload: BatchEditRequest, request: Request) -> dict:
    db = request.app.state.db
    tag_engine = request.app.state.tag_engine
    watcher = request.app.state.watcher

    selected = {k for k in payload.fields.keys() if k in CORE_META_FIELDS}
    meta = TrackMetadata.from_dict(payload.fields)
    batch_id = f"batch_edit_{uuid.uuid4().hex[:12]}" if len(payload.track_ids) > 1 else None
    updated_count = 0
    errors: list[dict[str, str]] = []

    for tid in payload.track_ids:
        try:
            async with db.session_factory() as sess:
                track = await sess.get(Track, tid)
                if track is None:
                    errors.append({"track_id": tid, "error": "Not found"})
                    continue
                path = Path(track.path)

            if not path.is_file():
                errors.append({"track_id": tid, "error": "File missing"})
                continue

            watcher.suppress_path(path)
            write_res = tag_engine.write(
                path,
                meta,
                mode=payload.mode,
                selected_fields=selected,
                update_cover=False,
            )
            if write_res.applied_fields:
                stat = path.stat()
                after = write_res.after_meta
                async with db.session_factory() as sess:
                    sess.add(
                        OperationLog(
                            batch_task_id=batch_id,
                            track_id=tid,
                            op_type="tag_write",
                            old_path=str(path),
                            new_path=str(path),
                            before_meta_json=json.dumps(write_res.before_meta, ensure_ascii=False),
                            after_meta_json=json.dumps(after, ensure_ascii=False),
                            before_cover_hash=write_res.before_cover_hash,
                            after_cover_hash=write_res.after_cover_hash,
                            created_at=time.time(),
                        )
                    )
                    t = await sess.get(Track, tid)
                    if t is not None:
                        for fld in ("title", "artist", "album", "album_artist", "date", "year", "genre", "comment"):
                            setattr(t, fld, str(after.get(fld, "") or ""))
                        t.file_size = stat.st_size
                        t.mtime_ns = stat.st_mtime_ns
                        t.scrape_status = "manual"
                        t.updated_at = time.time()
                    await sess.commit()
                updated_count += 1
        except Exception as exc:
            errors.append({"track_id": tid, "error": str(exc)})

    return {"updated": updated_count, "errors": errors}


@router.get("/{track_id}/cover")
async def get_track_cover(track_id: str, request: Request) -> Response:
    db = request.app.state.db
    tag_engine = request.app.state.tag_engine
    async with db.session_factory() as sess:
        track = await sess.get(Track, track_id)
        if track is None:
            raise HTTPException(status_code=404, detail="Track not found")
        path = Path(track.path)

    if path.is_file():
        res = tag_engine.read(path, include_cover=True)
        if res.cover_bytes:
            return Response(content=res.cover_bytes, media_type=res.cover_mime or "image/jpeg")
        for fname in ("cover.jpg", "album.jpg", "cover.png", "album.png"):
            sidecar = path.parent / fname
            if sidecar.is_file():
                mime = "image/png" if sidecar.suffix.lower() == ".png" else "image/jpeg"
                return Response(content=sidecar.read_bytes(), media_type=mime)

    raise HTTPException(status_code=404, detail="No cover image found")


@router.post("/{track_id}/cover")
async def upload_track_cover(
    track_id: str,
    request: Request,
    file: UploadFile = File(...),
) -> dict:
    db = request.app.state.db
    tag_engine = request.app.state.tag_engine
    organizer = request.app.state.organizer
    watcher = request.app.state.watcher

    raw = await file.read()
    if not raw or len(raw) > 20 * 1024 * 1024:
        raise HTTPException(status_code=400, detail="Invalid cover image size (max 20MB)")

    async with db.session_factory() as sess:
        track = await sess.get(Track, track_id)
        if track is None:
            raise HTTPException(status_code=404, detail="Track not found")
        path = Path(track.path)

    if not path.is_file():
        raise HTTPException(status_code=404, detail="Audio file not found")

    settings = await load_settings(db)
    try:
        cover_bytes, mime = normalize_cover_bytes(raw, to_jpeg=settings.normalize_cover_to_jpeg)
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid image file")

    watcher.suppress_path(path)
    write_res = tag_engine.write(
        path,
        TrackMetadata(),
        cover_bytes=cover_bytes,
        cover_mime=mime,
        mode="overwrite_selected",
        selected_fields={"cover"},
        update_cover=True,
    )
    organizer.write_sidecars(
        path,
        TrackMetadata(),
        cover_bytes=cover_bytes,
        settings=settings,
        overwrite_existing=True,
        suppress_fn=watcher.suppress_path,
    )

    stat = path.stat()
    async with db.session_factory() as sess:
        sess.add(
            OperationLog(
                track_id=track_id,
                op_type="tag_write",
                old_path=str(path),
                new_path=str(path),
                before_meta_json=json.dumps(write_res.before_meta, ensure_ascii=False),
                after_meta_json=json.dumps(write_res.after_meta, ensure_ascii=False),
                before_cover_hash=write_res.before_cover_hash,
                after_cover_hash=write_res.after_cover_hash,
                created_at=time.time(),
            )
        )
        t = await sess.get(Track, track_id)
        if t is not None:
            t.has_cover = True
            t.file_size = stat.st_size
            t.mtime_ns = stat.st_mtime_ns
            t.updated_at = time.time()
        await sess.commit()

    return {"ok": True, "cover_hash": write_res.after_cover_hash}


@router.get("/{track_id}/lyrics")
async def get_track_lyrics(track_id: str, request: Request) -> dict:
    db = request.app.state.db
    tag_engine = request.app.state.tag_engine
    async with db.session_factory() as sess:
        track = await sess.get(Track, track_id)
        if track is None:
            raise HTTPException(status_code=404, detail="Track not found")
        path = Path(track.path)

    embedded = ""
    sidecar = ""
    if path.is_file():
        res = tag_engine.read(path, include_cover=False)
        embedded = res.metadata.lyrics
        lrc_path = path.with_suffix(".lrc")
        if lrc_path.is_file():
            sidecar = lrc_path.read_text(encoding="utf-8", errors="ignore")
    return {"embedded": embedded, "sidecar": sidecar}


_NATIVE_BROWSER_AUDIO = {
    ".flac": "audio/flac",
    ".mp3": "audio/mpeg",
    ".m4a": "audio/mp4",
    ".mp4": "audio/mp4",
    ".ogg": "audio/ogg",
    ".opus": "audio/opus",
    ".wav": "audio/wav",
}


def _file_range_generator(path: Path, start: int, end: int, chunk_size: int = 65536):
    with open(path, "rb") as f:
        f.seek(start)
        remaining = end - start + 1
        while remaining > 0:
            chunk = f.read(min(chunk_size, remaining))
            if not chunk:
                break
            remaining -= len(chunk)
            yield chunk


@router.get("/{track_id}/stream")
async def stream_track(
    track_id: str,
    request: Request,
    transcode: int = Query(default=0),
) -> StreamingResponse:
    db = request.app.state.db
    async with db.session_factory() as sess:
        track = await sess.get(Track, track_id)
        if track is None:
            raise HTTPException(status_code=404, detail="Track not found")
        path = Path(track.path)

    if not path.is_file():
        raise HTTPException(status_code=404, detail="Audio file not found on disk")

    ext = path.suffix.lower()
    use_transcode = bool(transcode) or (ext not in _NATIVE_BROWSER_AUDIO)

    if use_transcode:
        ffmpeg = shutil.which("ffmpeg")
        if not ffmpeg:
            raise HTTPException(status_code=503, detail="ffmpeg is not available for audio transcoding")

        async def _ffmpeg_gen():
            proc = await asyncio.create_subprocess_exec(
                ffmpeg,
                "-v",
                "error",
                "-i",
                str(path),
                "-vn",
                "-c:a",
                "libmp3lame",
                "-b:a",
                "192k",
                "-f",
                "mp3",
                "pipe:1",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
            )
            try:
                assert proc.stdout is not None
                while True:
                    chunk = await proc.stdout.read(32768)
                    if not chunk:
                        break
                    yield chunk
            finally:
                if proc.returncode is None:
                    try:
                        proc.kill()
                    except ProcessLookupError:
                        pass
                await proc.wait()

        return StreamingResponse(
            _ffmpeg_gen(),
            media_type="audio/mpeg",
            headers={"Cache-Control": "no-store"},
        )

    file_size = path.stat().st_size
    media_type = _NATIVE_BROWSER_AUDIO.get(ext) or mimetypes.guess_type(str(path))[0] or "application/octet-stream"
    range_header = request.headers.get("range", "").strip()

    if range_header.startswith("bytes="):
        spec = range_header[6:].split(",")[0].strip()
        start_s, _, end_s = spec.partition("-")
        try:
            start = int(start_s) if start_s else 0
            end = int(end_s) if end_s else file_size - 1
        except ValueError:
            raise HTTPException(status_code=416, detail="Invalid Range header")
        if start < 0 or start >= file_size:
            raise HTTPException(status_code=416, detail="Range not satisfiable")
        end = min(end, file_size - 1)
        length = end - start + 1
        headers = {
            "Content-Range": f"bytes {start}-{end}/{file_size}",
            "Accept-Ranges": "bytes",
            "Content-Length": str(length),
        }
        return StreamingResponse(
            _file_range_generator(path, start, end),
            status_code=206,
            media_type=media_type,
            headers=headers,
        )

    headers = {
        "Accept-Ranges": "bytes",
        "Content-Length": str(file_size),
    }
    return StreamingResponse(
        _file_range_generator(path, 0, file_size - 1),
        status_code=200,
        media_type=media_type,
        headers=headers,
    )


@router.delete("/{track_id}")
async def delete_track_to_trash(track_id: str, request: Request) -> dict:
    db = request.app.state.db
    trash = request.app.state.trash_service
    watcher = request.app.state.watcher

    async with db.session_factory() as sess:
        track = await sess.get(Track, track_id)
        if track is None:
            raise HTTPException(status_code=404, detail="Track not found")
        path = Path(track.path)
        snapshot = {
            "title": track.title,
            "artist": track.artist,
            "album": track.album,
            "format": track.format,
            "duration_ms": track.duration_ms,
        }

    try:
        item = await trash.move_to_trash(
            path,
            reason="manual",
            meta_snapshot=snapshot,
            suppress_fn=watcher.suppress_path,
        )
        await request.app.state.event_bus.publish("library_updated", {"trashed_id": item.id})
        return {"ok": True, "trash_id": item.id, "trash_path": item.trash_path}
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
