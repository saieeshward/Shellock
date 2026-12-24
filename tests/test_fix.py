"""The fix command, end to end, with no AI and no network."""

from pathlib import Path

import pytest
from typer.testing import CliRunner

from shellock_core.cli import _env_commands, _module_for_error, app
from shellock_core.core import dispatcher, registry
from shellock_core.core.schemas import EnvSpec, LLMTier, PackageSpec


@pytest.fixture(autouse=True)
def _isolated(monkeypatch, tmp_path):
    home = tmp_path / "home"
    monkeypatch.setattr(registry, "SHELLOCK_HOME", home)
    monkeypatch.setattr(registry, "PROFILE_PATH", home / "profile.json")
    monkeypatch.setattr(registry, "CONFIG_PATH", home / "config.json")
    monkeypatch.setattr(registry, "LEARNED_FIXES_PATH", home / "learned.json")
    monkeypatch.setattr("shellock_core.core.context._detect_llm_tier", lambda: LLMTier.TEMPLATE)
    monkeypatch.setenv("SHELLOCK_PLAIN", "1")
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.chdir(project)

    def never_run(command, *args, **kwargs):
        raise AssertionError(f"ran: {command}")

    monkeypatch.setattr(dispatcher, "_run_command", never_run)


def fix(error, answer=""):
    return CliRunner().invoke(app, ["fix", error], input=answer)


def test_diagnoses_outside_an_environment_and_runs_nothing(tmp_path):
    out = fix("ModuleNotFoundError: No module named 'cv2'")
    assert out.exit_code == 0, out.output
    assert "pip install opencv-python" in out.output
    assert "Apply fix?" not in out.output
    assert not (tmp_path / "project" / ".shellock").exists()


def test_picks_node_from_the_error():
    out = fix("Error: Cannot find module 'express'")
    assert "npm install express" in out.output


def test_refusal_explains_and_does_not_ask():
    out = fix("ModuleNotFoundError: No module named 'utils'")
    assert out.exit_code == 0, out.output
    assert "your own files" in out.output
    assert "pip install utils" not in out.output
    assert "Apply fix?" not in out.output


def test_pattern_text_is_shown():
    # Nothing but errors.json knows this one
    out = fix("fatal error: Python.h: No such file or directory")
    assert "Python headers (Python.h) are missing" in out.output, out.output


def test_inside_an_environment_uses_its_pip(monkeypatch, tmp_path):
    env = tmp_path / "env"
    (env / "bin").mkdir(parents=True)
    (env / "bin" / "pip").write_text("")
    registry.save_spec(".", EnvSpec(env_id="e", module="python", env_path=str(env)))
    ran = []
    monkeypatch.setattr(dispatcher, "_run_command", lambda c, *a: ran.append(c) or
                        dispatcher.CommandResult(c, 0, "", "", True))
    monkeypatch.setattr("shellock_core.core.onboarding.needs_onboarding", lambda: False)
    out = fix("ModuleNotFoundError: No module named 'cv2'", "y\n")
    assert out.exit_code == 0, out.output
    assert ran == [f"{env}/bin/pip install opencv-python"]


def environment(monkeypatch, tmp_path, module="python"):
    """A saved environment with a pip; returns (its path, the commands that ran)."""
    env = tmp_path / "env"
    (env / "bin").mkdir(parents=True)
    (env / "bin" / "pip").write_text("")
    registry.save_spec(".", EnvSpec(env_id="e", module=module, env_path=str(env)))
    monkeypatch.setattr("shellock_core.core.onboarding.needs_onboarding", lambda: False)
    ran = []
    monkeypatch.setattr(dispatcher, "_run_command", lambda c, *a: ran.append(c) or
                        dispatcher.CommandResult(c, 0, "", "", True))
    return env, ran


UNKNOWN = "frobnication in build.py failed with code 7"  # nothing built in knows it


def suggested_by(source, monkeypatch, command):
    """Make the AI, or an earlier stored fix, answer UNKNOWN with *command*."""
    answer = {"action": "install", "commands": [command]}
    if source == "stored":
        registry.save_learned_fix(registry.fingerprint_error(UNKNOWN), answer, UNKNOWN)
    else:
        monkeypatch.setattr("shellock_core.core.llm.LLMClient.is_available", lambda self: True)
        monkeypatch.setattr("shellock_core.core.llm.LLMClient.diagnose_error",
                            lambda self, **kwargs: {"diagnosed": True, "fix": answer})


@pytest.mark.parametrize("source", ["ai", "stored"])
def test_pip3_from_someone_else_uses_the_environments_pip(source, monkeypatch, tmp_path):
    env, ran = environment(monkeypatch, tmp_path)
    suggested_by(source, monkeypatch, "pip3 install flask")
    out = fix(UNKNOWN, "y\n")
    assert out.exit_code == 0, out.output
    assert ran == [f"{env}/bin/pip install flask"]


@pytest.mark.parametrize("source", ["ai", "stored"])
def test_pip3_is_not_run_without_a_python_environment(source, monkeypatch, tmp_path):
    _, ran = environment(monkeypatch, tmp_path, module="node")
    suggested_by(source, monkeypatch, "pip3 install flask")
    out = fix(UNKNOWN, "y\n")
    assert "Apply fix?" not in out.output
    assert ran == []


@pytest.mark.parametrize("command", [
    "pip3 install flask", "pip3.11 install flask", "pip.exe install flask",
    "/usr/bin/pip install flask", "python3 -m pip install flask",
    "python3.11 -m pip install flask",
])
def test_no_other_form_of_pip_is_runnable(command, tmp_path):
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin" / "pip").write_text("")  # so only the form can refuse it
    spec = EnvSpec(env_id="e", module="python", env_path=str(tmp_path))
    assert _env_commands([command], spec, "python") is None


def test_dry_run_asks_nothing(monkeypatch):
    monkeypatch.setattr("shellock_core.core.onboarding.needs_onboarding", lambda: False)
    out = CliRunner().invoke(app, ["init", "telegram bot", "--dry-run", "--template"])
    assert out.exit_code == 0, out.output
    assert "python-telegram-bot" in out.output
    assert "Edit name?" not in out.output


def test_init_stops_when_node_is_missing(monkeypatch):
    monkeypatch.setattr("shellock_core.core.onboarding.needs_onboarding", lambda: False)
    monkeypatch.setattr("shutil.which", lambda name: None)
    out = CliRunner().invoke(app, ["init", "express api", "--template", "--yes"])
    assert out.exit_code == 1, out.output
    assert isinstance(out.exception, SystemExit), out.exception  # not a crash
    assert "Node.js is not installed" in out.output
    assert "Nothing was run" in out.output


def a_real_package(monkeypatch):
    """PyPI knows every name asked about, as an old and well-published package."""
    record = {"info": {"home_page": "https://x.example"},
              "releases": {f"1.{i}": [{"upload_time_iso_8601": "2015-01-01T00:00:00Z"}]
                           for i in range(9)}}
    monkeypatch.setattr("shellock_core.modules.python.packages.fetch_pypi", lambda name: record)


@pytest.mark.parametrize("source", ["ai", "stored"])
def test_enter_means_no_for_an_unverified_package(source, monkeypatch, tmp_path):
    env, ran = environment(monkeypatch, tmp_path)
    a_real_package(monkeypatch)
    suggested_by(source, monkeypatch, "pip install zorgle")
    out = fix(UNKNOWN, "\n")
    assert "pip install zorgle" in out.output
    assert "not on Shellock's list" in out.output
    assert "default no" in out.output
    assert ran == []
    out = fix(UNKNOWN, "y\n")
    assert ran == [f"{env}/bin/pip install zorgle"], out.output


def test_enter_means_no_for_an_unlisted_npm_name(monkeypatch, tmp_path):
    _, ran = environment(monkeypatch, tmp_path, module="node")
    out = fix("Error: Cannot find module 'zorgle'", "\n")
    assert "npm install zorgle" in out.output
    assert "not on Shellock's list" in out.output
    assert "default no" in out.output
    assert ran == []


def test_enter_means_no_even_for_a_listed_npm_name(monkeypatch, tmp_path):
    """npm install runs scripts of the project's packages, whatever is added."""
    _, ran = environment(monkeypatch, tmp_path, module="node")
    out = fix("Error: Cannot find module 'express'", "\n")
    assert ran == [] and "default no" in out.output, out.output
    assert "not on Shellock's list" not in out.output
    out = fix("Error: Cannot find module 'express'", "y\n")
    assert ran == ["npm install express"], out.output


def test_init_from_the_ai_defaults_to_no_for_an_unverified_package(monkeypatch):
    a_real_package(monkeypatch)
    ai_writes(monkeypatch, packages=[{"name": "flask"}, {"name": "zorgle"}])
    out = CliRunner().invoke(app, ["init", "web thing", "--name", "e"], input="\n")
    assert "not on Shellock's list" in out.output
    assert "[yes/no/edit/explain, default no]" in out.output
    assert "Cancelled." in out.output  # and never_run did not fire
    assert out.exit_code == 0, out.output


def test_init_yes_does_not_install_an_unverified_package(monkeypatch):
    a_real_package(monkeypatch)
    ai_writes(monkeypatch, packages=[{"name": "zorgle"}])
    out = CliRunner().invoke(app, ["init", "web thing", "--name", "e", "--yes"])
    assert out.exit_code == 1, out.output
    assert "Nothing was run" in out.output
    assert isinstance(out.exception, SystemExit)


@pytest.mark.parametrize("source", ["ai", "stored"])
def test_a_fix_with_extras_runs_as_one_argument(source, monkeypatch, tmp_path):
    env, ran = environment(monkeypatch, tmp_path)
    suggested_by(source, monkeypatch, "pip install uvicorn[standard]")
    out = fix(UNKNOWN, "y\n")
    assert ran == [f"{env}/bin/pip install 'uvicorn[standard]'"], out.output


def test_a_fix_in_a_folder_with_a_space_can_be_run_and_rolled_back(monkeypatch, tmp_path):
    env, ran = environment(monkeypatch, tmp_path / "my envs")
    out = fix("ModuleNotFoundError: No module named 'cv2'", "y\n")
    assert ran == [f"'{env}/bin/pip' install opencv-python"], out.output
    [action] = registry.get_recent_actions(".", n=1)
    assert action["rollback_commands"] == [f"'{env}/bin/pip' uninstall -y opencv-python"]


def planned_commands(output):
    """The commands in a plain-mode plan preview."""
    return [line.split("] ", 1)[1] for line in output.splitlines()
            if line.startswith(("    [SAFE]", "    [CAUTION]"))]


def test_init_screens_ai_written_node_packages(monkeypatch):
    ai_writes(monkeypatch, packages=[
        {"name": "fs"}, {"name": "utils"}, {"name": "attacker/repo"},
        {"name": "got", "version": "1; touch pwned"},
        {"name": "express", "version": ">=4"},
    ])
    out = CliRunner().invoke(app, ["init", "api", "--module", "node", "--name", "e", "--dry-run"])
    assert out.exit_code == 0, out.output
    assert planned_commands(out.output) == ["npm init -y", "npm install 'express@>=4'"]
    for left_out in ("fs", "utils", "attacker/repo", "got"):
        assert f"Left out '{left_out}" in out.output


def ai_writes(monkeypatch, **spec):
    """Make the AI answer init with *spec*."""
    monkeypatch.setattr("shellock_core.core.onboarding.needs_onboarding", lambda: False)
    monkeypatch.setattr("shellock_core.core.llm.LLMClient.is_available", lambda self: True)
    monkeypatch.setattr(
        "shellock_core.core.llm.LLMClient.generate_spec",
        lambda self, **kwargs: {"env_id": "e", "module": kwargs["module_name"], **spec},
    )


def test_init_takes_no_commands_paths_or_variables_from_the_ai(monkeypatch):
    ai_writes(monkeypatch, packages=[{"name": "flask"}],
              post_hooks=["pip install zorgle", "pip list; touch pwned"],
              env_vars={"PIP_INDEX_URL": "https://e.example/simple"},
              env_path="$(touch pwned) x")
    out = CliRunner().invoke(app, ["init", "web thing", "--dry-run"])
    assert out.exit_code == 0, out.output
    commands = planned_commands(out.output)
    assert len(commands) == 2, commands
    assert commands[0].startswith("python3 -I -m venv ") and ".shellock/envs/e" in commands[0]
    assert commands[1].endswith("/bin/pip install flask")
    assert "touch" not in out.output and "zorgle" not in out.output
    assert "e.example" not in out.output
    assert "post-install hooks, environment variables, environment path" in out.output


@pytest.mark.parametrize("error,module", [
    ("ImportError: cannot import name 'Node' from 'anytree'", "python"),
    ("Traceback (most recent call last):\n  File 'a.py'\nWebDriverException: unknown error: "
     "net::ERR_CONNECTION_REFUSED", "python"),
    ("ImportError: Node.js is needed by this extension: ERR_NO_NODE", "python"),
    ("AttributeError: Node object has no attribute 'children'", "python"),
    ("gyp ERR! stack Traceback (most recent call last):\nnpm ERR! gyp failed", "node"),
    ("Error [ERR_REQUIRE_ESM]: require() of ES Module not supported", "node"),
    ("This version of Node.js requires a newer npm", "node"),
    ("Error: Cannot find module 'Node'", "node"),
])
def test_the_module_is_picked_from_the_error(error, module, tmp_path):
    assert _module_for_error(error, str(tmp_path), None) == module


def test_a_python_error_naming_node_is_diagnosed_as_python():
    out = fix("ImportError: cannot import name 'Node' from 'anytree'")
    assert "'anytree' is installed but has no 'Node'" in out.output, out.output


@pytest.mark.parametrize("plain", [True, False])
def test_the_fix_screen_shows_the_command_that_will_run(plain, monkeypatch, tmp_path):
    env, ran = environment(monkeypatch, tmp_path / "a-fairly-long-folder-name" / "another-one")
    if not plain:
        monkeypatch.delenv("SHELLOCK_PLAIN")
        monkeypatch.setenv("COLUMNS", "40")  # narrow: a command must not be broken up
    out = fix("ModuleNotFoundError: No module named 'cv2'", "n\n")
    assert f"→ {env}/bin/pip install opencv-python" in out.output, out.output
    assert ran == []


def test_the_stored_fix_keeps_the_plain_command(monkeypatch, tmp_path):
    env, ran = environment(monkeypatch, tmp_path)
    error = "ModuleNotFoundError: No module named 'cv2'"
    out = fix(error, "y\n")
    assert ran == [f"{env}/bin/pip install opencv-python"], out.output
    stored = registry.lookup_learned_fix(registry.fingerprint_error(error))
    assert stored["commands"] == ["pip install opencv-python"]


@pytest.mark.parametrize("env_id", [".", "..", "-.-", "./", ". .", "..."])
@pytest.mark.parametrize("source", ["ai", "--name"])
def test_an_environment_name_cannot_be_the_environments_folder(env_id, source, monkeypatch):
    envs = Path.home() / ".shellock" / "envs"
    ai_writes(monkeypatch, packages=[{"name": "flask"}])
    args = ["init", "web thing", "--dry-run"]
    if source == "ai":
        monkeypatch.setattr(
            "shellock_core.core.llm.LLMClient.generate_spec",
            lambda self, **kwargs: {"env_id": env_id, "module": "python",
                                    "packages": [{"name": "flask"}]})
    else:
        args += ["--name", env_id]
    out = CliRunner().invoke(app, args)
    assert out.exit_code == 0, out.output
    venv = planned_commands(out.output)[0].split(" -m venv ")[1]
    assert Path(venv).parent == envs and Path(venv).name not in ("", ".", ".."), venv


@pytest.mark.parametrize("typed", [".", ".."])
def test_a_name_typed_in_edit_cannot_be_the_environments_folder(typed, monkeypatch):
    from shellock_core.core import ui

    assert ui._sanitize_name(typed) == "shellock-env"


@pytest.mark.parametrize("reply", [".", "..", "./..", "-", ".hidden", "a."])
def test_the_ai_name_generator_cannot_return_a_dot_name(reply, monkeypatch):
    from shellock_core.core.llm import LLMClient
    from shellock_core.core.schemas import ShelllockConfig

    monkeypatch.setattr(LLMClient, "_call_llm", lambda self, prompt: reply)
    llm = LLMClient(ShelllockConfig(), LLMTier.LOCAL)
    assert llm.generate_env_name("x", []) is None


def test_an_npm_name_in_another_case_is_unverified(monkeypatch, tmp_path):
    _, ran = environment(monkeypatch, tmp_path, module="node")
    out = fix("Error: Cannot find module 'React'", "\n")
    assert "npm install React" in out.output
    assert "not on Shellock's list" in out.output, out.output
    assert ran == []


def plan(monkeypatch, packages, *options, answers=""):
    ai_writes(monkeypatch, packages=packages)
    return CliRunner().invoke(app, ["init", "web thing", "--name", "e", *options], input=answers)


def test_spaces_in_a_version_range_do_not_lose_the_package(monkeypatch):
    out = plan(monkeypatch, [{"name": "flask", "version": ">= 2.0, < 4"},
                             {"name": "requests >= 2, < 3"}], "--dry-run")
    assert planned_commands(out.output)[1].endswith(
        "/bin/pip install 'flask>=2.0,<4' 'requests>=2,<3'"), out.output
    assert "Left out" not in out.output


LOSES_ONE = [{"name": "flask"}, {"name": "sys"}]


def test_a_plan_that_lost_a_package_defaults_to_no(monkeypatch):
    out = plan(monkeypatch, LOSES_ONE, answers="\n")
    assert "Left out 'sys'" in out.output
    assert "default no" in out.output
    assert "Cancelled." in out.output  # and never_run did not fire


def test_yes_does_not_build_a_plan_that_lost_a_package(monkeypatch):
    out = plan(monkeypatch, LOSES_ONE, "--yes")
    assert out.exit_code == 1 and isinstance(out.exception, SystemExit), out.output
    assert "Nothing was run" in out.output


def test_what_was_left_out_is_still_said_after_edit(monkeypatch):
    # edit, keep name, runtime and packages, then press Enter at the new plan
    out = plan(monkeypatch, LOSES_ONE, answers="edit\n\n\n\n\n")
    after = out.output.split("Edit environment")[1]
    assert "Left out 'sys'" in after, out.output
    assert "default no" in after and "Cancelled." in after


DIRTY = "3.11\nRUN some-command\n#"


@pytest.mark.parametrize("args,written", [
    (["dockerfile"], "Dockerfile"),
    (["ci", "--provider", "github"], ".github/workflows/ci.yml"),
    (["ci", "--provider", "gitlab"], ".gitlab-ci.yml"),
])
def test_generated_files_take_a_plain_version_and_quoted_packages(args, written):
    registry.save_spec(".", EnvSpec(
        env_id="e", module="python", runtime_version=DIRTY,
        packages=[PackageSpec(name="flask", version=">=2.0"),
                  PackageSpec(name="uvicorn", extras=["standard"])]))
    out = CliRunner().invoke(app, ["generate", *args])
    assert out.exit_code == 0, out.output
    text = Path(written).read_text()
    assert "some-command" not in text
    assert "3.11" in text
    assert "pip install" in text and "'flask>=2.0' 'uvicorn[standard]'" in text


def test_an_ai_runtime_that_is_not_a_version_is_not_kept(monkeypatch):
    ai_writes(monkeypatch, packages=[{"name": "flask"}], runtime_version=DIRTY)
    out = CliRunner().invoke(app, ["init", "web thing", "--name", "e", "--dry-run"])
    assert out.exit_code == 0, out.output
    assert "some-command" not in out.output, out.output


@pytest.mark.parametrize("package,retyped", [
    ({"name": "zorgle", "version": "1.0"}, ""),  # packages left as they are
    ({"name": "zorgle==1.0"}, ""),
    ({"name": "zorgle==1.0"}, "zorgle==1.0"),
    ({"name": "zorgle[fast]"}, "zorgle[fast]"),
    ({"name": "zorgle>=1"}, "Zorgle"),
])
def test_an_unverified_package_stays_unverified_after_edit(package, retyped, monkeypatch):
    a_real_package(monkeypatch)
    out = plan(monkeypatch, [package], answers=f"edit\n\n\n{retyped}\n\n")
    after = out.output.split("Edit environment")[1]
    assert "Unverified:" in after and "default no" in after, out.output
    assert "Cancelled." in after  # and never_run did not fire
