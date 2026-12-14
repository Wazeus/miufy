from __future__ import annotations

import io
import shutil
import subprocess
from pathlib import Path

import pytest
from PIL import Image

from app.config import AppConfig


def make_test_jpeg(color: tuple[int, int, int] = (40, 160, 120), size: tuple[int, int] = (200, 200)) -> bytes:
    img = Image.new("RGB", size, color)
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=90)
    return buf.getvalue()


def make_test_audio(dest: Path, duration_sec: float = 1.5) -> Path:
    """Generate a real tiny audio file (.flac or .mp3) using local ffmpeg."""
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        pytest.skip("ffmpeg not available")
    dest.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        ffmpeg,
        "-y",
        "-loglevel",
        "error",
        "-f",
        "lavfi",
        "-i",
        f"sine=frequency=440:duration={duration_sec}",
        "-ar",
        "44100",
        "-ac",
        "2",
    ]
    if dest.suffix.lower() == ".mp3":
        cmd += ["-c:a", "libmp3lame", "-b:a", "128k"]
    elif dest.suffix.lower() == ".flac":
        cmd += ["-c:a", "flac"]
    cmd.append(str(dest))
    subprocess.run(cmd, check=True)
    return dest


@pytest.fixture
def tmp_env(tmp_path: Path):
    music = tmp_path / "music"
    inbox = tmp_path / "inbox"
    data = tmp_path / "data"
    music.mkdir()
    inbox.mkdir()
    data.mkdir()
    cfg = AppConfig(
        music_dir=str(music),
        inbox_dir=str(inbox),
        data_dir=str(data),
        auth_disabled=False,
        log_level="WARNING",
    )
    return cfg, music, inbox, data
