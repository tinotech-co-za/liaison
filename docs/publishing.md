# Publishing a release

These are the steps a maintainer follows to publish Liaison to PyPI. Releases are made by pushing a version tag. The
`release` workflow builds the package, checks it, creates a GitHub release and publishes to PyPI using trusted
publishing, so no API token is stored in the repository or in GitHub.

The PyPI project is `liaison-sync`. The import package and the commands are `liaison` and `liaison-mcp`.

## One time setup

### 1. Create the `pypi` environment on GitHub

1. In the repository, open **Settings**, then **Environments**, then **New environment**.
2. Name it exactly `pypi`.
3. Under **Deployment protection rules**, add **Required reviewers** and choose one or more maintainers. Every publish
   then waits for an approval.
4. Optionally restrict **Deployment branches and tags** to the `v*` tag pattern.

### 2. Add the trusted publisher on PyPI

The `liaison-sync` project already exists on PyPI, so the publisher is added to that project.

1. Sign in to <https://pypi.org/> with an account that has two-factor authentication on and owns the `liaison-sync`
   project.
2. Open the `liaison-sync` project, then **Manage**, then **Publishing**.
3. Under **Add a new publisher**, choose **GitHub** and fill in:

| Field | Value |
|---|---|
| Owner | `tinotech-co-za` |
| Repository name | `liaison` |
| Workflow name | `release.yml` |
| Environment name | `pypi` |

4. Save. The publisher appears in the project's **Publishing** settings and is used by the next release.

No API token is created or stored anywhere.

## Releasing

1. Make sure `main` is green and contains everything you want to ship.
2. Choose the version, following [Semantic Versioning](https://semver.org/).
3. In a pull request, update both places the version lives, so they agree:
   * `version` in `pyproject.toml`
   * `__version__` in `src/liaison/__init__.py`
4. In the same pull request, rename the `Unreleased` heading in `CHANGELOG.md` to the version and date, add a fresh empty
   `Unreleased` section above it, and update the comparison links at the bottom. The release notes are taken from that
   section, so it must exist and must not be empty.
5. Merge the pull request.
6. Verify the push CI run on `main` passed for the exact commit you will tag, including the leak check. Check the
   Git author and committer configuration before making an annotated tag. For a macOS-specific change, verify on a Mac
   or run **macOS verification** separately. Then tag and push:

   ```bash
   git checkout main
   git pull
   git tag -a v0.3.0 -m "Liaison 0.3.0"
   git push origin v0.3.0
   ```

   The tag must be `v` followed by the exact version in `pyproject.toml`.

7. Open the **Actions** tab and watch the `Release` run. It runs these jobs:

   | Job | What it does |
   |---|---|
   | `build` | Fails unless the tag, `pyproject.toml` and `__version__` agree; extracts the notes from `CHANGELOG.md`; builds the sdist and wheel; runs `twine check --strict` |
   | `leak-check` | Runs `scripts/leak-check.sh` on the tag's history and on the built files from `build`; fails if the script is missing |
   | `github-release` | Creates the GitHub release for the tag with the changelog notes and the built files attached |
   | `publish` | Waits for approval of the `pypi` environment, then publishes to PyPI with trusted publishing |

   `github-release` and `publish` start only after `build` and `leak-check` succeed.
8. If you set required reviewers, approve the `publish` job when prompted.

## Verifying a release

* The `Release` run is green, and the `publish` job log shows the files uploaded.
* The release page on GitHub lists the version with the changelog notes and the sdist and wheel attached.
* <https://pypi.org/project/liaison-sync/> shows the new version, and its **Publishing** or attestations section shows
  it was published from this repository's workflow.
* In a clean environment, install the published version and check it:

  ```bash
  python -m venv /tmp/verify-liaison
  /tmp/verify-liaison/bin/pip install liaison-sync==0.3.0
  /tmp/verify-liaison/bin/liaison --version
  /tmp/verify-liaison/bin/liaison doctor
  ```

  On Windows the commands are in `Scripts\` instead of `bin/`. PyPI can take a minute or two before a new version can be
  installed.

## If something goes wrong

* **The version or changelog check fails.** Fix the release metadata in a pull request and use the next unused version.
  Release tags are protected against updates and deletion.
* **A temporary runner or service error stops a release.** Rerun the failed jobs from the existing run to keep the
  same tag and reuse successful jobs.
* **PyPI rejects the publish with a trusted publishing error.** Compare the publisher on PyPI with the
  table above, character by character: owner, repository, workflow file name and environment name must all match. The
  workflow must run from the tag in the `tinotech-co-za/liaison` repository.
* **A published version has a defect.** PyPI does not allow replacing files of a published version. Fix the defect and
  release the next patch version. If a release must not be installed, a maintainer can yank it from the project's
  **Manage** page on PyPI; yanked versions stay available to anyone who pins them exactly.
