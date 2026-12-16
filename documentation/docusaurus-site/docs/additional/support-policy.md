# Support Policy

This page describes which VAMS versions receive fixes, for how long, and what a fix for an older version contains. The [Release and Support Process](../developer/release-and-support-process.md) page describes the branches, the release flow and how fixes are ported.

:::note[Support is best effort]
LTS and Maintenance support are a best-effort goal of the VAMS maintainers. They depend on the time the maintainers have and on contributions from the field and the community. They are not a service level agreement, a warranty or a commitment of AWS, and they do not create a right to a fix, a patch or a response time.
:::

## Support lines

A line is one minor release family, such as 2.7 (versions 2.7.0, 2.7.1, and so on). Each line is supported in two stages and then reaches end of life.

| Stage       | Receives                                                                                                                                                                |
| ----------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| LTS         | Bug fixes, security fixes and library security updates that meet the [criteria below](#what-a-fix-for-an-older-line-contains). No new features.                         |
| Maintenance | Critical and High severity security fixes, library security updates, fixes for data loss or corruption, and fixes for a deployment or upgrade that no longer completes. |
| End of life | Nothing. Upgrade to a supported line.                                                                                                                                   |

The newest line is LTS from the day it is released. When a new line is released, the line before it moves to Maintenance and the line before that reaches end of life. Each stage lasts 4.5 months, and a line changes stage at the first release on or after the end of its window, never between releases.

When a new major version is released (for example 3.0), the last two lines of the previous major version are LTS for six months and then Maintenance for six months, and the line before them is Maintenance for six months. Each of these lines starts its stage at the release of the new major version, even if it had already moved to a later stage. The release notes of the major version state each line's end date.

### Supported versions

| Line            | Stage       | Stage ends                         |
| --------------- | ----------- | ---------------------------------- |
| 2.7             | LTS         | `<date, set at the 2.7.0 release>` |
| 2.6             | Maintenance | `<date, set at the 2.7.0 release>` |
| 2.5 and earlier | End of life |                                    |

## How fixes reach each line

-   A fix is made on the `development` branch first. Contributions always target `development`.
-   The newest line is patched from `main` with a new patch version, as in earlier releases.
-   An older supported line has a branch named `support/X.Y`, created from the last release of that line. Maintainers port fixes to it, and each patch is tagged `vX.Y.Z` and published as a GitHub release. Support branches are never merged into `main`.
-   Patches for an LTS line are published about once a month when fixes are pending. Patches for a Maintenance line are published when a fix is needed. A Critical security fix is published as soon as it is ready.
-   Only maintainers open pull requests against a `support/*` branch. To request a fix for an older line, comment on the issue and name the line.

## What a fix for an older line contains

A fix is ported to an older line when all of these hold:

-   It is a bug fix, a security fix or a library version update, not a feature.
-   It is small and contained, applies to the line without bringing in code the line lacks, and has a regression test.
-   It changes no API contract, command-line option, configuration field, default or data format.
-   It adds no AWS resource of any kind and changes no IAM permission, unless it fixes a security issue or a bug of medium or higher severity.
-   Any change to the deployed CloudFormation template is reviewed for its effect on existing deployments before the fix is accepted.

A larger fix or a library update that does not fit these criteria can still be accepted case by case. The maintainers may instead recommend upgrading to a newer line.

A fix for a pipeline or add-on that depends on an outside service (for example a model that the provider has retired) is made only on the newest line, unless it is a security fix.

## Reporting a security issue

Report a possible security issue to AWS Security through the [vulnerability reporting page](https://aws.amazon.com/security/vulnerability-reporting/). Do not open a public issue. Release notes for a patch do not describe the security reason for a fix.

## Upgrading between lines

Each release's upgrade notes are in the [revision history](./revisions.md). To move from an older line to the newest, upgrade one minor version at a time unless the revision history states that a direct upgrade is supported.
