from __future__ import annotations

from pathlib import Path

import pytest

from app.core.path_guard import (
    PathSecurityError,
    resolve_safe_path,
    sanitize_filename_segment,
)


def test_resolve_safe_path_allows_valid_child(tmp_path: Path) -> None:
    root = tmp_path / "music"
    root.mkdir()
    child = root / "Artist" / "Album" / "song.flac"
    res = resolve_safe_path(child, [root])
    assert res == child.resolve()


def test_resolve_safe_path_rejects_traversal(tmp_path: Path) -> None:
    root = tmp_path / "music"
    root.mkdir()
    escape = root / ".." / "secret.txt"
    with pytest.raises(PathSecurityError):
        resolve_safe_path(escape, [root])


def test_resolve_safe_path_rejects_empty_and_null(tmp_path: Path) -> None:
    root = tmp_path / "music"
    root.mkdir()
    with pytest.raises(PathSecurityError):
        resolve_safe_path("", [root])
    with pytest.raises(PathSecurityError):
        resolve_safe_path("foo\x00bar", [root])


def test_sanitize_filename_segment() -> None:
    assert sanitize_filename_segment('A/B:C*D?"E<F>G|H') == "A_B_C_D__E_F_G_H"
    assert sanitize_filename_segment("  trailing dots...  ") == "trailing dots"
    assert sanitize_filename_segment("...", fallback="Unknown") == "Unknown"
    assert sanitize_filename_segment("CON", fallback="Unknown") == "CON_"

    long_cjk = "测试歌名" * 40
    truncated = sanitize_filename_segment(long_cjk, max_bytes=120)
    assert len(truncated.encode("utf-8")) <= 120
