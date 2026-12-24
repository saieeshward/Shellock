"""Outside programs, never one taken from the project folder.

Windows looks in the current folder, which may be a downloaded project,
before PATH: for a program Shellock starts, and for what that program starts.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from typing import Any


def find_program(name: str) -> str | None:
    """Where PATH has *name*.

    On Windows the project folder and relative entries are left out.
    """
    if os.name != "nt":
        return shutil.which(name)

    def real(path: str) -> str:
        return os.path.normcase(os.path.realpath(path))

    project = real(os.getcwd())
    # Run from the home folder or above it, most installed programs are "inside"
    wide = (real(os.path.expanduser("~")) + os.sep).startswith(project + os.sep)
    for folder in os.environ.get("PATH", "").split(os.pathsep):
        if not os.path.isabs(folder) or real(folder) == project:
            continue
        # not commonpath: it raises for folders on two Windows drives
        if not wide and (real(folder) + os.sep).startswith(project + os.sep):
            continue
        for ending in (".exe", ".cmd", ".bat"):
            found = os.path.join(folder, name + ending)
            if os.path.isfile(found):
                return found
    return None


def child_env(env: dict[str, str] | None = None) -> dict[str, str]:
    """The environment for a program Shellock starts."""
    env = dict(os.environ if env is None else env)
    # npm's update check asks the registry a project's .npmrc names, and puts
    # the environment variables written in that address into the request
    env["npm_config_update_notifier"] = "false"
    # An empty entry, as "PYTHONPATH=$PYTHONPATH:/x" leaves, is the current
    # folder: a project's "pip" there would be imported instead of pip
    if "PYTHONPATH" in env:
        entries = env.pop("PYTHONPATH").split(os.pathsep)
        if kept := os.pathsep.join(e for e in entries if os.path.isabs(e)):
            env["PYTHONPATH"] = kept
    if os.name == "nt":
        env["NoDefaultCurrentDirectoryInExePath"] = "1"
    return env


def run(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess:
    """subprocess.run, with a bare program name looked up by find_program."""
    program = args[0]
    if not os.path.dirname(program):
        program = find_program(program)
        if program is None:
            raise FileNotFoundError(f"{args[0]} was not found")
    kwargs["env"] = child_env(kwargs.get("env"))
    return subprocess.run([program, *args[1:]], **kwargs)
