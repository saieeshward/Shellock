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

When `uv` makes the environment it runs with `--no-config`, so a project's
`uv.toml` cannot choose where pip comes from. Your own `uv.toml` is skipped for
that one command too; `UV_*` variables still apply.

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

## Projects you did not write

A downloaded project can bring hostile files: a `.shellock` folder, a `.venv`,
`.npmrc`, links, or programs with familiar names. What Shellock does about that:

- `fix` runs pip from the environment saved in `.shellock/spec.json`. Unless
  `init` made that environment for this project, the default answer is no. One
  outside `~/.shellock/envs` (a project's own `.venv` too) is also left alone by
  `shellock info`, which does not list its packages, and by `rollback`.
- `fix` never makes an environment over a folder that is already there: files
  inside it could run. Delete it first, if you did not make it.
- `fix` defaults to no before any `npm`, `yarn` or `pnpm` command. These run
  the project's scripts and obey its `.npmrc`.
- `--yes` never approves running `npm` on a project's files. `rollback --yes`
  asks before any npm command. `init --yes` asks where this folder (even if it
  is your home folder), or one above it below your home folder, has `.npmrc`,
  `package.json`, a lock file or `node_modules`, and stops if nobody answers. Without `--yes`, the plan in such
  a folder defaults to no.
- Where a project has an `.npmrc`, Shellock overrides its `git`, `script-shell`,
  `node-options` and `global` settings. Your own settings of these in `~/.npmrc`
  are not used there either; the same ones set as `npm_config_...` variables are.
  This does not make a `.npmrc` safe after a yes (see below). `npm init` never
  loads an `init-module` or creates a workspace.
- `generate` refuses a saved package or variable that could add a line to the
  file, and writes only inside the project, never through a link.
- Shellock does not write through a link: not its own files in `.shellock`, and
  npm is not run where `package.json`, a lock file or a folder inside
  `node_modules` is a link that npm would follow. npm can work in a folder above
  the one you are in, so those are checked too, all the way up as npm looks
  (your home folder and above it as well), even where npm would not have used
  them.
- On Windows, programs are never taken from the project folder, and a saved
  network path (`\\server\...`) is not even looked at.
- `destroy` accepts only the name of one environment.

These are not covered:

- The link check is for npm's files: it does not look at `pnpm-lock.yaml`, or
  at the `node_modules` of the other packages in a workspace.
- Installing packages runs their code. After you say yes to npm in a project,
  this still happens: the install scripts of the new packages and of everything
  `package.json` already lists (local and git ones too), and the project's own
  `dependencies`, `predependencies` and `postdependencies` scripts, run; npm fetches from the servers its `.npmrc` names and
  can send them your environment variables; and it can set where npm keeps its
  cache and logs, also outside the project. Read `.npmrc` and `package.json` in a
  project you do not know.
- After a yes, treat the project's `.npmrc` as able to run code. Building a
  native package reads it: `python`, `make` or `nodedir` there runs the
  project's files. In a git dependency, another spelling (`Script-Shell`,
  `Node-Options`) gets past the override above.
- Your own `PYTHONPATH` can let a project's code run as soon as you type
  `shellock` in it. An empty or relative entry (as
  `export PYTHONPATH=$PYTHONPATH:/x` leaves when it was unset) means "the current
  folder". Python then takes files there before the installed ones: a
  `sitecustomize.py`, an `re.py`, or a whole `shellock_core` folder. Shellock
  cannot prevent this from inside, because they run before or instead of its
  code. `echo "$PYTHONPATH"` shows whether you have one: look for a colon at the
  start or end, two in a row, or a path that does not start with `/`.

`rollback` reads its commands from `.shellock/history.json`, so it runs only the
kinds Shellock stores: removing an environment, `pip uninstall` with such an
environment's pip, and `npm uninstall` (with no install scripts run). Anything else is shown and not run, and
the list is printed even with `--yes`. `--yes` changes only an environment that
`init` made for this project, and never runs `npm`; otherwise it still asks. An
upgrade made by `fix` has no rollback, and a rollback never uninstalls pip or a
package that was there before the fix. `init` notes the project in the
environment and in `.shellock/owners`; if either is lost, or the environment is
older than that note, Shellock asks.

`rollback` without an ID takes the latest action that has not already been fully
undone, so once that is done, running it again goes one further back. If the
latest cannot be fully undone (it has no stored commands, as after an upgrade,
or one of them was not run or failed), every plain `rollback` stays on it: it
says so and names the ID of the action before it, which you can roll back by ID.
An action already rolled back is not run again. Rolling back an older action by
its ID leaves `spec.json` alone if a later action, still in place, set it; if
that would leave `spec.json` naming an environment the rollback removes,
Shellock says so first and asks, also with `--yes`. `init` exits with status 1
if a command fails.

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
│   ├── test_saved_files.py # hostile saved files
│   ├── test_real_runs.py   # the real runner against planted programs
│   ├── test_second_review.py # real venv, npm, uv and links
│   ├── test_left_open.py   # init and npm, generate, the lock file
│   └── test_markup.py      # brackets are shown as written
└── shellock_core/          # package source
    ├── cli.py              # CLI entry point (Typer)
    ├── module_base.py      # ShellockModule ABC — the interface all modules implement
    ├── core/
    │   ├── schemas.py      # Pydantic models (EnvSpec, Profile, History)
    │   ├── context.py      # OS/project/LLM detection
    │   ├── llm.py          # Ollama + litellm interface
    │   ├── dispatcher.py   # Command validation + execution
    │   ├── programs.py     # Running outside programs, never the project's
    │   ├── environments.py # Shellock's environments, and links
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
