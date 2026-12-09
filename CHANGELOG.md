# Changelog

All notable changes to `teststamp` are documented in this file.

## [0.1.0] - 2026-12-10

### Added
- Core library storing multi-suite test attestations in `git notes` (`refs/notes/teststamp`) with zero external infrastructure.
- Configurable strictness presets (`relaxed`, `standard`, `strict`) and granular overrides in `[tool.teststamp]` (`pyproject.toml`).
- Safe default branch policy: skips verified commits on feature branches / PRs and always runs the full suite on `main` / `master`.
- Native `pytest` (`pytest11`) plugin with `--teststamp-record`, `--teststamp-verify`, `--teststamp-ignore`, `--teststamp-suite`, `--teststamp-sign`, scoped per-test skipping, and clean exit code `0`.
- Optional Docker execution runner (`teststamp run --docker <image> -- <cmd>`) capturing exact container OS release, architecture, Python version, and image digest without requiring a Python Docker SDK.
- Optional SSH cryptographic signing and verification (`ssh-keygen -Y sign|verify` + `allowed_signers`) without third-party crypto dependencies.
- Agent-first CLI with `--json` output across all commands and bundled installable `SKILL.md` (`teststamp skill install` / `teststamp skill show`).
- Automatic CI branch detection for GitHub Actions and GitLab CI.
