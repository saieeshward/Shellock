"""Registry — audit trail and project history management.

Handles reading/writing per-project history files and the global
user profile.  All state is human-readable JSON on disk.

File layout:
    ~/.shellock/
    ├── profile.json          # global user preferences
    ├── config.json           # shellock configuration
    └── knowledge/
        └── learned.json      # cross-project learned error patterns

    <project>/.shellock/
    ├── spec.json             # current active environment spec
    └── history.json          # ordered actions for this project
"""

from __future__ import annotations

import hashlib
import sys as _sys
if _sys.platform != "win32":
    import fcntl as _fcntl
else:
    _fcntl = None
import json
import logging
import re
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

import typer

from shellock_core.core import ui
from shellock_core.core.ui import visible
from shellock_core.core.schemas import (
    ActionEntry,
    ActionType,
    DiagnosisMethod,
    EnvSpec,
    ProjectHistory,
    ShelllockConfig,
    UserProfile,
)

logger = logging.getLogger(__name__)

SHELLOCK_HOME = Path.home() / ".shellock"
PROFILE_PATH = SHELLOCK_HOME / "profile.json"
CONFIG_PATH = SHELLOCK_HOME / "config.json"
LEARNED_FIXES_PATH = SHELLOCK_HOME / "knowledge" / "learned_fixes.json"


def ensure_shellock_home() -> Path:
    """Create ~/.shellock/ if it doesn't exist."""
    SHELLOCK_HOME.mkdir(parents=True, exist_ok=True)
    (SHELLOCK_HOME / "knowledge").mkdir(exist_ok=True)
    return SHELLOCK_HOME


def ensure_project_dir(project_path: str) -> Path:
    """Create <project>/.shellock/ if it doesn't exist."""
    shellock_dir = Path(project_path) / ".shellock"
    if shellock_dir.is_symlink() and not _is_shellock_home(shellock_dir):
        _drop_link(shellock_dir)
    shellock_dir.mkdir(parents=True, exist_ok=True)
    return shellock_dir


# A downloaded project can ship links in .shellock that lead anywhere. They are
# never read or written through.


def _is_shellock_home(folder: Path) -> bool:
    """Run from the home folder, a project's .shellock is Shellock's own."""
    return (folder.name == SHELLOCK_HOME.name
            and folder.parent.resolve() == SHELLOCK_HOME.parent.resolve())


def _linked(path: Path) -> bool:
    """Is this file of a project's .shellock a link, or behind one?"""
    if _is_shellock_home(path.parent):
        return False
    return path.parent.is_symlink() or path.is_symlink()


def _drop_link(path: Path) -> None:
    logger.warning("%s is a link, so it was not followed; replacing it", visible(path))
    path.unlink()


def _project_file(project_path: str, name: str) -> Path:
    """Where to write a file of the project's .shellock: never through a link."""
    path = ensure_project_dir(project_path) / name
    if path.is_symlink() and not _is_shellock_home(path.parent):
        _drop_link(path)
    return path


# ── Profile ─────────────────────────────────────────────────────


def load_profile() -> UserProfile:
    """Load the global user profile, creating a default if missing."""
    ensure_shellock_home()
    if PROFILE_PATH.exists():
        try:
            data = json.loads(PROFILE_PATH.read_text())
            return UserProfile.model_validate(data)
        except (json.JSONDecodeError, Exception) as e:
            logger.warning("Corrupted profile.json: %s — backing up and starting fresh", e)
            _backup_corrupted(PROFILE_PATH)
    return UserProfile()


def save_profile(profile: UserProfile) -> None:
    """Save the global user profile."""
    ensure_shellock_home()
    profile.last_updated = datetime.now()
    _write_json(PROFILE_PATH, profile.model_dump(mode="json"))


# ── Config ──────────────────────────────────────────────────────


def load_config() -> ShelllockConfig:
    """Load Shellock configuration."""
    ensure_shellock_home()
    if CONFIG_PATH.exists():
        try:
            data = json.loads(CONFIG_PATH.read_text())
            return ShelllockConfig.model_validate(data)
        except (json.JSONDecodeError, Exception) as e:
            logger.warning("Corrupted config.json: %s — backing up and starting fresh", e)
            _backup_corrupted(CONFIG_PATH)
    return ShelllockConfig()


def save_config(config: ShelllockConfig) -> None:
    """Save Shellock configuration."""
    ensure_shellock_home()
    _write_json(CONFIG_PATH, config.model_dump(mode="json"))


# ── Project history ─────────────────────────────────────────────


def load_history(project_path: str) -> ProjectHistory:
    """Load the project's action history."""
    history_file = Path(project_path) / ".shellock" / "history.json"
    if history_file.exists() and not _linked(history_file):
        try:
            data = json.loads(history_file.read_text())
            return ProjectHistory.model_validate(data)
        except (json.JSONDecodeError, Exception) as e:
            logger.warning("Corrupted history.json: %s — backing up and starting fresh",
                           visible(e))
            _backup_corrupted(history_file)
    return ProjectHistory(project=str(Path(project_path).resolve()))


def save_history(project_path: str, history: ProjectHistory) -> None:
    """Save the project's action history with file locking."""
    history_file = _project_file(project_path, "history.json")
    _write_json(history_file, history.model_dump(mode="json"))


def record_action(
    project_path: str,
    action_type: ActionType,
    spec: dict[str, Any] | None = None,
    commands_run: list[str] | None = None,
    rollback_commands: list[str] | None = None,
    result: str = "success",
    failed_stderr: str | None = None,
    trigger_error: str | None = None,
    error_fingerprint: str | None = None,
    fix_applied: dict[str, Any] | None = None,
    caused_by: str | None = None,
    diagnosis_method: DiagnosisMethod | None = None,
    undoes: str | None = None,
) -> str:
    """Record an action in the project history. Returns the action ID."""
    history = load_history(project_path)

    action_id = f"act-{uuid.uuid4().hex[:6]}"
    entry = ActionEntry(
        id=action_id,
        type=action_type,
        spec=spec,
        commands_run=commands_run or [],
        rollback_commands=rollback_commands or [],
        result=result,
        failed_stderr=failed_stderr,
        trigger_error=trigger_error,
        error_fingerprint=error_fingerprint,
        fix_applied=fix_applied,
        caused_by=caused_by,
        diagnosis_method=diagnosis_method,
        undoes=undoes,
    )

    history.actions.append(entry)

    # Update error frequency tracking
    if error_fingerprint and trigger_error:
        _update_error_frequency(history, error_fingerprint, trigger_error, fix_applied)

    # Compact if needed
    if len(history.actions) > 200:
        _compact_history(project_path, history)

    save_history(project_path, history)
    return action_id


def get_recent_actions(project_path: str, n: int = 5) -> list[dict[str, Any]]:
    """Get the last N actions for LLM context."""
    history = load_history(project_path)
    recent = history.actions[-n:]
    return [a.model_dump(mode="json") for a in recent]


def check_cascading_error(
    project_path: str,
    error_fingerprint: str,
    window_minutes: int = 10,
) -> str | None:
    """Check if this error was likely caused by a recent fix.

    Returns the causing action ID, or None.
    """
    history = load_history(project_path)
    now = datetime.now()

    # Look at recent fix actions
    for action in reversed(history.actions[-10:]):
        if action.type != ActionType.FIX:
            continue
        age = (now - action.timestamp).total_seconds() / 60
        if age <= window_minutes:
            return action.id

    return None


# ── Spec management ─────────────────────────────────────────────


def save_spec(project_path: str, spec: EnvSpec) -> None:
    """Save the active environment spec."""
    spec_file = _project_file(project_path, "spec.json")
    _write_json(spec_file, spec.model_dump(mode="json"))


def load_spec(project_path: str) -> EnvSpec | None:
    """Load the active environment spec, if any."""
    spec_file = Path(project_path) / ".shellock" / "spec.json"
    if spec_file.exists() and not _linked(spec_file):
        try:
            return EnvSpec.model_validate(json.loads(spec_file.read_text()))
        except ValueError as error:  # its text quotes the file
            ui.show_error(f".shellock/spec.json cannot be read: {visible(error)}")
            raise typer.Exit(1) from None
    return None


def remove_spec(project_path: str) -> None:
    """Remove the saved spec; never one behind a linked .shellock."""
    spec_file = Path(project_path) / ".shellock" / "spec.json"
    behind_link = spec_file.parent.is_symlink() and not _is_shellock_home(spec_file.parent)
    if not behind_link:
        spec_file.unlink(missing_ok=True)


# ── Which environments were made for this project ──────────────


def owner_numbers(project_path: str) -> list[str]:
    numbers = Path(project_path) / ".shellock" / "owners"
    if _linked(numbers):
        return []
    try:
        return numbers.read_text(errors="replace").split()
    except OSError:
        return []


def add_owner_number(project_path: str, number: str) -> None:
    numbers = _project_file(project_path, "owners")
    with open(numbers, "a") as file:
        file.write(number + "\n")
    ignore = numbers.with_name(".gitignore")  # it is this machine's alone
    if not ignore.is_symlink() and not ignore.exists():
        ignore.write_text("owners\n")


# ── Learned fixes (cross-project knowledge base) ───────────────


def load_learned_fixes() -> dict[str, Any]:
    """Load the global learned fixes knowledge base."""
    ensure_shellock_home()
    if LEARNED_FIXES_PATH.exists():
        try:
            return json.loads(LEARNED_FIXES_PATH.read_text())
        except (json.JSONDecodeError, Exception) as e:
            logger.warning("Corrupted learned_fixes.json: %s — starting fresh", e)
    return {}


def lookup_learned_fix(fingerprint: str) -> dict[str, Any] | None:
    """Return a previously learned fix for this error fingerprint, or None."""
    fixes = load_learned_fixes()
    entry = fixes.get(fingerprint)
    return entry["fix"] if entry else None


def save_learned_fix(fingerprint: str, fix: dict[str, Any], error_pattern: str) -> None:
    """Record a successful fix in the global knowledge base."""
    fixes = load_learned_fixes()
    existing = fixes.get(fingerprint, {})
    fixes[fingerprint] = {
        "fix": fix,
        "error_pattern": error_pattern[:120],
        "learned_at": existing.get("learned_at") or datetime.now().isoformat(),
        "last_used": datetime.now().isoformat(),
        "success_count": existing.get("success_count", 0) + 1,
    }
    _write_json(LEARNED_FIXES_PATH, fixes)


# ── Error fingerprinting ───────────────────────────────────────


def fingerprint_error(stderr: str) -> str:
    """Generate a stable fingerprint for an error.

    Strips variable parts (line numbers, timestamps, file paths)
    so the same root error always produces the same fingerprint.
    """
    normalized = stderr.strip()
    # Strip line numbers
    normalized = re.sub(r"line \d+", "line N", normalized)
    # Strip file paths (Unix and Windows)
    normalized = re.sub(r"/[\w/\-.]+/", "/.../", normalized)
    normalized = re.sub(r"[A-Za-z]:\\[\w\\\-. ]+\\", r"...\\", normalized)
    # Strip timestamps
    normalized = re.sub(r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}", "TIMESTAMP", normalized)
    # Extract core error class if present
    error_match = re.search(r"(\w+Error|\w+Exception|\w+Warning):\s*(.+?)$", normalized, re.MULTILINE)
    if error_match:
        normalized = f"{error_match.group(1)}: {error_match.group(2)}"

    return hashlib.md5(normalized.encode()).hexdigest()[:8]


# ── Snapshots ──────────────────────────────────────────────────


def save_snapshot(env_path: str, label: str = "pre-fix") -> Path | None:
    """Save a snapshot of the environment's installed packages before a fix."""
    import shutil

    from shellock_core.core import programs

    env = Path(env_path)
    if not env.is_dir():
        return None

    # Disk space guard: warn if less than 500MB free
    try:
        stat = shutil.disk_usage(str(SHELLOCK_HOME))
        free_mb = stat.free / (1024 * 1024)
        if free_mb < 500:
            logger.warning("Low disk space: %.0fMB free. Pruning old snapshots.", free_mb)
            _prune_old_snapshots(30)  # prune snapshots older than 30 days
    except Exception:
        pass

    snapshots_dir = SHELLOCK_HOME / "snapshots" / env.name
    snapshots_dir.mkdir(parents=True, exist_ok=True)

    ts = datetime.now().strftime("%Y%m%d-%H%M%S")
    snap_file = snapshots_dir / f"{label}-{ts}.json"

    snapshot: dict[str, Any] = {"timestamp": ts, "label": label, "env": str(env)}

    # Try pip freeze
    pip_path = env / "bin" / "pip"
    if not pip_path.exists():
        pip_path = env / "Scripts" / "pip.exe"
    if pip_path.exists():
        try:
            result = programs.run(
                [str(pip_path), "freeze"],
                capture_output=True, text=True, timeout=15,
            )
            if result.returncode == 0:
                snapshot["pip_freeze"] = result.stdout.strip().split("\n")
        except Exception:
            pass

    # Try npm ls
    pkg_json = env / "package.json"
    if pkg_json.exists():
        try:
            result = programs.run(
                ["npm", "ls", "--json", "--depth=0"],
                capture_output=True, text=True, timeout=15, cwd=str(env),
            )
            if result.returncode == 0:
                snapshot["npm_ls"] = json.loads(result.stdout)
        except Exception:
            pass

    _write_json(snap_file, snapshot)
    return snap_file


# ── Lock files ─────────────────────────────────────────────────


def write_lock_file(env_path: str, module_name: str) -> Path | None:
    """Write a lock file capturing exact installed versions."""
    from shellock_core.core import programs

    env = Path(env_path)
    if not env.is_dir():
        return None

    lock_file = env / "shellock.lock"
    lock_data: dict[str, Any] = {
        "locked_at": datetime.now().isoformat(),
        "module": module_name,
        "packages": {},
    }

    if module_name == "python":
        pip_path = env / "bin" / "pip"
        if not pip_path.exists():
            pip_path = env / "Scripts" / "pip.exe"
        if pip_path.exists():
            try:
                result = programs.run(
                    [str(pip_path), "freeze"],
                    capture_output=True, text=True, timeout=15,
                )
                if result.returncode == 0:
                    for line in result.stdout.strip().split("\n"):
                        if "==" in line:
                            name, ver = line.split("==", 1)
                            lock_data["packages"][name] = ver
            except Exception:
                pass
    elif module_name == "node":
        try:
            result = programs.run(
                ["npm", "ls", "--json", "--depth=0"],
                capture_output=True, text=True, timeout=15, cwd=str(env),
            )
            if result.returncode == 0:
                data = json.loads(result.stdout)
                for name, info in data.get("dependencies", {}).items():
                    lock_data["packages"][name] = info.get("version", "unknown")
        except Exception:
            pass

    _write_json(lock_file, lock_data)
    return lock_file


# ── Security scanning ──────────────────────────────────────────


def run_security_scan(env_path: str, module_name: str) -> dict[str, Any]:
    """Run pip-audit or npm audit and return results."""
    from shellock_core.core import programs
    from shellock_core.core.programs import find_program

    results: dict[str, Any] = {"scanned": False, "vulnerabilities": [], "tool": None}

    if module_name == "python":
        pip_path = Path(env_path) / "bin" / "pip"
        if not pip_path.exists():
            pip_path = Path(env_path) / "Scripts" / "pip.exe"

        # Try pip-audit first
        if find_program("pip-audit"):
            results["tool"] = "pip-audit"
            try:
                result = programs.run(
                    ["pip-audit", "--format=json", f"--python={pip_path.parent / 'python'}"],
                    capture_output=True, text=True, timeout=60,
                )
                results["scanned"] = True
                if result.returncode != 0 and result.stdout:
                    vulns = json.loads(result.stdout)
                    results["vulnerabilities"] = vulns
            except Exception:
                pass
        else:
            # Fallback: pip check for broken deps
            results["tool"] = "pip-check"
            try:
                result = programs.run(
                    [str(pip_path), "check"],
                    capture_output=True, text=True, timeout=30,
                )
                results["scanned"] = True
                if result.returncode != 0:
                    results["vulnerabilities"] = [{"issue": line} for line in result.stdout.strip().split("\n") if line]
            except Exception:
                pass

    elif module_name == "node":
        results["tool"] = "npm-audit"
        try:
            result = programs.run(
                ["npm", "audit", "--json"],
                capture_output=True, text=True, timeout=60,
                cwd=env_path,
            )
            results["scanned"] = True
            if result.stdout:
                audit_data = json.loads(result.stdout)
                vulns = audit_data.get("vulnerabilities", {})
                results["vulnerabilities"] = [
                    {"name": name, "severity": info.get("severity", "unknown")}
                    for name, info in vulns.items()
                ]
        except Exception:
            pass

    return results


# ── Private helpers ─────────────────────────────────────────────


def _prune_old_snapshots(max_age_days: int = 30) -> int:
    """Remove snapshots older than max_age_days. Returns count of pruned files."""
    snapshots_dir = SHELLOCK_HOME / "snapshots"
    if not snapshots_dir.is_dir():
        return 0
    pruned = 0
    now = datetime.now()
    for snap_file in snapshots_dir.rglob("*.json"):
        try:
            age_days = (now - datetime.fromtimestamp(snap_file.stat().st_mtime)).days
            if age_days > max_age_days:
                snap_file.unlink()
                pruned += 1
        except Exception:
            pass
    if pruned:
        logger.info("Pruned %d old snapshots (>%d days)", pruned, max_age_days)
    return pruned


def _backup_corrupted(path: Path) -> None:
    """Back up a corrupted file to <filename>.bak and remove the original."""
    bak = path.with_suffix(path.suffix + ".bak")
    try:
        import shutil
        if bak.is_symlink():  # copy2 would write what it copies wherever it leads
            bak.unlink()
        shutil.copy2(path, bak)
        path.unlink()
        logger.info("Backed up corrupted %s to %s", path.name, bak.name)
    except Exception as e:
        logger.error("Failed to backup corrupted file: %s", e)


def _update_error_frequency(
    history: ProjectHistory,
    fingerprint: str,
    error_text: str,
    fix_applied: dict[str, Any] | None,
) -> None:
    """Track how often an error occurs and which fixes work."""
    if fingerprint not in history.error_frequency:
        history.error_frequency[fingerprint] = {
            "pattern": error_text[:100],
            "count": 0,
            "fixes_attempted": [],
            "fixes_that_worked": [],
        }

    entry = history.error_frequency[fingerprint]
    entry["count"] += 1

    if fix_applied:
        fix_summary = json.dumps(fix_applied, sort_keys=True)
        if fix_summary not in entry["fixes_attempted"]:
            entry["fixes_attempted"].append(fix_summary)


def _compact_history(project_path: str, history: ProjectHistory) -> None:
    """Archive old entries, keeping only the last 100."""
    archive_path = Path(project_path) / ".shellock" / "history.archive.json"

    # Load existing archive
    archive = []
    if archive_path.exists() and not _linked(archive_path):
        archive = json.loads(archive_path.read_text())

    # Move old entries to archive
    to_archive = history.actions[:-100]
    archive.extend([a.model_dump(mode="json") for a in to_archive])
    _write_json(_project_file(project_path, "history.archive.json"), archive)

    # Keep only recent entries
    history.actions = history.actions[-100:]
    history.compacted_at = datetime.now()

    logger.info("Compacted history: archived %d entries", len(to_archive))


def _write_json(path: Path, data: Any) -> None:
    """Write JSON with file locking for concurrency safety (Unix) or simple write (Windows)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    content = json.dumps(data, indent=2, default=str) + "\n"

    if _fcntl is not None:
        with open(path, "w") as f:
            try:
                _fcntl.flock(f.fileno(), _fcntl.LOCK_EX | _fcntl.LOCK_NB)
                f.write(content)
                _fcntl.flock(f.fileno(), _fcntl.LOCK_UN)
            except BlockingIOError:
                import time
                for _ in range(50):
                    time.sleep(0.1)
                    try:
                        _fcntl.flock(f.fileno(), _fcntl.LOCK_EX | _fcntl.LOCK_NB)
                        f.write(content)
                        _fcntl.flock(f.fileno(), _fcntl.LOCK_UN)
                        return
                    except BlockingIOError:
                        continue
                logger.error("Could not acquire lock on %s after 5s", path)
                raise
    else:
        # Windows: no file locking (single-user CLI, low concurrency risk)
        path.write_text(content)
