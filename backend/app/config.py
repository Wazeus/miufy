from __future__ import annotations

from pathlib import Path
from typing import List

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class AppConfig(BaseSettings):
    """Runtime configuration loaded from MIUFY_* environment variables."""

    model_config = SettingsConfigDict(
        env_prefix="MIUFY_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    music_dir: str = "/music"
    inbox_dir: str = ""
    data_dir: str = "/data"
    port: int = 8004
    base_path: str = ""
    auth_disabled: bool = False
    admin_user: str = ""
    admin_password: str = ""
    log_level: str = "INFO"
    frontend_dist: str = ""
    max_task_workers: int = Field(default=4, ge=1, le=16)

    @property
    def music_path(self) -> Path:
        return Path(self.music_dir).resolve()

    @property
    def inbox_path(self) -> Path | None:
        if not self.inbox_dir or not self.inbox_dir.strip():
            return None
        return Path(self.inbox_dir).resolve()

    @property
    def data_path(self) -> Path:
        return Path(self.data_dir).resolve()

    @property
    def db_path(self) -> Path:
        return self.data_path / "miufy.db"

    @property
    def cover_cache_path(self) -> Path:
        return self.data_path / "cover_cache"

    @property
    def trash_path(self) -> Path:
        return self.data_path / "trash"

    @property
    def jwt_secret_path(self) -> Path:
        return self.data_path / "jwt.secret"

    @property
    def normalized_base_path(self) -> str:
        bp = self.base_path.strip()
        if not bp or bp == "/":
            return ""
        return "/" + bp.strip("/")

    @property
    def allowed_roots(self) -> List[Path]:
        roots = [self.music_path]
        if self.inbox_path is not None and self.inbox_path != self.music_path:
            roots.append(self.inbox_path)
        return roots

    def ensure_dirs(self) -> None:
        self.data_path.mkdir(parents=True, exist_ok=True)
        self.cover_cache_path.mkdir(parents=True, exist_ok=True)
        self.trash_path.mkdir(parents=True, exist_ok=True)
        self.music_path.mkdir(parents=True, exist_ok=True)
        if self.inbox_path is not None:
            self.inbox_path.mkdir(parents=True, exist_ok=True)
