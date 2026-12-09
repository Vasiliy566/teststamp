"""Tests for optional Docker runner command generation, parsing, and live smoke."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from teststamp.docker_runner import (
    PROBE_SEPARATOR,
    ContainerRunSpec,
    SubprocessDockerRunner,
    build_docker_run_command,
    parse_image_inspect_output,
    parse_runtime_probe_output,
)


def test_build_docker_run_command_includes_mount_platform_and_args(tmp_path: Path) -> None:
    spec = ContainerRunSpec(
        image="python:3.11-slim",
        command=("pytest", "-q"),
        repo_root=tmp_path,
        lockfiles=("uv.lock",),
        platform_spec="linux/amd64",
        extra_args=("-e", "FOO=bar"),
    )
    cmd = build_docker_run_command("docker", spec)
    assert cmd == (
        "docker",
        "run",
        "--rm",
        "--platform",
        "linux/amd64",
        "-v",
        f"{tmp_path.resolve()}:/workspace",
        "-w",
        "/workspace",
        "-e",
        "FOO=bar",
        "python:3.11-slim",
        "pytest",
        "-q",
    )


def test_parse_image_inspect_output_handles_repo_digest_and_fallback() -> None:
    with_digest = '["python@sha256:abc123"]|||sha256:localid|||linux|||amd64'
    parsed = parse_image_inspect_output(with_digest)
    assert parsed.digest == "python@sha256:abc123"
    assert parsed.os_family == "linux"
    assert parsed.arch == "x86_64"

    local_only = "[]|||sha256:localonly|||linux|||arm64"
    parsed_local = parse_image_inspect_output(local_only)
    assert parsed_local.digest == "sha256:localonly"
    assert parsed_local.arch == "arm64"


def test_parse_runtime_probe_output() -> None:
    raw = f'ID=debian\nVERSION_ID="12"\n{PROBE_SEPARATOR}\nPython 3.11.11\n'
    os_id, py_ver = parse_runtime_probe_output(raw)
    assert os_id == "debian:12"
    assert py_ver == "3.11.11"


_PREFERRED_LOCAL_IMAGE_PREFIXES = ("python:", "alpine:", "debian:", "ubuntu:", "busybox:")


def _find_local_docker_image() -> str | None:
    if shutil.which("docker") is None:
        return None
    proc = subprocess.run(
        ("docker", "images", "--format", "{{.Repository}}:{{.Tag}}"),
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        return None
    for line in proc.stdout.splitlines():
        candidate = line.strip()
        if (
            candidate
            and "<none>" not in candidate
            and candidate.startswith(_PREFERRED_LOCAL_IMAGE_PREFIXES)
        ):
            return candidate
    return None


def test_docker_runner_live_smoke_if_local_image_available(tmp_path: Path) -> None:
    image = _find_local_docker_image()
    if image is None:
        pytest.skip("No local POSIX base Docker image cached")

    tmp_path.chmod(0o755)
    lock = tmp_path / "pyproject.toml"
    lock.write_text("[project]\nname='smoke'\n", encoding="utf-8")
    lock.chmod(0o644)
    runner = SubprocessDockerRunner()
    outcome = runner.run(
        ContainerRunSpec(
            image=image,
            command=("sh", "-c", "test -f /workspace/pyproject.toml"),
            repo_root=tmp_path,
            lockfiles=("pyproject.toml",),
            extra_args=("--entrypoint", ""),
        )
    )
    assert outcome.exit_code == 0
    assert outcome.environment is not None
    assert outcome.environment.in_container is True
    assert outcome.environment.docker_image == image
    assert outcome.environment.docker_image_digest is not None
    assert outcome.environment.lockfile_name == "pyproject.toml"
