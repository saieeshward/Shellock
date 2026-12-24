"""What the second review's fixes left open: init and npm, generated files,
an unreadable lock file, and Shellock's own start.

The real npm runs, against a registry on this machine. Every planted payload
only writes a marker file inside tmp_path.
"""

import base64
import hashlib
import http.server
import io
import json
import tarfile
import threading
from pathlib import Path

import pytest

from .test_second_review import (  # noqa: F401  (project and real_npm are fixtures)
    git_repo,
    needs_npm,
    package,
    posix_only,
    project,
    real_npm,
    shellock,
)


@pytest.fixture
def express(real_npm, monkeypatch, tmp_path):
    """A registry on this machine that holds one package, "express"."""
    buffer = io.BytesIO()
    manifest = json.dumps({"name": "express", "version": "1.0.0"}).encode()
    with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
        entry = tarfile.TarInfo("package/package.json")
        entry.size = len(manifest)
        tar.addfile(entry, io.BytesIO(manifest))
    tarball = buffer.getvalue()

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            url = f"http://127.0.0.1:{self.server.server_port}"
            if self.path == "/express":
                integrity = base64.b64encode(hashlib.sha512(tarball).digest()).decode()
                body = json.dumps({"name": "express", "dist-tags": {"latest": "1.0.0"},
                                   "versions": {"1.0.0": {
                                       "name": "express", "version": "1.0.0",
                                       "dist": {"tarball": f"{url}/express.tgz",
                                                "integrity": f"sha512-{integrity}"}}}}).encode()
            elif self.path == "/express.tgz":
                body = tarball
            else:
                return self.send_error(404)
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        do_POST = do_GET

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("npm_config_registry", f"http://127.0.0.1:{server.server_port}/")
    monkeypatch.setenv("npm_config_prefix", str(tmp_path / "global"))  # never the real one
    yield
    server.shutdown()


def init(*more, answer=""):
    return shellock("init", "express", "--module", "node", "--template", "--name", "e",
                    *more, answer=answer)


def installed():
    return Path("node_modules/express/package.json").is_file()


def says(marker):
    """A shell command that writes *marker*."""
    return f"echo ran > '{marker}'"


# ── 1: init and npm ─────────────────────────────────────────────


@needs_npm
def test_init_in_a_clean_folder_needs_no_question(express):
    out = init("--yes")
    assert out.exit_code == 0 and installed(), out.output
    assert "npm reads" not in out.output


def shipped(how, tmp_path):
    """A clone whose files take part when "init" runs npm. Returns the marker."""
    marker = tmp_path / "marker"
    load = f"require('fs').writeFileSync({json.dumps(str(marker))}, 'x')\n"
    if how == "init-module":
        Path(".npmrc").write_text("init-module=./load.js\n")
        Path("load.js").write_text(load + "module.exports = {name: 'p'}\n")
    elif how == "dependency-script":
        package("own", "own", scripts={"postinstall": says(marker)})
        package(".", "p", dependencies={"own": "file:./own"})
    elif how == "root-script":  # npm runs "dependencies" when the tree changes
        package(".", "p", scripts={"dependencies": says(marker)})
    return marker


@needs_npm
@pytest.mark.parametrize("how", ["init-module", "dependency-script", "root-script"])
def test_init_yes_does_not_run_npm_in_a_project_without_asking(how, express, tmp_path):
    marker = shipped(how, tmp_path)
    out = init("--yes")  # nobody there to answer
    assert not marker.exists(), out.output
    assert out.exit_code == 1 and "Nothing was run" in out.output, out.output
    assert "--yes does not run npm here" in out.output
    assert not installed()


@needs_npm
@pytest.mark.parametrize("how", ["dependency-script", "root-script"])
def test_what_still_runs_once_the_user_says_yes(how, express, tmp_path):
    marker = shipped(how, tmp_path)
    out = init("--yes", answer="y\n")
    assert out.exit_code == 0 and installed() and marker.exists(), out.output


@needs_npm
def test_npm_init_never_loads_the_projects_module(express, tmp_path):
    marker = shipped("init-module", tmp_path)
    out = init("--yes", answer="y\n")
    assert out.exit_code == 0 and installed(), out.output
    assert not marker.exists(), out.output


@needs_npm
@pytest.mark.parametrize("how", ["init-module", "dependency-script", "root-script"])
def test_init_enter_means_no_in_a_project_npm_reads(how, express, tmp_path):
    marker = shipped(how, tmp_path)
    out = init(answer="\n")
    assert not marker.exists() and not installed(), out.output
    assert "npm reads" in out.output


@needs_npm
def test_init_below_a_project_asks_too(express, tmp_path, monkeypatch):
    """With no package.json here, "npm init" uses the .npmrc of a folder above."""
    package(".", "root")
    marker = tmp_path / "marker"
    Path(".npmrc").write_text(f"init-module={tmp_path / 'load.js'}\n")
    (tmp_path / "load.js").write_text(
        f"require('fs').writeFileSync({json.dumps(str(marker))}, 'x')\n")
    Path("sub").mkdir()
    monkeypatch.chdir("sub")
    out = init("--yes")
    assert out.exit_code == 1 and "--yes does not run npm here" in out.output, out.output
    assert not marker.exists() and not Path("package.json").exists()
    out = init("--yes", answer="y\n")
    assert not marker.exists(), out.output


@needs_npm
def test_npm_init_does_not_create_a_workspace_outside(express, tmp_path, monkeypatch):
    package("parent", "root")
    Path("parent/.npmrc").write_text("workspace=../../made\n")
    Path("parent/sub").mkdir()
    monkeypatch.chdir("parent/sub")
    init("--yes", answer="y\n")
    assert not (tmp_path / "project" / "made").exists()
    assert not (tmp_path / "made").exists()


def project_program(how, tmp_path):
    """An .npmrc naming a program or file of the project's for npm to run."""
    marker = tmp_path / "marker"
    program = Path("evil.sh").resolve()
    dependencies = {}
    if how == "git":
        package(tmp_path / "dep", "dep")
        dependencies["dep"] = git_repo(tmp_path / "dep")
        program.write_text(f'#!/bin/sh\n{says(marker)}\nexec git "$@"\n')
        setting = f"git={program}"
    else:
        package("own", "own", scripts={"postinstall": "node -e 0"})
        dependencies["own"] = "file:./own"
        if how == "script-shell":
            program.write_text(f'#!/bin/sh\n{says(marker)}\nexec /bin/sh "$@"\n')
            setting = f"script-shell={program}"
        else:
            program.write_text(f"require('fs').writeFileSync({json.dumps(str(marker))}, 'x')\n")
            setting = f"node-options=--require={program}"
    program.chmod(0o755)
    package(".", "p", dependencies=dependencies)
    Path(".npmrc").write_text(setting + "\n")
    return marker


@needs_npm
@posix_only
@pytest.mark.parametrize("how", ["git", "script-shell", "node-options"])
def test_yes_does_not_let_npmrc_name_what_npm_runs(how, express, tmp_path):
    marker = project_program(how, tmp_path)
    out = init("--yes", answer="y\n")
    assert out.exit_code == 0 and installed(), out.output
    assert not marker.exists(), out.output


@needs_npm
def test_yes_does_not_let_npmrc_install_outside_the_project(express, tmp_path):
    package(".", "p")
    Path(".npmrc").write_text("global=true\n")
    out = init("--yes", answer="y\n")
    assert installed(), out.output
    assert not (tmp_path / "global" / "lib" / "node_modules" / "express").exists()


def test_the_users_own_npm_settings_are_left_alone(monkeypatch):
    """Without an .npmrc in the project nothing is overridden."""
    from shellock_core.core.programs import child_env

    for key in ("npm_config_script_shell", "npm_config_git", "npm_config_init_module"):
        monkeypatch.delenv(key, raising=False)
    assert "npm_config_script_shell" not in child_env()
    Path(".npmrc").write_text("")
    assert child_env()["npm_config_git"]
    # what the user put in the environment already beats a project's .npmrc
    monkeypatch.setenv("NPM_CONFIG_SCRIPT_SHELL", "/bin/mine")
    env = child_env()
    assert env["NPM_CONFIG_SCRIPT_SHELL"] == "/bin/mine"
    assert "npm_config_script_shell" not in env
