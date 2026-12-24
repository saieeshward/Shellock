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
    import shutil
    import subprocess
    import sys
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

    Path("node_modules").mkdir(exist_ok=True)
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
    import shutil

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
    if made_for:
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
