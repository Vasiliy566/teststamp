"""Integration tests for SubprocessGitClient against real git repositories."""

from __future__ import annotations

import subprocess
from datetime import UTC, datetime
from pathlib import Path

import pytest
from tests.conftest import TempGitRepo

from teststamp.errors import StampFormatError
from teststamp.git_ops import SubprocessGitClient
from teststamp.models import DEFAULT_NOTES_REF, EnvironmentSnapshot, NoteEnvelope, StampRecord


def _sample_record(commit_sha: str, tree_hash: str, suite_id: str = "pytest") -> StampRecord:
    return StampRecord(
        suite_id=suite_id,
        command=("pytest",),
        commit_sha=commit_sha,
        tree_hash=tree_hash,
        worktree_clean=True,
        exit_code=0,
        duration_seconds=1.25,
        created_at=datetime.now(tz=UTC),
        environment=EnvironmentSnapshot(
            os_family="linux",
            os_id="debian:12",
            arch="x86_64",
            python_version="3.11.9",
        ),
    )


def test_git_client_inspect_and_multi_suite_notes(git_repo: TempGitRepo) -> None:
    client = SubprocessGitClient(git_repo.path)
    assert client.get_repo_root() == git_repo.path.resolve()
    assert client.find_current_branch() == "feature/demo"
    assert client.is_worktree_clean() is True

    head = client.get_head_commit()
    tree = client.get_tree_hash(head)
    assert client.find_note_envelope(DEFAULT_NOTES_REF, head) is None

    env1 = NoteEnvelope().with_stamp(_sample_record(head, tree, "pytest"))
    client.write_note_envelope(DEFAULT_NOTES_REF, env1, head)

    loaded1 = client.find_note_envelope(DEFAULT_NOTES_REF, head)
    assert loaded1 is not None
    assert list(loaded1.stamps.keys()) == ["pytest"]

    env2 = loaded1.with_stamp(_sample_record(head, tree, "mypy"))
    client.write_note_envelope(DEFAULT_NOTES_REF, env2, head)

    loaded2 = client.find_note_envelope(DEFAULT_NOTES_REF, head)
    assert loaded2 is not None
    assert sorted(loaded2.stamps.keys()) == ["mypy", "pytest"]

    git_repo.write("untracked.txt", "dirty\n")
    assert client.is_worktree_clean() is False


def test_git_client_push_and_fetch_notes_with_bare_remote(
    git_repo_with_remote: tuple[TempGitRepo, Path],
    tmp_path: Path,
) -> None:
    local_repo, bare_remote = git_repo_with_remote
    local_client = SubprocessGitClient(local_repo.path)
    assert local_client.fetch_notes("origin", DEFAULT_NOTES_REF) is False

    head = local_client.get_head_commit()
    tree = local_client.get_tree_hash(head)
    envelope = NoteEnvelope().with_stamp(_sample_record(head, tree))
    local_client.write_note_envelope(DEFAULT_NOTES_REF, envelope, head)
    local_client.push_notes("origin", DEFAULT_NOTES_REF)

    ci_clone = tmp_path / "ci_clone"
    subprocess.run(
        ("git", "clone", str(bare_remote), str(ci_clone)),
        capture_output=True,
        text=True,
        check=True,
    )
    ci_client = SubprocessGitClient(ci_clone)
    assert ci_client.find_note_envelope(DEFAULT_NOTES_REF, head) is None
    assert ci_client.fetch_notes("origin", DEFAULT_NOTES_REF) is True

    fetched_env = ci_client.find_note_envelope(DEFAULT_NOTES_REF, head)
    assert fetched_env is not None
    assert fetched_env.stamps["pytest"].tree_hash == tree


def test_git_client_configure_refspec_and_malformed_note(git_repo: TempGitRepo) -> None:
    client = SubprocessGitClient(git_repo.path)
    client.configure_notes_refspec("origin", DEFAULT_NOTES_REF)
    client.configure_notes_refspec("origin", DEFAULT_NOTES_REF)

    fetch_specs = git_repo.git("config", "--get-all", "remote.origin.fetch").splitlines()
    assert fetch_specs.count(f"+{DEFAULT_NOTES_REF}:{DEFAULT_NOTES_REF}") == 1

    git_repo.git("notes", f"--ref={DEFAULT_NOTES_REF}", "add", "-f", "-m", "not valid json", "HEAD")
    with pytest.raises(StampFormatError):
        client.find_note_envelope(DEFAULT_NOTES_REF, "HEAD")
