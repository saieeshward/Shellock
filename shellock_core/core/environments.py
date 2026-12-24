"""Shellock's own environments folder, and what may be done to a path."""

from __future__ import annotations

import os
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


def real_env(path: str | Path) -> str | None:
    """*path* made absolute, links and ".." followed.

    What is checked must be what runs. A relative word such as
    "PATH=.:/../x" reads as a folder to Python and as an assignment to a shell.
    None for a path that cannot be followed: a NUL in it, or a link to itself.
    """
    try:
        return str(Path(path).resolve())
    except (OSError, ValueError, RuntimeError):
        return None


def removable(path: str) -> Path | None:
    """*path* if it is one environment in Shellock's folder, else None.

    A rollback may remove nothing else: not the folder, not above it, not
    through a link that leads elsewhere.
    """
    entry = Path(path)
    if not entry.is_absolute() or ".." in entry.parts or set("*?") & set(entry.name):
        return None
    folder, parent, real = _real(envs_dir()), _real(entry.parent), _real(entry)
    if folder is None or real is None or parent != folder or real.parent != folder:
        return None
    return entry


def _real(path: str | Path) -> Path | None:
    """Where *path* leads, links and ".." followed, comparable as text."""
    real = real_env(path)
    return None if real is None else Path(os.path.normcase(real))


def is_trusted(env_path: str | Path) -> bool:
    """May this environment's own programs be taken for the user's?

    A project's saved files can name any folder, and a project can put new
    files at any path inside itself, even where Shellock once made a venv. So
    only Shellock's environments folder, outside every project, is trusted.
    """
    real = _real(env_path)
    return real is not None and real.parent == _real(envs_dir())


# Which project an environment was made for. Kept inside the environment, where
# a project's saved files cannot write.
_OWNER = "shellock.project"


def note_project(env_path: str | Path, project: str) -> None:
    if is_trusted(env_path) and Path(env_path).is_dir():
        (Path(env_path) / _OWNER).write_text(str(_real(project)))


def made_for(env_path: str | Path, project: str) -> bool:
    try:
        return (Path(env_path) / _OWNER).read_text() == str(_real(project))
    except (OSError, ValueError):
        return False
