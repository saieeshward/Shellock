# Shellock
Adaptive Terminal Environment Orchestrator

## Quick Start

```bash
# cd into the project
cd shellock

# Install in dev mode
pip install -e ".[dev]"

# Verify it works
shellock --help
shellock version
shellock modules
```

## Testing

```bash
# Run all tests (from the shellock/ project root)
pytest tests/ -v

# Run only core tests (schemas, dispatcher, fingerprinting)
pytest tests/test_core.py -v

# Run only module tests (Python + Node interface proof)
pytest tests/test_modules.py -v

# Run a specific test
pytest tests/test_modules.py::TestPythonModule::test_diagnose_module_not_found -v
```

## Try It Out

```bash
# Init an environment (will trigger onboarding on first run)
shellock init "python 3.11 fastapi project with black"

# List project history
shellock list

# Diagnose an error
shellock fix "ModuleNotFoundError: No module named 'fastapi'"

# See available modules
shellock modules

# View/set config
shellock config
shellock config llm_provider ollama

# Inspect the Shellock profile
shellock profile  # shows system/hardware info plus the active spec

# Dry run (shows what would happen, no execution)
shellock init "node react app with typescript" --dry-run

# Rollback the last action
shellock rollback
```

## What `init` installs

`init` installs the packages your description names, plus what a named framework
needs to run (for example `uvicorn` for FastAPI, `react-dom` for React). Other
ideas are listed as "Optional, not installed". A description that names no
package creates an empty environment. Names are recognised from a fixed list, so
check the plan (`--dry-run`) and add anything it missed.

A patch version such as 3.11.4 is met by an installed `python3.11`, and the plan
says so (Linux and macOS). If the Python version you ask for is missing,
Shellock uses `pyenv` or `uv` when one is already installed. Otherwise it says
how to get it and runs nothing. It does not install pyenv, uv or Node.js, and
never pipes a downloaded script into a shell. On Windows it uses `python`:
without one it runs nothing, and if that is another version the plan says so.

## What `fix` does

`fix` works in any folder. Outside a Shellock environment it explains the error
and prints the command for you to run. Inside one, it can run the command after
you approve it, using that environment's pip.

For a missing Python module:

- Well-known import names are translated (`cv2` to `opencv-python`, `yaml` to `pyyaml`).
- Standard-library modules are not installed.
- A name that matches a file or folder in your project, or a common one such as
  `utils` or `config`, is treated as your own code and nothing is proposed.
- Any other name is looked up on PyPI (only the package name is sent). If it is
  absent, very new, thinly published, or PyPI cannot be reached, no command is
  proposed. If it exists, you are told it is unverified and the default answer is no.

The same checks apply to package names suggested by an AI model or replayed from
an earlier fix. A command from either source is kept only if it installs or
removes packages (`pip`, `npm`, `yarn`, `pnpm`), is exactly `npm init -y`,
`npm ci` or `yarn install`, or makes `./.venv`, `./venv` or `./env`; anything else is left out and said so. From an AI-written `init` plan,
post-install hooks, environment variables and the environment path are left out.

For Node, built-in modules, relative paths, aliases and your own files are not
installed, and only plain registry names are accepted from an AI or a stored fix
(no `user/repo`, path, URL or archive file). npm names are not checked against the
registry, so one that is not on Shellock's short list is called unverified and the
default is no. An `init` plan with unverified AI-suggested names, or one that had
to leave a package out, also defaults to no, and `--yes` will not run it.

`fix` runs pip from the environment saved in `.shellock/spec.json`, which a
downloaded project can bring with it. Unless that environment is in
`~/.shellock/envs`, the default answer is no, `shellock info` does not list its
packages and `rollback` does not run its pip. This includes a project's own
`.venv`, since a later clone or pull can put other files there. `destroy` accepts only the
name of one environment.

`rollback` reads its commands from `.shellock/history.json`, so it runs only the
kinds Shellock stores: removing an environment, `pip uninstall` with such an
environment's pip, and `npm uninstall` (with no install scripts run). Anything else is shown and not run, and
the list is printed even with `--yes`. `--yes` removes only an environment that
`init` made for this project; for any other it still asks. An upgrade made by `fix` has no rollback,
and a rollback never uninstalls pip or a package that was there before the fix.

Commands that need administrator rights are shown, never run. Errors without a
built-in explanation are reported as not diagnosed.

## Cleanup

```bash
# Delete a specific environment
rm -rf ~/.shellock/envs/py-python-3-11

# Delete all Shellock environments
rm -rf ~/.shellock/envs/

# Delete a project's Shellock history
rm -rf .shellock/

# Full reset (removes all Shellock data — profile, config, envs, history)
rm -rf ~/.shellock/
```

## Uninstall

To completely remove Shellock from your system:

```bash
# 1. Uninstall the package (removes the `shellock` CLI command)
pip uninstall shellock

# 2. Remove all Shellock global data (profile, config, envs, history)
rm -rf ~/.shellock/

# 3. Remove local project data (if inside a project that used shellock)
rm -rf .shellock/
```

After these steps, `shellock` will no longer be available as a command and all stored environments, config, and history will be gone.

## Project Structure

```
shellock/                   # project root (git repo)
├── pyproject.toml          # packaging, CLI entry point, module entry points
├── tests/
│   ├── test_core.py        # schemas, dispatcher, fingerprinting
│   ├── test_modules.py     # both modules + interface proof
│   ├── test_packages.py    # import names, own files, PyPI checks
│   ├── test_init.py        # what init installs
│   ├── test_fix.py         # fix and init from the command line
│   ├── test_knowledge.py   # error explanations
│   ├── test_screen.py      # checks on AI and stored package names
│   ├── test_windows.py     # Windows command strings (platform set in the test)
│   └── test_markup.py      # brackets are shown as written
└── shellock_core/          # package source
    ├── cli.py              # CLI entry point (Typer)
    ├── module_base.py      # ShellockModule ABC — the interface all modules implement
    ├── core/
    │   ├── schemas.py      # Pydantic models (EnvSpec, Profile, History)
    │   ├── context.py      # OS/project/LLM detection
    │   ├── llm.py          # Ollama + litellm interface
    │   ├── dispatcher.py   # Command validation + execution
    │   ├── registry.py     # Audit trail + file locking
    │   ├── ui.py           # Rich terminal UI + plain fallback
    │   ├── module_loader.py# Module discovery
    │   └── onboarding.py   # First-run wizard
    └── modules/
        ├── python/         # Python ecosystem module
        │   ├── module.py
        │   ├── packages.py # import name to package name, and safety checks
        │   └── knowledge/errors.json
        └── node/           # Node ecosystem module
            ├── module.py
            └── knowledge/errors.json
```

## Environment Variables

| Variable | Effect |
|---|---|
| `SHELLOCK_PLAIN=1` | Disable Rich formatting (plain text output) |
