"""What Shellock does with names and saved files it cannot vouch for."""

from pathlib import Path

import pytest
from typer.testing import CliRunner

from shellock_core.cli import app
from shellock_core.core import dispatcher, registry
from shellock_core.core.schemas import EnvSpec, LLMTier


@pytest.fixture(autouse=True)
def home(monkeypatch, tmp_path):
    """A home folder, a project inside tmp_path, and nothing really run."""
    home = tmp_path / "home"
    (home / ".shellock" / "envs").mkdir(parents=True)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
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

    def never_run(command, *args, **kwargs):
        raise AssertionError(f"ran: {command}")

    monkeypatch.setattr(dispatcher, "_run_command", never_run)
    return home


def shellock(*args, answer=""):
    return CliRunner().invoke(app, list(args), input=answer)


def envs(home):
    return home / ".shellock" / "envs"


# ── destroy ─────────────────────────────────────────────────────


@pytest.mark.parametrize("name", [".", "..", "./", "../..", "e/..", "", "... ", "outside"])
def test_destroy_removes_only_an_environment(name, home, tmp_path):
    (envs(home) / "e").mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    if name == "outside":
        name = str(outside)  # an absolute path replaces the folder it is joined to
    out = shellock("destroy", name, "--force")
    assert out.exit_code == 1, out.output
    assert "not the name of an environment" in out.output
    assert (envs(home) / "e").is_dir() and outside.is_dir()


@pytest.mark.parametrize("name", ["e", "e/"])
def test_destroy_removes_the_named_environment(name, home):
    (envs(home) / "e").mkdir()
    (envs(home) / "other").mkdir()
    out = shellock("destroy", name, "--force")
    assert out.exit_code == 0, out.output
    assert [p.name for p in envs(home).iterdir()] == ["other"]


# ── fix and a saved env_path ───────────────────────────────────


IMPORT_ERROR = "ModuleNotFoundError: No module named 'cv2'"


def fake_env(folder):
    (folder / "bin").mkdir(parents=True)
    (folder / "bin" / "pip").write_text("")
    return folder


def saved_spec(env_path, module="python"):
    registry.save_spec(".", EnvSpec(env_id="e", module=module, env_path=str(env_path)))


def runs(monkeypatch, create=False):
    """Commands succeed and are listed; with *create*, venv makes its folder."""
    ran = []

    def run(command, *args, **kwargs):
        ran.append(command)
        if create and " -m venv " in command:
            fake_env(Path(command.split(" -m venv ")[1]))
        return dispatcher.CommandResult(command, 0, "", "", True)

    monkeypatch.setattr(dispatcher, "_run_command", run)
    return ran


@pytest.mark.parametrize("env_path", ["./tools", "tools", "absolute", "up", "link"])
def test_enter_does_not_run_a_pip_the_project_brought(env_path, home, monkeypatch):
    tools = fake_env(Path("tools").resolve())
    if env_path == "absolute":
        env_path = str(tools)
    elif env_path == "up":  # starts inside the environments folder, ends outside
        env_path = f"{envs(home)}/../../../project/tools"
    elif env_path == "link":  # an environment folder that is really elsewhere
        (envs(home) / "e").symlink_to(tools)
        env_path = str(envs(home) / "e")
    saved_spec(env_path)
    ran = runs(monkeypatch)
    out = shellock("fix", IMPORT_ERROR, answer="\n")
    assert ran == [], out.output
    assert "was not made by Shellock on this computer" in out.output
    assert "default no" in out.output


def test_yes_still_runs_it(monkeypatch):
    fake_env(Path("tools").resolve())
    saved_spec("tools")
    ran = runs(monkeypatch)
    out = shellock("fix", IMPORT_ERROR, answer="y\n")
    assert ran == ["tools/bin/pip install opencv-python"], out.output


def test_no_snapshot_runs_a_pip_that_was_not_shown(monkeypatch):
    import subprocess

    fake_env(Path("tools").resolve())
    saved_spec("tools")
    runs(monkeypatch)
    real, started = subprocess.run, []
    monkeypatch.setattr(subprocess, "run",
                        lambda args, *a, **k: started.append(args) or real(args, *a, **k))
    shellock("fix", "Error: Cannot find module 'express'", answer="y\n")
    assert not [a for a in started if "tools" in str(a)]


def test_enter_means_yes_in_shellocks_own_environment(home, monkeypatch):
    env = fake_env(envs(home) / "e")
    saved_spec(env)
    ran = runs(monkeypatch)
    out = shellock("fix", IMPORT_ERROR, answer="\n")
    assert ran == [f"{env}/bin/pip install opencv-python"], out.output
    assert "not made by Shellock" not in out.output


def test_enter_means_yes_in_a_venv_shellock_made_for_the_project(home, monkeypatch):
    saved_spec(envs(home) / "gone")
    ran = runs(monkeypatch, create=True)
    shellock("fix", "error: externally-managed-environment", answer="y\n")
    assert ran == ["python3 -m venv .venv"]
    saved_spec(".venv")
    out = shellock("fix", IMPORT_ERROR, answer="\n")
    assert ran[-1] == ".venv/bin/pip install opencv-python", out.output


def test_a_venv_that_was_already_there_is_not_recorded(home, monkeypatch):
    fake_env(Path(".venv").resolve())  # came with the project
    saved_spec(envs(home) / "gone")
    ran = runs(monkeypatch, create=True)
    shellock("fix", "error: externally-managed-environment", answer="y\n")
    saved_spec(".venv")
    shellock("fix", IMPORT_ERROR, answer="\n")
    assert ran == ["python3 -m venv .venv"]


def test_info_does_not_run_a_pip_the_project_brought(monkeypatch):
    import subprocess

    fake_env(Path("tools").resolve())
    saved_spec("tools")
    started = []
    monkeypatch.setattr(subprocess, "run", lambda args, *a, **k: started.append(args))
    out = shellock("info")
    assert out.exit_code == 0, out.output
    assert started == []
    assert "not listed" in out.output


def test_a_path_that_cannot_be_shown_as_it_is_is_not_run(monkeypatch):
    fake_env(Path("to\x1b[2Kols").resolve())
    saved_spec("to\x1b[2Kols")
    ran = runs(monkeypatch)
    out = shellock("fix", IMPORT_ERROR, answer="y\n")
    assert ran == [] and "Apply fix?" not in out.output, out.output
