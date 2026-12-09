"""High-level orchestration service for git notes, fingerprinting, Docker, signing, and verify."""

from __future__ import annotations

import subprocess
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import ClassVar

from teststamp.config import CiEnvironmentSettings, TeststampConfig, load_config
from teststamp.docker_runner import ContainerRunner, ContainerRunSpec, SubprocessDockerRunner
from teststamp.errors import DirtyWorktreeError, GitCommandError, SigningError, StampFormatError
from teststamp.fingerprint import capture_environment
from teststamp.git_ops import GitClient, SubprocessGitClient
from teststamp.models import (
    EnvironmentSnapshot,
    NoteEnvelope,
    StampRecord,
    VerificationReason,
    VerificationResult,
    VerificationStatus,
)
from teststamp.signing import SshKeygenSigner, StampSigner
from teststamp.verifier import StampVerifier, VerificationContext


@dataclass(frozen=True)
class RecordStampRequest:
    """Inputs for stamping HEAD with a completed test run."""

    suite_id: str
    command: tuple[str, ...]
    exit_code: int
    duration_seconds: float
    passed_count: int | None = None
    is_full_suite: bool = True
    recorded_nodeids: tuple[str, ...] = ()
    environment: EnvironmentSnapshot | None = None
    sign: bool = False
    signing_key: Path | None = None
    signing_principal: str | None = None


@dataclass(frozen=True)
class RunCommandRequest:
    """Inputs for executing a test command and stamping HEAD on success."""

    command: tuple[str, ...]
    suite_id: str
    docker_image: str | None = None
    docker_platform: str | None = None
    docker_args: tuple[str, ...] = ()
    sign: bool = False
    signing_key: Path | None = None
    signing_principal: str | None = None


@dataclass(frozen=True)
class RunCommandOutcome:
    """Outcome of `TeststampService.run_and_stamp`."""

    exit_code: int
    duration_seconds: float
    stamped: bool
    stamp: StampRecord | None
    note: str


@dataclass(frozen=True)
class StatusSummary:
    """Snapshot of repository state, active policy, and HEAD verification status."""

    repo_root: Path
    commit_sha: str
    tree_hash: str
    branch: str | None
    worktree_clean: bool
    notes_ref: str
    strictness: str
    available_suites: tuple[str, ...]
    verification: VerificationResult


@dataclass(frozen=True)
class ServiceDeps:
    """Injected collaborators for TeststampService."""

    git: GitClient
    env_settings: CiEnvironmentSettings
    signer: StampSigner | None = None
    container_runner: ContainerRunner | None = None


class TeststampService:
    """Main facade for recording, verifying, and syncing test stamps."""

    __test__: ClassVar[bool] = False

    def __init__(
        self,
        repo_root: Path,
        config: TeststampConfig,
        deps: ServiceDeps,
    ) -> None:
        self._repo_root = repo_root
        self._config = config
        self._git = deps.git
        self._env_settings = deps.env_settings
        self._signer = deps.signer
        self._container_runner = deps.container_runner

    @property
    def config(self) -> TeststampConfig:
        """Return active TeststampConfig."""
        return self._config

    @property
    def repo_root(self) -> Path:
        """Return repository root directory."""
        return self._repo_root

    def record_stamp(self, request: RecordStampRequest) -> StampRecord:
        """Record a test run stamp onto HEAD's git note if the worktree is clean."""
        if not self._git.is_worktree_clean():
            raise DirtyWorktreeError(
                "Cannot create teststamp on a dirty worktree. Commit or stash changes first."
            )

        commit_sha = self._git.get_head_commit()
        tree_hash = self._git.get_tree_hash(commit_sha)
        env = (
            request.environment
            if request.environment is not None
            else capture_environment(self._repo_root, self._config.lockfiles, self._env_settings)
        )
        record = StampRecord(
            suite_id=request.suite_id,
            command=request.command,
            commit_sha=commit_sha,
            tree_hash=tree_hash,
            worktree_clean=True,
            exit_code=request.exit_code,
            passed_count=request.passed_count,
            is_full_suite=request.is_full_suite,
            recorded_nodeids=request.recorded_nodeids,
            duration_seconds=round(request.duration_seconds, 3),
            created_at=datetime.now(tz=UTC),
            environment=env,
        )

        if request.sign:
            record = self._sign_record(record, request.signing_key, request.signing_principal)

        existing = self._read_envelope_or_empty(commit_sha)
        updated = existing.with_stamp(record)
        self._git.write_note_envelope(self._config.notes_ref, updated, commit_sha)
        return record

    def verify_current(
        self,
        suite_id: str | None = None,
        *,
        ignore_override: bool = False,
        fetch_notes: bool | None = None,
    ) -> VerificationResult:
        """Verify whether the given suite has a valid stamp on HEAD under active policy."""
        target_suite = suite_id if suite_id is not None else self._config.default_suite
        commit_sha = self._git.get_head_commit()
        tree_hash = self._git.get_tree_hash(commit_sha)
        branch = self._detect_branch()
        worktree_clean = self._git.is_worktree_clean()
        current_env = capture_environment(
            self._repo_root,
            self._config.lockfiles,
            self._env_settings,
        )
        context = VerificationContext(
            suite_id=target_suite,
            commit_sha=commit_sha,
            tree_hash=tree_hash,
            branch=branch,
            worktree_clean=worktree_clean,
            current_env=current_env,
            now=datetime.now(tz=UTC),
            ignore_override=ignore_override or self._env_settings.teststamp_ignore,
        )

        should_fetch = self._config.auto_fetch_notes if fetch_notes is None else fetch_notes
        envelope, format_error = self._load_envelope_for_verify(commit_sha, should_fetch)
        if format_error is not None:
            return VerificationResult(
                status=VerificationStatus.RUN,
                reason=VerificationReason.INVALID_STAMP_FORMAT,
                message=format_error,
                suite_id=target_suite,
                branch=branch,
                commit_sha=commit_sha,
            )

        stamp = envelope.stamps.get(target_suite) if envelope is not None else None
        policy = self._config.resolve_policy(self._repo_root)
        verifier = StampVerifier(policy=policy, signer=self._signer)
        return verifier.verify(context, stamp)

    def run_and_stamp(self, request: RunCommandRequest) -> RunCommandOutcome:
        """Execute a command locally or in Docker and stamp HEAD when it exits 0."""
        if not self._git.is_worktree_clean():
            raise DirtyWorktreeError(
                "Refusing to run and stamp on a dirty worktree. Commit your changes first."
            )

        image = request.docker_image
        if image is not None:
            exit_code, duration, env = self._run_in_docker(request, image)
        else:
            exit_code, duration = self._run_locally(request.command)
            env = None

        if exit_code != 0:
            return RunCommandOutcome(
                exit_code=exit_code,
                duration_seconds=duration,
                stamped=False,
                stamp=None,
                note=f"Command failed with exit code {exit_code}; no stamp recorded.",
            )

        record = self.record_stamp(
            RecordStampRequest(
                suite_id=request.suite_id,
                command=request.command,
                exit_code=0,
                duration_seconds=duration,
                environment=env,
                sign=request.sign,
                signing_key=request.signing_key,
                signing_principal=request.signing_principal,
            )
        )
        return RunCommandOutcome(
            exit_code=0,
            duration_seconds=duration,
            stamped=True,
            stamp=record,
            note=f"Stamped commit {record.commit_sha[:8]} for suite '{record.suite_id}'.",
        )

    def push_notes(self, remote: str | None = None) -> None:
        """Push teststamp git notes to the configured remote."""
        target = remote if remote is not None else self._config.remote
        self._git.push_notes(target, self._config.notes_ref)

    def fetch_notes(self, remote: str | None = None) -> bool:
        """Fetch teststamp git notes from the configured remote."""
        target = remote if remote is not None else self._config.remote
        return self._git.fetch_notes(target, self._config.notes_ref)

    def configure_git_notes_sync(self, remote: str | None = None) -> None:
        """Configure git remote fetch/push refspecs for teststamp notes."""
        target = remote if remote is not None else self._config.remote
        self._git.configure_notes_refspec(target, self._config.notes_ref)

    def inspect_status(self, suite_id: str | None = None) -> StatusSummary:
        """Return a structured overview of HEAD, available stamps, and verification outcome."""
        target_suite = suite_id if suite_id is not None else self._config.default_suite
        commit_sha = self._git.get_head_commit()
        tree_hash = self._git.get_tree_hash(commit_sha)
        branch = self._detect_branch()
        worktree_clean = self._git.is_worktree_clean()
        envelope, _ = self._load_envelope_for_verify(commit_sha, should_fetch=False)
        suites = tuple(sorted(envelope.stamps.keys())) if envelope is not None else ()
        verification = self.verify_current(suite_id=target_suite, fetch_notes=False)
        return StatusSummary(
            repo_root=self._repo_root,
            commit_sha=commit_sha,
            tree_hash=tree_hash,
            branch=branch,
            worktree_clean=worktree_clean,
            notes_ref=self._config.notes_ref,
            strictness=self._config.strictness.value,
            available_suites=suites,
            verification=verification,
        )

    def _detect_branch(self) -> str | None:
        ci_branch = self._env_settings.detect_branch()
        if ci_branch is not None:
            return ci_branch
        return self._git.find_current_branch()

    def _read_envelope_or_empty(self, commit_sha: str) -> NoteEnvelope:
        try:
            existing = self._git.find_note_envelope(self._config.notes_ref, commit_sha)
        except StampFormatError:
            return NoteEnvelope()
        return existing if existing is not None else NoteEnvelope()

    def _load_envelope_for_verify(
        self,
        commit_sha: str,
        should_fetch: bool,
    ) -> tuple[NoteEnvelope | None, str | None]:
        try:
            envelope = self._git.find_note_envelope(self._config.notes_ref, commit_sha)
        except StampFormatError as exc:
            return None, str(exc)

        if envelope is not None or not should_fetch:
            return envelope, None

        try:
            fetched = self._git.fetch_notes(self._config.remote, self._config.notes_ref)
        except GitCommandError:
            return None, None
        if not fetched:
            return None, None

        try:
            return self._git.find_note_envelope(self._config.notes_ref, commit_sha), None
        except StampFormatError as exc:
            return None, str(exc)

    def _sign_record(
        self,
        record: StampRecord,
        key_override: Path | None,
        principal_override: str | None,
    ) -> StampRecord:
        if self._signer is None:
            raise SigningError("No signer configured on TeststampService")
        key_path = self._resolve_signing_key(key_override)
        principal = self._resolve_signing_principal(principal_override)
        signature = self._signer.sign(record, key_path, principal)
        return record.model_copy(update={"signature": signature})

    def _resolve_signing_key(self, override: Path | None) -> Path:
        if override is not None:
            return override
        if self._config.signing_key is not None:
            return Path(self._config.signing_key).expanduser()
        git_key = self._git.find_config_value("user.signingkey")
        if git_key is not None:
            return Path(git_key).expanduser()
        raise SigningError(
            "No SSH signing key configured. Pass --signing-key, set [tool.teststamp].signing_key, "
            "or configure git user.signingkey."
        )

    def _resolve_signing_principal(self, override: str | None) -> str:
        if override is not None:
            return override
        if self._config.signing_principal is not None:
            return self._config.signing_principal
        email = self._git.find_config_value("user.email")
        if email is not None:
            return email
        raise SigningError(
            "No signing principal configured. Pass --signing-principal, set "
            "[tool.teststamp].signing_principal, or configure git user.email."
        )

    def _run_locally(self, command: tuple[str, ...]) -> tuple[int, float]:
        started = time.monotonic()
        proc = subprocess.run(command, cwd=self._repo_root, check=False)
        return proc.returncode, round(time.monotonic() - started, 3)

    def _run_in_docker(
        self,
        request: RunCommandRequest,
        image: str,
    ) -> tuple[int, float, EnvironmentSnapshot | None]:
        runner = self._container_runner
        if runner is None:
            runner = SubprocessDockerRunner()
        spec = ContainerRunSpec(
            image=image,
            command=request.command,
            repo_root=self._repo_root,
            lockfiles=self._config.lockfiles,
            platform_spec=request.docker_platform,
            extra_args=request.docker_args,
        )
        outcome = runner.run(spec)
        return outcome.exit_code, outcome.duration_seconds, outcome.environment


def create_service(start_dir: Path | None = None) -> TeststampService:
    """Factory creating a fully wired TeststampService for the repository at start_dir."""
    cwd = (start_dir if start_dir is not None else Path.cwd()).resolve()
    git = SubprocessGitClient(cwd)
    repo_root = git.get_repo_root()
    config = load_config(repo_root)
    env_settings = CiEnvironmentSettings()
    deps = ServiceDeps(
        git=git,
        env_settings=env_settings,
        signer=SshKeygenSigner(),
        container_runner=SubprocessDockerRunner(),
    )
    return TeststampService(repo_root=repo_root, config=config, deps=deps)
