from __future__ import annotations

import base64
import hashlib
import io
import logging
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Literal, Optional

import mutagen
from mutagen.apev2 import APEBinaryValue, APEv2, APEValue, TEXT as APE_TEXT
from mutagen.asf import ASF, ASFUnicodeAttribute
from mutagen.flac import FLAC, Picture
from mutagen.id3 import APIC, ID3, TALB, TCON, TDRC, TIT2, TPE1, TPE2, TPOS, TRCK, TSRC, USLT, COMM, TXXX
from mutagen.mp3 import MP3
from mutagen.mp4 import MP4, MP4Cover, MP4FreeForm
from mutagen.oggopus import OggOpus
from mutagen.oggvorbis import OggVorbis
from PIL import Image

logger = logging.getLogger(__name__)

AUDIO_EXTENSIONS: set[str] = {
    ".flac",
    ".mp3",
    ".m4a",
    ".mp4",
    ".ogg",
    ".opus",
    ".ape",
    ".wv",
    ".mpc",
    ".wav",
    ".aiff",
    ".aif",
    ".wma",
    ".dsf",
    ".dff",
}

LOSSLESS_EXTENSIONS: set[str] = {".flac", ".ape", ".wav", ".aiff", ".aif", ".wv", ".dsf", ".dff"}

WriteMode = Literal["fill_missing", "overwrite_selected", "overwrite_all"]

CORE_META_FIELDS: tuple[str, ...] = (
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
    "lyrics",
    "comment",
    "isrc",
    "musicbrainz_recording_id",
)


@dataclass
class TrackMetadata:
    title: str = ""
    artist: str = ""
    album: str = ""
    album_artist: str = ""
    date: str = ""
    year: str = ""
    track_number: str = ""
    track_total: str = ""
    disc_number: str = ""
    disc_total: str = ""
    genre: str = ""
    lyrics: str = ""
    comment: str = ""
    isrc: str = ""
    musicbrainz_recording_id: str = ""
    has_cover: bool = False
    cover_mime: str = ""

    def to_snapshot_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> TrackMetadata:
        valid = {f: str(data.get(f, "") or "") for f in CORE_META_FIELDS}
        return cls(
            **valid,
            has_cover=bool(data.get("has_cover", False)),
            cover_mime=str(data.get("cover_mime", "") or ""),
        )


@dataclass
class AudioTechInfo:
    format: str = ""
    duration_ms: int = 0
    bitrate_kbps: int = 0
    sample_rate_hz: int = 0
    bit_depth: int = 0
    channels: int = 0
    lossless: bool = False
    file_size: int = 0


@dataclass
class FilenameClues:
    artist: str = ""
    title: str = ""
    album: str = ""
    track_number: str = ""


@dataclass
class TagReadResult:
    metadata: TrackMetadata
    tech: AudioTechInfo
    cover_bytes: Optional[bytes] = None
    cover_mime: str = ""
    artist_multivalue_packed: bool = False
    album_artist_multivalue_packed: bool = False


@dataclass
class TagWriteResult:
    before_meta: dict[str, Any]
    after_meta: dict[str, Any]
    before_cover_hash: Optional[str]
    after_cover_hash: Optional[str]
    applied_fields: list[str] = field(default_factory=list)


_TRACK_PREFIX_RE = re.compile(r"^\s*(?:CD\s*\d+\s*[-_.]?\s*)?(\d{1,3})\s*[-_.\s]+(.+)$", re.IGNORECASE)
_ARTIST_TITLE_RE = re.compile(r"^\s*(.+?)\s*[-–—]\s*(.+?)\s*$")
_GENERIC_DIRS = {"music", "inbox", "downloads", "download", "temp", "tmp", "unknown", "flac", "mp3", "audio"}


ARTIST_FALLBACK_SEP = "; "
_PROTECTED_ARTIST_NAMES = {"ac/dc", "s/mileage", "n/a", "22/7", "f/a", "m/a/r/r/s"}
_SEMICOLON_SPLIT_RE = re.compile(r"\s*[;；]\s*")
_SLASH_SPLIT_RE = re.compile(r"\s*[/／]\s*")
_YEAR_PREFIX_RE = re.compile(r"^\s*[\[\(]\s*(?:19|20)\d{2}\s*[\]\)]\s*")


def _coerce_str_items(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, (bytes, bytearray)):
        text = bytes(value).decode("utf-8", errors="ignore")
        return text.split("\x00")
    if isinstance(value, str):
        return value.split("\x00")
    if isinstance(value, (list, tuple)):
        out: list[str] = []
        for item in value:
            out.extend(_coerce_str_items(item))
        return out
    try:
        items = list(value)
    except TypeError:
        return str(value).split("\x00")
    out = []
    for item in items:
        out.extend(_coerce_str_items(item))
    return out


def split_artists(value: Any) -> list[str]:
    """Split single- or multi-valued artist field into deduplicated artist names."""
    parts: list[str] = []
    seen: set[str] = set()
    for raw in _coerce_str_items(value):
        for semi_seg in _SEMICOLON_SPLIT_RE.split(raw.strip()):
            seg = semi_seg.strip()
            if not seg:
                continue
            if seg.lower() in _PROTECTED_ARTIST_NAMES:
                candidates = [seg]
            else:
                candidates = [c.strip() for c in _SLASH_SPLIT_RE.split(seg) if c.strip()]
            for name in candidates:
                if name and name not in seen:
                    seen.add(name)
                    parts.append(name)
    return parts


def format_artists(artists: Any, sep: str = ARTIST_FALLBACK_SEP) -> str:
    """Format single- or multi-valued artists using the canonical fallback separator."""
    return sep.join(split_artists(artists))


def primary_artist(value: Any) -> str:
    """Return the first artist name from a single- or multi-valued artist field."""
    parts = split_artists(value)
    return parts[0] if parts else ""


def _join_multi_str(val: Any, sep: str = ARTIST_FALLBACK_SEP) -> str:
    parts = [p.strip() for p in _coerce_str_items(val) if p.strip()]
    if not parts:
        return ""
    if len(parts) == 1:
        return parts[0]
    return sep.join(parts)


def _first_str(val: Any) -> str:
    if val is None:
        return ""
    if isinstance(val, (list, tuple)):
        return str(val[0]).strip() if val else ""
    return str(val).strip()


def _extract_year(date_str: str) -> str:
    m = re.search(r"\b(19\d{2}|20\d{2})\b", date_str or "")
    return m.group(1) if m else ""


def _split_num_total(val: str) -> tuple[str, str]:
    s = (val or "").strip()
    if "/" in s:
        a, b = s.split("/", 1)
        return a.strip(), b.strip()
    return s, ""


def _join_num_total(num: str, total: str) -> str:
    n = (num or "").strip()
    t = (total or "").strip()
    if n and t:
        return f"{n}/{t}"
    return n


def parse_filename_clues(path: Path) -> FilenameClues:
    """Extract artist, title, album, and track number hints from path."""
    stem = path.stem.strip()
    track_no = ""
    artist = ""
    title = stem
    album = ""

    m_num = _TRACK_PREFIX_RE.match(stem)
    if m_num and not _ARTIST_TITLE_RE.match(stem):
        # Avoid stripping numbers that look like song titles unless clear separator
        pass
    elif m_num:
        candidate_num = m_num.group(1)
        rest = m_num.group(2).strip()
        if int(candidate_num) <= 200 and rest:
            track_no = str(int(candidate_num))
            stem = rest
            title = rest

    m_at = _ARTIST_TITLE_RE.match(stem)
    if m_at:
        artist = m_at.group(1).strip()
        title = m_at.group(2).strip()

    parent = path.parent.name.strip()
    grandparent = path.parent.parent.name.strip() if path.parent.parent != path.parent else ""
    if parent and parent.lower() not in _GENERIC_DIRS:
        album = _YEAR_PREFIX_RE.sub("", parent).strip() or parent
    if not artist and grandparent and grandparent.lower() not in _GENERIC_DIRS:
        artist = grandparent

    return FilenameClues(artist=artist, title=title, album=album, track_number=track_no)


def normalize_cover_bytes(raw_bytes: bytes, to_jpeg: bool = True, max_side: int = 1600) -> tuple[bytes, str]:
    """Normalize cover image bytes and optionally convert to high-quality JPEG."""
    with Image.open(io.BytesIO(raw_bytes)) as img:
        mime = f"image/{(img.format or 'JPEG').lower()}"
        if mime == "image/jpg":
            mime = "image/jpeg"
        w, h = img.size
        needs_resize = max(w, h) > max_side
        if not to_jpeg and not needs_resize:
            return raw_bytes, mime

        if img.mode not in ("RGB", "L"):
            rgb = Image.new("RGB", img.size, (255, 255, 255))
            if img.mode == "RGBA" or "transparency" in img.info:
                rgba = img.convert("RGBA")
                rgb.paste(rgba, mask=rgba.split()[-1])
            else:
                rgb = img.convert("RGB")
            img = rgb
        elif img.mode == "L":
            img = img.convert("RGB")

        if needs_resize:
            img.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)

        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=92, optimize=True)
        return buf.getvalue(), "image/jpeg"


def cache_cover_bytes(cover_cache_dir: Path, cover_bytes: Optional[bytes]) -> Optional[str]:
    """Store cover bytes content-addressed by SHA-256 and return the hash."""
    if not cover_bytes:
        return None
    cover_cache_dir.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256(cover_bytes).hexdigest()
    target = cover_cache_dir / digest
    if not target.exists():
        tmp = cover_cache_dir / f".{digest}.tmp"
        tmp.write_bytes(cover_bytes)
        tmp.replace(target)
    return digest


def load_cached_cover(cover_cache_dir: Path, cover_hash: Optional[str]) -> Optional[bytes]:
    if not cover_hash or not re.fullmatch(r"[0-9a-f]{64}", cover_hash):
        return None
    target = cover_cache_dir / cover_hash
    return target.read_bytes() if target.exists() else None


class TagEngine:
    """Unified multi-format audio metadata reader and writer powered by mutagen."""

    def __init__(self, cover_cache_dir: Optional[Path] = None) -> None:
        self.cover_cache_dir = cover_cache_dir

    def read(self, path: Path, include_cover: bool = True) -> TagReadResult:
        ext = path.suffix.lower()
        stat = path.stat()
        tech = AudioTechInfo(
            format=ext.lstrip("."),
            lossless=ext in LOSSLESS_EXTENSIONS,
            file_size=stat.st_size,
        )
        meta = TrackMetadata()
        cover_bytes: Optional[bytes] = None
        cover_mime = ""
        artist_packed = False
        album_artist_packed = False

        audio = mutagen.File(str(path), easy=False)
        if audio is None:
            return TagReadResult(metadata=meta, tech=tech)

        # Technical info
        info = getattr(audio, "info", None)
        if info is not None:
            duration = getattr(info, "length", 0) or 0
            tech.duration_ms = int(round(duration * 1000))
            bitrate = getattr(info, "bitrate", 0) or 0
            tech.bitrate_kbps = int(round(bitrate / 1000)) if bitrate > 0 else 0
            tech.sample_rate_hz = int(getattr(info, "sample_rate", 0) or 0)
            tech.bit_depth = int(getattr(info, "bits_per_sample", 0) or 0)
            tech.channels = int(getattr(info, "channels", 0) or 0)

        if ext == ".flac" and isinstance(audio, FLAC):
            meta, cover_bytes, cover_mime, artist_packed, album_artist_packed = self._read_vorbis(
                audio.tags, include_cover, pictures=audio.pictures
            )
        elif ext in (".ogg", ".opus") and isinstance(audio, (OggVorbis, OggOpus)):
            meta, cover_bytes, cover_mime, artist_packed, album_artist_packed = self._read_vorbis(
                audio.tags, include_cover
            )
        elif ext in (".mp3", ".wav", ".aiff", ".aif", ".dsf", ".dff"):
            meta, cover_bytes, cover_mime, artist_packed, album_artist_packed = self._read_id3(
                audio.tags, include_cover
            )
        elif ext in (".m4a", ".mp4") and isinstance(audio, MP4):
            meta, cover_bytes, cover_mime, artist_packed, album_artist_packed = self._read_mp4(
                audio.tags, include_cover
            )
        elif ext in (".ape", ".wv", ".mpc"):
            meta, cover_bytes, cover_mime, artist_packed, album_artist_packed = self._read_ape(
                audio.tags, include_cover
            )
        elif ext == ".wma" and isinstance(audio, ASF):
            meta, cover_bytes, cover_mime, artist_packed, album_artist_packed = self._read_asf(
                audio.tags, include_cover
            )
        else:
            # Generic best-effort fallback
            if hasattr(audio, "tags") and audio.tags is not None:
                if isinstance(audio.tags, ID3):
                    meta, cover_bytes, cover_mime, artist_packed, album_artist_packed = self._read_id3(
                        audio.tags, include_cover
                    )

        if meta.date and not meta.year:
            meta.year = _extract_year(meta.date)
        elif meta.year and not meta.date:
            meta.date = meta.year

        meta.has_cover = bool(cover_bytes) if include_cover else meta.has_cover
        meta.cover_mime = cover_mime
        return TagReadResult(
            metadata=meta,
            tech=tech,
            cover_bytes=cover_bytes,
            cover_mime=cover_mime,
            artist_multivalue_packed=artist_packed,
            album_artist_multivalue_packed=album_artist_packed,
        )

    def write(
        self,
        path: Path,
        updates: TrackMetadata,
        cover_bytes: Optional[bytes] = None,
        cover_mime: str = "image/jpeg",
        mode: WriteMode = "fill_missing",
        selected_fields: Optional[set[str]] = None,
        update_cover: bool = True,
        clear_cover: bool = False,
    ) -> TagWriteResult:
        """Apply metadata updates with snapshot capture for rollback."""
        current_res = self.read(path, include_cover=True)
        before_meta = current_res.metadata.to_snapshot_dict()
        before_cover_hash = (
            cache_cover_bytes(self.cover_cache_dir, current_res.cover_bytes)
            if self.cover_cache_dir and current_res.cover_bytes
            else None
        )

        merged = TrackMetadata.from_dict(before_meta)
        applied_fields: list[str] = []

        for fld in CORE_META_FIELDS:
            if fld in ("has_cover", "cover_mime"):
                continue
            new_val = (getattr(updates, fld, "") or "").strip()
            old_val = (getattr(merged, fld, "") or "").strip()
            if fld in ("artist", "album_artist") and new_val:
                new_val = format_artists(new_val)
            packed_upgrade = (
                (fld == "artist" and bool(new_val) and current_res.artist_multivalue_packed)
                or (fld == "album_artist" and bool(new_val) and current_res.album_artist_multivalue_packed)
            )

            if mode == "fill_missing":
                if not old_val and new_val:
                    setattr(merged, fld, new_val)
                    applied_fields.append(fld)
            elif mode == "overwrite_selected":
                if selected_fields is None or fld in selected_fields:
                    if new_val != old_val or packed_upgrade:
                        setattr(merged, fld, new_val)
                        applied_fields.append(fld)
            elif mode == "overwrite_all":
                if new_val and (new_val != old_val or packed_upgrade):
                    setattr(merged, fld, new_val)
                    applied_fields.append(fld)
                elif not new_val and old_val and selected_fields is not None and fld in selected_fields:
                    setattr(merged, fld, "")
                    applied_fields.append(fld)

        if merged.date and not merged.year:
            merged.year = _extract_year(merged.date)
        elif merged.year and not merged.date:
            merged.date = merged.year

        write_cover_bytes: Optional[bytes] = None
        should_write_cover = False
        if update_cover and cover_bytes:
            if mode == "fill_missing":
                should_write_cover = not current_res.metadata.has_cover
            elif mode == "overwrite_selected":
                should_write_cover = selected_fields is None or "cover" in selected_fields
            elif mode == "overwrite_all":
                should_write_cover = True

        if should_write_cover and cover_bytes:
            write_cover_bytes = cover_bytes
            applied_fields.append("cover")
            merged.has_cover = True
            merged.cover_mime = cover_mime
        elif clear_cover and current_res.metadata.has_cover:
            applied_fields.append("cover")
            merged.has_cover = False
            merged.cover_mime = ""

        # Write to container even if metadata already matches only when changes exist
        if applied_fields:
            self._write_container(path, merged, write_cover_bytes, cover_mime, clear_cover=clear_cover)

        if clear_cover and not write_cover_bytes:
            after_cover_hash = None
        else:
            after_cover_hash = (
                cache_cover_bytes(self.cover_cache_dir, write_cover_bytes)
                if self.cover_cache_dir and write_cover_bytes
                else before_cover_hash
            )
        after_meta = merged.to_snapshot_dict()

        return TagWriteResult(
            before_meta=before_meta,
            after_meta=after_meta,
            before_cover_hash=before_cover_hash,
            after_cover_hash=after_cover_hash,
            applied_fields=applied_fields,
        )

    def _write_container(
        self,
        path: Path,
        meta: TrackMetadata,
        cover_bytes: Optional[bytes],
        cover_mime: str,
        clear_cover: bool = False,
    ) -> None:
        ext = path.suffix.lower()
        if ext == ".flac":
            audio = FLAC(str(path))
            self._write_vorbis(audio, meta, cover_bytes, cover_mime, is_flac=True, clear_cover=clear_cover)
            audio.save()
        elif ext == ".ogg":
            audio = OggVorbis(str(path))
            self._write_vorbis(audio, meta, cover_bytes, cover_mime, is_flac=False, clear_cover=clear_cover)
            audio.save()
        elif ext == ".opus":
            audio = OggOpus(str(path))
            self._write_vorbis(audio, meta, cover_bytes, cover_mime, is_flac=False, clear_cover=clear_cover)
            audio.save()
        elif ext in (".mp3", ".wav", ".aiff", ".aif", ".dsf", ".dff"):
            audio = mutagen.File(str(path), easy=False)
            if audio is None:
                raise ValueError(f"Unsupported or unreadable audio file: {path}")
            if audio.tags is None:
                audio.add_tags()
            self._write_id3(audio.tags, meta, cover_bytes, cover_mime, clear_cover=clear_cover)
            if isinstance(audio, MP3):
                audio.save(v2_version=4)
            else:
                audio.save()
        elif ext in (".m4a", ".mp4"):
            audio = MP4(str(path))
            if audio.tags is None:
                audio.add_tags()
            self._write_mp4(audio.tags, meta, cover_bytes, cover_mime, clear_cover=clear_cover)
            audio.save()
        elif ext in (".ape", ".wv", ".mpc"):
            try:
                tags = APEv2(str(path))
            except Exception:
                tags = APEv2()
            self._write_ape(tags, meta, cover_bytes, clear_cover=clear_cover)
            tags.save(str(path))
        elif ext == ".wma":
            audio = ASF(str(path))
            self._write_asf(audio.tags, meta, cover_bytes, cover_mime)
            audio.save()
        else:
            raise ValueError(f"Unsupported audio format for writing: {ext}")

    # ---------------- Vorbis / FLAC ----------------
    @staticmethod
    def _read_vorbis(tags: Any, include_cover: bool, pictures: Optional[list[Picture]] = None):
        meta = TrackMetadata()
        cover_bytes: Optional[bytes] = None
        cover_mime = ""
        artist_packed = False
        album_artist_packed = False
        if tags is not None:
            raw_artist = tags.get("artist")
            raw_album_artist = tags.get("albumartist") or tags.get("album_artist")
            meta.title = _first_str(tags.get("title"))
            meta.artist = _join_multi_str(raw_artist) or _join_multi_str(tags.get("artists"))
            meta.album = _first_str(tags.get("album"))
            meta.album_artist = (
                _join_multi_str(raw_album_artist)
                or _join_multi_str(tags.get("albumartists"))
            )
            if raw_artist is not None and len(list(raw_artist)) == 1 and len(split_artists(raw_artist)) > 1:
                artist_packed = True
            if (
                raw_album_artist is not None
                and len(list(raw_album_artist)) == 1
                and len(split_artists(raw_album_artist)) > 1
            ):
                album_artist_packed = True
            meta.date = _first_str(tags.get("date")) or _first_str(tags.get("year"))
            meta.year = _extract_year(meta.date)
            tr, tt = _split_num_total(_first_str(tags.get("tracknumber")))
            meta.track_number = tr
            meta.track_total = tt or _first_str(tags.get("tracktotal"))
            dr, dt = _split_num_total(_first_str(tags.get("discnumber")))
            meta.disc_number = dr
            meta.disc_total = dt or _first_str(tags.get("disctotal"))
            meta.genre = _first_str(tags.get("genre"))
            meta.lyrics = _first_str(tags.get("lyrics")) or _first_str(tags.get("unsyncedlyrics"))
            meta.comment = _first_str(tags.get("comment"))
            meta.isrc = _first_str(tags.get("isrc"))
            meta.musicbrainz_recording_id = _first_str(tags.get("musicbrainz_trackid"))

        if pictures:
            meta.has_cover = True
            pic = next((p for p in pictures if p.type == 3), pictures[0])
            cover_mime = pic.mime or "image/jpeg"
            if include_cover:
                cover_bytes = bytes(pic.data)
        elif tags is not None and tags.get("metadata_block_picture"):
            meta.has_cover = True
            if include_cover:
                try:
                    raw = base64.b64decode(tags["metadata_block_picture"][0])
                    pic = Picture(raw)
                    cover_bytes = bytes(pic.data)
                    cover_mime = pic.mime or "image/jpeg"
                except Exception:
                    pass
        return meta, cover_bytes, cover_mime, artist_packed, album_artist_packed

    @staticmethod
    def _write_vorbis(
        audio: Any,
        meta: TrackMetadata,
        cover_bytes: Optional[bytes],
        cover_mime: str,
        is_flac: bool,
        clear_cover: bool = False,
    ) -> None:
        artist_list = split_artists(meta.artist)
        album_artist_list = split_artists(meta.album_artist)
        mapping = {
            "TITLE": meta.title,
            "ALBUM": meta.album,
            "DATE": meta.date or meta.year,
            "TRACKNUMBER": meta.track_number,
            "TRACKTOTAL": meta.track_total,
            "DISCNUMBER": meta.disc_number,
            "DISCTOTAL": meta.disc_total,
            "GENRE": meta.genre,
            "LYRICS": meta.lyrics,
            "COMMENT": meta.comment,
            "ISRC": meta.isrc,
            "MUSICBRAINZ_TRACKID": meta.musicbrainz_recording_id,
        }
        for key, val in mapping.items():
            if val:
                audio[key] = [val]
            elif key in audio:
                del audio[key]

        if artist_list:
            audio["ARTIST"] = artist_list
            if "ARTISTS" in audio:
                audio["ARTISTS"] = artist_list
        else:
            if "ARTIST" in audio:
                del audio["ARTIST"]
            if "ARTISTS" in audio:
                del audio["ARTISTS"]

        if album_artist_list:
            audio["ALBUMARTIST"] = album_artist_list
            if "ALBUMARTISTS" in audio:
                audio["ALBUMARTISTS"] = album_artist_list
        else:
            if "ALBUMARTIST" in audio:
                del audio["ALBUMARTIST"]
            if "ALBUMARTISTS" in audio:
                del audio["ALBUMARTISTS"]
        if "ALBUM_ARTIST" in audio:
            del audio["ALBUM_ARTIST"]

        if cover_bytes:
            pic = Picture()
            pic.type = 3
            pic.desc = "Cover"
            pic.mime = cover_mime or "image/jpeg"
            pic.data = cover_bytes
            try:
                with Image.open(io.BytesIO(cover_bytes)) as img:
                    pic.width, pic.height = img.size
                    pic.depth = 24
            except Exception:
                pass
            if is_flac:
                audio.clear_pictures()
                audio.add_picture(pic)
            else:
                audio["METADATA_BLOCK_PICTURE"] = [base64.b64encode(pic.write()).decode("ascii")]
        elif clear_cover:
            if is_flac:
                audio.clear_pictures()
            elif "METADATA_BLOCK_PICTURE" in audio:
                del audio["METADATA_BLOCK_PICTURE"]

    # ---------------- ID3 (MP3 / WAV / AIFF / DSF) ----------------
    @staticmethod
    def _read_id3(tags: Any, include_cover: bool):
        meta = TrackMetadata()
        cover_bytes: Optional[bytes] = None
        cover_mime = ""
        artist_packed = False
        album_artist_packed = False
        if tags is None:
            return meta, cover_bytes, cover_mime, artist_packed, album_artist_packed

        def _t(frame_id: str) -> str:
            f = tags.get(frame_id)
            if f is None:
                return ""
            return _first_str(getattr(f, "text", None))

        v2_ver = getattr(tags, "version", (2, 4, 0))
        v2_major_minor = v2_ver[:2] if isinstance(v2_ver, tuple) else (2, 4)

        tpe1 = tags.get("TPE1")
        tpe1_text = list(getattr(tpe1, "text", None) or []) if tpe1 is not None else []
        tpe2 = tags.get("TPE2")
        tpe2_text = list(getattr(tpe2, "text", None) or []) if tpe2 is not None else []

        txxx_artists: list[str] = []
        txxx_album_artists: list[str] = []
        for k, v in tags.items():
            if k.startswith("TXXX"):
                desc = getattr(v, "desc", "").lower()
                if desc in ("musicbrainz track id", "musicbrainz_trackid"):
                    meta.musicbrainz_recording_id = _first_str(v.text)
                elif desc == "artists":
                    txxx_artists.extend(getattr(v, "text", None) or [])
                elif desc == "albumartists":
                    txxx_album_artists.extend(getattr(v, "text", None) or [])

        meta.title = _t("TIT2")
        meta.artist = _join_multi_str(tpe1_text) or _join_multi_str(txxx_artists)
        meta.album = _t("TALB")
        meta.album_artist = _join_multi_str(tpe2_text) or _join_multi_str(txxx_album_artists)
        if tpe1_text and (len(tpe1_text) == 1 or v2_major_minor < (2, 4)) and len(split_artists(tpe1_text)) > 1:
            artist_packed = True
        if tpe2_text and (len(tpe2_text) == 1 or v2_major_minor < (2, 4)) and len(split_artists(tpe2_text)) > 1:
            album_artist_packed = True
        meta.date = _t("TDRC") or _t("TYER")
        meta.year = _extract_year(meta.date)
        meta.track_number, meta.track_total = _split_num_total(_t("TRCK"))
        meta.disc_number, meta.disc_total = _split_num_total(_t("TPOS"))
        meta.genre = _t("TCON")
        meta.isrc = _t("TSRC")

        uslt_frames = [v for k, v in tags.items() if k.startswith("USLT")]
        if uslt_frames:
            meta.lyrics = str(uslt_frames[0].text or "").strip()

        comm_frames = [v for k, v in tags.items() if k.startswith("COMM")]
        if comm_frames:
            meta.comment = _first_str(comm_frames[0].text)

        apic_frames = [v for k, v in tags.items() if k.startswith("APIC")]
        if apic_frames:
            meta.has_cover = True
            front = next((a for a in apic_frames if getattr(a, "type", 0) == 3), apic_frames[0])
            cover_mime = getattr(front, "mime", "image/jpeg") or "image/jpeg"
            if include_cover:
                cover_bytes = bytes(front.data)

        return meta, cover_bytes, cover_mime, artist_packed, album_artist_packed

    @staticmethod
    def _write_id3(
        tags: ID3,
        meta: TrackMetadata,
        cover_bytes: Optional[bytes],
        cover_mime: str,
        clear_cover: bool = False,
    ) -> None:
        artist_list = split_artists(meta.artist)
        album_artist_list = split_artists(meta.album_artist)
        simple = [
            ("TIT2", TIT2, meta.title),
            ("TALB", TALB, meta.album),
            ("TDRC", TDRC, meta.date or meta.year),
            ("TRCK", TRCK, _join_num_total(meta.track_number, meta.track_total)),
            ("TPOS", TPOS, _join_num_total(meta.disc_number, meta.disc_total)),
            ("TCON", TCON, meta.genre),
            ("TSRC", TSRC, meta.isrc),
        ]
        for key, cls, val in simple:
            tags.delall(key)
            if val:
                tags.add(cls(encoding=3, text=val))

        tags.delall("TPE1")
        if artist_list:
            tags.add(TPE1(encoding=3, text=artist_list))
        tags.delall("TPE2")
        if album_artist_list:
            tags.add(TPE2(encoding=3, text=album_artist_list))

        for k in [
            k for k, v in list(tags.items())
            if k.startswith("TXXX") and getattr(v, "desc", "").lower() in ("artists", "albumartists")
        ]:
            del tags[k]

        tags.delall("USLT")
        if meta.lyrics:
            tags.add(USLT(encoding=3, lang="xxx", desc="", text=meta.lyrics))

        tags.delall("COMM")
        if meta.comment:
            tags.add(COMM(encoding=3, lang="eng", desc="", text=meta.comment))

        if meta.musicbrainz_recording_id:
            for k in [k for k in tags.keys() if k.startswith("TXXX:MusicBrainz Track Id")]:
                del tags[k]
            tags.add(TXXX(encoding=3, desc="MusicBrainz Track Id", text=meta.musicbrainz_recording_id))

        if cover_bytes:
            tags.delall("APIC")
            tags.add(
                APIC(
                    encoding=3,
                    mime=cover_mime or "image/jpeg",
                    type=3,
                    desc="Cover",
                    data=cover_bytes,
                )
            )
        elif clear_cover:
            tags.delall("APIC")

    # ---------------- MP4 / M4A ----------------
    @staticmethod
    def _read_mp4(tags: Any, include_cover: bool):
        meta = TrackMetadata()
        cover_bytes: Optional[bytes] = None
        cover_mime = ""
        artist_packed = False
        album_artist_packed = False
        if tags is None:
            return meta, cover_bytes, cover_mime, artist_packed, album_artist_packed

        raw_ff_artists = tags.get("----:com.apple.iTunes:ARTISTS")
        raw_ff_album_artists = tags.get("----:com.apple.iTunes:ALBUMARTISTS")
        raw_art = tags.get("\xa9ART")
        raw_aart = tags.get("aART")

        meta.title = _first_str(tags.get("\xa9nam"))
        meta.artist = _join_multi_str(raw_ff_artists) or _join_multi_str(raw_art)
        meta.album = _first_str(tags.get("\xa9alb"))
        meta.album_artist = _join_multi_str(raw_ff_album_artists) or _join_multi_str(raw_aart)
        if not raw_ff_artists and raw_art is not None and len(list(raw_art)) == 1 and len(split_artists(raw_art)) > 1:
            artist_packed = True
        if (
            not raw_ff_album_artists
            and raw_aart is not None
            and len(list(raw_aart)) == 1
            and len(split_artists(raw_aart)) > 1
        ):
            album_artist_packed = True
        meta.date = _first_str(tags.get("\xa9day"))
        meta.year = _extract_year(meta.date)
        meta.genre = _first_str(tags.get("\xa9gen"))
        meta.lyrics = _first_str(tags.get("\xa9lyr"))
        meta.comment = _first_str(tags.get("\xa9cmt"))

        trkn = tags.get("trkn")
        if trkn and isinstance(trkn[0], tuple):
            meta.track_number = str(trkn[0][0] or "")
            meta.track_total = str(trkn[0][1] or "") if len(trkn[0]) > 1 and trkn[0][1] else ""
        disk = tags.get("disk")
        if disk and isinstance(disk[0], tuple):
            meta.disc_number = str(disk[0][0] or "")
            meta.disc_total = str(disk[0][1] or "") if len(disk[0]) > 1 and disk[0][1] else ""

        covr = tags.get("covr")
        if covr:
            meta.has_cover = True
            c0 = covr[0]
            cover_mime = "image/png" if getattr(c0, "imageformat", None) == MP4Cover.FORMAT_PNG else "image/jpeg"
            if include_cover:
                cover_bytes = bytes(c0)
        return meta, cover_bytes, cover_mime, artist_packed, album_artist_packed

    @staticmethod
    def _write_mp4(
        tags: Any,
        meta: TrackMetadata,
        cover_bytes: Optional[bytes],
        cover_mime: str,
        clear_cover: bool = False,
    ) -> None:
        artist_list = split_artists(meta.artist)
        album_artist_list = split_artists(meta.album_artist)
        fields = {
            "\xa9nam": meta.title,
            "\xa9alb": meta.album,
            "\xa9day": meta.date or meta.year,
            "\xa9gen": meta.genre,
            "\xa9lyr": meta.lyrics,
            "\xa9cmt": meta.comment,
        }
        for key, val in fields.items():
            if val:
                tags[key] = [val]
            elif key in tags:
                del tags[key]

        if artist_list:
            tags["\xa9ART"] = [format_artists(artist_list)]
            if len(artist_list) > 1:
                tags["----:com.apple.iTunes:ARTISTS"] = [MP4FreeForm(a.encode("utf-8")) for a in artist_list]
            elif "----:com.apple.iTunes:ARTISTS" in tags:
                del tags["----:com.apple.iTunes:ARTISTS"]
        else:
            for k in ("\xa9ART", "----:com.apple.iTunes:ARTISTS"):
                if k in tags:
                    del tags[k]

        if album_artist_list:
            tags["aART"] = [format_artists(album_artist_list)]
            if len(album_artist_list) > 1:
                tags["----:com.apple.iTunes:ALBUMARTISTS"] = [
                    MP4FreeForm(a.encode("utf-8")) for a in album_artist_list
                ]
            elif "----:com.apple.iTunes:ALBUMARTISTS" in tags:
                del tags["----:com.apple.iTunes:ALBUMARTISTS"]
        else:
            for k in ("aART", "----:com.apple.iTunes:ALBUMARTISTS"):
                if k in tags:
                    del tags[k]

        if meta.track_number.isdigit():
            total = int(meta.track_total) if meta.track_total.isdigit() else 0
            tags["trkn"] = [(int(meta.track_number), total)]
        if meta.disc_number.isdigit():
            total = int(meta.disc_total) if meta.disc_total.isdigit() else 0
            tags["disk"] = [(int(meta.disc_number), total)]

        if cover_bytes:
            fmt = MP4Cover.FORMAT_PNG if "png" in (cover_mime or "").lower() else MP4Cover.FORMAT_JPEG
            tags["covr"] = [MP4Cover(cover_bytes, imageformat=fmt)]
        elif clear_cover and "covr" in tags:
            del tags["covr"]

    # ---------------- APEv2 (APE / WV / MPC) ----------------
    @staticmethod
    def _read_ape(tags: Any, include_cover: bool):
        meta = TrackMetadata()
        cover_bytes: Optional[bytes] = None
        cover_mime = ""
        artist_packed = False
        album_artist_packed = False
        if tags is None:
            return meta, cover_bytes, cover_mime, artist_packed, album_artist_packed

        raw_artist = tags.get("Artist")
        raw_album_artist = tags.get("Album Artist")
        meta.title = _first_str(tags.get("Title"))
        meta.artist = _join_multi_str(raw_artist)
        meta.album = _first_str(tags.get("Album"))
        meta.album_artist = _join_multi_str(raw_album_artist)
        if raw_artist is not None and len(list(raw_artist)) == 1 and len(split_artists(raw_artist)) > 1:
            artist_packed = True
        if (
            raw_album_artist is not None
            and len(list(raw_album_artist)) == 1
            and len(split_artists(raw_album_artist)) > 1
        ):
            album_artist_packed = True
        meta.date = _first_str(tags.get("Year"))
        meta.year = _extract_year(meta.date)
        meta.track_number, meta.track_total = _split_num_total(_first_str(tags.get("Track")))
        meta.disc_number, meta.disc_total = _split_num_total(_first_str(tags.get("Disc")))
        meta.genre = _first_str(tags.get("Genre"))
        meta.lyrics = _first_str(tags.get("Lyrics"))
        meta.comment = _first_str(tags.get("Comment"))
        meta.isrc = _first_str(tags.get("ISRC"))

        art = tags.get("Cover Art (Front)")
        if art is not None:
            meta.has_cover = True
            if include_cover:
                raw = bytes(art.value)
                sep = raw.find(b"\x00")
                if sep != -1:
                    cover_bytes = raw[sep + 1 :]
                    desc = raw[:sep].decode("utf-8", errors="ignore").lower()
                    cover_mime = "image/png" if desc.endswith(".png") else "image/jpeg"
        return meta, cover_bytes, cover_mime, artist_packed, album_artist_packed

    @staticmethod
    def _write_ape(tags: APEv2, meta: TrackMetadata, cover_bytes: Optional[bytes], clear_cover: bool = False) -> None:
        artist_list = split_artists(meta.artist)
        album_artist_list = split_artists(meta.album_artist)
        fields = {
            "Title": meta.title,
            "Album": meta.album,
            "Year": meta.date or meta.year,
            "Track": _join_num_total(meta.track_number, meta.track_total),
            "Disc": _join_num_total(meta.disc_number, meta.disc_total),
            "Genre": meta.genre,
            "Lyrics": meta.lyrics,
            "Comment": meta.comment,
            "ISRC": meta.isrc,
        }
        for key, val in fields.items():
            if val:
                tags[key] = APEValue(val, APE_TEXT)
            elif key in tags:
                del tags[key]
        if artist_list:
            tags["Artist"] = APEValue("\x00".join(artist_list), APE_TEXT)
        elif "Artist" in tags:
            del tags["Artist"]
        if album_artist_list:
            tags["Album Artist"] = APEValue("\x00".join(album_artist_list), APE_TEXT)
        elif "Album Artist" in tags:
            del tags["Album Artist"]
        if cover_bytes:
            tags["Cover Art (Front)"] = APEBinaryValue(b"Cover Art (Front).jpg\x00" + cover_bytes)
        elif clear_cover and "Cover Art (Front)" in tags:
            del tags["Cover Art (Front)"]

    # ---------------- ASF (WMA) ----------------
    @staticmethod
    def _read_asf(tags: Any, include_cover: bool):
        meta = TrackMetadata()
        cover_bytes: Optional[bytes] = None
        cover_mime = ""
        artist_packed = False
        album_artist_packed = False
        if tags is None:
            return meta, cover_bytes, cover_mime, artist_packed, album_artist_packed
        raw_artist = tags.get("Author")
        raw_album_artist = tags.get("WM/AlbumArtist")
        meta.title = _first_str(tags.get("Title"))
        meta.artist = _join_multi_str(raw_artist)
        meta.album = _first_str(tags.get("WM/AlbumTitle"))
        meta.album_artist = _join_multi_str(raw_album_artist)
        if raw_artist is not None and len(list(raw_artist)) == 1 and len(split_artists(raw_artist)) > 1:
            artist_packed = True
        if (
            raw_album_artist is not None
            and len(list(raw_album_artist)) == 1
            and len(split_artists(raw_album_artist)) > 1
        ):
            album_artist_packed = True
        meta.date = _first_str(tags.get("WM/Year"))
        meta.year = _extract_year(meta.date)
        meta.genre = _first_str(tags.get("WM/Genre"))
        meta.lyrics = _first_str(tags.get("WM/Lyrics"))
        meta.comment = _first_str(tags.get("Description"))
        meta.track_number = _first_str(tags.get("WM/TrackNumber"))
        return meta, cover_bytes, cover_mime, artist_packed, album_artist_packed

    @staticmethod
    def _write_asf(tags: Any, meta: TrackMetadata, cover_bytes: Optional[bytes], cover_mime: str) -> None:
        artist_list = split_artists(meta.artist)
        album_artist_list = split_artists(meta.album_artist)
        fields = {
            "Title": meta.title,
            "WM/AlbumTitle": meta.album,
            "WM/Year": meta.date or meta.year,
            "WM/Genre": meta.genre,
            "WM/Lyrics": meta.lyrics,
            "Description": meta.comment,
            "WM/TrackNumber": meta.track_number,
        }
        for key, val in fields.items():
            if val:
                tags[key] = [ASFUnicodeAttribute(val)]
            elif key in tags:
                del tags[key]
        if artist_list:
            tags["Author"] = [ASFUnicodeAttribute(a) for a in artist_list]
        elif "Author" in tags:
            del tags["Author"]
        if album_artist_list:
            tags["WM/AlbumArtist"] = [ASFUnicodeAttribute(a) for a in album_artist_list]
        elif "WM/AlbumArtist" in tags:
            del tags["WM/AlbumArtist"]
