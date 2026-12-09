"""End-to-end tests for the agent-first CLI and bundled SKILL.md installation."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from tests.conftest import TempGitRepo

_CI_ENV_VARS = (
    "CI",
    "GITHUB_ACTIONS",
    "GITHUB_REF_NAME",
    "GITHUB_HEAD_REF",
    "GITHUB_BASE_REF",
    "GITLAB_CI",
    "CI_COMMIT_BRANCH",
    "CI_MERGE_REQUEST_SOURCE_BRANCH_NAME",
    "TESTSTAMP_IGNORE",
)


def _run_cli(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    env = {k: v for k, v in os.environ.items() if k not in _CI_ENV_VARS}
    return subprocess.run(
        (sys.executable, "-m", "teststamp.cli", *args),
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def test_cli_run_verify_status_and_push_fetch_json(
    git_repo_with_remote: tuple[TempGitRepo, Path],
) -> None:
    repo, _ = git_repo_with_remote

    # Before stamping: verify exits 1 (needs run)
    pre_verify = _run_cli(repo.path, "verify", "--no-fetch", "--json")
    assert pre_verify.returncode == 1
    pre_data = json.loads(pre_verify.stdout)
    assert pre_data["status"] == "run"
    assert pre_data["reason"] == "no_stamp"

    # Run a passing command and stamp
    run_proc = _run_cli(
        repo.path,
        "run",
        "--suite",
        "smoke",
        "--json",
        "--",
        sys.executable,
        "-c",
        "print('hello')",
    )
    assert run_proc.returncode == 0, run_proc.stderr
    # stdout has "hello\n" followed by JSON payload; parse from first '{'
    json_start = run_proc.stdout.index("{")
    run_data = json.loads(run_proc.stdout[json_start:])
    assert run_data["ok"] is True
    assert run_data["stamped"] is True
    assert run_data["suite_id"] == "smoke"

    # Verify now exits 0 (skip)
    post_verify = _run_cli(repo.path, "verify", "--suite", "smoke", "--no-fetch", "--json")
    assert post_verify.returncode == 0
    post_data = json.loads(post_verify.stdout)
    assert post_data["status"] == "skip"
    assert post_data["reason"] == "valid_stamp"

    # Status shows the recorded suite
    status_proc = _run_cli(repo.path, "status", "--suite", "smoke", "--json")
    assert status_proc.returncode == 0
    status_data = json.loads(status_proc.stdout)
    assert status_data["worktree_clean"] is True
    assert "smoke" in status_data["available_suites"]
    assert status_data["verification_status"] == "skip"

    # Push & fetch against bare remote
    push_proc = _run_cli(repo.path, "push", "--json")
    assert push_proc.returncode == 0, push_proc.stderr
    assert json.loads(push_proc.stdout)["ok"] is True

    fetch_proc = _run_cli(repo.path, "fetch", "--json")
    assert fetch_proc.returncode == 0, fetch_proc.stderr
    assert json.loads(fetch_proc.stdout)["fetched"] is True


def test_cli_init_and_skill_install(git_repo: TempGitRepo, tmp_path: Path) -> None:
    init_proc = _run_cli(
        git_repo.path,
        "init",
        "--strictness",
        "strict",
        "--ci",
        "github",
        "--configure-git-sync",
        "--json",
    )
    assert init_proc.returncode == 0, init_proc.stderr
    init_data = json.loads(init_proc.stdout)
    assert init_data["strictness"] == "strict"
    assert init_data["git_sync_configured"] is True
    assert 'strictness = "strict"' in init_data["pyproject_snippet"]
    assert "refs/notes/teststamp" in init_data["ci_snippet"]

    show_proc = _run_cli(git_repo.path, "skill", "show")
    assert show_proc.returncode == 0
    assert "name: teststamp" in show_proc.stdout

    dest = tmp_path / "custom-skills" / "teststamp" / "SKILL.md"
    inst = _run_cli(git_repo.path, "skill", "install", "--target", str(dest), "--json")
    assert inst.returncode == 0, inst.stderr
    inst_data = json.loads(inst.stdout)
    assert Path(inst_data["installed_path"]).is_file()
    assert "teststamp push" in dest.read_text(encoding="utf-8")

    # Second install without --force returns exit 2 error JSON
    dup = _run_cli(git_repo.path, "skill", "install", "--target", str(dest), "--json")
    assert dup.returncode == 2
    assert json.loads(dup.stdout)["ok"] is False
