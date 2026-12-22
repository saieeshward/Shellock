"""The fix command, end to end, with no AI and no network."""

import pytest
from typer.testing import CliRunner

from shellock_core.cli import app
from shellock_core.core import dispatcher, registry
from shellock_core.core.schemas import EnvSpec, LLMTier


@pytest.fixture(autouse=True)
def _isolated(monkeypatch, tmp_path):
    home = tmp_path / "home"
    monkeypatch.setattr(registry, "SHELLOCK_HOME", home)
    monkeypatch.setattr(registry, "PROFILE_PATH", home / "profile.json")
    monkeypatch.setattr(registry, "CONFIG_PATH", home / "config.json")
    monkeypatch.setattr(registry, "LEARNED_FIXES_PATH", home / "learned.json")
    monkeypatch.setattr("shellock_core.core.context._detect_llm_tier", lambda: LLMTier.TEMPLATE)
    monkeypatch.setenv("SHELLOCK_PLAIN", "1")
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.chdir(project)

    def never_run(command, *args, **kwargs):
        raise AssertionError(f"ran: {command}")

    monkeypatch.setattr(dispatcher, "_run_command", never_run)


def fix(error, answer=""):
    return CliRunner().invoke(app, ["fix", error], input=answer)


def test_diagnoses_outside_an_environment_and_runs_nothing(tmp_path):
    out = fix("ModuleNotFoundError: No module named 'cv2'")
    assert out.exit_code == 0, out.output
    assert "pip install opencv-python" in out.output
    assert "Apply fix?" not in out.output
    assert not (tmp_path / "project" / ".shellock").exists()


def test_picks_node_from_the_error():
    out = fix("Error: Cannot find module 'express'")
    assert "npm install express" in out.output


def test_refusal_explains_and_does_not_ask():
    out = fix("ModuleNotFoundError: No module named 'utils'")
    assert out.exit_code == 0, out.output
    assert "your own files" in out.output
    assert "pip install utils" not in out.output
    assert "Apply fix?" not in out.output


def test_pattern_text_is_shown():
    out = fix("error: externally-managed-environment\nUnrelated")
    assert "externally managed" in out.output


def test_inside_an_environment_uses_its_pip(monkeypatch, tmp_path):
    env = tmp_path / "env"
    (env / "bin").mkdir(parents=True)
    (env / "bin" / "pip").write_text("")
    registry.save_spec(".", EnvSpec(env_id="e", module="python", env_path=str(env)))
    ran = []
    monkeypatch.setattr(dispatcher, "_run_command", lambda c, *a: ran.append(c) or
                        dispatcher.CommandResult(c, 0, "", "", True))
    monkeypatch.setattr("shellock_core.core.onboarding.needs_onboarding", lambda: False)
    out = fix("ModuleNotFoundError: No module named 'cv2'", "y\n")
    assert out.exit_code == 0, out.output
    assert ran == [f"{env}/bin/pip install opencv-python"]


def test_dry_run_asks_nothing(monkeypatch):
    monkeypatch.setattr("shellock_core.core.onboarding.needs_onboarding", lambda: False)
    out = CliRunner().invoke(app, ["init", "telegram bot", "--dry-run", "--template"])
    assert out.exit_code == 0, out.output
    assert "python-telegram-bot" in out.output
    assert "Edit name?" not in out.output


def test_init_stops_when_node_is_missing(monkeypatch):
    monkeypatch.setattr("shellock_core.core.onboarding.needs_onboarding", lambda: False)
    monkeypatch.setattr("shutil.which", lambda name: None)
    out = CliRunner().invoke(app, ["init", "express api", "--template", "--yes"])
    assert out.exit_code == 1, out.output
    assert "not installed" in out.output
