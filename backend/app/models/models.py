from __future__ import annotations

import time
import uuid
from typing import Optional

from sqlalchemy import Boolean, Float, ForeignKey, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


def _now_ts() -> float:
    return time.time()


def _new_id() -> str:
    return uuid.uuid4().hex


class Track(Base):
    __tablename__ = "tracks"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_new_id)
    path: Mapped[str] = mapped_column(Text, unique=True, nullable=False)
    rel_path: Mapped[str] = mapped_column(Text, nullable=False, default="")
    library_root: Mapped[str] = mapped_column(Text, nullable=False, default="")

    file_size: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    mtime_ns: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    format: Mapped[str] = mapped_column(String(16), nullable=False, default="")
    duration_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    bitrate_kbps: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    sample_rate_hz: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    bit_depth: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    channels: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    lossless: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)

    title: Mapped[str] = mapped_column(Text, nullable=False, default="")
    artist: Mapped[str] = mapped_column(Text, nullable=False, default="")
    album: Mapped[str] = mapped_column(Text, nullable=False, default="")
    album_artist: Mapped[str] = mapped_column(Text, nullable=False, default="")
    date: Mapped[str] = mapped_column(String(32), nullable=False, default="")
    year: Mapped[str] = mapped_column(String(16), nullable=False, default="")
    track_number: Mapped[str] = mapped_column(String(16), nullable=False, default="")
    track_total: Mapped[str] = mapped_column(String(16), nullable=False, default="")
    disc_number: Mapped[str] = mapped_column(String(16), nullable=False, default="")
    disc_total: Mapped[str] = mapped_column(String(16), nullable=False, default="")
    genre: Mapped[str] = mapped_column(Text, nullable=False, default="")
    comment: Mapped[str] = mapped_column(Text, nullable=False, default="")
    isrc: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    musicbrainz_recording_id: Mapped[str] = mapped_column(String(64), nullable=False, default="")

    has_cover: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    has_embedded_lyrics: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    has_sidecar_lrc: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    fingerprint: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    scrape_status: Mapped[str] = mapped_column(String(24), nullable=False, default="pending")
    organized_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    last_op_id: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)

    created_at: Mapped[float] = mapped_column(Float, nullable=False, default=_now_ts)
    updated_at: Mapped[float] = mapped_column(Float, nullable=False, default=_now_ts, onupdate=_now_ts)

    __table_args__ = (
        Index("ix_tracks_rel_path", "rel_path"),
        Index("ix_tracks_artist_album", "artist", "album"),
        Index("ix_tracks_scrape_status", "scrape_status"),
        Index("ix_tracks_mtime_ns", "mtime_ns"),
    )


class ReviewItem(Base):
    __tablename__ = "review_items"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_new_id)
    track_id: Mapped[Optional[str]] = mapped_column(
        String(32), ForeignKey("tracks.id", ondelete="SET NULL"), nullable=True
    )
    source_path: Mapped[str] = mapped_column(Text, nullable=False)
    reason: Mapped[str] = mapped_column(String(32), nullable=False, default="low_score")
    best_score: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    candidates_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    note: Mapped[str] = mapped_column(Text, nullable=False, default="")
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="open")
    created_at: Mapped[float] = mapped_column(Float, nullable=False, default=_now_ts)
    resolved_at: Mapped[Optional[float]] = mapped_column(Float, nullable=True)

    __table_args__ = (
        Index("ix_review_items_status", "status"),
        Index("ix_review_items_track_id", "track_id"),
    )


class Task(Base):
    __tablename__ = "tasks"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_new_id)
    type: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="queued")
    progress_current: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    progress_total: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    message: Mapped[str] = mapped_column(Text, nullable=False, default="")
    payload_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    result_summary_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    error_message: Mapped[str] = mapped_column(Text, nullable=False, default="")
    created_at: Mapped[float] = mapped_column(Float, nullable=False, default=_now_ts)
    started_at: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    finished_at: Mapped[Optional[float]] = mapped_column(Float, nullable=True)

    __table_args__ = (
        Index("ix_tasks_status", "status"),
        Index("ix_tasks_type", "type"),
        Index("ix_tasks_created_at", "created_at"),
    )


class OperationLog(Base):
    __tablename__ = "operation_logs"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_new_id)
    batch_task_id: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    track_id: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    op_type: Mapped[str] = mapped_column(String(32), nullable=False)
    old_path: Mapped[str] = mapped_column(Text, nullable=False, default="")
    new_path: Mapped[str] = mapped_column(Text, nullable=False, default="")
    before_meta_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    after_meta_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    before_cover_hash: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    after_cover_hash: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    reverted: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[float] = mapped_column(Float, nullable=False, default=_now_ts)

    __table_args__ = (
        Index("ix_operation_logs_batch_task_id", "batch_task_id"),
        Index("ix_operation_logs_track_id", "track_id"),
        Index("ix_operation_logs_reverted", "reverted"),
    )


class TrashItem(Base):
    __tablename__ = "trash_items"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_new_id)
    orig_path: Mapped[str] = mapped_column(Text, nullable=False)
    trash_path: Mapped[str] = mapped_column(Text, nullable=False)
    reason: Mapped[str] = mapped_column(String(32), nullable=False, default="manual")
    file_size: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    meta_snapshot_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="trashed")
    created_at: Mapped[float] = mapped_column(Float, nullable=False, default=_now_ts)
    resolved_at: Mapped[Optional[float]] = mapped_column(Float, nullable=True)

    __table_args__ = (
        Index("ix_trash_items_status", "status"),
        Index("ix_trash_items_created_at", "created_at"),
    )


class Setting(Base):
    __tablename__ = "settings"

    key: Mapped[str] = mapped_column(String(128), primary_key=True)
    value_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    updated_at: Mapped[float] = mapped_column(Float, nullable=False, default=_now_ts, onupdate=_now_ts)


class ScraperCache(Base):
    __tablename__ = "scraper_cache"

    cache_key: Mapped[str] = mapped_column(String(128), primary_key=True)
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    response_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    expires_at: Mapped[float] = mapped_column(Float, nullable=False)
    created_at: Mapped[float] = mapped_column(Float, nullable=False, default=_now_ts)

    __table_args__ = (Index("ix_scraper_cache_expires_at", "expires_at"),)
