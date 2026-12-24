"""Command strings for Windows, built with the platform set to Windows.

These run on any system and check the text only; nothing here runs cmd.exe.
"""

import os
import subprocess
from pathlib import PosixPath, PureWindowsPath

import pytest

from shellock_core import cli
from shellock_core.core import dispatcher, programs
from shellock_core.core.schemas import Command, EnvSpec, Impact
from shellock_core.modules.node.module import NodeModule
from shellock_core.modules.python import module as python_module
from shellock_core.modules.python import packages
from shellock_core.modules.python.module import PythonModule

HOME = "C:\\Users\\Jo Smith\\envs\\e"


def on_windows(context):
    """Say this is Windows. Restored by the context before pytest needs paths again."""
    context.setattr(os, "name", "nt")


def test_screened_requirements_use_double_quotes(monkeypatch, tmp_path):
    path = str(tmp_path)
    with monkeypatch.context() as context:
        context.setattr(packages, "is_local", lambda *a: False)
        on_windows(context)
        fix = packages.screen_fix(
            {"commands": ["pip install 'flask>=2.0' uvicorn[standard]"]}, "python", path)
    assert fix["commands"] == ['pip install "flask>=2.0" uvicorn[standard]']


def test_the_environments_pip_is_quoted_for_cmd(monkeypatch, tmp_path):
    for folder in ("plain", "Jo Smith"):
        env = tmp_path / folder
        (env / "Scripts").mkdir(parents=True)
        (env / "Scripts" / "pip.exe").write_text("")
        spec = EnvSpec(env_id="e", module="python", env_path=str(env))
        with monkeypatch.context() as context:
            context.setattr(cli, "Path", PosixPath)  # the files are on this machine
            on_windows(context)
            [command] = cli._env_commands(["pip install flask"], spec, "python")
        pip = f"{env}/Scripts/pip.exe"
        quoted = f'"{pip}"' if " " in folder else pip
        assert command == f"{quoted} install flask"


def test_python_init_commands(monkeypatch):
    spec = {"runtime_version": None, "env_path": HOME,
            "packages": [{"name": "uvicorn", "extras": ["standard"]},
                         {"name": "flask", "version": ">=2.0"}]}
    with monkeypatch.context() as context:
        context.setattr(python_module, "Path", PureWindowsPath)
        on_windows(context)
        venv, install = PythonModule().dispatch(spec)
    assert venv["command"] == f'python -I -m venv "{HOME}"'
    assert venv["rollback_command"] == f'rmdir /s /q "{HOME}"'
    pip = f'"{HOME}\\Scripts\\pip"'
    assert install["command"] == f'{pip} install uvicorn[standard] "flask>=2.0"'
    assert install["rollback_command"] == f'{pip} uninstall -y uvicorn[standard] "flask>=2.0"'


def test_node_init_commands(monkeypatch, tmp_path):
    (tmp_path / "package.json").write_text("{}")
    monkeypatch.chdir(tmp_path)
    spec = {"packages": [{"name": "express", "version": "^4.0"}, {"name": "@types/node"}]}
    with monkeypatch.context() as context:
        context.setattr("shellock_core.modules.node.module.Path", PosixPath)
        on_windows(context)
        [install] = NodeModule().dispatch(spec)
    assert install["command"] == 'npm install "express@^4.0" @types/node'


def test_a_quoted_path_with_a_space_passes_the_allowlist():
    python = PythonModule()
    for command in (f'"{HOME}\\Scripts\\pip.exe" install flask',
                    f'"{HOME}\\Scripts\\pip" install flask',
                    "'/srv/my envs/e/bin/pip' install flask",
                    "'/srv/o'\"'\"'brien/bin/pip' install flask"):
        [checked] = dispatcher.validate_commands(
            [Command(command=command)], python.allowed_commands, python.blocked_patterns)
        assert checked.impact != Impact.BLOCKED, command
    [checked] = dispatcher.validate_commands(
        [Command(command="'/srv/my envs/find' . -delete")],
        python.allowed_commands, python.blocked_patterns)
    assert checked.impact == Impact.BLOCKED


def windows_python(monkeypatch, runtime, installed, exit_code=0):
    """validate_spec on "Windows", where ``python --version`` answers *installed*."""
    asked = []

    def run(args, **kwargs):
        asked.append(args)
        return subprocess.CompletedProcess(args, exit_code, f"Python {installed}\n", "")

    with monkeypatch.context() as context:
        context.setattr(PythonModule, "introspect", lambda self, path=None: {})
        found = lambda n: "C:/py/python.exe" if installed and n == "python" else None
        context.setattr(python_module, "find_program", found)
        context.setattr(programs, "find_program", found)
        context.setattr(subprocess, "run", run)
        on_windows(context)
        warnings = PythonModule().validate_spec({"runtime_version": runtime, "packages": []})
    return warnings, asked


@pytest.mark.parametrize("runtime", ["3.12", None])
def test_windows_without_python_is_an_error(runtime, monkeypatch):
    warnings, _ = windows_python(monkeypatch, runtime, installed=None)
    [error] = warnings
    assert error["level"] == "error"
    assert "Python" in error["message"] and "python.org" in error["message"]


def test_the_windows_store_placeholder_counts_as_no_python(monkeypatch):
    warnings, _ = windows_python(monkeypatch, "3.12", installed="3.12.1", exit_code=9009)
    assert [w["level"] for w in warnings] == ["error"]


@pytest.mark.parametrize("runtime", ["3.9", "3.12.4", "3.1"])
def test_windows_with_another_version_is_a_caution(runtime, monkeypatch):
    warnings, asked = windows_python(monkeypatch, runtime, installed="3.12.1")
    [caution] = warnings
    assert caution["level"] == "caution"
    assert runtime in caution["message"] and "3.12.1" in caution["message"]
    assert asked == [["C:/py/python.exe", "--version"]]  # by path, not by name


@pytest.mark.parametrize("runtime", ["3", "3.12", "3.12.1", None])
def test_windows_with_the_version_asked_for_says_nothing(runtime, monkeypatch):
    assert windows_python(monkeypatch, runtime, installed="3.12.1")[0] == []


@pytest.mark.parametrize("command,through_python", [
    ("pip install --upgrade pip", True),
    ('pip install "pip>=24"', True),
    ("pip install -U wheel pip", True),
    ("pip install flask", False),
    ("pip install pip-tools", False),
])
def test_pip_changes_itself_through_python_on_windows(command, through_python, monkeypatch, tmp_path):
    (tmp_path / "Scripts").mkdir()
    (tmp_path / "Scripts" / "pip.exe").write_text("")
    spec = EnvSpec(env_id="e", module="python", env_path=str(tmp_path))
    with monkeypatch.context() as context:
        context.setattr(cli, "Path", PosixPath)
        on_windows(context)
        [run] = cli._env_commands([command], spec, "python")
    scripts = f"{tmp_path}/Scripts"
    program = f"{scripts}/python.exe -I -m pip" if through_python else f"{scripts}/pip.exe"
    assert run == f"{program} {command[4:]}"
    python = PythonModule()
    [checked] = dispatcher.validate_commands(
        [Command(command=run)], python.allowed_commands, python.blocked_patterns)
    assert checked.impact != Impact.BLOCKED
