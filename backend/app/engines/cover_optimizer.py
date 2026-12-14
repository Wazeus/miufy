from __future__ import annotations

import asyncio
import io
import json
import logging
import os
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any, Optional

from PIL import Image, ImageOps
from sqlalchemy import select

from app.db import Database
from app.engines.organizer import Organizer
from app.engines.tag_engine import TagEngine, TrackMetadata
from app.models import OperationLog, Setting, Track

logger = logging.getLogger(__name__)

COVER_OPTIMIZE_REPORT_KEY = "cover_optimize.latest_report"
DEFAULT_MAX_SIDE = 1200
DEFAULT_MAX_SIZE_KB = 500
DEFAULT_QUALITY = 88


def _empty_report() -> dict[str, Any]:
    return {
        "generated_at": None,
        "partial": False,
        "scope": "all",
        "max_side": DEFAULT_MAX_SIDE,
        "max_size_kb": DEFAULT_MAX_SIZE_KB,
        "quality": DEFAULT_QUALITY,
        "convert_non_jpeg": True,
        "scanned_tracks": 0,
        "with_cover_count": 0,
        "affected_count": 0,
        "total_cover_bytes": 0,
        "items": [],
    }


def inspect_cover_bytes(
    raw_bytes: bytes,
    *,
    max_side: int = DEFAULT_MAX_SIDE,
    max_size_kb: int = DEFAULT_MAX_SIZE_KB,
    convert_non_jpeg: bool = True,
) -> dict[str, Any]:
    """Lazily inspect embedded cover bytes without decoding full pixel data."""
    size_bytes = len(raw_bytes)
    try:
        with Image.open(io.BytesIO(raw_bytes)) as img:
            w, h = img.size
            try:
                orient = img.getexif().get(274)
                if orient in (5, 6, 7, 8):
                    w, h = h, w
            except Exception:
                pass
            fmt = (img.format or "UNKNOWN").upper()
            if fmt == "JPG":
                fmt = "JPEG"
            mode = img.mode or "UNKNOWN"
            is_progressive = bool(img.info.get("progressive"))
    except Exception:
        return {
            "width": 0,
            "height": 0,
            "format": "UNKNOWN",
            "mode": "UNKNOWN",
            "size_bytes": size_bytes,
            "is_progressive": False,
            "reasons": ["unreadable"],
            "corrupted": True,
            "needs_optimize": False,
        }

    reasons: list[str] = []
    if max(w, h) > max_side:
        reasons.append("oversize_dim")
    if size_bytes > max_size_kb * 1024:
        reasons.append("oversize_bytes")
    if convert_non_jpeg:
        if fmt != "JPEG":
            reasons.append("non_jpeg")
        if mode not in ("RGB", "L"):
            reasons.append("non_rgb_mode")
        if fmt == "JPEG" and is_progressive:
            reasons.append("progressive_jpeg")

    return {
        "width": w,
        "height": h,
        "format": fmt,
        "mode": mode,
        "size_bytes": size_bytes,
        "is_progressive": is_progressive,
        "reasons": reasons,
        "corrupted": False,
        "needs_optimize": bool(reasons),
    }


def optimize_cover_bytes(
    raw_bytes: bytes,
    *,
    max_side: int = DEFAULT_MAX_SIDE,
    max_size_kb: int = DEFAULT_MAX_SIZE_KB,
    quality: int = DEFAULT_QUALITY,
    convert_non_jpeg: bool = True,
) -> tuple[bytes, str, dict[str, Any]]:
    """Compress and normalize embedded cover bytes to Baseline RGB JPEG."""
    orig_size = len(raw_bytes)
    with Image.open(io.BytesIO(raw_bytes)) as img:
        orig_fmt = (img.format or "UNKNOWN").upper()
        if orig_fmt == "JPG":
            orig_fmt = "JPEG"
        orig_mode = img.mode or "UNKNOWN"
        orig_progressive = bool(img.info.get("progressive"))

        img = ImageOps.exif_transpose(img)
        orig_w, orig_h = img.size

        already_compat = (
            orig_fmt == "JPEG"
            and orig_mode in ("RGB", "L")
            and not orig_progressive
            and max(orig_w, orig_h) <= max_side
        )

        if img.mode in ("RGBA", "LA", "PA") or "transparency" in img.info:
            rgba = img.convert("RGBA")
            bg = Image.new("RGB", rgba.size, (255, 255, 255))
            bg.paste(rgba, mask=rgba.split()[-1])
            img = bg
        elif img.mode != "RGB":
            img = img.convert("RGB")

        if max(img.size) > max_side:
            img.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)

        q0 = max(60, min(95, int(quality)))
        target_bytes = max_size_kb * 1024
        candidates: list[int] = []
        for q in (q0, min(q0 - 6, 82), min(q0 - 12, 76), 70):
            if q >= 60 and q not in candidates:
                candidates.append(q)

        best_bytes: Optional[bytes] = None
        used_q = q0
        for q in candidates:
            buf = io.BytesIO()
            img.save(
                buf,
                format="JPEG",
                quality=q,
                progressive=False,
                optimize=True,
                subsampling="4:2:0",
            )
            data = buf.getvalue()
            if best_bytes is None or len(data) < len(best_bytes):
                best_bytes = data
                used_q = q
            if len(data) <= target_bytes:
                break

        assert best_bytes is not None
        out_w, out_h = img.size

    if already_compat and len(best_bytes) >= orig_size:
        return (
            raw_bytes,
            "image/jpeg",
            {
                "changed": False,
                "before_bytes": orig_size,
                "after_bytes": orig_size,
                "saved_bytes": 0,
                "before_width": orig_w,
                "before_height": orig_h,
                "after_width": orig_w,
                "after_height": orig_h,
                "quality_used": used_q,
            },
        )

    return (
        best_bytes,
        "image/jpeg",
        {
            "changed": True,
            "before_bytes": orig_size,
            "after_bytes": len(best_bytes),
            "saved_bytes": max(0, orig_size - len(best_bytes)),
            "before_width": orig_w,
            "before_height": orig_h,
            "after_width": out_w,
            "after_height": out_h,
            "quality_used": used_q,
        },
    )


class CoverOptimizerEngine:
    """Scans and batch-compresses oversized or incompatible embedded album covers."""

    def __init__(self, db: Database, tag_engine: TagEngine, organizer: Organizer) -> None:
        self.db = db
        self.tag_engine = tag_engine
        self.organizer = organizer

    async def query_scope_tracks(
        self,
        *,
        scope: str = "all",
        track_ids: Optional[list[str]] = None,
    ) -> list[Track]:
        stmt = select(Track).order_by(Track.rel_path.asc(), Track.id.asc())
        if scope == "selected":
            ids = [str(tid) for tid in (track_ids or []) if tid]
            if not ids:
                return []
            stmt = stmt.where(Track.id.in_(ids))
        async with self.db.session_factory() as sess:
            return list((await sess.execute(stmt)).scalars().all())

    def _inspect_single_track_io(
        self,
        path: Path,
        max_side: int,
        max_size_kb: int,
        convert_non_jpeg: bool,
    ) -> Optional[dict[str, Any]]:
        if not path.is_file():
            return None
        res = self.tag_engine.read(path, include_cover=True)
        if not res.cover_bytes:
            return None
        return inspect_cover_bytes(
            res.cover_bytes,
            max_side=max_side,
            max_size_kb=max_size_kb,
            convert_non_jpeg=convert_non_jpeg,
        )

    async def _save_report(self, report: dict[str, Any]) -> None:
        async with self.db.session_factory() as sess:
            row = await sess.get(Setting, COVER_OPTIMIZE_REPORT_KEY)
            payload = json.dumps(report, ensure_ascii=False)
            if row is None:
                sess.add(
                    Setting(
                        key=COVER_OPTIMIZE_REPORT_KEY,
                        value_json=payload,
                        updated_at=time.time(),
                    )
                )
            else:
                row.value_json = payload
                row.updated_at = time.time()
            await sess.commit()

    async def get_latest_report(self) -> dict[str, Any]:
        async with self.db.session_factory() as sess:
            row = await sess.get(Setting, COVER_OPTIMIZE_REPORT_KEY)
            if row is None:
                return _empty_report()
            try:
                data = json.loads(row.value_json)
                if not isinstance(data, dict):
                    return _empty_report()
                return {**_empty_report(), **data}
            except json.JSONDecodeError:
                return _empty_report()

    async def clear_report(self) -> None:
        async with self.db.session_factory() as sess:
            row = await sess.get(Setting, COVER_OPTIMIZE_REPORT_KEY)
            if row is not None:
                await sess.delete(row)
                await sess.commit()

    async def _persist_pruned_report(self, report: dict[str, Any], processed_ids: set[str]) -> None:
        items = [it for it in report.get("items", []) if it.get("track_id") not in processed_ids]
        report["items"] = items
        report["affected_count"] = len(items)
        report["total_cover_bytes"] = sum(int(it.get("size_bytes") or 0) for it in items)
        await self._save_report(report)

    async def scan(
        self,
        *,
        scope: str = "all",
        track_ids: Optional[list[str]] = None,
        max_side: int = DEFAULT_MAX_SIDE,
        max_size_kb: int = DEFAULT_MAX_SIZE_KB,
        quality: int = DEFAULT_QUALITY,
        convert_non_jpeg: bool = True,
        progress_cb: Optional[Callable[[int, int, str], Awaitable[None]]] = None,
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> dict[str, Any]:
        tracks = await self.query_scope_tracks(scope=scope, track_ids=track_ids)
        total = len(tracks)
        with_cover = 0
        items: list[dict[str, Any]] = []
        partial = False

        for idx, t in enumerate(tracks, start=1):
            if cancel_check and cancel_check():
                partial = True
                break
            if progress_cb is not None and (idx == 1 or idx % 5 == 0 or idx == total):
                await progress_cb(
                    idx - 1,
                    total,
                    f"扫描内嵌封面 ({idx}/{total})：已发现 {len(items)} 首待优化",
                )
            try:
                info = await asyncio.to_thread(
                    self._inspect_single_track_io,
                    Path(t.path),
                    max_side,
                    max_size_kb,
                    convert_non_jpeg,
                )
            except Exception as exc:
                logger.warning("Failed to inspect cover for %s: %s", t.path, exc)
                continue
            if info is None:
                continue
            with_cover += 1
            if info["needs_optimize"] or info["corrupted"]:
                items.append(
                    {
                        "track_id": t.id,
                        "rel_path": t.rel_path,
                        "title": t.title,
                        "artist": t.artist,
                        "album": t.album,
                        "format_audio": t.format,
                        "width": info["width"],
                        "height": info["height"],
                        "format": info["format"],
                        "mode": info["mode"],
                        "size_bytes": info["size_bytes"],
                        "is_progressive": info["is_progressive"],
                        "reasons": info["reasons"],
                        "corrupted": info["corrupted"],
                        "can_optimize": not info["corrupted"],
                    }
                )

        if progress_cb is not None:
            await progress_cb(
                total if not partial else min(total, idx),
                total,
                f"扫描完成：含封面 {with_cover} 首，待优化 {len(items)} 首",
            )

        items.sort(key=lambda it: (-int(it["size_bytes"]), -max(int(it["width"]), int(it["height"]))))
        report = {
            "generated_at": time.time(),
            "partial": partial,
            "scope": scope,
            "max_side": max_side,
            "max_size_kb": max_size_kb,
            "quality": quality,
            "convert_non_jpeg": convert_non_jpeg,
            "scanned_tracks": total if not partial else max(0, idx - 1),
            "with_cover_count": with_cover,
            "affected_count": len(items),
            "total_cover_bytes": sum(int(it["size_bytes"]) for it in items),
            "items": items,
        }
        await self._save_report(report)
        return report

    def _optimize_single_track_io(
        self,
        path: Path,
        *,
        max_side: int,
        max_size_kb: int,
        quality: int,
        convert_non_jpeg: bool,
        sync_sidecar: bool,
        synced_dirs: set[Path],
        suppress_fn: Optional[Callable[[Path], None]] = None,
    ) -> Optional[dict[str, Any]]:
        if not path.is_file():
            return None
        old_file_size = path.stat().st_size
        cur = self.tag_engine.read(path, include_cover=True)
        if not cur.cover_bytes:
            return {"skipped": True}

        new_bytes, new_mime, stats = optimize_cover_bytes(
            cur.cover_bytes,
            max_side=max_side,
            max_size_kb=max_size_kb,
            quality=quality,
            convert_non_jpeg=convert_non_jpeg,
        )
        if not stats["changed"]:
            return {"skipped": True}

        if suppress_fn:
            suppress_fn(path)

        write_res = self.tag_engine.write(
            path,
            TrackMetadata(),
            cover_bytes=new_bytes,
            cover_mime=new_mime,
            mode="overwrite_selected",
            selected_fields={"cover"},
            update_cover=True,
        )

        sidecars_updated = 0
        if sync_sidecar and path.parent not in synced_dirs:
            for fname in ("cover.jpg", "album.jpg"):
                sc = path.parent / fname
                if sc.is_file():
                    try:
                        if suppress_fn:
                            suppress_fn(sc)
                        tmp = sc.with_suffix(".jpg.tmp")
                        tmp.write_bytes(new_bytes)
                        os.replace(tmp, sc)
                        sidecars_updated += 1
                    except OSError as exc:
                        logger.warning("Failed to update sidecar cover %s: %s", sc, exc)
            synced_dirs.add(path.parent)

        stat = path.stat()
        return {
            "skipped": False,
            "write_res": write_res,
            "stat": stat,
            "old_file_size": old_file_size,
            "stats": stats,
            "sidecars_updated": sidecars_updated,
        }

    async def optimize_tracks(
        self,
        track_ids: list[str],
        *,
        max_side: int = DEFAULT_MAX_SIDE,
        max_size_kb: int = DEFAULT_MAX_SIZE_KB,
        quality: int = DEFAULT_QUALITY,
        convert_non_jpeg: bool = True,
        sync_sidecar: bool = True,
        batch_task_id: Optional[str] = None,
        suppress_fn: Optional[Callable[[Path], None]] = None,
        progress_cb: Optional[Callable[[int, int, str], Awaitable[None]]] = None,
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> dict[str, Any]:
        unique_ids = list(dict.fromkeys(str(tid) for tid in track_ids if tid))
        total = len(unique_ids)
        report = await self.get_latest_report()
        synced_dirs: set[Path] = set()

        optimized = 0
        skipped = 0
        saved_cover_bytes = 0
        saved_file_bytes = 0
        sidecars_updated = 0
        processed_ids: set[str] = set()
        errors: list[dict[str, str]] = []
        cancelled = False
        done = 0

        for tid in unique_ids:
            if cancel_check and cancel_check():
                cancelled = True
                break
            async with self.db.session_factory() as sess:
                row = await sess.get(Track, tid)
                path = Path(row.path) if row is not None else None
                label = (
                    f"{row.artist} - {row.title}" if row is not None and (row.artist or row.title) else (row.rel_path if row is not None else tid)
                )

            if path is None or not path.is_file():
                skipped += 1
                processed_ids.add(tid)
                done += 1
                continue

            if progress_cb is not None:
                await progress_cb(done, total, f"压缩封面 ({done + 1}/{total})：{label}")

            try:
                outcome = await asyncio.to_thread(
                    self._optimize_single_track_io,
                    path,
                    max_side=max_side,
                    max_size_kb=max_size_kb,
                    quality=quality,
                    convert_non_jpeg=convert_non_jpeg,
                    sync_sidecar=sync_sidecar,
                    synced_dirs=synced_dirs,
                    suppress_fn=suppress_fn,
                )
                if outcome is None or outcome.get("skipped"):
                    skipped += 1
                    processed_ids.add(tid)
                else:
                    write_res = outcome["write_res"]
                    stat = outcome["stat"]
                    stats = outcome["stats"]
                    old_file_size = int(outcome["old_file_size"])
                    sc_cnt = int(outcome["sidecars_updated"])

                    async with self.db.session_factory() as sess:
                        op = OperationLog(
                            batch_task_id=batch_task_id,
                            track_id=tid,
                            op_type="cover_optimize",
                            old_path=str(path),
                            new_path=str(path),
                            before_meta_json=json.dumps(write_res.before_meta, ensure_ascii=False),
                            after_meta_json=json.dumps(write_res.after_meta, ensure_ascii=False),
                            before_cover_hash=write_res.before_cover_hash,
                            after_cover_hash=write_res.after_cover_hash,
                            created_at=time.time(),
                        )
                        sess.add(op)
                        await sess.flush()
                        t_row = await sess.get(Track, tid)
                        if t_row is not None:
                            t_row.has_cover = True
                            t_row.file_size = stat.st_size
                            t_row.mtime_ns = stat.st_mtime_ns
                            t_row.last_op_id = op.id
                            t_row.updated_at = time.time()
                        await sess.commit()

                    optimized += 1
                    saved_cover_bytes += int(stats["saved_bytes"])
                    saved_file_bytes += max(0, old_file_size - stat.st_size)
                    sidecars_updated += sc_cnt
                    processed_ids.add(tid)
            except Exception as exc:
                logger.warning("Cover optimize failed for %s: %s", path, exc)
                errors.append({"track_id": tid, "error": str(exc)})

            done += 1
            if progress_cb is not None:
                await progress_cb(
                    done,
                    total,
                    f"已处理 {done}/{total}（成功 {optimized}，跳过 {skipped}）",
                )
            if done % 15 == 0 and processed_ids:
                await self._persist_pruned_report(report, processed_ids)

        if processed_ids:
            await self._persist_pruned_report(report, processed_ids)

        return {
            "ok": True,
            "total": total,
            "optimized": optimized,
            "skipped": skipped,
            "saved_cover_bytes": saved_cover_bytes,
            "saved_file_bytes": saved_file_bytes,
            "sidecars_updated": sidecars_updated,
            "cancelled": cancelled,
            "errors": errors,
        }
