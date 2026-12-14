from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Iterable


class PathSecurityError(ValueError):
    """Raised when a path escapes allowed root directories."""


_ILLEGAL_CHARS_RE = re.compile(r'[\\/:*?"<>|\x00-\x1f]')
_MULTISPACE_RE = re.compile(r"\s+")
_WINDOWS_RESERVED = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}


def resolve_safe_path(path: str | Path, allowed_roots: Iterable[Path]) -> Path:
    """Resolve `path` and guarantee it resides within one of `allowed_roots`.

    Rejects `..` traversal and symlink escapes.
    """
    if path is None or str(path).strip() == "":
        raise PathSecurityError("Path must not be empty")

    raw = Path(path)
    if "\x00" in str(raw):
        raise PathSecurityError("Path contains null byte")

    roots = [r.resolve() for r in allowed_roots]
    if not roots:
        raise PathSecurityError("No allowed root directories configured")

    candidate = raw.resolve() if raw.is_absolute() else (roots[0] / raw).resolve()

    for root in roots:
        try:
            candidate.relative_to(root)
            return candidate
        except ValueError:
            continue

    raise PathSecurityError(f"Access denied: path '{path}' is outside allowed roots")


def find_root_for_path(path: Path, allowed_roots: Iterable[Path]) -> Path:
    """Return the matching allowed root for a resolved path."""
    resolved = path.resolve()
    for root in (r.resolve() for r in allowed_roots):
        try:
            resolved.relative_to(root)
            return root
        except ValueError:
            continue
    raise PathSecurityError(f"Path '{path}' is outside allowed roots")


def sanitize_filename_segment(name: str, fallback: str = "Unknown", max_bytes: int = 200) -> str:
    """Sanitize a single path segment (artist, album, or filename stem)."""
    cleaned = _ILLEGAL_CHARS_RE.sub("_", name or "")
    cleaned = _MULTISPACE_RE.sub(" ", cleaned).strip()
    cleaned = cleaned.rstrip(". ").lstrip(" ")

    if not cleaned or cleaned in (".", ".."):
        cleaned = fallback

    if cleaned.upper() in _WINDOWS_RESERVED:
        cleaned = f"{cleaned}_"

    encoded = cleaned.encode("utf-8")
    if len(encoded) > max_bytes:
        truncated = encoded[:max_bytes]
        while truncated:
            try:
                cleaned = truncated.decode("utf-8").rstrip(". ")
                break
            except UnicodeDecodeError:
                truncated = truncated[:-1]
        if not cleaned:
            cleaned = fallback

    return cleaned


def is_same_filesystem(path_a: Path, path_b: Path) -> bool:
    """Check whether two paths live on the same filesystem device."""
    try:
        dev_a = os.stat(path_a if path_a.exists() else path_a.parent).st_dev
        target_b = path_b if path_b.exists() else path_b.parent
        while not target_b.exists() and target_b != target_b.parent:
            target_b = target_b.parent
        dev_b = os.stat(target_b).st_dev
        return dev_a == dev_b
    except OSError:
        return False
