"""Optional Docker container execution and metadata probing via docker CLI."""

from __future__ import annotations

import json
import re
import subprocess
import time
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final, Protocol

from teststamp.errors import DockerCommandError
from teststamp.fingerprint import (
    compute_lockfile_hash,
    normalize_arch,
    normalize_os_family,
    parse_os_release,
)
from teststamp.models import EnvironmentSnapshot

DOCKER_INSPECT_TIMEOUT_SECONDS: Final[float] = 30.0
DOCKER_PROBE_TIMEOUT_SECONDS: Final[float] = 30.0
PROBE_SEPARATOR: Final[str] = "---TESTSTAMP-PY---"
PYTHON_VERSION_RE: Final[re.Pattern[str]] = re.compile(r"Python\s+(\d+\.\d+\.\d+)")


@dataclass(frozen=True)
class ContainerRunSpec:
    """Parameters for running a test command inside a Docker container."""

    image: str
    command: tuple[str, ...]
    repo_root: Path
    lockfiles: tuple[str, ...]
    platform_spec: str | None = None
    workdir: str = "/workspace"
    extra_args: tuple[str, ...] = ()


@dataclass(frozen=True)
class ContainerRunOutcome:
    """Result of executing a command inside a container."""

    exit_code: int
    duration_seconds: float
    environment: EnvironmentSnapshot | None


class ContainerRunner(Protocol):
    """Abstract interface for executing commands inside an isolated container."""

    def run(self, spec: ContainerRunSpec) -> ContainerRunOutcome:
        """Execute spec.command inside spec.image and capture container environment."""
        ...


@dataclass(frozen=True)
class _ImageInspection:
    digest: str | None
    os_family: str
    arch: str


class SubprocessDockerRunner:
    """ContainerRunner backed by the system `docker` CLI (no Python SDK required)."""

    def __init__(self, docker_bin: str = "docker") -> None:
        self._bin = docker_bin

    def run(self, spec: ContainerRunSpec) -> ContainerRunOutcome:
        """Run the test command inside Docker, then inspect image & runtime if it passed."""
        run_cmd = build_docker_run_command(self._bin, spec)
        started = time.monotonic()
        try:
            proc = subprocess.run(run_cmd, check=False)
        except OSError as exc:
            raise DockerCommandError(run_cmd, -1, str(exc)) from exc
        duration = round(time.monotonic() - started, 3)

        if proc.returncode != 0:
            return ContainerRunOutcome(
                exit_code=proc.returncode,
                duration_seconds=duration,
                environment=None,
            )

        inspection = self._inspect_image(spec.image)
        os_id, python_version = self._probe_runtime(spec.image, spec.platform_spec)
        lockfile_name, lockfile_hash = compute_lockfile_hash(spec.repo_root, spec.lockfiles)
        env = EnvironmentSnapshot(
            os_family=inspection.os_family,
            os_id=os_id,
            arch=inspection.arch,
            python_version=python_version,
            lockfile_name=lockfile_name,
            lockfile_hash=lockfile_hash,
            in_container=True,
            docker_image=spec.image,
            docker_image_digest=inspection.digest,
        )
        return ContainerRunOutcome(
            exit_code=0,
            duration_seconds=duration,
            environment=env,
        )

    def _inspect_image(self, image: str) -> _ImageInspection:
        cmd = (
            self._bin,
            "image",
            "inspect",
            "--format",
            "{{json .RepoDigests}}|||{{.Id}}|||{{.Os}}|||{{.Architecture}}",
            image,
        )
        proc = _run_captured(cmd, DOCKER_INSPECT_TIMEOUT_SECONDS)
        return parse_image_inspect_output(proc.stdout)

    def _probe_runtime(self, image: str, platform_spec: str | None) -> tuple[str | None, str]:
        script = (
            "cat /etc/os-release 2>/dev/null || true; "
            f"printf '\\n{PROBE_SEPARATOR}\\n'; "
            "python3 --version 2>&1 || python --version 2>&1 || true"
        )
        cmd_parts: list[str] = [self._bin, "run", "--rm"]
        if platform_spec is not None:
            cmd_parts.extend(["--platform", platform_spec])
        cmd_parts.extend(["--entrypoint", "sh", image, "-c", script])
        proc = _run_captured(tuple(cmd_parts), DOCKER_PROBE_TIMEOUT_SECONDS)
        return parse_runtime_probe_output(proc.stdout)


def build_docker_run_command(docker_bin: str, spec: ContainerRunSpec) -> tuple[str, ...]:
    """Build the deterministic `docker run` argument tuple for a ContainerRunSpec."""
    parts: list[str] = [docker_bin, "run", "--rm"]
    if spec.platform_spec is not None:
        parts.extend(["--platform", spec.platform_spec])
    parts.extend(
        [
            "-v",
            f"{spec.repo_root.resolve()}:{spec.workdir}",
            "-w",
            spec.workdir,
            *spec.extra_args,
            spec.image,
            *spec.command,
        ]
    )
    return tuple(parts)


def parse_image_inspect_output(stdout: str) -> _ImageInspection:
    """Parse formatted `docker image inspect` output into digest, os_family, and arch."""
    parts = stdout.strip().split("|||")
    if len(parts) != 4:
        return _ImageInspection(digest=None, os_family="linux", arch="unknown")

    digests_json, image_id, raw_os, raw_arch = parts
    digest: str | None = None
    try:
        parsed_digests: object = json.loads(digests_json)
    except json.JSONDecodeError:
        parsed_digests = []
    if isinstance(parsed_digests, list) and parsed_digests:
        first = parsed_digests[0]
        if isinstance(first, str) and first.strip():
            digest = first.strip()
    if digest is None and image_id.strip():
        digest = image_id.strip()

    os_family = normalize_os_family(raw_os) if raw_os.strip() else "linux"
    arch = normalize_arch(raw_arch) if raw_arch.strip() else "unknown"
    return _ImageInspection(digest=digest, os_family=os_family, arch=arch)


def parse_runtime_probe_output(stdout: str) -> tuple[str | None, str]:
    """Extract (os_id, python_version) from container runtime probe stdout."""
    if PROBE_SEPARATOR in stdout:
        os_part, py_part = stdout.split(PROBE_SEPARATOR, 1)
    else:
        os_part, py_part = stdout, ""

    os_id = parse_os_release(os_part)
    match = PYTHON_VERSION_RE.search(py_part)
    python_version = match.group(1) if match is not None else "unknown"
    return os_id, python_version


def _run_captured(cmd: Sequence[str], timeout: float) -> subprocess.CompletedProcess[str]:
    cmd_tuple = tuple(cmd)
    try:
        proc = subprocess.run(
            cmd_tuple,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise DockerCommandError(cmd_tuple, -1, str(exc)) from exc
    if proc.returncode != 0:
        raise DockerCommandError(cmd_tuple, proc.returncode, proc.stderr)
    return proc
