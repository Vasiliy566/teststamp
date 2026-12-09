# teststamp

[![PyPI version](https://img.shields.io/pypi/v/teststamp.svg)](https://pypi.org/project/teststamp/)
[![Python versions](https://img.shields.io/pypi/pyversions/teststamp.svg)](https://pypi.org/project/teststamp/)
[![CI](https://github.com/Vasiliy566/teststamp/actions/workflows/ci.yml/badge.svg)](https://github.com/Vasiliy566/teststamp/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](https://github.com/Vasiliy566/teststamp/blob/main/LICENSE)

**Agent-first test attestation via `git notes`.**  
Run tests once locally (or inside a CI-matching Docker container), stamp the clean commit in `refs/notes/teststamp`, and let CI skip redundant runs on feature branches — while **always** running the full suite on `main`/`master`.

---

## Why `teststamp`?

In modern agentic development, AI coding agents and developers already run the full test suite locally right before pushing. Re-running the exact same tests minutes later on every push to a feature branch wastes CI minutes and slows down feedback loops.

`teststamp` solves this with **zero external infrastructure**:
- **Stored in `git notes` (`refs/notes/teststamp`)** — zero extra files in your repo, zero noisy commit diffs, zero merge conflicts.
- **Safe by default** — skips verified runs on feature branches / PRs; **always re-runs** on `main` and `master`.
- **Configurable strictness** — start with `relaxed` (default), tighten to `standard` or `strict` (isolated Docker container matching CI OS/arch/Python/image digest + optional SSH signing via `ssh-keygen`).
- **Pytest-native + runner-agnostic** — ships a `pytest` plugin (with scoped per-test skipping and exit code `0`) and a generic CLI (`teststamp run`, `teststamp verify`) for any command.
- **Built for AI agents** — every CLI command supports `--json`, and the package bundles an installable `SKILL.md`.

---

## Quick Start

### 1. Install
```bash
pip install teststamp
# or with uv:
uv add --dev teststamp
```

### 2. Install the Agent Skill (for Claude Code, Codex, Antigravity, Cursor, etc.)
```bash
teststamp skill install
# Installs to .agents/skills/teststamp/SKILL.md (or pass --target ~/.agents/skills/teststamp/SKILL.md)
```

### 3. Record a local stamp on a clean commit
```bash
git commit -am "feat: add parser"

# With pytest plugin (captures exact passed nodeids for scoped skipping):
pytest --teststamp-record

# Or via generic CLI (works with pytest, mypy, ruff, etc.):
teststamp run -- pytest

# Push commit + git notes:
git push && teststamp push
```

### 4. Verify in CI (GitHub Actions / GitLab CI)
```yaml
- uses: actions/checkout@v4
  with:
    fetch-depth: 0
- name: Fetch teststamp notes
  run: git fetch origin +refs/notes/teststamp:refs/notes/teststamp || true
- name: Run pytest
  run: pytest --teststamp-verify
```

On a feature branch / PR with a valid stamp, pytest marks attested tests as `SKIPPED (teststamp verified ...)` and exits with code **`0`**.  
On `main` / `master` (or when `TESTSTAMP_IGNORE=1` / `--teststamp-ignore` is set), pytest ignores stamps and runs everything.

---

## Strictness Levels (`[tool.teststamp]` in `pyproject.toml`)

| Preset | Checks performed | Best for |
|---|---|---|
| `relaxed` *(default)* | Clean worktree, `tree_hash`, `exit_code == 0`, `lockfile_hash` (if present), TTL (`max_age_hours`), branch not in `always_run_branches` | Fast local/agent → PR feedback loops |
| `standard` | Everything in `relaxed` + required lockfile, matching `python` major.minor, matching `os_family` | Teams on uniform Linux/macOS setups |
| `strict` | Everything in `standard` + exact Python version, exact OS release (`/etc/os-release`), matching CPU `arch`, `in_container == true` (+ optional `expected_image_digest` & SSH `require_signature`) | Reproducible Docker-isolated local runs matching CI 1:1 |

Every check can also be individually overridden in `pyproject.toml`:

```toml
[tool.teststamp]
strictness = "strict"
always_run_branches = ["main", "master"]
max_age_hours = 168
auto_verify_in_ci = true

# Optional Docker & SSH signing settings:
docker_image = "python:3.11-slim"
expected_image_digest = "python@sha256:..."
require_signature = true
allowed_signers = ".teststamp/allowed_signers"
```

### Strict Docker + SSH Signing Workflow
```bash
# Run tests inside the exact CI Docker image and sign the note with your SSH key:
teststamp run --docker python:3.11-slim --sign -- pytest
teststamp push
```
*(Docker and `ssh-keygen` are optional system tools — `teststamp` requires no Docker Python SDK or third-party crypto packages.)*

---

## CLI Reference (all commands support `--json`)

```bash
teststamp status --json                      # Inspect HEAD, policy, suites, next_action
teststamp run [--docker IMG] [--sign] -- CMD # Execute CMD and stamp HEAD if exit 0
teststamp verify [--suite NAME] [--json]     # Exit 0 if skippable, 1 if tests must run
teststamp push [--remote origin]             # Push refs/notes/teststamp
teststamp fetch [--remote origin]            # Fetch refs/notes/teststamp
teststamp init --strictness strict --ci github --configure-git-sync
teststamp skill show                         # Print bundled agent SKILL.md
teststamp skill install [--target PATH]      # Install agent SKILL.md
```

---

## License

MIT
