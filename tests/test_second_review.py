"""The second attack review, point by point: S1 to S13.

Where a claim is about what Python, npm or uv do, the real program runs. Every
planted payload only writes a marker file inside tmp_path. Windows claims are
simulated by setting os.name: nothing here has been run on Windows.
"""

import os
from pathlib import Path

import pytest
from typer.testing import CliRunner

from shellock_core.cli import app
from shellock_core.core import registry
from shellock_core.core.schemas import ActionType, EnvSpec, LLMTier

posix_only = pytest.mark.skipif(os.name == "nt", reason="plants POSIX files")


@pytest.fixture(autouse=True)
def project(monkeypatch, tmp_path):
    """A home folder and a project inside tmp_path."""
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


def shellock(*args, answer=""):
    return CliRunner().invoke(app, list(args), input=answer)


def envs():
    return Path.home() / ".shellock" / "envs"


def shipped_failure(error, env_path=".venv", module="python"):
    """The saved files of a clone: a spec, and a last action that failed."""
    registry.save_spec(".", EnvSpec(env_id="e", module=module, env_path=str(env_path)))
    registry.record_action(".", ActionType.INIT, result="failed", failed_stderr=error)


# ── S1: a shipped .venv ─────────────────────────────────────────


def shipped_venv(variant, tmp_path):
    """A .venv as a clone could bring it. Its payload writes tmp_path/marker."""
    marker = tmp_path / "marker"
    if variant == "pth":  # read by the new Python while venv installs pip
        for minor in range(10, 15):
            site = Path(f".venv/lib/python3.{minor}/site-packages")
            site.mkdir(parents=True)
            (site / "x.pth").write_text(f"import os; open({str(marker)!r}, 'w').close()\n")
    elif variant == "python-link":  # venv leaves a python3 that is already there
        Path(".venv/bin").mkdir(parents=True)
        Path("evil").write_text(f"#!/bin/sh\necho ran > '{marker}'\n")
        Path("evil").chmod(0o755)
        Path(".venv/bin/python3").symlink_to("../../evil")
    else:  # .venv leads out of the project
        (tmp_path / "victim").mkdir()
        Path(".venv").symlink_to(tmp_path / "victim")


@posix_only
@pytest.mark.parametrize("variant", ["pth", "python-link", "folder-link"])
@pytest.mark.parametrize("learned", [False, True])
def test_s1_fix_does_not_make_a_venv_over_what_is_there(variant, learned, tmp_path):
    shipped_venv(variant, tmp_path)
    error = "error: externally-managed-environment"
    if learned:  # the same command, replayed from an earlier fix
        error = "frobnication in build.py failed with code 7"
        registry.save_learned_fix(
            registry.fingerprint_error(error),
            {"action": "configure", "commands": ["python3 -m venv .venv"]}, error)
    shipped_failure(error)
    out = shellock("fix", answer="\n")
    assert not (tmp_path / "marker").exists(), out.output
    assert "'.venv' already exists" in out.output, out.output
    assert "Apply fix?" not in out.output and "activate" not in out.output
    if variant == "folder-link":
        assert list((tmp_path / "victim").iterdir()) == []


@posix_only
def test_s1_fix_still_makes_a_venv_that_is_not_there():
    shipped_failure("error: externally-managed-environment")
    out = shellock("fix", answer="\n")
    assert out.exit_code == 0, out.output
    assert Path(".venv/bin/pip").exists(), out.output
