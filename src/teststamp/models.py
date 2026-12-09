"""Typed domain models and enums for teststamp."""

from __future__ import annotations

import json
from datetime import datetime
from enum import StrEnum
from typing import Final

from pydantic import BaseModel, ConfigDict, Field

SCHEMA_VERSION: Final[int] = 1
DEFAULT_NOTES_REF: Final[str] = "refs/notes/teststamp"
DEFAULT_SUITE_ID: Final[str] = "pytest"
DEFAULT_MAX_AGE_HOURS: Final[int] = 168


class StrictnessLevel(StrEnum):
    """Preset verification strictness profiles."""

    RELAXED = "relaxed"
    STANDARD = "standard"
    STRICT = "strict"


class SignatureScheme(StrEnum):
    """Supported cryptographic signature schemes for stamps."""

    SSH = "ssh"


class CiProvider(StrEnum):
    """Detected CI runtime provider."""

    LOCAL = "local"
    GITHUB = "github"
    GITLAB = "gitlab"
    GENERIC = "generic"


class VerificationStatus(StrEnum):
    """Outcome of verifying a commit stamp against the configured policy."""

    SKIP = "skip"
    RUN = "run"


class VerificationReason(StrEnum):
    """Machine-readable reason explaining a verification decision."""

    VALID_STAMP = "valid_stamp"
    IGNORED_BY_OVERRIDE = "ignored_by_override"
    PROTECTED_BRANCH = "protected_branch"
    DIRTY_WORKTREE = "dirty_worktree"
    NO_STAMP = "no_stamp"
    INVALID_STAMP_FORMAT = "invalid_stamp_format"
    TREE_HASH_MISMATCH = "tree_hash_mismatch"
    EXIT_CODE_NONZERO = "exit_code_nonzero"
    STAMP_NOT_CLEAN = "stamp_not_clean"
    STAMP_EXPIRED = "stamp_expired"
    LOCKFILE_MISMATCH = "lockfile_mismatch"
    PYTHON_VERSION_MISMATCH = "python_version_mismatch"
    OS_MISMATCH = "os_mismatch"
    ARCH_MISMATCH = "arch_mismatch"
    DOCKER_REQUIRED = "docker_required"
    IMAGE_DIGEST_MISMATCH = "image_digest_mismatch"
    SIGNATURE_REQUIRED = "signature_required"
    SIGNATURE_INVALID = "signature_invalid"


class EnvironmentSnapshot(BaseModel):
    """Captured execution environment metadata for a test run."""

    model_config = ConfigDict(frozen=True)

    os_family: str = Field(min_length=1)
    os_id: str | None = None
    arch: str = Field(min_length=1)
    python_version: str = Field(min_length=1)
    lockfile_name: str | None = None
    lockfile_hash: str | None = None
    in_container: bool = False
    docker_image: str | None = None
    docker_image_digest: str | None = None

    @property
    def python_minor(self) -> str:
        """Return major.minor segment of python_version."""
        parts = self.python_version.split(".")
        if len(parts) >= 2:
            return f"{parts[0]}.{parts[1]}"
        return self.python_version


class StampSignature(BaseModel):
    """Cryptographic signature attached to a stamp record."""

    model_config = ConfigDict(frozen=True)

    scheme: SignatureScheme
    principal: str = Field(min_length=1)
    namespace: str = Field(min_length=1)
    armored_signature: str = Field(min_length=1)


class StampRecord(BaseModel):
    """Attestation record for a single test suite execution on a commit."""

    model_config = ConfigDict(frozen=True)

    suite_id: str = Field(min_length=1)
    command: tuple[str, ...]
    commit_sha: str = Field(min_length=7)
    tree_hash: str = Field(min_length=7)
    worktree_clean: bool
    exit_code: int
    passed_count: int | None = None
    is_full_suite: bool = True
    recorded_nodeids: tuple[str, ...] = ()
    duration_seconds: float = Field(ge=0.0)
    created_at: datetime
    environment: EnvironmentSnapshot
    signature: StampSignature | None = None

    def canonical_payload_bytes(self) -> bytes:
        """Serialize the record without its signature into deterministic JSON bytes."""
        unsigned = self.model_copy(update={"signature": None})
        payload = unsigned.model_dump(mode="json")
        return json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")


class NoteEnvelope(BaseModel):
    """Top-level JSON document stored in refs/notes/teststamp for a commit."""

    model_config = ConfigDict(frozen=True)

    schema_version: int = Field(default=SCHEMA_VERSION, ge=1)
    stamps: dict[str, StampRecord] = Field(default_factory=dict)

    def with_stamp(self, record: StampRecord) -> NoteEnvelope:
        """Return a new envelope containing the added or updated stamp record."""
        updated = dict(self.stamps)
        updated[record.suite_id] = record
        return NoteEnvelope(schema_version=self.schema_version, stamps=updated)


class VerificationResult(BaseModel):
    """Structured result of verifying whether a suite can be skipped."""

    model_config = ConfigDict(frozen=True)

    status: VerificationStatus
    reason: VerificationReason
    message: str
    suite_id: str
    branch: str | None = None
    commit_sha: str | None = None
    stamp: StampRecord | None = None
    skippable_nodeids: tuple[str, ...] = ()
    skip_all: bool = False
