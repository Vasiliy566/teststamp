"""Pytest plugin for recording and verifying git-notes test stamps."""

from __future__ import annotations

import time
from collections.abc import Generator
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from teststamp.config import CiEnvironmentSettings
from teststamp.errors import DirtyWorktreeError, TeststampError
from teststamp.models import VerificationResult, VerificationStatus
from teststamp.service import RecordStampRequest, TeststampService, create_service


@dataclass
class _PluginSession:
    service: TeststampService
    suite_id: str
    record_mode: bool
    verify_mode: bool
    sign: bool
    signing_key: Path | None
    started_at: float
    verification: VerificationResult | None = None
    passed_nodeids: list[str] = field(default_factory=list)
    summary_messages: list[str] = field(default_factory=list)


_SESSION_KEY: pytest.StashKey[_PluginSession | None] = pytest.StashKey()


def pytest_addoption(parser: pytest.Parser) -> None:
    """Register teststamp CLI options on pytest."""
    group = parser.getgroup("teststamp", "git-notes test attestation")
    group.addoption(
        "--teststamp-record",
        action="store_true",
        default=False,
        help="Record a teststamp git note on HEAD if tests pass and worktree is clean.",
    )
    group.addoption(
        "--teststamp-verify",
        action="store_true",
        default=False,
        help="Verify HEAD teststamp git note and skip already-attested tests.",
    )
    group.addoption(
        "--teststamp-ignore",
        action="store_true",
        default=False,
        help="Force running all tests even if a valid teststamp note exists.",
    )
    group.addoption(
        "--teststamp-suite",
        action="store",
        default=None,
        help="Override the teststamp suite ID (default from [tool.teststamp].default_suite).",
    )
    group.addoption(
        "--teststamp-sign",
        action="store_true",
        default=False,
        help="Sign the recorded teststamp note with SSH (ssh-keygen -Y sign).",
    )
    group.addoption(
        "--teststamp-signing-key",
        action="store",
        default=None,
        help="Path to SSH private key used when --teststamp-sign is enabled.",
    )


def pytest_configure(config: pytest.Config) -> None:
    """Initialize teststamp plugin session when record or verify mode is active."""
    config.stash[_SESSION_KEY] = None
    record_mode = bool(config.getoption("--teststamp-record"))
    verify_flag = bool(config.getoption("--teststamp-verify"))
    ignore_flag = bool(config.getoption("--teststamp-ignore"))

    env_settings = CiEnvironmentSettings()
    if not record_mode and not verify_flag and not env_settings.is_ci:
        return

    try:
        service = create_service(Path(config.rootpath))
    except TeststampError:
        return

    verify_mode = verify_flag or (
        not record_mode and env_settings.is_ci and service.config.auto_verify_in_ci
    )
    if not record_mode and not verify_mode:
        return

    suite_opt = config.getoption("--teststamp-suite")
    suite_id = (
        str(suite_opt) if isinstance(suite_opt, str) and suite_opt else service.config.default_suite
    )
    raw_key = config.getoption("--teststamp-signing-key")
    signing_key = Path(raw_key) if isinstance(raw_key, str) and raw_key else None

    session = _PluginSession(
        service=service,
        suite_id=suite_id,
        record_mode=record_mode,
        verify_mode=verify_mode,
        sign=bool(config.getoption("--teststamp-sign")),
        signing_key=signing_key,
        started_at=time.monotonic(),
    )
    if verify_mode:
        session.verification = service.verify_current(
            suite_id=suite_id,
            ignore_override=ignore_flag,
        )
        ver = session.verification
        session.summary_messages.append(f"teststamp verify [{ver.status.value}]: {ver.message}")

    config.stash[_SESSION_KEY] = session


def pytest_collection_modifyitems(
    config: pytest.Config,
    items: list[pytest.Item],
) -> None:
    """Mark verified tests as skipped so pytest exits with code 0 instead of 5."""
    session = config.stash.get(_SESSION_KEY, None)
    if session is None or session.verification is None:
        return
    if session.verification.status is not VerificationStatus.SKIP:
        return

    skip_marker = pytest.mark.skip(reason=session.verification.message)
    if session.verification.skip_all:
        for item in items:
            item.add_marker(skip_marker)
        return

    skippable = set(session.verification.skippable_nodeids)
    for item in items:
        if item.nodeid in skippable:
            item.add_marker(skip_marker)


@pytest.hookimpl(wrapper=True)
def pytest_runtest_makereport(
    item: pytest.Item,
    call: pytest.CallInfo[None],
) -> Generator[None, pytest.TestReport, pytest.TestReport]:
    """Track passed nodeids during --teststamp-record sessions."""
    report = yield
    session = item.config.stash.get(_SESSION_KEY, None)
    if session is not None and session.record_mode and call.when == "call" and report.passed:
        session.passed_nodeids.append(item.nodeid)
    return report


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    """Write a git note stamp when --teststamp-record is active and tests pass."""
    state = session.config.stash.get(_SESSION_KEY, None)
    if state is None or not state.record_mode:
        return
    if exitstatus != int(pytest.ExitCode.OK):
        state.summary_messages.append(
            f"teststamp record skipped: pytest exited with status {exitstatus}"
        )
        return

    duration = round(time.monotonic() - state.started_at, 3)
    is_full = _is_full_suite_invocation(session.config)
    command = ("pytest", *tuple(session.config.invocation_params.args))
    try:
        record = state.service.record_stamp(
            RecordStampRequest(
                suite_id=state.suite_id,
                command=command,
                exit_code=0,
                duration_seconds=duration,
                passed_count=len(state.passed_nodeids),
                is_full_suite=is_full,
                recorded_nodeids=tuple(sorted(state.passed_nodeids)),
                sign=state.sign,
                signing_key=state.signing_key,
            )
        )
    except DirtyWorktreeError as exc:
        state.summary_messages.append(f"teststamp record skipped: {exc}")
        return
    except TeststampError as exc:
        state.summary_messages.append(f"teststamp record failed: {exc}")
        return

    scope = "full suite" if record.is_full_suite else f"{len(record.recorded_nodeids)} tests"
    state.summary_messages.append(
        f"teststamp recorded: commit={record.commit_sha[:8]} suite={record.suite_id} ({scope})"
    )


def pytest_terminal_summary(
    terminalreporter: pytest.TerminalReporter,
    exitstatus: int,
    config: pytest.Config,
) -> None:
    """Display concise teststamp verification or recording summary."""
    _ = exitstatus
    state = config.stash.get(_SESSION_KEY, None)
    if state is None or not state.summary_messages:
        return
    terminalreporter.section("teststamp")
    for line in state.summary_messages:
        terminalreporter.write_line(line)


def _is_full_suite_invocation(config: pytest.Config) -> bool:
    keyword = config.getoption("-k")
    markexpr = config.getoption("-m")
    last_failed = config.getoption("--lf")
    if keyword or markexpr or last_failed:
        return False
    raw_targets = config.option.file_or_dir
    if not isinstance(raw_targets, list) or not raw_targets:
        return True
    root_resolved = Path(config.rootpath).resolve()
    return all(Path(target).resolve() == root_resolved for target in raw_targets)
