"""Shellock's own environments folder, and what may be done to a path."""

from __future__ import annotations

import os
import secrets
from pathlib import Path

from shellock_core.core.programs import npm_folders
from shellock_core.core.ui import visible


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


def _on_another_machine(path: str) -> bool:
    """Would Windows contact another machine just to look at *path*?

    Doing so sends the user's login hash to whoever a project's saved files name.
    """
    if os.name != "nt":
        return False
    wanted = path.replace("/", "\\").lower()
    if not wanted.startswith(("\\\\", "\\??\\")):
        return False
    # A home folder on a share: what is under it is on the same server
    home = str(Path.home()).replace("/", "\\").lower().rstrip("\\") + "\\"
    return not (home.startswith("\\\\") and (wanted + "\\").startswith(home))


def real_env(path: str | Path) -> str | None:
    """*path* made absolute, links and ".." followed.

    What is checked must be what runs. A relative word such as
    "PATH=.:/../x" reads as a folder to Python and as an assignment to a shell.
    None for a path that cannot be followed: a NUL in it, or a link to itself.
    None too, on Windows, for a network path, which is not even looked at.
    """
    if _on_another_machine(str(path)):
        return None
    try:
        return str(Path(path).resolve())
    except (OSError, ValueError, RuntimeError):
        return None


def removable(path: str) -> Path | None:
    """Where *path* is, if it is one environment in Shellock's folder, else None.

    A rollback may remove nothing else: not the folder, not above it, not
    through a link that leads elsewhere.
    """
    entry = Path(path)
    if not entry.is_absolute() or ".." in entry.parts or set("*?") & set(entry.name):
        return None
    folder, parent, real = _real(envs_dir()), _real(entry.parent), _real(entry)
    if folder is None or real is None or parent != folder or real.parent != folder:
        return None
    # As it leads, not as written: what is shown is then what is removed
    return Path(real_env(entry.parent)) / entry.name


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


_NPM_FILES = ("package.json", "package-lock.json", "npm-shrinkwrap.json",
              "yarn.lock", "node_modules/.package-lock.json")


def linked_npm_path(project: str = ".") -> str | None:
    """A link that npm would write or delete through, if any.

    With no package.json of its own, or as a workspace, npm works in a folder
    above *project*, so those are looked at too, all the way up as npm does:
    the home folder and above it as well.

    A linked package is fine, npm replaces or removes the link itself, and so is
    a linked top "node_modules". Below that, npm 10 follows a linked "@scope",
    "node_modules" or ".bin" folder and changes what is at the other end.
    """
    def inside(modules: str, shown: str) -> str | None:
        try:
            entries = list(os.scandir(modules))
        except OSError:
            return None
        for entry in entries:
            name = f"{shown}/{entry.name}"
            if entry.name.startswith("@") or entry.name == ".bin":
                if entry.is_symlink():
                    return name
                found = inside(entry.path, name) if entry.name != ".bin" else None
            elif entry.name.startswith(".") or entry.is_symlink() or not entry.is_dir():
                continue
            else:
                nested = os.path.join(entry.path, "node_modules")
                if os.path.islink(nested):
                    return f"{name}/node_modules"
                found = inside(nested, f"{name}/node_modules")
            if found:
                return found
        return None

    here = os.path.abspath(project)
    for folder in npm_folders(here):
        above = os.path.relpath(folder, here).replace(os.sep, "/")
        shown = "" if above == "." else f"{above}/"
        for name in _NPM_FILES:
            if os.path.islink(os.path.join(folder, name)):
                return shown + name
        modules = os.path.join(folder, "node_modules")
        if not os.path.islink(modules) and (found := inside(modules, f"{shown}node_modules")):
            return found
    return None


def linked_note(path: str) -> str:
    # The name can come from a downloaded node_modules
    return (f"{visible(path)} is a link, and npm would change what it leads to. "
            "Replace the link with a real file or folder first.")


# Which project an environment was made for: its path, and a number also kept in
# the project. Another project put at the same path later does not have it.
_OWNER = "shellock.project"


def _record_of(project: str) -> bytes:
    """The path's own bytes: it need not be text the locale can write."""
    return os.fsencode(str(_real(project)))


def note_project(env_path: str | Path, project: str) -> None:
    from shellock_core.core.registry import add_owner_number

    if is_trusted(env_path) and Path(env_path).is_dir():
        # New each time: one a project came with is never taken over
        number = secrets.token_hex(16)
        try:
            add_owner_number(project, number)
            record = _record_of(project) + b"\n" + number.encode()
            (Path(env_path) / _OWNER).write_bytes(record)
        except OSError:
            pass  # without it, fix and rollback ask before changing this one


def made_for(env_path: str | Path, project: str) -> bool:
    from shellock_core.core.registry import owner_numbers

    try:
        record = (Path(env_path) / _OWNER).read_bytes()
    except (OSError, ValueError):
        return False
    path, _, number = record.rpartition(b"\n")
    return (path == _record_of(project)
            and number.decode(errors="replace") in owner_numbers(project))
