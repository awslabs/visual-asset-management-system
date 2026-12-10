# CLAUDE.md - VamsIamRoles (tools/VamsIamRoles/)

> Steering document for Claude Code / Kiro when working on `vams-iam-roles`.
> Auto-loaded when the working context is within `tools/VamsIamRoles/`.

---

## Project Overview

`vams-iam-roles` is a standalone Python tool for IAM teams that must create every role before VAMS is deployed
(`app.iamRoleConfig.useCustomVamsStackRoles` with `vamsStacks.precreatedRoles`). It reads a `cdk.out` folder
produced by `npx cdk synth` and writes a plan of roles, a `precreatedRoles` mapping and a review file.

-   **Not part of `vamscli`**: it runs before any deployment and talks to no VAMS API. It does not import
    `vamscli`, and `vamscli` does not import it.
-   **Never runs CDK** and never needs the VAMS repository: the input is the bundle the deploying team hands over.
-   **Standard library only** (`dependencies = []`). The AWS commands that follow in a later release add `boto3`
    as an optional extra; no module imports it at the top level.
-   **Python**: `>=3.12`, the minimum `tools/VamsCLI` declares. Paths use `pathlib`, no shell calls, output files are
    written as bytes with `\n` line ends so Windows, macOS and Linux produce the same bytes (a test pins the line ends and
    the path handling; CI runs the suite on all three).
-   **Version**: bound to the VAMS version. `vams_iam_roles/__init__.py` `__version__` is read by `pyproject.toml`
    (`dynamic = ["version"]`) and rolls with the other version files (root `CLAUDE.md` "Rolling the VAMS version";
    `infra/test/config/vamsVersionSync.test.ts` checks it).

---

## Directory Structure

> **Maintenance note:** Update this tree when adding or removing modules.

```
tools/VamsIamRoles/
  pyproject.toml            # package metadata, console script `vams-iam-roles`, no dependencies
  README.md                 # user-facing summary (the user guide is the docs-site page, see below)
  vams_iam_roles/
    __init__.py             # __version__ (rolls with VAMS_VERSION)
    __main__.py             # `python -m vams_iam_roles`
    errors.py               # exit codes (EXIT_*) and ToolError subclasses
    bundle.py               # reads cdk.out: report, manifest, tree, templates; format check (exit 2)
    resolver.py             # references and CDK tokens -> ARNs (REF_TABLE), statement merge, findings
    trust.py                # the trust guard (refuses wide or foreign trust documents)
    layout.py               # inline or customer-managed policy layout, size limits
    plan.py                 # builds the plan, mapping and manifest; option validation; writers
    review.py               # the human review file
    diff.py                 # compares two plans (permissions, not grouping)
    cli.py                  # argparse commands: inspect, plan, diff
  tests/
    helpers.py              # in-process CLI runner, synthetic bundle writer
    test_trust.py           # trust guard cases, incl. the 2026-12-09 wildcard audience
    test_plan.py            # golden files, determinism, the six proof defects, options, formats
    test_diff_cli.py        # diff exit codes, --json, log redaction, usage errors
    fixtures/
      example-config.json   # synthetic VAMS config the golden bundles come from (account 111111111111)
      build_golden.py       # reduces a real cdk.out to a golden bundle
      regenerate_expected.py# rewrites golden/*/expected after an intended output change
      golden/<cell>/        # trimmed cdk.out + expected/{plan.json,plan.mapping.json,plan.review.md}
```

---

## Rules

1.  **No customer, sandbox or account names or ids** in code, defaults, tests, fixtures or docs. The fixtures use the
    documentation account `111111111111` and the base stack name `example`.
2.  **Deterministic output**: sorted keys, no timestamp or absolute path in the plan body (the time is only in the
    side manifest), no CDK token number anywhere. A test runs every golden cell twice and compares bytes.
3.  **Every reference resolves from `REF_TABLE` or is an error (exit 3).** There is no `*<name>*` fallback. A new
    CloudFormation type or attribute is one table entry plus a golden or synthetic test. A new CDK token kind is a
    new branch in `Resolver._token_resource` with a test; an unknown token is never guessed.
4.  **The trust guard is not optional** and has no bypass flag. Any change to `trust.py` needs a test for the case
    it adds and keeps every case in `test_trust.py` passing. A failed guard writes no file (exit 5).
5.  **Wildcards are visible**: an Allow on `Resource: "*"` is no finding only for the actions in
    `NO_RESOURCE_LEVEL_ACTIONS` (each one checked against the AWS Service Authorization Reference; an action that takes
    resource types is never on it); every other one, every leading wildcard (`*vams*`), every type-wide scope, every
    token replaced by position, object placeholder and nameless role ARN is a REVIEW finding, and `--fail-on-wildcard`
    turns any of them into exit 4. A Deny on `*` is no finding.
6.  **Messages carry no secret**: no CDK token text, no policy body, no credential at any log level. `plan.py`
    refuses to write a plan, mapping or review file that looks like it holds a credential.
7.  **Supported formats are an explicit list** (`SUPPORTED_ASSEMBLY`, `SUPPORTED_CDK_LIB_MAJOR` in `bundle.py`). A
    format outside it is exit 2. Adding one is an entry plus a golden bundle. `infra/test/config/vamsIamRolesToolFormat.test.ts` fails when the cloud assembly major that the installed `aws-cdk-lib` writes, or its major, is not in that list.
8.  **Golden bundles are reduced real synths.** `tests/fixtures/build_golden.py <real cdk.out> <golden dir>` reduces a
    synth of `tests/fixtures/example-config.json` (account `111111111111`, base stack name `example`, commercial
    template) to the roles, template resources and keys the tool reads. The GovCloud and EU Sovereign cells are the same
    values on `config.template.govcloud.json` and `config.template.eusovereign.json` with each `<...>` placeholder
    replaced (the certificate id by an all-zero UUID); the all-pipelines cell enables the pipelines that need no external
    credential. After an intended output change run `python tests/fixtures/regenerate_expected.py` and review the diff of
    `expected/`.
9.  **Docs and steering move with the tool**: a new or changed command, option, exit code or output file updates
    `README.md`, the docs-site user guide `documentation/docusaurus-site/docs/deployment/precreated-iam-roles-tool.md`,
    this file, the root `CLAUDE.md` tool list, `CHANGELOG.md` and `documentation/docusaurus-site/docs/additional/revisions.md`.
10. **The tool changes no VAMS authorization decision.** It touches IAM role creation outside VAMS only; the authorizer
    and Casbin are unaffected.

---

## Testing

```bash
cd tools/VamsIamRoles
python -m unittest discover -s tests -v     # also runs under pytest
```

The suite is offline and needs no AWS credentials. CI runs it on Ubuntu with Python 3.12 (the minimum) and 3.13 (job
`vamsiamroles-test`) and on Windows and macOS with 3.13 (job `vamsiamroles-desktop-test`; the setup-python manifest has no
3.12 build for those systems). `infra/test/ci/ciWorkflow.test.ts` allows that one job off Ubuntu and checks its Python
release against a recorded list; every other job stays on the Ubuntu list.
