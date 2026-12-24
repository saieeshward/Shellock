"""Shellock's own environments folder, and what may be done to a path."""

from __future__ import annotations

from pathlib import Path


def envs_dir() -> Path:
    return Path.home() / ".shellock" / "envs"


def env_entry(name: str) -> Path | None:
    """The entry of the environments folder called *name*.

    None for anything that is not one plain name: ".", "..", a longer path or
    an absolute one would lead to the folder itself, above it or elsewhere.
    """
    name = name.rstrip("/\\")
    # Windows drops trailing dots and spaces, so "... " is ".." there
    if not name.rstrip(" .") or "/" in name or "\\" in name or Path(name).name != name:
        return None
    return envs_dir() / name
