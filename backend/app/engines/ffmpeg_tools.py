from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import shutil
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

from charset_normalizer import from_bytes

from app.config import AppConfig
from app.core.path_guard import find_root_for_path, resolve_safe_path, sanitize_filename_segment
from app.db import Database
from app.engines.scanner import LibraryScanner
from app.engines.tag_engine import TagEngine, TrackMetadata
from app.models import OperationLog, Track
from app.services.settings_service import RuntimeSettings
from app.services.trash_service import TrashService

logger = logging.getLogger(__name__)

TRANSCODE_PROFILES: dict[str, dict[str, Any]] = {
    "flac": {
        "id": "flac",
        "name": "FLAC 无损",
        "ext": ".flac",
        "args": ["-c:a", "flac", "-compression_level", "5"],
    },
    "mp3_320": {
        "id": "mp3_320",
        "name": "MP3 320 kbps",
        "ext": ".mp3",
        "args": ["-c:a", "libmp3lame", "-b:a", "320k"],
    },
    "m4a_aac": {
        "id": "m4a_aac",
        "name": "M4A (AAC 256 kbps)",
        "ext": ".m4a",
        "args": ["-c:a", "aac", "-b:a", "256k"],
    },
    "opus_192": {
        "id": "opus_192",
        "name": "Opus 192 kbps",
        "ext": ".opus",
        "args": ["-c:a", "libopus", "-b:a", "192k"],
    },
}

_WHOLE_DISC_EXTS = (".flac", ".ape", ".wav", ".wv", ".tta")
_FILE_RE = re.compile(r'^\s*FILE\s+(?:"([^"]+)"|(\S+))', re.IGNORECASE)
_TRACK_RE = re.compile(r"^\s*TRACK\s+(\d+)\s+AUDIO", re.IGNORECASE)
_INDEX01_RE = re.compile(r"^\s*INDEX\s+01\s+(\d+):(\d+):(\d+)", re.IGNORECASE)
_TITLE_RE = re.compile(r'^\s*TITLE\s+(?:"([^"]*)"|(.+))', re.IGNORECASE)
_PERFORMER_RE = re.compile(r'^\s*PERFORMER\s+(?:"([^"]*)"|(.+))', re.IGNORECASE)
_REM_GENRE_RE = re.compile(r'^\s*REM\s+GENRE\s+(?:"([^"]*)"|(.+))', re.IGNORECASE)
_REM_DATE_RE = re.compile(r'^\s*REM\s+DATE\s+(?:"([^"]*)"|(.+))', re.IGNORECASE)


@dataclass
class CueTrack:
    track_number: int
    title: str
    performer: str = ""
    start_sec: float = 0.0
    end_sec: Optional[float] = None


@dataclass
class CueSheet:
    cue_path: str
    encoding: str
    album: str = ""
    album_artist: str = ""
    genre: str = ""
    date: str = ""
    audio_file_ref: str = ""
    audio_path: Optional[str] = None
    tracks: list[CueTrack] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            **asdict(self),
            "audio_exists": bool(self.audio_path and Path(self.audio_path).is_file()),
            "track_count": len(self.tracks),
        }


def decode_cue_bytes(raw: bytes, encoding_override: str = "") -> tuple[str, str]:
    """Decode CUE bytes reliably across UTF-8, GB18030, Shift-JIS, Big5."""
    if encoding_override and encoding_override.strip():
        enc = encoding_override.strip()
        return raw.decode(enc, errors="replace"), enc

    if raw.startswith(b"\xef\xbb\xbf"):
        return raw.decode("utf-8-sig"), "utf-8-sig"
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16"), "utf-16"

    try:
        return raw.decode("utf-8"), "utf-8"
    except UnicodeDecodeError:
        pass

    # Try charset_normalizer first when it returns a trusted CJK/UTF encoding
    trusted_cjk = {"gb18030", "gbk", "gb2312", "cp936", "big5", "shift_jis", "cp932", "euc_jp", "utf_8", "utf-8"}
    best = from_bytes(raw).best()
    if best is not None and best.encoding:
        enc = best.encoding.lower()
        if enc in trusted_cjk:
            norm_enc = "gb18030" if enc in ("gb2312", "gbk", "cp936") else ("shift_jis" if enc == "cp932" else enc)
            try:
                return raw.decode(norm_enc), norm_enc
            except (UnicodeDecodeError, LookupError):
                pass

    # If charset_normalizer guessed an untrusted encoding (e.g. cp949 on short Shift-JIS),
    # probe Shift-JIS (when >=2 kana present), GB18030, and Big5 in order.
    for fallback in ("shift_jis", "gb18030", "big5"):
        try:
            decoded = raw.decode(fallback)
            if fallback == "shift_jis":
                kana = sum(1 for ch in decoded if "\u3040" <= ch <= "\u30ff")
                if kana < 2:
                    continue
            return decoded, fallback
        except (UnicodeDecodeError, LookupError):
            continue

    for fallback in ("gb18030", "shift_jis", "big5", "cp1252"):
        try:
            return raw.decode(fallback), fallback
        except (UnicodeDecodeError, LookupError):
            continue

    return raw.decode("utf-8", errors="replace"), "utf-8"


def _pick_group(match: re.Match[str]) -> str:
    return (match.group(1) if match.group(1) is not None else match.group(2) or "").strip()


def _resolve_cue_audio(cue_path: Path, file_ref: str, allowed_roots: list[Path]) -> Optional[Path]:
    parent = cue_path.parent
    # 1. Exact FILE reference inside allowed roots
    if file_ref:
        ref_name = Path(file_ref.replace("\\", "/")).name
        candidate = parent / ref_name
        try:
            safe = resolve_safe_path(candidate, allowed_roots)
            if safe.is_file():
                return safe
        except Exception:
            pass
        # Try same stem with lossless extensions
        stem = Path(ref_name).stem
        for ext in _WHOLE_DISC_EXTS:
            c2 = parent / f"{stem}{ext}"
            if c2.is_file():
                try:
                    return resolve_safe_path(c2, allowed_roots)
                except Exception:
                    pass

    # 2. Same stem as cue file
    for ext in _WHOLE_DISC_EXTS:
        c3 = cue_path.with_suffix(ext)
        if c3.is_file():
            try:
                return resolve_safe_path(c3, allowed_roots)
            except Exception:
                pass

    # 3. Single lossless audio file in same directory
    lossless_files = [
        p for p in parent.iterdir() if p.is_file() and p.suffix.lower() in _WHOLE_DISC_EXTS
    ]
    if len(lossless_files) == 1:
        try:
            return resolve_safe_path(lossless_files[0], allowed_roots)
        except Exception:
            pass

    return None


def parse_cue_file(
    cue_path: Path,
    allowed_roots: list[Path],
    encoding_override: str = "",
) -> CueSheet:
    raw = cue_path.read_bytes()
    text, encoding = decode_cue_bytes(raw, encoding_override=encoding_override)

    sheet = CueSheet(cue_path=str(cue_path.resolve()), encoding=encoding)
    current_track: Optional[CueTrack] = None

    for line in text.splitlines():
        m_file = _FILE_RE.match(line)
        if m_file and not sheet.audio_file_ref:
            sheet.audio_file_ref = _pick_group(m_file)
            continue

        m_track = _TRACK_RE.match(line)
        if m_track:
            if current_track is not None:
                sheet.tracks.append(current_track)
            current_track = CueTrack(track_number=int(m_track.group(1)), title="")
            continue

        m_idx = _INDEX01_RE.match(line)
        if m_idx and current_track is not None:
            mins = int(m_idx.group(1))
            secs = int(m_idx.group(2))
            frames = int(m_idx.group(3))
            current_track.start_sec = round(mins * 60 + secs + frames / 75.0, 3)
            continue

        m_title = _TITLE_RE.match(line)
        if m_title:
            val = _pick_group(m_title)
            if current_track is not None:
                current_track.title = val
            else:
                sheet.album = val
            continue

        m_perf = _PERFORMER_RE.match(line)
        if m_perf:
            val = _pick_group(m_perf)
            if current_track is not None:
                current_track.performer = val
            else:
                sheet.album_artist = val
            continue

        m_genre = _REM_GENRE_RE.match(line)
        if m_genre and current_track is None:
            sheet.genre = _pick_group(m_genre)
            continue

        m_date = _REM_DATE_RE.match(line)
        if m_date and current_track is None:
            sheet.date = _pick_group(m_date)
            continue

    if current_track is not None:
        sheet.tracks.append(current_track)

    # Compute track end times
    for i in range(len(sheet.tracks) - 1):
        sheet.tracks[i].end_sec = sheet.tracks[i + 1].start_sec

    audio_path = _resolve_cue_audio(cue_path.resolve(), sheet.audio_file_ref, allowed_roots)
    sheet.audio_path = str(audio_path) if audio_path is not None else None
    return sheet


class FFmpegTools:
    """Whole-disc CUE splitting and batch audio transcoding preserving metadata & cover."""

    def __init__(
        self,
        db: Database,
        config: AppConfig,
        tag_engine: TagEngine,
        scanner: LibraryScanner,
        trash_service: TrashService,
    ) -> None:
        self.db = db
        self.config = config
        self.tag_engine = tag_engine
        self.scanner = scanner
        self.trash_service = trash_service

    @staticmethod
    def list_profiles() -> list[dict[str, str]]:
        return [{"id": p["id"], "name": p["name"], "ext": p["ext"]} for p in TRANSCODE_PROFILES.values()]

    def scan_cue_sheets(self, settings: RuntimeSettings) -> list[dict[str, Any]]:
        results: list[dict[str, Any]] = []
        exclude_dirs_lower = {d.lower() for d in settings.exclude_dirs}
        allowed = self.config.allowed_roots
        for root in allowed:
            if not root.exists():
                continue
            for dirpath, dirnames, filenames in os.walk(root):
                dirnames[:] = [
                    d for d in dirnames if not d.startswith(".") and d.lower() not in exclude_dirs_lower
                ]
                dp = Path(dirpath)
                for fname in filenames:
                    if not fname.lower().endswith(".cue"):
                        continue
                    cue_path = dp / fname
                    try:
                        sheet = parse_cue_file(cue_path, allowed)
                        results.append(sheet.to_dict())
                    except Exception as exc:
                        logger.warning("Failed parsing CUE %s: %s", cue_path, exc)
        results.sort(key=lambda r: r["cue_path"])
        return results

    async def get_audio_duration_sec(self, path: Path) -> float:
        ffprobe = shutil.which("ffprobe")
        if ffprobe:
            proc = await asyncio.create_subprocess_exec(
                ffprobe,
                "-v",
                "error",
                "-show_entries",
                "format=duration",
                "-of",
                "json",
                str(path),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
            )
            stdout, _ = await proc.communicate()
            if proc.returncode == 0 and stdout:
                try:
                    data = json.loads(stdout.decode("utf-8", errors="ignore"))
                    return float((data.get("format") or {}).get("duration") or 0.0)
                except Exception:
                    pass
        try:
            res = await asyncio.to_thread(self.tag_engine.read, path, False)
            return res.tech.duration_ms / 1000.0
        except Exception:
            return 0.0

    def _find_folder_cover(self, folder: Path) -> tuple[Optional[bytes], str]:
        for fname in ("cover.jpg", "album.jpg", "folder.jpg", "cover.png", "album.png"):
            p = folder / fname
            if p.is_file():
                mime = "image/png" if p.suffix.lower() == ".png" else "image/jpeg"
                return p.read_bytes(), mime
        return None, "image/jpeg"

    async def split_cue_sheet(
        self,
        cue_path_str: str,
        settings: RuntimeSettings,
        target_format: str = "flac",
        trash_source: bool = True,
        encoding_override: str = "",
        batch_task_id: Optional[str] = None,
        suppress_fn: Optional[Callable[[Path], None]] = None,
        progress_cb: Optional[Callable[[int, int, str], None]] = None,
    ) -> dict[str, Any]:
        ffmpeg = shutil.which("ffmpeg")
        if not ffmpeg:
            raise RuntimeError("ffmpeg is not available on this system")
        profile = TRANSCODE_PROFILES.get(target_format)
        if not profile:
            raise ValueError(f"Unsupported target format: {target_format}")

        allowed = self.config.allowed_roots
        cue_path = resolve_safe_path(cue_path_str, allowed)
        if not cue_path.is_file():
            raise FileNotFoundError(f"CUE file not found: {cue_path}")

        sheet = parse_cue_file(cue_path, allowed, encoding_override=encoding_override)
        if not sheet.audio_path:
            raise FileNotFoundError(f"Referenced whole-disc audio not found for CUE: {cue_path}")
        audio_path = resolve_safe_path(sheet.audio_path, allowed)
        if not sheet.tracks:
            raise ValueError("CUE sheet contains no AUDIO tracks")

        total_dur = await self.get_audio_duration_sec(audio_path)
        if sheet.tracks[-1].end_sec is None and total_dur > 0:
            sheet.tracks[-1].end_sec = total_dur

        # Load cover from source embedded art or sidecar folder image
        cover_bytes: Optional[bytes] = None
        cover_mime = "image/jpeg"
        try:
            src_read = await asyncio.to_thread(self.tag_engine.read, audio_path, True)
            if src_read.cover_bytes:
                cover_bytes = src_read.cover_bytes
                cover_mime = src_read.cover_mime or "image/jpeg"
        except Exception:
            pass
        if cover_bytes is None:
            cover_bytes, cover_mime = self._find_folder_cover(cue_path.parent)

        root = find_root_for_path(audio_path, allowed)
        out_ext = profile["ext"]
        codec_args: list[str] = list(profile["args"])
        total = len(sheet.tracks)
        created_paths: list[str] = []

        # Track duplicate titles to avoid collisions
        seen_names: set[str] = set()
        for idx, tr in enumerate(sheet.tracks, start=1):
            artist = tr.performer or sheet.album_artist or "Unknown Artist"
            title = tr.title or f"Track {tr.track_number:02d}"
            safe_artist = sanitize_filename_segment(artist, fallback="Unknown Artist")
            safe_title = sanitize_filename_segment(title, fallback=f"Track {tr.track_number:02d}")
            fname = f"{safe_artist} - {safe_title}{out_ext}"
            if fname.lower() in seen_names:
                fname = f"{tr.track_number:02d} - {safe_artist} - {safe_title}{out_ext}"
            seen_names.add(fname.lower())
            out_path = cue_path.parent / fname
            tmp_path = cue_path.parent / f".{fname}.miufy.tmp{out_ext}"

            cmd = [ffmpeg, "-y", "-v", "error", "-i", str(audio_path), "-ss", f"{tr.start_sec:.3f}"]
            if tr.end_sec is not None and tr.end_sec > tr.start_sec:
                cmd += ["-to", f"{tr.end_sec:.3f}"]
            cmd += ["-vn", *codec_args, str(tmp_path)]

            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.PIPE,
            )
            _, stderr = await proc.communicate()
            if proc.returncode != 0 or not tmp_path.is_file() or tmp_path.stat().st_size == 0:
                tmp_path.unlink(missing_ok=True)
                err = stderr.decode("utf-8", errors="ignore").strip()
                raise RuntimeError(f"ffmpeg split failed on track {idx}: {err}")

            if suppress_fn:
                suppress_fn(out_path)
            os.replace(tmp_path, out_path)

            year_s = sheet.date[:4] if len(sheet.date) >= 4 and sheet.date[:4].isdigit() else ""
            meta = TrackMetadata(
                title=title,
                artist=artist,
                album=sheet.album,
                album_artist=sheet.album_artist or artist,
                date=sheet.date,
                year=year_s,
                track_number=str(tr.track_number),
                track_total=str(total),
                genre=sheet.genre,
            )
            await asyncio.to_thread(
                self.tag_engine.write,
                out_path,
                meta,
                cover_bytes=cover_bytes,
                cover_mime=cover_mime,
                mode="overwrite_all",
                update_cover=cover_bytes is not None,
            )
            await self.scanner.index_single_file(out_path, root, force=True)
            created_paths.append(str(out_path))
            if progress_cb:
                progress_cb(idx, total, f"已分轨 {idx}/{total}: {title}")

        trashed_sources: list[str] = []
        if trash_source:
            for src in (audio_path, cue_path):
                if src.is_file():
                    await self.trash_service.move_to_trash(
                        src,
                        reason="cue_source",
                        suppress_fn=suppress_fn,
                    )
                    trashed_sources.append(str(src))

        return {
            "ok": True,
            "cue_path": str(cue_path),
            "encoding": sheet.encoding,
            "created_count": len(created_paths),
            "created_paths": created_paths,
            "trashed_sources": trashed_sources,
        }

    async def transcode_tracks(
        self,
        track_ids: list[str],
        target_format: str,
        settings: RuntimeSettings,
        trash_source: bool = True,
        batch_task_id: Optional[str] = None,
        suppress_fn: Optional[Callable[[Path], None]] = None,
        progress_cb: Optional[Callable[[int, int, str], None]] = None,
    ) -> dict[str, Any]:
        ffmpeg = shutil.which("ffmpeg")
        if not ffmpeg:
            raise RuntimeError("ffmpeg is not available on this system")
        profile = TRANSCODE_PROFILES.get(target_format)
        if not profile:
            raise ValueError(f"Unsupported target format: {target_format}")

        target_ext: str = profile["ext"]
        codec_args: list[str] = list(profile["args"])
        total = len(track_ids)
        converted = 0
        skipped = 0
        errors: list[dict[str, str]] = []

        for idx, tid in enumerate(track_ids, start=1):
            try:
                async with self.db.session_factory() as sess:
                    track = await sess.get(Track, tid)
                    if track is None:
                        skipped += 1
                        continue
                    src = Path(track.path)

                if not src.is_file():
                    errors.append({"track_id": tid, "error": "Source file missing"})
                    continue
                if src.suffix.lower() == target_ext.lower():
                    skipped += 1
                    continue

                src_read = await asyncio.to_thread(self.tag_engine.read, src, True)
                dst = src.with_suffix(target_ext)
                if dst.exists():
                    dst = src.with_name(f"{src.stem} ({target_format}){target_ext}")
                tmp = dst.parent / f".{dst.name}.miufy.tmp{target_ext}"

                cmd = [ffmpeg, "-y", "-v", "error", "-i", str(src), "-vn", *codec_args, str(tmp)]
                proc = await asyncio.create_subprocess_exec(
                    *cmd,
                    stdout=asyncio.subprocess.DEVNULL,
                    stderr=asyncio.subprocess.PIPE,
                )
                _, stderr = await proc.communicate()
                if proc.returncode != 0 or not tmp.is_file() or tmp.stat().st_size == 0:
                    tmp.unlink(missing_ok=True)
                    err = stderr.decode("utf-8", errors="ignore").strip()
                    errors.append({"track_id": tid, "error": f"ffmpeg failed: {err}"})
                    continue

                await asyncio.to_thread(
                    self.tag_engine.write,
                    tmp,
                    src_read.metadata,
                    cover_bytes=src_read.cover_bytes,
                    cover_mime=src_read.cover_mime or "image/jpeg",
                    mode="overwrite_all",
                    update_cover=src_read.cover_bytes is not None,
                )

                if suppress_fn:
                    suppress_fn(dst)
                os.replace(tmp, dst)

                root = find_root_for_path(dst, self.config.allowed_roots)
                new_track = await self.scanner.index_single_file(dst, root, force=True)

                if trash_source:
                    await self.trash_service.move_to_trash(
                        src,
                        reason="transcode_source",
                        suppress_fn=suppress_fn,
                    )

                async with self.db.session_factory() as sess:
                    sess.add(
                        OperationLog(
                            batch_task_id=batch_task_id,
                            track_id=new_track.id if new_track else tid,
                            op_type="transcode",
                            old_path=str(src),
                            new_path=str(dst),
                            before_meta_json=json.dumps(src_read.metadata.to_snapshot_dict(), ensure_ascii=False),
                            after_meta_json=json.dumps(src_read.metadata.to_snapshot_dict(), ensure_ascii=False),
                            created_at=time.time(),
                        )
                    )
                    await sess.commit()
                converted += 1
            except Exception as exc:
                errors.append({"track_id": tid, "error": str(exc)})
            if progress_cb:
                progress_cb(idx, total, f"转码进度 {idx}/{total}")

        return {"total": total, "converted": converted, "skipped": skipped, "errors": errors}
