"""Git repository and git notes operations via subprocess."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Final, Protocol

from pydantic import ValidationError

from teststamp.errors import GitCommandError, StampFormatError
from teststamp.models import NoteEnvelope

GIT_TIMEOUT_SECONDS: Final[float] = 30.0
GIT_NETWORK_TIMEOUT_SECONDS: Final[float] = 120.0
_IGNORED_UNTRACKED_PARTS: Final[frozenset[str]] = frozenset(
    {"__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache"}
)
_IGNORED_UNTRACKED_SUFFIXES: Final[tuple[str, ...]] = (".pyc", ".pyo")


class GitClient(Protocol):
    """Abstract interface for repository inspection and git notes persistence."""

    def get_repo_root(self) -> Path:
        """Return the top-level directory of the git repository."""
        ...

    def get_head_commit(self) -> str:
        """Return the full SHA of HEAD."""
        ...

    def get_tree_hash(self, commit: str = "HEAD") -> str:
        """Return the git tree hash for the given commit."""
        ...

    def find_current_branch(self) -> str | None:
        """Return the current checked-out branch name, or None if detached HEAD."""
        ...

    def is_worktree_clean(self) -> bool:
        """Return True if there are no staged, unstaged, or untracked changes."""
        ...

    def find_note_envelope(self, notes_ref: str, commit: str = "HEAD") -> NoteEnvelope | None:
        """Read and validate the NoteEnvelope attached to commit, or None if absent."""
        ...

    def write_note_envelope(
        self,
        notes_ref: str,
        envelope: NoteEnvelope,
        commit: str = "HEAD",
    ) -> None:
        """Write a NoteEnvelope onto commit under notes_ref."""
        ...

    def push_notes(self, remote: str, notes_ref: str) -> None:
        """Push notes_ref to the given git remote."""
        ...

    def fetch_notes(self, remote: str, notes_ref: str) -> bool:
        """Fetch notes_ref from remote. Return True if fetched, False if remote ref absent."""
        ...

    def configure_notes_refspec(self, remote: str, notes_ref: str) -> None:
        """Add fetch/push refspecs so git syncs notes_ref automatically."""
        ...

    def find_config_value(self, key: str) -> str | None:
        """Return a git config value if set, otherwise None."""
        ...


class SubprocessGitClient:
    """GitClient implementation backed by the system git binary."""

    def __init__(self, cwd: Path) -> None:
        self._cwd = cwd

    def _run(
        self,
        *args: str,
        timeout: float = GIT_TIMEOUT_SECONDS,
        check: bool = True,
    ) -> subprocess.CompletedProcess[str]:
        cmd = ("git", *args)
        try:
            proc = subprocess.run(
                cmd,
                cwd=self._cwd,
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise GitCommandError(cmd, -1, str(exc)) from exc
        if check and proc.returncode != 0:
            raise GitCommandError(cmd, proc.returncode, proc.stderr)
        return proc

    def get_repo_root(self) -> Path:
        proc = self._run("rev-parse", "--show-toplevel")
        return Path(proc.stdout.strip()).resolve()

    def get_head_commit(self) -> str:
        proc = self._run("rev-parse", "HEAD")
        return proc.stdout.strip()

    def get_tree_hash(self, commit: str = "HEAD") -> str:
        proc = self._run("rev-parse", f"{commit}^{{tree}}")
        return proc.stdout.strip()

    def find_current_branch(self) -> str | None:
        proc = self._run("symbolic-ref", "--short", "HEAD", check=False)
        if proc.returncode != 0:
            return None
        name = proc.stdout.strip()
        return name if name else None

    def is_worktree_clean(self) -> bool:
        proc = self._run("status", "--porcelain", "-uall")
        for line in proc.stdout.splitlines():
            if not line:
                continue
            if not line.startswith("?? "):
                return False
            rel_path = Path(line[3:].strip().strip('"'))
            if not _is_ignored_runtime_artifact(rel_path):
                return False
        return True

    def find_note_envelope(self, notes_ref: str, commit: str = "HEAD") -> NoteEnvelope | None:
        proc = self._run("notes", f"--ref={notes_ref}", "show", commit, check=False)
        if proc.returncode != 0:
            if _is_missing_note_error(proc.stderr):
                return None
            raise GitCommandError(
                ("git", "notes", f"--ref={notes_ref}", "show", commit),
                proc.returncode,
                proc.stderr,
            )
        raw = proc.stdout.strip()
        if not raw:
            return None
        try:
            return NoteEnvelope.model_validate_json(raw)
        except ValidationError as exc:
            raise StampFormatError(f"Malformed teststamp git note on {commit}: {exc}") from exc

    def write_note_envelope(
        self,
        notes_ref: str,
        envelope: NoteEnvelope,
        commit: str = "HEAD",
    ) -> None:
        payload = envelope.model_dump_json(indent=2)
        self._run("notes", f"--ref={notes_ref}", "add", "-f", "-m", payload, commit)

    def push_notes(self, remote: str, notes_ref: str) -> None:
        self._run("push", remote, notes_ref, timeout=GIT_NETWORK_TIMEOUT_SECONDS)

    def fetch_notes(self, remote: str, notes_ref: str) -> bool:
        refspec = f"+{notes_ref}:{notes_ref}"
        proc = self._run(
            "fetch",
            "--no-tags",
            remote,
            refspec,
            timeout=GIT_NETWORK_TIMEOUT_SECONDS,
            check=False,
        )
        if proc.returncode == 0:
            return True
        if _is_missing_remote_ref_error(proc.stderr):
            return False
        raise GitCommandError(
            ("git", "fetch", "--no-tags", remote, refspec),
            proc.returncode,
            proc.stderr,
        )

    def configure_notes_refspec(self, remote: str, notes_ref: str) -> None:
        fetch_spec = f"+{notes_ref}:{notes_ref}"
        push_spec = f"{notes_ref}:{notes_ref}"
        self._ensure_config_value(f"remote.{remote}.fetch", fetch_spec)
        self._ensure_config_value(f"remote.{remote}.push", push_spec)

    def _ensure_config_value(self, key: str, value: str) -> None:
        proc = self._run("config", "--get-all", key, check=False)
        existing = {line.strip() for line in proc.stdout.splitlines() if line.strip()}
        if value not in existing:
            self._run("config", "--add", key, value)

    def find_config_value(self, key: str) -> str | None:
        proc = self._run("config", "--get", key, check=False)
        if proc.returncode != 0:
            return None
        value = proc.stdout.strip()
        return value if value else None


def _is_ignored_runtime_artifact(rel_path: Path) -> bool:
    if any(part in _IGNORED_UNTRACKED_PARTS for part in rel_path.parts):
        return True
    return rel_path.suffix in _IGNORED_UNTRACKED_SUFFIXES


def _is_missing_note_error(stderr: str) -> bool:
    lowered = stderr.lower()
    return "no note found" in lowered or "error: no note" in lowered


def _is_missing_remote_ref_error(stderr: str) -> bool:
    lowered = stderr.lower()
    return (
        "couldn't find remote ref" in lowered
        or "could not find remote ref" in lowered
        or "no such ref was fetched" in lowered
    )
