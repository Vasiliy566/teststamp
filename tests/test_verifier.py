"""Unit tests for StampVerifier policy matrix across relaxed, standard, and strict modes."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

from teststamp.config import TeststampConfig
from teststamp.models import (
    EnvironmentSnapshot,
    StampRecord,
    StrictnessLevel,
    VerificationReason,
    VerificationStatus,
)
from teststamp.verifier import StampVerifier, VerificationContext


def _make_env(
    *,
    os_family: str = "linux",
    os_id: str | None = "debian:12",
    arch: str = "x86_64",
    python_version: str = "3.11.9",
    lockfile_hash: str | None = "abc123",
    in_container: bool = False,
    docker_image: str | None = None,
    docker_image_digest: str | None = None,
) -> EnvironmentSnapshot:
    return EnvironmentSnapshot(
        os_family=os_family,
        os_id=os_id,
        arch=arch,
        python_version=python_version,
        lockfile_name="uv.lock" if lockfile_hash is not None else None,
        lockfile_hash=lockfile_hash,
        in_container=in_container,
        docker_image=docker_image,
        docker_image_digest=docker_image_digest,
    )


def _make_stamp(
    *,
    env: EnvironmentSnapshot | None = None,
    tree_hash: str = "1111111aaaaaaa",
    exit_code: int = 0,
    worktree_clean: bool = True,
    is_full_suite: bool = True,
    recorded_nodeids: tuple[str, ...] = (),
    created_at: datetime | None = None,
) -> StampRecord:
    return StampRecord(
        suite_id="pytest",
        command=("pytest",),
        commit_sha="abcdef1234567890",
        tree_hash=tree_hash,
        worktree_clean=worktree_clean,
        exit_code=exit_code,
        is_full_suite=is_full_suite,
        recorded_nodeids=recorded_nodeids,
        duration_seconds=0.8,
        created_at=created_at
        if created_at is not None
        else datetime(2026, 12, 10, 10, 0, tzinfo=UTC),
        environment=env if env is not None else _make_env(),
    )


def _make_context(
    *,
    env: EnvironmentSnapshot | None = None,
    tree_hash: str = "1111111aaaaaaa",
    branch: str | None = "feature/auth",
    worktree_clean: bool = True,
    now: datetime | None = None,
    ignore_override: bool = False,
) -> VerificationContext:
    return VerificationContext(
        suite_id="pytest",
        commit_sha="abcdef1234567890",
        tree_hash=tree_hash,
        branch=branch,
        worktree_clean=worktree_clean,
        current_env=env if env is not None else _make_env(),
        now=now if now is not None else datetime(2026, 12, 10, 11, 0, tzinfo=UTC),
        ignore_override=ignore_override,
    )


def test_relaxed_allows_cross_platform_local_to_ci_skip(tmp_path: Path) -> None:
    policy = TeststampConfig(strictness=StrictnessLevel.RELAXED).resolve_policy(tmp_path)
    verifier = StampVerifier(policy)
    mac_env = _make_env(
        os_family="darwin", os_id="macos:15.1", arch="arm64", python_version="3.12.1"
    )
    linux_env = _make_env(
        os_family="linux", os_id="ubuntu:24.04", arch="x86_64", python_version="3.11.9"
    )

    result = verifier.verify(_make_context(env=linux_env), _make_stamp(env=mac_env))
    assert result.status is VerificationStatus.SKIP
    assert result.reason is VerificationReason.VALID_STAMP
    assert result.skip_all is True


def test_protected_branch_always_forces_run(tmp_path: Path) -> None:
    policy = TeststampConfig().resolve_policy(tmp_path)
    verifier = StampVerifier(policy)

    for branch in ("main", "master"):
        result = verifier.verify(_make_context(branch=branch), _make_stamp())
        assert result.status is VerificationStatus.RUN
        assert result.reason is VerificationReason.PROTECTED_BRANCH


def test_override_dirty_missing_expired_and_mismatches(tmp_path: Path) -> None:
    policy = TeststampConfig(max_age_hours=24).resolve_policy(tmp_path)
    verifier = StampVerifier(policy)

    assert verifier.verify(_make_context(ignore_override=True), _make_stamp()).reason is (
        VerificationReason.IGNORED_BY_OVERRIDE
    )
    assert verifier.verify(_make_context(worktree_clean=False), _make_stamp()).reason is (
        VerificationReason.DIRTY_WORKTREE
    )
    assert verifier.verify(_make_context(), None).reason is VerificationReason.NO_STAMP
    assert verifier.verify(_make_context(), _make_stamp(exit_code=1)).reason is (
        VerificationReason.EXIT_CODE_NONZERO
    )
    assert verifier.verify(_make_context(), _make_stamp(tree_hash="9999999bbbbbbb")).reason is (
        VerificationReason.TREE_HASH_MISMATCH
    )

    old_stamp = _make_stamp(created_at=datetime(2026, 12, 8, 0, 0, tzinfo=UTC))
    expired = verifier.verify(_make_context(), old_stamp)
    assert expired.status is VerificationStatus.RUN
    assert expired.reason is VerificationReason.STAMP_EXPIRED


def test_standard_mode_enforces_lockfile_os_and_python_minor(tmp_path: Path) -> None:
    policy = TeststampConfig(strictness=StrictnessLevel.STANDARD).resolve_policy(tmp_path)
    verifier = StampVerifier(policy)

    # Lockfile hash mismatch
    res_lock = verifier.verify(
        _make_context(env=_make_env(lockfile_hash="hash_new")),
        _make_stamp(env=_make_env(lockfile_hash="hash_old")),
    )
    assert res_lock.reason is VerificationReason.LOCKFILE_MISMATCH

    # Python minor mismatch
    res_py = verifier.verify(
        _make_context(env=_make_env(python_version="3.12.0")),
        _make_stamp(env=_make_env(python_version="3.11.9")),
    )
    assert res_py.reason is VerificationReason.PYTHON_VERSION_MISMATCH

    # OS family mismatch
    res_os = verifier.verify(
        _make_context(env=_make_env(os_family="linux")),
        _make_stamp(env=_make_env(os_family="darwin")),
    )
    assert res_os.reason is VerificationReason.OS_MISMATCH

    # Same minor, same OS family, different patch passes standard
    res_ok = verifier.verify(
        _make_context(env=_make_env(python_version="3.11.10")),
        _make_stamp(env=_make_env(python_version="3.11.9")),
    )
    assert res_ok.status is VerificationStatus.SKIP


def test_strict_mode_requires_container_exact_env_and_image_digest(tmp_path: Path) -> None:
    expected_digest = "python@sha256:deadbeef"
    policy = TeststampConfig(
        strictness=StrictnessLevel.STRICT,
        expected_image_digest=expected_digest,
    ).resolve_policy(tmp_path)
    verifier = StampVerifier(policy)
    ci_env = _make_env(
        in_container=True, docker_image="python:3.11-slim", docker_image_digest=expected_digest
    )

    # Host run fails require_docker
    host_stamp = _make_stamp(env=_make_env(in_container=False))
    assert verifier.verify(_make_context(env=ci_env), host_stamp).reason is (
        VerificationReason.DOCKER_REQUIRED
    )

    # Wrong image digest fails
    wrong_digest_env = _make_env(
        in_container=True,
        docker_image="python:3.11-slim",
        docker_image_digest="python@sha256:other",
    )
    assert verifier.verify(_make_context(env=ci_env), _make_stamp(env=wrong_digest_env)).reason is (
        VerificationReason.IMAGE_DIGEST_MISMATCH
    )

    # Wrong arch fails
    arm_env = _make_env(
        arch="arm64",
        in_container=True,
        docker_image="python:3.11-slim",
        docker_image_digest=expected_digest,
    )
    assert verifier.verify(_make_context(env=ci_env), _make_stamp(env=arm_env)).reason is (
        VerificationReason.ARCH_MISMATCH
    )

    # Matching container stamp succeeds
    ok = verifier.verify(_make_context(env=ci_env), _make_stamp(env=ci_env))
    assert ok.status is VerificationStatus.SKIP


def test_scoped_stamp_returns_exact_skippable_nodeids(tmp_path: Path) -> None:
    policy = TeststampConfig().resolve_policy(tmp_path)
    verifier = StampVerifier(policy)
    now = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
    stamp = _make_stamp(
        is_full_suite=False,
        recorded_nodeids=("tests/test_a.py::test_one", "tests/test_a.py::test_two"),
        created_at=now - timedelta(minutes=5),
    )
    res = verifier.verify(_make_context(now=now), stamp)
    assert res.status is VerificationStatus.SKIP
    assert res.skip_all is False
    assert res.skippable_nodeids == ("tests/test_a.py::test_one", "tests/test_a.py::test_two")
