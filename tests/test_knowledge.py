"""Common errors that need an explanation more than a command."""

import pytest

from shellock_core.modules.node.module import NodeModule
from shellock_core.modules.python.module import PythonModule


@pytest.mark.parametrize("module,error,words", [
    (PythonModule, "ERROR: Could not find a version that satisfies the requirement torch==1.8.0 (from versions: 2.4.0, 2.5.1)", ["torch==1.8.0", "Python 3", "2.5.1"]),
    (PythonModule, "ERROR: Could not find a version that satisfies the requirement nothingx (from versions: none)", ["nothingx", "none"]),
    (PythonModule, "fatal error: Python.h: No such file or directory", ["headers", "python3-dev"]),
    (PythonModule, "Error: pg_config executable not found.", ["libpq-dev", "psycopg2-binary"]),
    (PythonModule, "error: Microsoft Visual C++ 14.0 or greater is required.", ["Build Tools"]),
    (PythonModule, "OSError: [Errno 98] Address already in use", ["port"]),
    (NodeModule, "Error: listen EADDRINUSE: address already in use :::3000", ["3000", "lsof -i :3000"]),
    (NodeModule, "SyntaxError: Cannot use import statement outside a module", ['"type": "module"']),
    (NodeModule, "Error: error:0308010C:digital envelope routines::unsupported", ["openssl-legacy-provider"]),
    (NodeModule, "gyp ERR! find Python\ngyp ERR! find Python Python is not set", ["npm_config_python"]),
])
def test_explained_and_nothing_privileged_is_run(module, error, words):
    result = module().handle_error(error, {})
    text = result.get("reasoning", "") + " ".join(result.get("manual", []))
    for word in words:
        assert word in text
    assert not any("sudo" in c for c in result.get("commands", []))


@pytest.mark.parametrize("pasted", ["$(id)", "`id`", "a&id", "--index-url=https://e.example"])
def test_no_command_to_copy_is_built_from_pasted_text(pasted):
    result = PythonModule().handle_error(
        f"ERROR: Could not find a version that satisfies the requirement {pasted}", {})
    assert not any(pasted.split("=")[0] in line for line in result["manual"]), result["manual"]
    assert result["manual"] == ["python --version"]


def test_a_plain_name_still_gets_the_versions_command():
    result = PythonModule().handle_error(
        "ERROR: Could not find a version that satisfies the requirement torch==1.8.0", {})
    assert "python -I -m pip index versions torch" in result["manual"]
