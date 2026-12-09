---
name: teststamp
description: Run tests locally (or inside a CI-matching Docker image), stamp the clean git commit in refs/notes/teststamp, and push notes so CI skips redundant runs on feature branches while always re-running on main/master.
---

# teststamp — Agent Workflow

Use `teststamp` whenever a repository is configured with `[tool.teststamp]` in `pyproject.toml` (or uses `pytest --teststamp-verify` in CI) so that tests you already ran locally do not waste CI time on feature branches.

## Core Rules

1. **Commit before stamping.** Never stamp a dirty worktree. Commit (or stash) all tracked and untracked changes first.
2. **Never fabricate or bypass stamps.** Always execute the real test suite via `teststamp run -- ...` or `pytest --teststamp-record`.
3. **Respect the repo's strictness policy.** Inspect `teststamp status --json` first to see whether the repo is in `relaxed`, `standard`, or `strict` mode (Docker and/or SSH signing).
4. **Always push notes alongside code.** Git does not push `refs/notes/teststamp` by default unless configured; run `teststamp push` whenever you `git push`.
5. **Expect full re-runs on protected branches.** By default, `main` and `master` ignore local stamps in CI and always execute the full test suite.

## Step-by-Step Procedure

### 1. Inspect current repo state and policy
```bash
teststamp status --json
```
Read the JSON fields:
- `worktree_clean`: must be `true` before stamping.
- `strictness`: `relaxed` | `standard` | `strict`.
- `verification_status`: `"skip"` means `HEAD` already has a valid stamp; `"run"` means tests need to be executed and stamped.
- `next_action`: recommended next command.

### 2. Commit your changes
```bash
git status --short
git add -A
git commit -m "feat: ..."
```

### 3. Run and stamp tests

**Relaxed / Standard mode (host execution):**
```bash
# Preferred for pytest (captures per-test nodeids for scoped skipping):
pytest --teststamp-record

# Or generic wrapper for pytest / mypy / ruff / any command:
teststamp run --json -- pytest
teststamp run --suite mypy --json -- mypy src
```

**Strict Docker mode (matches CI container OS, arch, Python, and image digest):**
```bash
teststamp run --docker python:3.11-slim --json -- pytest
```

**With SSH cryptographic signing (when `require_signature = true`):**
```bash
pytest --teststamp-record --teststamp-sign
# or:
teststamp run --docker python:3.11-slim --sign --json -- pytest
```

### 4. Push branch and git notes
```bash
git push
teststamp push --json
```
*(Optional one-time setup per clone: `teststamp init --configure-git-sync` adds push/fetch refspecs so plain `git push` syncs notes too.)*

## CI Integration Check

To verify how CI will evaluate `HEAD` right now:
```bash
teststamp verify --no-fetch --json
```
- Exit code `0` (`status: "skip"`): CI on a feature branch will skip verified tests.
- Exit code `1` (`status: "run"`): inspect `reason` and fix:
  - `dirty_worktree` → commit changes first.
  - `protected_branch` → expected on `main`/`master`; CI always runs full suite.
  - `docker_required` / `os_mismatch` / `arch_mismatch` / `image_digest_mismatch` → re-run with `teststamp run --docker <ci-image> -- pytest`.
  - `signature_required` / `signature_invalid` → re-run with `--sign` using a key listed in `allowed_signers`.
  - `lockfile_mismatch` → dependencies changed since last stamp; re-run and re-stamp.
  - `stamp_expired` → stamp exceeded `max_age_hours`; re-run and re-stamp.
