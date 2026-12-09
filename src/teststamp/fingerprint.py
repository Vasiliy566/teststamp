"""Environment fingerprinting: OS, architecture, Python, lockfile, container."""

from __future__ import annotations

import hashlib
import platform
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Final

from teststamp.config import CiEnvironmentSettings
from teststamp.models import EnvironmentSnapshot

OS_RELEASE_PATH: Final[Path] = Path("/etc/os-release")
DOCKERENV_PATH: Final[Path] = Path("/.dockerenv")
CGROUP_PATH: Final[Path] = Path("/proc/1/cgroup")
HASH_CHUNK_BYTES: Final[int] = 65_536

_ARCH_ALIASES: Final[dict[str, str]] = {
    "amd64": "x86_64",
    "x64": "x86_64",
    "x86_64": "x86_64",
    "aarch64": "arm64",
    "arm64": "arm64",
}


def normalize_arch(raw_arch: str) -> str:
    """Normalize CPU architecture names (e.g. amd64 -> x86_64, aarch64 -> arm64)."""
    lowered = raw_arch.strip().lower()
    return _ARCH_ALIASES.get(lowered, lowered)


def normalize_os_family(raw_system: str) -> str:
    """Normalize platform.system() into a lowercase OS family identifier."""
    return raw_system.strip().lower()


def parse_os_release(content: str) -> str | None:
    """Parse /etc/os-release content into '<id>:<version_id>' or '<id>'."""
    values: dict[str, str] = {}
    for line in content.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key, raw_value = stripped.split("=", 1)
        values[key.strip()] = raw_value.strip().strip('"').strip("'")

    distro_id = values.get("ID")
    if not distro_id:
        return None
    version_id = values.get("VERSION_ID")
    if version_id:
        return f"{distro_id.lower()}:{version_id}"
    return distro_id.lower()


def detect_os_id(
    os_family: str,
    os_release_path: Path = OS_RELEASE_PATH,
) -> str | None:
    """Detect a normalized OS release identifier for Linux, macOS, or Windows."""
    if os_family == "linux" and os_release_path.is_file():
        return parse_os_release(os_release_path.read_text(encoding="utf-8", errors="replace"))
    if os_family == "darwin":
        mac_ver = platform.mac_ver()[0]
        return f"macos:{mac_ver}" if mac_ver else "macos"
    if os_family == "windows":
        win_ver = platform.version()
        return f"windows:{win_ver}" if win_ver else "windows"
    return None


def detect_in_container(
    dockerenv_path: Path = DOCKERENV_PATH,
    cgroup_path: Path = CGROUP_PATH,
) -> bool:
    """Detect whether execution is occurring inside a Linux container."""
    if dockerenv_path.exists():
        return True
    if cgroup_path.is_file():
        try:
            text = cgroup_path.read_text(encoding="utf-8", errors="replace").lower()
        except OSError:
            return False
        markers = ("docker", "containerd", "kubepods", "podman")
        return any(marker in text for marker in markers)
    return False


def compute_lockfile_hash(
    repo_root: Path,
    candidates: Sequence[str],
) -> tuple[str | None, str | None]:
    """Hash the first matching lockfile under repo_root. Return (filename, sha256)."""
    for rel_name in candidates:
        path = repo_root / rel_name
        if path.is_file():
            return rel_name, _sha256_file(path)
    return None, None


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(HASH_CHUNK_BYTES):
            digest.update(chunk)
    return digest.hexdigest()


def capture_environment(
    repo_root: Path,
    lockfiles: Sequence[str],
    env_settings: CiEnvironmentSettings,
) -> EnvironmentSnapshot:
    """Capture a full EnvironmentSnapshot for the current host or container."""
    os_family = normalize_os_family(platform.system())
    os_id = detect_os_id(os_family)
    arch = normalize_arch(platform.machine())
    python_version = f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"
    lockfile_name, lockfile_hash = compute_lockfile_hash(repo_root, lockfiles)
    in_container = detect_in_container() or (env_settings.teststamp_image_digest is not None)
    return EnvironmentSnapshot(
        os_family=os_family,
        os_id=os_id,
        arch=arch,
        python_version=python_version,
        lockfile_name=lockfile_name,
        lockfile_hash=lockfile_hash,
        in_container=in_container,
        docker_image=env_settings.teststamp_image,
        docker_image_digest=env_settings.teststamp_image_digest,
    )
