# Governance

Liaison is maintained by the `tinotech-co-za` organization on GitHub. This file says how decisions get made, so that
contributors know what to expect.

## Maintainers

Maintainers have write access to the repository, review and merge pull requests, triage issues and cut releases. The
current maintainers are the members of the `tinotech-co-za` organization with write access to this repository.

## How decisions are made

* **Day to day**, a maintainer who reviews a pull request can approve and merge it once CI passes. Small fixes need one
  approval.
* **Larger changes** (a new command, a change to the entry format, a new dependency, a change to the plugin API) are
  discussed in an issue first. The maintainers aim for rough consensus. If there is none, the maintainer who owns the
  affected area decides, and explains why in the issue.
* **The entry format and the plugin API are compatibility promises.** Changes to either are described in the changelog
  and, for the plugin API, follow the stability rules in [docs/plugins.md](docs/plugins.md).
* **The Code of Conduct applies to everyone**, maintainers included. Reports are handled as described in
  [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md).

## Becoming a maintainer

Maintainership is earned by sustained, good contribution: several merged pull requests of real substance, careful
reviews of other people's work, and a record of helping users in issues. A current maintainer can nominate you, or you
can ask. The existing maintainers agree and then invite you to the organization.

A maintainer who has been inactive for a year may be moved to emeritus status. They keep their credit and can return by
asking.

## Releases

Releases are cut by maintainers by tagging a version, following [docs/publishing.md](docs/publishing.md). Versions follow
[Semantic Versioning](https://semver.org/); while the version is below 1.0, a minor release may include breaking changes,
which the changelog will say.

## Changing this file

Changes to governance are proposed as a pull request and need approval from a majority of the maintainers.
