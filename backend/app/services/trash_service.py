from __future__ import annotations

import asyncio
import json
import os
import shutil
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Optional

from sqlalchemy import func, select

from app.config import AppConfig
from app.core.path_guard import find_root_for_path, is_same_filesystem, resolve_safe_path
from app.db import Database
from app.engines.scanner import LibraryScanner
from app.models import Track, TrashItem


class TrashService:
    """Quarantine recycle bin under /data/trash with atomic move, restore and purge."""

    def __init__(self, db: Database, config: AppConfig, scanner: LibraryScanner) -> None:
        self.db = db
        self.config = config
        self.scanner = scanner

    @staticmethod
    def _atomic_move(src: Path, dst: Path, suppress_fn: Optional[Callable[[Path], None]] = None) -> None:
        src_r = src.resolve()
        dst_r = dst.resolve()
        dst_r.parent.mkdir(parents=True, exist_ok=True)
        if suppress_fn:
            suppress_fn(src_r)
            suppress_fn(dst_r)

        if is_same_filesystem(src_r, dst_r):
            os.replace(src_r, dst_r)
        else:
            tmp_dst = dst_r.parent / f".{dst_r.name}.miufy.tmp"
            shutil.copy2(src_r, tmp_dst)
            if tmp_dst.stat().st_size != src_r.stat().st_size:
                tmp_dst.unlink(missing_ok=True)
                raise IOError(f"Cross-volume copy size mismatch: {src_r} -> {dst_r}")
            os.replace(tmp_dst, dst_r)
            src_r.unlink()

    def _cleanup_empty_dirs(self, start_dir: Path, stop_roots: set[Path]) -> None:
        curr = start_dir.resolve()
        roots = {r.resolve() for r in stop_roots}
        while curr not in roots and curr != curr.parent:
            under_root = False
            for r in roots:
                try:
                    curr.relative_to(r)
                    under_root = True
                    break
                except ValueError:
                    continue
            if not under_root:
                break
            try:
                if any(curr.iterdir()):
                    break
                curr.rmdir()
                curr = curr.parent
            except OSError:
                break

    async def move_to_trash(
        self,
        file_path: Path,
        reason: str = "manual",
        meta_snapshot: Optional[dict[str, Any]] = None,
        suppress_fn: Optional[Callable[[Path], None]] = None,
    ) -> TrashItem:
        safe_src = resolve_safe_path(file_path, self.config.allowed_roots)
        if not safe_src.is_file():
            raise FileNotFoundError(f"File not found: {safe_src}")

        matched_root = find_root_for_path(safe_src, self.config.allowed_roots)
        rel_path = safe_src.relative_to(matched_root)
        file_size = safe_src.stat().st_size

        item_id = uuid.uuid4().hex
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        trash_dst = self.config.trash_path / f"{stamp}_{item_id[:8]}" / rel_path
        resolve_safe_path(trash_dst, [self.config.trash_path])

        await asyncio.to_thread(self._atomic_move, safe_src, trash_dst, suppress_fn)
        await asyncio.to_thread(self._cleanup_empty_dirs, safe_src.parent, set(self.config.allowed_roots))

        # Remove matching Track row if indexed
        snapshot = dict(meta_snapshot or {})
        async with self.db.session_factory() as sess:
            res = await sess.execute(select(Track).where(Track.path == str(safe_src)))
            track = res.scalar_one_or_none()
            if track is not None:
                if not snapshot:
                    snapshot = {
                        "title": track.title,
                        "artist": track.artist,
                        "album": track.album,
                        "format": track.format,
                        "duration_ms": track.duration_ms,
                    }
                await sess.delete(track)

            item = TrashItem(
                id=item_id,
                orig_path=str(safe_src),
                trash_path=str(trash_dst.resolve()),
                reason=reason,
                file_size=file_size,
                meta_snapshot_json=json.dumps(snapshot, ensure_ascii=False),
                status="trashed",
                created_at=time.time(),
            )
            sess.add(item)
            await sess.commit()
            await sess.refresh(item)
            return item

    async def list_trash(
        self,
        status: str = "trashed",
        page: int = 1,
        page_size: int = 50,
    ) -> dict[str, Any]:
        stmt = select(TrashItem).order_by(TrashItem.created_at.desc())
        count_stmt = select(func.count(TrashItem.id))
        size_stmt = select(func.coalesce(func.sum(TrashItem.file_size), 0)).where(
            TrashItem.status == "trashed"
        )

        if status and status != "all":
            stmt = stmt.where(TrashItem.status == status)
            count_stmt = count_stmt.where(TrashItem.status == status)

        stmt = stmt.offset((page - 1) * page_size).limit(page_size)

        async with self.db.session_factory() as sess:
            total = int((await sess.scalar(count_stmt)) or 0)
            total_size = int((await sess.scalar(size_stmt)) or 0)
            rows = (await sess.execute(stmt)).scalars().all()

        items = []
        for r in rows:
            try:
                meta = json.loads(r.meta_snapshot_json or "{}")
            except json.JSONDecodeError:
                meta = {}
            items.append(
                {
                    "id": r.id,
                    "orig_path": r.orig_path,
                    "trash_path": r.trash_path,
                    "reason": r.reason,
                    "file_size": r.file_size,
                    "meta_snapshot": meta,
                    "status": r.status,
                    "exists": Path(r.trash_path).is_file() if r.status == "trashed" else False,
                    "created_at": r.created_at,
                    "resolved_at": r.resolved_at,
                }
            )
        return {
            "items": items,
            "total": total,
            "total_size_bytes": total_size,
            "page": page,
            "page_size": page_size,
        }

    async def restore_item(
        self,
        trash_id: str,
        suppress_fn: Optional[Callable[[Path], None]] = None,
    ) -> dict[str, Any]:
        async with self.db.session_factory() as sess:
            item = await sess.get(TrashItem, trash_id)
            if item is None:
                raise LookupError("Trash item not found")
            if item.status != "trashed":
                raise ValueError(f"Trash item is already {item.status}")
            trash_file = resolve_safe_path(item.trash_path, [self.config.trash_path])
            orig_file = resolve_safe_path(item.orig_path, self.config.allowed_roots)

        if not trash_file.is_file():
            raise FileNotFoundError(f"Quarantined file missing: {trash_file}")
        if orig_file.exists():
            raise FileExistsError(f"Original path already exists: {orig_file}")

        await asyncio.to_thread(self._atomic_move, trash_file, orig_file, suppress_fn)
        await asyncio.to_thread(self._cleanup_empty_dirs, trash_file.parent, {self.config.trash_path})

        matched_root = find_root_for_path(orig_file, self.config.allowed_roots)
        track = await self.scanner.index_single_file(orig_file, matched_root, force=True)

        async with self.db.session_factory() as sess:
            item = await sess.get(TrashItem, trash_id)
            if item is not None:
                item.status = "restored"
                item.resolved_at = time.time()
                await sess.commit()

        return {
            "ok": True,
            "restored_path": str(orig_file),
            "track_id": track.id if track is not None else None,
        }

    async def purge_item(self, trash_id: str) -> dict[str, Any]:
        async with self.db.session_factory() as sess:
            item = await sess.get(TrashItem, trash_id)
            if item is None:
                raise LookupError("Trash item not found")
            if item.status == "purged":
                return {"ok": True, "already_purged": True}
            trash_file = resolve_safe_path(item.trash_path, [self.config.trash_path])

        if trash_file.is_file():
            trash_file.unlink()
            self._cleanup_empty_dirs(trash_file.parent, {self.config.trash_path})

        async with self.db.session_factory() as sess:
            item = await sess.get(TrashItem, trash_id)
            if item is not None:
                item.status = "purged"
                item.resolved_at = time.time()
                await sess.commit()
        return {"ok": True}

    async def empty_trash(self) -> dict[str, Any]:
        async with self.db.session_factory() as sess:
            rows = (
                await sess.execute(select(TrashItem).where(TrashItem.status == "trashed"))
            ).scalars().all()
            purged = 0
            freed_bytes = 0
            for item in rows:
                try:
                    trash_file = resolve_safe_path(item.trash_path, [self.config.trash_path])
                    if trash_file.is_file():
                        freed_bytes += trash_file.stat().st_size
                        trash_file.unlink()
                        self._cleanup_empty_dirs(trash_file.parent, {self.config.trash_path})
                except Exception:
                    pass
                item.status = "purged"
                item.resolved_at = time.time()
                purged += 1
            await sess.commit()
        return {"ok": True, "purged": purged, "freed_bytes": freed_bytes}
