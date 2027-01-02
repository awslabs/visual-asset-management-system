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
-   **Standard library only** (`dependencies = []`). The AWS commands (`validate`, `apply`, `audit`, `finalize`,
    `narrow`) need `boto3`, the optional extra `aws`. Only `aws.py` imports boto3 or botocore, and only inside a
    function, so the offline commands run without it (a test pins both).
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
  pyproject.toml            # package metadata, console script `vams-iam-roles`, no dependencies, extra `aws` = boto3
  uv.lock                   # CI audit lock for the `aws` extra (uv 0.13.8; `uv lock` after a dependency change)
  README.md                 # user-facing summary (the user guide is `docs/deployment/precreated-iam-roles-tool.md` on the docs site)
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
    diff.py                 # compares two plans (permissions, not grouping; placeholder = narrowed pool; finalize hint)
    canon.py                # canonical form and content hash of policy and trust documents
    aws.py                  # the only boto3 import: per-partition clients, error translation, pool lookup
    live.py                 # desired vs live role state, `compare`, `execute` (trust guard on every trust write)
    apply.py                # apply (dry run default, additive, removal plans), audit, the quota pre-check
    permissions.py          # allow rule for managed policies (service-role/, ALLOWED_AWS_MANAGED, plan's allowedManagedPolicies) and refused statements (checked before apply writes)
    iamsyntax.py            # offline IAM document syntax check (ARN shape per partition, names, nameless role ARN) before the first write
    manifest.py             # plan file hash vs its manifest (`--plan-sha256`, `validate --approve`)
    removal.py              # removal plans: the removals `diff` lists, bound to the plan body by a hash
    validate.py             # offline checks and IAM Access Analyzer ValidatePolicy
    export.py               # `export` (plain per-role IAM files, index, plan files copied), export-directory input check (`plan_input`, `verify_export`)
    applied.py              # roles-applied.json written by `apply --apply`; `audit` compares it with plan.mapping.json
    finalize.py             # finalize (exact ARNs from CloudFormation, also for the recorded type-wide scopes: TYPE_WIDE_EXACT) and narrow (real identity pool id)
    typewide.py             # sensitive actions on a scope for every resource of a type: the acceptance gate of validate --approve and apply
    cli.py                  # argparse commands: inspect, plan, diff, export, validate, apply, audit, finalize, narrow
  tests/
    helpers.py              # in-process CLI runner, synthetic bundle writer
    test_generated_names.py # generated physical names vs the corpus of a deployed stack tree (fixtures/corpus/)
    test_ref_returns.py     # what `Ref` returns per type (CodeBuild and DynamoDB table: the name, not an ARN); finalize narrows CodeBuild names
    test_plan_efs.py        # EFS file system and access point references (#2758): real synth statements, accepted shape, near misses, finalize
    test_plan_agentcore.py  # AgentCore runtime ARN reference (#2758)
    test_plan_ecs_runtask.py# the ecs:RunTask task definition token (#2758)
    test_trust.py           # trust guard cases, incl. the wildcard Cognito audience
    test_plan.py            # golden files, determinism, the six first-setup defects, options, formats
    test_diff_cli.py        # diff exit codes, --json, log redaction, usage errors
    fakeaws.py              # in-memory IAM, STS, Cognito, CloudFormation and Access Analyzer; checks every trust it receives with its own rule
    test_write_paths.py     # refused trusts on every write path (validate, apply, removal, diff/finalize/narrow, audit), live trust before permissions, own identity pool, owner tag
    test_export.py          # export, export directory as input, tamper refusals, two-file (no cdk.out) run, roles-applied.json
    test_aws_commands.py    # validate, apply, audit, finalize, narrow: idempotence, removals, guard, partitions, errors
    test_role_tags.py       # per-role tags from the sidecar (#1735): plan, apply, export, diff; the commercial-runtime-buckets golden's tags
    fixtures/
      example-config.json   # synthetic VAMS config the golden bundles come from (account 111111111111)
      build_golden.py       # reduces a real cdk.out to a golden bundle (and its vams-iam-role-bundle.json sidecar)
      regenerate_expected.py# rewrites golden/*/expected after an intended output change
      golden/<cell>/        # trimmed cdk.out (+ sidecar) + expected/{plan.json,plan.mapping.json,plan.review.md}
```

---

## Rules

1.  **No customer, sandbox or account names or ids** in code, defaults, tests, fixtures or docs. The fixtures use the
    documentation account `111111111111` and the base stack name `example`.
2.  **Deterministic output**: sorted keys, no timestamp or absolute path in the plan body (the time is only in the
    side manifest), no CDK token number anywhere. A test runs every golden cell twice and compares bytes.
3.  **Every reference resolves from `REF_TABLE` or is an error (exit 3).** There is no `*<name>*` fallback. A new
    CloudFormation type or attribute is one table entry plus a golden or synthetic test. A new CDK token kind is a
    new branch in `Resolver._token_resource` with a test; an unknown token is never guessed. A pseudo parameter token
    (`${Token[AWS.<name>.n]}`) is resolved only when `<name>` is in `RESOLVED_PSEUDO_TOKENS` (`Resolver._pseudo_resource`;
    `AWS::StackId` is the stack that holds the role, from the template that holds the role's resources and the nested
    stack nodes of `tree.json`; when they disagree or neither says, it is an error; it is resolved only in the role's
    own policy, in a statement with `Action` and no `NotAction` whose actions are all CloudFormation reads named in full,
    `STACK_ID_READ_ACTION_RE`), and `infra/test/security/iamRoleBundleSynth.test.ts` fails when a synth's report prints
    one in any other form. The same test runs `plan` on the discovery and the mapped synth of each of its cells and fails
    on a non-zero exit (Python 3.12 or later: `VAMS_IAM_ROLES_PYTHON`, else python3.13, python3.12 or python3; skipped
    locally when none is found, a failure on CI). The every-pipeline cell plans with exit 0 too: EFS file system and access
    point ids (`fs-*`, `fsap-*`), the AgentCore runtime ARN (`runtime/<literal name>-??????????`; a runtime without a literal
    name is an error) and the `ecs:RunTask` six-token resource (`Resolver._token_resource` branch 5: the action `ecs:RunTask`
    alone, the literal `Family` of the one task definition next to the role) each have a rule. Branches 1, 2, 3 and 5
    tell what a token is from the statement's actions, so they apply only with `named_actions` (an `Action` and no
    `NotAction`); a `NotAction` statement with such a token is exit 3. The `[object Object]` form of older reports is scoped the same way as
    `AWS::StackId`, for CloudFormation reads named in full only. The stack names come from the manifest keys and must be
    CloudFormation stack names (`bundle.STACK_NAME_RE`, exit 2).
4.  **The trust guard is not optional** and has no switch to turn it off. It accepts only IAM role ARNs of the plan's account and partition as AWS principals, service principal names of the plan's partition as Service principals (`service_principal_ok`: lower-case DNS labels and the partition's suffix from `SERVICE_PRINCIPAL_SUFFIXES`, which follows the principal column of `infra/lib/helper/const.ts`), the partition's own Cognito host as the federated principal with its `aud` under plain `StringEquals` (IAM reads condition key names without regard to case, so the guard checks the value under every spelling of the `aud` key and the fake's oracle reads them all), Effect Allow, and the `sts:AssumeRole` family of actions. Any change to `trust.py` needs a test for the case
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
    credential. The `commercial-runtime-buckets` cell is `example-config.json` with `app.assetBuckets.runtimeRegistration`
    on (no other Region): it keeps the synth's `vams-iam-role-bundle.json`, reduced to the cell's roles, so its plan pins
    the run-time bucket access tags of each role (`test_role_tags.py`; the generated bucket policy is checked against that
    plan in `backend/tests/common/test_bucketAccessPolicyPrecreatedGolden.py`). Its roles are the feature-based choice
    plus, with `build_golden.py --add`, the create, download, bucket service, validation, rules reconcile and canary
    roles. The GovCloud and EU Sovereign tags are checked by the in-process synth in
    `infra/test/security/iamRoleBundleRuntimeBucketTags.test.ts`. After an intended output change run
    `python tests/fixtures/regenerate_expected.py` and review the diff of `expected/`.
9.  **Docs and steering move with the tool**: a new or changed command, option, exit code or output file updates
    `README.md`, the docs-site user guide (`documentation/docusaurus-site/docs/deployment/precreated-iam-roles-tool.md`, and the step table on `precreated-iam-roles.md`),
    this file, the root `CLAUDE.md` tool list, `CHANGELOG.md` and `documentation/docusaurus-site/docs/additional/revisions.md`.
10. **AWS writes are additive and guarded.** `apply` is a dry run unless `--apply`; it never deletes, detaches or
    removes. A removal needs `--allow-removal` and a plan written by `diff --removal-plan`, and a removed role must carry
    the plan's name prefix. The trust guard runs on the plan before any call, on the live trust of every existing role
    before the first write (`apply.live_trust_refusals`: a role whose live trust fails gets no write unless the run's
    first change to it is the trust update that replaces it), on the exact document of each trust write
    (`live.guarded_trust`) and on every live trust after the last write. A value unknown before the first deploy is a
    never-matching placeholder, never a wildcard, not even temporarily; `finalize` and `narrow` only ever replace the
    placeholder by a pool of the deployment's core stack (`live.deployment_stack`, the stack the owner tag names) that
    also exists in the account (`finalize.own_pool_verifier`: `ListStackResources` and `DescribeIdentityPool`; `apply`
    and `audit` use the same check; `live.deployment_stack` refuses, exit 2, a plan that lists more than one core
    stack, whose roles are in a stack it does not list, or whose core stack holds none of its roles; a plan whose stack
    list and role paths were both rewritten to another deployment's is not told apart offline), `narrow` writes only to roles carrying
    the plan's owner tag, `apply` gives an existing customer-managed policy a new version only while no other
    principal holds it (`apply.shared_customer_policies`, `ListEntitiesForPolicy`), and `finalize` only replaces a pattern by
    ARNs the pattern already matches and only when the pattern carries the logical id it was made for, or the plan
    recorded the construct behind it (`typeWideRefs`; `finalize.exact_for_ref` builds the exact ARN from the physical id
    and refuses an id that does not look like the type's, a resource found twice or one the pattern does not match).
    A rule in `REF_TABLE` that writes a scope for every resource of a type needs an entry in `resolver.TYPE_WIDE_REFS`
    and in `finalize.TYPE_WIDE_EXACT` with the documented `Ref` value, and a sensitive action on such a scope is
    refused by `validate --approve` and `apply` until `--accept-type-wide` records it (`typewide.py`).
11. **The AWS commands are tested against `tests/fakeaws.py`**, never against AWS. The fake checks every trust document
    it receives against its own statement of the trust rule (`fakeaws.rule_violations`), which imports nothing from
    `vams_iam_roles`: a test that used the tool's guard as its oracle would pass whatever the guard lets through. A test
    fails when a wide or foreign trust is sent at any point. A new IAM call used by the tool needs a method on the fake
    and a test.
12. **The plan is re-checked before the first write**: file hash against the manifest (`manifest.py`), trust (rule 10)
    and permissions (`permissions.py`: managed policies need the allow rule, wildcard and privilege-changing statements are
    refused; a wildcard action on `Resource: "*"` needs its hash in the plan's `reviewedAllow`, `iam:PassRole` on `*` is
    always refused; documents are syntax-checked offline by `iamsyntax.py`, so IAM never rejects a document midway). A nameless
    passed-role ARN of a discovery report is completed from the `vams-iam-role-bundle.json` sidecar or set aside in the role's
    `pending` (`needs-mapped-report`), never written. A nameless role ARN in a discovery report's trust (`Principal.AWS`) is named from the sidecar's `trustedRoles` with the trusted role's planned name (`plan.name_trusted_role`, after the trust is resolved; tests `tests/test_trusted_roles.py`); without an entry the trust guard refuses it. Every role the tool creates carries the `vams-iam-roles-owner` tag (`live.owner_tag_value`: account, partition, name prefix and core stack name, `live.deployment_stack`); `apply` refuses an existing role without it unless `--adopt`, never one tagged for another deployment, and `apply`, `finalize` and `narrow` read the plan file once (`manifest.read_verified_plan`). A command that writes a new plan (`diff --removal-plan`, `finalize`, `narrow`) reads every input plan with `read_verified_plan` and runs `guard_plan` on its input and its output (`cli._guard_derived`), so a fresh manifest is never written for unchecked input. `diff --removal-plan` refuses an old plan of another deployment (`removal.refuse_other_deployment`). `apply --allow-removal` runs only the removals a `diff --removal-plan` file lists (`removal.py`). `diff OLD NEW --old PLAN ...` lists the union over every old plan applied since the last removal pass (the live policies hold all their statements); `audit` hints at this when removals stay.
    The additive union of a gain-and-loss policy is sized before the first write (`apply.check_unions`).
13. **Per-role tags come from the sidecar only.** `bundle._read_sidecar` reads `roles[].tags` whenever the sidecar is schema 1 and of the synth's VAMS version, complete or not; a sidecar that lists tags and cannot be used, a key outside `bundle.ROLE_TAG_KEYS`, or a `vams:stackname` that is not the role's own top-level stack is exit 2, so a role never silently loses a tag. `plan` writes them as the role's `tags`, `live.desired_roles` merges plan tags, role tags and the owner tag, `apply` creates a role with them and adds a missing one (`tag` change), never removes one; `--tag` refuses a `vams:` key. Tests: `tests/test_role_tags.py`.
14. **Quotas come from the account.** `apply.quota_check` reads `GetAccountSummary`; the documented limits in
    `DEFAULT_QUOTAS` are only the fallback for a missing key. Every document is checked before the first write.
15. **The `aws` extra has a floor and a lock.** `boto3>=1.37.30` is a release that resolves the EU Sovereign endpoints (1.37.27 is the first, 1.37.26 is not)
    (`aws.check_endpoint` refuses an older one). After a change run `uv lock`; CI runs the suite with and without boto3
    (`VAMS_IAM_ROLES_EXPECT_BOTO3` says which).
16. **The tool changes no VAMS authorization decision.** It touches IAM role creation outside VAMS only; the authorizer
    and Casbin are unaffected.
17. **Generated names follow the CloudFormation rule per type, never `<stack name>-*` for all.** CloudFormation cuts the
    stack name part of Lambda, SQS and S3 generated names (`GENERATED_NAME_FLOOR` in `resolver.py`: 25, 33, 25
    characters); tables, topics and log groups keep it whole; state machines are `<logical id>-*`; a generated secret name is the logical id (CDK hash removed) cut to
    `SECRET_LOGICAL_KEEP` = 27 characters plus `*`, a literal `Name` is kept with `-??????` when it fits `SECRET_NAME_RE`
    (the characters Secrets Manager allows) and a `Name` that is not a literal is exit 3; `finalize.exact_arns` matches
    the secret's ARN by that cut, so `finalize` replaces the pattern by the exact ARN. A change to these
    rules needs a check against `tests/fixtures/corpus/physical-names.json` (real physical names, base name `corpus`;
    `tests/test_generated_names.py`). The live proof (D3) failed a first deploy on the old rule.
18. **The export directory is a view plus the plan.** `export` copies `plan.json`, its manifest, mapping and review byte for
    byte and derives `roles/*.json` and `index.json` from the plan (`export.derive_files`, no clock, no path). Every plan
    command resolves its input through `export.plan_input`, which refuses a directory whose plan, index or per-role file
    differs from what the plan derives (exit 4). The per-role files are never read as input. A change to the per-role
    shape changes `derive_files` only. `apply --apply` writes `roles-applied.json` (`applied.py`); `audit` flags a
    difference from `plan.mapping.json`.

---

## Testing

```bash
cd tools/VamsIamRoles
python -m unittest discover -s tests -v     # also runs under pytest
```

The suite is offline and needs no AWS credentials. The tests that import boto3 or botocore (a Stubber check of the
Access Analyzer call shape, the real client settings, error translation) are skipped when it is not installed;
`pip install boto3` to run them. CI runs it on Ubuntu with Python 3.12 (the minimum) and 3.13 (job
`vamsiamroles-test`) and on Windows and macOS with 3.13 (job `vamsiamroles-desktop-test`; the setup-python manifest has no
3.12 build for those systems). `infra/test/ci/ciWorkflow.test.ts` allows that one job off Ubuntu and checks its Python
release against a recorded list; every other job stays on the Ubuntu list.
