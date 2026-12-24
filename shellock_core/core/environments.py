"""Shellock's own environments folder, and what may be done to a path."""

from __future__ import annotations

import json
import os
from pathlib import Path

from shellock_core.core import registry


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


def real_env(path: str | Path) -> str:
    """*path* made absolute, links and ".." followed.

    What is checked must be what runs. A relative word such as
    "PATH=.:/../x" reads as a folder to Python and as an assignment to a shell.
    """
    return str(Path(path).resolve())


def removable(path: str) -> Path | None:
    """*path* if it is one environment in Shellock's folder, else None.

    A rollback may remove nothing else: not the folder, not above it, not
    through a link that leads elsewhere.
    """
    entry = Path(path)
    if not entry.is_absolute() or ".." in entry.parts or set("*?") & set(entry.name):
        return None
    folder = _real(envs_dir())
    if _real(entry.parent) != folder or _real(entry).parent != folder:
        return None
    return entry


def _real(path: str | Path) -> Path:
    """Where *path* leads, links and ".." followed, comparable as text."""
    return Path(os.path.normcase(Path(path).resolve()))


def _created() -> list[str]:
    """The environments Shellock made outside its own folder, on this computer."""
    try:
        listed = json.loads((registry.SHELLOCK_HOME / "created_envs.json").read_text())
    except (OSError, ValueError):
        return []
    return listed if isinstance(listed, list) else []


def record_created(path: str | Path) -> None:
    listed, real = _created(), str(_real(path))
    if real not in listed:
        registry._write_json(registry.SHELLOCK_HOME / "created_envs.json", [*listed, real])


def is_trusted(env_path: str | Path) -> bool:
    """May this environment's own programs be taken for the user's?

    A project's saved files can name any folder, so only one inside Shellock's
    environments folder, or one Shellock made here, is.
    """
    real = _real(env_path)
    return _real(envs_dir()) in real.parents or str(real) in _created()
