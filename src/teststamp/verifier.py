"""Pure verification engine comparing a commit stamp against ResolvedPolicy."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from teststamp.config import ResolvedPolicy
from teststamp.errors import SigningError
from teststamp.models import (
    EnvironmentSnapshot,
    StampRecord,
    VerificationReason,
    VerificationResult,
    VerificationStatus,
)
from teststamp.signing import StampSigner


@dataclass(frozen=True)
class VerificationContext:
    """All factual inputs required to evaluate whether a test suite can be skipped."""

    suite_id: str
    commit_sha: str
    tree_hash: str
    branch: str | None
    worktree_clean: bool
    current_env: EnvironmentSnapshot
    now: datetime
    ignore_override: bool = False


class StampVerifier:
    """Evaluate a StampRecord against a ResolvedPolicy without side effects."""

    def __init__(
        self,
        policy: ResolvedPolicy,
        signer: StampSigner | None = None,
    ) -> None:
        self._policy = policy
        self._signer = signer

    def verify(
        self,
        context: VerificationContext,
        stamp: StampRecord | None,
    ) -> VerificationResult:
        """Decide whether tests can be skipped based on policy, context, and stamp."""
        precheck = self._check_preconditions(context, stamp)
        if precheck is not None:
            return precheck
        assert stamp is not None

        core_failure = self._check_stamp_core(context, stamp)
        if core_failure is not None:
            return core_failure

        env_failure = self._check_environment(context, stamp)
        if env_failure is not None:
            return env_failure

        sig_failure = self._check_signature(context, stamp)
        if sig_failure is not None:
            return sig_failure

        return VerificationResult(
            status=VerificationStatus.SKIP,
            reason=VerificationReason.VALID_STAMP,
            message=_format_skip_message(stamp),
            suite_id=context.suite_id,
            branch=context.branch,
            commit_sha=context.commit_sha,
            stamp=stamp,
            skippable_nodeids=stamp.recorded_nodeids,
            skip_all=stamp.is_full_suite,
        )

    def _check_preconditions(
        self,
        context: VerificationContext,
        stamp: StampRecord | None,
    ) -> VerificationResult | None:
        if context.ignore_override:
            return _run_result(
                context,
                VerificationReason.IGNORED_BY_OVERRIDE,
                "Stamp verification disabled via override flag/env",
            )
        if context.branch is not None and context.branch in self._policy.always_run_branches:
            return _run_result(
                context,
                VerificationReason.PROTECTED_BRANCH,
                f"Branch '{context.branch}' is in always_run_branches; running full suite",
            )
        if not context.worktree_clean:
            return _run_result(
                context,
                VerificationReason.DIRTY_WORKTREE,
                "Working tree has uncommitted changes; cannot trust commit stamp",
            )
        if stamp is None:
            short_sha = context.commit_sha[:8]
            return _run_result(
                context,
                VerificationReason.NO_STAMP,
                f"No teststamp note found for suite '{context.suite_id}' on {short_sha}",
            )
        return None

    def _check_stamp_core(
        self,
        context: VerificationContext,
        stamp: StampRecord,
    ) -> VerificationResult | None:
        if not stamp.worktree_clean:
            return _run_result(
                context,
                VerificationReason.STAMP_NOT_CLEAN,
                "Stamp was recorded from a dirty worktree",
                stamp=stamp,
            )
        if stamp.exit_code != 0:
            return _run_result(
                context,
                VerificationReason.EXIT_CODE_NONZERO,
                f"Stamped run exited with non-zero code {stamp.exit_code}",
                stamp=stamp,
            )
        if stamp.tree_hash != context.tree_hash:
            return _run_result(
                context,
                VerificationReason.TREE_HASH_MISMATCH,
                (
                    f"Git tree hash mismatch: stamp={stamp.tree_hash[:8]} "
                    f"current={context.tree_hash[:8]}"
                ),
                stamp=stamp,
            )
        max_age = timedelta(hours=self._policy.max_age_hours)
        stamp_time = _ensure_utc(stamp.created_at)
        now_utc = _ensure_utc(context.now)
        if now_utc - stamp_time > max_age:
            return _run_result(
                context,
                VerificationReason.STAMP_EXPIRED,
                f"Stamp is older than max_age_hours ({self._policy.max_age_hours}h)",
                stamp=stamp,
            )
        return None

    def _check_environment(
        self,
        context: VerificationContext,
        stamp: StampRecord,
    ) -> VerificationResult | None:
        recorded = stamp.environment
        current = context.current_env
        checks = (
            self._check_lockfile(context, stamp, recorded, current),
            self._check_python(context, stamp, recorded, current),
            self._check_platform(context, stamp, recorded, current),
            self._check_docker(context, stamp, recorded),
        )
        for failure in checks:
            if failure is not None:
                return failure
        return None

    def _check_lockfile(
        self,
        context: VerificationContext,
        stamp: StampRecord,
        recorded: EnvironmentSnapshot,
        current: EnvironmentSnapshot,
    ) -> VerificationResult | None:
        if self._policy.require_lockfile and (
            recorded.lockfile_hash is None or current.lockfile_hash is None
        ):
            return _run_result(
                context,
                VerificationReason.LOCKFILE_MISMATCH,
                "Policy requires a lockfile hash, but one is missing",
                stamp=stamp,
            )
        if (
            self._policy.match_lockfile
            and current.lockfile_hash is not None
            and recorded.lockfile_hash != current.lockfile_hash
        ):
            return _run_result(
                context,
                VerificationReason.LOCKFILE_MISMATCH,
                "Dependency lockfile hash differs from stamped run",
                stamp=stamp,
            )
        return None

    def _check_python(
        self,
        context: VerificationContext,
        stamp: StampRecord,
        recorded: EnvironmentSnapshot,
        current: EnvironmentSnapshot,
    ) -> VerificationResult | None:
        if self._policy.match_python_exact and recorded.python_version != current.python_version:
            return _run_result(
                context,
                VerificationReason.PYTHON_VERSION_MISMATCH,
                (
                    f"Python version mismatch: stamp={recorded.python_version} "
                    f"current={current.python_version}"
                ),
                stamp=stamp,
            )
        if self._policy.match_python_minor and recorded.python_minor != current.python_minor:
            return _run_result(
                context,
                VerificationReason.PYTHON_VERSION_MISMATCH,
                (
                    f"Python minor mismatch: stamp={recorded.python_minor} "
                    f"current={current.python_minor}"
                ),
                stamp=stamp,
            )
        return None

    def _check_platform(
        self,
        context: VerificationContext,
        stamp: StampRecord,
        recorded: EnvironmentSnapshot,
        current: EnvironmentSnapshot,
    ) -> VerificationResult | None:
        if self._policy.match_os_family and recorded.os_family != current.os_family:
            return _run_result(
                context,
                VerificationReason.OS_MISMATCH,
                f"OS family mismatch: stamp={recorded.os_family} current={current.os_family}",
                stamp=stamp,
            )
        if self._policy.match_os_id and recorded.os_id != current.os_id:
            return _run_result(
                context,
                VerificationReason.OS_MISMATCH,
                f"OS release mismatch: stamp={recorded.os_id} current={current.os_id}",
                stamp=stamp,
            )
        if self._policy.match_arch and recorded.arch != current.arch:
            return _run_result(
                context,
                VerificationReason.ARCH_MISMATCH,
                f"Architecture mismatch: stamp={recorded.arch} current={current.arch}",
                stamp=stamp,
            )
        return None

    def _check_docker(
        self,
        context: VerificationContext,
        stamp: StampRecord,
        recorded: EnvironmentSnapshot,
    ) -> VerificationResult | None:
        if self._policy.require_docker and not recorded.in_container:
            return _run_result(
                context,
                VerificationReason.DOCKER_REQUIRED,
                "Policy requires tests to be stamped inside a Docker container",
                stamp=stamp,
            )
        expected = self._policy.expected_image_digest
        if expected is not None and recorded.docker_image_digest != expected:
            return _run_result(
                context,
                VerificationReason.IMAGE_DIGEST_MISMATCH,
                (
                    f"Docker image digest mismatch: expected={expected} "
                    f"got={recorded.docker_image_digest}"
                ),
                stamp=stamp,
            )
        return None

    def _check_signature(
        self,
        context: VerificationContext,
        stamp: StampRecord,
    ) -> VerificationResult | None:
        if not self._policy.require_signature:
            return None
        if stamp.signature is None:
            return _run_result(
                context,
                VerificationReason.SIGNATURE_REQUIRED,
                "Policy requires a cryptographic SSH signature, but stamp is unsigned",
                stamp=stamp,
            )
        if self._signer is None or self._policy.allowed_signers is None:
            return _run_result(
                context,
                VerificationReason.SIGNATURE_INVALID,
                "Signature verification is required, but allowed_signers is not configured",
                stamp=stamp,
            )
        try:
            valid = self._signer.verify(stamp, self._policy.allowed_signers)
        except SigningError as exc:
            return _run_result(
                context,
                VerificationReason.SIGNATURE_INVALID,
                f"Signature verification error: {exc}",
                stamp=stamp,
            )
        if not valid:
            return _run_result(
                context,
                VerificationReason.SIGNATURE_INVALID,
                "Stamp SSH signature failed verification against allowed_signers",
                stamp=stamp,
            )
        return None


def _run_result(
    context: VerificationContext,
    reason: VerificationReason,
    message: str,
    *,
    stamp: StampRecord | None = None,
) -> VerificationResult:
    return VerificationResult(
        status=VerificationStatus.RUN,
        reason=reason,
        message=message,
        suite_id=context.suite_id,
        branch=context.branch,
        commit_sha=context.commit_sha,
        stamp=stamp,
    )


def _ensure_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _format_skip_message(stamp: StampRecord) -> str:
    env = stamp.environment
    scope = "full suite" if stamp.is_full_suite else f"{len(stamp.recorded_nodeids)} tests"
    container = f", docker={env.docker_image}" if env.in_container and env.docker_image else ""
    signed = f", signed={stamp.signature.principal}" if stamp.signature is not None else ""
    return (
        f"teststamp verified ({scope}, commit={stamp.commit_sha[:8]}, "
        f"py={env.python_version}, os={env.os_family}/{env.arch}{container}{signed})"
    )
