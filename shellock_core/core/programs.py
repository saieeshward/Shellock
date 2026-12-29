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


# What npm reads in a project: settings, scripts, dependencies and locked addresses
NPM_FILES = (".npmrc", "package.json", "package-lock.json", "npm-shrinkwrap.json",
             "yarn.lock", "node_modules")


# Where the search upwards ends: None for the top of the file system. Tests
# set a folder, so that what is above it on the test machine does not count.
TOP: str | None = None


def npm_folders(start: str) -> list[str]:
    """*start* and every folder above it: npm looks for its project all the way up."""
    top = TOP and os.path.normcase(os.path.realpath(TOP))
    folder, found = os.path.abspath(start), []
    while True:
        found.append(folder)
        parent = os.path.dirname(folder)
        if parent == folder or (top and os.path.normcase(os.path.realpath(folder)) == top):
            return found
        folder = parent


def npm_files(names: tuple[str, ...] = NPM_FILES) -> list[str]:
    """Those of *names* here or in a folder above: npm looks upwards.

    Here always, even in the home folder. Above, the home folder and what is
    above it are the user's own.
    """
    home = os.path.normcase(os.path.realpath(os.path.expanduser("~")))
    here, *above = npm_folders(os.getcwd())
    folders = [here]
    for folder in above:
        if os.path.normcase(folder) == home:
            break
        folders.append(folder)
    return [p for folder in folders for n in names
            if os.path.lexists(p := os.path.join(folder, n))]


def _own_npm_settings(env: dict[str, str]) -> dict[str, str]:
    """Settings that name what npm runs, or where it installs.

    In the environment they beat the same spelling in a project's .npmrc. They
    are no barrier: build scripts read other settings, and a second npm reads
    other spellings. What protects is asking before npm runs at all.
    """
    windows = os.name == "nt"
    settings = {
        "init_module": os.path.join(os.path.expanduser("~"), ".npm-init.js"),
        "script_shell": (env.get("COMSPEC") or r"C:\Windows\System32\cmd.exe")
                        if windows else "/bin/sh",
        "node_options": env.get("NODE_OPTIONS") or " ",  # empty would be ignored
        "git": (find_program("git") or os.devnull) if windows else "git",
        "global": "false",
        "location": "project",
    }
    return {f"npm_config_{name}": value for name, value in settings.items()}


def child_env(env: dict[str, str] | None = None) -> dict[str, str]:
    """The environment for a program Shellock starts."""
    env = dict(os.environ if env is None else env)
    # npm's update check asks the registry a project's .npmrc names, and puts
    # the environment variables written in that address into the request
    env["npm_config_update_notifier"] = "false"
    if npm_files((".npmrc",)):
        # What the user already has in the environment stays. An empty value is
        # not one: npm ignores it, and the project's .npmrc would then decide
        ours, set_already = _own_npm_settings(env), set()
        for key in list(env):
            if (name := key.lower().replace("-", "_")) in ours:
                if env[key]:
                    set_already.add(name)
                else:
                    del env[key]
        env.update({k: v for k, v in ours.items() if k not in set_already})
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
