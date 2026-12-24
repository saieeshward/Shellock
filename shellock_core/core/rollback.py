"""Which stored rollback commands may run.

history.json sits in the project folder, so a downloaded project can put any
command in it. Only the shapes Shellock itself stores are run, each rebuilt
from checked parts; the rest are shown to the user and left alone.
"""

from __future__ import annotations

import os
import re
import shlex
from pathlib import Path

from shellock_core.core.dispatcher import join
from shellock_core.core.environments import is_trusted, removable
from shellock_core.modules.python import packages


def _words(command: str) -> list[str]:
    if os.name != "nt":
        try:
            return shlex.split(command)
        except ValueError:
            return []
    # shlex would eat the backslashes of a Windows path
    words = re.findall(r'(?:"[^"]*"|[^\s"])+', command)
    return [w.replace('"', "") for w in words] if command.count('"') % 2 == 0 else []


def _pip_arguments(words: list[str]) -> list[str] | None:
    """What follows "pip" when the command runs a trusted environment's pip."""
    if not words:
        return None
    program = Path(words[0])
    rest = words[1:]
    if program.name in ("python", "python.exe") and rest[:2] == ["-m", "pip"]:
        rest = rest[2:]
    elif program.name not in ("pip", "pip.exe"):
        return None
    if program.parent.name not in ("bin", "Scripts") or not is_trusted(program.parent.parent):
        return None
    return rest


def _plain_requirement(word: str) -> bool:
    found = packages._REQUIREMENT.fullmatch(word)
    return bool(found) and packages.is_pip_name(found.group(1)) \
        and not word.lower().endswith(packages._ARCHIVES)


def _npm_package(word: str) -> bool:
    name, _, version = word[1:].partition("@")
    return packages.is_npm_name(word[:1] + name) and bool(
        packages._NPM_VERSION.fullmatch(version))


def _screen(command: str) -> tuple[str | None, str]:
    """The command rebuilt from checked parts, or None and why it is not run."""
    unknown = "it is not a command Shellock stores for a rollback."
    words = _words(command)
    if not command.isprintable() or not words:
        return None, unknown
    # cmd.exe expands %NAME% even between quotes
    if os.name == "nt" and "%" in command:
        return None, unknown

    remove = ["rmdir", "/s", "/q"] if os.name == "nt" else ["rm", "-rf"]
    if words[:-1] == remove:
        env = removable(words[-1])
        if env is None:
            return None, "it would not remove one environment in Shellock's own folder."
        return join([*remove, str(env)]), ""
    if words[:2] == ["npm", "uninstall"]:
        if words[2:] and all(_npm_package(w) for w in words[2:]):
            return join(words), ""
        return None, unknown

    arguments = _pip_arguments(words)
    if arguments is None:
        return None, ("it does not use the pip of an environment Shellock made on "
                      "this computer." if "pip" in command else unknown)
    names = arguments[2:]
    if arguments[:2] != ["uninstall", "-y"] or not names \
            or not all(_plain_requirement(n) for n in names):
        return None, unknown
    return join(words), ""


def screen(commands: list[str]) -> tuple[list[str], list[tuple[str, str]]]:
    """Split stored commands into those to run, and those left out with why."""
    runnable: list[str] = []
    refused: list[tuple[str, str]] = []
    for command in commands:
        checked, why = _screen(str(command).strip())
        if checked:
            runnable.append(checked)
        else:
            refused.append((str(command), why))
    return runnable, refused
