from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Callable, Optional

from sqlalchemy import func, or_, select

from app.config import AppConfig
from app.core.path_guard import find_root_for_path
from app.db import Database
from app.engines.organizer import Organizer
from app.engines.tag_engine import CORE_META_FIELDS, TagEngine, TrackMetadata, load_cached_cover
from app.models import OperationLog, Task, Track
from app.services.settings_service import load_settings


_BATCH_TYPE_LABELS: dict[str, str] = {
    "organize": "目录整理",
    "scrape_batch": "批量刮削",
    "fingerprint": "声纹识别",
    "clean_opencc": "繁简转换",
    "clean_regex": "正则清洗",
    "cover_optimize": "封面压缩",
    "transcode": "音频转码",
    "dedup_quarantine": "隔离重复文件",
    "batch_edit": "批量编辑",
    "tag_write": "标签写入",
    "move": "目录整理",
    "clean": "标签清洗",
}


def _safe_json_dict(raw: Optional[str]) -> dict[str, Any]:
    try:
        parsed = json.loads(raw or "{}")
        return parsed if isinstance(parsed, dict) else {}
    except json.JSONDecodeError:
        return {}


def _resolve_log_track_info(
    r: OperationLog,
    track_map: dict[str, Track],
    before: Optional[dict[str, Any]] = None,
    after: Optional[dict[str, Any]] = None,
) -> tuple[str, str, str, str]:
    t = track_map.get(r.track_id) if r.track_id else None
    before_d = before if before is not None else _safe_json_dict(r.before_meta_json)
    after_d = after if after is not None else _safe_json_dict(r.after_meta_json)
    current_path = (t.path if t else "") or r.new_path or r.old_path or ""
    rel_path = (t.rel_path if t else "") or current_path
    title = (
        (t.title if t else "")
        or str(after_d.get("title") or before_d.get("title") or "")
        or (Path(current_path).stem if current_path else "未知曲目")
    )
    artist = (t.artist if t else "") or str(
        after_d.get("artist") or before_d.get("artist") or ""
    )
    album = (t.album if t else "") or str(
        after_d.get("album") or before_d.get("album") or ""
    )
    return title, artist, album, rel_path


def _compute_diff(before: dict[str, Any], after: dict[str, Any]) -> list[dict[str, str]]:
    diffs: list[dict[str, str]] = []
    for fld in CORE_META_FIELDS:
        b = str(before.get(fld, "") or "")
        a = str(after.get(fld, "") or "")
        if b != a:
            diffs.append({"field": fld, "before": b, "after": a})
    return diffs


class HistoryService:
    """Audit log query and lightweight metadata snapshot rollback service."""

    def __init__(
        self,
        db: Database,
        config: AppConfig,
        tag_engine: TagEngine,
        organizer: Organizer,
    ) -> None:
        self.db = db
        self.config = config
        self.tag_engine = tag_engine
        self.organizer = organizer

    async def list_logs(
        self,
        page: int = 1,
        page_size: int = 50,
        op_type: str = "",
        reverted: Optional[bool] = None,
        track_id: str = "",
        path: str = "",
        batch_task_id: str = "",
    ) -> dict[str, Any]:
        stmt = select(OperationLog).order_by(OperationLog.created_at.desc())
        count_stmt = select(func.count(OperationLog.id))

        if op_type:
            stmt = stmt.where(OperationLog.op_type == op_type)
            count_stmt = count_stmt.where(OperationLog.op_type == op_type)
        if reverted is not None:
            stmt = stmt.where(OperationLog.reverted == reverted)
            count_stmt = count_stmt.where(OperationLog.reverted == reverted)
        if batch_task_id:
            stmt = stmt.where(OperationLog.batch_task_id == batch_task_id)
            count_stmt = count_stmt.where(OperationLog.batch_task_id == batch_task_id)
        if track_id:
            stmt = stmt.where(OperationLog.track_id == track_id)
            count_stmt = count_stmt.where(OperationLog.track_id == track_id)
        elif path:
            path_cond = or_(OperationLog.new_path == path, OperationLog.old_path == path)
            stmt = stmt.where(path_cond)
            count_stmt = count_stmt.where(path_cond)

        stmt = stmt.offset((page - 1) * page_size).limit(page_size)

        async with self.db.session_factory() as sess:
            total = int((await sess.scalar(count_stmt)) or 0)
            rows = (await sess.execute(stmt)).scalars().all()
            track_ids = list({r.track_id for r in rows if r.track_id})
            track_map: dict[str, Track] = {}
            if track_ids:
                t_rows = (
                    await sess.execute(select(Track).where(Track.id.in_(track_ids)))
                ).scalars().all()
                track_map = {t.id: t for t in t_rows}

        items = []
        for r in rows:
            before = _safe_json_dict(r.before_meta_json)
            after = _safe_json_dict(r.after_meta_json)
            title, artist, album, rel_path = _resolve_log_track_info(r, track_map, before, after)
            items.append(
                {
                    "id": r.id,
                    "batch_task_id": r.batch_task_id,
                    "track_id": r.track_id,
                    "title": title,
                    "artist": artist,
                    "album": album,
                    "rel_path": rel_path,
                    "op_type": r.op_type,
                    "old_path": r.old_path,
                    "new_path": r.new_path,
                    "moved": bool(r.old_path and r.new_path and r.old_path != r.new_path),
                    "diff": _compute_diff(before, after),
                    "cover_changed": r.before_cover_hash != r.after_cover_hash,
                    "reverted": r.reverted,
                    "created_at": r.created_at,
                }
            )
        return {"items": items, "total": total, "page": page, "page_size": page_size}

    async def list_batches(
        self,
        *,
        search: str = "",
        status: str = "",
        task_type: str = "",
        page: int = 1,
        page_size: int = 30,
    ) -> dict[str, Any]:
        task_type_filter = task_type
        stmt = (
            select(OperationLog)
            .where(
                OperationLog.batch_task_id.is_not(None),
                OperationLog.batch_task_id != "",
                OperationLog.op_type != "rollback",
            )
            .order_by(OperationLog.created_at.desc())
        )
        async with self.db.session_factory() as sess:
            rows = (await sess.execute(stmt)).scalars().all()
            batch_ids = list({r.batch_task_id for r in rows if r.batch_task_id})
            track_ids = list({r.track_id for r in rows if r.track_id})
            task_map: dict[str, Task] = {}
            if batch_ids:
                task_rows = (
                    await sess.execute(select(Task).where(Task.id.in_(batch_ids)))
                ).scalars().all()
                task_map = {t.id: t for t in task_rows}
            track_map: dict[str, Track] = {}
            if track_ids:
                t_rows = (
                    await sess.execute(select(Track).where(Track.id.in_(track_ids)))
                ).scalars().all()
                track_map = {t.id: t for t in t_rows}

        grouped: dict[str, dict[str, Any]] = {}
        for r in rows:
            bid = r.batch_task_id or ""
            if not bid:
                continue
            b = grouped.get(bid)
            if b is None:
                t_row = task_map.get(bid)
                if t_row is not None:
                    task_type = t_row.type
                    task_status = t_row.status
                    task_message = t_row.message or ""
                elif bid.startswith("batch_edit_"):
                    task_type = "batch_edit"
                    task_status = "succeeded"
                    task_message = ""
                else:
                    if r.op_type == "move":
                        task_type = "organize"
                    elif r.op_type == "cover_optimize":
                        task_type = "cover_optimize"
                    elif r.op_type == "clean":
                        task_type = "clean"
                    else:
                        task_type = "tag_write"
                    task_status = "succeeded"
                    task_message = ""
                b = {
                    "batch_task_id": bid,
                    "task_type": task_type,
                    "task_status": task_status,
                    "task_message": task_message,
                    "op_types": [],
                    "total_logs": 0,
                    "track_count": 0,
                    "revertible_count": 0,
                    "reverted_count": 0,
                    "created_at": r.created_at,
                    "sample_tracks": [],
                    "_track_keys": set(),
                    "_sample_seen": set(),
                    "_search_parts": [
                        bid,
                        task_type,
                        _BATCH_TYPE_LABELS.get(task_type, ""),
                        task_message,
                    ],
                }
                grouped[bid] = b

            b["total_logs"] += 1
            if r.reverted:
                b["reverted_count"] += 1
            else:
                b["revertible_count"] += 1
            if r.op_type not in b["op_types"]:
                b["op_types"].append(r.op_type)

            tkey = r.track_id or r.new_path or r.old_path or r.id
            b["_track_keys"].add(tkey)

            title, artist, album, rel_path = _resolve_log_track_info(r, track_map)
            display = f"{artist} · {title}" if artist else title
            if display not in b["_sample_seen"] and len(b["sample_tracks"]) < 3:
                b["_sample_seen"].add(display)
                b["sample_tracks"].append(display)
            b["_search_parts"].extend([title, artist, album, rel_path])

        batches = list(grouped.values())
        for b in batches:
            b["track_count"] = len(b["_track_keys"])

        if status == "revertible":
            batches = [b for b in batches if b["revertible_count"] > 0]
        elif status == "reverted":
            batches = [b for b in batches if b["revertible_count"] == 0]

        if task_type_filter:
            if task_type_filter == "organize":
                batches = [b for b in batches if b["task_type"] in ("organize", "move")]
            else:
                batches = [b for b in batches if b["task_type"] == task_type_filter]

        tokens = [tok for tok in (search or "").strip().lower().split() if tok]
        if tokens:
            filtered: list[dict[str, Any]] = []
            for b in batches:
                hay = " ".join(b["_search_parts"]).lower()
                if all(tok in hay for tok in tokens):
                    filtered.append(b)
            batches = filtered

        total = len(batches)
        total_revertible = sum(b["revertible_count"] for b in batches)
        total_logs = sum(b["total_logs"] for b in batches)
        start = (page - 1) * page_size
        page_items = [
            {k: v for k, v in b.items() if not k.startswith("_")}
            for b in batches[start : start + page_size]
        ]

        return {
            "items": page_items,
            "total": total,
            "total_revertible": total_revertible,
            "total_logs": total_logs,
            "page": page,
            "page_size": page_size,
        }

    async def list_track_groups(
        self,
        *,
        search: str = "",
        op_type: str = "",
        page: int = 1,
        page_size: int = 30,
    ) -> dict[str, Any]:
        stmt = select(OperationLog).order_by(OperationLog.created_at.desc())
        if op_type:
            stmt = stmt.where(OperationLog.op_type == op_type)

        async with self.db.session_factory() as sess:
            rows = (await sess.execute(stmt)).scalars().all()
            track_ids = list({r.track_id for r in rows if r.track_id})
            track_map: dict[str, Track] = {}
            if track_ids:
                t_rows = (
                    await sess.execute(select(Track).where(Track.id.in_(track_ids)))
                ).scalars().all()
                track_map = {t.id: t for t in t_rows}

        grouped: dict[str, dict[str, Any]] = {}
        for r in rows:
            key = f"id:{r.track_id}" if r.track_id else f"path:{r.new_path or r.old_path}"
            g = grouped.get(key)
            if g is None:
                t = track_map.get(r.track_id) if r.track_id else None
                try:
                    after = json.loads(r.after_meta_json or "{}")
                except json.JSONDecodeError:
                    after = {}
                try:
                    before = json.loads(r.before_meta_json or "{}")
                except json.JSONDecodeError:
                    before = {}
                current_path = (t.path if t else "") or r.new_path or r.old_path or ""
                rel_path = (t.rel_path if t else "") or current_path
                title = (
                    (t.title if t else "")
                    or str(after.get("title") or before.get("title") or "")
                    or (Path(current_path).stem if current_path else "未知曲目")
                )
                artist = (t.artist if t else "") or str(
                    after.get("artist") or before.get("artist") or ""
                )
                album = (t.album if t else "") or str(
                    after.get("album") or before.get("album") or ""
                )
                fmt = (t.format if t else "") or Path(current_path).suffix.lstrip(".").lower()
                g = {
                    "group_key": key,
                    "track_id": r.track_id,
                    "lookup_path": current_path,
                    "title": title,
                    "artist": artist,
                    "album": album,
                    "rel_path": rel_path,
                    "current_path": current_path,
                    "format": fmt,
                    "op_count": 0,
                    "active_count": 0,
                    "op_types": [],
                    "last_op_type": r.op_type,
                    "last_created_at": r.created_at,
                    "_paths": set(),
                }
                grouped[key] = g

            g["op_count"] += 1
            if not r.reverted and r.op_type != "rollback":
                g["active_count"] += 1
            if r.op_type not in g["op_types"]:
                g["op_types"].append(r.op_type)
            if r.old_path:
                g["_paths"].add(r.old_path)
            if r.new_path:
                g["_paths"].add(r.new_path)

        groups = list(grouped.values())
        tokens = [tok for tok in (search or "").strip().lower().split() if tok]
        if tokens:
            filtered: list[dict[str, Any]] = []
            for g in groups:
                hay = " ".join(
                    [g["title"], g["artist"], g["album"], g["rel_path"], *g["_paths"]]
                ).lower()
                if all(tok in hay for tok in tokens):
                    filtered.append(g)
            groups = filtered

        total = len(groups)
        total_logs = sum(g["op_count"] for g in groups)
        start = (page - 1) * page_size
        page_items = []
        for g in groups[start : start + page_size]:
            item = {k: v for k, v in g.items() if k != "_paths"}
            page_items.append(item)

        return {
            "items": page_items,
            "total": total,
            "total_logs": total_logs,
            "page": page,
            "page_size": page_size,
        }

    async def rollback_log(
        self,
        log_id: str,
        suppress_fn: Optional[Callable[[Path], None]] = None,
    ) -> dict[str, Any]:
        async with self.db.session_factory() as sess:
            log = await sess.get(OperationLog, log_id)
            if log is None:
                raise LookupError("Operation log not found")
            if log.reverted:
                raise ValueError("Operation log is already reverted")
            if log.op_type == "rollback":
                raise ValueError("Cannot rollback a rollback record")

            old_path = Path(log.old_path) if log.old_path else None
            new_path = Path(log.new_path) if log.new_path else old_path
            before_meta_dict = json.loads(log.before_meta_json or "{}")
            after_meta_dict = json.loads(log.after_meta_json or "{}")
            before_cover_hash = log.before_cover_hash
            after_cover_hash = log.after_cover_hash
            track_id = log.track_id

        if new_path is None:
            raise ValueError("Operation log has no target path")
        current_path = new_path if new_path.is_file() else old_path
        if current_path is None or not current_path.is_file():
            raise FileNotFoundError(f"Audio file not found for rollback: {new_path}")

        target_path = current_path
        moved_back = False
        if old_path is not None and current_path.resolve() != old_path.resolve():
            self.organizer.move_audio_atomic(current_path, old_path, suppress_fn=suppress_fn)
            target_path = old_path
            moved_back = True

        # Restore tags and cover from lightweight snapshot
        before_meta = TrackMetadata.from_dict(before_meta_dict)
        before_had_cover = bool(before_meta_dict.get("has_cover", False))
        after_had_cover = bool(after_meta_dict.get("has_cover", False))
        cover_bytes: Optional[bytes] = None
        clear_cover = False
        if before_cover_hash != after_cover_hash or (before_had_cover != after_had_cover):
            if before_had_cover and before_cover_hash:
                cover_bytes = load_cached_cover(self.config.cover_cache_path, before_cover_hash)
            elif not before_had_cover and after_had_cover:
                clear_cover = True

        if suppress_fn:
            suppress_fn(target_path)

        write_res = self.tag_engine.write(
            target_path,
            before_meta,
            cover_bytes=cover_bytes,
            cover_mime=before_meta.cover_mime or "image/jpeg",
            mode="overwrite_selected",
            selected_fields=set(CORE_META_FIELDS) | ({"cover"} if (cover_bytes or clear_cover) else set()),
            update_cover=cover_bytes is not None,
            clear_cover=clear_cover,
        )

        # Sync sidecar LRC if lyrics were modified
        settings = await load_settings(self.db)
        if settings.write_sidecar_lrc and (
            before_meta_dict.get("lyrics", "") != after_meta_dict.get("lyrics", "")
        ):
            lrc_path = target_path.with_suffix(".lrc")
            if before_meta.lyrics.strip():
                self.organizer.write_sidecars(
                    target_path,
                    before_meta,
                    cover_bytes=None,
                    settings=settings,
                    overwrite_existing=True,
                    suppress_fn=suppress_fn,
                )
            elif lrc_path.is_file():
                lrc_path.unlink(missing_ok=True)

        # Update Track row & mark log reverted
        stat = target_path.stat()
        try:
            root = find_root_for_path(target_path, self.config.allowed_roots)
            rel_path = target_path.resolve().relative_to(root).as_posix()
            lib_root = str(root)
        except Exception:
            rel_path = target_path.name
            lib_root = str(self.config.music_path)

        async with self.db.session_factory() as sess:
            log = await sess.get(OperationLog, log_id)
            if log is not None:
                log.reverted = True
            t = await sess.get(Track, track_id) if track_id else None
            if t is not None:
                t.path = str(target_path.resolve())
                t.rel_path = rel_path
                t.library_root = lib_root
                t.file_size = stat.st_size
                t.mtime_ns = stat.st_mtime_ns
                for fld in (
                    "title",
                    "artist",
                    "album",
                    "album_artist",
                    "date",
                    "year",
                    "track_number",
                    "track_total",
                    "disc_number",
                    "disc_total",
                    "genre",
                    "comment",
                    "isrc",
                    "musicbrainz_recording_id",
                ):
                    setattr(t, fld, getattr(before_meta, fld, ""))
                t.has_cover = before_had_cover or any(
                    (target_path.parent / f).exists() for f in ("cover.jpg", "album.jpg")
                )
                t.has_embedded_lyrics = bool(before_meta.lyrics.strip())
                t.has_sidecar_lrc = target_path.with_suffix(".lrc").is_file()
                t.updated_at = time.time()
            sess.add(
                OperationLog(
                    track_id=track_id,
                    op_type="rollback",
                    old_path=str(current_path),
                    new_path=str(target_path),
                    before_meta_json=json.dumps(write_res.before_meta, ensure_ascii=False),
                    after_meta_json=json.dumps(write_res.after_meta, ensure_ascii=False),
                    before_cover_hash=write_res.before_cover_hash,
                    after_cover_hash=before_cover_hash,
                    reverted=True,
                    created_at=time.time(),
                )
            )
            await sess.commit()

        return {
            "ok": True,
            "log_id": log_id,
            "moved_back": moved_back,
            "path": str(target_path),
        }

    async def rollback_batch(
        self,
        batch_task_id: str,
        suppress_fn: Optional[Callable[[Path], None]] = None,
    ) -> dict[str, Any]:
        async with self.db.session_factory() as sess:
            rows = (
                await sess.execute(
                    select(OperationLog)
                    .where(
                        OperationLog.batch_task_id == batch_task_id,
                        OperationLog.reverted == False,  # noqa: E712
                        OperationLog.op_type != "rollback",
                    )
                    .order_by(OperationLog.created_at.desc())
                )
            ).scalars().all()
            log_ids = [r.id for r in rows]

        reverted = 0
        errors: list[dict[str, str]] = []
        for lid in log_ids:
            try:
                await self.rollback_log(lid, suppress_fn=suppress_fn)
                reverted += 1
            except Exception as exc:
                errors.append({"log_id": lid, "error": str(exc)})
        return {"ok": True, "reverted": reverted, "errors": errors}
