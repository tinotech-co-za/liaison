## What this changes

<!-- One or two sentences. Link the issue it closes: "Closes #123". -->

## Why

<!-- The problem this solves, or the decision behind the approach. -->

## How it was checked

<!-- Tests added or changed, and anything you ran by hand. -->

## Checklist

- [ ] `ruff check .` and `ruff format --check .` pass
- [ ] `pytest` passes
- [ ] `bash scripts/leak-check.sh` passes
- [ ] Tests added or updated (a bug fix has a test that fails without it)
- [ ] Docs updated if behaviour changed (`README.md`, `SETUP.md`, `docs/`)
- [ ] `CHANGELOG.md` has a line under "Unreleased" for anything a user would notice
