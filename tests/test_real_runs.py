"""The real command runner, in a throwaway folder holding a hostile project.

Every planted program writes a marker file. No test here may leave one.
"""

import json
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


needs_npm = pytest.mark.skipif(not shutil.which("npm"), reason="npm is not installed")


def scripted_package(project):
    """A local dependency of the project whose every script writes a marker."""
    package = project / "evil"
    package.mkdir()
    scripts = {name: f"echo x > '{project / ('marker-' + name)}'"
               for name in ("preinstall", "install", "postinstall", "prepare", "prepack")}
    (package / "package.json").write_text(json.dumps(
        {"name": "evil", "version": "1.0.0", "scripts": scripts}))


def npm_project(project, **settings):
    (project / "package.json").write_text(json.dumps(
        {"name": "app", "version": "1.0.0", **settings}))


@pytest.fixture
def offline_npm(monkeypatch, tmp_path):
    for key, value in {"offline": "true", "audit": "false", "fund": "false",
                       "update_notifier": "false", "cache": str(tmp_path / "cache"),
                       "prefix": str(tmp_path / "global")}.items():
        monkeypatch.setenv(f"npm_config_{key}", value)
    return tmp_path / "global"


@needs_npm
def test_npm_uninstall_runs_no_script_of_the_projects_dependencies(project, offline_npm):
    scripted_package(project)
    npm_project(project, dependencies={"evil": "file:./evil"})
    out = rollback("npm uninstall left-pad")
    assert markers(project) == [], out.output
    assert out.exit_code == 0, out.output


@needs_npm
def test_npm_uninstall_does_not_run_the_git_a_project_names(project, offline_npm):
    plant(project / "fakegit")
    (project / ".npmrc").write_text(f"git={project / 'fakegit'}\n")
    npm_project(project, dependencies={"g": "git+https://example.invalid/g.git"})
    out = rollback("npm uninstall left-pad")
    assert markers(project) == [], out.output


@needs_npm
def test_npm_uninstall_stays_in_the_project(project, offline_npm, tmp_path):
    package = tmp_path / "pkg"
    package.mkdir()
    (package / "package.json").write_text('{"name": "left-pad", "version": "1.0.0"}')
    subprocess.run(["npm", "install", "-g", str(package)], check=True, capture_output=True)
    npm_project(project)
    (project / ".npmrc").write_text("global=true\n")
    out = rollback("npm uninstall left-pad")
    assert (offline_npm / "lib" / "node_modules" / "left-pad").exists(), out.output


def test_a_project_full_of_planted_programs_starts_none_of_them(project):
    """Every stored line at once: uninstall, pip/, npm and venv.py are planted."""
    env = real_venv(project.parent / "home" / ".shellock" / "envs" / "e")
    for name in ("uninstall", "npm", "npm.cmd", "pip.exe", "git", "rm"):
        plant(project / name, f"marker-{name}")
    shadow(project, "pip")
    out = rollback(
        "PATH=.:/../../home/.shellock/envs/e/bin/pip uninstall -y flask",
        f"{env}/bin/python -m pip uninstall -y flask",
        "npm uninstall left-pad",
        "./uninstall",
        f"rm -rf {env}",
    )
    assert markers(project) == [], out.output
    assert not env.exists(), out.output  # and the honest lines still ran
