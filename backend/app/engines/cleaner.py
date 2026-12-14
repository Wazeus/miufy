from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import shutil
import time
from pathlib import Path
from typing import Any, Callable, Optional

from opencc import OpenCC
from sqlalchemy import select

from app.config import AppConfig
from app.core.path_guard import find_root_for_path, resolve_safe_path
from app.db import Database
from app.engines.organizer import Organizer
from app.engines.tag_engine import AUDIO_EXTENSIONS, TagEngine, TrackMetadata
from app.models import OperationLog, Track
from app.services.settings_service import RuntimeSettings
from app.services.trash_service import TrashService

logger = logging.getLogger(__name__)

OPENCC_MODES: dict[str, str] = {
    "t2s": "繁体转简体",
    "s2t": "简体转繁体",
    "tw2sp": "台湾繁体转大陆简体",
    "hk2s": "香港繁体转简体",
}

DEFAULT_CLEAN_FIELDS: list[str] = ["title", "artist", "album", "album_artist"]

CLEAN_PRESETS: list[dict[str, Any]] = [
    {
        "id": "strip_site_ads",
        "name": "去除网站与推广标签",
        "description": "移除 [MP3]、(www.xxx.com)、【无损】、 - 酷狗 等常见推广字符",
        "rules": [
            (r"[\(\[（【]\s*(?:www\.[^\)\]）】]+|mp3|flac|ape|wav|无损|高品质|sq|hq|320k|128k)\s*[\)\]）】]", ""),
            (r"\s*[-_]\s*(?:酷狗|网易云|qq音乐|酷我|咪咕|千千静听)\s*$", ""),
        ],
    },
    {
        "id": "normalize_whitespace",
        "name": "折叠多余空格与首尾空白",
        "description": "将连续空格/制表符压缩为单个空格并去除首尾空白",
        "rules": [
            (r"[ \t\u3000]+", " "),
            (r"^\s+|\s+$", ""),
        ],
    },
    {
        "id": "normalize_separators",
        "name": "规范化多歌手分隔符（原生多值 / 分号）",
        "description": "将 /、／、；、紧贴分号等统一为标准多歌手（写入原生多值标签，不支持的格式回退为 '; '，仅建议用于艺术家字段）",
        "rules": [
            (r"\s*[／|；]\s*", "; "),
            (r"\s*;\s*", "; "),
            (r"(?i)(?<!\bac)\s*/\s*(?!dc\b)", "; "),
        ],
    },
    {
        "id": "strip_track_prefix_in_title",
        "name": "去除标题前导编号",
        "description": "如将 '01. 青花' 或 '02 - 海阔天空' 清理为纯歌名",
        "rules": [
            (r"^\s*\d{1,3}\s*[-._、]\s*", ""),
        ],
    },
]

_PRESET_MAP = {p["id"]: p for p in CLEAN_PRESETS}

# Exclude middle dot (\u30fb) so Chinese names using '・' are never misclassified as Japanese.
_JP_KANA_RE = re.compile(
    r"[\u3041-\u3096\u309d-\u309f\u30a1-\u30fa\u30fd-\u30ff\u31f0-\u31ff\uff66-\uff9f]"
)
_JP_GENRE_RE = re.compile(
    r"(?:^|[\s/,;；、|])(?:j-?pop|j-?rock|j-?rap|j-?r&b|jpop|jrock|japanese|enka|anison|vocaloid)(?:$|[\s/,;；、|])"
    r"|日语|日語|日系|日本|演歌|アニソン",
    re.IGNORECASE,
)
# Japan-only Shinjitai / Kokuji absent from both GB2312 and Big5.
_JP_UNIQUE_KANJI = frozenset(
    "桜駅気図広絵黒読楽転伝仏県検権険験実焼払訳薬様譲辺込働辻峠枠凪雫榊笹畑歩戸嶋郷"
    "両満録涙聴闘売発抜浜変経軽蛍暁嬢浄畳乗剰鉄銭沢滝庁遅戻麺齢霊錬労酔穂髄済斎剤観勧厳"
    "賛釈獣処奨醸粋瀬斉摂専戦捜挿総騒増蔵臓対帯択単団弾鋳勅逓徳縄悩脳覇拝廃髪晩毎黙揺謡"
    "頼覧猟緑塁隷暦歴"
)


def is_japanese_text(
    text: str,
    *,
    min_kana: int = 1,
    check_jp_kanji: bool = True,
) -> bool:
    if not text:
        return False
    if len(_JP_KANA_RE.findall(text)) >= min_kana:
        return True
    if check_jp_kanji and any(ch in _JP_UNIQUE_KANJI for ch in text):
        return True
    return False


def is_japanese_track_meta(
    *,
    title: str = "",
    artist: str = "",
    album: str = "",
    album_artist: str = "",
    genre: str = "",
    rel_path: str = "",
) -> bool:
    if genre and _JP_GENRE_RE.search(genre):
        return True
    combined = f"{title} {artist} {album} {album_artist} {rel_path}"
    return is_japanese_text(combined, min_kana=1, check_jp_kanji=True)


def is_japanese_lyrics(lyrics: str) -> bool:
    if not lyrics:
        return False
    return len(_JP_KANA_RE.findall(lyrics)) >= 5


class LibraryCleaner:
    """OpenCC conversion, regex dirty-tag cleaning, and Linux case-insensitive dir merger."""

    def __init__(
        self,
        db: Database,
        config: AppConfig,
        tag_engine: TagEngine,
        organizer: Organizer,
        trash_service: TrashService,
    ) -> None:
        self.db = db
        self.config = config
        self.tag_engine = tag_engine
        self.organizer = organizer
        self.trash_service = trash_service

    async def _load_tracks_for_scope(self, track_ids: Optional[list[str]] = None) -> list[Track]:
        async with self.db.session_factory() as sess:
            if track_ids:
                unique_ids = list(dict.fromkeys(track_ids))
                rows: list[Track] = []
                for i in range(0, len(unique_ids), 500):
                    chunk = unique_ids[i : i + 500]
                    part = (await sess.execute(select(Track).where(Track.id.in_(chunk)))).scalars().all()
                    rows.extend(part)
                return rows
            rows = (await sess.execute(select(Track))).scalars().all()
            return list(rows)

    @staticmethod
    def _track_snapshots(tracks: list[Track]) -> list[dict[str, Any]]:
        return [
            {
                "id": t.id,
                "path": t.path,
                "rel_path": t.rel_path,
                "title": t.title,
                "artist": t.artist,
                "album": t.album,
                "album_artist": t.album_artist,
                "genre": t.genre,
                "comment": t.comment,
                "has_embedded_lyrics": bool(t.has_embedded_lyrics),
                "has_sidecar_lrc": bool(t.has_sidecar_lrc),
            }
            for t in tracks
        ]

    def _read_track_lyrics(self, path: Path, *, has_sidecar_lrc: bool, has_embedded_lyrics: bool) -> str:
        lrc_path = path.with_suffix(".lrc")
        if (has_sidecar_lrc or lrc_path.is_file()) and lrc_path.is_file():
            try:
                return lrc_path.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                return ""
        if has_embedded_lyrics and path.is_file():
            try:
                return self.tag_engine.read(path, include_cover=False).metadata.lyrics
            except Exception:
                return ""
        return ""

    def _apply_transform_preview(
        self,
        tracks: list[dict[str, Any]],
        fields: list[str],
        transform_fn: Callable[[str], str],
        *,
        skip_japanese: bool = False,
    ) -> list[dict[str, Any]]:
        valid_fields = [f for f in fields if f in ("title", "artist", "album", "album_artist", "genre", "comment", "lyrics")]
        check_lyrics = "lyrics" in valid_fields
        results: list[dict[str, Any]] = []

        for t in tracks:
            if skip_japanese and is_japanese_track_meta(
                title=str(t.get("title", "") or ""),
                artist=str(t.get("artist", "") or ""),
                album=str(t.get("album", "") or ""),
                album_artist=str(t.get("album_artist", "") or ""),
                genre=str(t.get("genre", "") or ""),
                rel_path=str(t.get("rel_path", "") or ""),
            ):
                continue

            lyrics_loaded = False
            lyrics_val = ""
            if check_lyrics and (t["has_embedded_lyrics"] or t["has_sidecar_lrc"]):
                lyrics_val = self._read_track_lyrics(
                    Path(t["path"]),
                    has_sidecar_lrc=bool(t["has_sidecar_lrc"]),
                    has_embedded_lyrics=bool(t["has_embedded_lyrics"]),
                )
                lyrics_loaded = True

            changes: list[dict[str, str]] = []
            for fld in valid_fields:
                old_val = lyrics_val if fld == "lyrics" else str(t.get(fld, "") or "")
                if not old_val:
                    continue
                new_val = transform_fn(old_val)
                if new_val != old_val:
                    changes.append(
                        {
                            "field": fld,
                            "before": old_val[:200] if fld == "lyrics" else old_val,
                            "after": new_val[:200] if fld == "lyrics" else new_val,
                        }
                    )
            if changes:
                if skip_japanese:
                    if not lyrics_loaded and (t["has_embedded_lyrics"] or t["has_sidecar_lrc"]):
                        lyrics_val = self._read_track_lyrics(
                            Path(t["path"]),
                            has_sidecar_lrc=bool(t["has_sidecar_lrc"]),
                            has_embedded_lyrics=bool(t["has_embedded_lyrics"]),
                        )
                    if is_japanese_lyrics(lyrics_val):
                        continue
                results.append(
                    {
                        "track_id": t["id"],
                        "rel_path": t["rel_path"],
                        "changes": changes,
                    }
                )
        return results

    def _transform_single_track_io(
        self,
        path: Path,
        valid_fields: list[str],
        transform_fn: Callable[[str], str],
        settings: RuntimeSettings,
        suppress_fn: Optional[Callable[[Path], None]] = None,
        rel_path: str = "",
        skip_japanese: bool = False,
    ) -> Optional[tuple[Any, Any]]:
        if not path.is_file():
            return None
        cur = self.tag_engine.read(path, include_cover=False).metadata
        if skip_japanese:
            if is_japanese_track_meta(
                title=cur.title,
                artist=cur.artist,
                album=cur.album,
                album_artist=cur.album_artist,
                genre=cur.genre,
                rel_path=rel_path,
            ):
                return None
            cur_lyrics = (cur.lyrics or "").strip()
            if not cur_lyrics and path.with_suffix(".lrc").is_file():
                try:
                    cur_lyrics = path.with_suffix(".lrc").read_text(encoding="utf-8", errors="ignore").strip()
                except OSError:
                    cur_lyrics = ""
            if is_japanese_lyrics(cur_lyrics):
                return None

        updates_dict: dict[str, str] = {}
        selected: set[str] = set()
        for fld in valid_fields:
            old_val = str(getattr(cur, fld, "") or "")
            if not old_val:
                continue
            new_val = transform_fn(old_val)
            if new_val != old_val:
                updates_dict[fld] = new_val
                selected.add(fld)
        if not selected:
            return None

        if suppress_fn:
            suppress_fn(path)
        write_res = self.tag_engine.write(
            path,
            TrackMetadata.from_dict(updates_dict),
            mode="overwrite_selected",
            selected_fields=selected,
            update_cover=False,
        )
        if "lyrics" in selected and settings.write_sidecar_lrc:
            self.organizer.write_sidecars(
                path,
                TrackMetadata.from_dict(write_res.after_meta),
                cover_bytes=None,
                settings=settings,
                overwrite_existing=True,
                suppress_fn=suppress_fn,
            )
        return write_res, path.stat()

    async def _apply_transform_execute(
        self,
        tracks: list[Track],
        fields: list[str],
        transform_fn: Callable[[str], str],
        settings: RuntimeSettings,
        batch_task_id: Optional[str] = None,
        suppress_fn: Optional[Callable[[Path], None]] = None,
        skip_japanese: bool = False,
    ) -> dict[str, Any]:
        valid_fields = [f for f in fields if f in ("title", "artist", "album", "album_artist", "genre", "comment", "lyrics")]
        updated = 0
        errors: list[dict[str, str]] = []

        for t in tracks:
            if skip_japanese and is_japanese_track_meta(
                title=t.title,
                artist=t.artist,
                album=t.album,
                album_artist=t.album_artist,
                genre=t.genre,
                rel_path=t.rel_path,
            ):
                continue
            path = Path(t.path)
            try:
                outcome = await asyncio.to_thread(
                    self._transform_single_track_io,
                    path,
                    valid_fields,
                    transform_fn,
                    settings,
                    suppress_fn,
                    t.rel_path,
                    skip_japanese,
                )
                if outcome is None:
                    continue
                write_res, stat = outcome
                after = write_res.after_meta
                async with self.db.session_factory() as sess:
                    sess.add(
                        OperationLog(
                            batch_task_id=batch_task_id,
                            track_id=t.id,
                            op_type="clean",
                            old_path=str(path),
                            new_path=str(path),
                            before_meta_json=json.dumps(write_res.before_meta, ensure_ascii=False),
                            after_meta_json=json.dumps(after, ensure_ascii=False),
                            before_cover_hash=write_res.before_cover_hash,
                            after_cover_hash=write_res.after_cover_hash,
                            created_at=time.time(),
                        )
                    )
                    row = await sess.get(Track, t.id)
                    if row is not None:
                        for fld in ("title", "artist", "album", "album_artist", "genre", "comment"):
                            setattr(row, fld, str(after.get(fld, "") or ""))
                        row.has_embedded_lyrics = bool(str(after.get("lyrics", "") or "").strip())
                        row.has_sidecar_lrc = path.with_suffix(".lrc").is_file()
                        row.file_size = stat.st_size
                        row.mtime_ns = stat.st_mtime_ns
                        row.updated_at = time.time()
                    await sess.commit()
                updated += 1
            except Exception as exc:
                errors.append({"track_id": t.id, "error": str(exc)})

        return {"total": len(tracks), "updated": updated, "errors": errors}

    # ---------------- OpenCC ----------------
    async def preview_opencc(
        self,
        track_ids: Optional[list[str]],
        mode: str = "t2s",
        fields: Optional[list[str]] = None,
        skip_japanese: bool = True,
    ) -> list[dict[str, Any]]:
        if mode not in OPENCC_MODES:
            raise ValueError(f"Unsupported OpenCC mode: {mode}")
        converter = OpenCC(mode)
        tracks = await self._load_tracks_for_scope(track_ids)
        snapshots = self._track_snapshots(tracks)
        return await asyncio.to_thread(
            self._apply_transform_preview,
            snapshots,
            fields or DEFAULT_CLEAN_FIELDS,
            converter.convert,
            skip_japanese=skip_japanese,
        )

    async def execute_opencc(
        self,
        track_ids: Optional[list[str]],
        mode: str,
        fields: Optional[list[str]],
        settings: RuntimeSettings,
        batch_task_id: Optional[str] = None,
        suppress_fn: Optional[Callable[[Path], None]] = None,
        skip_japanese: bool = True,
    ) -> dict[str, Any]:
        if mode not in OPENCC_MODES:
            raise ValueError(f"Unsupported OpenCC mode: {mode}")
        converter = OpenCC(mode)
        tracks = await self._load_tracks_for_scope(track_ids)
        return await self._apply_transform_execute(
            tracks,
            fields or DEFAULT_CLEAN_FIELDS,
            converter.convert,
            settings=settings,
            batch_task_id=batch_task_id,
            suppress_fn=suppress_fn,
            skip_japanese=skip_japanese,
        )

    # ---------------- Regex Cleaning ----------------
    @staticmethod
    def _compile_regex_rules(
        preset_ids: list[str],
        custom_pattern: str = "",
        custom_replacement: str = "",
    ) -> list[tuple[re.Pattern[str], str]]:
        compiled: list[tuple[re.Pattern[str], str]] = []
        for pid in preset_ids:
            preset = _PRESET_MAP.get(pid)
            if not preset:
                continue
            for pat, repl in preset["rules"]:
                compiled.append((re.compile(pat, re.IGNORECASE | re.MULTILINE), repl))
        if custom_pattern:
            try:
                compiled.append((re.compile(custom_pattern, re.IGNORECASE | re.MULTILINE), custom_replacement))
            except re.error as exc:
                raise ValueError(f"Invalid regex pattern: {exc}")
        return compiled

    async def preview_regex(
        self,
        track_ids: Optional[list[str]],
        preset_ids: list[str],
        custom_pattern: str = "",
        custom_replacement: str = "",
        fields: Optional[list[str]] = None,
    ) -> list[dict[str, Any]]:
        rules = self._compile_regex_rules(preset_ids, custom_pattern, custom_replacement)
        if not rules:
            return []

        def _apply(val: str) -> str:
            out = val
            for pat, repl in rules:
                out = pat.sub(repl, out)
            return out.strip()

        tracks = await self._load_tracks_for_scope(track_ids)
        snapshots = self._track_snapshots(tracks)
        return await asyncio.to_thread(
            self._apply_transform_preview,
            snapshots,
            fields or DEFAULT_CLEAN_FIELDS,
            _apply,
        )

    async def execute_regex(
        self,
        track_ids: Optional[list[str]],
        preset_ids: list[str],
        custom_pattern: str,
        custom_replacement: str,
        fields: Optional[list[str]],
        settings: RuntimeSettings,
        batch_task_id: Optional[str] = None,
        suppress_fn: Optional[Callable[[Path], None]] = None,
    ) -> dict[str, Any]:
        rules = self._compile_regex_rules(preset_ids, custom_pattern, custom_replacement)
        if not rules:
            return {"total": 0, "updated": 0, "errors": []}

        def _apply(val: str) -> str:
            out = val
            for pat, repl in rules:
                out = pat.sub(repl, out)
            return out.strip()

        tracks = await self._load_tracks_for_scope(track_ids)
        return await self._apply_transform_execute(
            tracks,
            fields or DEFAULT_CLEAN_FIELDS,
            _apply,
            settings=settings,
            batch_task_id=batch_task_id,
            suppress_fn=suppress_fn,
        )

    # ---------------- Case-Insensitive Directory Conflicts ----------------
    @staticmethod
    def _dir_stats(dir_path: Path) -> tuple[int, int]:
        count = 0
        total_size = 0
        for dp, _dn, fns in os.walk(dir_path):
            for fn in fns:
                fp = Path(dp) / fn
                if fp.suffix.lower() in AUDIO_EXTENSIONS:
                    count += 1
                try:
                    total_size += fp.stat().st_size
                except OSError:
                    pass
        return count, total_size

    def _scan_parent_for_conflicts(
        self,
        parent: Path,
        music_root: Path,
        exclude_dirs_lower: set[str],
        level: str,
    ) -> list[dict[str, Any]]:
        groups: dict[str, list[str]] = {}
        try:
            with os.scandir(parent) as it:
                for entry in it:
                    if not entry.is_dir(follow_symlinks=False):
                        continue
                    if entry.name.startswith(".") or entry.name.lower() in exclude_dirs_lower:
                        continue
                    groups.setdefault(entry.name.lower(), []).append(entry.name)
        except OSError:
            return []

        conflicts: list[dict[str, Any]] = []
        for low_key, names in sorted(groups.items()):
            if len(names) < 2:
                continue
            variants = []
            for nm in sorted(names):
                p = parent / nm
                cnt, sz = self._dir_stats(p)
                variants.append({"name": nm, "path": str(p), "track_count": cnt, "total_size": sz})
            variants_sorted = sorted(variants, key=lambda v: (-v["track_count"], v["name"]))
            rel_parent = ""
            try:
                rel_parent = parent.resolve().relative_to(music_root.resolve()).as_posix()
                if rel_parent == ".":
                    rel_parent = ""
            except ValueError:
                rel_parent = ""
            conflicts.append(
                {
                    "group_id": f"{rel_parent}::{low_key}",
                    "parent_dir": str(parent),
                    "rel_parent": rel_parent,
                    "level": level,
                    "variants": variants,
                    "recommended_target": variants_sorted[0]["name"],
                }
            )
        return conflicts

    def detect_case_conflicts(self, settings: RuntimeSettings) -> list[dict[str, Any]]:
        music_root = self.config.music_path.resolve()
        if not music_root.is_dir():
            return []
        exclude_dirs_lower = {d.lower() for d in settings.exclude_dirs}
        results = self._scan_parent_for_conflicts(music_root, music_root, exclude_dirs_lower, level="artist")
        try:
            with os.scandir(music_root) as it:
                for entry in it:
                    if not entry.is_dir(follow_symlinks=False):
                        continue
                    if entry.name.startswith(".") or entry.name.lower() in exclude_dirs_lower:
                        continue
                    results.extend(
                        self._scan_parent_for_conflicts(
                            Path(entry.path), music_root, exclude_dirs_lower, level="album"
                        )
                    )
        except OSError:
            pass
        return results

    async def merge_case_conflict(
        self,
        parent_dir: str,
        source_names: list[str],
        target_name: str,
        suppress_fn: Optional[Callable[[Path], None]] = None,
    ) -> dict[str, Any]:
        music_root = self.config.music_path.resolve()
        parent = resolve_safe_path(parent_dir, [music_root])
        target_dir = resolve_safe_path(parent / target_name, [music_root])
        target_dir.mkdir(parents=True, exist_ok=True)

        moved_files = 0
        trashed_conflicts = 0
        sidecars_merged = 0
        errors: list[str] = []

        for sname in source_names:
            if sname == target_name:
                continue
            src_dir = resolve_safe_path(parent / sname, [music_root])
            if not src_dir.is_dir():
                continue

            for dirpath, _dirnames, filenames in os.walk(src_dir, topdown=True):
                dp = Path(dirpath)
                rel_sub = dp.relative_to(src_dir)
                dst_sub = target_dir / rel_sub
                dst_sub.mkdir(parents=True, exist_ok=True)

                for fname in filenames:
                    src_file = dp / fname
                    dst_file = dst_sub / fname
                    try:
                        if src_file.suffix.lower() in AUDIO_EXTENSIONS:
                            if dst_file.exists():
                                await self.trash_service.move_to_trash(
                                    src_file,
                                    reason="merge_conflict",
                                    suppress_fn=suppress_fn,
                                )
                                trashed_conflicts += 1
                            else:
                                self.organizer.move_audio_atomic(src_file, dst_file, suppress_fn=suppress_fn)
                                await self._update_track_path_after_move(src_file, dst_file)
                                moved_files += 1
                        else:
                            # Sidecar files (.lrc, cover.jpg, album.jpg, artist.jpg, folder.jpg)
                            if not dst_file.exists():
                                if suppress_fn:
                                    suppress_fn(dst_file)
                                shutil.move(str(src_file), str(dst_file))
                                sidecars_merged += 1
                            else:
                                src_file.unlink(missing_ok=True)
                    except Exception as exc:
                        errors.append(f"{src_file}: {exc}")

            # Clean up emptied source directory tree
            for dirpath, _dirnames, _filenames in os.walk(src_dir, topdown=False):
                dp = Path(dirpath)
                try:
                    if not any(dp.iterdir()):
                        dp.rmdir()
                except OSError:
                    pass

        return {
            "ok": True,
            "target_dir": str(target_dir),
            "moved_files": moved_files,
            "trashed_conflicts": trashed_conflicts,
            "sidecars_merged": sidecars_merged,
            "errors": errors,
        }

    async def _update_track_path_after_move(self, old_path: Path, new_path: Path) -> None:
        old_s = str(old_path.resolve())
        new_r = new_path.resolve()
        try:
            root = find_root_for_path(new_r, self.config.allowed_roots)
            rel_p = new_r.relative_to(root).as_posix()
        except Exception:
            rel_p = new_r.name

        async with self.db.session_factory() as sess:
            res = await sess.execute(select(Track).where(Track.path == old_s))
            t = res.scalar_one_or_none()
            if t is not None:
                t.path = str(new_r)
                t.rel_path = rel_p
                t.updated_at = time.time()
                sess.add(
                    OperationLog(
                        track_id=t.id,
                        op_type="move",
                        old_path=old_s,
                        new_path=str(new_r),
                        before_meta_json="{}",
                        after_meta_json="{}",
                        created_at=time.time(),
                    )
                )
                await sess.commit()
