"""Optional SSH cryptographic signing and verification via ssh-keygen."""

from __future__ import annotations

import subprocess
import tempfile
from pathlib import Path
from typing import Final, Protocol

from teststamp.errors import SigningError
from teststamp.models import SignatureScheme, StampRecord, StampSignature

SSH_NAMESPACE: Final[str] = "teststamp"
SSH_KEYGEN_TIMEOUT_SECONDS: Final[float] = 15.0


class StampSigner(Protocol):
    """Abstract interface for signing and verifying StampRecord payloads."""

    def sign(self, record: StampRecord, key_path: Path, principal: str) -> StampSignature:
        """Create a cryptographic signature over record's canonical payload."""
        ...

    def verify(self, record: StampRecord, allowed_signers: Path) -> bool:
        """Verify record's signature against allowed_signers."""
        ...


class SshKeygenSigner:
    """StampSigner backed by OpenSSH `ssh-keygen -Y sign|verify`."""

    def __init__(self, ssh_keygen_bin: str = "ssh-keygen") -> None:
        self._bin = ssh_keygen_bin

    def sign(self, record: StampRecord, key_path: Path, principal: str) -> StampSignature:
        """Sign canonical record bytes using an SSH private key."""
        resolved_key = key_path.expanduser()
        if not resolved_key.is_file():
            raise SigningError(f"SSH signing key not found: {resolved_key}")

        payload = record.canonical_payload_bytes()
        with tempfile.TemporaryDirectory(prefix="teststamp-sign-") as tmp:
            payload_path = Path(tmp) / "payload.json"
            payload_path.write_bytes(payload)
            cmd = (
                self._bin,
                "-Y",
                "sign",
                "-f",
                str(resolved_key),
                "-n",
                SSH_NAMESPACE,
                str(payload_path),
            )
            proc = _run_ssh_keygen(cmd)
            if proc.returncode != 0:
                stderr_text = proc.stderr.decode("utf-8", errors="replace").strip()
                raise SigningError(f"ssh-keygen sign failed: {stderr_text}")
            sig_path = payload_path.with_suffix(".json.sig")
            if not sig_path.is_file():
                raise SigningError("ssh-keygen sign succeeded but produced no .sig file")
            armored = sig_path.read_text(encoding="utf-8").strip()

        return StampSignature(
            scheme=SignatureScheme.SSH,
            principal=principal,
            namespace=SSH_NAMESPACE,
            armored_signature=armored,
        )

    def verify(self, record: StampRecord, allowed_signers: Path) -> bool:
        """Verify an attached SSH signature against an OpenSSH allowed_signers file."""
        signature = record.signature
        if signature is None or signature.scheme is not SignatureScheme.SSH:
            return False

        resolved_signers = allowed_signers.expanduser()
        if not resolved_signers.is_file():
            raise SigningError(f"allowed_signers file not found: {resolved_signers}")

        payload = record.canonical_payload_bytes()
        with tempfile.TemporaryDirectory(prefix="teststamp-verify-") as tmp:
            sig_path = Path(tmp) / "payload.sig"
            sig_path.write_text(signature.armored_signature + "\n", encoding="utf-8")
            cmd = (
                self._bin,
                "-Y",
                "verify",
                "-f",
                str(resolved_signers),
                "-I",
                signature.principal,
                "-n",
                signature.namespace,
                "-s",
                str(sig_path),
            )
            proc = _run_ssh_keygen(cmd, input_bytes=payload)
            return proc.returncode == 0


def _run_ssh_keygen(
    cmd: tuple[str, ...],
    *,
    input_bytes: bytes | None = None,
) -> subprocess.CompletedProcess[bytes]:
    try:
        return subprocess.run(
            cmd,
            input=input_bytes,
            capture_output=True,
            timeout=SSH_KEYGEN_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise SigningError(f"Failed to execute {cmd[0]}: {exc}") from exc
