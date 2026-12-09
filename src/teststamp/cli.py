"""Agent-first command-line interface for teststamp."""

from __future__ import annotations

import argparse
import importlib.resources
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Final

from pydantic import BaseModel, ConfigDict

from teststamp.errors import TeststampError
from teststamp.models import (
    DEFAULT_NOTES_REF,
    StrictnessLevel,
    VerificationStatus,
)
from teststamp.service import RunCommandRequest, TeststampService, create_service

EXIT_OK: Final[int] = 0
EXIT_NEEDS_RUN: Final[int] = 1
EXIT_ERROR: Final[int] = 2

GITHUB_WORKFLOW_SNIPPET: Final[str] = """# Add to .github/workflows/ci.yml
- uses: actions/checkout@v4
  with:
    fetch-depth: 0
- name: Fetch teststamp notes
  run: git fetch origin +refs/notes/teststamp:refs/notes/teststamp || true
- name: Run pytest (skip verified commits on feature branches, always run on main)
  run: pytest --teststamp-verify
"""

GITLAB_CI_SNIPPET: Final[str] = """# Add to .gitlab-ci.yml
test:
  script:
    - git fetch origin +refs/notes/teststamp:refs/notes/teststamp || true
    - pytest --teststamp-verify
"""


class _CliErrorPayload(BaseModel):
    model_config = ConfigDict(frozen=True)

    ok: bool = False
    error_type: str
    message: str


class _PushFetchPayload(BaseModel):
    model_config = ConfigDict(frozen=True)

    ok: bool = True
    action: str
    remote: str
    notes_ref: str
    fetched: bool | None = None


class _RunPayload(BaseModel):
    model_config = ConfigDict(frozen=True)

    ok: bool
    exit_code: int
    duration_seconds: float
    stamped: bool
    suite_id: str
    commit_sha: str | None
    signed: bool
    in_container: bool
    note: str
    next_action: str


class _StatusPayload(BaseModel):
    model_config = ConfigDict(frozen=True)

    repo_root: str
    commit_sha: str
    tree_hash: str
    branch: str | None
    worktree_clean: bool
    notes_ref: str
    strictness: str
    available_suites: tuple[str, ...]
    verification_status: str
    verification_reason: str
    verification_message: str
    next_action: str


class _SkillInstallPayload(BaseModel):
    model_config = ConfigDict(frozen=True)

    ok: bool = True
    installed_path: str
    bytes_written: int


class _InitPayload(BaseModel):
    model_config = ConfigDict(frozen=True)

    ok: bool = True
    strictness: str
    git_sync_configured: bool
    pyproject_snippet: str
    ci_snippet: str


def build_parser() -> argparse.ArgumentParser:
    """Construct the root teststamp argument parser."""
    parser = argparse.ArgumentParser(
        prog="teststamp",
        description="Agent-first test attestation via git notes.",
    )
    sub = parser.add_subparsers(dest="subcommand", required=True)
    _add_run_subcommand(sub)
    _add_verify_subcommand(sub)
    _add_status_subcommand(sub)
    _add_push_subcommand(sub)
    _add_fetch_subcommand(sub)
    _add_init_subcommand(sub)
    _add_skill_subcommand(sub)
    return parser


def _add_run_subcommand(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    cmd = sub.add_parser("run", help="Run a test command (locally or in Docker) and stamp HEAD.")
    cmd.add_argument("--suite", default=None, help="Suite identifier (default from config).")
    cmd.add_argument("--docker", default=None, help="Docker image to execute the command inside.")
    cmd.add_argument("--docker-platform", default=None, help="Docker --platform override.")
    cmd.add_argument(
        "--docker-arg",
        action="append",
        default=[],
        help="Extra argument forwarded to `docker run` (repeatable).",
    )
    cmd.add_argument("--sign", action="store_true", help="Sign stamp with SSH key.")
    cmd.add_argument("--signing-key", default=None, help="SSH private key path for signing.")
    cmd.add_argument("--signing-principal", default=None, help="Principal/email for SSH signing.")
    cmd.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON output.")
    cmd.add_argument("command", nargs=argparse.REMAINDER, help="Command to run (prefix with --).")


def _add_verify_subcommand(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    cmd = sub.add_parser("verify", help="Verify HEAD stamp (exit 0=skip, 1=run tests).")
    cmd.add_argument("--suite", default=None, help="Suite identifier to verify.")
    cmd.add_argument("--ignore", action="store_true", help="Force status=run regardless of stamp.")
    cmd.add_argument("--no-fetch", action="store_true", help="Do not auto-fetch notes from remote.")
    cmd.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON output.")


def _add_status_subcommand(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    cmd = sub.add_parser("status", help="Show HEAD state, active strictness, and stamp status.")
    cmd.add_argument("--suite", default=None, help="Suite identifier to inspect.")
    cmd.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON output.")


def _add_push_subcommand(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    cmd = sub.add_parser("push", help="Push refs/notes/teststamp to a git remote.")
    cmd.add_argument("--remote", default=None, help="Git remote name (default from config).")
    cmd.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON output.")


def _add_fetch_subcommand(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    cmd = sub.add_parser("fetch", help="Fetch refs/notes/teststamp from a git remote.")
    cmd.add_argument("--remote", default=None, help="Git remote name (default from config).")
    cmd.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON output.")


def _add_init_subcommand(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    cmd = sub.add_parser(
        "init", help="Generate config/CI snippets and optionally wire git notes sync."
    )
    cmd.add_argument(
        "--strictness",
        choices=[level.value for level in StrictnessLevel],
        default=StrictnessLevel.RELAXED.value,
        help="Strictness preset for the generated pyproject.toml snippet.",
    )
    cmd.add_argument(
        "--ci",
        choices=["github", "gitlab", "none"],
        default="github",
        help="CI provider snippet to output.",
    )
    cmd.add_argument(
        "--configure-git-sync",
        action="store_true",
        help="Add git fetch/push refspecs for refs/notes/teststamp on origin.",
    )
    cmd.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON output.")


def _add_skill_subcommand(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    skill = sub.add_parser("skill", help="Show or install the bundled AI agent SKILL.md.")
    skill_sub = skill.add_subparsers(dest="skill_action", required=True)
    skill_sub.add_parser("show", help="Print the bundled SKILL.md to stdout.")
    install = skill_sub.add_parser("install", help="Install SKILL.md into an agent skills folder.")
    install.add_argument(
        "--target",
        default=".agents/skills/teststamp/SKILL.md",
        help="Destination file or directory (default: .agents/skills/teststamp/SKILL.md).",
    )
    install.add_argument("--force", action="store_true", help="Overwrite existing SKILL.md.")
    install.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON output.")


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entry point returning POSIX exit code."""
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    as_json = bool(args.as_json) if _has_json_flag(args) else False

    try:
        return _dispatch(args, as_json)
    except TeststampError as exc:
        if as_json:
            payload = _CliErrorPayload(error_type=type(exc).__name__, message=str(exc))
            _write_line(payload.model_dump_json(indent=2))
        else:
            sys.stderr.write(f"teststamp error: {exc}\n")
        return EXIT_ERROR


def _has_json_flag(args: argparse.Namespace) -> bool:
    return bool(args.subcommand != "skill" or args.skill_action == "install")


def _dispatch(args: argparse.Namespace, as_json: bool) -> int:
    sub = str(args.subcommand)
    if sub == "skill":
        return _handle_skill(args, as_json)
    service = create_service()
    if sub == "run":
        return _handle_run(service, args, as_json)
    if sub == "verify":
        return _handle_verify(service, args, as_json)
    if sub == "status":
        return _handle_status(service, args, as_json)
    if sub == "push":
        return _handle_push(service, args, as_json)
    if sub == "fetch":
        return _handle_fetch(service, args, as_json)
    if sub == "init":
        return _handle_init(service, args, as_json)
    return EXIT_ERROR


def _handle_run(service: TeststampService, args: argparse.Namespace, as_json: bool) -> int:
    raw_cmd = list(args.command)
    if raw_cmd and raw_cmd[0] == "--":
        raw_cmd = raw_cmd[1:]
    if not raw_cmd:
        raise TeststampError("No command provided. Usage: teststamp run -- pytest")

    suite_id = str(args.suite) if args.suite is not None else service.config.default_suite
    docker_image = str(args.docker) if args.docker is not None else service.config.docker_image
    signing_key = Path(str(args.signing_key)) if args.signing_key is not None else None
    signing_principal = str(args.signing_principal) if args.signing_principal is not None else None

    outcome = service.run_and_stamp(
        RunCommandRequest(
            command=tuple(raw_cmd),
            suite_id=suite_id,
            docker_image=docker_image,
            docker_platform=str(args.docker_platform) if args.docker_platform is not None else None,
            docker_args=tuple(str(item) for item in args.docker_arg),
            sign=bool(args.sign),
            signing_key=signing_key,
            signing_principal=signing_principal,
        )
    )
    next_action = (
        "Run 'teststamp push' (alongside git push) so CI can read the note."
        if outcome.stamped
        else "Fix failing tests and re-run."
    )
    if as_json:
        stamp = outcome.stamp
        payload = _RunPayload(
            ok=outcome.exit_code == 0,
            exit_code=outcome.exit_code,
            duration_seconds=outcome.duration_seconds,
            stamped=outcome.stamped,
            suite_id=suite_id,
            commit_sha=stamp.commit_sha if stamp is not None else None,
            signed=stamp.signature is not None if stamp is not None else False,
            in_container=stamp.environment.in_container if stamp is not None else False,
            note=outcome.note,
            next_action=next_action,
        )
        _write_line(payload.model_dump_json(indent=2))
    else:
        _write_line(outcome.note)
    return outcome.exit_code


def _handle_verify(service: TeststampService, args: argparse.Namespace, as_json: bool) -> int:
    suite_id = str(args.suite) if args.suite is not None else None
    fetch_notes = False if args.no_fetch else None
    result = service.verify_current(
        suite_id=suite_id,
        ignore_override=bool(args.ignore),
        fetch_notes=fetch_notes,
    )
    if as_json:
        _write_line(result.model_dump_json(indent=2))
    else:
        _write_line(f"[{result.status.value.upper()}] ({result.reason.value}) {result.message}")
    return EXIT_OK if result.status is VerificationStatus.SKIP else EXIT_NEEDS_RUN


def _handle_status(service: TeststampService, args: argparse.Namespace, as_json: bool) -> int:
    suite_id = str(args.suite) if args.suite is not None else None
    summary = service.inspect_status(suite_id=suite_id)
    next_action = _suggest_next_action(summary.worktree_clean, summary.verification.status)
    payload = _StatusPayload(
        repo_root=str(summary.repo_root),
        commit_sha=summary.commit_sha,
        tree_hash=summary.tree_hash,
        branch=summary.branch,
        worktree_clean=summary.worktree_clean,
        notes_ref=summary.notes_ref,
        strictness=summary.strictness,
        available_suites=summary.available_suites,
        verification_status=summary.verification.status.value,
        verification_reason=summary.verification.reason.value,
        verification_message=summary.verification.message,
        next_action=next_action,
    )
    if as_json:
        _write_line(payload.model_dump_json(indent=2))
    else:
        suites_str = ", ".join(payload.available_suites) if payload.available_suites else "none"
        _write_line(
            f"Commit:      {payload.commit_sha[:12]} (branch: {payload.branch or 'detached'})"
        )
        _write_line(f"Worktree:    {'clean' if payload.worktree_clean else 'dirty'}")
        _write_line(f"Strictness:  {payload.strictness}")
        _write_line(f"Suites:      {suites_str}")
        _write_line(f"Status:      {payload.verification_status} ({payload.verification_reason})")
        _write_line(f"Details:     {payload.verification_message}")
        _write_line(f"Next action: {payload.next_action}")
    return EXIT_OK


def _handle_push(service: TeststampService, args: argparse.Namespace, as_json: bool) -> int:
    remote = str(args.remote) if args.remote is not None else service.config.remote
    service.push_notes(remote=remote)
    if as_json:
        payload = _PushFetchPayload(
            action="push",
            remote=remote,
            notes_ref=service.config.notes_ref,
        )
        _write_line(payload.model_dump_json(indent=2))
    else:
        _write_line(f"Pushed {service.config.notes_ref} to {remote}")
    return EXIT_OK


def _handle_fetch(service: TeststampService, args: argparse.Namespace, as_json: bool) -> int:
    remote = str(args.remote) if args.remote is not None else service.config.remote
    fetched = service.fetch_notes(remote=remote)
    if as_json:
        payload = _PushFetchPayload(
            action="fetch",
            remote=remote,
            notes_ref=service.config.notes_ref,
            fetched=fetched,
        )
        _write_line(payload.model_dump_json(indent=2))
    else:
        msg = (
            f"Fetched {service.config.notes_ref} from {remote}"
            if fetched
            else f"No remote ref {service.config.notes_ref} found on {remote}"
        )
        _write_line(msg)
    return EXIT_OK


def _handle_init(service: TeststampService, args: argparse.Namespace, as_json: bool) -> int:
    strictness = str(args.strictness)
    if args.configure_git_sync:
        service.configure_git_notes_sync()

    pyproject_snippet = _render_pyproject_snippet(strictness)
    ci_choice = str(args.ci)
    if ci_choice == "github":
        ci_snippet = GITHUB_WORKFLOW_SNIPPET
    elif ci_choice == "gitlab":
        ci_snippet = GITLAB_CI_SNIPPET
    else:
        ci_snippet = ""

    payload = _InitPayload(
        strictness=strictness,
        git_sync_configured=bool(args.configure_git_sync),
        pyproject_snippet=pyproject_snippet,
        ci_snippet=ci_snippet,
    )
    if as_json:
        _write_line(payload.model_dump_json(indent=2))
    else:
        if payload.git_sync_configured:
            _write_line(f"Configured git fetch/push refspecs for {DEFAULT_NOTES_REF}")
        _write_line("--- pyproject.toml ---")
        _write_line(pyproject_snippet)
        if ci_snippet:
            _write_line(f"--- CI ({ci_choice}) ---")
            _write_line(ci_snippet)
    return EXIT_OK


def _handle_skill(args: argparse.Namespace, as_json: bool) -> int:
    content = load_bundled_skill_markdown()
    if args.skill_action == "show":
        _write_line(content)
        return EXIT_OK

    raw_target = Path(str(args.target)).expanduser()
    dest = raw_target / "SKILL.md" if raw_target.is_dir() else raw_target
    if dest.exists() and not args.force:
        raise TeststampError(f"Skill file already exists: {dest} (pass --force to overwrite)")
    dest.parent.mkdir(parents=True, exist_ok=True)
    written = dest.write_text(content, encoding="utf-8")
    if as_json:
        payload = _SkillInstallPayload(installed_path=str(dest.resolve()), bytes_written=written)
        _write_line(payload.model_dump_json(indent=2))
    else:
        _write_line(f"Installed teststamp agent skill to {dest.resolve()}")
    return EXIT_OK


def load_bundled_skill_markdown() -> str:
    """Read the bundled agent SKILL.md asset from the package or source tree."""
    resource = importlib.resources.files("teststamp").joinpath("assets", "SKILL.md")
    if resource.is_file():
        return resource.read_text(encoding="utf-8")
    fallback = Path(__file__).resolve().parents[2] / "skills" / "teststamp" / "SKILL.md"
    if fallback.is_file():
        return fallback.read_text(encoding="utf-8")
    raise TeststampError("Bundled SKILL.md asset could not be located")


def _render_pyproject_snippet(strictness: str) -> str:
    extra = ""
    if strictness == StrictnessLevel.STRICT.value:
        extra = (
            'docker_image = "python:3.11-slim"\n'
            "require_signature = true\n"
            'allowed_signers = ".teststamp/allowed_signers"\n'
        )
    return (
        "[tool.teststamp]\n"
        f'strictness = "{strictness}"\n'
        'always_run_branches = ["main", "master"]\n'
        "auto_verify_in_ci = true\n"
        f"{extra}"
    )


def _suggest_next_action(worktree_clean: bool, status: VerificationStatus) -> str:
    if not worktree_clean:
        return "Commit or stash uncommitted changes before stamping."
    if status is VerificationStatus.SKIP:
        return "HEAD is validly stamped. Run 'teststamp push' to sync notes with remote."
    return "Run 'teststamp run -- pytest' (or 'pytest --teststamp-record') to stamp HEAD."


def _write_line(text: str) -> None:
    sys.stdout.write(text.rstrip("\n") + "\n")


if __name__ == "__main__":
    raise SystemExit(main())
