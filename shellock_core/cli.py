"""Shellock CLI — the main entry point.

Commands:
    shellock init "description"   — create a new environment
    shellock fix                  — diagnose and fix errors
    shellock list                 — show project history
    shellock rollback [action_id] — undo an action
    shellock modules              — list available modules
    shellock config               — manage configuration
"""

from __future__ import annotations

import errno
import os
import re
import shlex
from pathlib import Path
from typing import Optional

import typer

from shellock_core import __version__

app = typer.Typer(
    name="shellock",
    help="Adaptive Terminal Environment Orchestrator",
    no_args_is_help=False,
    add_completion=False,
    invoke_without_command=True,
)


@app.callback(invoke_without_command=True)
def _default(ctx: typer.Context) -> None:
    if ctx.invoked_subcommand is None:
        typer.echo("Run 'shellock --help' to see available commands.")
        raise typer.Exit()


def _check_onboarding() -> None:
    """Run onboarding if this is the first invocation."""
    from shellock_core.core.onboarding import needs_onboarding, run_onboarding

    if needs_onboarding():
        run_onboarding()


def _sanitize_env_id(raw: str) -> str:
    """Sanitize an env ID: lowercase, replace spaces/special chars with hyphens, strip edges."""
    import re
    sanitized = raw.strip().lower()
    sanitized = re.sub(r"[^a-z0-9._-]", "-", sanitized)  # replace non-safe chars
    sanitized = re.sub(r"-{2,}", "-", sanitized)          # collapse multiple hyphens
    sanitized = sanitized.strip("-.")  # "." or ".." would name a folder above
    return sanitized or "shellock-env"


def _activate_env(env_name: str, env_path: str) -> None:
    """Spawn a subshell with the given environment activated."""
    import subprocess
    from shellock_core.core import ui
    from shellock_core.core.programs import find_program

    is_windows = os.name == "nt"
    bin_dir = Path(env_path) / ("Scripts" if is_windows else "bin")

    if not bin_dir.is_dir():
        ui.show_warning(f"Environment not ready (no {'Scripts' if is_windows else 'bin'}/ directory).")
        ui.show_info(f"Activate later with: shellock use {env_name}")
        return

    env = os.environ.copy()
    env["VIRTUAL_ENV"] = str(env_path)
    env["PATH"] = str(bin_dir) + os.pathsep + env.get("PATH", "")
    env.pop("PYTHONHOME", None)
    env["SHELLOCK_ENV"] = env_name

    if is_windows:
        shell = os.environ.get("COMSPEC") or find_program("cmd")
        if shell is None:
            ui.show_warning("cmd.exe was not found.")
            return
        shell_args = [shell]
    else:
        shell = os.environ.get("SHELL", "/bin/sh")
        shell_args = [shell, "-i"]

    ui.show_success(f"Entering '{env_name}' — type 'exit' to leave.")

    try:
        subprocess.run(shell_args, env=env)
    except KeyboardInterrupt:
        pass


def _env_pip(env_path: str) -> Path:
    """Where a Python environment keeps its own pip."""
    windows = os.name == "nt"
    return Path(env_path) / ("Scripts" if windows else "bin") / ("pip.exe" if windows else "pip")


def _check_conflicts(spec: "EnvSpec", module: "ShellockModule") -> str | None:
    """Run a quick conflict pre-detection before install."""
    from shellock_core.core import programs
    # A dry run can still build packages, so it too uses only the environment's
    # pip: before that exists there is no check
    if (module.name == "python" and spec.packages and spec.env_path
            and _env_pip(spec.env_path).exists()):
        pkg_names = [p.to_install_string() for p in spec.packages]
        try:
            result = programs.run(
                [str(_env_pip(spec.env_path)), "install", "--dry-run", "--report", "-", *pkg_names],
                capture_output=True, text=True, timeout=30,
            )
            if result.returncode != 0 and "conflict" in result.stderr.lower():
                return result.stderr[:200]
        except Exception:
            pass
    return None


def _infer_module_from_description(description: str) -> "ShellockModule":
    """Infer the correct module from description keywords when no trigger files exist."""
    from shellock_core.core.module_loader import get_module

    desc_lower = description.lower()
    node_keywords = {"npm", "node", "next", "nextjs", "next.js", "react", "vue",
                     "angular", "svelte", "yarn", "pnpm", "express", "typescript"}
    if any(kw in desc_lower.split() or kw in desc_lower for kw in node_keywords):
        return get_module("node")
    return get_module("python")


# ── init ────────────────────────────────────────────────────────


@app.command()
def init(
    description: str = typer.Argument(
        ..., help="Describe the environment you want, e.g. 'python 3.11 fastapi project'"
    ),
    module: Optional[str] = typer.Option(
        None, "--module", "-m", help="Force a specific module (auto-detected if omitted)"
    ),
    template: bool = typer.Option(False, "--template", "-t", is_flag=True, help="Use template mode instead of LLM (no AI needed)"),
    name: Optional[str] = typer.Option(
        None, "--name", "-n", help="Explicitly name the environment (overrides auto-generated name)"
    ),
    dry_run: bool = typer.Option(False, "--dry-run", is_flag=True, help="Show what would happen without executing"),
    yes: bool = typer.Option(False, "--yes", "-y", is_flag=True, help="Auto-approve without prompts"),
) -> None:
    """Create a new environment from a natural-language description."""
    from shellock_core.core import adaptive, context, dispatcher, registry, ui
    from shellock_core.core.environments import linked_note, linked_npm_path, note_project
    from shellock_core.core.llm import LLMClient
    from shellock_core.core.module_loader import detect_modules, get_module
    from shellock_core.core.programs import find_program, npm_files
    from shellock_core.modules.python.module import _clean_runtime as plain_version
    from shellock_core.modules.python.packages import (
        bare_name,
        is_known,
        screen_packages,
        unverified_note,
    )
    from shellock_core.core.schemas import (
        ActionType,
        Command,
        EnvSpec,
        LLMTier,
        PackageSpec,
    )

    _check_onboarding()

    cwd = os.getcwd()
    profile = registry.load_profile()
    config = registry.load_config()

    # Detect or select module
    if module:
        try:
            active_module = get_module(module)
        except Exception:
            ui.show_error(f"Module '{module}' not found. Run 'shellock modules' to see available modules.")
            raise typer.Exit(1)
        adaptive.announce_module_detection(active_module.name, f"forced via --module {module}")
    else:
        from shellock_core.core.module_loader import discover_modules, load_module as _load_module
        all_module_names = discover_modules()
        detected = detect_modules(cwd)
        detected_names = {m.name for m in detected}

        if not detected:
            active_module = _infer_module_from_description(description)
            rejected = [(n, "no trigger files found") for n in all_module_names if n != active_module.name]
            adaptive.announce_module_detection(active_module.name, "inferred from description text", rejected=rejected)
        elif len(detected) == 1:
            active_module = detected[0]
            rejected = [(n, "no trigger files found") for n in all_module_names if n not in detected_names]
            adaptive.announce_module_detection(active_module.name, f"detected trigger files in {cwd}", rejected=rejected)
        else:
            active_module = detected[0]
            rejected = [(m.name, "lower priority") for m in detected[1:]]
            adaptive.announce_module_detection(active_module.name, f"first of {len(detected)} detected modules", rejected=rejected)
    ui.show_info(f"Module: {active_module.name}")

    # Gather context
    sys_context = context.detect_system()
    proj_context = context.detect_project_context(cwd)
    introspection = active_module.introspect(cwd)

    # Axis 3: System context announcements (skip LLM tier if template mode)
    ctx_for_announce = sys_context.model_dump()
    if template or (sys_context.llm_tier == LLMTier.CLOUD and not config.llm_api_key):
        ctx_for_announce = {**ctx_for_announce, "llm_tier": "template"}
    adaptive.announce_system_adaptations(ctx_for_announce, active_module.name)

    full_context = {
        "system": sys_context.model_dump(),
        "project": proj_context,
        "introspection": introspection,
    }

    # Generate spec (LLM or template)
    llm_wrote_spec = False
    if template:
        spec_dict = active_module.build_spec(description, full_context)
    else:
        llm = LLMClient(config, sys_context.llm_tier, ollama_model=sys_context.llm_model if sys_context.llm_tier == LLMTier.LOCAL else None)
        if llm.is_available():
            # Show which LLM tier we're using
            if sys_context.llm_tier == LLMTier.LOCAL and llm._check_ollama():
                ui.show_info(f"LLM: {sys_context.llm_model} via Ollama (local)")
            elif config.llm_api_key:
                fallback_note = f" → {config.llm_fallback_model} fallback" if config.llm_fallback_model else ""
                ui.show_info(f"LLM: {config.llm_model} via cloud{fallback_note}")
            else:
                tier_label = sys_context.llm_tier.value
                ui.show_info(f"LLM: {config.llm_model} via {tier_label}")
            # Gather last 3 approved specs as few-shot examples for the LLM
            recent_actions = registry.get_recent_actions(cwd, n=10)
            few_shot = [
                a["spec"] for a in recent_actions
                if a.get("type") == "init" and a.get("result") == "success" and a.get("spec")
            ][-3:]

            spec_dict = llm.generate_spec(
                description=description,
                module_name=active_module.name,
                system_context=sys_context.model_dump(),
                user_preferences=profile.preferences,
                project_context=proj_context,
                few_shot_examples=few_shot or None,
            )
            if spec_dict is None:
                ui.show_warning("LLM returned invalid spec — falling back to templates.")
                spec_dict = active_module.build_spec(description, full_context)
            elif not spec_dict.get("packages"):
                ui.show_warning(
                    "Shellock couldn't interpret that prompt. "
                    "Try being more specific, e.g. 'python FastAPI + postgres' or 'npm React + TypeScript'."
                )
                ui.show_info("Falling back to template mode...")
                spec_dict = active_module.build_spec(description, full_context)
            else:
                llm_wrote_spec = True
                # Generate a focused, memorable name (overrides the spec's env_id)
                if not name:
                    pkg_names = [
                        p["name"] if isinstance(p, dict) else str(p)
                        for p in spec_dict.get("packages", [])
                    ]
                    better_name = llm.generate_env_name(description, pkg_names)
                    if better_name:
                        spec_dict["env_id"] = better_name
        else:
            if find_program("ollama"):
                ui.show_warning("Ollama installed but not running. Start with: ollama serve")
            if config.llm_api_key:
                ui.show_info("Trying Gemini cloud fallback...")
            else:
                ui.show_info("No LLM available — using template mode.")
            spec_dict = active_module.build_spec(description, full_context)

    # Package names written by the AI pass the same checks as the ones in fix
    screened_notes: list[str] = []
    left_out = False  # a package the AI asked for is not in the plan
    if llm_wrote_spec:
        # From the AI only package names are acted on: hooks are commands, and a
        # variable or a path can change what a command does
        dropped = [label for key, label in (("post_hooks", "post-install hooks"),
                                            ("env_vars", "environment variables"),
                                            ("env_path", "environment path"))
                   if spec_dict.pop(key, None)]
        # Kept in the spec, and later written into Dockerfiles and CI files
        spec_dict["runtime_version"] = plain_version(spec_dict.get("runtime_version"))
        spec_dict["packages"], screened_notes = screen_packages(
            spec_dict.get("packages", []), cwd, active_module.name)
        left_out = bool(screened_notes)
        if dropped:
            screened_notes.append(f"Left out from the AI's answer: {', '.join(dropped)}.")

    # Build the EnvSpec
    try:
        if name:
            spec_dict["env_id"] = _sanitize_env_id(name)
            spec_dict["env_path"] = str(Path.home() / ".shellock" / "envs" / spec_dict["env_id"])
        else:
            # Sanitize LLM-generated env_id too
            spec_dict["env_id"] = _sanitize_env_id(spec_dict.get("env_id", "shellock-env"))
            # Let the user rename before showing the approval screen
            if not yes and not dry_run:
                ui.show_info(f"Environment name: {spec_dict['env_id']}")
                try:
                    from rich.console import Console as _Con
                    _r = _Con().input("Edit name? [y/N]: ").strip().lower()
                except (ImportError, EOFError):
                    _r = input("Edit name? [y/N]: ").strip().lower()
                if _r in ("y", "yes"):
                    try:
                        from rich.console import Console as _Con
                        _new = _Con().input("New name: ").strip()
                    except (ImportError, EOFError):
                        _new = input("New name: ").strip()
                    if _new:
                        spec_dict["env_id"] = _sanitize_env_id(_new)

        # Overwrite module with the strictly detected one to prevent LLM hallucinations
        spec_dict["module"] = active_module.name

        # Ensure packages are PackageSpec objects
        if "packages" in spec_dict:
            spec_dict["packages"] = [
                p if isinstance(p, dict) else {"name": p}
                for p in spec_dict["packages"]
            ]
        spec = EnvSpec.model_validate(spec_dict)
    except Exception as e:
        ui.show_error(f"Invalid spec: {e}")
        raise typer.Exit(1)

    # Names only the AI vouches for, or a package lost: the plan then defaults to no
    ai_names = ([bare_name(p.name, active_module.name) for p in spec.packages]
                if llm_wrote_spec else [])
    unverified = [n for n in ai_names if not is_known(n, active_module.name)]

    def unverified_warnings(names: list[str]) -> list[dict[str, str]]:
        if not names:
            return []
        return [{"level": "caution", "message": unverified_note(names, active_module.name)}]

    # Axis 1: Suggest tools from user preferences
    current_pkg_names = [p.name for p in spec.packages]
    suggested = adaptive.suggest_from_preferences(profile, "tools", current_pkg_names)
    for tool in suggested:
        spec.packages.append(PackageSpec(name=tool))

    # Axis 3: Hardware-driven recommendations (GPU/CUDA/MPS)
    adaptive.announce_hardware_adaptation(sys_context.model_dump(), [p.name for p in spec.packages])

    # Ensure env_path is set
    if not spec.env_path:
        spec.env_path = str(Path.home() / ".shellock" / "envs" / spec.env_id)

    # Spec diff: if a spec already exists, capture summary for plan panel
    existing_spec = registry.load_spec(cwd)
    replacing_summary = None
    if existing_spec:
        replacing_summary = ui.get_replacing_summary(existing_spec, spec)
        # Only require explicit confirmation when re-initialising the *same* environment.
        # Creating a new env (different name) is already gated by the approval screen below.
        if existing_spec.env_id == spec.env_id and not yes and not dry_run:
            import typer as _typer
            confirmed = _typer.confirm("Replace existing environment spec?", default=False)
            if not confirmed:
                ui.show_info("Cancelled.")
                raise typer.Exit(0)

    # Check if environment already exists
    if Path(spec.env_path).is_dir() and not dry_run:
        if yes:
            ui.show_warning(f"Environment '{spec.env_id}' already exists — will be overwritten.")
        else:
            ui.show_warning(f"Environment '{spec.env_id}' already exists.")
            ui.show_info("Use a different --name, or run 'shellock destroy' to remove it first.")
            raise typer.Exit(1)

    # Validate spec against system reality
    warnings = active_module.validate_spec(spec.model_dump())
    warnings += [{"level": "caution", "message": note} for note in screened_notes]
    warnings += unverified_warnings(unverified)

    # Generate commands from module (needed for unified approval screen)
    commands = active_module.dispatch(spec.model_dump())
    command_objects = [
        Command.model_validate(c) if isinstance(c, dict) else Command(command=str(c))
        for c in commands
    ]

    # Validate commands against allowlist
    validated = dispatcher.validate_commands(
        command_objects,
        active_module.allowed_commands,
        active_module.blocked_patterns,
    )

    # A tool that is needed is missing (Python, Node): say why and stop
    missing = any(w.get("level") == "error" for w in warnings)
    if not validated or (missing and not dry_run):
        for w in warnings:
            ui.show_warning(w.get("message", ""))
        if missing:
            ui.show_error("Nothing was run.")
            raise typer.Exit(1)
        ui.show_info("Nothing to run.")
        raise typer.Exit(0)

    # npm runs what a project's own files say, so here nothing is assumed
    npm_reads = npm_files() if _runs_node_manager([c.command for c in validated]) else []
    npm_warning: list[dict[str, str]] = []
    if npm_reads:
        names = ", ".join(ui.visible(os.path.relpath(path, cwd)) for path in npm_reads)
        npm_warning = [{"level": "caution", "message": (
            f"npm reads {names}: installing can run scripts written in this project "
            "and in its dependencies, fetch from servers they name, and send those "
            "your environment variables. Check them if you did not write them."
        )}]
        warnings += npm_warning

    # Single approval screen: spec + commands together (loop for edit/explain)
    if yes or dry_run:
        ui.show_plan_preview(spec, validated, warnings, replacing=replacing_summary)
        if dry_run:
            ui.show_info("Dry run — no changes made.")
            return
        if unverified or left_out:
            ui.show_error(
                "Nothing was run: --yes does not approve a plan with unverified or "
                "left-out packages. Run init without --yes to decide."
            )
            raise typer.Exit(1)
        approved = True
    else:
        while True:
            result = ui.show_approval(spec, validated, warnings, replacing=replacing_summary,
                                      default_no=bool(unverified or left_out or npm_reads))
            if result is True:
                approved = True
                break
            elif result is False:
                approved = False
                break
            elif result == "edit":
                spec = ui.prompt_edit_spec(spec)
                # Re-validate and re-generate commands after editing
                # by bare name: edit splits a version or extras off the name
                kept = {bare_name(p.name, active_module.name).lower() for p in spec.packages}
                unverified = [n for n in unverified if n.lower() in kept]
                warnings = active_module.validate_spec(spec.model_dump())
                warnings += [{"level": "caution", "message": note} for note in screened_notes]
                warnings += unverified_warnings(unverified) + npm_warning
                commands = active_module.dispatch(spec.model_dump())
                command_objects = [
                    Command.model_validate(c) if isinstance(c, dict) else Command(command=str(c))
                    for c in commands
                ]
                validated = dispatcher.validate_commands(
                    command_objects,
                    active_module.allowed_commands,
                    active_module.blocked_patterns,
                )
                continue
    if not approved:
        ui.show_info("Cancelled.")
        raise typer.Exit(0)

    spec.approved = True

    # Filter: run safe + caution (user already approved the full plan)
    from shellock_core.core.schemas import Impact

    to_run = [cmd for cmd in validated if cmd.impact != Impact.BLOCKED]

    if _runs_node_manager([cmd.command for cmd in to_run]) and (link := linked_npm_path(cwd)):
        ui.show_error(f"Nothing was run. {linked_note(link)}")
        raise typer.Exit(1)
    if yes and npm_reads:
        ui.show_info("--yes does not run npm here without asking.")
        try:
            go = typer.confirm("Run npm?", default=False)
        except typer.Abort:  # nobody there to answer
            go = False
        if not go:
            ui.show_error("Nothing was run.")
            raise typer.Exit(1)

    # Conflict pre-detection dry run (pip check / npm ls)
    if not dry_run and spec.packages:
        conflicts = _check_conflicts(spec, active_module)
        if conflicts:
            ui.show_warning(f"Potential conflicts detected: {conflicts}")
            if not yes:
                ui.show_info("Proceeding anyway (conflicts may resolve during install).")

    # Execute
    result = dispatcher.execute_commands(
        to_run,
        cwd=cwd,
        env_override=spec.env_vars or None,
        dry_run=dry_run,
    )
    if not dry_run and spec.env_path:
        note_project(spec.env_path, cwd)  # "rollback --yes" may then remove it

    # Record in audit trail
    rollback_cmds = [cmd.rollback_command for cmd in reversed(to_run) if cmd.rollback_command]
    registry.save_spec(cwd, spec)
    registry.record_action(
        project_path=cwd,
        action_type=ActionType.INIT,
        spec=spec.model_dump(mode="json"),
        commands_run=[r.command for r in result.results],
        rollback_commands=rollback_cmds,
        result="success" if result.all_succeeded else "failed",
        failed_stderr=result.failed_stderr if not result.all_succeeded else None,
    )

    # Update user profile preferences
    for pkg in spec.packages:
        if pkg.name in active_module.suggestable_tools:
            profile.record_choice("tools", pkg.name)
    registry.save_profile(profile)

    if result.all_succeeded:
        ui.show_success(f"Environment '{spec.env_id}' created successfully!")

        # Post-install: lock file + security scan
        if not dry_run and spec.env_path:
            lock = registry.write_lock_file(spec.env_path, active_module.name)
            if lock:
                ui.show_info(f"Lock file: {lock}")

            scan = registry.run_security_scan(spec.env_path, active_module.name)
            if scan.get("scanned"):
                vulns = scan.get("vulnerabilities", [])
                if vulns:
                    ui.show_warning(f"Security scan ({scan['tool']}): {len(vulns)} issue(s) found")
                    for v in vulns[:3]:
                        if isinstance(v, dict):
                            ui.show_info(f"  - {v.get('name', v.get('issue', 'unknown'))}")
                else:
                    ui.show_success(f"Security scan ({scan['tool']}): no issues found")

        # Auto-activate: offer to drop into the environment
        if not dry_run and spec.env_path and not yes:
            if ui.prompt_activate(spec.env_id):
                _activate_env(spec.env_id, spec.env_path)
        elif not dry_run and spec.env_path:
            ui.show_info(f"Activate with: shellock use {spec.env_id}")
    else:
        ui.show_error("Setup failed. Run 'shellock fix' to diagnose.")
        if result.failed_stderr:
            ui.show_info(f"Error: {result.failed_stderr[:200]}")
        raise typer.Exit(1)


# ── fix ─────────────────────────────────────────────────────────

# npm's own report can hold a Python traceback (node-gyp runs Python)
_NPM_REPORT = re.compile(r"\b(?:npm|gyp) (?:ERR!|error\b)")
# Only Python prints these, whatever words the rest of the message has
_SURELY_PYTHON = re.compile(r"Traceback \(most recent|ImportError")
_NODE_ERROR = re.compile(
    r"\bnpm\b|node_modules|\bNode\.js\b|Cannot find (module|package)|\bERR_[A-Z_]+"
    r"|EADDRINUSE|\bgyp\b|import statement outside a module|digital envelope|ERESOLVE"
    r"|\.[mc]?[jt]sx?:\d+"
)
_PYTHON_ERROR = re.compile(
    r"Traceback \(most recent|ImportError|\bpip\d?\b|externally-managed|Python\.h|pg_config"
    r"|\.py\b|\bpython\d?\b|requirement|Visual C\+\+|\bwheels?\b"
)


def _module_for_error(error_text: str, cwd: str, default: str | None) -> str:
    """Pick the module from the error itself, then from the project."""
    if "No module named" in error_text:
        return "python"
    if _NPM_REPORT.search(error_text):
        return "node"
    if _SURELY_PYTHON.search(error_text):
        return "python"
    if _NODE_ERROR.search(error_text):
        return "node"
    if _PYTHON_ERROR.search(error_text):
        return "python"
    if default:
        return default
    from shellock_core.core.module_loader import detect_modules

    detected = detect_modules(cwd)
    return detected[0].name if detected else "python"


# pip however it is spelt, at the start of a command
_PIP_PROGRAM = re.compile(
    r"""^["']?(?:[^\s"']*[\\/])?(?:pip[\d.]*(?:\.exe)?|python[\d.]*(?:\.exe)?["']?(?:\s+-I)?\s+-m\s+pip)(?=["'\s]|$)"""
)


# A requirement for pip itself among the arguments
_CHANGES_PIP = re.compile(r"""\s"?pip(?=["<>=!~\[\s]|$)""", re.IGNORECASE)


def _env_commands(commands: list[str], spec: "EnvSpec | None", module_name: str) -> list[str] | None:
    """The commands as Shellock may run them here, or None if it may not.

    pip only ever runs from the project's own Python environment.
    """
    if spec is None:
        return None
    pip_commands = [c for c in commands if _PIP_PROGRAM.match(c)]
    if not pip_commands:
        return commands
    # Only a plain "pip ..." can be pointed at the environment; any other form
    # could run a pip from somewhere else
    if not all(c.startswith("pip ") for c in pip_commands):
        return None
    if spec.module != "python" or not spec.env_path:
        return None
    # Absolute: the shell must not read a saved path as anything but a path
    pip = _env_pip(str(Path(spec.env_path).resolve()))
    # A path with control characters could not be shown as it is
    if not pip.exists() or not str(pip).isprintable():
        return None
    from shellock_core.core.dispatcher import quote

    def in_environment(command: str) -> str:
        if not command.startswith("pip "):
            return command
        # On Windows pip.exe refuses to replace itself
        if os.name == "nt" and _CHANGES_PIP.search(command):
            return f"{quote(str(pip.with_name('python.exe')))} -I -m pip {command[4:]}"
        return f"{quote(str(pip))} {command[4:]}"

    return [in_environment(c) for c in commands]


_NODE_MANAGERS = ("npm", "yarn", "pnpm")


def _runs_node_manager(commands: list[str]) -> bool:
    return any(c.split(maxsplit=1)[0] in _NODE_MANAGERS for c in commands if c.strip())


def _venv_over(commands: list[str]) -> str | None:
    """What one of these would make an environment in, if something is there.

    venv keeps what it finds: a shipped .pth file or "python3" then runs.
    """
    from shellock_core.core.rollback import _words

    for command in commands:
        words = _words(command)
        for at, word in enumerate(words):
            if word == "venv" and words[at - 1] in ("-m", "uv"):
                for target in words[at + 1:]:
                    if not target.startswith("-") and os.path.lexists(target):
                        return target
    return None


@app.command()
def fix(
    error_text: Optional[str] = typer.Argument(
        None, help="Paste the error message (or omit to read from last command)"
    ),
) -> None:
    """Diagnose and fix environment errors using the adaptive loop."""
    from shellock_core.core import adaptive, context, dispatcher, registry, ui
    from shellock_core.core.environments import (
        is_trusted,
        linked_note,
        linked_npm_path,
        made_for,
        real_env,
    )
    from shellock_core.core.llm import LLMClient
    from shellock_core.core.module_loader import get_module
    from shellock_core.core.programs import find_program
    from shellock_core.core.rollback import undo_installs
    from shellock_core.modules.python.module import PythonModule
    from shellock_core.modules.python.packages import screen_fix
    from shellock_core.core.schemas import (
        ActionType,
        Command,
        DiagnosisMethod,
        DiagnosisResult,
        Impact,
        LLMTier,
    )

    cwd = os.getcwd()

    # Diagnosing needs no environment; running a fix does
    spec = registry.load_spec(cwd)
    if spec is not None:
        if spec.env_path:  # it is a saved file's word: check and run one path
            spec.env_path = real_env(spec.env_path)
        _check_onboarding()
    config = registry.load_config()

    # If no error text provided, check last action for stored stderr
    if error_text is None:
        recent = registry.get_recent_actions(cwd, n=1)
        if recent and recent[0].get("result") == "failed":
            stored_stderr = recent[0].get("failed_stderr")
            if stored_stderr:
                error_text = stored_stderr
                ui.show_info(
                    f"Using error from last failed action: {ui.visible(error_text[:100])}")
            else:
                ui.show_error("Last action failed but no error output was stored.")
                ui.show_info("Usage: shellock fix \"paste the error message here\"")
                raise typer.Exit(1)
        else:
            ui.show_error("No recent failure found. Provide the error text.")
            ui.show_info("Usage: shellock fix \"error message here\"")
            raise typer.Exit(1)

    module_name = _module_for_error(error_text, cwd, spec.module if spec else None)
    try:
        active_module = get_module(module_name)
    except Exception:
        ui.show_error(f"Module '{module_name}' not available.")
        raise typer.Exit(1)

    # Error fingerprinting
    fingerprint = registry.fingerprint_error(error_text)

    # Check for cascading errors (fix caused a new error)
    caused_by = registry.check_cascading_error(cwd, fingerprint)
    if caused_by:
        ui.show_warning(f"This may be caused by a recent fix ({caused_by})")

    # Check error frequency — escalate if recurring
    history = registry.load_history(cwd)
    freq = history.error_frequency.get(fingerprint, {})
    occurrence_count = freq.get("count", 0)

    if occurrence_count >= 3:
        adaptive.announce_error_escalation(occurrence_count)
        if freq.get("fixes_that_worked"):
            ui.show_info("Previously successful fix: "
                         + ui.visible(freq["fixes_that_worked"][-1]))

    # ── Resolution order ────────────────────────────────────────

    sys_context = context.detect_system()
    error_context = {
        "system": sys_context.model_dump(),
        "project": context.detect_project_context(cwd),
        "introspection": active_module.introspect(cwd),
        "project_path": cwd,
        "env_path": spec.env_path if spec and spec.module == module_name else None,
        "recent_actions": registry.get_recent_actions(cwd),
        "caused_by": caused_by,
        "occurrence_count": occurrence_count,
    }

    diagnosis = None

    # Layer 0: Learned fixes — cross-project knowledge base (fastest)
    learned_fix = adaptive.check_learned_fix(fingerprint)
    if learned_fix:
        learned_fix = screen_fix(learned_fix, module_name, cwd)
    if learned_fix and learned_fix["commands"]:
        diagnosis = DiagnosisResult(
            diagnosed=True,
            method=DiagnosisMethod.KNOWLEDGE_BASE,
            fix=learned_fix,
            error_fingerprint=fingerprint,
        )

    # Layer 1: System introspection (instant, accurate)
    if not diagnosis:
        ui.show_info("Diagnosing via system introspection...")
        introspection_result = active_module.diagnose(error_text, error_context)
        if introspection_result:
            diagnosis = DiagnosisResult(
                diagnosed=True,
                method=DiagnosisMethod.INTROSPECTION,
                fix=introspection_result,
                error_fingerprint=fingerprint,
            )

    # Layer 2: Built-in error patterns (fast, offline)
    if not diagnosis:
        ui.show_info("Checking known error patterns...")
        pattern_match = active_module.match_error_pattern(error_text)
        if pattern_match:
            diagnosis = DiagnosisResult(
                diagnosed=True,
                method=DiagnosisMethod.KNOWLEDGE_BASE,
                fix=pattern_match,
                error_fingerprint=fingerprint,
            )

    # Layer 3: LLM diagnosis (smart, slower)
    if not diagnosis:
        llm = LLMClient(config, sys_context.llm_tier, ollama_model=sys_context.llm_model if sys_context.llm_tier == LLMTier.LOCAL else None)
        if llm.is_available():
            tier_label = "Ollama (local)" if sys_context.llm_tier.value == "local" else sys_context.llm_tier.value
            ui.show_info(f"Consulting LLM ({config.llm_model} via {tier_label})...")
            llm_result = llm.diagnose_error(
                stderr=error_text,
                system_context=sys_context.model_dump(),
                recent_actions=registry.get_recent_actions(cwd),
            )
            if llm_result and llm_result.get("diagnosed"):
                diagnosis = DiagnosisResult(
                    diagnosed=True,
                    method=DiagnosisMethod.LLM,
                    fix=screen_fix(llm_result.get("fix") or {}, module_name, cwd),
                    error_fingerprint=fingerprint,
                )
        else:
            if find_program("ollama"):
                ui.show_info("Ollama is installed but not running — skipping LLM diagnosis. Start with: ollama serve")

    # Layer 4: "I don't know"
    if not diagnosis:
        diagnosis = DiagnosisResult(
            diagnosed=False,
            method=DiagnosisMethod.UNKNOWN,
            suggestions=[
                "Try rephrasing the error or providing more context",
                f"Search: https://stackoverflow.com/search?q={error_text[:50].replace(' ', '+')}",
            ],
            error_fingerprint=fingerprint,
        )

    # Show diagnosis and ask to apply
    proposed = (diagnosis.fix or {}).get("commands") or []
    runnable = _env_commands(proposed, spec, module_name) if proposed else None
    link = linked_npm_path(cwd) if _runs_node_manager(runnable or []) else None
    if link:
        ui.show_info(str(diagnosis.fix.get("reasoning") or ""))
        ui.show_warning(linked_note(link))
        raise typer.Exit(1)
    taken = _venv_over(runnable or [])
    if taken:
        ui.show_info(str(diagnosis.fix.get("reasoning") or ""))
        ui.show_warning(
            f"'{taken}' already exists. Making an environment over it could run files "
            "that are inside it, so Shellock does not. If you did not make it, delete "
            "it and run fix again."
        )
        raise typer.Exit(1)
    # What is shown before asking is what will run; the record keeps the plain form
    shown = diagnosis
    # The saved files of a downloaded project can point env_path at its own pip
    trusted = bool(spec and spec.env_path) and is_trusted(spec.env_path)
    env_pip_used = runnable is not None and runnable != proposed
    # Shellock's folder holds every project's environment, under guessable names
    own = trusted and made_for(spec.env_path, cwd)
    if runnable is not None:
        view = {**diagnosis.fix, "commands": runnable}
        if _runs_node_manager(runnable):
            view["unverified"] = True
            view["reasoning"] = (
                f"{view.get('reasoning') or ''} This runs this project's own scripts "
                "and those of its packages, and obeys its settings (.npmrc and the "
                "like): say yes only if you trust this project."
            ).strip()
        if env_pip_used and not own:
            view["unverified"] = True  # the default answer becomes no
            why = (
                "was not made for this project. Say yes only if you mean to change it."
                if trusted else
                "is not in Shellock's own folder (~/.shellock/envs), and a downloaded "
                "project can bring its own. Say yes only if you know it is yours."
            )
            view["reasoning"] = (
                f"{view.get('reasoning') or ''} The environment at {spec.env_path} {why}"
            ).strip()
        shown = diagnosis.model_copy(update={"fix": view})
    should_apply = ui.show_diagnosis(shown, can_run=runnable is not None)

    if should_apply:
        fix_commands = runnable
        # Snapshot before applying fix. It runs the environment's pip, so only
        # in a trusted one, or one whose pip was just shown and approved
        snap = None
        if spec.env_path and (trusted or env_pip_used):
            snap = registry.save_snapshot(spec.env_path, label="pre-fix")
            if snap:
                ui.show_info(f"Snapshot saved: {snap.name}")

        command_objects = [Command(command=c, description="fix command") for c in fix_commands]
        validated = dispatcher.validate_commands(
            command_objects,
            active_module.allowed_commands,
            active_module.blocked_patterns,
        )

        if all(c.impact == Impact.BLOCKED for c in validated):
            ui.show_error("Every proposed command was blocked by the safety rules. Nothing was run.")
            raise typer.Exit(1)

        installed_before = PythonModule()._env_packages(spec.env_path)
        result = dispatcher.execute_commands(validated, cwd=cwd)

        fix_rollback_cmds, not_undone = undo_installs(fix_commands, set(installed_before))
        registry.record_action(
            project_path=cwd,
            action_type=ActionType.FIX,
            commands_run=[r.command for r in result.results],
            rollback_commands=fix_rollback_cmds,
            result="success" if result.all_succeeded else "failed",
            trigger_error=error_text[:200],
            error_fingerprint=fingerprint,
            fix_applied=diagnosis.fix,
            caused_by=caused_by,
            diagnosis_method=diagnosis.method,
        )

        for note in not_undone:
            ui.show_warning(note)
        if fix_rollback_cmds and not trusted:
            ui.show_warning("This environment is not in ~/.shellock/envs, so "
                            "'shellock rollback' will not run this for you.")
            for command in fix_rollback_cmds:
                ui.show_info(f"To undo it yourself: {command}")
        if snap and any("upgrade" in note for note in not_undone):
            ui.show_info(f"The versions from before are listed in {snap}")

        if result.all_succeeded:
            # Save to global learned fixes knowledge base
            registry.save_learned_fix(fingerprint, diagnosis.fix, error_text[:120])
            ui.show_success("Fix applied successfully")
        else:
            ui.show_error("Fix failed. Check the output above.")
            raise typer.Exit(1)
    elif not diagnosis.diagnosed:
        # show_diagnosis already displayed the "couldn't diagnose" panel
        raise typer.Exit(1)
    elif proposed and runnable is None:
        ui.show_info(
            "Nothing was run: there is no Shellock environment here to run it in. "
            "Run it yourself inside your project's environment."
        )
    elif proposed:
        ui.show_info("Fix not applied.")


# ── list ────────────────────────────────────────────────────────


@app.command()
def why() -> None:
    """Explain in plain English why the last action was set up the way it was."""
    from shellock_core.core import context, registry, ui

    cwd = os.getcwd()
    history = registry.load_history(cwd)
    profile = registry.load_profile()
    sys_context = context.detect_system()

    # Find last INIT action
    last_init = next(
        (a for a in reversed(history.actions) if a.type.value == "init" and a.spec),
        None,
    )
    if not last_init:
        ui.show_info("No 'shellock init' has been run in this project yet.")
        raise typer.Exit(0)

    spec = last_init.spec or {}
    pkg_names = [str(p.get("name", "")) if isinstance(p, dict) else str(p)
                 for p in spec.get("packages", [])]

    lines = [f"Last environment: [bold]{ui.markup(spec.get('env_id', '?'))}[/] "
             f"({ui.markup(spec.get('module', '?'))} module)"]

    if spec.get("reasoning"):
        lines.append("\n[bold]Why these packages:[/]\n  "
                     + ui.markup(spec["reasoning"], lines=True))

    # Which preferences influenced it
    influenced = []
    for pkg in pkg_names:
        count = profile.preferences.get("tools", {}).get(pkg, 0)
        if count >= profile.suggestion_threshold:
            influenced.append(
                f"[green]{ui.markup(pkg)}[/] (used {count} times before — auto-suggested)")
    if influenced:
        lines.append("\n[bold]Preference-driven choices:[/]\n  " + "\n  ".join(influenced))

    # System context signals
    lines.append("\n[bold]Context signals detected:[/]")
    lines.append(f"  OS: {ui.markup(sys_context.os)} / {ui.markup(sys_context.arch)}")
    lines.append(f"  LLM: {sys_context.llm_tier.value} ({sys_context.llm_provider})")
    if sys_context.cuda_available:
        lines.append("  GPU: CUDA available")
    elif sys_context.mps_available:
        lines.append("  GPU: Apple MPS available")
    else:
        lines.append("  GPU: none detected")

    # Counterfactuals
    lines.append("\n[bold]What would have changed:[/]")
    if sys_context.llm_tier.value == "local":
        lines.append("  Without Ollama running → would have used cloud LLM or template mode")
    if sys_context.mps_available or sys_context.cuda_available:
        has_ml = any(p in {"torch", "tensorflow", "jax"} for p in pkg_names)
        if not has_ml:
            lines.append("  GPU detected but no ML packages requested → no GPU-specific changes made")
    if not any(v >= profile.suggestion_threshold for v in profile.preferences.get("tools", {}).values()):
        lines.append("  No tools above suggestion threshold → no automatic suggestions added")

    import os as _os
    from rich.text import Text
    if _os.environ.get("SHELLOCK_PLAIN", "").strip() in ("1", "true", "yes"):
        print("\n--- Why? ---")
        for l in lines:
            print(" ", Text.from_markup(l).plain)  # our tags go, saved brackets stay
        print()
        return

    from rich.console import Console
    from rich.panel import Panel
    Console().print(Panel("\n".join(lines), title="Why?", border_style="blue", padding=(1, 2)))


@app.command(name="list")
def list_history() -> None:
    """Show the project's action history."""
    from shellock_core.core import registry, ui

    cwd = os.getcwd()
    history = registry.load_history(cwd)

    if not history.actions:
        ui.show_info("No history found for this project.")
        ui.show_info("Run 'shellock init' to get started.")
        raise typer.Exit(0)

    actions = [a.model_dump(mode="json") for a in history.actions]
    ui.show_history(actions)
    ui.show_info("Environments are typically located in ~/.shellock/envs/")


@app.command()
def profile() -> None:
    """Show what preferences and errors Shellock has recorded."""
    from shellock_core.core import context, registry, ui

    from shellock_core.core.context import detect_system

    from shellock_core.core.context import detect_system

    cwd = os.getcwd()
    profile = registry.load_profile()
    profile.system = detect_system()
    history = registry.load_history(cwd)
    spec = registry.load_spec(cwd)

    # Refresh hardware info live — the saved profile may be stale
    live_sys = context.detect_system()
    profile.system.gpu_info = live_sys.gpu_info
    profile.system.cuda_available = live_sys.cuda_available
    profile.system.mps_available = live_sys.mps_available
    profile.system.cpu_info = live_sys.cpu_info
    profile.system.cpu_logical_cores = live_sys.cpu_logical_cores
    profile.system.cpu_physical_cores = live_sys.cpu_physical_cores

    ui.show_profile(profile, history, spec)


# ── rollback ────────────────────────────────────────────────────


@app.command()
def rollback(
    action_id: Optional[str] = typer.Argument(
        None, help="ID of the action to rollback (defaults to last non-rollback action)"
    ),
    yes: bool = typer.Option(False, "--yes", "-y", is_flag=True, help="Skip confirmation prompt"),
) -> None:
    """Undo a previous action by executing its stored rollback commands."""
    from shellock_core.core import dispatcher, registry, ui
    from shellock_core.core.environments import real_env
    from shellock_core.core.programs import NPM_FILES, npm_files
    from shellock_core.core.rollback import (
        changes_another_projects_env,
        removed_envs,
        runs_npm,
        screen,
    )
    from shellock_core.core.schemas import ActionType, EnvSpec

    _check_onboarding()

    cwd = os.getcwd()
    history = registry.load_history(cwd)

    if not history.actions:
        ui.show_error("No actions to rollback.")
        raise typer.Exit(1)

    # What a rollback has fully undone: one that was only partly done can be retried.
    # An older Shellock kept the target only in the text "Rollback of <id>".
    undone = {
        a.undoes or (a.trigger_error or "").removeprefix("Rollback of ")
        for a in history.actions
        if a.type == ActionType.ROLLBACK and a.result == "success"
    }
    eligible = [a for a in history.actions
                if a.type != ActionType.ROLLBACK and a.id not in undone]

    # Find the target action (when defaulting, skip rollbacks and what they undid)
    earlier = None  # what the default goes to next, once the target is undone
    if action_id:
        target = next((a for a in history.actions if a.id == action_id), None)
        if not target:
            ui.show_error(f"Action '{action_id}' not found.")
            raise typer.Exit(1)
        if target.id in undone:
            ui.show_error(f"Action '{target.id}' was already rolled back. Nothing was run.")
            raise typer.Exit(1)
    else:
        if not eligible:
            ui.show_error("No eligible actions to rollback.")
            raise typer.Exit(1)
        target = eligible[-1]
        earlier = eligible[-2] if len(eligible) > 1 else None

    def further_back() -> None:
        """A plain "rollback" stays on an action until it is undone: name the next."""
        if earlier is not None:
            ui.show_info(f"To roll back the action before it: shellock rollback {earlier.id}")

    # Guard: rollback_commands may be absent on old history entries
    if not target.rollback_commands:
        ui.show_error(
            f"Action '{target.id}' has no stored rollback commands.\n"
            "Some changes, such as upgrades, cannot be undone safely. The action "
            "may also be older than rollback support, or of a kind that has none."
        )
        ui.show_info("You can manually undo by running the appropriate commands.")
        further_back()
        raise typer.Exit(1)

    # The history file sits in the project: only known shapes of command run
    commands, refused, notes = screen(target.rollback_commands)

    # history.json can name any of the user's environments
    others = changes_another_projects_env(commands, cwd)
    notes += [f"{env} was not made for this project, so --yes does not {verb} it."
              for env, verb in others if yes]

    npm = runs_npm(commands)
    if npm:
        # Lock files too: they name the addresses packages are fetched from
        settings = tuple(n for n in NPM_FILES if n != "node_modules")
        reads = ", ".join(ui.visible(os.path.relpath(path, cwd)) for path in npm_files(settings))
        notes.append(
            (f"npm reads the settings and lock files here or in a folder above ({reads}): "
             "it can fetch from servers they name and send them your environment "
             "variables. Check them if you did not write them."
             if reads else
             "npm reads settings and lock files here or in a folder above; none were found.")
            + (" --yes does not run npm." if yes else "")
        )

    # spec.json belongs to the latest action with a spec that is still in place.
    # If that is the target, the one before it comes back.
    at = history.actions.index(target)
    in_place = [(i, a) for i, a in enumerate(history.actions)
                if a.spec is not None and a.id not in undone and i != at]
    later = next((a for i, a in reversed(in_place) if i > at), None)
    previous_spec: "EnvSpec | None" = None
    for i, action in reversed(in_place):
        if i < at:
            try:
                previous_spec = EnvSpec.model_validate(action.spec)
            except Exception:
                pass
            break

    # Would spec.json name an environment this rollback removes? Asked first, also with --yes
    stays = later is not None or bool(refused)  # then spec.json is not changed
    after = registry.load_spec(cwd) if stays else previous_spec
    lost = None
    if after and after.env_path and real_env(after.env_path) in removed_envs(commands):
        lost = after.env_path
        why = (f"the later action '{later.id}' set it" if later is not None
               else "not every stored command is run, so it is not changed" if refused
               else f"the spec from before '{target.id}' comes back")
        notes.append(
            f"After this rollback spec.json names {lost} ({why}), but the rollback "
            "removes it." + (" --yes does not remove it." if yes else "")
        )

    # Confirmation gate (--yes skips the question, not the list)
    ask = not yes or bool(others) or npm or lost is not None
    confirmed = ui.show_rollback_plan(
        target.id, target.type.value, commands, refused, ask=ask, notes=notes)
    if not commands:
        ui.show_error("Nothing was run.")
        further_back()
        raise typer.Exit(1)
    if ask and not confirmed:
        ui.show_info("Rollback cancelled.")
        raise typer.Exit(1 if yes else 0)

    ui.show_info("Executing rollback commands...")
    rollback_result = dispatcher.execute_rollback_commands(commands, cwd=cwd)
    complete = rollback_result.all_succeeded and not refused

    if complete:
        if later is not None:
            ui.show_info(f"spec.json was not changed: the later action '{later.id}' set it.")
        elif previous_spec is not None:
            registry.save_spec(cwd, previous_spec)
            ui.show_info(f"Restored spec to state before '{target.id}'.")
        else:
            registry.remove_spec(cwd)
            ui.show_info("No prior spec found; spec.json removed.")

        # Decrement preference weights for tools in the rolled-back INIT action
        if target.type == ActionType.INIT and target.spec:
            profile = registry.load_profile()
            active_mod_name = target.spec.get("module", "")
            try:
                from shellock_core.core.module_loader import get_module as _gm
                rolled_module = _gm(active_mod_name)
                for pkg in target.spec.get("packages", []):
                    pkg_name = pkg.get("name", "") if isinstance(pkg, dict) else str(pkg)
                    if pkg_name in rolled_module.suggestable_tools:
                        cat = profile.preferences.get("tools", {})
                        if cat.get(pkg_name, 0) > 0:
                            cat[pkg_name] -= 1
                            profile.preferences["tools"] = cat
            except Exception:
                pass
            registry.save_profile(profile)

    # Is the environment spec.json now names still there?
    kept = registry.load_spec(cwd)
    there = real_env(kept.env_path) if kept and kept.env_path else None
    if there and any(
            r.success and r.command.startswith(("rm ", "rmdir "))
            for r in rollback_result.results) and not os.path.isdir(there):
        ui.show_warning(f"{kept.env_path} was removed, but spec.json still names it.")

    # Record this rollback in history
    outcome = "success" if complete else "partial"
    registry.record_action(
        project_path=cwd,
        action_type=ActionType.ROLLBACK,
        commands_run=[r.command for r in rollback_result.results],
        result=outcome,
        trigger_error=f"Rollback of {target.id}",
        undoes=target.id,
    )

    if complete:
        ui.show_success(f"Rollback of '{target.id}' completed successfully.")
    elif rollback_result.all_succeeded:
        ui.show_warning(
            f"Rollback is incomplete: {len(refused)} stored command(s) were not run, "
            "and spec.json was not changed."
        )
        further_back()
        raise typer.Exit(1)
    else:
        ui.show_warning(
            "Rollback completed with errors. Some commands failed — check output above."
        )
        if rollback_result.first_error:
            ui.show_info(f"First error: {rollback_result.first_error.stderr[:200]}")
        further_back()
        raise typer.Exit(1)


# ── modules ─────────────────────────────────────────────────────


@app.command()
def modules() -> None:
    """List available Shellock modules."""
    from shellock_core.core import ui
    from shellock_core.core.module_loader import discover_modules, load_module

    available = discover_modules()

    if not available:
        ui.show_info("No modules found.")
        raise typer.Exit(0)

    from rich.console import Console
    from rich.table import Table

    console = Console()
    table = Table(title="Available Modules", border_style="dim")
    table.add_column("Name", style="cyan")
    table.add_column("Description")
    table.add_column("Triggers", style="dim")

    for name in available:
        mod = load_module(name)
        if mod:
            table.add_row(
                mod.name,
                mod.description,
                ", ".join(mod.triggers[:3]),
            )
        else:
            table.add_row(name, "[dim]failed to load[/]", "")

    console.print(table)


# ── envs ───────────────────────────────────────────────────────


@app.command()
def envs() -> None:
    """List all Shellock environments."""
    from shellock_core.core import ui

    envs_dir = Path.home() / ".shellock" / "envs"

    try:
        if not envs_dir.is_dir() or not any(envs_dir.iterdir()):
            ui.show_info("No environments found.")
            ui.show_info("Create one with: shellock init \"python 3.11 project with requests\"")
            raise typer.Exit(0)
    except PermissionError:
        ui.show_error(f"Permission denied reading {envs_dir}")
        raise typer.Exit(1)

    ui.show_envs(envs_dir)


# ── use ────────────────────────────────────────────────────────


def _check_readable(env_path: Path) -> None:
    """Raise PermissionError if *env_path*, or the folder holding it, cannot be read.

    Path.is_dir() does not tell: up to Python 3.13 it raises for a folder that
    cannot be searched, from 3.14 on it returns False. So access is asked for.
    """
    for folder in (env_path.parent, env_path):
        if os.path.isdir(folder) and not os.access(folder, os.R_OK | os.X_OK):
            raise PermissionError(errno.EACCES, os.strerror(errno.EACCES), str(folder))


def _cannot_read(error: OSError, env_path: Path) -> str:
    """What could not be read, and why: an OSError need not have a reason."""
    return f"{error.filename or env_path} cannot be read: {error.strerror or error}"


@app.command()
def use(
    env_name: str = typer.Argument(..., help="Name of the environment to activate"),
) -> None:
    """Activate a Shellock environment (spawns a subshell)."""
    from shellock_core.core import ui

    envs_dir = Path.home() / ".shellock" / "envs"
    env_path = envs_dir / env_name

    try:
        _check_readable(env_path)
        if not env_path.is_dir():
            ui.show_error(f"Environment '{env_name}' not found.")
            if envs_dir.is_dir():
                available = [d.name for d in envs_dir.iterdir() if d.is_dir()]
                if available:
                    ui.show_info(f"Available: {', '.join(available)}")
            raise typer.Exit(1)
        ui.show_env_details(env_path)
    except OSError as error:
        ui.show_error(_cannot_read(error, env_path))
        raise typer.Exit(1) from None
    _activate_env(env_name, str(env_path))


# ── destroy ─────────────────────────────────────────────────────


@app.command()
def destroy(
    env_name: str = typer.Argument(..., help="Name of the environment to remove"),
    force: bool = typer.Option(False, "--force", "-f", help="Skip confirmation"),
) -> None:
    """Remove a Shellock environment permanently."""
    import shutil as _shutil
    from shellock_core.core import ui
    from shellock_core.core.environments import env_entry

    env_path = env_entry(env_name)
    if env_path is None:
        ui.show_error(f"'{env_name}' is not the name of an environment. Nothing was removed.")
        ui.show_info("See the names with: shellock envs")
        raise typer.Exit(1)

    try:
        _check_readable(env_path)
        found = env_path.is_dir()
    except OSError as error:
        ui.show_error(_cannot_read(error, env_path) + " Nothing was removed.")
        raise typer.Exit(1) from None
    if not found:
        ui.show_error(f"Environment '{env_name}' not found.")
        raise typer.Exit(1)

    if not force:
        from rich.console import Console
        console = Console()
        r = console.input(
            f"  [red]Permanently delete '{env_name}'?[/] [dim]\\[yes/no][/] → "
        ).strip().lower()
        if r not in ("yes", "y"):
            ui.show_info("Cancelled.")
            raise typer.Exit(0)

    try:
        _shutil.rmtree(env_path)
    except OSError as error:
        ui.show_error(f"'{env_name}' was not removed completely: "
                      f"{error.strerror or error} ({error.filename or env_path})")
        raise typer.Exit(1) from None
    ui.show_success(f"Environment '{env_name}' removed.")


# ── config ──────────────────────────────────────────────────────


@app.command()
def config(
    key: Optional[str] = typer.Argument(None, help="Config key to get/set (e.g. llm.provider)"),
    value: Optional[str] = typer.Argument(None, help="Value to set"),
) -> None:
    """View or modify Shellock configuration."""
    from shellock_core.core import registry, ui

    cfg = registry.load_config()

    if key is None:
        # Show all config
        ui.show_info("Current configuration:")
        for k, v in cfg.model_dump().items():
            if k == "llm_api_key" and v:
                v = v[:8] + "..."  # mask key
            ui.show_info(f"  {k}: {v}")
        return

    if value is None:
        # Get a specific key
        data = cfg.model_dump()
        if key in data:
            ui.show_info(f"{key}: {data[key]}")
        else:
            ui.show_error(f"Unknown config key: {key}")
        return

    # Set a key
    data = cfg.model_dump()
    if key in data:
        data[key] = value
        cfg = registry.load_config().__class__.model_validate(data)
        registry.save_config(cfg)
        ui.show_success(f"Set {key} = {value}")
    else:
        ui.show_error(f"Unknown config key: {key}")


# ── version ─────────────────────────────────────────────────────


@app.command()
def version() -> None:
    """Show Shellock version."""
    from shellock_core.core import ui
    ui.show_info(f"Shellock v{__version__}")


# ── info ───────────────────────────────────────────────────────


@app.command()
def info(
    env_name: Optional[str] = typer.Argument(None, help="Environment name (defaults to current project's env)"),
) -> None:
    """Show detailed info about an environment."""
    from shellock_core.core import registry, ui
    from shellock_core.core.environments import is_trusted, real_env

    if env_name:
        env_path = Path.home() / ".shellock" / "envs" / env_name
    else:
        cwd = os.getcwd()
        spec = registry.load_spec(cwd)
        real = real_env(spec.env_path) if spec and spec.env_path else None
        if real:
            env_path = Path(real)
            env_name = spec.env_id
        else:
            ui.show_error("No environment found. Provide a name or run from a Shellock project.")
            raise typer.Exit(1)

    lock_file = env_path / "shellock.lock"
    try:
        _check_readable(env_path)
        if not env_path.is_dir():
            ui.show_error(f"Environment '{env_name}' not found at {env_path}")
            raise typer.Exit(1)
        # Listing packages runs the environment's pip
        run_pip = is_trusted(env_path)
        ui.show_env_details(env_path, run_pip=run_pip)
    except OSError as error:
        ui.show_error(_cannot_read(error, env_path))
        raise typer.Exit(1) from None
    if not run_pip:
        ui.show_info("Packages are not listed: this environment is not in ~/.shellock/envs.")

    # Show lock file info if present
    try:
        if not lock_file.exists():
            return
        if not lock_file.is_file():
            raise ValueError("it is not a file")
        import json as _json
        pkgs = _json.loads(lock_file.read_text()).get("packages", {})
        locked = list(pkgs.items())
    except (OSError, ValueError, AttributeError, RecursionError) as error:
        ui.show_error(f"{lock_file} cannot be read: {error}")
        raise typer.Exit(1) from None
    ui.show_info(f"Locked packages: {len(pkgs)}")
    for name, ver in locked[:10]:
        # one line each, whatever the file puts in a name
        ui.show_info(f"  {ui.visible(name)}=={ui.visible(ver)}")
    if len(pkgs) > 10:
        ui.show_info(f"  ... and {len(pkgs) - 10} more")


# ── generate ───────────────────────────────────────────────────

generate_app = typer.Typer(help="Generate Dockerfile or CI config from environment")
app.add_typer(generate_app, name="generate")


@generate_app.command()
def dockerfile(
    env_name: Optional[str] = typer.Argument(None, help="Environment name"),
    output: str = typer.Option("Dockerfile", "--output", "-o", help="Output file"),
) -> None:
    """Generate a Dockerfile from the current environment."""
    from shellock_core.core import registry, ui

    cwd = os.getcwd()
    spec = registry.load_spec(cwd)
    if spec is None:
        ui.show_error("No Shellock environment found. Run 'shellock init' first.")
        raise typer.Exit(1)

    _check_file_values(spec, variables=True)
    lines = []
    if spec.module == "python":
        py_ver = _file_python(spec)
        lines.append(f"FROM python:{py_ver}-slim")
        lines.append("WORKDIR /app")
        lines.append("COPY . .")
        if spec.packages:
            lines.append(f"RUN pip install --no-cache-dir {_file_packages(spec)}")
        for key, val in spec.env_vars.items():
            lines.append(f"ENV {key}={_file_value(val)}")
        lines.append('CMD ["python", "app.py"]')
    elif spec.module == "node":
        lines.append("FROM node:lts-slim")
        lines.append("WORKDIR /app")
        lines.append("COPY package*.json ./")
        lines.append("RUN npm ci")
        lines.append("COPY . .")
        for key, val in spec.env_vars.items():
            lines.append(f"ENV {key}={_file_value(val)}")
        lines.append('CMD ["node", "index.js"]')
    else:
        ui.show_error(f"Dockerfile generation not supported for module '{spec.module}'")
        raise typer.Exit(1)

    content = "\n".join(lines) + "\n"
    _write_generated(output, content)
    ui.show_success(f"Generated {output}")
    for line in lines:
        ui.show_info(f"  {line}")


@generate_app.command()
def ci(
    provider: str = typer.Option("github", "--provider", "-p", help="CI provider: github, gitlab"),
    output: Optional[str] = typer.Option(None, "--output", "-o", help="Output file path"),
) -> None:
    """Generate a CI configuration file."""
    from shellock_core.core import registry, ui

    cwd = os.getcwd()
    spec = registry.load_spec(cwd)
    if spec is None:
        ui.show_error("No Shellock environment found. Run 'shellock init' first.")
        raise typer.Exit(1)

    _check_file_values(spec)
    if provider == "github":
        out_path = output or ".github/workflows/ci.yml"
        content = _generate_github_ci(spec)
    elif provider == "gitlab":
        out_path = output or ".gitlab-ci.yml"
        content = _generate_gitlab_ci(spec)
    else:
        ui.show_error(f"Unknown CI provider: {provider}. Use 'github' or 'gitlab'.")
        raise typer.Exit(1)

    _write_generated(out_path, content)
    ui.show_success(f"Generated {out_path}")


def _check_file_values(spec: "EnvSpec", variables: bool = False) -> None:
    """Stop before a saved value can start a line of its own in a generated file.

    A leading "-" would be read by pip as an option, "${{" by GitHub as an
    expression.
    """
    from shellock_core.core import ui

    bad = [("package", text) for text in (p.to_install_string() for p in spec.packages)
           if not text.isprintable() or text.startswith("-") or "$" in text]
    if variables:
        bad += [("variable name", key) for key in spec.env_vars
                if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key)]
        bad += [("value of", key) for key, value in spec.env_vars.items()
                if not value.isprintable()]
    if bad:
        kind, text = bad[0]
        ui.show_error(
            f"Not written: the {kind} {ascii(text)} in .shellock/spec.json cannot "
            "go into a file as it is."
        )
        raise typer.Exit(1)


def _file_value(value: str) -> str:
    """A variable's value for a Dockerfile's ENV, read back exactly as it is."""
    if re.fullmatch(r"[A-Za-z0-9_./:@%+,=-]+", value):
        return value
    escaped = value.replace("\\", "\\\\").replace('"', '\\"').replace("$", "\\$")
    return f'"{escaped}"'


def _write_generated(path: str, content: str) -> None:
    """Write a generated file inside the project, never through a link."""
    from shellock_core.core import ui

    root = os.path.realpath(os.getcwd())
    named = os.path.join(root, path)
    target = os.path.normpath(named)
    plain = (
        os.path.normcase(os.path.realpath(named)) == os.path.normcase(target)
        and os.path.normcase(target).startswith(os.path.normcase(os.path.join(root, "")))
        # a second name for a file that may be anywhere
        and not (os.path.isfile(target) and os.stat(target).st_nlink > 1)
    )
    if not plain:
        ui.show_error(f"Not written: {path} is a link or is outside this project.")
        raise typer.Exit(1)
    try:
        os.makedirs(os.path.dirname(target), exist_ok=True)
        # as bytes, so the locale cannot fail after the old file is emptied
        Path(target).write_bytes(content.encode("utf-8"))
    except OSError as error:
        ui.show_error(f"Not written: {path}: {error.strerror}.")
        raise typer.Exit(1) from None


def _file_python(spec: "EnvSpec") -> str:
    """The Python version as it may be written into a generated file."""
    from shellock_core.modules.python.module import _clean_runtime

    return _clean_runtime(spec.runtime_version) or "3.11"


def _file_packages(spec: "EnvSpec") -> str:
    """The packages for a command line in a generated file, which sh will run."""
    return " ".join(shlex.quote(p.to_install_string()) for p in spec.packages)


def _generate_github_ci(spec: "EnvSpec") -> str:
    """Generate a GitHub Actions CI workflow."""
    if spec.module == "python":
        py_ver = _file_python(spec)
        pkgs = _file_packages(spec)
        return f"""name: CI
on: [push, pull_request]
jobs:
  test:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with:
          python-version: '{py_ver}'
      - run: pip install {pkgs}
      - run: python -m pytest
"""
    elif spec.module == "node":
        return """name: CI
on: [push, pull_request]
jobs:
  test:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-node@v4
        with:
          node-version: 'lts/*'
      - run: npm ci
      - run: npm test
"""
    return "# Unsupported module\n"


def _generate_gitlab_ci(spec: "EnvSpec") -> str:
    """Generate a GitLab CI config."""
    if spec.module == "python":
        py_ver = _file_python(spec)
        pkgs = _file_packages(spec)
        return f"""image: python:{py_ver}

test:
  script:
    - pip install {pkgs}
    - python -m pytest
"""
    elif spec.module == "node":
        return """image: node:lts

test:
  script:
    - npm ci
    - npm test
"""
    return "# Unsupported module\n"


# ── uninstall ───────────────────────────────────────────────────


def _cleanup_shell_rc() -> None:
    """Remove the Shellock shell-integration snippet from .bashrc / .zshrc."""
    from shellock_core.core import ui

    for rc_file in (Path.home() / ".bashrc", Path.home() / ".zshrc"):
        if not rc_file.exists():
            continue
        content = rc_file.read_text()
        if "shellock_activate" not in content:
            continue
        # Strip everything from the marker comment through the closing } of
        # shellock_deactivate (the two-function block written by onboarding).
        cleaned = re.sub(
            r"\n# Shellock shell integration\nshellock_activate\(\).*?shellock_deactivate\(\).*?\}\n",
            "",
            content,
            flags=re.DOTALL,
        )
        if cleaned != content:
            rc_file.write_text(cleaned)
            ui.show_success(f"Removed shell integration from {rc_file.name}")


@app.command()
def uninstall(
    yes: bool = typer.Option(False, "--yes", "-y", is_flag=True, help="Skip confirmation prompt"),
    keep_data: bool = typer.Option(False, "--keep-data", help="Keep ~/.shellock/ data (profile, config, envs)"),
) -> None:
    """Remove Shellock global data and uninstall the package."""
    import shutil as _shutil
    from shellock_core.core import programs, ui

    shellock_dir = Path.home() / ".shellock"
    local_dir = Path(os.getcwd()) / ".shellock"

    # ── Preview what will be removed ────────────────────────────
    ui.show_info("The following will be removed:")
    if not keep_data and shellock_dir.is_dir():
        ui.show_info(f"  • {shellock_dir}  (profile, config, all environments)")
    if local_dir.is_dir():
        ui.show_info(f"  • {local_dir}  (project history and spec)")
    ui.show_info("  • shell integration snippet (if installed)")
    ui.show_info("  • the shellock pip package")

    # ── Confirm ─────────────────────────────────────────────────
    if not yes:
        try:
            from rich.console import Console
            r = Console().input(
                "  [red]Proceed with uninstall?[/] [dim]\\[yes/no][/] → "
            ).strip().lower()
        except (ImportError, EOFError):
            r = input("  Proceed with uninstall? [yes/no] → ").strip().lower()
        if r not in ("yes", "y"):
            ui.show_info("Cancelled.")
            raise typer.Exit(0)

    # ── Remove global data ───────────────────────────────────────
    if not keep_data and shellock_dir.is_dir():
        _shutil.rmtree(shellock_dir)
        ui.show_success(f"Removed {shellock_dir}")
    elif keep_data:
        ui.show_info(f"Kept {shellock_dir} (--keep-data)")

    # ── Remove local project data ────────────────────────────────
    if local_dir.is_dir():
        _shutil.rmtree(local_dir)
        ui.show_success(f"Removed {local_dir}")

    # ── Clean up shell rc files ──────────────────────────────────
    _cleanup_shell_rc()

    # ── Uninstall the pip package ────────────────────────────────
    ui.show_info("Running: pip uninstall -y shellock")
    try:
        proc = programs.run(
            ["pip", "uninstall", "-y", "shellock"],
            capture_output=True,
            text=True,
        )
        if proc.returncode == 0:
            ui.show_success("Shellock package uninstalled.")
        else:
            ui.show_warning(f"pip uninstall returned an error: {proc.stderr.strip()[:200]}")
    except Exception as exc:
        ui.show_warning(f"Could not run pip uninstall: {exc}")

    ui.show_success("Shellock has been uninstalled. Goodbye!")


# ── Main ────────────────────────────────────────────────────────


_COMMAND_ORDER = [
    "init",
    "use",
    "fix",
    "list",
    "envs",
    "info",
    "profile",
    "rollback",
    "destroy",
    "modules",
    "generate",
    "config",
    "version",
    "uninstall",
]


def main() -> None:
    import typer.main as _typer_main

    click_app = _typer_main.get_command(app)

    def _ordered_commands(_ctx):
        registered = list(click_app.commands.keys())
        ordered = [c for c in _COMMAND_ORDER if c in registered]
        remaining = [c for c in registered if c not in _COMMAND_ORDER]
        return ordered + remaining

    click_app.list_commands = _ordered_commands
    click_app()


if __name__ == "__main__":
    main()
