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
