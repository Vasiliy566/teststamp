"""Configuration loading from pyproject.toml and CI environment settings."""

from __future__ import annotations

import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import ClassVar, Final

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from pydantic_settings import BaseSettings, SettingsConfigDict

from teststamp.errors import ConfigError
from teststamp.models import (
    DEFAULT_MAX_AGE_HOURS,
    DEFAULT_NOTES_REF,
    DEFAULT_SUITE_ID,
    CiProvider,
    StrictnessLevel,
)

DEFAULT_PROTECTED_BRANCHES: Final[tuple[str, ...]] = ("main", "master")
DEFAULT_LOCKFILES: Final[tuple[str, ...]] = (
    "uv.lock",
    "poetry.lock",
    "pdm.lock",
    "Pipfile.lock",
    "requirements.txt",
    "pyproject.toml",
)


class CiEnvironmentSettings(BaseSettings):
    """Environment variables used for CI detection and runtime overrides."""

    model_config = SettingsConfigDict(extra="ignore", populate_by_name=True)

    ci: str | None = Field(default=None, alias="CI")
    github_actions: str | None = Field(default=None, alias="GITHUB_ACTIONS")
    github_ref_name: str | None = Field(default=None, alias="GITHUB_REF_NAME")
    github_head_ref: str | None = Field(default=None, alias="GITHUB_HEAD_REF")
    github_base_ref: str | None = Field(default=None, alias="GITHUB_BASE_REF")
    gitlab_ci: str | None = Field(default=None, alias="GITLAB_CI")
    ci_commit_branch: str | None = Field(default=None, alias="CI_COMMIT_BRANCH")
    ci_mr_source_branch: str | None = Field(
        default=None,
        alias="CI_MERGE_REQUEST_SOURCE_BRANCH_NAME",
    )
    teststamp_ignore: bool = Field(default=False, alias="TESTSTAMP_IGNORE")
    teststamp_image: str | None = Field(default=None, alias="TESTSTAMP_IMAGE")
    teststamp_image_digest: str | None = Field(default=None, alias="TESTSTAMP_IMAGE_DIGEST")

    @property
    def provider(self) -> CiProvider:
        """Identify the active CI provider or LOCAL."""
        if _is_truthy(self.github_actions):
            return CiProvider.GITHUB
        if _is_truthy(self.gitlab_ci):
            return CiProvider.GITLAB
        if _is_truthy(self.ci):
            return CiProvider.GENERIC
        return CiProvider.LOCAL

    @property
    def is_ci(self) -> bool:
        """Return True when running inside a CI environment."""
        return self.provider is not CiProvider.LOCAL

    def detect_branch(self) -> str | None:
        """Infer the branch under test from CI variables if available."""
        if self.provider is CiProvider.GITHUB:
            if self.github_head_ref:
                return self.github_head_ref
            return self.github_ref_name
        if self.provider is CiProvider.GITLAB:
            if self.ci_mr_source_branch:
                return self.ci_mr_source_branch
            return self.ci_commit_branch
        return None


def _is_truthy(raw: str | None) -> bool:
    if raw is None:
        return False
    return raw.strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class ResolvedPolicy:
    """Concrete boolean verification rules resolved from strictness preset + overrides."""

    strictness: StrictnessLevel
    always_run_branches: tuple[str, ...]
    max_age_hours: int
    match_lockfile: bool
    require_lockfile: bool
    match_python_minor: bool
    match_python_exact: bool
    match_os_family: bool
    match_os_id: bool
    match_arch: bool
    require_docker: bool
    expected_image_digest: str | None
    require_signature: bool
    allowed_signers: Path | None


class TeststampConfig(BaseModel):
    """Project configuration loaded from [tool.teststamp] in pyproject.toml."""

    __test__: ClassVar[bool] = False
    model_config = ConfigDict(frozen=True, extra="forbid")

    strictness: StrictnessLevel = StrictnessLevel.RELAXED
    notes_ref: str = DEFAULT_NOTES_REF
    remote: str = "origin"
    default_suite: str = DEFAULT_SUITE_ID
    always_run_branches: tuple[str, ...] = DEFAULT_PROTECTED_BRANCHES
    max_age_hours: int = Field(default=DEFAULT_MAX_AGE_HOURS, ge=1)
    auto_fetch_notes: bool = True
    auto_verify_in_ci: bool = False
    lockfiles: tuple[str, ...] = DEFAULT_LOCKFILES
    docker_image: str | None = None
    expected_image_digest: str | None = None
    signing_key: str | None = None
    signing_principal: str | None = None
    allowed_signers: str | None = None

    # Optional granular overrides over strictness presets
    match_lockfile: bool | None = None
    require_lockfile: bool | None = None
    match_python_minor: bool | None = None
    match_python_exact: bool | None = None
    match_os_family: bool | None = None
    match_os_id: bool | None = None
    match_arch: bool | None = None
    require_docker: bool | None = None
    require_signature: bool | None = None

    def resolve_policy(self, repo_root: Path) -> ResolvedPolicy:
        """Merge preset defaults with explicit per-rule overrides."""
        preset = _preset_defaults(self.strictness)
        signers_path = (
            _resolve_path(repo_root, self.allowed_signers)
            if self.allowed_signers is not None
            else None
        )
        return ResolvedPolicy(
            strictness=self.strictness,
            always_run_branches=self.always_run_branches,
            max_age_hours=self.max_age_hours,
            match_lockfile=_pick(self.match_lockfile, preset.match_lockfile),
            require_lockfile=_pick(self.require_lockfile, preset.require_lockfile),
            match_python_minor=_pick(self.match_python_minor, preset.match_python_minor),
            match_python_exact=_pick(self.match_python_exact, preset.match_python_exact),
            match_os_family=_pick(self.match_os_family, preset.match_os_family),
            match_os_id=_pick(self.match_os_id, preset.match_os_id),
            match_arch=_pick(self.match_arch, preset.match_arch),
            require_docker=_pick(self.require_docker, preset.require_docker),
            expected_image_digest=self.expected_image_digest,
            require_signature=_pick(self.require_signature, preset.require_signature),
            allowed_signers=signers_path,
        )


@dataclass(frozen=True)
class _PresetFlags:
    match_lockfile: bool
    require_lockfile: bool
    match_python_minor: bool
    match_python_exact: bool
    match_os_family: bool
    match_os_id: bool
    match_arch: bool
    require_docker: bool
    require_signature: bool


_PRESETS: Final[dict[StrictnessLevel, _PresetFlags]] = {
    StrictnessLevel.RELAXED: _PresetFlags(
        match_lockfile=True,
        require_lockfile=False,
        match_python_minor=False,
        match_python_exact=False,
        match_os_family=False,
        match_os_id=False,
        match_arch=False,
        require_docker=False,
        require_signature=False,
    ),
    StrictnessLevel.STANDARD: _PresetFlags(
        match_lockfile=True,
        require_lockfile=True,
        match_python_minor=True,
        match_python_exact=False,
        match_os_family=True,
        match_os_id=False,
        match_arch=False,
        require_docker=False,
        require_signature=False,
    ),
    StrictnessLevel.STRICT: _PresetFlags(
        match_lockfile=True,
        require_lockfile=True,
        match_python_minor=True,
        match_python_exact=True,
        match_os_family=True,
        match_os_id=True,
        match_arch=True,
        require_docker=True,
        require_signature=False,
    ),
}


def _preset_defaults(level: StrictnessLevel) -> _PresetFlags:
    return _PRESETS[level]


def _pick(override: bool | None, default: bool) -> bool:
    return default if override is None else override


def _resolve_path(repo_root: Path, raw: str) -> Path:
    candidate = Path(raw).expanduser()
    if candidate.is_absolute():
        return candidate
    return repo_root / candidate


def load_config(repo_root: Path) -> TeststampConfig:
    """Load [tool.teststamp] from pyproject.toml or return default configuration."""
    pyproject_path = repo_root / "pyproject.toml"
    if not pyproject_path.is_file():
        return TeststampConfig()

    try:
        raw_toml = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise ConfigError(f"Failed to read {pyproject_path}: {exc}") from exc

    tool_section = raw_toml.get("tool")
    if not isinstance(tool_section, dict):
        return TeststampConfig()

    section = tool_section.get("teststamp")
    if section is None:
        return TeststampConfig()
    if not isinstance(section, dict):
        raise ConfigError("[tool.teststamp] in pyproject.toml must be a table")

    try:
        return TeststampConfig.model_validate(section)
    except ValidationError as exc:
        raise ConfigError(f"Invalid [tool.teststamp] configuration: {exc}") from exc
