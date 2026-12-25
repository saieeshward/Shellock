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
from shellock_core.core.environments import (
    is_trusted,
    linked_note,
    linked_npm_path,
    made_for,
    real_env,
    removable,
)
from shellock_core.core.programs import find_program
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


def _pip_call(words: list[str]) -> tuple[list[str], list[str]] | None:
    """A trusted environment's pip as it is to be run, and what follows it."""
    if not words:
        return None
    program = Path(words[0])
    rest, module = words[1:], []
    if rest[:1] == ["-I"]:
        rest = rest[1:]
    if program.name in ("python", "python.exe") and rest[:2] == ["-m", "pip"]:
        # -I: Python must not import "pip" from the project folder
        rest, module = rest[2:], ["-I", "-m", "pip"]
    elif program.name not in ("pip", "pip.exe"):
        return None
    # The folder is resolved, not the file: a venv's python is a link out of it
    real = real_env(program.parent)
    if real is None:
        return None
    folder = Path(real)
    if folder.name not in ("bin", "Scripts") or not is_trusted(folder.parent):
        return None
    return [str(folder / program.name), *module], rest


def _plain_requirement(word: str) -> bool:
    found = packages._REQUIREMENT.fullmatch(word)
    return bool(found) and packages.is_pip_name(found.group(1)) \
        and not word.lower().endswith(packages._ARCHIVES)


def _npm_package(word: str) -> bool:
    name, _, version = word[1:].partition("@")
    return packages.is_npm_name(word[:1] + name) and bool(
        packages._NPM_VERSION.fullmatch(version))


_UPGRADE = {"-U", "--upgrade"}


def undo_installs(commands: list[str], installed: set[str]) -> tuple[list[str], list[str]]:
    """The rollback of the pip installs in *commands*, and what it cannot undo.

    *installed* names what the environment held before they ran: uninstalling
    any of that would not give it back.
    """
    rollbacks: list[str] = []
    notes: list[str] = []
    before = {packages._canonical(n) for n in installed}
    for command in commands:
        words = _words(command)
        if "install" not in words:
            continue
        at = words.index("install")
        program, arguments = words[:at], words[at + 1:]
        if not program or not (Path(program[0]).name in ("pip", "pip.exe")
                               or program[-2:] == ["-m", "pip"]):
            continue
        if _UPGRADE & set(arguments):
            notes.append(f"'{command}' cannot be undone: an upgrade replaces versions "
                         "that a rollback cannot put back.")
            continue
        if not arguments or not all(_plain_requirement(a) for a in arguments):
            notes.append(f"'{command}' cannot be undone: Shellock cannot tell what it added.")
            continue
        added = []
        for word in arguments:
            name = packages._canonical(packages.bare_name(word, "python"))
            if name == "pip":
                notes.append("A rollback keeps pip itself.")
            elif name in before:
                notes.append(f"A rollback keeps '{name}': it was already installed.")
            else:
                added.append(word)
        if added:
            rollbacks.append(join([*program, "uninstall", "-y", *added]))
    return rollbacks, notes


def _npm_uninstall(packages_named: list[str]) -> list[str] | None:
    """"npm uninstall" so that it removes and does nothing else the project says.

    npm also brings the whole tree up to date: --ignore-scripts alone still
    ran the "prepare" of a "file:" dependency (npm 10), which --no-bin-links
    stops. A project's .npmrc can name the "git" to run, or say "global".
    """
    npm, git = "npm", "git"
    if os.name == "nt":
        npm = find_program("npm")
        git = find_program("git") or os.devnull
        if npm is None:
            return None
    return [npm, "uninstall", "--ignore-scripts", "--no-bin-links", "--global=false",
            "--location=project", f"--git={git}", *packages_named]


def _screen(command: str) -> tuple[str | None, str, str]:
    """The command rebuilt from checked parts (or None and why), and a note."""
    unknown = "it is not a command Shellock stores for a rollback."
    words = _words(command)
    if not command.isprintable() or not words:
        return None, unknown, ""
    # cmd.exe expands %NAME% even between quotes
    if os.name == "nt" and "%" in command:
        return None, unknown, ""

    remove = ["rmdir", "/s", "/q"] if os.name == "nt" else ["rm", "-rf"]
    if words[:-1] == remove:
        env = removable(words[-1])
        if env is None:
            return None, "it would not remove one environment in Shellock's own folder.", ""
        return join([*remove, str(env)]), "", ""
    if words[:2] == ["npm", "uninstall"]:
        if not words[2:] or not all(_npm_package(w) for w in words[2:]):
            return None, unknown, ""
        if link := linked_npm_path():
            return None, linked_note(link), ""
        call = _npm_uninstall(words[2:])
        if call is None:
            return None, "npm was not found outside this project folder.", ""
        return join(call), "", ""

    call = _pip_call(words)
    if call is None:
        why = ("it does not use the pip of an environment in ~/.shellock/envs."
               if "pip" in command else unknown)
        return None, why, ""
    program, arguments = call
    names = arguments[2:]
    if arguments[:2] != ["uninstall", "-y"]:
        return None, unknown, ""
    # Earlier versions stored these for "install --upgrade ..."
    if _UPGRADE & set(names):
        return None, ("it came from an upgrade, and uninstalling would not bring the "
                      "old version back."), ""
    if not names or not all(_plain_requirement(n) for n in names):
        return None, unknown, ""
    kept = [n for n in names if packages._canonical(packages.bare_name(n, "python")) != "pip"]
    if not kept:
        return None, "it would remove pip itself.", ""
    note = "" if kept == names else "pip itself is kept."
    return join([*program, "uninstall", "-y", *kept]), "", note


def runs_npm(commands: list[str]) -> bool:
    """Is one of these screened commands an "npm uninstall"?"""
    return any(_words(c)[1:3] == ["uninstall", "--ignore-scripts"] for c in commands)


def removed_envs(commands: list[str]) -> list[str | None]:
    """Where the environments these screened commands remove are, links followed."""
    return [real_env(_words(c)[-1]) for c in commands if c.startswith(("rm ", "rmdir "))]


def changes_another_projects_env(
    commands: list[str], project: str
) -> list[tuple[str, str]]:
    """Environments these screened commands change that were not made for *project*.

    With each goes what happens to it: "remove" or "change".
    """
    found: dict[str, str] = {}
    for command in commands:
        words = _words(command)
        if command.startswith(("rm ", "rmdir ")):
            found[words[-1]] = "remove"
        elif call := _pip_call(words):
            found.setdefault(str(Path(call[0][0]).parent.parent), "change")
    return [(env, verb) for env, verb in found.items() if not made_for(env, project)]


def screen(commands: list[str]) -> tuple[list[str], list[tuple[str, str]], list[str]]:
    """Stored commands to run, those left out with why, and notes on the first."""
    runnable: list[str] = []
    refused: list[tuple[str, str]] = []
    notes: list[str] = []
    for command in commands:
        checked, why, note = _screen(str(command).strip())
        if checked:
            runnable.append(checked)
        else:
            refused.append((str(command), why))
        if note:
            notes.append(note)
    return runnable, refused, notes
