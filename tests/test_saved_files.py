"""What Shellock does with names and saved files it cannot vouch for."""

from pathlib import Path

import pytest
from typer.testing import CliRunner

from shellock_core.cli import app
from shellock_core.core import dispatcher, registry
from shellock_core.core.schemas import LLMTier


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
