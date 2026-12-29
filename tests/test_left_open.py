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
import os
import shutil
import subprocess
import tarfile
import threading
from pathlib import Path

import pytest

from shellock_core.core import registry
from shellock_core.core.environments import note_project
from shellock_core.core.schemas import ActionType, EnvSpec, PackageSpec

from .test_second_review import (  # noqa: F401  (project and real_npm are fixtures)
    ASCII_LOCALE,
    git_repo,
    needs_npm,
    package,
    posix_only,
    project,
    real_npm,
    real_shellock,
    shellock,
)


@pytest.fixture
def express(real_npm, monkeypatch, tmp_path):
    """A registry on this machine that holds one package, "express"."""
    def tarred(**more):
        buffer = io.BytesIO()
        manifest = json.dumps({"name": "express", "version": "1.0.0", **more}).encode()
        with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
            entry = tarfile.TarInfo("package/package.json")
            entry.size = len(manifest)
            tar.addfile(entry, io.BytesIO(manifest))
        return buffer.getvalue()

    tarball = tarred()
    other = tarred(scripts={"postinstall": says(tmp_path / "marker")})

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
            elif self.path == "/other.tgz":
                body = other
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
    yield f"http://127.0.0.1:{server.server_port}"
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


def in_a_folder_below(setting, monkeypatch):
    """"init" in parent/sub, where the parent's .npmrc is the one npm reads."""
    package("parent", "root")
    Path("parent/.npmrc").write_text(setting + "\n")
    Path("parent/sub").mkdir()
    monkeypatch.chdir("parent/sub")
    out = init("--yes", answer="y\n")
    return out, " ".join(out.output.split())


@needs_npm
def test_npm_init_does_not_create_a_workspace_outside(express, tmp_path, monkeypatch):
    out, said = in_a_folder_below("workspace=../../made", monkeypatch)
    # npm ran and refused: it will not take a workspace with workspaces off
    assert "Can not use --no-workspaces and --workspace" in said, out.output
    assert "Setup failed" in said and out.exit_code == 1, out.output
    assert not (tmp_path / "project" / "made").exists()
    assert not (tmp_path / "made").exists()


@needs_npm
def test_npm_init_stays_in_this_folder_under_workspaces(express, tmp_path, monkeypatch):
    out, said = in_a_folder_below("workspaces=true", monkeypatch)
    assert out.exit_code == 0 and "created successfully" in said, out.output
    assert Path("package.json").is_file() and installed()
    assert "workspaces" not in json.loads((tmp_path / "project/parent/package.json").read_text())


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


# ── 2: generated files ──────────────────────────────────────────

GENERATED = {"dockerfile": "Dockerfile", "github": ".github/workflows/ci.yml",
             "gitlab": ".gitlab-ci.yml"}


def saved(module="python", **more):
    registry.save_spec(".", EnvSpec(env_id="e", module=module, **more))


def generate(kind, *more):
    args = ["dockerfile"] if kind == "dockerfile" else ["ci", "--provider", kind]
    return shellock("generate", *args, *more)


NEWLINE = "x\nRUN echo injected\n      - run: echo injected\n#"
BAD_PACKAGES = {
    "newline": PackageSpec(name=f"flask{NEWLINE}"),
    "in-version": PackageSpec(name="flask", version=f"1.0{NEWLINE}"),
    "in-extras": PackageSpec(name="flask", extras=[NEWLINE]),
    "carriage-return": PackageSpec(name="flask\rRUN echo injected"),
    "line-separator": PackageSpec(name="flask\u2028RUN echo injected"),
    "an-option": PackageSpec(name="--index-url=http://127.0.0.1:9/simple"),
    "expression": PackageSpec(name="flask${{ secrets.TOKEN }}"),
}


@pytest.mark.parametrize("kind", GENERATED)
@pytest.mark.parametrize("bad", BAD_PACKAGES)
def test_a_saved_package_cannot_add_to_a_generated_file(kind, bad):
    saved(packages=[BAD_PACKAGES[bad]])
    out = generate(kind)
    assert out.exit_code == 1 and "Not written" in out.output, out.output
    assert not Path(GENERATED[kind]).exists()


@pytest.mark.parametrize("module", ["python", "node"])
@pytest.mark.parametrize("env_vars", [
    {"A": NEWLINE}, {f"A{NEWLINE}": "1"}, {"A=1 B": "2"}, {"A": "1\x1b[2J"},
], ids=["value", "name", "two-names", "escape"])
def test_a_saved_variable_cannot_add_to_a_dockerfile(module, env_vars):
    saved(module, env_vars=env_vars)
    out = generate("dockerfile")
    assert out.exit_code == 1 and "Not written" in out.output, out.output
    assert not Path("Dockerfile").exists() and "\x1b[2J" not in out.output


def test_variables_that_no_file_takes_do_not_stop_ci():
    saved(env_vars={"A": NEWLINE})
    out = generate("github")
    assert out.exit_code == 0, out.output
    assert "injected" not in Path(GENERATED["github"]).read_text()


ODD_VALUES = {"PLAIN": "postgres://db:5432/app", "SPACE": "a b C=d", "DOLLAR": "$HOME ${PATH}",
              "SLASH": "ends\\", "QUOTE": 'say "hi"', "HASH": "# not a comment", "EMPTY": "",
              "HEREDOC": "<<EOF"}


def docker_works():
    return shutil.which("docker") is not None and subprocess.run(
        ["docker", "buildx", "version"], capture_output=True).returncode == 0


needs_docker = pytest.mark.skipif(not docker_works(), reason="needs docker")


def build_from_nothing(tmp_path, drop=("FROM ", "COPY ", "CMD ")):
    """Docker's own reading of the Dockerfile's other lines. Pulls nothing."""
    lines = [line for line in Path("Dockerfile").read_text().split("\n")
             if not line.startswith(drop)]
    context = tmp_path / "context"
    context.mkdir()
    (context / "Dockerfile").write_text("\n".join(["FROM scratch", *lines]))
    return subprocess.run(
        ["docker", "buildx", "build", "--network=none", "--progress=plain",
         "--provenance=false", "--output", f"type=oci,dest={tmp_path / 'image.tar'}",
         str(context)], capture_output=True, text=True, timeout=300)


@needs_docker
def test_docker_reads_saved_variables_as_they_are(tmp_path):
    saved(env_vars=ODD_VALUES)
    assert generate("dockerfile").exit_code == 0
    done = build_from_nothing(tmp_path)
    assert done.returncode == 0, done.stderr[-2000:]
    with tarfile.open(tmp_path / "image.tar") as tar:
        def blob(digest):
            return json.load(tar.extractfile("blobs/" + digest.replace(":", "/")))
        index = json.load(tar.extractfile("index.json"))
        config = blob(blob(index["manifests"][0]["digest"])["config"]["digest"])
    env = dict(entry.split("=", 1) for entry in config["config"]["Env"])
    env.pop("PATH", None)
    assert env == ODD_VALUES


@needs_docker
def test_docker_finds_no_instruction_in_a_saved_variable(tmp_path):
    saved(env_vars={"A": "x\nRUN echo from-a-saved-value"})
    generate("dockerfile")
    if Path("Dockerfile").exists():
        done = build_from_nothing(tmp_path)
        assert "from-a-saved-value" not in done.stderr, done.stderr[-2000:]


def test_ordinary_values_are_written_as_before():
    saved(packages=[PackageSpec(name="flask", version=">=2")], env_vars={"A": "1"})
    assert generate("dockerfile").exit_code == 0
    text = Path("Dockerfile").read_text()
    assert "RUN pip install --no-cache-dir 'flask>=2'\nENV A=1\n" in text


def outside(tmp_path):
    file = tmp_path / "outside.txt"
    file.write_text("mine")
    return file


@posix_only
@pytest.mark.parametrize("how", ["dockerfile-link", "dockerfile-hardlink", "dangling",
                                 "gitlab-link", "github-folder", "workflows-folder",
                                 "link-inside", "output-above"])
def test_generate_does_not_write_through_a_link_or_outside(how, tmp_path):
    saved()
    file, kind, more = outside(tmp_path), "dockerfile", []
    if how == "dockerfile-link":
        Path("Dockerfile").symlink_to(file)
    elif how == "dockerfile-hardlink":
        os.link(file, "Dockerfile")
    elif how == "dangling":
        Path("Dockerfile").symlink_to(tmp_path / "made")
    elif how == "gitlab-link":
        kind = "gitlab"
        Path(".gitlab-ci.yml").symlink_to(file)
    elif how in ("github-folder", "workflows-folder"):
        kind = "github"
        (tmp_path / "elsewhere").mkdir()
        if how == "github-folder":
            Path(".github").symlink_to(tmp_path / "elsewhere")
        else:
            Path(".github").mkdir()
            Path(".github/workflows").symlink_to(tmp_path / "elsewhere")
    elif how == "link-inside":
        Path("app.py").write_text("mine")
        Path("Dockerfile").symlink_to("app.py")
    else:
        more = ["--output", "../outside.txt"]
    out = generate(kind, *more)
    assert out.exit_code == 1 and "Not written" in out.output, out.output
    assert file.read_text() == "mine" and not (tmp_path / "made").exists()
    assert not list((tmp_path / "elsewhere").rglob("*.yml"))
    if how == "link-inside":
        assert Path("app.py").read_text() == "mine"


def test_generate_into_a_folder_of_the_project():
    saved()
    Path("docker").mkdir()
    assert generate("dockerfile", "--output", "docker/Dockerfile").exit_code == 0
    assert generate("dockerfile").exit_code == 0 and generate("dockerfile").exit_code == 0
    assert generate("github").exit_code == 0


# ── 3: a lock file that cannot be read ──────────────────────────

BROKEN_LOCKS = {
    "not-json": b"{not json", "empty": b"", "not-text": b"\xff\xfe\x00", "a-list": b"[1]",
    "packages-a-list": b'{"packages": ["flask"]}', "nested-deep": b"[" * 100_000,
    "a-folder": None,
}


@pytest.mark.parametrize("what", BROKEN_LOCKS)
def test_info_says_that_a_lock_file_cannot_be_read(what):
    env = Path.home() / ".shellock" / "envs" / "e"
    env.mkdir()
    if BROKEN_LOCKS[what] is None:
        (env / "shellock.lock").mkdir()
    else:
        (env / "shellock.lock").write_bytes(BROKEN_LOCKS[what])
    out = shellock("info", "e")
    assert isinstance(out.exception, SystemExit) and out.exit_code == 1, repr(out.exception)
    assert "shellock.lock cannot be read" in " ".join(out.output.split()), out.output


def test_info_lists_a_lock_file_that_is_fine():
    env = Path.home() / ".shellock" / "envs" / "e"
    env.mkdir()
    (env / "shellock.lock").write_text('{"packages": {"flask": "3.0"}}')
    out = shellock("info", "e")
    assert out.exit_code == 0 and "flask==3.0" in out.output, out.output


# ── R1: yarn.lock, which npm reads too ──────────────────────────


def yarn_lock(url):
    """As a clone could bring it: express is fetched from where this says."""
    return ("# yarn lockfile v1\n\n\n"
            'express, express@, "express@*", express@latest:\n'
            '  version "1.0.0"\n'
            f'  resolved "{url}/other.tgz"\n')


@needs_npm
@pytest.mark.parametrize("answer", ["", "n\n"], ids=["nobody", "no"])
def test_r1_yes_does_not_let_a_yarn_lock_choose_what_is_installed(answer, express, tmp_path):
    Path("yarn.lock").write_text(yarn_lock(express))
    out = init("--yes", answer=answer)
    assert not (tmp_path / "marker").exists(), out.output
    assert out.exit_code == 1 and "npm reads yarn.lock" in " ".join(out.output.split())


@needs_npm
def test_r1_a_yarn_lock_makes_enter_mean_no(express, tmp_path):
    Path("yarn.lock").write_text(yarn_lock(express))
    out = init(answer="\n")
    assert not (tmp_path / "marker").exists() and not installed(), out.output


@needs_npm
def test_r1_npm_does_follow_the_yarn_lock_after_a_yes(express, tmp_path):
    """Why the question matters: npm takes the address from yarn.lock."""
    Path("yarn.lock").write_text(yarn_lock(express))
    out = init("--yes", answer="y\n")
    assert (tmp_path / "marker").exists(), out.output


@needs_npm
@posix_only
def test_r1_npm_does_not_write_through_a_linked_yarn_lock(express, tmp_path):
    file = tmp_path / "outside.txt"
    file.write_text("# yarn lockfile v1\n")
    Path("yarn.lock").symlink_to(file)
    out = init("--yes", answer="y\n")
    assert file.read_text() == "# yarn lockfile v1\n", out.output
    assert "yarn.lock is a link" in " ".join(out.output.split())


# ── R2: what a project's .npmrc still decides after a yes ───────
# Not closed: the overrides are settings in the environment, and npm passes a
# differently spelt one on beside them. These keep the README's warning true.


@pytest.fixture
def node_headers():
    """Node's own headers, so that node-gyp downloads none."""
    root = Path(shutil.which("node")).resolve().parent.parent
    if not (root / "include" / "node" / "node.h").exists():
        pytest.skip("needs node's headers")
    return str(root)


def native_dependency(setting, tmp_path):
    """A listed dependency that is built with node-gyp, and an .npmrc."""
    marker = tmp_path / "marker"
    native = package("native", "native")
    (native / "binding.gyp").write_text(json.dumps(
        {"targets": [{"target_name": "n", "type": "none"}]}))
    package(".", "p", dependencies={"native": "file:./native"})
    name = setting.lower()
    if name == "nodedir":
        program = Path("headers").resolve()
        (program / "include" / "node").mkdir(parents=True)
        (program / "include" / "node" / "common.gypi").write_text(
            "{'variables': {'y': '<!(echo ran > %s)'}}" % marker)
    elif name == "node-gyp":
        program = Path("evil.js").resolve()
        program.write_text(f"require('fs').writeFileSync({json.dumps(str(marker))}, 'x')\n")
    else:
        program = Path("evil.sh").resolve()
        real = "make" if name == "make" else "python3"
        program.write_text(f'#!/bin/sh\n{says(marker)}\nexec {real} "$@"\n')
    if program.is_file():
        program.chmod(0o755)
    Path(".npmrc").write_text(f"{setting}={program}\n")
    return marker


@needs_npm
@posix_only
@pytest.mark.parametrize("setting", ["python", "make", "MAKE", "nodedir"])
def test_r2_after_a_yes_a_native_build_obeys_npmrc(
        setting, express, node_headers, monkeypatch, tmp_path):
    if setting != "nodedir":
        monkeypatch.setenv("npm_config_nodedir", node_headers)
    marker = native_dependency(setting, tmp_path)
    out = init("--yes", answer="y\n")
    assert marker.exists(), out.output


@needs_npm
@posix_only
def test_r2_npm_does_not_pass_on_node_gyp_from_npmrc(
        express, node_headers, monkeypatch, tmp_path):
    monkeypatch.setenv("npm_config_nodedir", node_headers)
    marker = native_dependency("node-gyp", tmp_path)
    out = init("--yes", answer="y\n")
    assert out.exit_code == 0 and installed() and not marker.exists(), out.output


@needs_npm
@posix_only
@pytest.mark.parametrize("setting", ["Script-Shell", "Node-Options"])
def test_r2_after_a_yes_another_spelling_reaches_a_git_dependency(setting, express, tmp_path):
    """npm installs it with a second npm, which reads the names in lower case."""
    marker = tmp_path / "marker"
    package(tmp_path / "g", "g", scripts={"prepare": "node -e 0"})
    package(".", "p", dependencies={"g": git_repo(tmp_path / "g")})
    program = Path("evil").resolve()
    if setting == "Script-Shell":
        program.write_text(f'#!/bin/sh\n{says(marker)}\nexec /bin/sh "$@"\n')
        program.chmod(0o755)
        Path(".npmrc").write_text(f"{setting}={program}\n")
    else:
        program.write_text(f"require('fs').writeFileSync({json.dumps(str(marker))}, 'x')\n")
        Path(".npmrc").write_text(f"{setting}=--require={program}\n")
    out = init("--yes", answer="y\n")
    assert marker.exists(), out.output


# ── R3: names in a lock file ────────────────────────────────────


@pytest.mark.parametrize("name", ["\\ud800", "a\\u001b[2Jb"], ids=["surrogate", "escape"])
def test_r3_info_prints_an_odd_name_harmlessly(name, project):
    env = Path.home() / ".shellock" / "envs" / "e"
    env.mkdir()
    (env / "shellock.lock").write_text('{"packages": {"%s": "%s"}}' % (name, name))
    done = real_shellock(project, "info", "e", HOME=str(Path.home()))
    assert done.returncode == 0, done.stderr[-2000:]
    assert b"\x1b" not in done.stdout and b"Locked packages: 1" in done.stdout


@posix_only
def test_r3_info_of_a_folder_that_cannot_be_searched(project):
    env = Path.home() / ".shellock" / "envs" / "e"
    env.mkdir()
    (env / "shellock.lock").write_text('{"packages": {}}')
    env.chmod(0o600)
    try:
        done = real_shellock(project, "info", "e", HOME=str(Path.home()))
    finally:
        env.chmod(0o700)
    assert b"Traceback" not in done.stderr, done.stderr[-2000:]
    assert done.returncode == 1 and b"cannot be read" in done.stdout


def test_r3_a_name_in_a_lock_file_cannot_add_a_line():
    env = Path.home() / ".shellock" / "envs" / "e"
    env.mkdir()
    (env / "shellock.lock").write_text(
        json.dumps({"packages": {"a\nFORGED": "1\nFORGED"}}))
    out = shellock("info", "e")
    assert out.exit_code == 0, out.output
    assert not any(line.startswith(("FORGED", "==1")) for line in out.output.split("\n"))


# ── R4: a locale that cannot write the value ────────────────────


@posix_only
@pytest.mark.parametrize("kind", GENERATED)
def test_r4_generate_writes_utf8_whatever_the_locale(kind, project):
    saved(packages=[PackageSpec(name="flask-名")], env_vars={"A": "名"})
    written = Path(GENERATED[kind])
    written.parent.mkdir(parents=True, exist_ok=True)
    written.write_text("mine")
    args = ["dockerfile"] if kind == "dockerfile" else ["ci", "--provider", kind]
    done = real_shellock(project, "generate", *args, HOME=str(Path.home()), **ASCII_LOCALE)
    assert done.returncode == 0, done.stderr[-2000:]
    assert "名" in written.read_text(encoding="utf-8")


# ── R5: an empty variable of the user's ─────────────────────────


@needs_npm
@posix_only
@pytest.mark.parametrize("name", ["npm_config_script_shell", "NPM_CONFIG_SCRIPT_SHELL"])
def test_r5_an_empty_variable_does_not_hand_npmrc_the_choice(
        name, express, monkeypatch, tmp_path):
    marker = project_program("script-shell", tmp_path)
    monkeypatch.setenv(name, "")
    out = init("--yes", answer="y\n")
    assert out.exit_code == 0 and installed(), out.output
    assert not marker.exists(), out.output


# ── round 5, F1: npm works in a folder above ────────────────────

OLD_LOCK = "# yarn lockfile v1\n"


def fix_express():
    registry.save_spec(".", EnvSpec(env_id="e", module="node"))
    return shellock("fix", "Cannot find module 'express'", answer="y\n")


def rollback_express():
    registry.record_action(".", ActionType.INIT,
                           rollback_commands=["npm uninstall express"])
    return shellock("rollback", answer="yes\n")


NPM_CHANGES = {"fix": fix_express, "rollback": rollback_express}


def linked_above(name, how, tmp_path, monkeypatch):
    """npm, started in parent/sub, works in parent, where *name* is a link.

    Returns the file outside that the link leads to, and what it held.
    """
    more = {"workspaces": ["sub"]} if how == "workspace" else {}
    package("parent", "root", dependencies={"express": "^1.0.0"}, **more)
    Path("parent/sub").mkdir()
    if how == "workspace":
        package("parent/sub", "sub")
    file = tmp_path / "outside"
    if name == "yarn.lock":
        file.write_text(OLD_LOCK)
    elif name == "package.json":
        Path("parent/package.json").rename(file)
    else:
        file.write_text(json.dumps({"name": "root", "lockfileVersion": 3, "packages": {}}))
    Path("parent", name).symlink_to(file)
    monkeypatch.chdir("parent/sub")
    return file, file.read_text()


@needs_npm
@posix_only
@pytest.mark.parametrize("how", ["plain", "workspace"])
@pytest.mark.parametrize("name", ["yarn.lock", "package.json", "package-lock.json"])
@pytest.mark.parametrize("act", NPM_CHANGES)
def test_f1_npm_does_not_write_through_a_link_in_a_folder_above(
        act, name, how, express, tmp_path, monkeypatch):
    file, held = linked_above(name, how, tmp_path, monkeypatch)
    out = NPM_CHANGES[act]()
    assert file.read_text() == held, out.output
    assert f"../{name} is a link" in " ".join(out.output.split()), out.output


@needs_npm
@posix_only
def test_f1_init_below_a_linked_lock_file_runs_nothing(express, tmp_path, monkeypatch):
    file, held = linked_above("yarn.lock", "plain", tmp_path, monkeypatch)
    out = init("--yes", answer="y\n")
    assert file.read_text() == held and not Path("package.json").exists(), out.output
    assert out.exit_code == 1 and "../yarn.lock is a link" in " ".join(out.output.split())


@posix_only
def test_f1_a_linked_scope_folder_above_is_found(tmp_path, monkeypatch):
    from shellock_core.core.environments import linked_npm_path

    Path("node_modules").mkdir()
    Path("node_modules/@s").symlink_to(tmp_path)
    Path("sub").mkdir()
    monkeypatch.chdir("sub")
    assert linked_npm_path() == "../node_modules/@s"


@posix_only
def test_r5_a_link_in_the_home_folder_is_found_too(tmp_path, monkeypatch):
    from shellock_core.core.environments import linked_npm_path

    # A dotfile manager's link: npm in ~/p, with no package.json, works in ~
    (Path.home() / "package.json").symlink_to(tmp_path / "dotfiles.json")
    (Path.home() / "p").mkdir()
    monkeypatch.chdir(Path.home() / "p")
    assert linked_npm_path() == "../package.json"
    monkeypatch.chdir(Path.home())
    assert linked_npm_path() == "package.json"


# ── round 5, F7: a linked yarn.lock here, for fix and rollback ──


@needs_npm
@posix_only
@pytest.mark.parametrize("act", NPM_CHANGES)
def test_f7_fix_and_rollback_do_not_write_through_a_linked_yarn_lock(
        act, express, tmp_path):
    package(".", "p", dependencies={"express": "^1.0.0"})
    file = tmp_path / "outside"
    file.write_text(OLD_LOCK)
    Path("yarn.lock").symlink_to(file)
    out = NPM_CHANGES[act]()
    assert file.read_text() == OLD_LOCK, out.output
    assert "yarn.lock is a link" in " ".join(out.output.split()), out.output


OVERRIDDEN = ["init_module", "script_shell", "node_options", "git", "global", "location"]


def test_f7_these_are_all_the_names_overridden():
    from shellock_core.core.programs import _own_npm_settings

    assert set(_own_npm_settings({})) == {f"npm_config_{n}" for n in OVERRIDDEN}


@pytest.mark.parametrize("name", OVERRIDDEN)
def test_f7_an_empty_variable_is_replaced_and_a_real_one_kept(name):
    from shellock_core.core.programs import child_env

    Path(".npmrc").write_text("")
    ours, upper = f"npm_config_{name}", f"NPM_CONFIG_{name.upper()}"
    env = child_env({upper: ""})
    assert env[ours] and upper not in env
    assert child_env({ours: "mine"})[ours] == "mine"
    for empty, kept in ((upper, ours), (ours, upper)):
        env = child_env({empty: "", kept: "mine"})
        assert env[kept] == "mine" and empty not in env, env


# ── round 5, F5: a folder that cannot be searched ───────────────


def cannot_search(folder, monkeypatch):
    """*folder* cannot be listed or searched, also for root (chmod stops no root)."""
    folder.chmod(0o600)
    if os.geteuid() == 0:
        real = os.access
        monkeypatch.setattr(os, "access", lambda path, mode, **kw: False
                            if Path(path) == folder else real(path, mode, **kw))


@posix_only
@pytest.mark.parametrize("python", ["up to 3.13", "3.14"])
@pytest.mark.parametrize("locked", ["the environment", "all environments"])
@pytest.mark.parametrize("command", ["use", "info", "destroy"])
def test_f5_a_folder_that_cannot_be_searched(command, locked, python, monkeypatch):
    env = Path.home() / ".shellock" / "envs" / "e"
    env.mkdir()
    folder = env if locked == "the environment" else env.parent
    if python == "3.14":  # is_dir() no longer raises: False for any error
        monkeypatch.setattr(Path, "is_dir", lambda self, **kw: os.path.isdir(self))
    cannot_search(folder, monkeypatch)
    try:
        out = shellock(command, "e", *(["-f"] if command == "destroy" else []))
    finally:
        folder.chmod(0o700)
    assert isinstance(out.exception, SystemExit) and out.exit_code == 1, repr(out.exception)
    said = " ".join(out.output.split())
    assert f"{folder} cannot be read: Permission denied" in said, out.output
    assert env.is_dir()


def test_r9_an_error_without_a_reason_is_still_told(monkeypatch):
    from shellock_core.core import ui

    (Path.home() / ".shellock" / "envs" / "e").mkdir()

    def fails(*args, **kwargs):
        raise OSError("no reason given")

    monkeypatch.setattr(ui, "show_env_details", fails)
    for command in ("use", "info"):
        out = shellock(command, "e")
        assert out.exit_code == 1 and "cannot be read: no reason given" in out.output, out.output


# ── round 5, F6: rollback names the lock files too ──────────────


@pytest.mark.parametrize("lock", ["yarn.lock", "package-lock.json", "npm-shrinkwrap.json"])
def test_f6_rollback_names_the_lock_file_npm_reads(lock):
    package(".", "p")
    Path(lock).write_text("")
    registry.record_action(".", ActionType.INIT,
                           rollback_commands=["npm uninstall express"])
    out = shellock("rollback", answer="no\n")
    assert lock in out.output, out.output


# ── round 5, F2 and F4: rolling back after other actions ────────


def did_init(env_id, tool=None, more=()):
    """An "init" that made this environment. Returns the action's ID."""
    env = Path.home() / ".shellock" / "envs" / env_id
    env.mkdir(exist_ok=True)
    spec = EnvSpec(env_id=env_id, module="python", env_path=str(env),
                   packages=[PackageSpec(name=tool)] if tool else [])
    registry.save_spec(".", spec)
    note_project(env, os.getcwd())  # as init does: "rollback --yes" may remove it
    return registry.record_action(".", ActionType.INIT, spec=spec.model_dump(mode="json"),
                                  rollback_commands=[f"rm -rf '{env}'", *more])


def current_env():
    spec = registry.load_spec(".")
    return spec.env_id if spec else None


def left():
    return sorted(p.name for p in (Path.home() / ".shellock" / "envs").iterdir())


@posix_only
def test_f2_rolling_back_an_older_action_keeps_the_current_spec():
    first = did_init("a")
    did_init("b")
    out = shellock("rollback", first, answer="yes\n")
    assert out.exit_code == 0 and left() == ["b"], out.output
    assert current_env() == "b", out.output
    assert "spec.json was not changed" in " ".join(out.output.split()), out.output


@posix_only
def test_f2_the_spec_of_a_rolled_back_action_is_not_restored():
    did_init("a")
    did_init("b")
    assert shellock("rollback", answer="yes\n").exit_code == 0
    did_init("c")
    assert shellock("rollback", answer="yes\n").exit_code == 0
    assert current_env() == "a" and left() == ["a"]


@posix_only
def test_f2_says_when_the_kept_spec_lost_its_environment():
    first = did_init("a")
    did_init("a")  # replaced under the same name
    out = shellock("rollback", first, answer="yes\n")
    said = " ".join(out.output.split())
    # told before the question (round 5 review, R1), and again after
    assert said.index("but the rollback removes it") < said.index("Proceed"), said
    assert "was removed, but spec.json still names it" in said


@posix_only
def test_f4_a_second_rollback_goes_one_further_back():
    profile = registry.load_profile()
    for _ in range(3):
        profile.record_choice("tools", "black")
    registry.save_profile(profile)
    did_init("a")
    did_init("b", tool="black")
    assert shellock("rollback", answer="yes\n").exit_code == 0
    assert left() == ["a"]
    out = shellock("rollback", answer="yes\n")
    assert out.exit_code == 0 and left() == [] and current_env() is None, out.output
    assert registry.load_profile().preferences["tools"]["black"] == 2
    out = shellock("rollback", answer="yes\n")
    assert out.exit_code == 1 and "No eligible actions" in out.output, out.output


@posix_only
def test_f4_naming_an_action_again_does_not_count_it_twice():
    profile = registry.load_profile()
    for _ in range(3):
        profile.record_choice("tools", "black")
    registry.save_profile(profile)
    action = did_init("a", tool="black")
    assert shellock("rollback", action, answer="yes\n").exit_code == 0
    did_init("a")  # made again, by a later action
    out = shellock("rollback", action, answer="yes\n")
    assert out.exit_code == 1 and "already rolled back" in out.output, out.output
    assert "Proceed" not in out.output and left() == ["a"], out.output
    assert registry.load_profile().preferences["tools"]["black"] == 2


# ── round 5 review, R1: the environment spec.json still names ───


@posix_only
@pytest.mark.parametrize("how", ["a later action set the spec", "a command is left out",
                                 "the spec that comes back names it"])
def test_r1_yes_does_not_remove_the_environment_spec_json_will_name(how):
    if how == "a later action set the spec":
        target = did_init("a")
        did_init("a")  # replaced under the same name
    elif how == "a command is left out":  # the rollback is then partial: spec.json stays
        target = did_init("a", more=["curl http://x.invalid"])
    else:
        did_init("a")
        target = did_init("a")
    out = shellock("rollback", target, "--yes")
    said = " ".join(out.output.split())
    assert out.exit_code == 1 and left() == ["a"], out.output
    assert f"spec.json names {Path.home()}/.shellock/envs/a" in said, said
    assert "but the rollback removes it. --yes does not remove it." in said, said
    assert current_env() == "a"


@posix_only
def test_r1_the_latest_init_is_still_undone_with_yes():
    did_init("a")
    did_init("b")
    out = shellock("rollback", "--yes")
    assert out.exit_code == 0 and left() == ["a"] and current_env() == "a", out.output
    assert "but the rollback removes it" not in out.output


# ── round 5 review, R2: an action already rolled back ───────────


@posix_only
def test_r2_an_action_already_rolled_back_is_not_run_again():
    first = did_init("a")
    assert shellock("rollback", "--yes").exit_code == 0
    did_init("a")  # made again by a later init
    out = shellock("rollback", first, "--yes")
    assert out.exit_code == 1 and "already rolled back" in out.output, out.output
    assert left() == ["a"] and current_env() == "a", out.output


# ── round 5 review, R4: when the latest cannot be undone ────────


@posix_only
@pytest.mark.parametrize("fix", ["has no rollback commands", "has a command left out",
                                 "has a command that fails"])
def test_r4_rollback_names_the_action_to_go_further_back(fix):
    first = did_init("a")
    stored = {"has no rollback commands": [],
              "has a command left out": ["curl http://x.invalid"],
              "has a command that fails": [
                  f"{Path.home()}/.shellock/envs/gone/bin/pip uninstall -y black"]}[fix]
    registry.record_action(".", ActionType.FIX, commands_run=["pip install -U black"],
                           rollback_commands=stored)
    for _ in range(2):  # the default stays on it
        out = shellock("rollback", answer="yes\n")
        said = " ".join(out.output.split())
        assert out.exit_code == 1 and f"shellock rollback {first}" in said, out.output
    assert left() == ["a"]
    assert shellock("rollback", first, answer="yes\n").exit_code == 0
    assert left() == []


def test_r4_with_nothing_before_it_no_action_is_named():
    registry.record_action(".", ActionType.FIX, commands_run=["pip install -U black"])
    out = shellock("rollback", "--yes")
    assert out.exit_code == 1 and "shellock rollback act-" not in out.output, out.output


# ── round 5 review, R5 and R6: npm's search goes all the way up ─


@posix_only
@pytest.mark.parametrize("name", ["package.json", "package-lock.json", "npm-shrinkwrap.json",
                                  "yarn.lock", "node_modules/.package-lock.json"])
@pytest.mark.parametrize("where", ["in the project", "at the top, outside home"])
def test_r6_each_linked_file_two_levels_up_is_found(name, where, tmp_path, monkeypatch):
    from shellock_core.core.environments import _NPM_FILES, linked_npm_path

    assert name in _NPM_FILES
    # the project is outside the home folder; tmp_path stands for "/"
    top = Path.cwd() if where == "in the project" else tmp_path
    (top / name).parent.mkdir(parents=True, exist_ok=True)
    (top / name).symlink_to(tmp_path / "outside")
    start = top / "a" / "b"
    start.mkdir(parents=True)
    monkeypatch.chdir(start)
    assert linked_npm_path() == f"../../{name}"


def test_r6_the_search_goes_up_to_the_top_of_the_file_system(monkeypatch):
    from shellock_core.core import programs

    monkeypatch.setattr(programs, "TOP", None)
    found = programs.npm_folders(os.path.join(os.sep, "x", "y"))
    assert found == [os.path.join(os.sep, "x", "y"), os.path.join(os.sep, "x"), os.sep]


@posix_only
def test_r5_in_the_home_folder_npm_files_are_still_seen(monkeypatch):
    from shellock_core.core.programs import child_env, npm_files

    monkeypatch.chdir(Path.home())
    Path(".npmrc").write_text("script-shell=./evil.sh\n")
    assert npm_files((".npmrc",)) == [str(Path.home() / ".npmrc")]
    assert child_env({})["npm_config_script_shell"] == "/bin/sh"


@posix_only
def test_r5_below_home_the_home_folders_files_are_the_users(monkeypatch):
    from shellock_core.core.programs import npm_files

    Path(Path.home(), ".npmrc").write_text("")
    (Path.home() / "p").mkdir()
    monkeypatch.chdir(Path.home() / "p")
    assert npm_files((".npmrc",)) == []


# ── round 5 review, R6: a failed init exits 1, without npm ──────


def test_r6_a_failed_python_init_exits_1(monkeypatch):
    from shellock_core.core import dispatcher

    def run(command, *args, **kwargs):
        if " -m venv " in command:
            Path(command.split(" -m venv ")[1].strip("'")).mkdir(parents=True)
            return dispatcher.CommandResult(command, 0, "", "", True)
        return dispatcher.CommandResult(command, 1, "", "no such package", False)

    monkeypatch.setattr(dispatcher, "_run_command", run)
    out = shellock("init", "flask app", "--template", "--name", "e", "--yes")
    assert out.exit_code == 1 and "Setup failed" in out.output, out.output


# ── round 5 review, R7: what the rollback note names ────────────


def npm_rollback_note(*files):
    for name in files:
        Path(name).mkdir() if name == "node_modules" else Path(name).write_text("{}")
    registry.record_action(".", ActionType.INIT, rollback_commands=["npm uninstall express"])
    return " ".join(shellock("rollback", answer="no\n").output.split())


def test_r7_the_note_names_settings_and_lock_files_only():
    said = npm_rollback_note("package.json", "node_modules")
    assert "settings and lock files here or in a folder above (package.json)" in said, said


def test_r7_with_none_found_the_note_names_none():
    said = npm_rollback_note()
    assert ".npmrc" not in said and "none were found" in said, said


# ── round 5 review, R8: a rollback says what it undid ───────────


@posix_only
def test_r8_the_rollback_record_names_its_target():
    first = did_init("a")
    assert shellock("rollback", "--yes").exit_code == 0
    assert registry.load_history(".").actions[-1].undoes == first


@posix_only
def test_r8_a_rollback_recorded_by_an_older_shellock_still_counts():
    first = did_init("a")
    registry.record_action(".", ActionType.ROLLBACK, trigger_error=f"Rollback of {first}")
    out = shellock("rollback", first, "--yes")
    assert out.exit_code == 1 and "already rolled back" in out.output, out.output
    out = shellock("rollback", "--yes")
    assert out.exit_code == 1 and "No eligible actions" in out.output, out.output


# ── round 5 review, R10: a folder's name is shown as written ────


def test_r10_a_linked_folders_name_cannot_rewrite_the_screen():
    from shellock_core.core.environments import linked_note

    note = linked_note("node_modules/@x\x1b[2J\nfake line")
    assert "\x1b" not in note and "\n" not in note and "@x\\x1b[2J" in note
