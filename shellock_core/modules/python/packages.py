"""Which PyPI package, if any, belongs to a missing import.

An import name is often not the package name (``import cv2`` comes from
``opencv-python``), and a missing module is often the user's own file.
Guessing ``pip install <import name>`` installs a stranger's package, so
nothing is proposed unless the name can be accounted for.
"""

from __future__ import annotations

import json
import re
import shlex
import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from shellock_core.core.dispatcher import join

# Reviewed: import name -> package name. Each package was looked up on PyPI.
IMPORT_TO_PACKAGE = {
    "cv2": "opencv-python",
    "yaml": "pyyaml",
    "PIL": "pillow",
    "sklearn": "scikit-learn",
    "skimage": "scikit-image",
    "bs4": "beautifulsoup4",
    "dotenv": "python-dotenv",
    "dateutil": "python-dateutil",
    "google.protobuf": "protobuf",
    "google.auth": "google-auth",
    "google.genai": "google-genai",
    "google.generativeai": "google-generativeai",
    "google.cloud.storage": "google-cloud-storage",
    "google.cloud.bigquery": "google-cloud-bigquery",
    "google_auth_oauthlib": "google-auth-oauthlib",
    "googleapiclient": "google-api-python-client",
    "serial": "pyserial",
    "usb": "pyusb",
    "Crypto": "pycryptodome",
    "Cryptodome": "pycryptodomex",
    "OpenSSL": "pyopenssl",
    "nacl": "pynacl",
    "jwt": "pyjwt",
    "jose": "python-jose",
    "telegram": "python-telegram-bot",
    "telebot": "pyTelegramBotAPI",
    "discord": "discord.py",
    "github": "PyGithub",
    "gitlab": "python-gitlab",
    "git": "GitPython",
    "magic": "python-magic",
    "docx": "python-docx",
    "pptx": "python-pptx",
    "fitz": "PyMuPDF",
    "pdfminer": "pdfminer.six",
    "MySQLdb": "mysqlclient",
    "mysql.connector": "mysql-connector-python",
    "psycopg2": "psycopg2-binary",
    "bson": "pymongo",
    "gridfs": "pymongo",
    "ldap": "python-ldap",
    "zmq": "pyzmq",
    "attr": "attrs",
    "slugify": "python-slugify",
    "multipart": "python-multipart",
    "socketio": "python-socketio",
    "engineio": "python-engineio",
    "websocket": "websocket-client",
    "rest_framework": "djangorestframework",
    "corsheaders": "django-cors-headers",
    "environ": "django-environ",
    "decouple": "python-decouple",
    "flask_cors": "flask-cors",
    "flask_sqlalchemy": "flask-sqlalchemy",
    "flask_login": "flask-login",
    "flask_migrate": "flask-migrate",
    "flask_wtf": "flask-wtf",
    "pkg_resources": "setuptools",
    "mpl_toolkits": "matplotlib",
    "win32api": "pywin32",
    "win32com": "pywin32",
    "wx": "wxPython",
    "gi": "PyGObject",
    "cairo": "pycairo",
    "OpenGL": "PyOpenGL",
    "Xlib": "python-xlib",
    "Bio": "biopython",
    "speech_recognition": "SpeechRecognition",
    "pyaudio": "PyAudio",
    "pythonjsonlogger": "python-json-logger",
    "kafka": "kafka-python",
    "dns": "dnspython",
    "paho": "paho-mqtt",
    "faiss": "faiss-cpu",
    "sentence_transformers": "sentence-transformers",
    "umap": "umap-learn",
    "whisper": "openai-whisper",
}

# Widely used packages whose import name is their package name: these are
# proposed without asking PyPI, so they also work offline.
WELL_KNOWN = {
    "aiohttp", "alembic", "black", "boto3", "celery", "click", "django",
    "fastapi", "flake8", "flask", "gradio", "gunicorn", "httpx", "ipython",
    "isort", "jupyter", "lxml", "matplotlib", "mypy", "numpy", "openai",
    "pandas", "pip", "playwright", "pydantic", "pylint", "pymongo", "pytest", "redis",
    "requests", "rich", "ruff", "scipy", "scrapy", "seaborn", "selenium",
    "setuptools", "sqlalchemy", "streamlit", "tensorflow", "torch",
    "transformers", "typer", "uvicorn", "wheel",
}

# The Python names Shellock recognises in a description
DESCRIBED = {
    "fastapi", "flask", "django", "uvicorn", "gunicorn",
    "requests", "httpx", "aiohttp",
    "numpy", "pandas", "polars", "scipy", "matplotlib", "seaborn", "plotly",
    "tensorflow", "torch", "transformers", "xgboost", "nltk", "spacy",
    "pydantic", "sqlalchemy", "sqlmodel", "marshmallow", "alembic",
    "celery", "redis", "pytest", "hypothesis", "coverage",
    "black", "ruff", "mypy", "isort", "flake8", "pylint", "pre-commit",
    "jupyter", "notebook", "ipython",
    "scrapy", "selenium", "playwright", "lxml",
    "click", "typer", "rich", "textual", "tqdm", "pygame",
    "boto3", "paramiko", "ansible", "openai", "anthropic", "langchain",
    "fastapi-users", "passlib",
    "streamlit", "gradio", "dash",
}

# The npm names Shellock recognises in a description, and those it adds itself.
# npm names are not checked against the registry, so any other is unverified.
NPM_WORDS = {
    "react", "react-dom", "react-router-dom", "react-native", "next", "nuxt",
    "vue", "vue-router", "pinia", "svelte", "zustand",
    "express", "fastify", "koa", "helmet", "morgan", "cors", "multer",
    "typescript", "ts-node", "tsx",
    "eslint", "prettier", "jest", "vitest", "mocha", "supertest",
    "cypress", "playwright",
    "webpack", "vite", "rollup", "esbuild", "turbo",
    "tailwindcss", "sass", "less",
    "axios", "node-fetch", "got", "graphql",
    "mongoose", "mongodb", "pg", "redis", "ioredis",
    "prisma", "sequelize", "typeorm",
    "passport", "jsonwebtoken", "bcrypt", "winston",
    "nodemon", "pm2", "dotenv",
    "socket.io", "ws",
    "zod", "joi", "yup",
    "electron", "commander", "chalk", "inquirer", "ethers", "hardhat",
}
KNOWN_NPM = NPM_WORDS | {
    "@nestjs/core", "@nestjs/common", "@nestjs/platform-express", "reflect-metadata",
    "rxjs", "@angular/core", "@angular/common", "@angular/compiler",
    "@angular/platform-browser", "zone.js", "@hapi/hapi", "telegraf", "discord.js",
}

# Names people give their own files. Never installed on a guess.
COMMON_LOCAL_NAMES = {
    "app", "api", "base", "cli", "common", "conf", "config", "constants",
    "core", "data", "database", "db", "exceptions", "forms", "handlers",
    "helper", "helpers", "lib", "logger", "main", "model", "models", "routes",
    "schemas", "server", "service", "services", "settings", "src", "test",
    "tests", "tools", "types", "util", "utils", "views",
}

# Removed from the standard library in recent versions, so they are missing from
# sys.stdlib_module_names there; still not packages to install by that name.
REMOVED_STDLIB = {
    "aifc", "asynchat", "asyncore", "audioop", "cgi", "cgitb", "chunk", "crypt",
    "distutils", "imghdr", "imp", "mailcap", "msilib", "nis", "nntplib",
    "ossaudiodev", "pipes", "smtpd", "sndhdr", "spunau", "sunau", "telnetlib",
    "uu", "xdrlib",
}

# Shared top-level names: several unrelated packages live under them.
NAMESPACES = {"google", "azure", "zope"}

_VALID_NAME = re.compile(r"^[A-Za-z0-9]([A-Za-z0-9._-]*[A-Za-z0-9])?$")
_SKIP_DIRS = {"node_modules", "site-packages", "__pycache__", "venv", "env"}
_NEW_DAYS = 90


def is_stdlib(name: str) -> bool:
    top = name.split(".")[0]
    return top in sys.stdlib_module_names or top in REMOVED_STDLIB


def is_local(name: str, project_path: str, depth: int = 4, python_only: bool = False) -> bool:
    """Is there a file or folder of this name in the project?

    With *python_only*, only what Python could import counts: a .py file, or a
    folder that directly holds one.
    """
    suffixes = {".py", ".pyx"} if python_only else {".py", ".pyx", ".js", ".ts"}

    def walk(folder: Path, left: int) -> bool:
        try:
            entries = list(folder.iterdir())
        except OSError:
            return False
        for entry in entries:
            if entry.name == name and entry.is_dir():
                if not python_only or any(entry.glob("*.py")) or any(entry.glob("*.pyx")):
                    return True
            if entry.stem == name and entry.suffix in suffixes:
                return True
            if (left and entry.is_dir() and not entry.is_symlink()
                    and not entry.name.startswith(".") and entry.name not in _SKIP_DIRS):
                if walk(entry, left - 1):
                    return True
        return False

    root = Path(project_path)
    if root.resolve() == Path.home().resolve():
        depth = 0  # a home directory is not a project
    return walk(root, depth)


def fetch_pypi(name: str) -> dict[str, Any] | None:
    """PyPI's record for *name*, None if there is none. OSError if unreachable.

    Only the package name is sent.
    """
    request = urllib.request.Request(
        f"https://pypi.org/pypi/{name}/json",
        headers={"User-Agent": "shellock-package-check"},
    )
    try:
        with urllib.request.urlopen(request, timeout=5) as response:
            return json.load(response)
    except urllib.error.HTTPError as error:
        if error.code == 404:
            return None
        raise


def check_on_pypi(name: str) -> tuple[str, str]:
    """Return (status, note); status is ok, absent, doubtful or unchecked."""
    if not _VALID_NAME.match(name):
        return "absent", f"'{name}' is not a valid package name."
    try:
        record = fetch_pypi(name)
    except (OSError, ValueError):
        return "unchecked", f"Could not reach PyPI, so '{name}' could not be checked."
    if record is None:
        return "absent", f"There is no package called '{name}' on PyPI."

    info = record.get("info") or {}
    releases = [files for files in (record.get("releases") or {}).values() if files]
    uploads = [f["upload_time_iso_8601"] for files in releases for f in files]
    if not uploads:
        return "doubtful", f"'{name}' exists on PyPI but has no downloadable release."
    first = datetime.fromisoformat(min(uploads).replace("Z", "+00:00"))
    age = (datetime.now(timezone.utc) - first).days
    if age < _NEW_DAYS:
        return "doubtful", f"'{name}' first appeared on PyPI only {age} days ago."
    if len(releases) < 3 and not (info.get("home_page") or info.get("project_urls")):
        return "doubtful", f"'{name}' has no home page and only {len(releases)} release(s)."
    return "ok", f"A package called '{name}' exists on PyPI."


def _advice(reasoning: str, **extra: Any) -> dict[str, Any]:
    """A diagnosis that proposes nothing to run."""
    return {"action": "configure", "commands": [], "reasoning": reasoning, **extra}


def _install(package: str, reasoning: str, **extra: Any) -> dict[str, Any]:
    return {
        "action": "install",
        "package": package,
        "commands": [f"pip install {package}"],
        "reasoning": reasoning,
        **extra,
    }


def resolve_import(module_name: str, project_path: str = ".") -> dict[str, Any]:
    """Decide what, if anything, to install for a missing import."""
    parts = module_name.split(".")
    top = parts[0]

    if top == "pip":
        return _advice("This Python has no pip.", manual=["python3 -I -m ensurepip --upgrade"])
    if top == "distutils":
        return _install(
            "setuptools",
            "distutils was removed from Python in 3.12. setuptools provides a "
            "replacement; upgrading the package that imports distutils also helps.",
        )
    if top == "tkinter" or top == "_tkinter":
        return _advice(
            "tkinter is part of Python, but some systems package it separately. "
            "Nothing is installed with pip.",
            manual=["sudo apt install python3-tk        # Debian/Ubuntu",
                    "sudo dnf install python3-tkinter   # Fedora"],
        )
    if is_stdlib(top):
        return _advice(
            f"'{top}' belongs to Python's standard library, so there is nothing to "
            "install. Check which Python version is running; it may have been added "
            "or removed in that version."
        )

    mapped = any(".".join(parts[:n]) in IMPORT_TO_PACKAGE for n in range(1, len(parts) + 1))
    # their own file wins over any mapping
    own = is_local(top, project_path, python_only=mapped)
    for length in range(len(parts), 0, -1):
        key = ".".join(parts[:length])
        if key in IMPORT_TO_PACKAGE and not own:
            package = IMPORT_TO_PACKAGE[key]
            return _install(package, f"'import {key}' is provided by the package '{package}'.")

    if own or top.lower() in COMMON_LOCAL_NAMES:
        return _advice(
            f"'{top}' looks like one of your own files, not a package, so nothing is "
            "installed. Check that the file exists, and run from the project folder "
            "(or use python -m) so Python can find it."
        )
    if top in NAMESPACES:
        return _advice(
            f"Several different packages provide '{top}.*', so the right one cannot "
            f"be told from '{module_name}'. Check the library's documentation."
        )
    if top in WELL_KNOWN:
        return _install(top, f"'{top}' is not installed.")

    status, note = check_on_pypi(top)
    if status == "ok":
        return _install(
            top,
            f"{note} Shellock cannot tell whether it is the one your code means: "
            "check it before saying yes.",
            unverified=True,
        )
    if status == "doubtful":
        return _advice(
            f"{note} Shellock does not propose it. If you have checked that it is "
            "what you need, install it yourself.",
            manual=[f"pip install {top}"],
        )
    return _advice(f"{note} Nothing is proposed.")


# ── Answers from the AI, or stored from earlier ────────────────

NODE_BUILTINS = set(
    "assert async_hooks buffer child_process cluster console constants crypto dgram "
    "dns domain events fs http http2 https inspector module net os path perf_hooks "
    "process punycode querystring readline repl stream string_decoder sys timers "
    "tls trace_events tty url util v8 vm wasi worker_threads zlib".split()
)

_SHELL_CHARS = re.compile(r"[;&|`$\n\\]")
_REQUIREMENT = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)(\[[\w,.-]*\])?((?:[<>=!~]=?[\w.*+!,<>=~-]*)?)$")
_HARMLESS_FLAGS = {"-U", "--upgrade", "--legacy-peer-deps", "-D", "--save-dev", "-y"}
_NPM_NAME = re.compile(r"^(@[a-z0-9~-][a-z0-9._~-]*/)?[a-z0-9~-][a-z0-9._~-]*$", re.IGNORECASE)
# A version or tag, never a path, URL or "user/repo"
_NPM_VERSION = re.compile(r"[\w.^~*<>=+-]*")
# npm and pip read a word with one of these endings as a file to install
_ARCHIVES = (".tgz", ".tar", ".tar.gz", ".tar.bz2", ".tbz", ".tar.xz", ".txz", ".tlz",
             ".tar.lz", ".tar.lzma", ".zip", ".whl")
_EXTRA = re.compile(r"[\w.-]+")
_VERSION = re.compile(r"[\w.*+!,<>=~-]*")  # no space, "@", "/" or ":"
_PYTHON = re.compile(r"python(3(\.\d+)?)?")
# The only package commands taken from someone else: these verbs, then names
_VERBS = {
    "pip": {"install", "uninstall"},
    "npm": {"install", "i", "add", "uninstall"},
    "yarn": {"add", "remove"},
    "pnpm": {"install", "add", "remove"},
}
_MANAGERS = {"python": {"pip"}, "node": {"npm", "yarn", "pnpm"}}
# Taken only exactly as written here
_EXACT_NODE = (["npm", "init", "-y"], ["npm", "ci"], ["yarn", "install"])
_VENV_FOLDERS = {".venv", "venv", "env"}


def _canonical(name: str) -> str:
    """A name as PyPI compares it: case, and runs of "-", "_" and ".", aside."""
    return re.sub(r"[-_.]+", "-", name).lower()


_KNOWN_PYPI = {_canonical(n) for n in WELL_KNOWN | DESCRIBED | set(IMPORT_TO_PACKAGE.values())}


def bare_name(package: str, module: str) -> str:
    """The package's name without a version or extras written after it."""
    if module == "node":
        return re.sub(r"(?<!^)@.*", "", package)
    return re.split(r"[\[<>=!~]", package)[0].strip()


def is_known(package: str, module: str) -> bool:
    """Is this on a reviewed list? A version or extras may follow the name."""
    name = bare_name(package, module)
    if module == "node":
        return name in KNOWN_NPM  # npm names have case
    return _canonical(name) in _KNOWN_PYPI


def unverified_note(names: list[str], module: str) -> str:
    listed = ", ".join(f"'{n}'" for n in names)
    why = ("PyPI only says the name exists" if module == "python"
           else "npm names are not checked against the registry")
    return (f"Unverified: {listed} not on Shellock's list of known packages ({why}), "
            "so Shellock cannot tell whether it is what you need. Check before saying yes.")


def check_name(name: str, project_path: str) -> tuple[str | None, str]:
    """A package name someone else suggested: (name to use or None, why not)."""
    if not is_pip_name(name):
        return None, f"'{name}' is not a package name."
    if (name in IMPORT_TO_PACKAGE and name not in IMPORT_TO_PACKAGE.values()
            and not is_local(name, project_path, python_only=True)):
        return IMPORT_TO_PACKAGE[name], ""
    if is_known(name, "python"):
        return name, ""
    if is_stdlib(name):
        return None, f"'{name}' is part of Python's standard library."
    if name.lower() in COMMON_LOCAL_NAMES or is_local(name, project_path):
        return None, f"'{name}' looks like one of your own files."
    status, note = check_on_pypi(name)
    return (name, "") if status == "ok" else (None, note)


def is_pip_name(name: str) -> bool:
    """A plain registry name: not a path, a URL or an archive file."""
    return bool(_VALID_NAME.fullmatch(name)) and not name.lower().endswith(_ARCHIVES)


def is_npm_name(name: str) -> bool:
    """A plain registry name: not a path, a file or a "user/repo" shorthand."""
    return bool(_NPM_NAME.fullmatch(name)) and not (
        name.startswith(("-", "~")) or name.lower().endswith(_ARCHIVES))


def check_npm(word: str, project_path: str) -> tuple[str | None, str]:
    """A suggested ``name`` or ``name@version``: the word to use or None, and why not."""
    name, at, version = word[1:].partition("@")
    name = word[:1] + name
    if name in NODE_BUILTINS or name.lower() in COMMON_LOCAL_NAMES or is_local(name, project_path):
        return None, f"'{name}' is not a package to install."
    if (not is_npm_name(name) or not _NPM_VERSION.fullmatch(version)
            or version.lower().endswith(_ARCHIVES)):
        return None, f"'{word}' is not a plain npm package name."
    return name + at + version, ""


def _screen_command(
    command: str, module: str, project_path: str
) -> tuple[str | None, str, list[str]]:
    """The command rebuilt from checked parts, or None and the reason.

    The last item lists the packages it installs that are not on a known list.

    Anything that is not one of the shapes below is refused: making ./.venv,
    ./venv or ./env, ``npm init -y``, ``npm ci``, ``yarn install``, and a package
    manager installing or removing packages.
    """
    refused = f"Left out '{command}'."
    if _SHELL_CHARS.search(command):
        return None, refused, []
    try:
        words = shlex.split(command)
    except ValueError:
        return None, refused, []

    if module == "python" and words and _PYTHON.fullmatch(words[0]):
        if words[1:2] == ["-I"]:
            del words[1]
        if len(words) == 4 and words[1:3] == ["-m", "venv"] and words[3] in _VENV_FOLDERS:
            # -I: Python must not import "venv" from the project folder
            return join([words[0], "-I", *words[1:]]), "", []
        if words[1:3] == ["-m", "pip"]:
            words = ["pip", *words[3:]]
    if module == "python" and words and words[0] == "pip3":
        words[0] = "pip"  # only "pip" is turned into the environment's own
    if module == "node" and words in _EXACT_NODE:
        return join(words), "", []
    if (len(words) < 2 or words[0] not in _MANAGERS.get(module, ())
            or words[1] not in _VERBS[words[0]]):
        return None, refused, []

    if words[0] == "npm" and words[1] in {"i", "add"}:
        words[1] = "install"  # the spelling the allowlist knows
    removing = words[1] in {"uninstall", "remove"}
    checked, named, unverified = words[:2], 0, []
    for word in words[2:]:
        if word in _HARMLESS_FLAGS:
            checked.append(word)
            continue
        named += 1
        if removing:
            if not (is_npm_name if module == "node" else is_pip_name)(word):
                return None, refused, []
            checked.append(word)
        elif module == "node":
            checked_word, why = check_npm(word, project_path)
            if checked_word is None:
                return None, f"{refused} {why}", []
            checked.append(checked_word)
            if not is_known(word, module):
                unverified.append(re.sub(r"(?<!^)@.*", "", word))
        else:
            requirement = _REQUIREMENT.match(word)
            if not requirement:
                return None, refused, []
            name, why = check_name(requirement.group(1), project_path)
            if name is None:
                return None, f"{refused} {why}", []
            word = name + (requirement.group(2) or "") + requirement.group(3)
            if word.lower().endswith(_ARCHIVES):  # pip would read a file
                return None, refused, []
            checked.append(word)
            if not is_known(name, module):
                unverified.append(name)
    # A bare "npm install" installs what package.json lists; nothing else may be empty
    if not named and (removing or module != "node"):
        return None, refused, []
    return join(checked), "", unverified


def screen_fix(fix: dict[str, Any], module: str, project_path: str) -> dict[str, Any]:
    """A fix from the AI or from storage, with unchecked packages taken out."""
    commands = fix.get("commands") or []
    if isinstance(commands, str):
        commands = [commands]
    kept, notes, unverified = [], [], []
    for command in commands:
        checked, why, unknown = _screen_command(str(command).strip(), module, project_path)
        if checked:
            kept.append(checked)
            unverified += unknown
        else:
            notes.append(why)
    screened = {**fix, "commands": kept}
    if unverified:
        screened["unverified"] = True  # the default answer becomes no
        notes.append(unverified_note(unverified, module))
    reasoning = str(fix.get("reasoning") or "")
    notes = [note for note in notes if note not in reasoning]  # a replayed fix has them
    if notes:
        screened["reasoning"] = " ".join([reasoning] + notes).strip()
    return screened


def _close_up(requirement: str) -> str:
    """'>= 2.0, < 4' is a valid range: drop the spaces around its signs."""
    return re.sub(r"\s*([,<>=!~])\s*", r"\1", requirement).strip()


def screen_packages(
    specs: list[Any], project_path: str, module: str = "python"
) -> tuple[list[dict[str, Any]], list[str]]:
    """The same checks for the packages of an AI-written environment."""
    kept, notes = [], []
    for item in specs:
        item = dict(item) if isinstance(item, dict) else {"name": str(item)}
        if module == "node":
            word = str(item.get("name", "")).strip()
            if item.get("version"):
                word += f"@{item['version']}"
            checked, why = check_npm(word, project_path)
            if checked is None:
                notes.append(f"Left out '{word}'. {why}")
                continue
            name, _, version = checked[1:].partition("@")
            item.update(name=checked[:1] + name, version=version or None, extras=[])
            kept.append(item)
            continue
        if item.get("version"):
            item["version"] = _close_up(str(item["version"]))
        requirement = _REQUIREMENT.fullmatch(_close_up(str(item.get("name", ""))))
        plain = (requirement
                 and _VERSION.fullmatch(str(item.get("version") or ""))
                 and all(_EXTRA.fullmatch(str(e)) for e in item.get("extras") or []))
        name, why = (check_name(requirement.group(1), project_path) if plain
                     else (None, f"'{item.get('name')}' is not a plain package, version and extras."))
        if name is None:
            notes.append(f"Left out '{item.get('name')}'. {why}")
            continue
        written = name + (requirement.group(2) or "") + requirement.group(3)
        if (written + str(item.get("version") or "")).lower().endswith(_ARCHIVES):
            notes.append(f"Left out '{item.get('name')}'. pip would read it as a file.")
            continue
        item["name"] = written
        kept.append(item)
    return kept, notes
