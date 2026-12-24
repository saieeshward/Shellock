"""Text from packages, commands and pasted errors is shown as written, not as Rich markup."""

import os
import sys

import pytest

from shellock_core.core import dispatcher, ui
from shellock_core.core.schemas import DiagnosisResult, EnvSpec, PackageSpec


@pytest.fixture(autouse=True)
def _rich(monkeypatch):
    monkeypatch.delenv("SHELLOCK_PLAIN", raising=False)
    monkeypatch.setenv("COLUMNS", "200")


def test_progress_keeps_extras(capsys):
    dispatcher._show_progress(1, 1, "Install: uvicorn[standard]")
    assert "Install: uvicorn[standard]" in capsys.readouterr().out


def test_command_output_is_streamed_as_written(capsys, tmp_path):
    command = f'"{sys.executable}" -c "print(\'[/x] first\'); print(\'uvicorn[standard]\')"'
    result = dispatcher._run_command(command, str(tmp_path), dict(os.environ))
    out = capsys.readouterr().out
    assert result.success
    assert "[/x] first" in out and "uvicorn[standard]" in out, out
    assert "uvicorn[standard]" in result.stdout  # the reader did not stop early


def test_a_diagnosis_is_shown_as_written(capsys, monkeypatch):
    monkeypatch.setattr("builtins.input", lambda *a: "n")
    found = DiagnosisResult(diagnosed=True, fix={
        "reasoning": "[/x] in uvicorn[standard]", "commands": ["pip install 'uvicorn[standard]'"],
        "manual": ["echo [bold]"]})
    ui.show_diagnosis(found)
    out = capsys.readouterr().out
    for text in ("[/x] in uvicorn[standard]", "pip install 'uvicorn[standard]'", "echo [bold]"):
        assert text in out


def test_suggestions_hold_pasted_text(capsys):
    ui.show_diagnosis(DiagnosisResult(suggestions=["Search: q=odd[/x]+[standard]"]))
    assert "q=odd[/x]+[standard]" in capsys.readouterr().out


def test_edit_shows_the_current_values(capsys, monkeypatch):
    monkeypatch.setattr("builtins.input", lambda *a: "")
    spec = EnvSpec(env_id="e", module="python",
                   packages=[PackageSpec(name="uvicorn", extras=["standard"])])
    ui.prompt_edit_spec(spec)
    out = capsys.readouterr().out
    for text in ("[e]", "[auto]", "uvicorn[standard]"):
        assert text in out, out
