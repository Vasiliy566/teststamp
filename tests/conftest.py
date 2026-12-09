"""Shared fixtures for temporary git repositories and bare remotes."""

from __future__ import annotations

import subprocess
from dataclasses import dataclass
from pathlib import Path

import pytest


@dataclass(frozen=True)
class TempGitRepo:
    """Helper wrapping a temporary git repository on disk."""

    path: Path

    def git(self, *args: str) -> str:
        """Run a git command inside the temporary repo and return stdout."""
        proc = subprocess.run(
            ("git", *args),
            cwd=self.path,
            capture_output=True,
            text=True,
            check=True,
        )
        return proc.stdout.strip()

    def write(self, rel_path: str, content: str) -> Path:
        """Write a file relative to the repo root."""
        target = self.path / rel_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        return target

    def commit_all(self, message: str) -> str:
        """Stage all files, commit, and return the new HEAD SHA."""
        self.git("add", "-A")
        self.git("commit", "-m", message)
        return self.git("rev-parse", "HEAD")


def create_temp_repo(path: Path, *, branch: str = "feature/demo") -> TempGitRepo:
    """Initialize a clean git repo at path with an initial commit."""
    path.mkdir(parents=True, exist_ok=True)
    repo = TempGitRepo(path=path)
    repo.git("init", "-b", branch)
    repo.git("config", "user.name", "Test User")
    repo.git("config", "user.email", "test@example.com")
    repo.write("README.md", "# demo\n")
    repo.commit_all("initial commit")
    return repo


@pytest.fixture
def git_repo(tmp_path: Path) -> TempGitRepo:
    """Provide a fresh temporary git repository on branch feature/demo."""
    return create_temp_repo(tmp_path / "repo")


@pytest.fixture
def git_repo_with_remote(tmp_path: Path) -> tuple[TempGitRepo, Path]:
    """Provide a temporary git repository wired to a local bare remote."""
    bare = tmp_path / "remote.git"
    subprocess.run(
        ("git", "init", "--bare", str(bare)),
        capture_output=True,
        text=True,
        check=True,
    )
    repo = create_temp_repo(tmp_path / "local")
    repo.git("remote", "add", "origin", str(bare))
    repo.git("push", "-u", "origin", "feature/demo")
    return repo, bare
