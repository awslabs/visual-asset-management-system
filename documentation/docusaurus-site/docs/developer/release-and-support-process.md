# Release and Support Process

This page describes how changes move through the VAMS repository, how releases are made, and how older release lines are supported. It complements the [Support Policy](../additional/support-policy.md), which lists the supported versions and what each stage receives.

:::note[Support is best effort]
Long-term support (LTS) and Maintenance support for older release lines are a best-effort goal of the VAMS maintainers. They depend on the time the maintainers have and on contributions from the field and the community. They are not a service level agreement, a warranty or a commitment of AWS, and they do not create a right to a fix, a patch or a response time. VAMS is provided under its open source license as described in the repository.
:::

## Branches

| Branch               | Purpose                                                                                                                    | Who changes it                                     |
| -------------------- | -------------------------------------------------------------------------------------------------------------------------- | -------------------------------------------------- |
| `development`        | The integration branch. Every contribution is merged here first.                                                           | Maintainers merge reviewed pull requests           |
| `development-*`      | An integration branch for a larger effort, opened by the maintainers for that effort                                       | Maintainers                                        |
| `feature/*`, `fix/*` | Working branches for one change, in a fork or in the repository                                                            | Contributors                                       |
| `release/X.Y.Z`      | Staging for one release. It holds the release candidate while it is tested.                                                | Maintainers only                                   |
| `main`               | The released versions. Each release is tagged `vX.Y.Z`. It is protected and carries the newest line only.                  | Maintainers only, through the release pull request |
| `support/X.Y`        | Fixes for an older release line that is still supported. Cut from the last release of that line. Never merged into `main`. | Maintainers only                                   |

Contributions always target `development`, including a fix you believe belongs in an older version. Maintainers decide whether and how a fix reaches `release/*` or `support/*`.

## Development flow

1. Open an issue to discuss significant work, then create a `feature/*` or `fix/*` branch from `development`.
2. Open a pull request into `development`. It runs the automated checks (lint and formatting, backend and CLI tests, infrastructure tests and synthesis, documentation build) and receives a maintainer review.
3. The change is merged into `development` with a merge commit. A new feature or a user-visible change updates `CHANGELOG.md` and the revision history.
4. Maintainers deploy `development` to test environments regularly, so the next release starts from a tested tree.

## Releases

Version numbers are `MAJOR.MINOR.PATCH`. A release line is one `MAJOR.MINOR` family.

| Release                 | Cut from                                                    | Contains                                                         |
| ----------------------- | ----------------------------------------------------------- | ---------------------------------------------------------------- |
| Feature release `X.Y.0` | `development`                                               | New features and the fixes merged since the last feature release |
| Patch release `X.Y.Z`   | `main` for the newest line, `support/X.Y` for an older line | Fixes only                                                       |
| Major release `X.0.0`   | `development`                                               | Changes that can break compatibility, with migration notes       |

### From development to a release

```
feature/* or fix/*  ->  development  ->  release/X.Y.0  ->  main (tag vX.Y.0)
                                              |
                                      release candidate testing
```

1. **Cut.** Maintainers create `release/X.Y.0` from `development` and set the version.
2. **Release candidate testing.** The candidate is built and deployed in several configurations (a fresh deployment and an upgrade of an earlier version, with different encryption, network, search and authentication settings). Security scans and a dependency audit run on the candidate, and defects found are fixed before the release.
3. **Release pull request.** The release branch is merged into `main` and tagged `vX.Y.0`. A GitHub release publishes the notes.
4. **Back-merge.** `main` is merged back into `development` so that `development` carries the released tree.

Only maintainers push to `main` and `release/*`. Each merge or publish is approved by a maintainer.

### Patch releases (hotfixes)

A bug fix is a candidate for a patch release when it fixes a defect in released code, is small and contained, changes no API, command line, configuration or data contract, and has a regression test. Security fixes, fixes for data loss, and fixes for a deployment or upgrade that no longer completes can be accepted with a larger change. The fix lands on `development` first. A maintainer then cuts `release/X.Y.Z` from `main`, tests it and publishes the patch.

## Release line support

The newest two lines are LTS. The line before them is in Maintenance, and older lines have ended. The [Support Policy](../additional/support-policy.md) holds the current table and the rules for how long each stage lasts. The stages work as follows:

| Stage       | Receives                                                                                                                                             | Branch                                                    |
| ----------- | ---------------------------------------------------------------------------------------------------------------------------------------------------- | --------------------------------------------------------- |
| LTS         | Bug fixes, security fixes and library security updates that meet the port criteria                                                                   | the newest line: `main`; an older LTS line: `support/X.Y` |
| Maintenance | Critical and High severity security fixes, library security updates, and fixes for data loss or for a deployment or upgrade that no longer completes | `support/X.Y`                                             |
| End of life | Nothing                                                                                                                                              | `support/X.Y` is locked and kept for reference            |

A line changes stage only when a new release line is published, never on a date: the newest two lines are LTS, the line before them is in Maintenance, and older lines have reached end of life. The release notes of each release name the stage changes, and the release notes of a new major version state any longer support for the last lines of the previous major version.

### Support branches

A `support/X.Y` branch is created from the tag of the last release of the line, for example `support/2.6` from `v2.6.9`, when the line stops being the newest one. The branch is protected: changes arrive by pull request, with the automated checks, and it cannot be force-pushed or deleted. At end of life it is locked.

### Porting a fix

1. The fix is merged into `development` first.
2. A maintainer ports it to each supported line that has the defect, with one pull request per line into `support/X.Y`. Each port has to apply to the line without bringing in code the line lacks, and it is tested with that line's own tests.
3. A patch collects the ports that are ready: a pull request rolls the version (`vX.Y.Z`), the changelog and the release notes on the support branch, and the merge commit is tagged `vX.Y.Z`. The GitHub release for a support patch is not marked as the latest release, so the newest line keeps that mark.
4. The support branch version files stay on the support branch. The documentation revision history for the patch goes to `development`.

### What a port contains

A fix is ported to an older line when:

-   it is a bug fix, a security fix or a library version update, not a feature;
-   it is small and contained, and has a regression test;
-   it changes no API contract, command line option, configuration field, default or data format;
-   it adds no AWS resource of any kind and changes no IAM permission, unless it fixes a security issue or a bug of medium or higher severity;
-   any change to the synthesized CloudFormation template is reviewed for its effect on existing deployments first. Changes that only update code, the static website or container images do not alter the template.

A larger fix or a library update that does not fit can be accepted case by case, or the maintainers can recommend an upgrade to a newer line.

### Patch timing

Patches for an LTS line are published about once a month when fixes are pending. Patches for a Maintenance line are published when a fix is needed. A Critical security fix is prepared as soon as it is ready. These are goals, not guarantees: a patch can be late or skipped when no change qualifies or no maintainer capacity is available.

## What you can do

-   Report which release line and version you see a defect in, so maintainers can tell which lines are affected.
-   Open pull requests against `development` with a regression test. For a fix to an older line, say so on the issue. Do not open pull requests against `release/*` or `support/*`.
-   Test release candidates and patch candidates in your own environment and report the result on the issue.
-   Report possible security issues through the [AWS vulnerability reporting page](https://aws.amazon.com/security/vulnerability-reporting/), not in a public issue.
-   Plan upgrades before your line reaches end of life. The [revision history](../additional/revisions.md) lists the changes and upgrade notes of every release.
