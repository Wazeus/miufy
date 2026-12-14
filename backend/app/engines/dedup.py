from __future__ import annotations

import asyncio
import hashlib
import io
import json
import logging
import re
import time
from collections import defaultdict
from collections.abc import Awaitable
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any, Callable, Optional
import unicodedata

from opencc import OpenCC
from PIL import Image
from sqlalchemy import select

from app.config import AppConfig
from app.db import Database
from app.engines.fingerprint import FingerprintEngine
from app.engines.organizer import Organizer
from app.engines.scraper.scoring import normalize_text
from app.engines.tag_engine import (
    CORE_META_FIELDS,
    TagEngine,
    TrackMetadata,
    WriteMode,
    normalize_cover_bytes,
)
from app.models import OperationLog, Setting, Track
from app.services.settings_service import load_settings
from app.services.trash_service import TrashService

logger = logging.getLogger(__name__)

DEDUP_REPORT_KEY = "dedup.latest_report"
_SYNCED_LRC_RE = re.compile(r"\[\d{1,2}:\d{2}(?:[.:]\d{1,3})?\]")


def _cover_rank(cover_bytes: Optional[bytes]) -> tuple[int, int]:
    if not cover_bytes:
        return (0, 0)
    try:
        with Image.open(io.BytesIO(cover_bytes)) as img:
            w, h = img.size
            return (w * h, len(cover_bytes))
    except Exception:
        return (0, len(cover_bytes))


def _read_donor_cover(
    tag_res_cover: Optional[bytes],
    tag_res_mime: str,
    audio_path: Path,
) -> tuple[Optional[bytes], str]:
    if tag_res_cover:
        return tag_res_cover, tag_res_mime or "image/jpeg"
    for fname in ("cover.jpg", "album.jpg", "cover.png", "album.png"):
        sidecar = audio_path.parent / fname
        if sidecar.is_file():
            try:
                data = sidecar.read_bytes()
                if data:
                    mime = "image/png" if sidecar.suffix.lower() == ".png" else "image/jpeg"
                    return data, mime
            except OSError:
                continue
    return None, ""


def _read_donor_lyrics(embedded_lyrics: str, audio_path: Path) -> str:
    emb = (embedded_lyrics or "").strip()
    if emb:
        return emb
    lrc_path = audio_path.with_suffix(".lrc")
    if lrc_path.is_file():
        try:
            return lrc_path.read_text(encoding="utf-8", errors="ignore").strip()
        except OSError:
            return ""
    return ""


def _lyrics_rank(text: str) -> tuple[int, int]:
    s = (text or "").strip()
    if not s:
        return (0, 0)
    return (1 if _SYNCED_LRC_RE.search(s) else 0, len(s))


def _merge_donor_bundle(
    tag_engine: TagEngine,
    donor_paths: list[Path],
) -> tuple[TrackMetadata, Optional[bytes], str]:
    bundles: list[tuple[tuple[int, int, int, int], TrackMetadata, str, Optional[bytes], str]] = []
    for path in donor_paths:
        try:
            res = tag_engine.read(path, include_cover=True)
        except Exception as exc:
            logger.warning("Failed to read donor metadata from %s: %s", path, exc)
            continue
        lyrics = _read_donor_lyrics(res.metadata.lyrics, path)
        cover_bytes, cover_mime = _read_donor_cover(res.cover_bytes, res.cover_mime, path)
        non_empty = sum(
            1
            for fld in CORE_META_FIELDS
            if fld != "lyrics" and bool((getattr(res.metadata, fld, "") or "").strip())
        )
        richness = (
            1 if lyrics else 0,
            1 if cover_bytes else 0,
            non_empty,
            len(lyrics),
        )
        bundles.append((richness, res.metadata, lyrics, cover_bytes, cover_mime))

    bundles.sort(key=lambda b: b[0], reverse=True)

    merged = TrackMetadata()
    for fld in CORE_META_FIELDS:
        if fld == "lyrics":
            continue
        for _, meta, _, _, _ in bundles:
            val = (getattr(meta, fld, "") or "").strip()
            if val:
                setattr(merged, fld, val)
                break

    best_lyrics = ""
    best_lrc_rank = (0, 0)
    for _, _, lyrics, _, _ in bundles:
        rank = _lyrics_rank(lyrics)
        if rank > best_lrc_rank:
            best_lrc_rank = rank
            best_lyrics = lyrics
    if best_lyrics:
        merged.lyrics = best_lyrics

    best_cover: Optional[bytes] = None
    best_mime = ""
    best_cov_rank = (0, 0)
    for _, _, _, cov, mime in bundles:
        if cov:
            rank = _cover_rank(cov)
            if rank > best_cov_rank:
                best_cov_rank = rank
                best_cover = cov
                best_mime = mime or "image/jpeg"

    return merged, best_cover, best_mime


def _sha256_file(path: Path, chunk_size: int = 1024 * 1024) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            chunk = f.read(chunk_size)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def compute_quality_score(track: Track) -> tuple[int, str]:
    """Rank pure audio quality: lossless > lossy, bit depth, sample rate, and high-bitrate headroom.

    Metadata completeness is intentionally excluded here so curated tags/lyrics never
    outrank genuinely higher-quality audio; use ``_dedup_member_sort_key`` for tie-breaking.
    """
    fmt = (track.format or "").lower()
    is_dsd = fmt in ("dsf", "dff")
    is_lossless = bool(track.lossless) or is_dsd or fmt in ("flac", "wav", "aiff", "aif", "wv", "ape", "alac")

    if is_lossless:
        if is_dsd:
            score = 2600
            tier = f"{fmt.upper()} DSD"
        elif fmt == "flac":
            score = 2020
            tier = "FLAC 无损"
        else:
            score = 2000
            tier = f"{fmt.upper() or 'LOSSLESS'} 无损"

        score += min((track.bit_depth or 0) * 15, 480)
        if track.sample_rate_hz:
            score += min((track.sample_rate_hz // 1000) * 2, 768)
        if track.bitrate_kbps:
            score += min(track.bitrate_kbps // 4, 2500)
    else:
        if fmt in ("m4a", "opus", "ogg"):
            score = 440
            tier = f"{fmt.upper()} 有损"
        else:
            score = 400
            tier = f"{fmt.upper() or 'AUDIO'} 有损"

        if track.sample_rate_hz:
            score += min(track.sample_rate_hz // 1000, 96)
        if track.bitrate_kbps:
            score += min(track.bitrate_kbps, 500)

    parts = [tier]
    if track.bit_depth and track.sample_rate_hz:
        parts.append(f"{track.bit_depth}bit/{track.sample_rate_hz / 1000:.1f}kHz")
    elif track.sample_rate_hz:
        parts.append(f"{track.sample_rate_hz / 1000:.1f}kHz")
    if track.bitrate_kbps:
        parts.append(f"{track.bitrate_kbps}kbps")
    return score, " · ".join(parts)


def _dedup_member_sort_key(m: dict[str, Any]) -> tuple[int, int, int, int, int]:
    """Strictly sort by audio quality score & bitrate first; break ties by metadata & folder."""
    meta_pts = (
        (2 if m.get("has_cover") else 0)
        + (2 if (m.get("has_embedded_lyrics") or m.get("has_sidecar_lrc")) else 0)
        + (1 if (m.get("title") and m.get("artist") and m.get("album")) else 0)
    )
    in_subdir = 1 if "/" in str(m.get("rel_path") or "").replace("\\", "/") else 0
    return (
        -int(m.get("quality_score") or 0),
        -int(m.get("bitrate_kbps") or 0),
        -meta_pts,
        -in_subdir,
        -int(m.get("file_size") or 0),
    )


_OPENCC_T2S: Optional[OpenCC] = None
_OPENCC_INIT_FAILED = False

_PUNCT_RE = re.compile(r"[^\w\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af]+", re.UNICODE)
_CJK_SPACE_RE = re.compile(
    r"(?<=[\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af])\s+(?=[\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af])"
)
_ARTIST_SPLIT_RE = re.compile(
    r"\s*[/&,、，;；|×]\s*|\s+(?:feat\.?|ft\.?|featuring|with)\s+",
    re.IGNORECASE,
)
_BRACKET_ANY_RE = re.compile(r"[\(\[（【][^)\]）】]*[\)\]）】]")
_BRACKET_CAPTURE_RE = re.compile(r"[\(\[（【]([^)\]）】]+)[\)\]）】]")
_DASH_SPACED_RE = re.compile(r"(?:\s+[-–—~～]\s*|\s*[-–—~～]\s+|\s*[—–]\s*).*$")
_DASH_TAG_RE = re.compile(
    r"-(?:《.*|.*(?:版|曲|live|remix|remaster|acoustic|unplugged|instrumental|karaoke|ktv|demo|edit|mix|ver\.?|version|ost|bgm|theme|feat\.?|ft\.?|cover|dj|伴奏|纯音乐|现场|演唱|原声|翻唱|重制|重录|完整|加长|精选|独唱|合唱|国语|粤语|日语|英文|钢琴|吉他|弦乐|交响|电音|变速)).*$",
    re.IGNORECASE,
)
_TRAILING_FEAT_RE = re.compile(r"\s+(?:feat\.?|ft\.?|featuring)\s+.*$", re.IGNORECASE)
_TRAILING_VARIANT_RE = re.compile(
    r"\s+(?:live(?:\s+.*)?|remix(?:\s+.*)?|remaster(?:ed)?(?:\s+.*)?|acoustic(?:\s+.*)?|unplugged(?:\s+.*)?|demo|instrumental|karaoke|ktv|radio\s+edit|single\s+version|album\s+version|extended(?:\s+(?:mix|version))?|clean|explicit|mono|stereo|deluxe|bonus\s+track|sped\s+up|slowed(?:\s+.*)?|dj版?|现场版?|伴奏|纯音乐|国语版?|粤语版?|日语版?|英文版?|完整版|加长版|重制版|重生版|钢琴版|吉他版|录音室版|mv版)$",
    re.IGNORECASE,
)
_TRAILING_YEAR_RE = re.compile(r"\s*(?:19|20)\d{2}$")
_YEAR_PREP_RE = re.compile(r"\b(?:of|in|from|since|to)$", re.IGNORECASE)
_GENERIC_ARTISTS = frozenset(
    {
        "variousartists",
        "various",
        "va",
        "群星",
        "合辑",
        "unknown",
        "unknownartist",
        "未知",
        "未知歌手",
        "未知艺术家",
        "纯音乐",
        "原声带",
        "ost",
    }
)
_PART_DIFF_CHARS = frozenset("一二三四五六七八九十上下前后男女")


def _to_simplified(text: str) -> str:
    global _OPENCC_T2S, _OPENCC_INIT_FAILED
    s = unicodedata.normalize("NFKC", text or "").strip()
    if not s:
        return ""
    if _OPENCC_T2S is None and not _OPENCC_INIT_FAILED:
        try:
            _OPENCC_T2S = OpenCC("t2s")
        except Exception as exc:
            logger.warning("OpenCC t2s init failed for variant dedup: %s", exc)
            _OPENCC_INIT_FAILED = True
    if _OPENCC_T2S is not None:
        try:
            return _OPENCC_T2S.convert(s)
        except Exception:
            return s
    return s


def _norm_variant_basic(text: str) -> str:
    s = (text or "").strip().lower()
    s = _PUNCT_RE.sub(" ", s)
    s = re.sub(r"\s+", " ", s).strip()
    return _CJK_SPACE_RE.sub("", s)


def extract_base_title(title: str) -> str:
    s = _to_simplified(title).lower()
    if not s:
        return ""
    for _ in range(2):
        cand = _BRACKET_ANY_RE.sub(" ", s).strip()
        if _norm_variant_basic(cand):
            s = cand
        else:
            break
    for rx in (_DASH_SPACED_RE, _DASH_TAG_RE):
        cand = rx.sub("", s).strip()
        if _norm_variant_basic(cand):
            s = cand
    for rx in (_TRAILING_FEAT_RE, _TRAILING_VARIANT_RE):
        cand = rx.sub("", s).strip()
        if _norm_variant_basic(cand):
            s = cand
    m = _TRAILING_YEAR_RE.search(s)
    if m:
        prefix = s[: m.start()].strip()
        if len(_norm_variant_basic(prefix)) >= 2 and not _YEAR_PREP_RE.search(prefix):
            s = prefix
    return _norm_variant_basic(s)


def extract_variant_artists(artist: str) -> set[str]:
    raw = _to_simplified(artist).lower()
    if not raw:
        return set()
    compact_all = re.sub(r"\s+", "", _PUNCT_RE.sub("", raw))
    if compact_all in _GENERIC_ARTISTS:
        return set()
    tokens: set[str] = set()
    for part in _ARTIST_SPLIT_RE.split(raw):
        part = part.strip()
        if not part:
            continue
        for inner in _BRACKET_CAPTURE_RE.findall(part):
            c = re.sub(r"\s+", "", _PUNCT_RE.sub("", inner))
            if len(c) >= 2 and c not in _GENERIC_ARTISTS:
                tokens.add(c)
        outer = _BRACKET_ANY_RE.sub(" ", part).strip()
        c_out = re.sub(r"\s+", "", _PUNCT_RE.sub("", outer))
        if c_out and c_out not in _GENERIC_ARTISTS:
            tokens.add(c_out)
            if re.search(r"[a-z]", c_out):
                cjk = "".join(re.findall(r"[\u4e00-\u9fff]+", c_out))
                if len(cjk) >= 2 and cjk not in _GENERIC_ARTISTS:
                    tokens.add(cjk)
    return tokens


def _is_near_identical_base_title(b1: str, b2: str) -> bool:
    if len(b1) < 6 or len(b2) < 6:
        return False
    if abs(len(b1) - len(b2)) > 2:
        return False
    if re.findall(r"\d+", b1) != re.findall(r"\d+", b2):
        return False
    if len(b1) == len(b2):
        diffs = [(c1, c2) for c1, c2 in zip(b1, b2) if c1 != c2]
        if diffs and all(c1 in _PART_DIFF_CHARS and c2 in _PART_DIFF_CHARS for c1, c2 in diffs):
            return False
    return SequenceMatcher(None, b1, b2).ratio() >= 0.90


class _UnionFind:
    def __init__(self) -> None:
        self.parent: dict[str, str] = {}

    def find(self, x: str) -> str:
        self.parent.setdefault(x, x)
        if self.parent[x] != x:
            self.parent[x] = self.find(self.parent[x])
        return self.parent[x]

    def union(self, a: str, b: str) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.parent[ra] = rb


class DedupEngine:
    """Three-dimension duplicate detector (hash / metadata / fingerprint) with quality ranking."""

    def __init__(
        self,
        db: Database,
        config: AppConfig,
        fingerprint_engine: FingerprintEngine,
        trash_service: TrashService,
        tag_engine: Optional[TagEngine] = None,
        organizer: Optional[Organizer] = None,
    ) -> None:
        self.db = db
        self.config = config
        self.fingerprint_engine = fingerprint_engine
        self.trash_service = trash_service
        self.tag_engine = tag_engine
        self.organizer = organizer

    async def scan(
        self,
        modes: Optional[list[str]] = None,
        extract_missing_fp: bool = False,
        progress_cb: Optional[Callable[[int, int, str], None]] = None,
    ) -> dict[str, Any]:
        active_modes = set(modes or ["hash", "metadata"])
        async with self.db.session_factory() as sess:
            rows = (await sess.execute(select(Track))).scalars().all()
        tracks = [t for t in rows if Path(t.path).is_file()]
        by_id = {t.id: t for t in tracks}

        exact_uf = _UnionFind()
        uf = _UnionFind()
        reasons_map: dict[tuple[str, str], set[str]] = defaultdict(set)
        total_steps = max(len(active_modes), 1)
        step = 0

        def _link_exact(a: str, b: str, reason: str) -> None:
            if a == b:
                return
            exact_uf.union(a, b)
            uf.union(a, b)
            key = (a, b) if a < b else (b, a)
            reasons_map[key].add(reason)

        def _link_variant(a: str, b: str) -> None:
            if a == b or exact_uf.find(a) == exact_uf.find(b):
                return
            uf.union(a, b)
            key = (a, b) if a < b else (b, a)
            reasons_map[key].add("variants")

        # 1. File SHA-256 exact hash deduplication (only hash files sharing size)
        if "hash" in active_modes:
            step += 1
            by_size: dict[int, list[Track]] = defaultdict(list)
            for t in tracks:
                if t.file_size > 0:
                    by_size[t.file_size].append(t)
            candidate_groups = [g for g in by_size.values() if len(g) >= 2]
            if progress_cb:
                progress_cb(step, total_steps, f"哈希去重：检测 {len(candidate_groups)} 组同大小文件")
            for grp in candidate_groups:
                by_hash: dict[str, list[str]] = defaultdict(list)
                for t in grp:
                    try:
                        digest = await asyncio.to_thread(_sha256_file, Path(t.path))
                        by_hash[digest].append(t.id)
                    except OSError:
                        continue
                for ids in by_hash.values():
                    if len(ids) >= 2:
                        base = ids[0]
                        for other in ids[1:]:
                            _link_exact(base, other, "hash")

        # 2. Normalized metadata + duration (±3s) deduplication
        if "metadata" in active_modes:
            step += 1
            if progress_cb:
                progress_cb(step, total_steps, "元数据去重：比对标准化歌名/歌手/时长")
            by_meta: dict[tuple[str, str], list[Track]] = defaultdict(list)
            for t in tracks:
                nt = normalize_text(t.title)
                na = normalize_text(t.artist)
                if nt and na:
                    by_meta[(na, nt)].append(t)
            for grp in by_meta.values():
                if len(grp) < 2:
                    continue
                for i in range(len(grp)):
                    for j in range(i + 1, len(grp)):
                        ta, tb = grp[i], grp[j]
                        if ta.duration_ms > 0 and tb.duration_ms > 0:
                            if abs(ta.duration_ms - tb.duration_ms) <= 3000:
                                _link_exact(ta.id, tb.id, "metadata")
                        else:
                            _link_exact(ta.id, tb.id, "metadata")

        # 3. Audio fingerprint deduplication
        if "fingerprint" in active_modes:
            step += 1
            if progress_cb:
                progress_cb(step, total_steps, "声纹去重：比对音频指纹")
            fp_map: dict[str, list[str]] = defaultdict(list)
            for t in tracks:
                fp = t.fingerprint or ""
                if not fp and extract_missing_fp and self.fingerprint_engine.is_available():
                    try:
                        _, fp = await self.fingerprint_engine.extract_fingerprint(Path(t.path))
                        async with self.db.session_factory() as sess:
                            row = await sess.get(Track, t.id)
                            if row is not None:
                                row.fingerprint = fp
                                await sess.commit()
                    except Exception:
                        continue
                if fp:
                    # Group by exact fingerprint or long prefix match
                    fp_map[fp[:64]].append(t.id)
            for ids in fp_map.values():
                if len(ids) >= 2:
                    base = ids[0]
                    for other in ids[1:]:
                        _link_exact(base, other, "fingerprint")

        # 4. Same-artist multi-version detection (manual review)
        if "variants" in active_modes:
            step += 1
            if progress_cb:
                progress_cb(step, total_steps, "多版本检测：比对同歌手同曲目不同版本")
            base_titles: dict[str, str] = {}
            artist_tokens: dict[str, set[str]] = {}
            by_artist: dict[str, list[str]] = defaultdict(list)
            for t in tracks:
                bt = extract_base_title(t.title)
                arts = extract_variant_artists(t.artist)
                base_titles[t.id] = bt
                artist_tokens[t.id] = arts
                if bt and arts:
                    for art in arts:
                        by_artist[art].append(t.id)
            for tids in by_artist.values():
                if len(tids) < 2:
                    continue
                by_bt: dict[str, list[str]] = defaultdict(list)
                for tid in tids:
                    by_bt[base_titles[tid]].append(tid)
                for grp in by_bt.values():
                    if len(grp) >= 2:
                        base = grp[0]
                        for other in grp[1:]:
                            _link_variant(base, other)
                long_bts = [b for b in by_bt if len(b) >= 6]
                for i in range(len(long_bts)):
                    for j in range(i + 1, len(long_bts)):
                        if _is_near_identical_base_title(long_bts[i], long_bts[j]):
                            _link_variant(by_bt[long_bts[i]][0], by_bt[long_bts[j]][0])

        # Build merged groups
        components: dict[str, list[str]] = defaultdict(list)
        for tid in uf.parent:
            components[uf.find(tid)].append(tid)

        groups: list[dict[str, Any]] = []
        total_reclaimable = 0

        for root_id, member_ids in components.items():
            if len(member_ids) < 2:
                continue
            members_ranked = []
            for mid in member_ids:
                t = by_id.get(mid)
                if t is None:
                    continue
                q_score, q_reason = compute_quality_score(t)
                members_ranked.append(
                    {
                        "track_id": t.id,
                        "path": t.path,
                        "rel_path": t.rel_path,
                        "title": t.title,
                        "artist": t.artist,
                        "album": t.album,
                        "format": t.format,
                        "lossless": t.lossless,
                        "bitrate_kbps": t.bitrate_kbps,
                        "sample_rate_hz": t.sample_rate_hz,
                        "bit_depth": t.bit_depth,
                        "duration_ms": t.duration_ms,
                        "file_size": t.file_size,
                        "has_cover": t.has_cover,
                        "has_embedded_lyrics": t.has_embedded_lyrics,
                        "has_sidecar_lrc": t.has_sidecar_lrc,
                        "quality_score": q_score,
                        "quality_label": q_reason,
                        "recommended_keep": False,
                    }
                )
            if len(members_ranked) < 2:
                continue

            members_ranked.sort(key=_dedup_member_sort_key)
            members_ranked[0]["recommended_keep"] = True
            reclaimable = sum(m["file_size"] for m in members_ranked[1:])
            total_reclaimable += reclaimable

            group_reasons: set[str] = set()
            for (a, b), rset in reasons_map.items():
                if uf.find(a) == root_id or uf.find(b) == root_id:
                    group_reasons.update(rset)

            manual_review = "variants" in group_reasons
            groups.append(
                {
                    "group_id": root_id,
                    "match_reasons": sorted(group_reasons),
                    "manual_review": manual_review,
                    "reclaimable_bytes": reclaimable,
                    "members": members_ranked,
                }
            )

        groups.sort(key=lambda g: (1 if g["manual_review"] else 0, -g["reclaimable_bytes"]))
        exact_group_count = sum(1 for g in groups if not g["manual_review"])
        variant_group_count = sum(1 for g in groups if g["manual_review"])
        report = {
            "generated_at": time.time(),
            "modes": sorted(active_modes),
            "scanned_tracks": len(tracks),
            "group_count": len(groups),
            "exact_group_count": exact_group_count,
            "variant_group_count": variant_group_count,
            "total_reclaimable_bytes": total_reclaimable,
            "groups": groups,
        }

        async with self.db.session_factory() as sess:
            existing = await sess.get(Setting, DEDUP_REPORT_KEY)
            if existing is None:
                sess.add(
                    Setting(
                        key=DEDUP_REPORT_KEY,
                        value_json=json.dumps(report, ensure_ascii=False),
                        updated_at=time.time(),
                    )
                )
            else:
                existing.value_json = json.dumps(report, ensure_ascii=False)
                existing.updated_at = time.time()
            await sess.commit()

        return report

    async def get_latest_report(self) -> dict[str, Any]:
        async with self.db.session_factory() as sess:
            row = await sess.get(Setting, DEDUP_REPORT_KEY)
            if row is None:
                return {
                    "generated_at": None,
                    "modes": [],
                    "scanned_tracks": 0,
                    "group_count": 0,
                    "exact_group_count": 0,
                    "variant_group_count": 0,
                    "total_reclaimable_bytes": 0,
                    "groups": [],
                }
            try:
                return json.loads(row.value_json)
            except json.JSONDecodeError:
                return {
                    "generated_at": None,
                    "groups": [],
                    "group_count": 0,
                    "exact_group_count": 0,
                    "variant_group_count": 0,
                    "total_reclaimable_bytes": 0,
                }

    async def _persist_pruned_report(self, report: dict[str, Any], removed_ids: set[str]) -> None:
        new_groups = []
        new_reclaim = 0
        for g in report.get("groups", []):
            members = [m for m in g.get("members", []) if m.get("track_id") not in removed_ids]
            if len(members) >= 2:
                if not any(m.get("recommended_keep") for m in members):
                    members[0]["recommended_keep"] = True
                g["members"] = members
                g["reclaimable_bytes"] = sum(m["file_size"] for m in members[1:])
                new_reclaim += g["reclaimable_bytes"]
                new_groups.append(g)
        report["groups"] = new_groups
        report["group_count"] = len(new_groups)
        report["exact_group_count"] = sum(1 for g in new_groups if not g.get("manual_review"))
        report["variant_group_count"] = sum(1 for g in new_groups if g.get("manual_review"))
        report["total_reclaimable_bytes"] = new_reclaim
        async with self.db.session_factory() as sess:
            row = await sess.get(Setting, DEDUP_REPORT_KEY)
            if row is not None:
                row.value_json = json.dumps(report, ensure_ascii=False)
                row.updated_at = time.time()
                await sess.commit()

    def _run_inherit_io(
        self,
        target_path: Path,
        donor_paths: list[Path],
        settings: Any,
        write_mode: WriteMode,
        inherit_mode: str,
        suppress_fn: Optional[Callable[[Path], None]],
    ) -> tuple[Any, Any, list[str]]:
        assert self.tag_engine is not None
        donor_meta, donor_cover, donor_cover_mime = _merge_donor_bundle(
            self.tag_engine, donor_paths
        )
        if donor_cover:
            try:
                donor_cover, donor_cover_mime = normalize_cover_bytes(
                    donor_cover, to_jpeg=settings.normalize_cover_to_jpeg
                )
            except Exception as exc:
                logger.warning("Cover normalization skipped during dedup inherit: %s", exc)

        if suppress_fn:
            suppress_fn(target_path)

        write_res = self.tag_engine.write(
            target_path,
            donor_meta,
            cover_bytes=donor_cover,
            cover_mime=donor_cover_mime or "image/jpeg",
            mode=write_mode,
            update_cover=donor_cover is not None,
        )

        latest = self.tag_engine.read(target_path, include_cover=True)
        sidecars_written: list[str] = []
        need_sidecars = bool(write_res.applied_fields) or (
            settings.write_sidecar_lrc
            and bool((latest.metadata.lyrics or "").strip())
            and not target_path.with_suffix(".lrc").is_file()
        )
        if self.organizer is not None and need_sidecars:
            sidecars_written = self.organizer.write_sidecars(
                target_path,
                latest.metadata,
                donor_cover or latest.cover_bytes,
                settings,
                overwrite_existing=(inherit_mode == "prefer_discarded"),
                suppress_fn=suppress_fn,
            )
        return write_res, latest, sidecars_written

    async def _inherit_single_group_metadata(
        self,
        target_member: dict[str, Any],
        discarded_members: list[dict[str, Any]],
        settings: Any,
        inherit_mode: str = "fill_missing",
        suppress_fn: Optional[Callable[[Path], None]] = None,
        batch_task_id: Optional[str] = None,
    ) -> Optional[dict[str, Any]]:
        if self.tag_engine is None:
            return None

        target_id = str(target_member.get("track_id") or "")
        if not target_id:
            return None

        write_mode: WriteMode = (
            "overwrite_all" if inherit_mode == "prefer_discarded" else "fill_missing"
        )
        try:
            async with self.db.session_factory() as sess:
                target_track = await sess.get(Track, target_id)
                if target_track is None:
                    return None
                target_path = Path(target_track.path)
                if not target_path.is_file():
                    return None

                donor_paths: list[Path] = []
                for m in discarded_members:
                    mid = str(m.get("track_id") or "")
                    donor_row = await sess.get(Track, mid) if mid else None
                    d_path = (
                        Path(donor_row.path)
                        if donor_row is not None
                        else Path(str(m.get("path") or ""))
                    )
                    if d_path.is_file():
                        donor_paths.append(d_path)

            if not donor_paths:
                return None

            write_res, latest, sidecars_written = await asyncio.to_thread(
                self._run_inherit_io,
                target_path,
                donor_paths,
                settings,
                write_mode,
                inherit_mode,
                suppress_fn,
            )

            if not (write_res.applied_fields or sidecars_written):
                return None

            op_id: Optional[str] = None
            stat = target_path.stat()
            async with self.db.session_factory() as sess:
                if write_res.applied_fields:
                    op = OperationLog(
                        batch_task_id=batch_task_id,
                        track_id=target_id,
                        op_type="tag_write",
                        old_path=str(target_path),
                        new_path=str(target_path),
                        before_meta_json=json.dumps(write_res.before_meta, ensure_ascii=False),
                        after_meta_json=json.dumps(write_res.after_meta, ensure_ascii=False),
                        before_cover_hash=write_res.before_cover_hash,
                        after_cover_hash=write_res.after_cover_hash,
                        created_at=time.time(),
                    )
                    sess.add(op)
                    await sess.flush()
                    op_id = op.id

                t_row = await sess.get(Track, target_id)
                if t_row is not None:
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
                        setattr(t_row, fld, str(getattr(latest.metadata, fld, "") or ""))
                    t_row.has_cover = bool(latest.metadata.has_cover) or any(
                        (target_path.parent / f).is_file()
                        for f in ("cover.jpg", "album.jpg", "cover.png", "album.png")
                    )
                    t_row.has_embedded_lyrics = bool((latest.metadata.lyrics or "").strip())
                    t_row.has_sidecar_lrc = target_path.with_suffix(".lrc").is_file()
                    t_row.file_size = stat.st_size
                    t_row.mtime_ns = stat.st_mtime_ns
                    if op_id:
                        t_row.last_op_id = op_id
                    t_row.updated_at = time.time()
                    q_score, q_label = compute_quality_score(t_row)
                    target_member["title"] = t_row.title
                    target_member["artist"] = t_row.artist
                    target_member["album"] = t_row.album
                    target_member["has_cover"] = t_row.has_cover
                    target_member["has_embedded_lyrics"] = t_row.has_embedded_lyrics
                    target_member["has_sidecar_lrc"] = t_row.has_sidecar_lrc
                    target_member["file_size"] = t_row.file_size
                    target_member["quality_score"] = q_score
                    target_member["quality_label"] = q_label
                await sess.commit()

            return {
                "track_id": target_id,
                "applied_fields": write_res.applied_fields,
                "sidecars_written": sidecars_written,
            }
        except Exception as exc:
            logger.warning("Metadata inheritance failed for kept track %s: %s", target_id, exc)
            return None

    async def quarantine_tracks(
        self,
        track_ids: list[str],
        suppress_fn: Optional[Callable[[Path], None]] = None,
        inherit_metadata: bool = True,
        inherit_mode: str = "fill_missing",
        batch_task_id: Optional[str] = None,
        progress_cb: Optional[Callable[[int, int, str], Awaitable[None]]] = None,
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> dict[str, Any]:
        unique_ids = list(dict.fromkeys(str(tid) for tid in track_ids if tid))
        total = len(unique_ids)
        quarantine_set = set(unique_ids)
        quarantined = 0
        freed_bytes = 0
        done = 0
        cancelled = False
        errors: list[dict[str, str]] = []
        removed_ids: set[str] = set()
        inherited_details: list[dict[str, Any]] = []

        report = await self.get_latest_report()
        settings = await load_settings(self.db)

        grouped_ids: set[str] = set()
        group_batches: list[tuple[Optional[dict[str, Any]], list[dict[str, Any]], list[str]]] = []
        for g in report.get("groups", []):
            members = g.get("members") or []
            discarded = [m for m in members if m.get("track_id") in quarantine_set]
            if not discarded:
                continue
            kept = [m for m in members if m.get("track_id") not in quarantine_set]
            d_ids = [str(m.get("track_id") or "") for m in discarded if m.get("track_id")]
            grouped_ids.update(d_ids)
            group_batches.append((kept[0] if kept else None, discarded, d_ids))

        orphan_ids = [tid for tid in unique_ids if tid not in grouped_ids]

        async def _trash_one(tid: str) -> None:
            nonlocal quarantined, freed_bytes
            async with self.db.session_factory() as sess:
                track = await sess.get(Track, tid)
                if track is None:
                    return
                path = Path(track.path)
                snapshot = {
                    "title": track.title,
                    "artist": track.artist,
                    "album": track.album,
                    "format": track.format,
                    "duration_ms": track.duration_ms,
                }
                fsize = track.file_size
            await self.trash_service.move_to_trash(
                path,
                reason="dedup",
                meta_snapshot=snapshot,
                suppress_fn=suppress_fn,
            )
            quarantined += 1
            freed_bytes += fsize
            removed_ids.add(tid)

        for kept_member, discarded_members, d_ids in group_batches:
            if cancel_check and cancel_check():
                cancelled = True
                break

            if inherit_metadata and self.tag_engine is not None and kept_member is not None:
                if progress_cb is not None:
                    label = (
                        f"{kept_member.get('artist') or ''} - {kept_member.get('title') or kept_member.get('rel_path') or ''}"
                    ).strip(" -")
                    await progress_cb(done, total, f"继承元数据 ({done + 1}/{total})：{label}")
                detail = await self._inherit_single_group_metadata(
                    kept_member,
                    discarded_members,
                    settings,
                    inherit_mode=inherit_mode,
                    suppress_fn=suppress_fn,
                    batch_task_id=batch_task_id,
                )
                if detail is not None:
                    inherited_details.append(detail)

            for tid in d_ids:
                if cancel_check and cancel_check():
                    cancelled = True
                    break
                try:
                    await _trash_one(tid)
                except Exception as exc:
                    errors.append({"track_id": tid, "error": str(exc)})
                done += 1
                if progress_cb is not None:
                    await progress_cb(
                        done,
                        total,
                        f"已隔离 {done}/{total}（已继承元数据 {len(inherited_details)} 组）",
                    )
                if done % 20 == 0:
                    await self._persist_pruned_report(report, removed_ids)

            if cancelled:
                break

        if not cancelled:
            for tid in orphan_ids:
                if cancel_check and cancel_check():
                    cancelled = True
                    break
                try:
                    await _trash_one(tid)
                except Exception as exc:
                    errors.append({"track_id": tid, "error": str(exc)})
                done += 1
                if progress_cb is not None:
                    await progress_cb(
                        done,
                        total,
                        f"已隔离 {done}/{total}（已继承元数据 {len(inherited_details)} 组）",
                    )
                if done % 20 == 0:
                    await self._persist_pruned_report(report, removed_ids)

        if removed_ids or inherited_details:
            await self._persist_pruned_report(report, removed_ids)

        return {
            "ok": True,
            "quarantined": quarantined,
            "freed_bytes": freed_bytes,
            "metadata_inherited": len(inherited_details),
            "inherited_details": inherited_details,
            "cancelled": cancelled,
            "errors": errors,
        }
