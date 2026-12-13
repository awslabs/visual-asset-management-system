---
inclusion: fileMatch
fileMatchPattern: ["tools/VamsIamRoles/**"]
---

# vams-iam-roles (tools/VamsIamRoles) Development Rules

`vams-iam-roles` is a standalone Python tool for IAM teams that must create every role before VAMS is deployed
(`app.iamRoleConfig.useCustomVamsStackRoles` with `vamsStacks.precreatedRoles`). It reads a `cdk.out` folder produced by
`npx cdk synth` and writes a plan of roles, a `precreatedRoles` mapping and a review file.

> **Steering Document Sync (bidirectional):** This document mirrors `tools/VamsIamRoles/CLAUDE.md`. Whenever you change a rule, pattern or convention here, make the equivalent change in that file in the same change, and the other way round.

## Project facts

-   Not part of `vamscli`: it runs before any deployment and talks to no VAMS API. It does not import `vamscli`.
-   Never runs CDK and never needs the VAMS repository: the input is the bundle the deploying team hands over.
-   Standard library only for the offline commands (`dependencies = []`); the AWS commands need the optional extra `aws` (`boto3`), imported only inside functions of `aws.py`. Python `>=3.12`, the minimum `tools/VamsCLI` declares. `pathlib` only, no shell calls, output files written as bytes with `\n` line ends.
-   Version bound to VAMS: `vams_iam_roles/__init__.py` `__version__` rolls with the other version files (root `CLAUDE.md` "Rolling the VAMS version"; `infra/test/config/vamsVersionSync.test.ts` checks it).
-   Commands: `inspect`, `plan`, `diff`, `export` (offline); `validate`, `apply`, `audit`, `finalize`, `narrow` (AWS). Exit codes: 0 ok, 1 usage, 2 unsupported input, 3 unresolved reference or token, 4 policy findings, 5 trust guard refused, 6 AWS error or quota shortfall, 7 drift or a blocked removal, 10 diff additions or option changes, 11 diff removals or a trust change, 70 internal error.

## Rules

1.  No customer, sandbox or account names or ids in code, defaults, tests, fixtures or docs (fixtures use account `111111111111` and base stack name `example`).
2.  Deterministic output: sorted keys, no timestamp or absolute path in the plan body, no CDK token number. A test compares two runs byte for byte.
3.  Every reference resolves from `REF_TABLE` in `resolver.py` or is an error (exit 3). No `*<name>*` fallback. A new CloudFormation type or attribute is one table entry plus a test; a new CDK token kind is a new branch in `Resolver._token_resource` with a test. A pseudo parameter token (`${Token[AWS.<name>.n]}`) is resolved only when `<name>` is in `RESOLVED_PSEUDO_TOKENS` (`Resolver._pseudo_resource`; `AWS::StackId` is the stack that holds the role, from the template that holds the role's resources and the nested stack nodes of `tree.json`; when they disagree or neither says, it is an error), and `infra/test/security/iamRoleBundleSynth.test.ts` fails when a synth's report prints one in any other form.
4.  The trust guard (`trust.py`) has no switch to turn it off and accepts only IAM role ARNs of the plan's account and partition as AWS principals, service principal names of the plan's partition as Service principals (`service_principal_ok`, suffixes from the principal column of `infra/lib/helper/const.ts`), the partition's own Cognito host with its `aud` under plain `StringEquals`, Effect Allow and the `sts:AssumeRole` family. A change to it needs a test for the case it adds and keeps every case in `tests/test_trust.py` passing. A failed guard writes no file.
5.  An Allow on `Resource: "*"` is no finding only for `NO_RESOURCE_LEVEL_ACTIONS` (an action that takes resource types is never on it); every other one, every leading wildcard, type-wide scope, token replaced by position, object placeholder and nameless role ARN is a REVIEW finding that `--fail-on-wildcard` turns into exit 4. A Deny on `*` is no finding.
6.  Messages carry no secret: no CDK token text, no policy body, no credential at any log level.
7.  Supported formats are an explicit list in `bundle.py`; a format outside it is exit 2. Adding one is an entry plus a golden bundle. `infra/test/config/vamsIamRolesToolFormat.test.ts` fails when the cloud assembly major that the installed `aws-cdk-lib` writes, or its major, is not in that list.
8.  Golden bundles in `tests/fixtures/golden/<cell>/` are reduced real synths (`tests/fixtures/build_golden.py`); after an intended output change run `tests/fixtures/regenerate_expected.py` and review the diff of `expected/`.
9.  A new or changed command, option, exit code or output file updates `README.md`, the docs-site user guide (`documentation/docusaurus-site/docs/deployment/precreated-iam-roles-tool.md`, and the step table on `precreated-iam-roles.md`), `tools/VamsIamRoles/CLAUDE.md`, this document, the root `CLAUDE.md` tool list, `CHANGELOG.md` and `documentation/docusaurus-site/docs/additional/revisions.md`.
10. AWS writes are additive and guarded: `apply` is a dry run unless `--apply` and never deletes, detaches or removes; a removal needs `--allow-removal` and a plan from `diff --removal-plan`. The trust guard runs on the plan before any call, on the live trust of every existing role before the first write (a role whose live trust fails gets no write unless the run's first change to it replaces that trust), on the exact document of each trust write and on every live trust after the last write. An unknown value is a never-matching placeholder, never a wildcard; `narrow` replaces it only by an identity pool of the deployment's core stack (the stack the owner tag names) that exists in the account (`finalize.own_pool_verifier`, also used by `apply` and `audit`), and only on roles carrying the plan's owner tag; `apply` gives an existing customer-managed policy a new version only while no other principal holds it (`ListEntitiesForPolicy`); `finalize` only replaces a pattern by ARNs it already matches: a generated-name pattern when it carries the logical id, a scope for every resource of a type through the construct the plan recorded (`typeWideRefs`, `TYPE_WIDE_EXACT`). `validate --approve` and `apply` refuse a sensitive action on such a scope until `validate --approve --accept-type-wide` records it (`typewide.py`).
11. The AWS commands are tested against `tests/fakeaws.py` (it checks every trust document it receives against its own statement of the rule, `rule_violations`, which imports nothing from the tool), never against AWS. A new IAM call needs a method on the fake and a test.
12. The plan is re-checked before the first write: file hash against its manifest, trust, and permissions (`permissions.py`: managed policies need the allow rule, wildcard and privilege-changing statements are refused). A wildcard action on `Resource: "*"` needs its hash in the plan's `reviewedAllow`; `iam:PassRole` on `*` is always refused. The additive union of a gain-and-loss policy is sized before the first write. `diff OLD NEW --old PLAN ...` lists the removals of the union of every old plan applied since the last removal pass. Roles carry the `vams-iam-roles-owner` tag (account, partition, name prefix and core stack name); an existing role without it needs `--adopt`, one tagged for another deployment is never touched; `apply`, `finalize` and `narrow` read the plan file once and check it against its manifest or `--plan-sha256`; `diff --removal-plan`, `finalize` and `narrow` check every plan they read and run the trust guard on their input and output before writing a plan; `diff --removal-plan` refuses an old plan of another deployment. `apply --allow-removal` runs only the removals a `diff --removal-plan` file lists, and refuses (exit 7) a list that only undoes `finalize` unless the plan is finalized.
13. Quotas come from IAM `GetAccountSummary` (documented limits are only the fallback) and every document is checked before the first write.
14. The `aws` extra is `boto3>=1.37.30` (a release that resolves the EU Sovereign endpoints; 1.37.27 is the first) with a `uv.lock`; CI runs the suite with and without boto3.
15. The tool changes no VAMS authorization decision.
16. Generated names follow the CloudFormation rule per type: Lambda, SQS and S3 names keep the first 25, 33 and 25 characters of the stack name (`GENERATED_NAME_FLOOR`), tables, topics and log groups the whole `<stack name>-*`, state machines `<logical id>-*`. Changes are checked against `tests/fixtures/corpus/physical-names.json` (`tests/test_generated_names.py`).
17. The export directory is a view plus the plan: `export` copies `plan.json`, its manifest, mapping and review byte for byte and derives `roles/*.json` and `index.json` from the plan (`export.derive_files`, no clock, no path). Every plan command reads its input through `export.plan_input`, which refuses a directory whose plan, index or per-role file differs from what the plan derives (exit 4); per-role files are never an import source. `apply --apply` writes `roles-applied.json` (`applied.py`); `audit` flags a difference from `plan.mapping.json`.

## Testing

```bash
cd tools/VamsIamRoles
python -m unittest discover -s tests -v
```

The suite is offline and needs no AWS credentials (tests that import boto3 are skipped without it). CI runs it on Ubuntu with Python 3.12 (the minimum) and 3.13 (job `vamsiamroles-test`) and on Windows and macOS with 3.13 (job `vamsiamroles-desktop-test`; the setup-python manifest has no 3.12 build for those systems). `infra/test/ci/ciWorkflow.test.ts` allows that one job off Ubuntu and checks its Python release against a recorded list; every other job stays on the Ubuntu list.
