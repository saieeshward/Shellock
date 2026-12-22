"""Node.js ecosystem module.

Handles Node.js version management, npm/yarn/pnpm package installation,
and Node-specific error diagnosis.

Uses Node's own introspection (npm ls --json, node -e require)
as the first line of defence.
"""

from __future__ import annotations

import json
import platform
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

from shellock_core.module_base import ShellockModule
from shellock_core.modules.python.packages import COMMON_LOCAL_NAMES, is_local

_NPM_NAME = re.compile(r"^(@[a-z0-9~-][a-z0-9._~-]*/)?[a-z0-9~-][a-z0-9._~-]*$", re.IGNORECASE)
_NODE_BUILTINS = set(
    "assert async_hooks buffer child_process cluster console constants crypto dgram "
    "dns domain events fs http http2 https inspector module net os path perf_hooks "
    "process punycode querystring readline repl stream string_decoder sys timers "
    "tls trace_events tty url util v8 vm wasi worker_threads zlib".split()
)


class NodeModule(ShellockModule):

    name = "node"
    description = "Node.js environments, npm/yarn/pnpm packages, and version management"

    triggers = [
        "package.json",
        ".nvmrc",
        ".node-version",
        "yarn.lock",
        "pnpm-lock.yaml",
        "package-lock.json",
    ]

    allowed_commands = [
        "npm install",
        "npm uninstall",
        "npm init",
        "npm ls",
        "npm run",
        "npm ci",
        "yarn install",
        "yarn add",
        "yarn remove",
        "pnpm install",
        "pnpm add",
        "pnpm remove",
        "nvm install",
        "nvm use",
        "node -e",
        "npx",
        "brew install",       # for installing node/nvm on macOS
    ]

    blocked_patterns = [
        r"sudo\s+",
        r"rm\s+-rf\s+/",
        r"npm\s+publish",  # don't accidentally publish
    ]

    suggestable_tools = [
        "typescript", "eslint", "prettier", "jest",
        "vitest", "nodemon", "ts-node", "tsx",
    ]

    # ── Detection ───────────────────────────────────────────────

    def detect(self, project_path: str) -> bool:
        path = Path(project_path)
        return any((path / trigger).exists() for trigger in self.triggers)

    # ── Onboarding ──────────────────────────────────────────────

    def onboarding_questions(self) -> list[dict[str, Any]]:
        return [
            {
                "key": "node_pkg_manager",
                "question": "Preferred Node package manager?",
                "options": ["npm", "yarn", "pnpm"],
                "default": "npm",
            },
        ]

    # ── System introspection ────────────────────────────────────

    def introspect(self, project_path: str | None = None) -> dict[str, Any]:
        result: dict[str, Any] = {
            "node_available": shutil.which("node") is not None,
            "node_version": None,
            "npm_version": None,
            "nvm_available": False,
            "package_managers": [],
            "installed_packages": {},
        }

        # Node version
        if result["node_available"]:
            try:
                proc = subprocess.run(
                    ["node", "--version"],
                    capture_output=True, text=True, timeout=5,
                )
                if proc.returncode == 0:
                    result["node_version"] = proc.stdout.strip()
            except (subprocess.TimeoutExpired, FileNotFoundError):
                pass

        # npm version
        if shutil.which("npm"):
            result["package_managers"].append("npm")
            try:
                proc = subprocess.run(
                    ["npm", "--version"],
                    capture_output=True, text=True, timeout=5,
                )
                if proc.returncode == 0:
                    result["npm_version"] = proc.stdout.strip()
            except (subprocess.TimeoutExpired, FileNotFoundError):
                pass

        for mgr in ["yarn", "pnpm"]:
            if shutil.which(mgr):
                result["package_managers"].append(mgr)

        # nvm
        nvm_dir = Path.home() / ".nvm"
        result["nvm_available"] = nvm_dir.is_dir()

        # Read package.json if exists
        pkg_json = Path(project_path) / "package.json"
        if pkg_json.exists():
            try:
                data = json.loads(pkg_json.read_text())
                result["package_name"] = data.get("name")
                result["dependencies"] = list(data.get("dependencies", {}).keys())
                result["dev_dependencies"] = list(data.get("devDependencies", {}).keys())
            except (json.JSONDecodeError, IOError):
                pass

        # Installed packages via npm ls
        node_modules = Path(project_path) / "node_modules"
        if node_modules.is_dir():
            try:
                proc = subprocess.run(
                    ["npm", "ls", "--json", "--depth=0"],
                    capture_output=True, text=True, timeout=10,
                    cwd=project_path,
                )
                if proc.returncode == 0:
                    data = json.loads(proc.stdout)
                    deps = data.get("dependencies", {})
                    result["installed_packages"] = {
                        name: info.get("version", "unknown")
                        for name, info in deps.items()
                    }
            except (subprocess.TimeoutExpired, FileNotFoundError, json.JSONDecodeError):
                pass

        return result

    # ── Spec generation ─────────────────────────────────────────

    def build_spec(self, description: str, context: dict[str, Any]) -> dict[str, Any]:
        from shellock_core.modules.node.templates import match_template

        _stopwords = {"a", "an", "the", "with", "and", "for", "to", "in", "on", "of", "app", "application"}
        words = [w for w in re.findall(r'\w+', description.lower()) if w not in _stopwords]
        env_id = f"node-{'-'.join(words[:3])}" if words else "node-default"

        # Detect Node version from description
        runtime = None
        version_match = re.search(r'node\s*(\d+)', description, re.IGNORECASE)
        if version_match:
            runtime = version_match.group(1)

        # Match a use-case template
        tmpl = match_template(description)
        if tmpl:
            pkg_names = {p["name"] for p in tmpl["packages"]}
            extra_names = self._parse_packages_from_description(description)
            extra_pkgs = [{"name": p} for p in extra_names if p not in pkg_names]
            packages = tmpl["packages"] + extra_pkgs
            reasoning = f"Matched '{tmpl['label']}' template from your description."
        else:
            extra_names = self._parse_packages_from_description(description)
            packages = [{"name": p} for p in extra_names]
            reasoning = f"Parsed from description: '{description}'"

        return {
            "env_id": env_id,
            "module": "node",
            "runtime_version": runtime,
            "packages": packages,
            "reasoning": reasoning,
        }

    def validate_spec(self, spec: dict[str, Any]) -> list[dict[str, Any]]:
        warnings = []
        introspection = self.introspect(".")

        if not introspection.get("node_available"):
            warnings.append({
                "level": "error",
                "message": (
                    "Node.js is not installed. Shellock does not install it. "
                    f"Get it yourself ({_node_install_hint()}), then run init again."
                ),
            })
        else:
            # Check if a specific Node version is requested
            runtime = spec.get("runtime_version")
            current = introspection.get("node_version") or ""
            current_major = current.lstrip("v").split(".")[0]
            if runtime and current_major and current_major != runtime:
                warnings.append({
                    "level": "caution",
                    "message": (
                        f"Node {current} installed, but v{runtime} requested. "
                        f"Shellock will use {current}; switch yourself first "
                        f"(for example: nvm install {runtime})."
                    ),
                })

        return warnings

    # ── Command dispatch ────────────────────────────────────────

    def dispatch(self, spec: dict[str, Any]) -> list[dict[str, Any]]:
        commands = []
        packages = spec.get("packages", [])

        # Initialize package.json if needed
        pkg_json = Path(".") / "package.json"
        if not pkg_json.exists():
            commands.append({
                "command": "npm init -y",
                "impact": "safe",
                "description": "Initialize package.json",
            })

        # Install packages
        if packages:
            pkg_names = []
            for p in packages:
                if isinstance(p, dict):
                    name = p.get("name", "")
                    version = p.get("version")
                    pkg_names.append(f"{name}@{version}" if version else name)
                else:
                    pkg_names.append(str(p))

            commands.append({
                "command": f"npm install {' '.join(pkg_names)}",
                "impact": "safe",
                "description": f"Install: {', '.join(pkg_names)}",
                "rollback_command": f"npm uninstall {' '.join(pkg_names)}",
            })

        return commands

    # ── Error handling ──────────────────────────────────────────

    def diagnose(self, stderr: str, context: dict[str, Any]) -> dict[str, Any] | None:
        # ERESOLVE — peer dependency conflict
        if "ERESOLVE" in stderr or "peer dep" in stderr.lower():
            return {
                "action": "install",
                "commands": ["npm install --legacy-peer-deps"],
                "reasoning": "Peer dependency conflict. Using --legacy-peer-deps to resolve.",
            }

        port = re.search(r"EADDRINUSE[^\n]*?:(\d{2,5})\b", stderr)
        if port:
            number = port.group(1)
            return {
                "action": "configure",
                "commands": [],
                "reasoning": (
                    f"Port {number} is already in use. Stop the program that has it, or "
                    "start your server on another port."
                ),
                "manual": [f"lsof -i :{number}     # shows which program has it",
                           f"PORT={int(number) + 1} npm start   # if your app reads PORT"],
            }

        # Module not found
        match = re.search(r"Cannot find (?:module|package) ['\"]([^'\"]+)['\"]", stderr)
        if match:
            found = self._diagnose_missing_module(match.group(1), context)
            if found:
                return found

        # ENOENT — file not found (usually missing package.json)
        if "ENOENT" in stderr and "package.json" in stderr:
            return {
                "action": "configure",
                "commands": ["npm init -y"],
                "reasoning": "No package.json found. Initializing project.",
            }

        return None

    def handle_error(self, stderr: str, context: dict[str, Any]) -> dict[str, Any]:
        result = self.diagnose(stderr, context)
        if result:
            result["method"] = "introspection"
            return result

        pattern = self.match_error_pattern(stderr)
        if pattern:
            pattern["method"] = "knowledge_base"
            return pattern

        return {
            "diagnosed": False,
            "method": "unknown",
            "suggestions": [
                "Try deleting node_modules and running npm install again",
                "Check Node.js version compatibility",
            ],
        }

    # ── Private ─────────────────────────────────────────────────

    def _diagnose_missing_module(self, name: str, context: dict[str, Any]) -> dict[str, Any] | None:
        """Relative paths are left to the patterns; only real packages are proposed."""
        if name.startswith("."):
            return None
        advice = {"action": "configure", "commands": []}
        if name.startswith("node:") or name.split("/")[0] in _NODE_BUILTINS:
            return {**advice, "reasoning": (
                f"'{name}' is built into Node.js, so there is nothing to install. "
                "Check your Node version with: node --version")}
        parts = name.split("/")
        package = "/".join(parts[:2]) if name.startswith("@") else parts[0]
        own = (
            name.startswith(("/", "@/", "~", "#"))
            or re.match(r"[A-Za-z]:[\\/]", name)
            or package.lower() in COMMON_LOCAL_NAMES
            or is_local(package, context.get("project_path") or ".")
        )
        if own or not _NPM_NAME.match(package):
            return {**advice, "reasoning": (
                f"'{name}' looks like one of your own files or a path alias, so nothing "
                "is installed. Check the path; a file of your own is imported with "
                "'./' in front.")}
        return {
            "action": "install",
            "package": package,
            "commands": [f"npm install {package}"],
            "reasoning": f"Module '{package}' is not installed in this project.",
        }

    def _parse_packages_from_description(self, description: str) -> list[str]:
        known_packages = {
            "react", "next", "vue", "angular", "svelte",
            "express", "fastify", "koa", "nestjs", "hapi",
            "typescript", "ts-node", "tsx",
            "eslint", "prettier", "jest", "vitest", "mocha",
            "webpack", "vite", "rollup", "esbuild", "turbo",
            "tailwindcss", "sass", "less",
            "axios", "node-fetch", "got",
            "mongoose", "prisma", "sequelize", "typeorm",
            "nodemon", "pm2", "dotenv",
            "socket.io", "ws",
            "zod", "joi", "yup",
        }

        # Aliases: common user terms → actual package names
        aliases = {
            "next.js": "next",
            "nextjs": "next",
            "tailwind": "tailwindcss",
            "nest": "nestjs",
            "socket": "socket.io",
        }

        words = re.findall(r'[\w.-]+', description.lower())
        found = []
        for word in words:
            if word in known_packages:
                found.append(word)
            elif word in aliases:
                found.append(aliases[word])

        return found if found else []


# ── Module-level helpers ─────────────────────────────────────


def _node_install_hint() -> str:
    """Say how the user can get Node.js on this platform; Shellock does not install it."""
    system = platform.system().lower()
    if system == "darwin" and shutil.which("brew"):
        return "brew install node"
    if system == "linux" and shutil.which("apt"):
        return "sudo apt install nodejs npm"
    if system == "linux" and (shutil.which("dnf") or shutil.which("yum")):
        return "sudo dnf install nodejs npm"
    return "See https://nodejs.org/en/download/"
