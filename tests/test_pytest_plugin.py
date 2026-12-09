"""End-to-end tests for the pytest11 plugin inside real temporary git repositories."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from tests.conftest import TempGitRepo


def _run_pytest(
    repo_path: Path,
    *args: str,
    extra_env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    for key in (
        "CI",
        "GITHUB_ACTIONS",
        "GITHUB_REF_NAME",
        "GITHUB_HEAD_REF",
        "GITLAB_CI",
        "CI_COMMIT_BRANCH",
        "TESTSTAMP_IGNORE",
    ):
        env.pop(key, None)
    if extra_env is not None:
        env.update(extra_env)
    return subprocess.run(
        (sys.executable, "-m", "pytest", *args),
        cwd=repo_path,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def _seed_sample_tests(repo: TempGitRepo) -> None:
    repo.write(
        "tests/test_alpha.py",
        "def test_alpha_one():\n    assert 1 + 1 == 2\n",
    )
    repo.write(
        "tests/test_beta.py",
        "def test_beta_one():\n    assert 2 + 2 == 4\n",
    )
    repo.commit_all("add sample tests")


def test_pytest_record_and_verify_full_suite_skips_with_exit_zero(git_repo: TempGitRepo) -> None:
    _seed_sample_tests(git_repo)

    rec = _run_pytest(git_repo.path, "--teststamp-record")
    assert rec.returncode == 0, rec.stdout + rec.stderr
    assert "2 passed" in rec.stdout
    assert "teststamp recorded:" in rec.stdout

    ver = _run_pytest(git_repo.path, "--teststamp-verify")
    assert ver.returncode == 0, ver.stdout + ver.stderr
    assert "2 skipped" in ver.stdout
    assert "0 passed" not in ver.stdout
    assert "teststamp verify [skip]" in ver.stdout


def test_pytest_scoped_record_skips_only_recorded_subset(git_repo: TempGitRepo) -> None:
    _seed_sample_tests(git_repo)

    rec = _run_pytest(git_repo.path, "tests/test_alpha.py", "--teststamp-record")
    assert rec.returncode == 0, rec.stdout + rec.stderr
    assert "1 passed" in rec.stdout

    ver = _run_pytest(git_repo.path, "--teststamp-verify")
    assert ver.returncode == 0, ver.stdout + ver.stderr
    assert "1 passed" in ver.stdout
    assert "1 skipped" in ver.stdout


def test_pytest_protected_branch_and_ignore_flag_always_run(git_repo: TempGitRepo) -> None:
    _seed_sample_tests(git_repo)
    assert _run_pytest(git_repo.path, "--teststamp-record").returncode == 0

    # Explicit --teststamp-ignore forces execution on feature branch
    ignored = _run_pytest(git_repo.path, "--teststamp-verify", "--teststamp-ignore")
    assert ignored.returncode == 0
    assert "2 passed" in ignored.stdout

    # On main branch, verify always runs full suite
    git_repo.git("checkout", "-b", "main")
    on_main = _run_pytest(git_repo.path, "--teststamp-verify")
    assert on_main.returncode == 0
    assert "2 passed" in on_main.stdout
    assert "protected" in on_main.stdout.lower() or "always_run_branches" in on_main.stdout


def test_pytest_auto_verify_in_ci_from_pyproject(git_repo: TempGitRepo) -> None:
    git_repo.write(
        "pyproject.toml",
        "[tool.teststamp]\nauto_verify_in_ci = true\n",
    )
    _seed_sample_tests(git_repo)
    assert _run_pytest(git_repo.path, "--teststamp-record").returncode == 0

    # Simulate GitHub Actions PR on feature branch without passing --teststamp-verify
    ci_pr = _run_pytest(
        git_repo.path,
        extra_env={
            "GITHUB_ACTIONS": "true",
            "GITHUB_REF_NAME": "42/merge",
            "GITHUB_HEAD_REF": "feature/demo",
        },
    )
    assert ci_pr.returncode == 0, ci_pr.stdout + ci_pr.stderr
    assert "2 skipped" in ci_pr.stdout

    # Simulate GitHub Actions push to main -> must run all tests
    ci_main = _run_pytest(
        git_repo.path,
        extra_env={
            "GITHUB_ACTIONS": "true",
            "GITHUB_REF_NAME": "main",
        },
    )
    assert ci_main.returncode == 0, ci_main.stdout + ci_main.stderr
    assert "2 passed" in ci_main.stdout


def test_pytest_dirty_worktree_refuses_stamp_and_forces_run(git_repo: TempGitRepo) -> None:
    _seed_sample_tests(git_repo)
    git_repo.write("dirty.txt", "uncommitted\n")

    rec = _run_pytest(git_repo.path, "--teststamp-record")
    assert rec.returncode == 0
    assert "dirty worktree" in rec.stdout.lower()

    ver = _run_pytest(git_repo.path, "--teststamp-verify")
    assert ver.returncode == 0
    assert "2 passed" in ver.stdout
