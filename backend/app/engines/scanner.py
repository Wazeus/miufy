from __future__ import annotations

import asyncio
import fnmatch
import logging
import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

from sqlalchemy import select

from app.config import AppConfig
from app.db import Database
from app.engines.tag_engine import AUDIO_EXTENSIONS, TagEngine
from app.models import Track
from app.services.settings_service import RuntimeSettings

logger = logging.getLogger(__name__)


def is_excluded_path(path: Path, root: Path, settings: RuntimeSettings) -> bool:
    """Check whether `path` matches any configured excluded directory or file glob."""
    try:
        rel = path.resolve().relative_to(root.resolve())
    except ValueError:
        rel = path

    exclude_dirs_lower = {d.lower() for d in settings.exclude_dirs}
    # Check parent directory parts (and path itself if directory)
    parts = rel.parts if path.is_dir() else rel.parts[:-1]
    for part in parts:
        if part.startswith(".") or part.lower() in exclude_dirs_lower:
            return True

    if path.is_file() or not path.is_dir():
        name = path.name
        name_lower = name.lower()
        for pat in settings.exclude_globs:
            if fnmatch.fnmatch(name_lower, pat.lower()) or fnmatch.fnmatch(name, pat):
                return True
    return False


def has_sidecar_lrc(audio_path: Path) -> bool:
    return audio_path.with_suffix(".lrc").is_file()


def has_album_cover_file(audio_path: Path) -> bool:
    parent = audio_path.parent
    return any((parent / fname).is_file() for fname in ("cover.jpg", "cover.png", "album.jpg", "album.png"))


@dataclass
class ScanSummary:
    scanned_files: int = 0
    added: int = 0
    updated: int = 0
    unchanged: int = 0
    removed: int = 0
    errors: int = 0

    def to_dict(self) -> dict[str, int]:
        return {
            "scanned_files": self.scanned_files,
            "added": self.added,
            "updated": self.updated,
            "unchanged": self.unchanged,
            "removed": self.removed,
            "errors": self.errors,
        }


class LibraryScanner:
    """Walks allowed roots, skips excluded items, and keeps the SQLite Track index in sync."""

    def __init__(self, db: Database, config: AppConfig, tag_engine: TagEngine) -> None:
        self.db = db
        self.config = config
        self.tag_engine = tag_engine

    async def index_single_file(self, file_path: Path, root: Path, force: bool = False) -> Optional[Track]:
        resolved = file_path.resolve()
        if not resolved.is_file() or resolved.suffix.lower() not in AUDIO_EXTENSIONS:
            return None
        stat = resolved.stat()
        rel_path = resolved.relative_to(root.resolve()).as_posix()

        async with self.db.session_factory() as sess:
            res = await sess.execute(select(Track).where(Track.path == str(resolved)))
            track = res.scalar_one_or_none()
            sidecar_lrc = has_sidecar_lrc(resolved)

            if track is not None and not force:
                if (
                    track.file_size == stat.st_size
                    and track.mtime_ns == stat.st_mtime_ns
                    and track.has_sidecar_lrc == sidecar_lrc
                ):
                    return track

            read_res = await asyncio.to_thread(self.tag_engine.read, resolved, False)
            meta = read_res.metadata
            tech = read_res.tech
            now = time.time()

            if track is None:
                track = Track(
                    path=str(resolved),
                    rel_path=rel_path,
                    library_root=str(root.resolve()),
                    scrape_status="pending",
                    created_at=now,
                )
                sess.add(track)
            else:
                track.rel_path = rel_path
                track.library_root = str(root.resolve())

            track.file_size = stat.st_size
            track.mtime_ns = stat.st_mtime_ns
            track.format = tech.format
            track.duration_ms = tech.duration_ms
            track.bitrate_kbps = tech.bitrate_kbps
            track.sample_rate_hz = tech.sample_rate_hz
            track.bit_depth = tech.bit_depth
            track.channels = tech.channels
            track.lossless = tech.lossless

            track.title = meta.title
            track.artist = meta.artist
            track.album = meta.album
            track.album_artist = meta.album_artist
            track.date = meta.date
            track.year = meta.year
            track.track_number = meta.track_number
            track.track_total = meta.track_total
            track.disc_number = meta.disc_number
            track.disc_total = meta.disc_total
            track.genre = meta.genre
            track.comment = meta.comment
            track.isrc = meta.isrc
            track.musicbrainz_recording_id = meta.musicbrainz_recording_id

            track.has_cover = meta.has_cover or has_album_cover_file(resolved)
            track.has_embedded_lyrics = bool((meta.lyrics or "").strip())
            track.has_sidecar_lrc = sidecar_lrc
            track.updated_at = now

            await sess.commit()
            await sess.refresh(track)
            return track

    def _discover_files(self, settings: RuntimeSettings) -> list[tuple[Path, Path]]:
        discovered: list[tuple[Path, Path]] = []
        exclude_dirs_lower = {d.lower() for d in settings.exclude_dirs}
        for root in self.config.allowed_roots:
            if not root.exists():
                continue
            for dirpath, dirnames, filenames in os.walk(root):
                dirnames[:] = [
                    d for d in dirnames if not d.startswith(".") and d.lower() not in exclude_dirs_lower
                ]
                dp = Path(dirpath)
                for fname in filenames:
                    fpath = dp / fname
                    if fpath.suffix.lower() not in AUDIO_EXTENSIONS:
                        continue
                    if is_excluded_path(fpath, root, settings):
                        continue
                    discovered.append((fpath.resolve(), root.resolve()))
        return discovered

    async def scan_all(
        self,
        settings: RuntimeSettings,
        force: bool = False,
        progress_cb: Optional[Callable[[int, int, str], None]] = None,
    ) -> ScanSummary:
        summary = ScanSummary()
        discovered = await asyncio.to_thread(self._discover_files, settings)

        summary.scanned_files = len(discovered)
        seen_paths: set[str] = set()

        async with self.db.session_factory() as sess:
            existing_rows = (await sess.execute(select(Track))).scalars().all()
            existing_by_path = {t.path: t for t in existing_rows}

        total = len(discovered)
        for idx, (fpath, root) in enumerate(discovered, start=1):
            path_str = str(fpath)
            seen_paths.add(path_str)
            prev = existing_by_path.get(path_str)
            try:
                stat = fpath.stat()
                sidecar_lrc = has_sidecar_lrc(fpath)
                if (
                    prev is not None
                    and not force
                    and prev.file_size == stat.st_size
                    and prev.mtime_ns == stat.st_mtime_ns
                    and prev.has_sidecar_lrc == sidecar_lrc
                ):
                    summary.unchanged += 1
                else:
                    await self.index_single_file(fpath, root, force=force)
                    if prev is None:
                        summary.added += 1
                    else:
                        summary.updated += 1
            except Exception as exc:
                summary.errors += 1
                logger.warning("Failed indexing %s: %s", fpath, exc)

            if progress_cb and (idx % 25 == 0 or idx == total):
                progress_cb(idx, total, f"Scanning {idx}/{total}")

        # Remove tracks whose files no longer exist on disk
        async with self.db.session_factory() as sess:
            for path_str, row in existing_by_path.items():
                if path_str not in seen_paths and not Path(path_str).exists():
                    t = await sess.get(Track, row.id)
                    if t is not None:
                        await sess.delete(t)
                        summary.removed += 1
            await sess.commit()

        return summary
