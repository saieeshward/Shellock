"""Python ecosystem module.

Handles Python virtual environments, package installation,
version management, and Python-specific error diagnosis.

Uses Python's own introspection (importlib.metadata, sys, sysconfig)
as the first line of defence — faster and more accurate than any LLM.
"""

from __future__ import annotations

import difflib
import importlib.metadata
import json
import os
import re
import subprocess
import sys
import sysconfig
from pathlib import Path
from typing import Any

from shellock_core.core import programs
from shellock_core.core.programs import find_program
from shellock_core.core.dispatcher import quote
from shellock_core.module_base import ShellockModule
from shellock_core.modules.python import packages


# One shell word, as a path is written in a command built here
_PATH_WORD = r"""(?:'[^']*'|"'"|"[^"$`\\]*"|[\w./~:@+,=-])+"""
# The whole command must be this: an environment prefix can precede anything
_PYENV_VENV = re.compile(
    r"PYENV_VERSION=\d+(\.\d+){0,2} pyenv exec python (-I )?-m venv " + _PATH_WORD
)


class PythonModule(ShellockModule):

    name = "python"
    description = "Python virtual environments, packages, and version management"

    triggers = [
        "requirements.txt",
        "pyproject.toml",
        "Pipfile",
        "setup.py",
        "setup.cfg",
        "tox.ini",
        ".python-version",
    ]

    allowed_commands = [
        "pip install",
        "pip uninstall",
        "pip list",
        "pip show",
        "pip freeze",
        "python -m venv",
        "python3 -m venv",
        "python -I -m venv",  # -I: nothing is imported from the project folder
        "python3 -I -m venv",
        "python3.",           # matches python3.11, python3.12, etc.
        "pip.exe install",
        "pip.exe uninstall",
        "python.exe -m pip install",  # Windows: pip cannot replace itself
        "python.exe -I -m pip install",
        "pyenv install",
        "pyenv local",
        "pyenv global",
        "uv venv",
        _PYENV_VENV,          # pyenv exec with a chosen version
        "brew install",       # for installing pyenv/tools on macOS
        "source",             # for venv activation hints
    ]

    blocked_patterns = [
        r"sudo\s+",
        r"rm\s+-rf",
        r"rm\s+-r\s+/",
        r"chmod\s+777",
        r">\s*/etc/",
        r"pip\s+install\s+--break-system-packages",
    ]

    suggestable_tools = [
        "black", "ruff", "pytest", "mypy", "isort",
        "flake8", "pylint", "pre-commit", "ipython",
    ]

    # ── Detection ───────────────────────────────────────────────

    def detect(self, project_path: str) -> bool:
        path = Path(project_path)
        return any((path / trigger).exists() for trigger in self.triggers)

    # ── Onboarding ──────────────────────────────────────────────

    def onboarding_questions(self) -> list[dict[str, Any]]:
        return [
            {
                "key": "python_env",
                "question": "Preferred Python env tool?",
                "options": ["venv", "pipenv", "conda"],
                "default": "venv",
            },
            {
                "key": "formatter",
                "question": "Default Python formatter?",
                "options": ["black", "ruff", "none"],
                "default": "black",
            },
        ]

    # ── System introspection ────────────────────────────────────

    def introspect(self, project_path: str | None = None) -> dict[str, Any]:
        project_path = project_path or "."
        result: dict[str, Any] = {
            "python_version": f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}",
            "python_path": sys.executable,
            "in_venv": sys.prefix != sys.base_prefix,
            "venv_path": sys.prefix if sys.prefix != sys.base_prefix else None,
            "site_packages": sysconfig.get_path("purelib"),
            "installed_packages": {},
            "pyenv_available": find_program("pyenv") is not None,
            "available_pythons": [],
        }

        # List all installed packages with versions
        for dist in importlib.metadata.distributions():
            name = dist.metadata["Name"]
            version = dist.metadata["Version"]
            if name is not None:
                result["installed_packages"][name.lower()] = version

        # Check for pyenv-managed Python versions
        if result["pyenv_available"]:
            try:
                proc = programs.run(
                    ["pyenv", "versions", "--bare"],
                    capture_output=True, text=True, timeout=5,
                )
                if proc.returncode == 0:
                    result["available_pythons"] = [
                        v.strip() for v in proc.stdout.strip().split("\n") if v.strip()
                    ]
            except (subprocess.TimeoutExpired, FileNotFoundError):
                pass

        # Read requirements.txt if it exists
        req_file = Path(project_path) / "requirements.txt"
        if req_file.exists():
            result["requirements_txt"] = req_file.read_text().strip().split("\n")

        # Read pyproject.toml dependencies if it exists
        pyproject = Path(project_path) / "pyproject.toml"
        if pyproject.exists():
            result["has_pyproject"] = True

        return result

    # ── Spec generation ─────────────────────────────────────────

    def build_spec(self, description: str, context: dict[str, Any]) -> dict[str, Any]:
        """Generate a Python env spec from description or template name."""
        from shellock_core.modules.python.templates import match_template

        # Determine a reasonable env_id — skip stopwords for cleaner names
        _stopwords = {"a", "an", "the", "with", "and", "for", "to", "in", "on", "of", "app", "application"}
        words = [w for w in re.findall(r'\w+', description.lower()) if w not in _stopwords]
        env_id = f"py-{'-'.join(words[:3])}" if words else "py-default"

        # Detect Python version
        runtime = None
        version_match = re.search(r'python\s*(\d+\.\d+)', description, re.IGNORECASE)
        if version_match:
            runtime = version_match.group(1)

        # Install what is named, plus what a named framework needs to run
        packages = self._parse_packages_from_description(description)
        needed = [
            dep for name in packages for dep in _NEEDED_TO_RUN.get(name, [])
            if dep not in packages
        ]
        packages += needed
        if packages:
            reasoning = "Installing what your description names."
            if needed:
                reasoning += f" Added because it is needed to run: {', '.join(needed)}."
        else:
            reasoning = "Your description names no package, so only the environment is created."

        # A matching template only supplies ideas; none of them are installed
        tmpl = match_template(description)
        suggested = [p["name"] for p in tmpl["packages"]] if tmpl else []
        if _WEB_FRAMEWORKS.intersection(packages):
            suggested = [n for n in suggested if n not in _WEB_FRAMEWORKS | {"uvicorn"}]
        suggested = [n for n in suggested if n not in packages]
        packages = [{"name": n} for n in packages]

        return {
            "env_id": env_id,
            "module": "python",
            "runtime_version": runtime or f"{sys.version_info.major}.{sys.version_info.minor}",
            "packages": packages,
            "suggested": suggested,
            "env_path": str(Path.home() / ".shellock" / "envs" / env_id),
            "reasoning": reasoning,
        }

    def validate_spec(self, spec: dict[str, Any]) -> list[dict[str, Any]]:
        """Cross-check spec against installed packages."""
        warnings = []
        if spec.get("suggested"):
            warnings.append({
                "level": "info",
                "message": f"Optional, not installed: {', '.join(spec['suggested'])}",
            })
        if any(
            (p.get("name") if isinstance(p, dict) else p) == "playwright"
            for p in spec.get("packages", [])
        ):
            warnings.append({
                "level": "info",
                "message": "Playwright also needs a browser: run 'playwright install chromium' in the environment.",
            })
        introspection = self.introspect(".")
        installed = introspection.get("installed_packages", {})

        packages = spec.get("packages", [])
        for pkg in packages:
            name = pkg["name"] if isinstance(pkg, dict) else pkg
            name_lower = name.lower().split("[")[0].split(">")[0].split("<")[0].split("=")[0].split("~")[0]

            if name_lower in installed:
                warnings.append({
                    "level": "info",
                    "message": f"{name_lower} {installed[name_lower]} already installed globally",
                    "suggestion": "Will install into isolated venv",
                })

        # Check if the requested Python version can be had
        runtime = _clean_runtime(spec.get("runtime_version"))
        if os.name == "nt":
            warnings.extend(_windows_python_warnings(runtime))
        found = _installed_python(runtime) if runtime and os.name != "nt" else None
        if found and found != f"python{runtime}":
            warnings.append({
                "level": "caution",
                "message": f"'python{runtime}' not found; using {found}.",
            })
        if runtime and os.name != "nt" and not found:
            if find_program("pyenv"):
                warnings.append({
                    "level": "caution",
                    "message": f"'python{runtime}' not found. Will install Python {runtime} via pyenv.",
                    "suggestion": f"pyenv install {runtime}",
                })
            elif find_program("uv"):
                warnings.append({
                    "level": "caution",
                    "message": f"'python{runtime}' not found. uv will download Python {runtime}.",
                })
            else:
                warnings.append({"level": "error", "message": missing_python_help(runtime)})

        return warnings

    # ── Command dispatch ────────────────────────────────────────

    def dispatch(self, spec: dict[str, Any]) -> list[dict[str, Any]]:
        env_path = spec.get("env_path") or ".venv"
        runtime = _clean_runtime(spec.get("runtime_version"))
        packages = spec.get("packages", [])

        is_windows = os.name == "nt"
        venv = Path(env_path)

        # Cross-platform python command and paths
        found = _installed_python(runtime) if runtime and not is_windows else None
        python_cmd = "python" if is_windows else (found or "python3")
        pip_path = str(venv / ("Scripts" if is_windows else "bin") / "pip")
        q_env_path = quote(env_path)
        q_pip_path = quote(pip_path)
        rollback_rm = f'rmdir /s /q {q_env_path}' if is_windows else f'rm -rf {q_env_path}'

        commands = []
        venv_cmd = f"{python_cmd} -I -m venv {q_env_path}"

        # The requested Python is missing: use pyenv or uv if the user has one.
        # Otherwise propose nothing; validate_spec says how to get it.
        if not is_windows and runtime and not found:
            if find_program("pyenv"):
                commands.append({
                    "command": f"pyenv install {runtime} --skip-existing",
                    "impact": "caution",
                    "description": f"Install Python {runtime} via pyenv",
                })
                venv_cmd = f"PYENV_VERSION={runtime} pyenv exec python -I -m venv {q_env_path}"
            elif find_program("uv"):
                # --no-config: a project's uv.toml would choose where pip comes from
                venv_cmd = f"uv venv --seed --python {runtime} --no-config {q_env_path}"
            else:
                return []

        # Create virtual environment
        commands.append({
            "command": venv_cmd,
            "impact": "safe",
            "description": f"Create virtual environment at {env_path}",
            "rollback_command": rollback_rm,
        })

        # Install packages
        if packages:
            pkg_names = []
            for p in packages:
                if isinstance(p, dict):
                    name = p.get("name", "")
                    version = p.get("version")
                    extras = p.get("extras", [])
                    pkg_str = name
                    if extras:
                        pkg_str += f"[{','.join(extras)}]"
                    if version:
                        pkg_str += version if version.startswith(("=", ">", "<", "~", "!")) else f"=={version}"
                    pkg_names.append(pkg_str)
                else:
                    pkg_names.append(str(p))
            pkg_names = [quote(p) for p in pkg_names]

            commands.append({
                "command": f"{q_pip_path} install {' '.join(pkg_names)}",
                "impact": "safe",
                "description": f"Install: {', '.join(pkg_names)}",
                "rollback_command": f"{q_pip_path} uninstall -y {' '.join(pkg_names)}",
            })

        # Post hooks
        for hook in spec.get("post_hooks", []):
            scripts_dir = "Scripts" if is_windows else "bin"
            hook_cmd = str(venv / scripts_dir / hook) if not Path(hook).is_absolute() else hook
            commands.append({
                "command": hook_cmd,
                "impact": "caution",
                "description": f"Post-hook: {hook}",
            })

        return commands

    # ── Error handling ──────────────────────────────────────────

    def diagnose(self, stderr: str, context: dict[str, Any]) -> dict[str, Any] | None:
        """Diagnose using Python's introspection."""

        # A missing import, quoted or not ("No module named pip")
        match = re.search(r"No module named ['\"]?([A-Za-z_]\w*(?:\.\w+)*)", stderr)
        if match:
            return self._diagnose_import_error(match.group(1), context)

        cannot = re.search(r"cannot import name '(\w+)' from '([\w.]+)'", stderr)
        if cannot:
            what, where = cannot.group(1), cannot.group(2)
            return {
                "action": "configure",
                "commands": [],
                "reasoning": (
                    f"'{where}' is installed but has no '{what}': the version does not "
                    "match what the importing code expects. Pin an older version of "
                    f"'{where}', or upgrade the package that imports it. If '{where}' is "
                    "your own module, check the name and look for a circular import."
                ),
            }

        # No build of that requirement for this Python
        missing = re.search(
            r"Could not find a version that satisfies the requirement (\S+)"
            r"(?: \(from versions: ([^)]*)\))?", stderr)
        if missing:
            return self._diagnose_no_version(missing.group(1), missing.group(2))

        # Version conflict
        if "VersionConflict" in stderr or "dependency resolver" in stderr:
            return self._diagnose_version_conflict(stderr, context)

        # Externally managed environment (PEP 668)
        if "externally-managed-environment" in stderr:
            if os.name == "nt":
                activate = r".venv\Scripts\activate.bat"
                python_cmd = "python"
            else:
                activate = "source .venv/bin/activate"
                python_cmd = "python3"
            return {
                "action": "configure",
                "commands": [f"{python_cmd} -I -m venv .venv"],
                "manual": [activate],
                "reasoning": "System Python is externally managed (PEP 668). Use a virtual environment instead.",
            }

        # Python version not found (command not found)
        cmd_not_found = re.search(r"(python\d[.\d]*):.*(?:command not found|No such file)", stderr)
        if cmd_not_found:
            missing_cmd = cmd_not_found.group(1)
            # Find what IS available
            available = []
            for candidate in ["python3", "python3.9", "python3.10", "python3.11", "python3.12", "python3.13"]:
                if find_program(candidate):
                    available.append(candidate)
            default_python = available[0] if available else "python3"
            return {
                "action": "configure",
                "commands": [],
                "reasoning": (
                    f"'{missing_cmd}' is not installed on your system. "
                    f"Available Python versions: {', '.join(available) if available else 'none detected'}. "
                    f"Re-run: shellock init \"your description\" (Shellock will use {default_python}), "
                    f"or install the missing version via pyenv: pyenv install {missing_cmd.replace('python', '')}"
                ),
            }

        return None

    def handle_error(self, stderr: str, context: dict[str, Any]) -> dict[str, Any]:
        """Full error handling chain."""
        # Layer 1: Introspection
        result = self.diagnose(stderr, context)
        if result:
            result["method"] = "introspection"
            return result

        # Layer 2: Knowledge base patterns
        pattern = self.match_error_pattern(stderr)
        if pattern:
            pattern["method"] = "knowledge_base"
            return pattern

        # Layer 3: LLM (handled by the CLI layer, not the module)
        return {
            "diagnosed": False,
            "method": "unknown",
            "suggestions": [
                "Try running the command manually to see the full error",
                "Check if your virtual environment is activated",
            ],
        }

    # ── Private helpers ─────────────────────────────────────────

    def _diagnose_import_error(self, module_name: str, context: dict[str, Any]) -> dict[str, Any]:
        """Say what to install for a missing import, if anything."""
        top = module_name.split(".")[0]
        installed = self._env_packages(context.get("env_path"))

        result = packages.resolve_import(module_name, context.get("project_path") or ".")

        # Already in the environment under either name: installing will not help
        for name in (result.get("package"), top):
            if name and name.lower() in installed:
                return {
                    "action": "configure",
                    "commands": [],
                    "reasoning": (
                        f"{name} {installed[name.lower()]} is already installed in this "
                        "environment. Check that the environment is activated; if the "
                        "missing name is a submodule, the versions do not match."
                    ),
                }

        close = difflib.get_close_matches(top.lower(), list(installed), n=3, cutoff=0.8)
        if close:
            result["did_you_mean"] = close
        return result

    def _env_packages(self, env_path: str | None) -> dict[str, str]:
        """Packages in the project's Shellock environment (not Shellock's own)."""
        if not env_path or not Path(env_path).is_dir():
            return {}
        folders = [str(p) for p in Path(env_path).glob("[Ll]ib*/**/site-packages")]
        return {
            d.metadata["Name"].lower(): d.version
            for d in importlib.metadata.distributions(path=folders)
            if d.metadata["Name"] is not None
        }

    def _diagnose_no_version(self, requirement: str, offered: str | None) -> dict[str, Any]:
        name = re.split(r"[<>=!~\[;]", requirement)[0]
        here = f"Python {sys.version_info.major}.{sys.version_info.minor}"
        reason = f"pip found nothing that satisfies '{requirement}'."
        if offered and offered.strip() == "none":
            reason += (
                " It offered none at all (from versions: none): the name may be "
                "misspelt, the package may not support your Python version or system, "
                "or pip could not reach the index."
            )
        else:
            if offered:
                latest = ", ".join(v.strip() for v in offered.split(",")[-5:])
                reason += f" Newest versions it offers: {latest}."
            reason += (
                " The version you asked for has no build for this Python. Ask for a "
                "newer version, or use the Python version that release supports."
            )
        reason += f" (Shellock runs on {here}; your project's Python may differ.)"
        manual = ["python --version"]
        if packages.is_pip_name(name):  # the line is there to be copied and run
            manual.append(f"python -I -m pip index versions {name}")
        return {
            "action": "configure",
            "commands": [],
            "reasoning": reason,
            "manual": manual,
        }

    def _diagnose_version_conflict(self, stderr: str, context: dict[str, Any]) -> dict[str, Any] | None:
        """Extract conflicting packages from pip resolver errors."""
        # Look for "X requires Y, but you have Z"
        conflicts = re.findall(
            r"(\S+)\s+requires\s+(\S+).*but you have\s+(\S+)\s+(\S+)",
            stderr,
        )
        if conflicts:
            fix_commands = []
            reasoning_parts = []
            installed = self._env_packages(context.get("env_path"))
            unverified = []
            for requirer, required, conflict_pkg, conflict_ver in conflicts:
                # The error text is not trusted: only a package name may follow
                if not packages.is_pip_name(conflict_pkg):
                    continue
                if not packages.is_known(conflict_pkg, "python"):
                    if conflict_pkg.lower() not in installed:
                        conflict_pkg, _ = packages.check_name(
                            conflict_pkg, context.get("project_path") or ".")
                        if conflict_pkg is None:
                            continue  # PyPI cannot vouch for it
                    # Installed or not, "--upgrade" fetches the name from an index,
                    # where a private package's name may belong to a stranger
                    unverified.append(conflict_pkg)
                fix_commands.append(f"pip install --upgrade {conflict_pkg}")
                reasoning_parts.append(
                    f"{requirer} needs {required}, but {conflict_pkg} {conflict_ver} is installed"
                )
            if not fix_commands:
                return None
            result = {
                "action": "upgrade",
                "commands": fix_commands,
                "reasoning": ". ".join(reasoning_parts),
            }
            if unverified:
                result["unverified"] = True
                names = ", ".join(f"'{name}'" for name in unverified)
                result["reasoning"] += (
                    f". Unverified: {names} not on Shellock's list of known packages, "
                    "and an upgrade takes whatever has that name on the index pip "
                    "uses. Check before saying yes."
                )
            return result
        return None

    def _parse_packages_from_description(self, description: str) -> list[str]:
        """The packages a natural-language description names, in order."""
        known = {name: name for name in packages.DESCRIBED}
        known.update({p.lower(): p for p in packages.IMPORT_TO_PACKAGE.values()})

        # Aliases: common user terms → actual package names
        known.update({
            "sklearn": "scikit-learn",
            "postgres": "psycopg2-binary",
            "postgresql": "psycopg2-binary",
            "mongo": "pymongo",
            "mongodb": "pymongo",
            "bs4": "beautifulsoup4",
            "beautifulsoup": "beautifulsoup4",
            "cv2": "opencv-python",
            "opencv": "opencv-python",
            "pytorch": "torch",
            "drf": "djangorestframework",
            "dotenv": "python-dotenv",
            "telegram": "python-telegram-bot",
            "discord": "discord.py",
            "yaml": "pyyaml",
        })

        text = re.sub(r"(?<![\w.])\.env\b", " dotenv ", description.lower())
        found = [known[w] for w in re.findall(r"[\w-]+", text) if w in known]
        return list(dict.fromkeys(found))


# ── Module-level helpers (used by PythonModule methods) ────────

_NEEDED_TO_RUN = {"fastapi": ["uvicorn"]}
_WEB_FRAMEWORKS = {"django", "fastapi", "flask"}


def _clean_runtime(runtime: Any) -> str | None:
    """Only a plain version number may reach a shell command."""
    text = str(runtime or "").strip()
    return text if re.fullmatch(r"\d+(\.\d+){0,2}", text) else None


def _minor(runtime: str) -> str:
    return ".".join(runtime.split(".")[:2])


def _installed_python(runtime: str) -> str | None:
    """The command for this version: the exact name, else major.minor."""
    for name in (f"python{runtime}", f"python{_minor(runtime)}"):
        if find_program(name):
            return name
    return None


def _windows_python_warnings(runtime: str | None) -> list[dict[str, Any]]:
    """On Windows the only command is ``python``: is it there, and which is it?"""
    version = None
    if find_program("python"):
        try:
            proc = programs.run(["python", "--version"], capture_output=True,
                                  text=True, timeout=5)
            match = re.search(r"Python (\d+(\.\d+)*)", proc.stdout + proc.stderr)
            # The Microsoft Store placeholder is on PATH but fails
            version = match.group(1) if match and proc.returncode == 0 else None
        except (OSError, subprocess.TimeoutExpired):
            pass
    if version is None:
        return [{"level": "error", "message": (
            "Python is not installed, so nothing will be run. Get it from "
            "https://www.python.org/downloads/ (tick 'Add python.exe to PATH'), "
            "then run init again."
        )}]
    if runtime and version != runtime and not version.startswith(f"{runtime}."):
        return [{"level": "caution", "message": (
            f"Python {runtime} was asked for, but 'python' is {version}: the "
            "environment will use that."
        )}]
    return []


def missing_python_help(runtime: str) -> str:
    """Say what is missing and how to get it; the user does the installing."""
    return (
        f"Python {runtime} is not installed, and neither uv nor pyenv was found, "
        "so nothing will be run. Get it in one of these ways, then run init again:\n"
        "    uv:     https://docs.astral.sh/uv/getting-started/installation/\n"
        "    pyenv:  https://github.com/pyenv/pyenv#installation\n"
        f"    system: your package manager (Debian/Ubuntu: sudo apt install python{_minor(runtime)} python{_minor(runtime)}-venv)"
    )
