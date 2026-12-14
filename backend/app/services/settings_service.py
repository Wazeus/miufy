from __future__ import annotations

import json
import time
from typing import Any, Literal

from pydantic import BaseModel, Field

from app.db import Database
from app.models import Setting

RUNTIME_SETTINGS_KEY = "runtime.config"
MASK_PLACEHOLDER = "••••••••"


class SourceConfig(BaseModel):
    name: str
    display_name: str
    enabled: bool = True
    priority: int = 1
    rate_limit_qps: float = Field(default=2.0, gt=0.05, le=20.0)
    proxy: str = ""
    cookie: str = ""
    api_key: str = ""
    timeout_sec: float = Field(default=10.0, gt=1.0, le=60.0)


def default_sources() -> list[SourceConfig]:
    return [
        SourceConfig(name="netease", display_name="网易云音乐", enabled=True, priority=1, rate_limit_qps=2.0),
        SourceConfig(name="qq", display_name="QQ音乐", enabled=True, priority=2, rate_limit_qps=2.0),
        SourceConfig(name="kugou", display_name="酷狗音乐", enabled=True, priority=3, rate_limit_qps=2.0),
        SourceConfig(name="itunes", display_name="iTunes / Apple Music", enabled=True, priority=4, rate_limit_qps=3.0),
        SourceConfig(name="musicbrainz", display_name="MusicBrainz", enabled=True, priority=5, rate_limit_qps=1.0),
        SourceConfig(name="lrclib", display_name="LRCLIB", enabled=True, priority=6, rate_limit_qps=2.0),
    ]


DEFAULT_ORGANIZE_TEMPLATE = "{album_artist}/[{year}] {album}/{track} - {title}.{ext}"


class RuntimeSettings(BaseModel):
    # Organization template & naming
    organize_template: str = DEFAULT_ORGANIZE_TEMPLATE
    case_insensitive_dir_reuse: bool = True

    # Sidecar files
    write_sidecar_lrc: bool = True
    write_album_cover_jpg: bool = True
    write_album_jpg: bool = True
    write_artist_images: bool = False
    normalize_cover_to_jpeg: bool = True

    # Scraping & write strategy
    confidence_threshold: int = Field(default=85, ge=0, le=100)
    auto_write_mode: Literal["fill_missing", "overwrite_selected", "overwrite_all"] = "fill_missing"
    bilingual_lyrics: bool = True
    bilingual_tolerance_ms: int = Field(default=300, ge=50, le=2000)
    cache_ttl_days: int = Field(default=7, ge=0, le=90)
    global_proxy: str = ""
    acoustid_api_key: str = ""

    # OpenAI-compatible LLM (manual trigger only for low-confidence review)
    llm_base_url: str = "https://api.openai.com/v1"
    llm_api_key: str = ""
    llm_model: str = "gpt-4o-mini"
    llm_proxy: str = ""
    llm_timeout_sec: float = Field(default=30.0, gt=3.0, le=120.0)
    llm_enable_tools: bool = True
    llm_web_search_provider: Literal["builtin", "tavily", "bocha", "serper", "searxng"] = "builtin"
    llm_web_search_api_key: str = ""
    llm_web_search_url: str = ""

    # Watcher
    watcher_enabled: bool = True
    watch_music_root: bool = True
    extra_watch_dirs: list[str] = Field(default_factory=list)
    watcher_debounce_sec: float = Field(default=8.0, ge=0.5, le=120.0)
    watcher_poll_interval_sec: int = Field(default=600, ge=10, le=86400)

    # Excludes (aligned with fnOS /vol1/1000/Music)
    exclude_dirs: list[str] = Field(
        default_factory=lambda: [
            "attachments",
            "_cleanup_report",
            "@eaDir",
            "#recycle",
            ".miufy_trash",
        ]
    )
    exclude_globs: list[str] = Field(
        default_factory=lambda: [
            ".*",
            "*.db",
            "*.csv",
            "*.py",
            "*.pyc",
            "*.tmp",
            "*.part",
            "*.crdownload",
        ]
    )

    # Multi-source scraper configs
    sources: list[SourceConfig] = Field(default_factory=default_sources)

    def sorted_enabled_sources(self) -> list[SourceConfig]:
        return sorted([s for s in self.sources if s.enabled], key=lambda s: s.priority)

    def get_source(self, name: str) -> SourceConfig | None:
        for s in self.sources:
            if s.name == name:
                return s
        return None

    def masked(self) -> dict[str, Any]:
        data = self.model_dump()
        if data.get("acoustid_api_key"):
            data["acoustid_api_key"] = MASK_PLACEHOLDER
        if data.get("llm_api_key"):
            data["llm_api_key"] = MASK_PLACEHOLDER
        if data.get("llm_web_search_api_key"):
            data["llm_web_search_api_key"] = MASK_PLACEHOLDER
        for src in data.get("sources", []):
            if src.get("cookie"):
                src["cookie"] = MASK_PLACEHOLDER
            if src.get("api_key"):
                src["api_key"] = MASK_PLACEHOLDER
        return data


def _merge_secrets(existing: RuntimeSettings, incoming: RuntimeSettings) -> RuntimeSettings:
    """Keep previously saved secrets when the client submits mask placeholders."""
    if incoming.acoustid_api_key == MASK_PLACEHOLDER:
        incoming.acoustid_api_key = existing.acoustid_api_key
    if incoming.llm_api_key == MASK_PLACEHOLDER:
        incoming.llm_api_key = existing.llm_api_key
    if incoming.llm_web_search_api_key == MASK_PLACEHOLDER:
        incoming.llm_web_search_api_key = existing.llm_web_search_api_key

    existing_by_name = {s.name: s for s in existing.sources}
    for src in incoming.sources:
        prev = existing_by_name.get(src.name)
        if prev is None:
            continue
        if src.cookie == MASK_PLACEHOLDER:
            src.cookie = prev.cookie
        if src.api_key == MASK_PLACEHOLDER:
            src.api_key = prev.api_key

    # Ensure built-in sources stay present if omitted
    incoming_names = {s.name for s in incoming.sources}
    for default_src in default_sources():
        if default_src.name not in incoming_names:
            incoming.sources.append(existing_by_name.get(default_src.name, default_src))

    return incoming


async def load_settings(db: Database) -> RuntimeSettings:
    async with db.session_factory() as sess:
        row = await sess.get(Setting, RUNTIME_SETTINGS_KEY)
        if row is None:
            defaults = RuntimeSettings()
            sess.add(
                Setting(
                    key=RUNTIME_SETTINGS_KEY,
                    value_json=defaults.model_dump_json(),
                    updated_at=time.time(),
                )
            )
            await sess.commit()
            return defaults
        try:
            raw = json.loads(row.value_json)
            parsed = RuntimeSettings.model_validate(raw)
            # Ensure newly added default sources exist
            names = {s.name for s in parsed.sources}
            for default_src in default_sources():
                if default_src.name not in names:
                    parsed.sources.append(default_src)
            return parsed
        except Exception:
            return RuntimeSettings()


async def save_settings(db: Database, incoming: RuntimeSettings) -> RuntimeSettings:
    existing = await load_settings(db)
    merged = _merge_secrets(existing, incoming.model_copy(deep=True))
    async with db.session_factory() as sess:
        row = await sess.get(Setting, RUNTIME_SETTINGS_KEY)
        if row is None:
            sess.add(
                Setting(
                    key=RUNTIME_SETTINGS_KEY,
                    value_json=merged.model_dump_json(),
                    updated_at=time.time(),
                )
            )
        else:
            row.value_json = merged.model_dump_json()
            row.updated_at = time.time()
        await sess.commit()
    return merged
