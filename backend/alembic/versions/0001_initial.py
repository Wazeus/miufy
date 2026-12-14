"""Initial Miufy M1 schema.

Revision ID: 0001_initial
Revises:
Create Date: 2026-12-13
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "0001_initial"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "tracks",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("path", sa.Text(), nullable=False, unique=True),
        sa.Column("rel_path", sa.Text(), nullable=False, server_default=""),
        sa.Column("library_root", sa.Text(), nullable=False, server_default=""),
        sa.Column("file_size", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("mtime_ns", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("format", sa.String(16), nullable=False, server_default=""),
        sa.Column("duration_ms", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("bitrate_kbps", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("sample_rate_hz", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("bit_depth", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("channels", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("lossless", sa.Boolean(), nullable=False, server_default=sa.text("0")),
        sa.Column("title", sa.Text(), nullable=False, server_default=""),
        sa.Column("artist", sa.Text(), nullable=False, server_default=""),
        sa.Column("album", sa.Text(), nullable=False, server_default=""),
        sa.Column("album_artist", sa.Text(), nullable=False, server_default=""),
        sa.Column("date", sa.String(32), nullable=False, server_default=""),
        sa.Column("year", sa.String(16), nullable=False, server_default=""),
        sa.Column("track_number", sa.String(16), nullable=False, server_default=""),
        sa.Column("track_total", sa.String(16), nullable=False, server_default=""),
        sa.Column("disc_number", sa.String(16), nullable=False, server_default=""),
        sa.Column("disc_total", sa.String(16), nullable=False, server_default=""),
        sa.Column("genre", sa.Text(), nullable=False, server_default=""),
        sa.Column("comment", sa.Text(), nullable=False, server_default=""),
        sa.Column("isrc", sa.String(64), nullable=False, server_default=""),
        sa.Column("musicbrainz_recording_id", sa.String(64), nullable=False, server_default=""),
        sa.Column("has_cover", sa.Boolean(), nullable=False, server_default=sa.text("0")),
        sa.Column("has_embedded_lyrics", sa.Boolean(), nullable=False, server_default=sa.text("0")),
        sa.Column("has_sidecar_lrc", sa.Boolean(), nullable=False, server_default=sa.text("0")),
        sa.Column("fingerprint", sa.Text(), nullable=True),
        sa.Column("scrape_status", sa.String(24), nullable=False, server_default="pending"),
        sa.Column("organized_fingerprint", sa.String(64), nullable=False, server_default=""),
        sa.Column("last_op_id", sa.String(32), nullable=True),
        sa.Column("created_at", sa.Float(), nullable=False),
        sa.Column("updated_at", sa.Float(), nullable=False),
    )
    op.create_index("ix_tracks_rel_path", "tracks", ["rel_path"])
    op.create_index("ix_tracks_artist_album", "tracks", ["artist", "album"])
    op.create_index("ix_tracks_scrape_status", "tracks", ["scrape_status"])
    op.create_index("ix_tracks_mtime_ns", "tracks", ["mtime_ns"])

    op.create_table(
        "review_items",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("track_id", sa.String(32), sa.ForeignKey("tracks.id", ondelete="SET NULL"), nullable=True),
        sa.Column("source_path", sa.Text(), nullable=False),
        sa.Column("reason", sa.String(32), nullable=False, server_default="low_score"),
        sa.Column("best_score", sa.Float(), nullable=False, server_default="0"),
        sa.Column("candidates_json", sa.Text(), nullable=False, server_default="[]"),
        sa.Column("note", sa.Text(), nullable=False, server_default=""),
        sa.Column("status", sa.String(24), nullable=False, server_default="open"),
        sa.Column("created_at", sa.Float(), nullable=False),
        sa.Column("resolved_at", sa.Float(), nullable=True),
    )
    op.create_index("ix_review_items_status", "review_items", ["status"])
    op.create_index("ix_review_items_track_id", "review_items", ["track_id"])

    op.create_table(
        "tasks",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("type", sa.String(32), nullable=False),
        sa.Column("status", sa.String(24), nullable=False, server_default="queued"),
        sa.Column("progress_current", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("progress_total", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("message", sa.Text(), nullable=False, server_default=""),
        sa.Column("payload_json", sa.Text(), nullable=False, server_default="{}"),
        sa.Column("result_summary_json", sa.Text(), nullable=False, server_default="{}"),
        sa.Column("error_message", sa.Text(), nullable=False, server_default=""),
        sa.Column("created_at", sa.Float(), nullable=False),
        sa.Column("started_at", sa.Float(), nullable=True),
        sa.Column("finished_at", sa.Float(), nullable=True),
    )
    op.create_index("ix_tasks_status", "tasks", ["status"])
    op.create_index("ix_tasks_type", "tasks", ["type"])
    op.create_index("ix_tasks_created_at", "tasks", ["created_at"])

    op.create_table(
        "operation_logs",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("batch_task_id", sa.String(32), nullable=True),
        sa.Column("track_id", sa.String(32), nullable=True),
        sa.Column("op_type", sa.String(32), nullable=False),
        sa.Column("old_path", sa.Text(), nullable=False, server_default=""),
        sa.Column("new_path", sa.Text(), nullable=False, server_default=""),
        sa.Column("before_meta_json", sa.Text(), nullable=False, server_default="{}"),
        sa.Column("after_meta_json", sa.Text(), nullable=False, server_default="{}"),
        sa.Column("before_cover_hash", sa.String(64), nullable=True),
        sa.Column("after_cover_hash", sa.String(64), nullable=True),
        sa.Column("reverted", sa.Boolean(), nullable=False, server_default=sa.text("0")),
        sa.Column("created_at", sa.Float(), nullable=False),
    )
    op.create_index("ix_operation_logs_batch_task_id", "operation_logs", ["batch_task_id"])
    op.create_index("ix_operation_logs_track_id", "operation_logs", ["track_id"])
    op.create_index("ix_operation_logs_reverted", "operation_logs", ["reverted"])

    op.create_table(
        "trash_items",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("orig_path", sa.Text(), nullable=False),
        sa.Column("trash_path", sa.Text(), nullable=False),
        sa.Column("reason", sa.String(32), nullable=False, server_default="manual"),
        sa.Column("file_size", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("meta_snapshot_json", sa.Text(), nullable=False, server_default="{}"),
        sa.Column("status", sa.String(24), nullable=False, server_default="trashed"),
        sa.Column("created_at", sa.Float(), nullable=False),
        sa.Column("resolved_at", sa.Float(), nullable=True),
    )
    op.create_index("ix_trash_items_status", "trash_items", ["status"])
    op.create_index("ix_trash_items_created_at", "trash_items", ["created_at"])

    op.create_table(
        "settings",
        sa.Column("key", sa.String(128), primary_key=True),
        sa.Column("value_json", sa.Text(), nullable=False, server_default="{}"),
        sa.Column("updated_at", sa.Float(), nullable=False),
    )

    op.create_table(
        "scraper_cache",
        sa.Column("cache_key", sa.String(128), primary_key=True),
        sa.Column("provider", sa.String(32), nullable=False),
        sa.Column("response_json", sa.Text(), nullable=False, server_default="{}"),
        sa.Column("expires_at", sa.Float(), nullable=False),
        sa.Column("created_at", sa.Float(), nullable=False),
    )
    op.create_index("ix_scraper_cache_expires_at", "scraper_cache", ["expires_at"])


def downgrade() -> None:
    op.drop_table("scraper_cache")
    op.drop_table("settings")
    op.drop_table("trash_items")
    op.drop_table("operation_logs")
    op.drop_table("tasks")
    op.drop_table("review_items")
    op.drop_table("tracks")
