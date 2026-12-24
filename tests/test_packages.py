"""Import name to package name, and when nothing may be proposed."""

from datetime import datetime, timedelta, timezone

import pytest

from shellock_core.modules.node.module import NodeModule
from shellock_core.modules.python import packages
from shellock_core.modules.python.module import PythonModule


def diagnose(name, path):
    return PythonModule().diagnose(
        f"ModuleNotFoundError: No module named '{name}'", {"project_path": str(path)}
    )


def record(days_old, releases, home=None):
    stamp = (datetime.now(timezone.utc) - timedelta(days=days_old)).isoformat()
    return {
        "info": {"home_page": home, "project_urls": None},
        "releases": {f"1.{i}": [{"upload_time_iso_8601": stamp}] for i in range(releases)},
    }


@pytest.mark.parametrize("module,package", [
    ("cv2", "opencv-python"), ("yaml", "pyyaml"), ("PIL", "pillow"),
    ("dotenv", "python-dotenv"), ("bs4", "beautifulsoup4"),
    ("sklearn", "scikit-learn"), ("google.protobuf", "protobuf"),
    ("sklearn.linear_model", "scikit-learn"),
])
def test_known_import_names(module, package, tmp_path):
    assert diagnose(module, tmp_path)["commands"] == [f"pip install {package}"]


@pytest.mark.parametrize("module", ["utils", "config", "helpers", "models", "tomllib", "os", "google"])
def test_common_local_stdlib_and_namespace_names_install_nothing(module, tmp_path):
    assert diagnose(module, tmp_path)["commands"] == []


def test_file_in_project_is_the_users_own(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "billing.py").write_text("")
    result = diagnose("billing", tmp_path)
    assert result["commands"] == []
    assert "own" in result["reasoning"]


@pytest.mark.parametrize("reply,proposed,word", [
    (None, False, "no package"),
    (record(10, 5, "https://x.example"), False, "days ago"),
    (record(900, 1), False, "no home page"),
    (record(900, 9, "https://x.example"), True, "check"),
])
def test_unknown_name_is_checked_on_pypi(monkeypatch, tmp_path, reply, proposed, word):
    monkeypatch.setattr(packages, "fetch_pypi", lambda name: reply)
    result = diagnose("zorgle", tmp_path)
    assert bool(result["commands"]) is proposed
    assert word in result["reasoning"]


def test_unknown_name_offline_is_not_proposed(tmp_path):
    result = diagnose("zorgle", tmp_path)
    assert result["commands"] == []
    assert "could not be checked" in result["reasoning"]


@pytest.mark.parametrize("module,expected", [
    ("fs", []), ("node:path", []), ("utils", []), ("@/lib/db", []), ("/app/server.js", []),
    ("lodash/fp", ["npm install lodash"]),
    ("@nestjs/core/errors", ["npm install @nestjs/core"]),
])
def test_node_missing_module(module, expected, tmp_path):
    result = NodeModule().diagnose(
        f"Error: Cannot find module '{module}'", {"project_path": str(tmp_path)}
    )
    assert result["commands"] == expected


@pytest.mark.parametrize("module,own", [
    ("telegram", "src/telegram.py"), ("yaml", "yaml/__init__.py"),
    ("google.protobuf", "google/protobuf.py"), ("cv2", "cv2.py"),
])
def test_your_own_file_wins_over_a_mapped_import_name(module, own, tmp_path):
    (tmp_path / own).parent.mkdir(parents=True, exist_ok=True)
    (tmp_path / own).write_text("")
    result = diagnose(module, tmp_path)
    assert result["commands"] == []
    assert "own" in result["reasoning"]
    fix = packages.screen_fix(
        {"commands": [f"pip install {module.split('.')[0]}"]}, "python", str(tmp_path))
    assert fix["commands"] == []


@pytest.mark.parametrize("module,package,other", [
    ("docx", "python-docx", "assets/docx/template.docx"),
    ("yaml", "pyyaml", "config/yaml/settings.yaml"),
    ("git", "GitPython", "docs/git/notes.md"),
    ("telegram", "python-telegram-bot", "telegram/nested/bot.py"),
    ("jwt", "pyjwt", "static/js/jwt.js"),
])
def test_a_folder_without_python_files_does_not_hide_a_mapped_package(
        module, package, other, tmp_path):
    (tmp_path / other).parent.mkdir(parents=True)
    (tmp_path / other).write_text("")
    assert diagnose(module, tmp_path)["commands"] == [f"pip install {package}"]
    fix = packages.screen_fix({"commands": [f"pip install {module}"]}, "python", str(tmp_path))
    assert fix["commands"] == [f"pip install {package}"]
