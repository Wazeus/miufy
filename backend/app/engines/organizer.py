from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

from app.config import AppConfig
from app.core.path_guard import is_same_filesystem, resolve_safe_path, sanitize_filename_segment
from app.db import Database
from app.engines.tag_engine import (
    TagEngine,
    TrackMetadata,
    WriteMode,
    _extract_year,
    _split_num_total,
    format_artists,
    normalize_cover_bytes,
    primary_artist,
)
from app.models import OperationLog, Track
from app.services.settings_service import DEFAULT_ORGANIZE_TEMPLATE, RuntimeSettings

logger = logging.getLogger(__name__)


class PathConflictError(FileExistsError):
    """Raised when organizing would collide with an existing different file."""


def _find_case_insensitive_child(parent: Path, name: str) -> Path:
    """Reuse an existing child directory matching `name` case-insensitively on Linux."""
    exact = parent / name
    if exact.exists():
        return exact
    if not parent.is_dir():
        return exact
    target_lower = name.lower()
    try:
        for entry in parent.iterdir():
            if entry.is_dir() and entry.name.lower() == target_lower:
                return entry
    except OSError:
        pass
    return exact


def _atomic_write_bytes(target: Path, data: bytes, suppress_fn: Optional[Callable[[Path], None]] = None) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    if suppress_fn:
        suppress_fn(target)
    tmp = target.parent / f".{target.name}.miufy.tmp"
    tmp.write_bytes(data)
    os.replace(tmp, target)


def _atomic_write_text(target: Path, text: str, suppress_fn: Optional[Callable[[Path], None]] = None) -> None:
    _atomic_write_bytes(target, text.encode("utf-8"), suppress_fn=suppress_fn)


@dataclass
class OrganizeResult:
    old_path: str
    new_path: str
    moved: bool
    applied_fields: list[str]
    sidecars_written: list[str]
    operation_log_id: Optional[str] = None


class Organizer:
    """Renders directory templates, writes sidecars, handles case-insensitive dirs, and moves atomically."""

    def __init__(self, db: Database, config: AppConfig, tag_engine: TagEngine) -> None:
        self.db = db
        self.config = config
        self.tag_engine = tag_engine

    def render_target_path(
        self,
        meta: TrackMetadata,
        ext: str,
        settings: RuntimeSettings,
        fallback_stem: str = "Unknown",
    ) -> Path:
        root = self.config.music_path
        clean_ext = ext.lstrip(".").lower() or "flac"

        raw_primary = primary_artist(meta.artist)
        raw_album_artist = (meta.album_artist or "").strip() or raw_primary or meta.artist
        raw_artist = format_artists(meta.artist) or raw_album_artist

        artist = sanitize_filename_segment(raw_artist, fallback="Unknown Artist")
        album_artist = sanitize_filename_segment(raw_album_artist, fallback=artist)
        album = sanitize_filename_segment(meta.album, fallback="Unknown Album")
        title = sanitize_filename_segment(meta.title, fallback=fallback_stem)
        year_raw = _extract_year(meta.year) or _extract_year(meta.date)
        year = sanitize_filename_segment(year_raw, fallback="") if year_raw else ""
        disc = sanitize_filename_segment(meta.disc_number, fallback="1") if meta.disc_number else "1"
        tn = _split_num_total(meta.track_number)[0]
        if tn.isdigit() and int(tn) > 0:
            track_num = f"{int(tn):02d}"
        elif tn and not tn.isdigit():
            track_num = sanitize_filename_segment(tn, fallback="")
        else:
            track_num = ""

        template = (settings.organize_template or DEFAULT_ORGANIZE_TEMPLATE).replace("\\", "/")
        rendered_template = template
        if not year:
            rendered_template = re.sub(r"[\[\(（【]\s*\{year\}\s*[\]\)）】]\s*", "", rendered_template)
            rendered_template = re.sub(r"\s*\{year\}\s*[-–—._]?\s*", "", rendered_template)
        if not track_num:
            rendered_template = re.sub(r"\{track\}\s*[-–—._]+\s*", "", rendered_template)
            rendered_template = re.sub(r"\s*\{track\}\s*", "", rendered_template)

        rendered = rendered_template.format(
            artist=artist,
            album_artist=album_artist,
            album=album,
            title=title,
            year=year,
            disc=disc,
            track=track_num,
            ext=clean_ext,
        )

        raw_parts = [p for p in rendered.split("/") if p.strip() and p not in (".", "..")]
        if not raw_parts:
            raw_parts = [
                album_artist,
                f"[{year}] {album}" if year else album,
                f"{track_num} - {title}.{clean_ext}" if track_num else f"{title}.{clean_ext}",
            ]

        # Walk segments while optionally reusing case-insensitive existing directories
        current = root
        for part in raw_parts[:-1]:
            safe_part = sanitize_filename_segment(part, fallback="Unknown")
            if settings.case_insensitive_dir_reuse:
                current = _find_case_insensitive_child(current, safe_part)
            else:
                current = current / safe_part

        filename = raw_parts[-1]
        if "." in filename:
            stem_part, ext_part = filename.rsplit(".", 1)
            safe_stem = sanitize_filename_segment(stem_part, fallback=fallback_stem)
            safe_name = f"{safe_stem}.{sanitize_filename_segment(ext_part, fallback=clean_ext, max_bytes=16)}"
        else:
            safe_name = f"{sanitize_filename_segment(filename, fallback=fallback_stem)}.{clean_ext}"

        target = current / safe_name
        # Enforce music root containment
        resolved = resolve_safe_path(target, [root])
        return resolved

    def write_sidecars(
        self,
        audio_path: Path,
        meta: TrackMetadata,
        cover_bytes: Optional[bytes],
        settings: RuntimeSettings,
        artist_image_bytes: Optional[bytes] = None,
        overwrite_existing: bool = False,
        suppress_fn: Optional[Callable[[Path], None]] = None,
    ) -> list[str]:
        written: list[str] = []
        album_dir = audio_path.parent

        # 1. Per-track sidecar LRC: {stem}.lrc
        if settings.write_sidecar_lrc and (meta.lyrics or "").strip():
            lrc_path = audio_path.with_suffix(".lrc")
            if overwrite_existing or not lrc_path.exists():
                _atomic_write_text(lrc_path, meta.lyrics.strip() + "\n", suppress_fn=suppress_fn)
                written.append(str(lrc_path))

        # 2. Album covers: cover.jpg & album.jpg
        if cover_bytes and (settings.write_album_cover_jpg or settings.write_album_jpg):
            img_bytes = cover_bytes
            ext = ".jpg"
            if settings.normalize_cover_to_jpeg:
                try:
                    img_bytes, _ = normalize_cover_bytes(cover_bytes, to_jpeg=True)
                except Exception as exc:
                    logger.warning("Cover JPEG normalization failed, writing raw bytes: %s", exc)
            if settings.write_album_cover_jpg:
                cover_path = album_dir / f"cover{ext}"
                if overwrite_existing or not cover_path.exists():
                    _atomic_write_bytes(cover_path, img_bytes, suppress_fn=suppress_fn)
                    written.append(str(cover_path))
            if settings.write_album_jpg:
                album_jpg = album_dir / f"album{ext}"
                if overwrite_existing or not album_jpg.exists():
                    _atomic_write_bytes(album_jpg, img_bytes, suppress_fn=suppress_fn)
                    written.append(str(album_jpg))

        # 3. Artist images (artist.jpg, cover.jpg, folder.jpg) inside artist directory
        if settings.write_artist_images and artist_image_bytes:
            # Expect album_dir == music_root / artist / album
            artist_dir = album_dir.parent
            if artist_dir != self.config.music_path and artist_dir != artist_dir.parent:
                try:
                    artist_dir.resolve().relative_to(self.config.music_path.resolve())
                    art_bytes, _ = (
                        normalize_cover_bytes(artist_image_bytes, to_jpeg=True)
                        if settings.normalize_cover_to_jpeg
                        else (artist_image_bytes, "image/jpeg")
                    )
                    for fname in ("artist.jpg", "cover.jpg", "folder.jpg"):
                        target = artist_dir / fname
                        if not target.exists():
                            _atomic_write_bytes(target, art_bytes, suppress_fn=suppress_fn)
                            written.append(str(target))
                except ValueError:
                    pass

        return written

    def move_audio_atomic(
        self,
        src: Path,
        dst: Path,
        suppress_fn: Optional[Callable[[Path], None]] = None,
    ) -> bool:
        src_r = src.resolve()
        dst_r = dst.resolve()
        if src_r == dst_r:
            return False

        # Handle case-only rename on case-insensitive filesystems (e.g. Windows)
        same_ci = str(src_r).lower() == str(dst_r).lower()
        if dst_r.exists() and not same_ci:
            raise PathConflictError(f"Target path already exists: {dst_r}")

        dst_r.parent.mkdir(parents=True, exist_ok=True)
        if suppress_fn:
            suppress_fn(src_r)
            suppress_fn(dst_r)

        if same_ci:
            tmp_rename = src_r.parent / f".{src_r.name}.miufy_case.tmp"
            os.replace(src_r, tmp_rename)
            os.replace(tmp_rename, dst_r)
        elif is_same_filesystem(src_r, dst_r):
            os.replace(src_r, dst_r)
        else:
            tmp_dst = dst_r.parent / f".{dst_r.name}.miufy.tmp"
            shutil.copy2(src_r, tmp_dst)
            if tmp_dst.stat().st_size != src_r.stat().st_size:
                tmp_dst.unlink(missing_ok=True)
                raise IOError(f"Cross-volume copy size mismatch: {src_r} -> {dst_r}")
            os.replace(tmp_dst, dst_r)
            # Move sibling LRC if present next to source
            old_lrc = src_r.with_suffix(".lrc")
            new_lrc = dst_r.with_suffix(".lrc")
            if old_lrc.is_file() and not new_lrc.exists():
                if suppress_fn:
                    suppress_fn(new_lrc)
                shutil.copy2(old_lrc, new_lrc)
                old_lrc.unlink(missing_ok=True)
            src_r.unlink()

        self._cleanup_empty_dirs(src_r.parent)
        return True

    def _cleanup_empty_dirs(self, start_dir: Path) -> None:
        roots = {r.resolve() for r in self.config.allowed_roots}
        curr = start_dir.resolve()
        while curr not in roots and curr != curr.parent:
            if not any(self._is_under(curr, r) for r in roots):
                break
            try:
                if any(curr.iterdir()):
                    break
                curr.rmdir()
                curr = curr.parent
            except OSError:
                break

    @staticmethod
    def _is_under(path: Path, root: Path) -> bool:
        try:
            path.relative_to(root)
            return True
        except ValueError:
            return False

    @staticmethod
    def compute_organized_fingerprint(path: Path, meta: TrackMetadata) -> str:
        stat = path.stat()
        raw = f"{path.resolve()}|{stat.st_size}|{stat.st_mtime_ns}|{meta.title}|{meta.artist}|{meta.album}"
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]

    async def organize_track(
        self,
        track_id: str,
        settings: RuntimeSettings,
        updates: Optional[TrackMetadata] = None,
        cover_bytes: Optional[bytes] = None,
        cover_mime: str = "image/jpeg",
        artist_image_bytes: Optional[bytes] = None,
        mode: WriteMode = "fill_missing",
        selected_fields: Optional[set[str]] = None,
        move_file: bool = True,
        batch_task_id: Optional[str] = None,
        scrape_status: str = "auto_done",
        suppress_fn: Optional[Callable[[Path], None]] = None,
    ) -> OrganizeResult:
        async with self.db.session_factory() as sess:
            track = await sess.get(Track, track_id)
            if track is None:
                raise ValueError(f"Track not found: {track_id}")
            old_path = Path(track.path)

        if not old_path.exists():
            raise FileNotFoundError(f"Audio file missing: {old_path}")

        applied_fields: list[str] = []
        before_meta: dict = {}
        after_meta: dict = {}
        before_cover_hash: Optional[str] = None
        after_cover_hash: Optional[str] = None

        if suppress_fn:
            suppress_fn(old_path)

        if updates is not None or cover_bytes is not None:
            meta_to_write = updates if updates is not None else TrackMetadata()
            write_res = self.tag_engine.write(
                old_path,
                meta_to_write,
                cover_bytes=cover_bytes,
                cover_mime=cover_mime,
                mode=mode,
                selected_fields=selected_fields,
                update_cover=cover_bytes is not None,
            )
            applied_fields = write_res.applied_fields
            before_meta = write_res.before_meta
            after_meta = write_res.after_meta
            before_cover_hash = write_res.before_cover_hash
            after_cover_hash = write_res.after_cover_hash

        # Re-read latest state for sidecars and path rendering
        latest = self.tag_engine.read(old_path, include_cover=True)
        final_meta = latest.metadata
        effective_cover = cover_bytes or latest.cover_bytes

        target_path = old_path
        moved = False
        if move_file:
            candidate_target = self.render_target_path(
                final_meta, old_path.suffix, settings, fallback_stem=old_path.stem
            )
            if candidate_target.resolve() != old_path.resolve():
                self.move_audio_atomic(old_path, candidate_target, suppress_fn=suppress_fn)
                target_path = candidate_target
                moved = True

        sidecars_written = self.write_sidecars(
            target_path,
            final_meta,
            effective_cover,
            settings,
            artist_image_bytes=artist_image_bytes,
            overwrite_existing=(mode == "overwrite_all"),
            suppress_fn=suppress_fn,
        )

        op_log_id: Optional[str] = None
        if applied_fields or moved:
            op = OperationLog(
                batch_task_id=batch_task_id,
                track_id=track_id,
                op_type="move" if moved and not applied_fields else "tag_write",
                old_path=str(old_path),
                new_path=str(target_path),
                before_meta_json=json.dumps(before_meta or final_meta.to_snapshot_dict(), ensure_ascii=False),
                after_meta_json=json.dumps(after_meta or final_meta.to_snapshot_dict(), ensure_ascii=False),
                before_cover_hash=before_cover_hash,
                after_cover_hash=after_cover_hash,
                created_at=time.time(),
            )
            async with self.db.session_factory() as sess:
                sess.add(op)
                await sess.commit()
                await sess.refresh(op)
                op_log_id = op.id

        # Update Track row
        stat = target_path.stat()
        rel_path = target_path.resolve().relative_to(self.config.music_path.resolve()).as_posix()
        async with self.db.session_factory() as sess:
            t = await sess.get(Track, track_id)
            if t is not None:
                t.path = str(target_path.resolve())
                t.rel_path = rel_path
                t.library_root = str(self.config.music_path.resolve())
                t.file_size = stat.st_size
                t.mtime_ns = stat.st_mtime_ns
                t.title = final_meta.title
                t.artist = final_meta.artist
                t.album = final_meta.album
                t.album_artist = final_meta.album_artist
                t.date = final_meta.date
                t.year = final_meta.year
                t.track_number = final_meta.track_number
                t.track_total = final_meta.track_total
                t.disc_number = final_meta.disc_number
                t.disc_total = final_meta.disc_total
                t.genre = final_meta.genre
                t.comment = final_meta.comment
                t.isrc = final_meta.isrc
                t.musicbrainz_recording_id = final_meta.musicbrainz_recording_id
                t.has_cover = final_meta.has_cover or any(
                    (target_path.parent / f).exists() for f in ("cover.jpg", "album.jpg")
                )
                t.has_embedded_lyrics = bool((final_meta.lyrics or "").strip())
                t.has_sidecar_lrc = target_path.with_suffix(".lrc").is_file()
                t.scrape_status = scrape_status
                t.organized_fingerprint = self.compute_organized_fingerprint(target_path, final_meta)
                if op_log_id:
                    t.last_op_id = op_log_id
                t.updated_at = time.time()
                await sess.commit()

        return OrganizeResult(
            old_path=str(old_path),
            new_path=str(target_path),
            moved=moved,
            applied_fields=applied_fields,
            sidecars_written=sidecars_written,
            operation_log_id=op_log_id,
        )
