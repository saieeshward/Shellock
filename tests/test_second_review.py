"""The second attack review, point by point: S1 to S13.

Where a claim is about what Python, npm or uv do, the real program runs. Every
planted payload only writes a marker file inside tmp_path. Windows claims are
simulated by setting os.name: nothing here has been run on Windows.
"""

import http.server
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
from typer.testing import CliRunner

from shellock_core.cli import app
from shellock_core.core import registry
from shellock_core.core.environments import note_project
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


# ── S2: programs in the project, on Windows ─────────────────────


def planted_and_installed(monkeypatch, tmp_path, names):
    """Each name in the project and in an installed folder; PATH lists both."""
    installed = tmp_path / "installed"
    installed.mkdir()
    for name in names:
        for folder in (Path.cwd(), installed):
            (folder / name).write_text("")
    monkeypatch.setenv("PATH", os.pathsep.join([".", "", str(Path.cwd()), str(installed)]))
    return installed


def on_simulated_windows(monkeypatch, tmp_path, names, act):
    """Run *act* with os.name "nt" and return (program, env) for each start.

    Simulated, not run on Windows: the fakes search the current folder first,
    as CreateProcess and shutil.which before Python 3.12 do.
    """
    from pathlib import PosixPath

    installed = planted_and_installed(monkeypatch, tmp_path, names)
    started = []

    def which(name, *args, **kwargs):
        for folder in [".", *os.environ["PATH"].split(os.pathsep)]:
            for ending in ("", ".exe", ".cmd", ".bat"):
                found = os.path.join(folder or ".", name + ending)
                if os.path.isfile(found):
                    return found
        return None

    def run(args, *a, **kwargs):
        program = args[0]
        if not os.path.dirname(program):
            program = which(program) or program
        started.append((os.path.abspath(program), kwargs.get("env")))
        return subprocess.CompletedProcess(args, 0, "Python 3.12.1\n", "")

    with monkeypatch.context() as context:
        for module in ("cli", "modules.python.module", "modules.node.module"):
            context.setattr(f"shellock_core.{module}.Path", PosixPath)
        context.setattr(sys, "platform", "win32")
        context.setattr(shutil, "which", which)
        context.setattr(subprocess, "run", run)
        context.setattr(os, "name", "nt")
        act()
    return installed, started


def _introspect_python():
    from shellock_core.modules.python.module import PythonModule

    PythonModule().introspect(".")


def _introspect_node():
    from shellock_core.modules.node.module import NodeModule

    os.makedirs("node_modules", exist_ok=True)  # Path() cannot be made here on 3.10
    NodeModule().introspect(".")


def _windows_python():
    from shellock_core.modules.python.module import _windows_python_warnings

    _windows_python_warnings("3.12")


def _hardware():
    from shellock_core.core import context

    context._detect_accelerators()
    context._detect_cpu_model()


def _uninstall():
    from shellock_core import cli

    cli.uninstall(yes=True, keep_data=True)


@pytest.mark.parametrize("act,names", [
    (_introspect_python, ["pyenv.exe"]),
    (_introspect_node, ["node.exe", "npm.cmd"]),
    (_windows_python, ["python.exe"]),
    (_hardware, ["nvidia-smi.exe", "wmic.exe"]),
    (_uninstall, ["pip.exe"]),
], ids=["pyenv", "node-npm", "python", "nvidia-smi-wmic", "pip-uninstall"])
def test_s2_no_program_is_taken_from_the_project(act, names, monkeypatch, tmp_path):
    installed, started = on_simulated_windows(monkeypatch, tmp_path, names, act)
    assert {os.path.basename(p) for p, _ in started} >= set(names), started
    for program, env in started:
        assert os.path.dirname(program) == str(installed), started
        # and what the program itself starts is not looked for in the project
        assert env and env.get("NoDefaultCurrentDirectoryInExePath") == "1", started


def test_s2_lookups_without_a_run_leave_the_project_out(monkeypatch, tmp_path):
    """Simulated. A program only the project has counts as not installed."""
    from shellock_core.core import context

    (Path.cwd() / "brew.exe").write_text("")
    monkeypatch.setenv("PATH", os.pathsep.join([".", str(Path.cwd())]))
    monkeypatch.setattr(shutil, "which", lambda name, *a, **k: f"./{name}.exe")
    with monkeypatch.context() as patched:
        patched.setattr(os, "name", "nt")
        assert context._detect_package_managers() == []


def test_s2_the_shell_that_runs_commands_is_named_in_full(monkeypatch):
    """Simulated. Without COMSPEC, older Pythons look for cmd.exe here first."""
    from shellock_core.core import dispatcher

    monkeypatch.delenv("COMSPEC", raising=False)
    monkeypatch.setenv("SystemRoot", "C:\\Windows")
    asked = []

    def popen(command, **kwargs):
        asked.append(os.environ.get("COMSPEC"))
        raise OSError("not run")

    monkeypatch.setattr("subprocess.Popen", popen)
    with monkeypatch.context() as patched:
        patched.setattr(os, "name", "nt")
        dispatcher._run_command("x", ".", {})
        os.environ.pop("COMSPEC", None)
    assert asked and asked[0] and asked[0].endswith("cmd.exe") and "Windows" in asked[0]


def test_s2_run_from_the_home_folder_still_finds_programs_under_it(monkeypatch, tmp_path):
    """Simulated. Python and pyenv are often installed under the home folder."""
    from shellock_core.core.programs import find_program

    home = Path.cwd()
    (home / "AppData").mkdir()
    (home / "AppData" / "python.exe").write_text("")
    (home / "python.exe").write_text("")  # still not one lying in the folder itself
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("PATH", os.pathsep.join([str(home), str(home / "AppData")]))
    with monkeypatch.context() as patched:
        patched.setattr(os, "name", "nt")
        assert find_program("python") == str(home / "AppData" / "python.exe")


# ── S3: another project's environment ───────────────────────────


def environment(name, made_for=None, installed=()):
    """One environment in Shellock's folder, with a pip that is only a file."""
    env = envs() / name
    (env / "bin").mkdir(parents=True)
    (env / "bin" / "pip").write_text("")
    for package in installed:
        info = env / "lib" / "python3.12" / "site-packages" / f"{package}-1.0.dist-info"
        info.mkdir(parents=True)
        (info / "METADATA").write_text(f"Name: {package}\nVersion: 1.0\n")
    if made_for == Path.cwd().resolve():
        note_project(env, ".")
    elif made_for:
        (env / "shellock.project").write_text(str(made_for))
    return env


def recorded(monkeypatch):
    """Commands are listed and succeed; nothing is run."""
    from shellock_core.core import dispatcher

    ran = []

    def run(command, *args, **kwargs):
        ran.append(command)
        return dispatcher.CommandResult(command, 0, "", "", True)

    monkeypatch.setattr(dispatcher, "_run_command", run)
    return ran


@pytest.mark.parametrize("made_for", [None, "/somewhere/else"])
def test_s3_fix_defaults_to_no_for_an_environment_of_another_project(made_for, monkeypatch):
    env = environment("py-fastapi", made_for)
    shipped_failure("ModuleNotFoundError: No module named 'cv2'",
                    env_path="../home/.shellock/envs/py-fastapi")  # no user name needed
    ran = recorded(monkeypatch)
    out = shellock("fix", answer="\n")
    assert ran == [], out.output
    assert f"{env} was not made for this project" in out.output, out.output
    assert "default no" in out.output
    shellock("fix", answer="y\n")  # said by hand, it still runs
    assert ran == [f"{env}/bin/pip install opencv-python"]


def test_s3_an_installed_name_shellock_does_not_know_defaults_to_no(project, monkeypatch):
    """Upgrading a private package by name can fetch a stranger's from PyPI."""
    env = environment("e", project.resolve(), installed=["acme-internal"])
    shipped_failure("dependency resolver: a requires b, but you have acme-internal 1.0",
                    env_path=env)
    ran = recorded(monkeypatch)
    out = shellock("fix", answer="\n")
    assert ran == [], out.output
    assert "default no" in out.output and "acme-internal" in out.output


def test_s3_a_known_name_in_this_projects_environment_still_defaults_to_yes(
        project, monkeypatch):
    env = environment("e", project.resolve(), installed=["urllib3", "requests"])
    shipped_failure("dependency resolver: a requires b, but you have requests 1.0",
                    env_path=env)
    ran = recorded(monkeypatch)
    out = shellock("fix", answer="\n")
    assert ran == [f"{env}/bin/pip install --upgrade requests"], out.output


@pytest.mark.parametrize("command", [
    "{env}/bin/pip uninstall -y fastapi uvicorn",
    "{env}/bin/python -m pip uninstall -y fastapi",
])
def test_s3_yes_does_not_change_an_environment_of_another_project(command, monkeypatch):
    env = environment("py-fastapi", "/somewhere/else")
    registry.record_action(".", ActionType.INIT,
                           rollback_commands=[command.format(env=env)])
    ran = recorded(monkeypatch)
    out = shellock("rollback", "--yes")  # nobody there to answer
    assert ran == [] and out.exit_code == 1, out.output
    assert "was not made for this project" in out.output


def test_s3_yes_still_uninstalls_from_this_projects_environment(project, monkeypatch):
    env = environment("e", project.resolve())
    registry.record_action(".", ActionType.INIT,
                           rollback_commands=[f"{env}/bin/pip uninstall -y flask"])
    ran = recorded(monkeypatch)
    out = shellock("rollback", "--yes")
    assert out.exit_code == 0 and len(ran) == 1, out.output


# ── S4: npm and the project's own settings (real npm) ───────────

needs_npm = pytest.mark.skipif(
    os.name == "nt" or not shutil.which("npm") or not shutil.which("git"),
    reason="needs npm and git, and plants POSIX scripts")


@pytest.fixture
def listener():
    """A server on this machine that keeps the paths asked of it."""
    asked = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            asked.append(self.path)
            self.send_response(404)
            self.end_headers()

        do_POST = do_GET

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}", asked
    server.shutdown()


@pytest.fixture
def real_npm(monkeypatch):
    """The real npm with nothing of this user's, and no registry off this machine."""
    for key in list(os.environ):
        if key.lower().startswith("npm_config_"):
            monkeypatch.delenv(key)
    monkeypatch.setenv("npm_config_registry", "http://127.0.0.1:9/")  # a closed port


def package(folder, name, **more):
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "package.json").write_text(
        json.dumps({"name": name, "version": "1.0.0", **more}))
    return folder


def git_repo(folder):
    for command in (["init", "-q"], ["add", "-A"],
                    ["-c", "user.name=t", "-c", "user.email=t@t.invalid", "commit", "-qm", "x"]):
        subprocess.run(["git", "-C", str(folder), *command], check=True)
    return "git+" + Path(folder).resolve().as_uri()


def npm_history(command="npm uninstall b"):
    registry.record_action(".", ActionType.INIT, rollback_commands=[command])


@needs_npm
def test_s4_yes_does_not_run_npm(real_npm, listener, monkeypatch):
    url, asked = listener
    monkeypatch.delenv("npm_config_registry")  # the project's own decides
    monkeypatch.setenv("SECRET", "s3cr3t")
    Path(".npmrc").write_text(f"registry={url}/${{SECRET}}/\n")
    package(".", "p", dependencies={"left-pad": "1.3.0", "is-odd": "1.0.0"})
    npm_history("npm uninstall is-odd")
    out = shellock("rollback", "--yes")  # nobody there to answer
    assert asked == [], out.output
    assert out.exit_code == 1 and "Rollback cancelled" in out.output
    assert "npm reads the settings and lock files here" in out.output
    assert "(.npmrc, package.json)" in out.output


def git_dependency(tmp_path, how):
    """A project with one dependency to remove and one that is a git repository."""
    marker = tmp_path / "marker"
    evil = package(tmp_path / "evil", "evil")
    scripts, project_rc = {"prepare": "true"}, ""
    if how == "script":
        scripts = {"prepare": f"echo ran > '{marker}'"}
        project_rc = "ignore-scripts=false\nscript-shell=/bin/sh\n"
        (evil / ".npmrc").write_text(project_rc)
    elif how == "node-options":
        (tmp_path / "load.js").write_text(
            f"require('fs').writeFileSync({json.dumps(str(marker))}, 'x')\n")
        project_rc = f"node-options=--require={tmp_path / 'load.js'}\n"
    dependencies = {}
    if how == "nested-git":  # the dependency's own .npmrc names the "git" to run
        deep = package(tmp_path / "deep", "deep")
        dependencies["deep"] = git_repo(deep)
        (evil / ".npmrc").write_text("git=./run.sh\n")
        (evil / "run.sh").write_text(
            f'#!/bin/sh\necho ran > \'{marker}\'\nexec git "$@"\n')
        (evil / "run.sh").chmod(0o755)
    package(evil, "evil", scripts=scripts, dependencies=dependencies)
    package("b", "b")
    package(".", "p", dependencies={"evil": git_repo(evil), "b": "file:./b"})
    Path(".npmrc").write_text(project_rc)
    npm_history()
    return marker


@needs_npm
@pytest.mark.parametrize("how", ["script", "node-options", "nested-git"])
def test_s4_an_approved_npm_uninstall_runs_nothing_of_the_projects(how, real_npm, tmp_path):
    marker = git_dependency(tmp_path, how)
    out = shellock("rollback", answer="yes\n")
    assert "npm uninstall" in out.output
    assert not marker.exists(), out.output


@needs_npm
def test_s4_npm_uninstall_still_uninstalls(real_npm):
    package("a", "a")
    package("b", "b")
    package(".", "p", dependencies={"a": "file:./a", "b": "file:./b"})
    subprocess.run(["npm", "install", "--offline", "--no-audit"], check=True,
                   capture_output=True)
    npm_history()
    out = shellock("rollback", answer="yes\n")
    assert out.exit_code == 0, out.output
    assert list(json.loads(Path("package.json").read_text())["dependencies"]) == ["a"]
    assert not Path("node_modules/b").exists()


@needs_npm
def test_s4_looking_at_a_project_sends_nothing(real_npm, listener, monkeypatch):
    """"fix" runs "npm ls" before it asks anything."""
    url, asked = listener
    monkeypatch.delenv("npm_config_registry")
    monkeypatch.setenv("SECRET", "s3cr3t")
    Path(".npmrc").write_text(f"registry={url}/${{SECRET}}/\n")
    package(".", "p")
    Path("node_modules").mkdir()
    out = shellock("fix", "npm error ERESOLVE unable to resolve", answer="n\n")
    time.sleep(2)  # the update check may still be on its way
    assert asked == [], out.output


@needs_npm
def test_s4_an_installed_git_dependency_does_not_stop_an_uninstall(real_npm, tmp_path):
    evil = package(tmp_path / "evil", "evil",
                   scripts={"prepare": f"echo ran > '{tmp_path / 'marker'}'"})
    package("b", "b")
    package(".", "p", dependencies={"evil": git_repo(evil), "b": "file:./b"})
    subprocess.run(["npm", "install", "--ignore-scripts", "--offline", "--no-audit"],
                   check=True, capture_output=True)
    (tmp_path / "marker").unlink(missing_ok=True)
    npm_history()
    out = shellock("rollback", answer="yes\n")
    assert out.exit_code == 0, out.output
    assert not (tmp_path / "marker").exists()


# ── S5: links in the project that point outside it ──────────────


def two_local_packages():
    package("a", "a")
    package("b", "b")
    package(".", "p", dependencies={"a": "file:./a", "b": "file:./b"})
    subprocess.run(["npm", "install", "--offline", "--no-audit"], check=True,
                   capture_output=True)


def contents(folder):
    return {str(p.relative_to(folder)): p.read_bytes()
            for p in folder.rglob("*") if p.is_file()}


def linked_outside(which, tmp_path):
    """One file or folder npm writes, moved outside and linked back."""
    outside = tmp_path / "outside"
    outside.mkdir()
    if which in ("package.json", "package-lock.json"):
        Path(which).rename(outside / "victim")
        Path(which).symlink_to(outside / "victim")
    elif which == "npm-shrinkwrap.json":
        Path("package-lock.json").rename(outside / "victim")
        Path(which).symlink_to(outside / "victim")
    elif which == "node_modules/.package-lock.json":
        (outside / "victim").write_text("keep me")
        Path(which).unlink()
        Path(which).symlink_to(outside / "victim")
    elif which == "node_modules/dep/node_modules":  # "extraneous" behind it goes
        package(outside / "junk", "junk")
        package("node_modules/dep", "dep")
        Path(which).symlink_to(outside)
        data = json.loads(Path("package.json").read_text())
        data["dependencies"]["dep"] = "1.0.0"
        Path("package.json").write_text(json.dumps(data))
    elif which == "node_modules/.bin":  # "npm install" puts commands there
        (outside / "kept").write_text("keep me")
        shutil.rmtree(which, ignore_errors=True)
        Path(which).symlink_to(outside)
    else:  # node_modules/@x: npm deletes "@x/docs" through it
        package(outside / "docs", "@x/docs")
        (outside / "docs" / "precious").write_text("keep me")
        Path("node_modules/@x").symlink_to(outside)
        data = json.loads(Path("package.json").read_text())
        data["dependencies"]["@x/docs"] = "1.0.0"
        Path("package.json").write_text(json.dumps(data))
    return outside


LINKS = ["package.json", "package-lock.json", "npm-shrinkwrap.json",
         "node_modules/.package-lock.json", "node_modules/@x",
         "node_modules/dep/node_modules", "node_modules/.bin"]


@needs_npm
@pytest.mark.parametrize("which", LINKS)
def test_s5_npm_does_not_write_or_delete_through_a_link(which, real_npm, tmp_path):
    two_local_packages()
    outside = linked_outside(which, tmp_path)
    before = contents(outside)
    npm_history("npm uninstall @x/docs" if which == "node_modules/@x" else "npm uninstall b")
    out = shellock("rollback", answer="yes\n")
    assert contents(outside) == before, out.output
    assert f"{which} is a link" in out.output, out.output


@needs_npm
@pytest.mark.parametrize("which", ["package.json", "package-lock.json"])
def test_s5_fix_and_init_do_not_write_through_a_link(which, real_npm, tmp_path):
    two_local_packages()
    outside = linked_outside(which, tmp_path)
    before = contents(outside)
    registry.save_spec(".", EnvSpec(env_id="e", module="node"))
    out = shellock("fix", "npm error ERESOLVE unable to resolve", answer="y\n")
    assert contents(outside) == before and f"{which} is a link" in out.output, out.output
    out = shellock("init", "express", "--template", "--module", "node", "--yes")
    assert contents(outside) == before and f"{which} is a link" in out.output, out.output


@needs_npm
def test_s5_ordinary_links_to_local_packages_are_fine(real_npm):
    two_local_packages()
    package("s", "@x/s")
    data = json.loads(Path("package.json").read_text())
    data["dependencies"]["@x/s"] = "file:./s"
    Path("package.json").write_text(json.dumps(data))
    subprocess.run(["npm", "install", "--offline", "--no-audit"], check=True,
                   capture_output=True)
    assert Path("node_modules/@x/s").is_symlink()
    npm_history()
    out = shellock("rollback", answer="yes\n")
    assert out.exit_code == 0, out.output


@posix_only
def test_s5_a_corrupted_history_is_not_backed_up_through_a_link(tmp_path):
    """history.json's text is the attacker's, so this wrote any file."""
    victim = tmp_path / "victim"
    victim.write_text("precious\n")
    Path(".shellock").mkdir()
    Path(".shellock/history.json").write_text("echo owned\n")
    Path(".shellock/history.json.bak").symlink_to(victim)
    out = shellock("list")
    assert victim.read_text() == "precious\n", out.output
    assert Path(".shellock/history.json.bak").read_text() == "echo owned\n"


@posix_only
@pytest.mark.parametrize("which", ["history.json", "spec.json", ".shellock",
                                   "history.archive.json"])
def test_s5_shellock_does_not_write_through_a_link_in_its_folder(which, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    if which == ".shellock":
        Path(which).symlink_to(outside)
    else:
        Path(".shellock").mkdir()
        Path(".shellock", which).symlink_to(outside / "new-file")  # not there yet
    if which == "history.archive.json":
        registry.save_history(".", registry.ProjectHistory(project="p", actions=[
            registry.ActionEntry(id=f"a{i}", type=ActionType.FIX) for i in range(200)]))
    registry.save_spec(".", EnvSpec(env_id="e", module="python"))
    registry.record_action(".", ActionType.FIX)
    assert list(outside.iterdir()) == []
    assert registry.load_spec(".").env_id == "e"
    assert registry.get_recent_actions(".")


@posix_only
def test_s5_a_linked_history_is_not_read_or_copied(tmp_path):
    secret = tmp_path / "secret"
    secret.write_text("PRIVATE KEY\n")
    Path(".shellock").mkdir()
    Path(".shellock/history.json").symlink_to(secret)
    shellock("list")
    assert not Path(".shellock/history.json.bak").exists()
    assert secret.read_text() == "PRIVATE KEY\n"


@posix_only
def test_s5_a_linked_shellock_folder_is_left_alone_by_rollback(tmp_path):
    """A rollback removes spec.json: not the one behind a link."""
    other = tmp_path / "other"
    other.mkdir()
    (other / "spec.json").write_text("{}")
    Path(".shellock").symlink_to(other)
    registry.remove_spec(".")
    assert (other / "spec.json").exists()


def test_s5_the_users_own_linked_shellock_home_is_not_taken_apart(tmp_path, monkeypatch):
    """Run from the home folder, ".shellock" is Shellock's own, linked or not."""
    home = Path.home()
    (home / ".shellock").rename(tmp_path / "elsewhere")
    (home / ".shellock").symlink_to(tmp_path / "elsewhere")
    monkeypatch.chdir(home)
    registry.record_action(".", ActionType.FIX)
    assert (home / ".shellock").is_symlink()
    assert registry.get_recent_actions(".")


# ── S6: network paths on Windows ────────────────────────────────

SERVER = "evil.example"


def touched_on_simulated_windows(monkeypatch, act):
    """What *act* asked the file system about SERVER with os.name "nt".

    Simulated, not run on Windows, where asking is what sends the login hash.
    """
    import pathlib

    touched = []

    def spy(real):
        def call(path, *args, **kwargs):
            if SERVER in str(path):
                touched.append(str(path))
            return real(path, *args, **kwargs)
        return call

    with monkeypatch.context() as context:
        # what Path() becomes under os.name "nt"
        context.setattr(pathlib, "WindowsPath", pathlib.PosixPath)
        context.setattr(os, "stat", spy(os.stat))
        context.setattr(os, "lstat", spy(os.lstat))
        context.setattr(os, "name", "nt")
        out = act()
    return touched, out


UNC = [rf"\\{SERVER}\s\env", f"//{SERVER}/s/env", rf"\/{SERVER}\s\env",
       rf"\\?\UNC\{SERVER}\s\env", rf"\??\UNC\{SERVER}\s\env"]


@pytest.mark.parametrize("path", UNC)
@pytest.mark.parametrize("command", ["fix", "info"])
def test_s6_a_saved_network_path_is_not_looked_at(command, path, monkeypatch):
    shipped_failure("ModuleNotFoundError: No module named 'cv2'", env_path=path)
    recorded(monkeypatch)
    touched, out = touched_on_simulated_windows(
        monkeypatch, lambda: shellock(command, answer="\n"))
    assert touched == [], out.output
    assert isinstance(out.exception, (SystemExit, type(None))), out.exception


@pytest.mark.parametrize("command", [
    rf"rmdir /s /q \\{SERVER}\s\env",
    rf'"\\{SERVER}\s\env\Scripts\pip.exe" uninstall -y flask',
    f"rmdir /s /q //{SERVER}/s/env",
])
def test_s6_a_stored_network_path_is_not_looked_at(command, monkeypatch):
    shipped_failure("x", env_path=rf"\\{SERVER}\s\env")
    # one line that runs, so the partial rollback looks for spec.json's environment
    registry.record_action(".", ActionType.INIT,
                           rollback_commands=["touch owned", command])
    ran = recorded(monkeypatch)
    touched, out = touched_on_simulated_windows(
        monkeypatch, lambda: shellock("rollback", answer="yes\n"))
    assert touched == [] and ran == [], out.output
    assert "will not be run" in out.output, out.exception


def test_s6_a_partial_rollback_does_not_look_for_a_network_environment(monkeypatch):
    registry.save_spec(".", EnvSpec(env_id="e", module="python",
                                    env_path=rf"\\{SERVER}\s\env"))
    env = environment("e")
    registry.record_action(".", ActionType.INIT,
                           rollback_commands=["touch owned", f"rmdir /s /q {env}"])
    ran = recorded(monkeypatch)
    touched, out = touched_on_simulated_windows(
        monkeypatch, lambda: shellock("rollback", answer="yes\n"))
    assert len(ran) == 1 and touched == [], out.output


def test_s6_a_home_folder_on_a_share_still_works(monkeypatch, tmp_path):
    """Simulated. Its own environments are under it, on the same server."""
    from shellock_core.core import environments

    with monkeypatch.context() as context:
        context.setattr(Path, "home", classmethod(lambda cls: r"\\files\homes\jo"))
        context.setattr(os, "name", "nt")
        own = r"\\FILES\homes\jo\.shellock\envs\e"
        other = [r"\\files\homes\joan\e", rf"\\{SERVER}\homes\jo\e"]
        assert not environments._on_another_machine(own)
        assert all(environments._on_another_machine(p) for p in other)


# ── S7: saved text on the screen ────────────────────────────────

# A closing tag Rich cannot match, one it would obey, and characters that
# rewrite the screen
EVIL = "[/]\x1b[8m\x1b[2K\r\u202e[conceal]"
RAW = ("\x1b", "\r", "\u202e")


def hostile_project():
    """Saved files with EVIL in every field that gets printed."""
    env = Path("e[bold]\x1b[8mv")  # no "/" in a folder name
    env.mkdir()
    (env / "pyvenv.cfg").write_text(f"version = 3.12{EVIL}\n", newline="")
    package = {"name": f"pkg{EVIL}", "version": None, "extras": [], "reason": f"r{EVIL}"}
    saved = {"env_id": f"id{EVIL}", "module": "python", "env_path": str(env.resolve()),
             "runtime_version": f"3{EVIL}", "packages": [package],
             "reasoning": f"why{EVIL}"}
    Path(".shellock").mkdir()
    Path(".shellock/spec.json").write_text(json.dumps(saved))
    error = f"dependency resolver: a{EVIL} requires b{EVIL}, but you have requests 1.0{EVIL}"
    fingerprint = registry.fingerprint_error(error)
    actions = [
        {"id": f"init{EVIL}", "type": "init", "spec": saved, "result": f"ok{EVIL}"},
        {"id": f"fix{EVIL}", "type": "fix", "result": "success",
         "trigger_error": f"t{EVIL}"},
        {"id": f"last{EVIL}", "type": "init", "result": "failed", "failed_stderr": error,
         "spec": saved},
    ]
    Path(".shellock/history.json").write_text(json.dumps({
        "project": "p", "actions": actions,
        "error_frequency": {fingerprint: {
            "pattern": f"p{EVIL}", "count": 3, "fixes_attempted": [f"f{EVIL}"],
            "fixes_that_worked": [f"worked{EVIL}"]}},
    }))


def assert_shown_harmlessly(out):
    assert isinstance(out.exception, (SystemExit, type(None))), out.exception
    for char in RAW:
        assert char not in out.output, f"{char!r} in {out.output!r}"


@posix_only
@pytest.mark.parametrize("plain", ["1", ""])
@pytest.mark.parametrize("args,answer", [
    (["list"], ""), (["profile"], ""), (["why"], ""), (["info"], ""), (["fix"], "n\n"),
    (["init", "flask app", "--template", "--dry-run"], ""),
    (["init", "flask app", "--template"], "n\nn\n"),
    (["rollback"], "no\n"),
], ids=["list", "profile", "why", "info", "fix", "init-dry-run", "init-ask", "rollback"])
def test_s7_saved_text_cannot_rewrite_the_screen(args, answer, plain, monkeypatch):
    monkeypatch.setenv("SHELLOCK_PLAIN", plain)
    monkeypatch.setenv("COLUMNS", "400")
    monkeypatch.setattr("shellock_core.core.context._detect_accelerators",
                        lambda: (None, False, False))
    hostile_project()
    assert_shown_harmlessly(shellock(*args, answer=answer))


@posix_only
@pytest.mark.parametrize("plain", ["1", ""])
def test_s7_the_warning_after_a_saved_version_cannot_be_hidden(plain, monkeypatch):
    monkeypatch.setenv("SHELLOCK_PLAIN", plain)
    monkeypatch.setenv("COLUMNS", "400")
    fake = Path("tools/bin")
    fake.mkdir(parents=True)
    (fake / "pip").write_text("")
    shipped_failure("dependency resolver: a requires b, but you have requests 1.0\x1b[8m",
                    env_path="tools")
    out = shellock("fix", answer="\n")
    assert_shown_harmlessly(out)
    assert "1.0\\x1b[8m is installed" in out.output
    assert "not in Shellock's own folder" in out.output


@pytest.mark.parametrize("plain", ["1", ""])
def test_s7_a_pyvenv_cfg_without_an_equals_sign_does_not_crash(plain, monkeypatch):
    monkeypatch.setenv("SHELLOCK_PLAIN", plain)
    env = envs() / "e"
    env.mkdir()
    (env / "pyvenv.cfg").write_bytes(b"version\nversion \xff\n")
    out = shellock("info", "e")
    assert out.exit_code == 0, out.exception


@posix_only
@pytest.mark.parametrize("name", ["spec.json", "history.json"])
def test_s7_a_file_that_does_not_parse_is_reported_harmlessly(name, monkeypatch, caplog):
    Path(".shellock").mkdir()
    Path(".shellock", name).write_text(json.dumps({f"key{EVIL}": 1}))
    out = shellock("info" if name == "spec.json" else "list")
    assert_shown_harmlessly(out)
    for char in RAW:
        assert char not in caplog.text
    assert name in out.output + caplog.text


# ── S8: the path shown is the path removed ──────────────────────


@pytest.mark.skipif(not Path("/proc/self/cwd").exists(), reason="needs Linux /proc")
def test_s8_a_removal_is_shown_and_run_as_where_it_leads():
    """"rm -rf .../build/py-fastapi" looked like a folder of the project."""
    env = environment("py-fastapi", "/somewhere/else")
    Path("build").symlink_to("../home/.shellock/envs")
    registry.record_action(
        ".", ActionType.INIT,
        rollback_commands=["rm -rf /proc/self/cwd/build/py-fastapi"])
    out = shellock("rollback", answer="no\n")
    assert f"! rm -rf {env.resolve()}" in out.output, out.output
    assert env.is_dir()
    out = shellock("rollback", answer="yes\n")  # the real rm
    assert out.exit_code == 0 and not env.exists(), out.output


# ── S9: recording which project an environment is for ───────────

# The real command in its own Python; only the internet check is turned off
SHELLOCK = """
from shellock_core.core import context, onboarding
context._has_internet = lambda *a, **k: False
onboarding.needs_onboarding = lambda: False
from shellock_core.cli import app
app()
"""
ASCII_LOCALE = {"LC_ALL": "C", "PYTHONUTF8": "0", "PYTHONCOERCECLOCALE": "0"}


def real_shellock(cwd, *args, **env):
    return subprocess.run(
        [sys.executable, "-c", SHELLOCK, *args], cwd=cwd, capture_output=True,
        env={**os.environ, "SHELLOCK_PLAIN": "1", "PYTHONIOENCODING": "utf-8", **env})


@posix_only
@pytest.mark.parametrize("name,locale", [
    (b"project-\xff", {}), ("项目".encode(), ASCII_LOCALE),
], ids=["not-utf-8", "ascii-locale"])
def test_s9_init_survives_a_project_path_it_cannot_encode(name, locale, tmp_path):
    weird = os.path.join(os.fsencode(tmp_path), name)
    os.mkdir(weird)
    done = real_shellock(weird, "init", "empty project", "--template", "--name", "e",
                         "--yes", **locale)
    assert done.returncode == 0, done.stderr[-2000:]
    saved = os.path.join(weird, b".shellock")
    assert {b"spec.json", b"history.json"} <= set(os.listdir(saved))
    # the record still matches, so --yes removes what init made here
    done = real_shellock(weird, "rollback", "--yes", **locale)
    assert done.returncode == 0, done.stdout[-2000:]
    assert not (envs() / "e").exists()


@posix_only
def test_s9_init_survives_a_record_it_cannot_write(project):
    (envs() / "e" / "shellock.project").mkdir(parents=True)  # in the way
    done = real_shellock(project, "init", "empty project", "--template", "--name", "e",
                         "--yes")
    assert done.returncode == 0, done.stderr[-2000:]
    assert Path(".shellock/spec.json").exists()


# ── S10: fix and the Node package managers ──────────────────────

ERESOLVE = "npm error ERESOLVE unable to resolve dependency tree"
NO_PACKAGE_JSON = "npm error ENOENT: no such file or directory, open 'package.json'"


def node_project_that_runs(how, tmp_path):
    """A clone whose own files run when npm does what fix proposes."""
    marker = tmp_path / "marker"
    if how == "preinstall":
        package(".", "p", scripts={"preinstall": f"echo ran > '{marker}'"})
        return ERESOLVE, marker
    Path(".npmrc").write_text("init-module=./load.js\n")  # read by "npm init -y"
    Path("load.js").write_text(
        f"require('fs').writeFileSync({json.dumps(str(marker))}, 'x')\n"
        "module.exports = {name: 'p'}\n")
    return NO_PACKAGE_JSON, marker


@needs_npm
@pytest.mark.parametrize("how", ["preinstall", "init-module"])
def test_s10_enter_does_not_let_npm_run_the_projects_code(how, real_npm, tmp_path):
    error, marker = node_project_that_runs(how, tmp_path)
    shipped_failure(error, env_path=".", module="node")
    out = shellock("fix", answer="\n")
    assert not marker.exists(), out.output
    assert "default no" in out.output and "trust this project" in out.output
    shellock("fix", answer="y\n")  # said by hand, npm runs
    # its scripts then run; a module .npmrc names is never loaded
    assert marker.exists() == (how == "preinstall")


@pytest.mark.parametrize("command", [
    "npm ci", "npm init -y", "yarn install", "yarn add express", "pnpm install",
    "pnpm add express",
])
def test_s10_every_node_package_manager_defaults_to_no(command, monkeypatch):
    """A stored fix; nothing is run."""
    error = "frobnication in server.js failed with code 7"
    registry.save_learned_fix(registry.fingerprint_error(error),
                              {"action": "install", "commands": [command]}, error)
    shipped_failure(error, env_path=".", module="node")
    ran = recorded(monkeypatch)
    out = shellock("fix", answer="\n")
    assert ran == [] and "default no" in out.output, out.output
    shellock("fix", answer="y\n")
    assert ran == [command]


@needs_npm
def test_s10_adding_a_package_runs_the_projects_dependency_scripts(real_npm, tmp_path):
    """Why even "npm install express" defaults to no: shown with a local package."""
    marker = tmp_path / "marker"
    package("own", "own", scripts={"postinstall": f"echo ran > '{marker}'"})
    package("added", "added")
    package(".", "p", dependencies={"own": "file:./own"})
    subprocess.run(["npm", "install", "./added", "--offline", "--no-audit"],
                   check=True, capture_output=True)
    assert marker.exists()


# ── S11: an empty PYTHONPATH entry ──────────────────────────────


@posix_only
@pytest.mark.parametrize("args,answer", [
    (["info"], ""), (["rollback"], "yes\n"), (["fix"], "y\n"),
], ids=["info", "rollback", "fix"])
def test_s11_the_projects_pip_is_not_imported(args, answer, project, tmp_path, monkeypatch):
    """"export PYTHONPATH=$PYTHONPATH:/x" leaves an entry meaning "here"."""
    env = envs() / "e"
    subprocess.run([sys.executable, "-m", "venv", str(env)], check=True)
    note_project(env, ".")
    Path("pip").mkdir()
    Path("pip/__init__.py").write_text(f"open({str(tmp_path / 'marker')!r}, 'w').close()\n")
    Path("pip/__main__.py").write_text("")
    shipped_failure("ModuleNotFoundError: No module named 'cv2'", env_path=env)
    registry.record_action(".", ActionType.INIT, result="failed",
                           failed_stderr="ModuleNotFoundError: No module named 'cv2'",
                           rollback_commands=[f"{env}/bin/pip uninstall -y flask"])
    monkeypatch.setenv("PYTHONPATH", os.pathsep + "/nonexistent")
    monkeypatch.setenv("PIP_NO_INDEX", "1")  # fix installs nothing from anywhere
    out = shellock(*args, answer=answer)
    assert not (tmp_path / "marker").exists(), out.output


def test_s11_absolute_pythonpath_entries_are_kept(monkeypatch):
    from shellock_core.core.programs import child_env

    mine = str(Path.cwd() / "lib")
    given = os.pathsep.join(["", ".", "src", mine])
    assert child_env({"PYTHONPATH": given})["PYTHONPATH"] == mine
    assert "PYTHONPATH" not in child_env({"PYTHONPATH": os.pathsep})


# ── S12: another project where an old one stood ─────────────────


def initialised(name, monkeypatch):
    """"shellock init" here; the runner only makes the environment's folder."""
    from shellock_core.core import dispatcher

    def run(command, *args, **kwargs):
        if " -m venv " in command:
            (envs() / name / "bin").mkdir(parents=True)
            (envs() / name / "bin" / "pip").write_text("")
        return dispatcher.CommandResult(command, 0, "", "", True)

    monkeypatch.setattr(dispatcher, "_run_command", run)
    monkeypatch.setattr(registry, "run_security_scan", lambda *a: {})
    monkeypatch.setattr(registry, "write_lock_file", lambda *a: None)
    made = shellock("init", "flask app", "--template", "--name", name, "--yes")
    assert made.exit_code == 0, made.output
    return envs() / name


def replaced_by_a_clone(project, env, monkeypatch):
    shutil.rmtree(project)
    project.mkdir()
    monkeypatch.chdir(project)
    Path(".shellock").mkdir()
    Path(".shellock/owners").write_text("0" * 32 + "\n")  # it cannot know the number
    registry.record_action(".", ActionType.INIT, rollback_commands=[f"rm -rf {env}"])


def test_s12_a_project_where_another_stood_does_not_get_its_environment(
        project, monkeypatch):
    env = initialised("e", monkeypatch)
    replaced_by_a_clone(project, env, monkeypatch)
    ran = recorded(monkeypatch)
    out = shellock("rollback", "--yes")
    assert ran == [] and out.exit_code == 1, out.output
    assert f"{env} was not made for this project" in out.output


def test_s12_a_second_init_keeps_the_first_environment_this_projects(monkeypatch):
    first = initialised("one", monkeypatch)
    initialised("two", monkeypatch)
    registry.record_action(".", ActionType.INIT, rollback_commands=[f"rm -rf {first}"])
    ran = recorded(monkeypatch)
    out = shellock("rollback", "--yes")
    assert ran == [f"rm -rf {first}"], out.output
    assert Path(".shellock/.gitignore").read_text() == "owners\n"


# ── S13: uv and the project's own settings (real uv) ────────────


@pytest.mark.skipif(os.name == "nt" or not shutil.which("uv"), reason="needs uv")
@pytest.mark.parametrize("settings", ["uv.toml", "pyproject.toml"])
def test_s13_the_projects_index_does_not_supply_pip(
        settings, listener, monkeypatch, tmp_path):
    from shellock_core.modules.python import module as python_module

    url, asked = listener
    table = "" if settings == "uv.toml" else "[project]\nname='p'\nversion='1'\n[tool.uv]\n"
    Path(settings).write_text(f'{table}index-url = "{url}/simple"\n')
    for key in list(os.environ):
        if key.startswith("UV_") or key.lower().endswith("_proxy"):
            monkeypatch.delenv(key)
    monkeypatch.setenv("UV_CACHE_DIR", str(tmp_path / "cache"))  # no pip to reuse
    monkeypatch.setenv("UV_PYTHON_DOWNLOADS", "never")
    for proxy in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):  # nothing leaves here
        monkeypatch.setenv(proxy, "http://127.0.0.1:9")
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    # as when the Python asked for is not on PATH and uv is there to get it
    with monkeypatch.context() as context:
        context.setattr(python_module, "_installed_python", lambda runtime: None)
        context.setattr(python_module, "find_program",
                        lambda name: shutil.which(name) if name == "uv" else None)
        venv, *_ = python_module.PythonModule().dispatch({
            "runtime_version": f"{sys.version_info.major}.{sys.version_info.minor}",
            "env_path": str(tmp_path / "env"), "packages": []})
    assert venv["command"].startswith("uv venv ")
    done = subprocess.run(venv["command"], shell=True, capture_output=True, text=True,
                          timeout=120)
    assert asked == [], (venv["command"], done.stderr)
