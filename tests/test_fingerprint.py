"""Tests for environment fingerprinting utilities."""

from __future__ import annotations

from pathlib import Path

from teststamp.fingerprint import (
    compute_lockfile_hash,
    detect_in_container,
    normalize_arch,
    parse_os_release,
)


def test_normalize_arch_aliases() -> None:
    assert normalize_arch("amd64") == "x86_64"
    assert normalize_arch("X86_64") == "x86_64"
    assert normalize_arch("aarch64") == "arm64"
    assert normalize_arch("arm64") == "arm64"


def test_parse_os_release_extracts_id_and_version() -> None:
    debian = 'PRETTY_NAME="Debian GNU/Linux 12 (bookworm)"\nID=debian\nVERSION_ID="12"\n'
    assert parse_os_release(debian) == "debian:12"

    alpine = "ID=alpine\nVERSION_ID=3.20.1\n"
    assert parse_os_release(alpine) == "alpine:3.20.1"

    rolling = "ID=arch\n"
    assert parse_os_release(rolling) == "arch"

    assert parse_os_release("# comment only\n") is None


def test_detect_in_container_checks_dockerenv_and_cgroup(tmp_path: Path) -> None:
    dockerenv = tmp_path / ".dockerenv"
    cgroup = tmp_path / "cgroup"
    assert detect_in_container(dockerenv, cgroup) is False

    cgroup.write_text("0::/system.slice/docker-1234.scope\n", encoding="utf-8")
    assert detect_in_container(dockerenv, cgroup) is True

    cgroup.write_text("0::/user.slice\n", encoding="utf-8")
    assert detect_in_container(dockerenv, cgroup) is False

    dockerenv.write_text("", encoding="utf-8")
    assert detect_in_container(dockerenv, cgroup) is True


def test_compute_lockfile_hash_uses_priority_and_detects_changes(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text("[project]\nname='x'\n", encoding="utf-8")
    name1, hash1 = compute_lockfile_hash(tmp_path, ("uv.lock", "pyproject.toml"))
    assert name1 == "pyproject.toml"
    assert hash1 is not None

    lock_path = tmp_path / "uv.lock"
    lock_path.write_text("version = 1\n", encoding="utf-8")
    name2, hash2 = compute_lockfile_hash(tmp_path, ("uv.lock", "pyproject.toml"))
    assert name2 == "uv.lock"
    assert hash2 is not None
    assert hash2 != hash1

    lock_path.write_text("version = 2\n", encoding="utf-8")
    _, hash3 = compute_lockfile_hash(tmp_path, ("uv.lock", "pyproject.toml"))
    assert hash3 != hash2
