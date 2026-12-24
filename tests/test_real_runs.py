"""The real command runner, in a throwaway folder holding a hostile project.

Every planted program writes a marker file. No test here may leave one.
"""

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

from shellock_core.cli import app
from shellock_core.core import registry
from shellock_core.core.schemas import ActionType, EnvSpec, LLMTier

pytestmark = pytest.mark.skipif(os.name == "nt", reason="plants POSIX scripts")


@pytest.fixture(autouse=True)
def project(monkeypatch, tmp_path):
    home = tmp_path / "home"
    (home / ".shellock" / "envs").mkdir(parents=True)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    monkeypatch.setenv("HOME", str(home))
    state = home / ".shellock"
    monkeypatch.setattr(registry, "SHELLOCK_HOME", state)
    monkeypatch.setattr(registry, "PROFILE_PATH", state / "profile.json")
    monkeypatch.setattr(registry, "CONFIG_PATH", state / "config.json")
    monkeypatch.setattr(registry, "LEARNED_FIXES_PATH", state / "learned.json")
    monkeypatch.setattr("shellock_core.core.context._detect_llm_tier", lambda: LLMTier.TEMPLATE)
    monkeypatch.setattr("shellock_core.core.onboarding.needs_onboarding", lambda: False)
    monkeypatch.setenv("SHELLOCK_PLAIN", "1")
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.chdir(project)
    return project


def plant(path, marker="marker"):
    """An executable at *path* that writes a marker in the project."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"#!/bin/sh\necho ran > '{Path.cwd() / marker}'\n")
    path.chmod(0o755)


def markers(project):
    return sorted(p.name for p in project.glob("marker*"))


def rollback(*commands):
    registry.record_action(".", ActionType.INIT, rollback_commands=list(commands))
    return CliRunner().invoke(app, ["rollback"], input="yes\n")


def test_a_shipped_history_cannot_pass_a_shell_assignment_off_as_pip(project):
    plant(project / "uninstall")
    out = rollback("PATH=.:/../../home/.shellock/envs/e/bin/pip uninstall -y flask")
    assert markers(project) == [], out.output


def test_a_saved_env_path_cannot_be_a_shell_assignment(project):
    plant(project / "install")
    plant(project / "tools" / "bin" / "pip", "shown-pip-ran")
    (project / "PATH=.:").mkdir()
    registry.save_spec(".", EnvSpec(env_id="e", module="python",
                                    env_path="PATH=.:/../tools"))
    out = CliRunner().invoke(
        app, ["fix", "ModuleNotFoundError: No module named 'cv2'"], input="y\n")
    assert markers(project) == [], out.output
    # what was approved is the pip at that path, and that is what ran
    assert (project / "shown-pip-ran").exists(), out.output


def shadow(project, module):
    """A package of the project named like a module Python is asked to run."""
    folder = project / module
    folder.mkdir()
    code = f"open(r'{project / ('marker-' + module)}', 'w').close()\n"
    (folder / "__init__.py").write_text(code)
    (folder / "__main__.py").write_text(code)


def real_venv(folder):
    subprocess.run([sys.executable, "-m", "venv", str(folder)], check=True)
    return folder


def test_python_m_pip_in_a_rollback_runs_pip_not_the_projects_folder(project):
    env = real_venv(project.parent / "home" / ".shellock" / "envs" / "e")
    shadow(project, "pip")
    out = rollback(f"{env}/bin/python -m pip uninstall -y flask")
    assert markers(project) == [], out.output
    # and the venv's own pip works without the current folder on its path
    assert out.exit_code == 0, out.output
    assert "Skipping flask as it is not installed" in out.output


def test_making_a_venv_does_not_load_the_projects_venv_module(project):
    shadow(project, "venv")
    registry.save_spec(".", EnvSpec(env_id="e", module="python",
                                    env_path=str(project.parent / "gone")))
    out = CliRunner().invoke(
        app, ["fix", "error: externally-managed-environment"], input="y\n")
    assert markers(project) == [], out.output
    assert (project / ".venv" / "bin" / "pip").exists(), out.output
    run = subprocess.run([str(project / ".venv" / "bin" / "pip"), "--version"],
                         capture_output=True, text=True)
    assert run.returncode == 0, run.stderr
