from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import shutil
import struct
import tempfile
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

from app.config import AppConfig
from app.core.path_guard import (
    find_root_for_path,
    is_same_filesystem,
    resolve_safe_path,
    sanitize_filename_segment,
)
from app.db import Database
from app.engines.organizer import Organizer
from app.engines.scanner import LibraryScanner, is_excluded_path
from app.engines.tag_engine import TagEngine, TrackMetadata, format_artists
from app.services.settings_service import RuntimeSettings
from app.services.trash_service import TrashService

logger = logging.getLogger(__name__)

# Public NetEase Cloud Music (.ncm) container format constants
NCM_MAGIC = b"CTENFDAM"
NCM_CORE_KEY = bytes.fromhex("687A4852416D736F356B496E62617857")
NCM_META_KEY = bytes.fromhex("2331346C6A6B5F215C5D2630553C2728")
_META_PREFIX = b"163 key(Don't modify):"
_META_JSON_PREFIX = b"music:"
_KEY_PREFIX = b"neteasecloudmusic"

_CHUNK_SIZE = 65536  # 64 KB (multiple of 256-byte NCM keystream period)

AV3A_WARNING = (
    "检测到网易云超清母带/沉浸环绕声 (.av3a) 格式，部分播放器无法直接播放；"
    "建议在网易云改为「无损」或「极高」音质后重新下载。"
)


class InvalidNcmError(ValueError):
    """Raised when a file is not a valid NetEase .ncm container."""


# ---------------------------------------------------------------------------
# Pure-Python AES-128-ECB + PKCS#7 (only used on <1 KB NCM header blocks)
# ---------------------------------------------------------------------------

_SBOX = (
    0x63, 0x7C, 0x77, 0x7B, 0xF2, 0x6B, 0x6F, 0xC5, 0x30, 0x01, 0x67, 0x2B, 0xFE, 0xD7, 0xAB, 0x76,
    0xCA, 0x82, 0xC9, 0x7D, 0xFA, 0x59, 0x47, 0xF0, 0xAD, 0xD4, 0xA2, 0xAF, 0x9C, 0xA4, 0x72, 0xC0,
    0xB7, 0xFD, 0x93, 0x26, 0x36, 0x3F, 0xF7, 0xCC, 0x34, 0xA5, 0xE5, 0xF1, 0x71, 0xD8, 0x31, 0x15,
    0x04, 0xC7, 0x23, 0xC3, 0x18, 0x96, 0x05, 0x9A, 0x07, 0x12, 0x80, 0xE2, 0xEB, 0x27, 0xB2, 0x75,
    0x09, 0x83, 0x2C, 0x1A, 0x1B, 0x6E, 0x5A, 0xA0, 0x52, 0x3B, 0xD6, 0xB3, 0x29, 0xE3, 0x2F, 0x84,
    0x53, 0xD1, 0x00, 0xED, 0x20, 0xFC, 0xB1, 0x5B, 0x6A, 0xCB, 0xBE, 0x39, 0x4A, 0x4C, 0x58, 0xCF,
    0xD0, 0xEF, 0xAA, 0xFB, 0x43, 0x4D, 0x33, 0x85, 0x45, 0xF9, 0x02, 0x7F, 0x50, 0x3C, 0x9F, 0xA8,
    0x51, 0xA3, 0x40, 0x8F, 0x92, 0x9D, 0x38, 0xF5, 0xBC, 0xB6, 0xDA, 0x21, 0x10, 0xFF, 0xF3, 0xD2,
    0xCD, 0x0C, 0x13, 0xEC, 0x5F, 0x97, 0x44, 0x17, 0xC4, 0xA7, 0x7E, 0x3D, 0x64, 0x5D, 0x19, 0x73,
    0x60, 0x81, 0x4F, 0xDC, 0x22, 0x2A, 0x90, 0x88, 0x46, 0xEE, 0xB8, 0x14, 0xDE, 0x5E, 0x0B, 0xDB,
    0xE0, 0x32, 0x3A, 0x0A, 0x49, 0x06, 0x24, 0x5C, 0xC2, 0xD3, 0xAC, 0x62, 0x91, 0x95, 0xE4, 0x79,
    0xE7, 0xC8, 0x37, 0x6D, 0x8D, 0xD5, 0x4E, 0xA9, 0x6C, 0x56, 0xF4, 0xEA, 0x65, 0x7A, 0xAE, 0x08,
    0xBA, 0x78, 0x25, 0x2E, 0x1C, 0xA6, 0xB4, 0xC6, 0xE8, 0xDD, 0x74, 0x1F, 0x4B, 0xBD, 0x8B, 0x8A,
    0x70, 0x3E, 0xB5, 0x66, 0x48, 0x03, 0xF6, 0x0E, 0x61, 0x35, 0x57, 0xB9, 0x86, 0xC1, 0x1D, 0x9E,
    0xE1, 0xF8, 0x98, 0x11, 0x69, 0xD9, 0x8E, 0x94, 0x9B, 0x1E, 0x87, 0xE9, 0xCE, 0x55, 0x28, 0xDF,
    0x8C, 0xA1, 0x89, 0x0D, 0xBF, 0xE6, 0x42, 0x68, 0x41, 0x99, 0x2D, 0x0F, 0xB0, 0x54, 0xBB, 0x16,
)

_INV_SBOX = [0] * 256
for _idx, _val in enumerate(_SBOX):
    _INV_SBOX[_val] = _idx
_INV_SBOX = tuple(_INV_SBOX)

_RCON = (0x01, 0x02, 0x04, 0x08, 0x10, 0x20, 0x40, 0x80, 0x1B, 0x36)


def _gmul(a: int, b: int) -> int:
    p = 0
    for _ in range(8):
        if b & 1:
            p ^= a
        hi = a & 0x80
        a = (a << 1) & 0xFF
        if hi:
            a ^= 0x1B
        b >>= 1
    return p


def _aes_expand_key(key: bytes) -> list[list[int]]:
    if len(key) != 16:
        raise ValueError("AES-128 key must be 16 bytes")
    w: list[list[int]] = [list(key[i : i + 4]) for i in range(0, 16, 4)]
    for i in range(4, 44):
        temp = w[i - 1][:]
        if i % 4 == 0:
            temp = [
                _SBOX[temp[1]] ^ _RCON[i // 4 - 1],
                _SBOX[temp[2]],
                _SBOX[temp[3]],
                _SBOX[temp[0]],
            ]
        w.append([w[i - 4][j] ^ temp[j] for j in range(4)])
    return [sum(w[r * 4 : (r + 1) * 4], []) for r in range(11)]


def _aes_encrypt_block(block: bytes, round_keys: list[list[int]]) -> bytes:
    s = [block[i] ^ round_keys[0][i] for i in range(16)]
    for r in range(1, 11):
        s = [_SBOX[x] for x in s]
        s = [
            s[0], s[5], s[10], s[15],
            s[4], s[9], s[14], s[3],
            s[8], s[13], s[2], s[7],
            s[12], s[1], s[6], s[11],
        ]
        if r < 10:
            ns = [0] * 16
            for c in range(4):
                a0, a1, a2, a3 = s[c * 4 : c * 4 + 4]
                ns[c * 4 + 0] = _gmul(a0, 2) ^ _gmul(a1, 3) ^ a2 ^ a3
                ns[c * 4 + 1] = a0 ^ _gmul(a1, 2) ^ _gmul(a2, 3) ^ a3
                ns[c * 4 + 2] = a0 ^ a1 ^ _gmul(a2, 2) ^ _gmul(a3, 3)
                ns[c * 4 + 3] = _gmul(a0, 3) ^ a1 ^ a2 ^ _gmul(a3, 2)
            s = ns
        rk = round_keys[r]
        s = [s[i] ^ rk[i] for i in range(16)]
    return bytes(s)


def _aes_decrypt_block(block: bytes, round_keys: list[list[int]]) -> bytes:
    s = [block[i] ^ round_keys[10][i] for i in range(16)]
    for r in range(9, -1, -1):
        s = [
            s[0], s[13], s[10], s[7],
            s[4], s[1], s[14], s[11],
            s[8], s[5], s[2], s[15],
            s[12], s[9], s[6], s[3],
        ]
        s = [_INV_SBOX[x] for x in s]
        rk = round_keys[r]
        s = [s[i] ^ rk[i] for i in range(16)]
        if r > 0:
            ns = [0] * 16
            for c in range(4):
                a0, a1, a2, a3 = s[c * 4 : c * 4 + 4]
                ns[c * 4 + 0] = _gmul(a0, 14) ^ _gmul(a1, 11) ^ _gmul(a2, 13) ^ _gmul(a3, 9)
                ns[c * 4 + 1] = _gmul(a0, 9) ^ _gmul(a1, 14) ^ _gmul(a2, 11) ^ _gmul(a3, 13)
                ns[c * 4 + 2] = _gmul(a0, 13) ^ _gmul(a1, 9) ^ _gmul(a2, 14) ^ _gmul(a3, 11)
                ns[c * 4 + 3] = _gmul(a0, 11) ^ _gmul(a1, 13) ^ _gmul(a2, 9) ^ _gmul(a3, 14)
            s = ns
    return bytes(s)


def aes_ecb_encrypt(data: bytes, key: bytes, pad: bool = True) -> bytes:
    """Encrypt bytes using AES-128-ECB with optional PKCS#7 padding."""
    if pad:
        pad_len = 16 - (len(data) % 16)
        data = data + bytes([pad_len]) * pad_len
    elif len(data) % 16 != 0:
        raise ValueError("Plaintext length must be a multiple of 16 bytes when pad=False")
    rk = _aes_expand_key(key)
    return b"".join(_aes_encrypt_block(data[i : i + 16], rk) for i in range(0, len(data), 16))


def aes_ecb_decrypt(data: bytes, key: bytes, unpad: bool = True) -> bytes:
    """Decrypt bytes using AES-128-ECB with strict PKCS#7 validation."""
    if not data or len(data) % 16 != 0:
        raise InvalidNcmError("Invalid AES-128-ECB ciphertext length")
    rk = _aes_expand_key(key)
    out = b"".join(_aes_decrypt_block(data[i : i + 16], rk) for i in range(0, len(data), 16))
    if not unpad:
        return out
    pad_len = out[-1]
    if pad_len < 1 or pad_len > 16 or out[-pad_len:] != bytes([pad_len]) * pad_len:
        raise InvalidNcmError("Invalid PKCS#7 padding in NCM header")
    return out[:-pad_len]


# ---------------------------------------------------------------------------
# NCM Container Dataclasses & Helpers
# ---------------------------------------------------------------------------


@dataclass
class NcmMeta:
    music_id: str = ""
    title: str = ""
    artists: list[str] = field(default_factory=list)
    artist: str = ""
    album: str = ""
    album_artist: str = ""
    hint_format: str = ""
    duration_ms: int = 0
    bitrate_kbps: int = 0
    album_pic_url: str = ""


@dataclass
class NcmHeaderInfo:
    path: str
    rel_path: str
    file_size: int
    meta: NcmMeta
    has_cover: bool
    cover_size: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "path": self.path,
            "rel_path": self.rel_path,
            "file_size": self.file_size,
            "has_cover": self.has_cover,
            "cover_size": self.cover_size,
            "meta": asdict(self.meta),
        }


@dataclass
class NcmDecryptResult:
    output_path: Path
    audio_format: str
    meta: NcmMeta
    cover_bytes: Optional[bytes]
    cover_mime: str
    file_size: int
    warning: str
    elapsed_ms: float


def _parse_meta_block(raw_meta: bytes) -> NcmMeta:
    if not raw_meta:
        return NcmMeta()
    try:
        xored = bytes(b ^ 0x63 for b in raw_meta)
        if xored.startswith(_META_PREFIX):
            xored = xored[len(_META_PREFIX) :]
        elif len(xored) > 22:
            xored = xored[22:]
        else:
            return NcmMeta()
        decoded_b64 = base64.b64decode(xored)
        plain = aes_ecb_decrypt(decoded_b64, NCM_META_KEY, unpad=True)
        if plain.startswith(_META_JSON_PREFIX):
            plain = plain[len(_META_JSON_PREFIX) :]
        data = json.loads(plain.decode("utf-8", errors="replace"))
        if not isinstance(data, dict):
            return NcmMeta()

        raw_artists = data.get("artist") or []
        artists: list[str] = []
        if isinstance(raw_artists, list):
            for entry in raw_artists:
                if isinstance(entry, list) and entry:
                    name = str(entry[0] or "").strip()
                    if name:
                        artists.append(name)
                elif isinstance(entry, str) and entry.strip():
                    artists.append(entry.strip())

        bitrate_raw = data.get("bitrate") or 0
        try:
            bitrate_val = int(bitrate_raw)
            bitrate_kbps = bitrate_val // 1000 if bitrate_val > 10000 else bitrate_val
        except (TypeError, ValueError):
            bitrate_kbps = 0

        try:
            duration_ms = int(data.get("duration") or 0)
        except (TypeError, ValueError):
            duration_ms = 0

        return NcmMeta(
            music_id=str(data.get("musicId") or ""),
            title=str(data.get("musicName") or "").strip(),
            artists=artists,
            artist=format_artists(artists),
            album=str(data.get("album") or "").strip(),
            album_artist=artists[0] if artists else "",
            hint_format=str(data.get("format") or "").strip().lower(),
            duration_ms=duration_ms,
            bitrate_kbps=bitrate_kbps,
            album_pic_url=str(data.get("albumPic") or "").strip(),
        )
    except Exception as exc:
        logger.warning("Failed to parse NCM metadata block: %s", exc)
        return NcmMeta()


def _build_ncm_keystream(rc4_key: bytes) -> bytes:
    if not rc4_key:
        raise InvalidNcmError("Empty NCM RC4 key")
    box = list(range(256))
    c = 0
    last_byte = 0
    key_offset = 0
    klen = len(rc4_key)
    for i in range(256):
        swap = box[i]
        c = (swap + last_byte + rc4_key[key_offset]) & 0xFF
        key_offset = (key_offset + 1) % klen
        box[i] = box[c]
        box[c] = swap
        last_byte = c
    return bytes(
        box[(box[j] + box[(box[j] + j) & 0xFF]) & 0xFF]
        for j in (((i + 1) & 0xFF) for i in range(256))
    )


def _detect_cover_mime(data: bytes) -> str:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return "image/jpeg"


def _detect_audio_format(head: bytes, hint: str = "") -> str:
    if head.startswith(b"fLaC"):
        return "flac"
    if head.startswith(b"ID3") or (len(head) >= 2 and head[0] == 0xFF and (head[1] & 0xE0) == 0xE0):
        return "mp3"
    if len(head) >= 12 and head[4:8] == b"ftyp":
        if b"av3a" in head[:32] or hint.lower() == "av3a":
            return "av3a"
        return "m4a"
    if head.startswith(b"OggS"):
        return "ogg"
    if len(head) >= 12 and head[:4] == b"RIFF" and head[8:12] == b"WAVE":
        return "wav"
    norm_hint = hint.strip().lower()
    if norm_hint in {"flac", "mp3", "m4a", "ogg", "wav", "av3a"}:
        return norm_hint
    return "mp3"


def _read_u32(fp: Any) -> int:
    raw = fp.read(4)
    if len(raw) != 4:
        raise InvalidNcmError("Truncated NCM header")
    return struct.unpack("<I", raw)[0]


def peek_ncm_header(src_path: Path, rel_path: str = "") -> NcmHeaderInfo:
    """Fast header-only inspection of an .ncm file without decrypting audio data."""
    file_size = src_path.stat().st_size
    with src_path.open("rb") as fp:
        magic = fp.read(8)
        if magic != NCM_MAGIC:
            raise InvalidNcmError(f"Invalid NCM magic header: {src_path.name}")
        fp.seek(2, 1)

        key_len = _read_u32(fp)
        if key_len == 0 or key_len > 16384 or key_len % 16 != 0:
            raise InvalidNcmError(f"Invalid NCM key length: {key_len}")
        fp.seek(key_len, 1)

        meta_len = _read_u32(fp)
        if meta_len > 1048576:
            raise InvalidNcmError(f"Invalid NCM metadata length: {meta_len}")
        raw_meta = fp.read(meta_len) if meta_len > 0 else b""
        meta = _parse_meta_block(raw_meta)

        fp.seek(4 + 1, 1)  # CRC32 + 1-byte version gap
        _image_space_size = _read_u32(fp)
        image_size = _read_u32(fp)
        if image_size > file_size:
            image_size = 0

    return NcmHeaderInfo(
        path=str(src_path.resolve()),
        rel_path=rel_path or src_path.name,
        file_size=file_size,
        meta=meta,
        has_cover=image_size > 0,
        cover_size=image_size,
    )


def decrypt_ncm_file(
    src_path: Path,
    out_dir: Path,
    tag_engine: TagEngine,
    output_stem: str = "",
) -> NcmDecryptResult:
    """Decrypt a NetEase .ncm file into `out_dir` using constant low memory."""
    t0 = time.perf_counter()
    out_dir.mkdir(parents=True, exist_ok=True)
    file_size = src_path.stat().st_size

    with src_path.open("rb") as fp:
        magic = fp.read(8)
        if magic != NCM_MAGIC:
            raise InvalidNcmError(f"Invalid NCM magic header: {src_path.name}")
        fp.seek(2, 1)

        key_len = _read_u32(fp)
        if key_len == 0 or key_len > 16384 or key_len % 16 != 0:
            raise InvalidNcmError(f"Invalid NCM key length: {key_len}")
        key_enc = bytes(b ^ 0x64 for b in fp.read(key_len))
        if len(key_enc) != key_len:
            raise InvalidNcmError("Truncated NCM key block")
        key_plain = aes_ecb_decrypt(key_enc, NCM_CORE_KEY, unpad=True)
        if not key_plain.startswith(_KEY_PREFIX):
            raise InvalidNcmError("Invalid NCM decrypted key prefix")
        rc4_key = key_plain[len(_KEY_PREFIX) :]

        meta_len = _read_u32(fp)
        if meta_len > 1048576:
            raise InvalidNcmError(f"Invalid NCM metadata length: {meta_len}")
        raw_meta = fp.read(meta_len) if meta_len > 0 else b""
        if len(raw_meta) != meta_len:
            raise InvalidNcmError("Truncated NCM metadata block")
        meta = _parse_meta_block(raw_meta)

        fp.seek(4 + 1, 1)  # CRC32 + 1-byte version gap
        image_space_size = _read_u32(fp)
        image_size = _read_u32(fp)

        cover_bytes: Optional[bytes] = None
        cover_mime = "image/jpeg"
        remaining = max(0, file_size - fp.tell())
        if 0 < image_size <= remaining:
            cover_bytes = fp.read(image_size)
            cover_mime = _detect_cover_mime(cover_bytes)
        if image_space_size > image_size:
            pad_skip = image_space_size - image_size
            remaining_after = max(0, file_size - fp.tell())
            if pad_skip < remaining_after:
                fp.seek(pad_skip, 1)

        keystream = _build_ncm_keystream(rc4_key)
        ks_chunk = keystream * (_CHUNK_SIZE // 256)
        ks_int = int.from_bytes(ks_chunk, "little")

        tmp_out = out_dir / ".decrypting.tmp"
        audio_format = ""
        first_chunk = True
        total_written = 0

        try:
            with tmp_out.open("wb") as out_fp:
                while True:
                    chunk = fp.read(_CHUNK_SIZE)
                    if not chunk:
                        break
                    if len(chunk) == _CHUNK_SIZE:
                        dec = (int.from_bytes(chunk, "little") ^ ks_int).to_bytes(_CHUNK_SIZE, "little")
                    else:
                        dec = bytes(b ^ keystream[i & 0xFF] for i, b in enumerate(chunk))
                    if first_chunk:
                        audio_format = _detect_audio_format(dec[:64], meta.hint_format)
                        first_chunk = False
                    out_fp.write(dec)
                    total_written += len(dec)
        except Exception:
            tmp_out.unlink(missing_ok=True)
            raise

    if total_written == 0:
        tmp_out.unlink(missing_ok=True)
        raise InvalidNcmError("Decrypted audio payload is empty")

    if not audio_format:
        audio_format = _detect_audio_format(b"", meta.hint_format)

    safe_stem = sanitize_filename_segment(output_stem or "output", fallback="output")
    output_path = out_dir / f"{safe_stem}.{audio_format}"
    os.replace(tmp_out, output_path)

    warning = ""
    if audio_format == "av3a":
        warning = AV3A_WARNING
    else:
        try:
            tag_meta = TrackMetadata(
                title=meta.title,
                artist=meta.artist,
                album=meta.album,
                album_artist=meta.album_artist,
            )
            tag_engine.write(
                output_path,
                tag_meta,
                cover_bytes=cover_bytes,
                cover_mime=cover_mime,
                mode="fill_missing",
                update_cover=bool(cover_bytes),
            )
        except Exception as exc:
            logger.warning("Failed to embed tags/cover into %s: %s", output_path.name, exc)

    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 1)
    return NcmDecryptResult(
        output_path=output_path,
        audio_format=audio_format,
        meta=meta,
        cover_bytes=cover_bytes,
        cover_mime=cover_mime,
        file_size=output_path.stat().st_size,
        warning=warning,
        elapsed_ms=elapsed_ms,
    )


# ---------------------------------------------------------------------------
# Mounted Library Scanner & Batch Decryption Service
# ---------------------------------------------------------------------------


def _atomic_copy_file(src: Path, dst: Path, suppress_fn: Optional[Callable[[Path], None]] = None) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    if suppress_fn:
        suppress_fn(dst)
    tmp = dst.parent / f".{dst.name}.miufy.tmp"
    shutil.copy2(src, tmp)
    if tmp.stat().st_size != src.stat().st_size:
        tmp.unlink(missing_ok=True)
        raise IOError(f"Copy size mismatch: {src} -> {dst}")
    os.replace(tmp, dst)


def _atomic_move_file(src: Path, dst: Path, suppress_fn: Optional[Callable[[Path], None]] = None) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    if suppress_fn:
        suppress_fn(dst)
    if is_same_filesystem(src, dst):
        os.replace(src, dst)
    else:
        _atomic_copy_file(src, dst, suppress_fn=suppress_fn)
        src.unlink(missing_ok=True)


def _non_colliding_path(target: Path) -> Path:
    if not target.exists():
        return target
    stem = target.stem
    suffix = target.suffix
    parent = target.parent
    idx = 2
    while True:
        cand = parent / f"{stem} ({idx}){suffix}"
        if not cand.exists():
            return cand
        idx += 1


class NcmService:
    """Scans and batch-decrypts .ncm files inside mounted library directories (/music, /inbox)."""

    def __init__(
        self,
        db: Database,
        config: AppConfig,
        tag_engine: TagEngine,
        scanner: LibraryScanner,
        organizer: Organizer,
        trash_service: TrashService,
    ) -> None:
        self.db = db
        self.config = config
        self.tag_engine = tag_engine
        self.scanner = scanner
        self.organizer = organizer
        self.trash_service = trash_service

    async def _transcode_file_to_mp3(
        self,
        src: Path,
        dst_mp3: Path,
        fallback_cover: Optional[bytes] = None,
        fallback_cover_mime: str = "image/jpeg",
    ) -> None:
        ffmpeg = shutil.which("ffmpeg")
        if not ffmpeg:
            raise RuntimeError("ffmpeg is not available on this system")

        src_read = await asyncio.to_thread(self.tag_engine.read, src, True)
        cover_bytes = src_read.cover_bytes or fallback_cover
        cover_mime = src_read.cover_mime or fallback_cover_mime or "image/jpeg"

        tmp_mp3 = dst_mp3.parent / f".{dst_mp3.name}.transcode.tmp.mp3"
        cmd = [
            ffmpeg,
            "-y",
            "-v",
            "error",
            "-i",
            str(src),
            "-vn",
            "-c:a",
            "libmp3lame",
            "-b:a",
            "320k",
            str(tmp_mp3),
        ]
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE,
        )
        _, stderr = await proc.communicate()
        if proc.returncode != 0 or not tmp_mp3.is_file() or tmp_mp3.stat().st_size == 0:
            tmp_mp3.unlink(missing_ok=True)
            err = stderr.decode("utf-8", errors="ignore").strip()
            raise RuntimeError(f"ffmpeg MP3 transcode failed: {err}")

        await asyncio.to_thread(
            self.tag_engine.write,
            tmp_mp3,
            src_read.metadata,
            cover_bytes=cover_bytes,
            cover_mime=cover_mime,
            mode="overwrite_all",
            update_cover=cover_bytes is not None,
        )
        os.replace(tmp_mp3, dst_mp3)

    def scan_library_ncm(self, settings: RuntimeSettings) -> list[dict[str, Any]]:
        results: list[dict[str, Any]] = []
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
                    if not fname.lower().endswith(".ncm"):
                        continue
                    fpath = dp / fname
                    if is_excluded_path(fpath, root, settings):
                        continue
                    try:
                        rel = fpath.resolve().relative_to(root.resolve()).as_posix()
                    except ValueError:
                        rel = fname
                    try:
                        info = peek_ncm_header(fpath, rel_path=rel)
                        results.append(info.to_dict())
                    except Exception as exc:
                        logger.warning("Failed peeking NCM %s: %s", fpath, exc)
        results.sort(key=lambda r: r["rel_path"].lower())
        return results

    async def decrypt_library_ncm(
        self,
        paths: list[str],
        settings: RuntimeSettings,
        auto_mp3: bool = False,
        trash_source: bool = True,
        organize: bool = False,
        batch_task_id: Optional[str] = None,
        suppress_fn: Optional[Callable[[Path], None]] = None,
        progress_cb: Optional[Callable[[int, int, str], None]] = None,
    ) -> dict[str, Any]:
        allowed = self.config.allowed_roots
        total = len(paths)
        converted = 0
        trashed = 0
        errors: list[dict[str, str]] = []
        created_paths: list[str] = []

        self.config.data_path.mkdir(parents=True, exist_ok=True)
        for idx, raw_path in enumerate(paths, start=1):
            try:
                src = resolve_safe_path(raw_path, allowed)
                if not src.is_file() or src.suffix.lower() != ".ncm":
                    errors.append({"path": raw_path, "error": "Not a valid .ncm file"})
                    continue

                with tempfile.TemporaryDirectory(prefix=".ncm_work_", dir=str(self.config.data_path)) as tmp_dir:
                    work_dir = Path(tmp_dir)
                    res = await asyncio.to_thread(
                        decrypt_ncm_file,
                        src,
                        work_dir,
                        self.tag_engine,
                        src.stem,
                    )
                    out_file = res.output_path
                    out_fmt = res.audio_format

                    if auto_mp3 and out_fmt not in ("mp3", "av3a"):
                        mp3_path = work_dir / f"{src.stem}.mp3"
                        await self._transcode_file_to_mp3(
                            out_file,
                            mp3_path,
                            fallback_cover=res.cover_bytes,
                            fallback_cover_mime=res.cover_mime,
                        )
                        out_file.unlink(missing_ok=True)
                        out_file = mp3_path
                        out_fmt = "mp3"

                    if organize and out_fmt != "av3a":
                        read_res = await asyncio.to_thread(self.tag_engine.read, out_file, False)
                        dst = self.organizer.render_target_path(
                            read_res.metadata,
                            out_fmt,
                            settings,
                            fallback_stem=src.stem,
                        )
                        dst = _non_colliding_path(dst)
                    else:
                        dst = _non_colliding_path(src.parent / f"{src.stem}.{out_fmt}")

                    dst = resolve_safe_path(dst, allowed)
                    await asyncio.to_thread(_atomic_move_file, out_file, dst, suppress_fn)
                    created_paths.append(str(dst))

                    if out_fmt != "av3a":
                        if organize and res.cover_bytes:
                            try:
                                read_res = await asyncio.to_thread(self.tag_engine.read, dst, False)
                                await asyncio.to_thread(
                                    self.organizer.write_sidecars,
                                    dst,
                                    read_res.metadata,
                                    res.cover_bytes,
                                    settings,
                                    False,
                                    suppress_fn,
                                )
                            except Exception as exc:
                                logger.warning("Failed writing sidecars for %s: %s", dst, exc)
                        root = find_root_for_path(dst, allowed)
                        await self.scanner.index_single_file(dst, root, force=True)

                    if trash_source and src.is_file():
                        await self.trash_service.move_to_trash(
                            src,
                            reason="ncm_source",
                            meta_snapshot={
                                "title": res.meta.title,
                                "artist": res.meta.artist,
                                "album": res.meta.album,
                                "format": "ncm",
                                "duration_ms": res.meta.duration_ms,
                            },
                            suppress_fn=suppress_fn,
                        )
                        trashed += 1

                    converted += 1
            except Exception as exc:
                logger.warning("Library NCM decrypt failed for %s: %s", raw_path, exc)
                errors.append({"path": raw_path, "error": str(exc)})

            if progress_cb:
                progress_cb(idx, total, f"NCM 解密进度 {idx}/{total}")

        return {
            "total": total,
            "converted": converted,
            "trashed": trashed,
            "errors": errors,
            "created_paths": created_paths,
        }
