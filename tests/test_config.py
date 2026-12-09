"""Tests for configuration loading, strictness presets, and CI env detection."""

from __future__ import annotations

from pathlib import Path

import pytest

from teststamp.config import CiEnvironmentSettings, TeststampConfig, load_config
from teststamp.errors import ConfigError
from teststamp.models import CiProvider, StrictnessLevel


def test_load_config_defaults_when_missing(tmp_path: Path) -> None:
    cfg = load_config(tmp_path)
    assert cfg.strictness is StrictnessLevel.RELAXED
    assert cfg.always_run_branches == ("main", "master")
    policy = cfg.resolve_policy(tmp_path)
    assert policy.match_lockfile is True
    assert policy.require_lockfile is False
    assert policy.match_os_family is False
    assert policy.require_docker is False
    assert policy.require_signature is False


def test_strictness_presets_and_overrides(tmp_path: Path) -> None:
    standard = TeststampConfig(strictness=StrictnessLevel.STANDARD).resolve_policy(tmp_path)
    assert standard.require_lockfile is True
    assert standard.match_python_minor is True
    assert standard.match_os_family is True
    assert standard.match_arch is False
    assert standard.require_docker is False

    strict = TeststampConfig(
        strictness=StrictnessLevel.STRICT,
        require_signature=True,
        allowed_signers=".teststamp/allowed_signers",
        match_python_exact=False,
    ).resolve_policy(tmp_path)
    assert strict.require_docker is True
    assert strict.match_os_id is True
    assert strict.match_arch is True
    assert strict.match_python_exact is False
    assert strict.require_signature is True
    assert strict.allowed_signers == tmp_path / ".teststamp/allowed_signers"


def test_load_config_from_pyproject_toml(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text(
        """
[tool.teststamp]
strictness = "standard"
always_run_branches = ["main", "release"]
max_age_hours = 48
require_docker = true
auto_verify_in_ci = true
""",
        encoding="utf-8",
    )
    cfg = load_config(tmp_path)
    assert cfg.strictness is StrictnessLevel.STANDARD
    assert cfg.always_run_branches == ("main", "release")
    assert cfg.max_age_hours == 48
    assert cfg.auto_verify_in_ci is True
    assert cfg.resolve_policy(tmp_path).require_docker is True


def test_load_config_rejects_unknown_keys(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text(
        "[tool.teststamp]\nunknown_option = true\n",
        encoding="utf-8",
    )
    with pytest.raises(ConfigError):
        load_config(tmp_path)


def test_ci_environment_detection_github_and_gitlab(monkeypatch: pytest.MonkeyPatch) -> None:
    for var in (
        "CI",
        "GITHUB_ACTIONS",
        "GITHUB_REF_NAME",
        "GITHUB_HEAD_REF",
        "GITHUB_BASE_REF",
        "GITLAB_CI",
        "CI_COMMIT_BRANCH",
        "CI_MERGE_REQUEST_SOURCE_BRANCH_NAME",
    ):
        monkeypatch.delenv(var, raising=False)

    gh_pr = CiEnvironmentSettings(
        github_actions="true",
        github_ref_name="123/merge",
        github_head_ref="feature/fast-ci",
    )
    assert gh_pr.provider is CiProvider.GITHUB
    assert gh_pr.is_ci is True
    assert gh_pr.detect_branch() == "feature/fast-ci"

    gh_main = CiEnvironmentSettings(
        github_actions="true",
        github_ref_name="main",
    )
    assert gh_main.detect_branch() == "main"

    gl_mr = CiEnvironmentSettings(
        gitlab_ci="true",
        ci_commit_branch="ignored",
        ci_mr_source_branch="feat/mr-branch",
    )
    assert gl_mr.provider is CiProvider.GITLAB
    assert gl_mr.detect_branch() == "feat/mr-branch"

    local = CiEnvironmentSettings(ci=None, github_actions=None, gitlab_ci=None)
    assert local.provider is CiProvider.LOCAL
    assert local.is_ci is False
    assert local.detect_branch() is None
