from __future__ import annotations

from typing import Any, Literal, Optional

from pydantic import BaseModel, Field


# -------- Auth --------
class LoginRequest(BaseModel):
    username: str = Field(..., min_length=1, max_length=64)
    password: str = Field(..., min_length=1, max_length=128)


class SetupRequest(BaseModel):
    username: str = Field(..., min_length=1, max_length=64)
    password: str = Field(..., min_length=6, max_length=128)


class ChangePasswordRequest(BaseModel):
    current_password: str = Field(..., min_length=1)
    new_password: str = Field(..., min_length=6, max_length=128)


# -------- Files / Tracks --------
class ScanRequest(BaseModel):
    force: bool = False


class TrackUpdateRequest(BaseModel):
    title: Optional[str] = None
    artist: Optional[str] = None
    album: Optional[str] = None
    album_artist: Optional[str] = None
    date: Optional[str] = None
    year: Optional[str] = None
    track_number: Optional[str] = None
    track_total: Optional[str] = None
    disc_number: Optional[str] = None
    disc_total: Optional[str] = None
    genre: Optional[str] = None
    lyrics: Optional[str] = None
    comment: Optional[str] = None
    isrc: Optional[str] = None
    musicbrainz_recording_id: Optional[str] = None
    write_sidecar_lrc: bool = True


class BatchEditRequest(BaseModel):
    track_ids: list[str] = Field(..., min_length=1)
    fields: dict[str, str] = Field(default_factory=dict)
    mode: Literal["fill_missing", "overwrite_selected", "overwrite_all"] = "overwrite_selected"


# -------- Scrape --------
class ScrapeSearchRequest(BaseModel):
    track_id: Optional[str] = None
    title: str = ""
    artist: str = ""
    album: str = ""
    duration_ms: int = 0
    providers: Optional[list[str]] = None
    force_refresh: bool = False


class ScrapeApplyRequest(BaseModel):
    track_id: str
    candidate: dict[str, Any]
    mode: Literal["fill_missing", "overwrite_selected", "overwrite_all"] = "fill_missing"
    selected_fields: Optional[list[str]] = None
    organize_after: bool = False


class ScrapeBatchRequest(BaseModel):
    track_ids: list[str] = Field(..., min_length=1)
    mode: Optional[Literal["fill_missing", "overwrite_selected", "overwrite_all"]] = None
    organize_after: bool = True


# -------- Reviews --------
class ReviewApproveRequest(BaseModel):
    candidate: dict[str, Any]
    mode: Literal["fill_missing", "overwrite_selected", "overwrite_all"] = "fill_missing"
    selected_fields: Optional[list[str]] = None
    move_file: bool = True


class ReviewBatchApproveRequest(BaseModel):
    review_ids: list[str] = Field(..., min_length=1)
    mode: Literal["fill_missing", "overwrite_selected", "overwrite_all"] = "fill_missing"
    move_file: bool = True


# -------- Organize --------
class OrganizePreviewRequest(BaseModel):
    track_ids: list[str] = Field(..., min_length=1)
    template: Optional[str] = None


class OrganizeExecuteRequest(BaseModel):
    track_ids: list[str] = Field(..., min_length=1)
    write_sidecars: bool = True


# -------- LLM Assisted Scraping --------
class LlmTestRequest(BaseModel):
    base_url: str = ""
    api_key: str = ""
    model: str = ""
    proxy: str = ""
    timeout_sec: Optional[float] = Field(default=None, gt=3.0, le=120.0)


class ReviewLlmScrapeRequest(BaseModel):
    user_hint: str = ""
    enrich_online: bool = True


class ScrapeLlmRequest(BaseModel):
    track_id: str
    title: str = ""
    artist: str = ""
    album: str = ""
    existing_candidates: list[dict[str, Any]] = Field(default_factory=list)
    user_hint: str = ""
    enrich_online: bool = True
