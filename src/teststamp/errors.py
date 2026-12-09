"""Domain exception hierarchy for teststamp."""

from __future__ import annotations

from typing import ClassVar


class TeststampError(Exception):
    """Base error for all teststamp operations."""

    __test__: ClassVar[bool] = False


class ConfigError(TeststampError):
    """Raised when configuration cannot be parsed or is invalid."""


class GitCommandError(TeststampError):
    """Raised when a git subprocess invocation fails."""

    def __init__(self, command: tuple[str, ...], returncode: int, stderr: str) -> None:
        self.command = command
        self.returncode = returncode
        self.stderr = stderr
        super().__init__(
            f"Git command {' '.join(command)} failed (exit {returncode}): {stderr.strip()}"
        )


class DirtyWorktreeError(TeststampError):
    """Raised when attempting to stamp a repository with uncommitted changes."""


class DockerCommandError(TeststampError):
    """Raised when a docker subprocess invocation fails or docker is unavailable."""

    def __init__(self, command: tuple[str, ...], returncode: int, stderr: str) -> None:
        self.command = command
        self.returncode = returncode
        self.stderr = stderr
        super().__init__(
            f"Docker command {' '.join(command)} failed (exit {returncode}): {stderr.strip()}"
        )


class SigningError(TeststampError):
    """Raised when creating or verifying a cryptographic stamp signature fails."""


class StampFormatError(TeststampError):
    """Raised when a git note cannot be decoded into a valid teststamp payload."""
