"""teststamp — Agent-first test attestation via git notes."""

from __future__ import annotations

from teststamp.config import CiEnvironmentSettings, ResolvedPolicy, TeststampConfig, load_config
from teststamp.errors import (
    ConfigError,
    DirtyWorktreeError,
    DockerCommandError,
    GitCommandError,
    SigningError,
    StampFormatError,
    TeststampError,
)
from teststamp.models import (
    DEFAULT_NOTES_REF,
    DEFAULT_SUITE_ID,
    CiProvider,
    EnvironmentSnapshot,
    NoteEnvelope,
    SignatureScheme,
    StampRecord,
    StampSignature,
    StrictnessLevel,
    VerificationReason,
    VerificationResult,
    VerificationStatus,
)
from teststamp.service import (
    RecordStampRequest,
    RunCommandOutcome,
    RunCommandRequest,
    ServiceDeps,
    StatusSummary,
    TeststampService,
    create_service,
)

__all__ = [
    "DEFAULT_NOTES_REF",
    "DEFAULT_SUITE_ID",
    "CiEnvironmentSettings",
    "CiProvider",
    "ConfigError",
    "DirtyWorktreeError",
    "DockerCommandError",
    "EnvironmentSnapshot",
    "GitCommandError",
    "NoteEnvelope",
    "RecordStampRequest",
    "ResolvedPolicy",
    "RunCommandOutcome",
    "RunCommandRequest",
    "ServiceDeps",
    "SignatureScheme",
    "SigningError",
    "StampFormatError",
    "StampRecord",
    "StampSignature",
    "StatusSummary",
    "StrictnessLevel",
    "TeststampConfig",
    "TeststampError",
    "TeststampService",
    "VerificationReason",
    "VerificationResult",
    "VerificationStatus",
    "create_service",
    "load_config",
]
