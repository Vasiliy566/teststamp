"""Integration tests for SSH signing and verification via real ssh-keygen."""

from __future__ import annotations

import shutil
import subprocess
from datetime import UTC, datetime
from pathlib import Path

import pytest

from teststamp.config import TeststampConfig
from teststamp.models import (
    EnvironmentSnapshot,
    StampRecord,
    VerificationReason,
    VerificationStatus,
)
from teststamp.signing import SshKeygenSigner
from teststamp.verifier import StampVerifier, VerificationContext


def _create_ed25519_keypair(tmp_path: Path, principal: str) -> tuple[Path, Path]:
    key_path = tmp_path / "id_ed25519"
    subprocess.run(
        ("ssh-keygen", "-t", "ed25519", "-N", "", "-f", str(key_path)),
        capture_output=True,
        text=True,
        check=True,
    )
    pub_key = key_path.with_suffix(".pub").read_text(encoding="utf-8").strip()
    allowed_signers = tmp_path / "allowed_signers"
    allowed_signers.write_text(f"{principal} {pub_key}\n", encoding="utf-8")
    return key_path, allowed_signers


def _record() -> StampRecord:
    return StampRecord(
        suite_id="pytest",
        command=("pytest",),
        commit_sha="1234567890abcdef",
        tree_hash="abcdef1234567890",
        worktree_clean=True,
        exit_code=0,
        duration_seconds=0.42,
        created_at=datetime(2026, 12, 10, 10, 0, tzinfo=UTC),
        environment=EnvironmentSnapshot(
            os_family="linux",
            os_id="debian:12",
            arch="x86_64",
            python_version="3.11.9",
        ),
    )


@pytest.mark.skipif(shutil.which("ssh-keygen") is None, reason="ssh-keygen not installed")
def test_ssh_sign_verify_and_tamper_detection(tmp_path: Path) -> None:
    principal = "dev@example.com"
    key_path, allowed_signers = _create_ed25519_keypair(tmp_path, principal)
    signer = SshKeygenSigner()

    base_record = _record()
    signature = signer.sign(base_record, key_path, principal)
    signed_record = base_record.model_copy(update={"signature": signature})

    assert signer.verify(signed_record, allowed_signers) is True

    # Tampering with any field must invalidate the signature
    tampered_tree = signed_record.model_copy(update={"tree_hash": "0000000000000000"})
    assert signer.verify(tampered_tree, allowed_signers) is False

    tampered_duration = signed_record.model_copy(update={"duration_seconds": 99.0})
    assert signer.verify(tampered_duration, allowed_signers) is False

    # End-to-end with StampVerifier requiring signature
    policy = TeststampConfig(
        require_signature=True,
        allowed_signers=str(allowed_signers),
    ).resolve_policy(tmp_path)
    verifier = StampVerifier(policy=policy, signer=signer)
    context = VerificationContext(
        suite_id="pytest",
        commit_sha=base_record.commit_sha,
        tree_hash=base_record.tree_hash,
        branch="feature/signed",
        worktree_clean=True,
        current_env=base_record.environment,
        now=datetime(2026, 12, 10, 10, 30, tzinfo=UTC),
    )

    assert verifier.verify(context, base_record).reason is VerificationReason.SIGNATURE_REQUIRED
    assert (
        verifier.verify(context, tampered_duration).reason is VerificationReason.SIGNATURE_INVALID
    )
    ok = verifier.verify(context, signed_record)
    assert ok.status is VerificationStatus.SKIP
    assert ok.reason is VerificationReason.VALID_STAMP
