"""init installs what the description names; other ideas are only listed."""

import sys

import pytest

from shellock_core.modules.node.module import NodeModule
from shellock_core.modules.python.module import PythonModule


def spec_for(module, description):
    return module().build_spec(description, {})


def names(spec):
    return [p["name"] for p in spec["packages"]]


@pytest.mark.parametrize("description,expected", [
    ("small command line tool", []),
    ("a flask app with pandas and pytest", ["flask", "pandas", "pytest"]),
    ("scrape websites with playwright", ["playwright"]),
    ("telegram bot", ["python-telegram-bot"]),
    ("python 3.11 fastapi project with black", ["fastapi", "black", "uvicorn"]),
    ("data analysis with pandas and matplotlib.", ["pandas", "matplotlib"]),
    ("PyTorch and sklearn and scikit-learn", ["torch", "scikit-learn"]),
    ("machine learning project", []),
])
def test_python_installs_only_what_is_named(description, expected):
    assert names(spec_for(PythonModule, description)) == expected


@pytest.mark.parametrize("description,expected", [
    ("node react app with typescript", ["react", "typescript", "react-dom"]),
    ("express api with mongodb", ["express", "mongodb"]),
    ("a Vue.js frontend.", ["vue"]),
    ("react native app", ["react-native", "react"]),
    ("react-native app", ["react-native", "react"]),
])
def test_node_installs_only_what_is_named(description, expected):
    assert names(spec_for(NodeModule, description)) == expected


def test_other_ideas_are_listed_not_installed():
    spec = spec_for(PythonModule, "a flask app")
    assert "sqlalchemy" in spec["suggested"]
    assert "fastapi" not in spec["suggested"]  # another framework is not an extra
    warnings = str(PythonModule().validate_spec(spec))
    assert "Optional, not installed" in warnings


def test_keywords_match_whole_words():
    assert spec_for(PythonModule, "html client")["suggested"] == []


def test_no_template_names_a_standard_library_module():
    from shellock_core.modules.python.templates import TEMPLATES

    used = {p["name"] for t in TEMPLATES.values() for p in t["packages"]}
    assert not used & set(sys.stdlib_module_names)


def test_conflict_check_runs_only_the_environments_pip(monkeypatch, tmp_path):
    from shellock_core.cli import _check_conflicts
    from shellock_core.core.schemas import EnvSpec, PackageSpec

    ran = []
    monkeypatch.setattr("subprocess.run", lambda args, **kwargs: ran.append(args))
    spec = EnvSpec(env_id="e", module="python", env_path=str(tmp_path),
                   packages=[PackageSpec(name="flask")])
    _check_conflicts(spec, PythonModule())
    assert ran == []  # no environment yet, so no pip is run at all
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin" / "pip").write_text("")
    _check_conflicts(spec, PythonModule())
    assert ran[0][0] == str(tmp_path / "bin" / "pip")


def test_the_plan_shows_extras_as_they_will_run(monkeypatch, capsys):
    from shellock_core.core import ui
    from shellock_core.core.schemas import Command, EnvSpec, PackageSpec

    monkeypatch.delenv("SHELLOCK_PLAIN", raising=False)
    monkeypatch.setenv("COLUMNS", "200")
    monkeypatch.setattr("builtins.input", lambda *a: "n")
    spec = EnvSpec(env_id="e", module="python",
                   packages=[PackageSpec(name="uvicorn", extras=["standard"])])
    commands = [Command(command="pip install 'uvicorn[standard]'")]
    warnings = [{"level": "info", "message": "Also installs uvicorn[standard]"}]
    for show in (ui.show_plan_preview, ui.show_approval):
        show(spec, commands, warnings)
        out = capsys.readouterr().out
        assert out.count("uvicorn[standard]") == 3, out
