# IAM roles tool (`vams-iam-roles`)

`vams-iam-roles` is a command line tool for the IAM team of an organization that must create every IAM role before VAMS is deployed. It reads the `cdk.out` folder of a VAMS synthesis and turns it into a plan of roles that people can read, review and create. With the optional AWS commands it also creates the roles, checks them against the plan, and keeps them current when VAMS is updated.

The tool automates the manual procedure in [Deploy with pre-created IAM roles](precreated-iam-roles.md). Read that page first for the reasons behind each step. The settings the tool's output goes into are in [Advanced IAM role customization](configuration-reference.md#advanced-iam-role-customization-appiamroleconfig).

:::info[Who it is for]
The tool is for a team that receives a `cdk.out` folder from the deploying team. It needs no Node.js and no checkout of the VAMS repository, and it never runs the AWS CDK. Install it from the `tools/VamsIamRoles` folder of the VAMS release that produced the `cdk.out` folder.
:::

## What the tool does

CDK writes `cdk.out/iam-policy-report.json` when `app.iamRoleConfig.useCustomVamsStackRoles` is on, but the report cannot be used as policy: it holds unresolved CDK tokens, construct references in place of ARNs, patterns that never match, and trust documents that name resources that do not exist yet. The tool resolves each reference from the synthesized templates, refuses what it cannot resolve, and writes three files: the plan, the role mapping to paste into `iamRoleConfig.json`, and a review file.

The table shows which step of the [manual procedure](precreated-iam-roles.md) each command performs.

| Step of the manual procedure                                                                                                  | Command                                      |
| ----------------------------------------------------------------------------------------------------------------------------- | -------------------------------------------- |
| [Find out which roles VAMS needs](precreated-iam-roles.md#find-out-which-roles-vams-needs): read and check the report         | `inspect`                                    |
| [Reading the report](precreated-iam-roles.md#reading-the-report): resolve tokens and references, drop non-roles               | `plan`                                       |
| [Rules for the IAM team](precreated-iam-roles.md#rules-for-the-iam-team): trust, empty inline policies, sizes, validation     | `plan` (guard and layout), `validate`        |
| [Scope each role](precreated-iam-roles.md#scope-each-role): name patterns from the stack name                                 | `plan`                                       |
| steps 1 and 2 of [Steps](precreated-iam-roles.md#steps): create each role and map it                                          | `apply`, and the `plan.mapping.json` file    |
| step 4 of [Steps](precreated-iam-roles.md#steps): build the policies from the mapped synthesis report                         | `plan --mapped-report`, then `apply`         |
| step 6 of [Steps](precreated-iam-roles.md#steps): narrow what could not be exact before the first deploy                      | `finalize`, `narrow`                         |
| step 7 of [Steps](precreated-iam-roles.md#steps) and the drift check                                                          | `audit` (the end-to-end checks remain yours) |
| [Updating with pre-created roles](precreated-iam-roles.md#updating-with-pre-created-roles): compare reports, add, then remove | `diff`, `apply`, `diff --removal-plan`       |

The tool does not replace the end-to-end checks of step 7, the roles the report does not list, or the bootstrap roles. See [What the tool does not do](#what-the-tool-does-not-do).

## Install

The tool needs Python 3.12 or later. The offline commands (`inspect`, `plan`, `diff`, `export`) use only the Python standard library. The commands that call AWS (`validate`, `apply`, `audit`, `finalize`, `narrow`) need `boto3` 1.37.30 or later, which is the optional extra `aws`.

```bash
pipx install "./tools/VamsIamRoles[aws]"      # or: pip install "./tools/VamsIamRoles[aws]"
vams-iam-roles --version
```

To run it without installing, use `cd tools/VamsIamRoles && python -m vams_iam_roles --help`.

A host whose default `python3` is older than 3.12 (many Linux images ship 3.9 to 3.11) needs the versioned interpreter: `python3.12 -m pip install "./tools/VamsIamRoles[aws]"` or `pipx install --python python3.12 "./tools/VamsIamRoles[aws]"`. The tool's own test suite also needs 3.12 or later.

The AWS commands use the standard boto3 credential chain. Pass `--profile <name>` to choose a profile and `--region <region>` to override the Region of the plan. The credentials must belong to the account and partition of the plan.

## Quick start

The example uses the documentation account `111111111111` and the base stack name `example`. Replace the values with yours.

1.  **Synthesize on the deploying side.** Set `app.iamRoleConfig.useCustomVamsStackRoles` to `true` and `vamsStacks.generateReportOnly` to `true`, run `npx cdk synth` from `infra/`, and hand the `cdk.out` folder to the IAM team. Never deploy this synthesis.
2.  **Inspect the bundle.** No AWS access is needed.

    ```bash
    vams-iam-roles inspect cdk.out
    ```

    It prints the CDK and report format versions, the account, partition and Regions, and the role counts.

3.  **Write the plan.**

    ```bash
    vams-iam-roles plan cdk.out --out plan.json --name-prefix acme-vams \
        --tag owner=iam-team --permissions-boundary arn:aws:iam::111111111111:policy/example-boundary
    ```

    `plan` writes four files beside `--out`:

    | File                 | Content                                                                                                                                                                                                                       |
    | -------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
    | `plan.json`          | Per role: the trust document, managed policy ARNs, resolved statements, the layout of the inline or customer-managed policies, and findings. Sorted keys and no timestamp, so the same input and options give the same bytes. |
    | `plan.mapping.json`  | `{"vamsStacks": {"generateReportOnly": false, "precreatedRoles": {...}}}`, ready to merge into `iamRoleConfig.json`.                                                                                                          |
    | `plan.review.md`     | What a person must read: each `Resource: *` that needs review, each name pattern, each placeholder, and the largest roles.                                                                                                    |
    | `plan.manifest.json` | The time of generation and the SHA-256 of the plan. The only file with a timestamp.                                                                                                                                           |

4.  **Read the review file.** The IAM team reads `plan.review.md` and the plan. A statement on `Resource: "*"` with a wildcard action stays refused until its SHA-256 is listed under `reviewedAllow` in the plan (see [Safety rules](#safety-rules)).
5.  **Validate.** Offline checks (the trust guard, the permission rules, the syntax of every IAM document, sizes and quotas) and IAM Access Analyzer for the permissions and the trust documents. `--approve` records the plan's hash in its manifest when every check passes.

    ```bash
    vams-iam-roles validate plan.json --approve
    ```

    Four results to expect on the first plan:

    -   **Scopes for every resource of a type.** Before the first deploy the plan cannot name a KMS key, a Cognito user pool, an OpenSearch domain or collection, an Amazon ECR repository, a Bedrock guardrail, a CloudFront distribution or a WAF web ACL, so a statement holds a scope such as `key/*` or `userpool/<Region>_*`. On a sensitive action (decrypt, create a grant, administer users, write to a domain, update a distribution) that scope reaches resources of the account that are not VAMS's. `validate --approve` and `apply` refuse such a statement until the IAM team has read it and run `vams-iam-roles validate plan.json --approve --accept-type-wide`, which prints each statement and records its SHA-256 in the plan (`acceptedTypeWide`); a statement that is edited afterwards needs the flag again. Plain `validate` only reports their number. After the first deploy, step 8 replaces most of them by the exact ARN.
    -   **Statements that wait for the mapped report.** The discovery report cannot name a role that VAMS creates and passes to a service (the pipeline and workflow services). `plan` completes the ARN with the planned role name when the `vams-iam-role-bundle.json` file next to the report (VAMS 2.8.0 and later) identifies the role. Otherwise it leaves the statement out of the policies, lists it under `pending` in the plan and in the review file, and `validate` and `apply` report it as a warning (`pendingStatements` in `--json`, exit code unchanged). Everything else is validated and approved. Step 7 writes these statements.
    -   **An AWS managed policy the tool does not list.** The tool accepts the AWS managed policies under `service-role/` and the eight others that VAMS attaches (`AWSXrayWriteOnlyAccess`, the EKS and image-pull policies of RapidPipeline, and the two EC2 Image Builder policies). Any other one exits 4 with the role and the ARN. After the IAM team has reviewed it, `vams-iam-roles validate plan.json --approve --allow-managed-policy <ARN>` records it in the plan and the manifest. `AdministratorAccess`, `PowerUserAccess`, `IAMFullAccess` and any `...FullAccess` policy are always refused.
    -   **Without AWS access.** `--offline` skips the Access Analyzer call only. The trust guard, the permission rules, the syntax check, sizes and quotas still run and still decide the exit code, so `validate plan.json --offline --approve` approves a plan that Access Analyzer has not seen. Use it where Access Analyzer is unavailable and review the policies another way.

6.  **Dry run, then apply.** Without `--apply` nothing is written.

    ```bash
    vams-iam-roles apply plan.json
    vams-iam-roles apply plan.json --apply
    vams-iam-roles audit plan.json
    ```

    A second `apply --apply` writes nothing. `audit` exits 0 when the live roles match the plan. `apply --apply` also writes `roles-applied.json` beside the plan (each role path, the created name and ARN); check it against `plan.mapping.json` before the deploy. `apply` exits 7 while it blocks a removal, which is expected during an additive pass on a plan that replaces an earlier one (steps 7 and 8, and updates). The removals wait for the removal step.

7.  **Map, synthesize again, and apply the rest.** Merge `plan.mapping.json` into `infra/config/policy/iamRoleConfig.json`, set `generateReportOnly` to `false` and synthesize again. Its report names every role, so it names the roles that other roles may pass (`iam:PassRole`). Write the plan from it with the same options as the first plan, validate it and apply it. This adds the statements of step 5 that were waiting and changes nothing else. Then deploy as in [Deploy the solution](deploy-the-solution.md#step-8-deploy).

    ```bash
    vams-iam-roles plan cdk.out --out plan.mapped.json --mapped-report --mapping plan.mapping.json \
        --name-prefix acme-vams --tag owner=iam-team --permissions-boundary arn:aws:iam::111111111111:policy/example-boundary
    vams-iam-roles validate plan.mapped.json --approve
    vams-iam-roles apply plan.mapped.json --apply
    ```

    A plan that already lists an accepted managed policy (`--allow-managed-policy`) or accepted scopes (`--accept-type-wide`) needs the same flag again on the mapped plan, because the mapped plan is a new file.

    If `apply` stops in the middle (for example on an IAM error), what it already wrote stays, and nothing is half-written within a change. Fix the cause and run the same command again: it adds only what is missing.

8.  **After the first deploy, make the plan exact.**

    ```bash
    vams-iam-roles finalize plan.json --out plan.final.json
    vams-iam-roles narrow plan.final.json
    vams-iam-roles narrow plan.final.json --apply --confirm <identity pool id> --out plan.narrowed.json
    vams-iam-roles audit plan.narrowed.json
    ```

    `finalize` reads the stack resources from CloudFormation and replaces generated-name patterns with the exact ARNs. For a scope for every resource of a type it uses the construct that the plan recorded for it (`typeWideRefs`) and the physical id CloudFormation reports: the KMS key id, the Cognito user pool id, the OpenSearch domain name or collection id, the ECR repository name, the Bedrock guardrail, the CloudFront distribution id, the WAF web ACL (`name|id|scope`), the CodeBuild project name, the Batch job queue, the subnet id and the EFS file system id. The exact ARN replaces the scope only when the scope matches it. A resource that is not in the stacks it reads, or that appears twice, leaves the scope as it was and `finalize` says so. Roles that pass a Batch job definition or run a job, SageMaker, Step Functions executions, network interfaces and the CDK bootstrap bucket keep their scopes, because the plan has no resource to tie them to. It changes no live role. After a deploy that replaces a resource (a renamed domain, a new key), run `finalize` and `apply` again: the exact ARN of the old resource no longer matches. `narrow` writes the real Cognito identity pool id into the live trust documents in place of the placeholder.

## Two teams

The team that runs `npx cdk synth` is often not the team that creates IAM roles. The tool supports that split: the IT team needs no `cdk.out`, no VAMS checkout and no CDK. It works from the plan files alone. `export` also writes each role as plain IAM JSON for the IT team's own tooling.

### Who runs what, and which files cross over

| Step                                    | Who                                  | Command                                                          | Crosses to the other team                                                                                                                 |
| --------------------------------------- | ------------------------------------ | ---------------------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------- |
| Synthesize, plan, check offline, export | CDK (deploying) team                 | `inspect`, `plan`, `validate --offline`, `export`                | To IT: `plan.json`, `plan.manifest.json`, `plan.review.md` (or the whole export directory).                                               |
| Validate, dry run, apply, audit         | IT team                              | `validate`, `apply`, `apply --apply`, `audit`                    | To the CDK team: `roles-applied.json` (written by `apply --apply`). The CDK team keeps `plan.mapping.json` (it came from its own `plan`). |
| Map, synthesize again, mapped plan      | CDK team                             | `plan --mapped-report`, `diff`, `export`                         | To IT: the new export. IT applies it again; the pass is additive.                                                                         |
| After the first deploy: exact ARNs      | Whoever can read the deployed stacks | `finalize` (needs `cloudformation:ListStackResources`), `export` | To IT: the finalized export.                                                                                                              |
| Identity pool trust                     | IT team                              | `narrow --apply --confirm <pool id>` (also reads the stacks)     |                                                                                                                                           |

`plan.mapping.json` goes back to the CDK team in the sense that it is the one file that must end up in `infra/config/policy/iamRoleConfig.json`. If the IT team ran `plan` itself, it sends that file back. The CDK team checks `roles-applied.json` against `plan.mapping.json` before every deploy.

### The three IT touchpoints

Each touchpoint is one hand-over, export in, apply, files back.

1.  **First plan, from the unmapped synthesis.** The CDK team synthesizes with `generateReportOnly` set to `true`, runs `plan cdk.out --out plan.json` and `export plan.json --out export-1`, and sends `export-1`. IT creates the roles (`validate`, `apply`, `apply --apply`, `audit`; see the order below). Statements that pass a role that has no name yet wait (`pending`), so this first set of roles is complete except for those.
2.  **The mapped plan.** The CDK team merges `plan.mapping.json` into `iamRoleConfig.json`, synthesizes again and runs `plan cdk.out --out plan.mapped.json --mapped-report --mapping plan.mapping.json` with the same options, then `diff plan.json plan.mapped.json --check` (exit 10: additions only) and `export plan.mapped.json --out export-2`. IT applies it. The pass is additive; the new statements are the passed-role names. The CDK team deploys.
3.  **After the first deploy.** Someone with CloudFormation read access on the deployed stacks runs `finalize plan.mapped.json --out plan.final.json` and `export plan.final.json --out export-3`. IT applies it (exact ARNs replace the generated-name patterns, which can narrow permissions and show up as removals the additive pass blocks), then runs `narrow` for the Cognito identity pool trust, using the pool id from the deployed stack.

### The IT order

For any hand-over, with the export directory (or the plan file) as the argument:

```bash
vams-iam-roles validate export-1                 # checks the plan against its manifest, then the offline and Access Analyzer checks
vams-iam-roles apply export-1                    # dry run
vams-iam-roles apply export-1 --apply            # writes roles-applied.json beside the plan
vams-iam-roles audit export-1
```

`apply` exits 7 while it blocks a removal. That is expected during an additive pass, for example touchpoint 3 or an update; the removal step comes after a good deployment (see [Updating VAMS with the tool](#updating-vams-with-the-tool)).

### The export directory

```bash
vams-iam-roles export plan.json --out export-1
```

```text
export-1/
  plan.json  plan.manifest.json  plan.mapping.json  plan.review.md   # the plan files, byte for byte
  index.json                                                          # role name, file, SHA-256; the plan's SHA-256
  roles/<role name>.json                                              # one plain IAM file per role
```

Each `roles/<role name>.json` holds the `RoleName`, `Path`, `AssumeRolePolicyDocument`, `ManagedPolicyArns`, `InlinePolicies`, `CustomerManagedPolicies` (policy name, path, document), `Tags` and, when set, `PermissionsBoundary`. It has no field of the tool, so the IT team's own tooling can read it. These files are a read-only view. They leave out the findings, the pending statements and the mapping keys, so they are never read back.

-   **Every plan command takes the directory** (or the `plan.json` inside it): `validate`, `apply`, `audit`, `finalize`, `narrow`, `diff` and `export`. The tool checks `plan.json` against `plan.manifest.json`, `index.json` against the plan, and each role file against what the plan derives. A hand-edited `plan.json`, index or role file exits 4 and writes nothing. `validate --approve` needs the plan file: edit and approve before you export.
-   **Offline and deterministic.** `export` makes no AWS call, writes no timestamp or path and never writes a secret. Running it again over the same plan gives the same bytes. It refuses a plan that differs from its manifest, and checks every document that can be validated offline before it writes the first file.
-   **`roles-applied.json`.** `apply --apply` writes it beside the plan: each logical role path, the role name that was created and its ARN. Compare it with `plan.mapping.json` before the CDK deploy. `audit` reports a difference as drift (exit 7, kind `roles-applied-mismatch`).

## Commands

Every command accepts `--json` (one JSON document on stdout, also on failure) and `-v`. Logs go to stderr and never carry a CDK token, a credential or a policy body.

| Command                            | Purpose                                                                                                                                                                                                                                        |
| ---------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `inspect <cdk.out>`                | Validate the bundle and print the CDK and report format versions, the account, partition and Regions, and the role counts.                                                                                                                     |
| `plan <cdk.out> --out <plan.json>` | Resolve references and tokens, apply the trust guard, lay out the policies and write the four files.                                                                                                                                           |
| `diff <old plan> <new plan>`       | List new, changed and removed roles, and changes of the plan options (names, boundary, tags, scope). Permissions are compared, not their grouping. A renamed role is a new role and a removed one.                                             |
| `export <plan> --out <dir>`        | Write the plan as plain IAM JSON for a team that applies without `cdk.out`: one file per role, an index with SHA-256 values, and the plan files unchanged. Offline and deterministic. See [Two teams](#two-teams).                             |
| `validate <plan>`                  | Offline checks (trust guard, permission rules, sizes, quotas) and IAM Access Analyzer `ValidatePolicy` for the identity documents and the trust documents.                                                                                     |
| `apply <plan>`                     | Create roles and add what is missing. Dry run unless `--apply`. Never deletes, detaches or removes unless given a removal plan.                                                                                                                |
| `audit <plan>`                     | Compare the live roles with the plan: trust (with the guard on the live document), tags, boundary, attached policies, inline and customer-managed policies by content hash, and roles with the plan's name prefix that the plan does not hold. |
| `finalize <plan> --out <file>`     | After the first deploy, replace generated-name patterns and the scopes for every resource of a type with the exact ARNs read from CloudFormation and list the placeholder values that can be narrowed.                                         |
| `narrow <plan>`                    | Write the real Cognito identity pool id into the live trust documents. Dry run unless `--apply --confirm <pool id> --out <file>`.                                                                                                              |

### Options

| Command      | Option                                       | Meaning                                                                                                                                                                                                    |
| ------------ | -------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `plan`       | `--out FILE`                                 | Required. The plan file. The mapping, review and manifest files go beside it.                                                                                                                              |
| `plan`       | `--mapped-report`                            | The report comes from a synthesis that already maps the roles. It names the roles that other roles may pass.                                                                                               |
| `plan`       | `--mapping FILE`                             | With `--mapped-report`: check the report against this mapping file.                                                                                                                                        |
| `plan`       | `--partition`                                | `aws`, `aws-us-gov`, `aws-eusc` or `aws-cn`. The default is taken from the Region of the synthesis. It must match the Region.                                                                              |
| `plan`       | `--name-prefix`, `--name-suffix`             | Role name prefix (default `vams-pcr`) and optional suffix.                                                                                                                                                 |
| `plan`       | `--tag KEY=VALUE`                            | A tag for every role. Repeatable.                                                                                                                                                                          |
| `plan`       | `--permissions-boundary ARN`                 | The permissions boundary policy for every role.                                                                                                                                                            |
| `plan`       | `--role-path`                                | Only `/` is supported.                                                                                                                                                                                     |
| `plan`       | `--scope-match prefix\|contains`             | How generated names are matched: the prefix CloudFormation gives each type (default) or `*<stack name>*`. Prefer the default; see [Scope each role](precreated-iam-roles.md#scope-each-role).              |
| `plan`       | `--fail-on-wildcard`                         | Exit 4 when a `Resource: *` needs review.                                                                                                                                                                  |
| `diff`       | `--check`                                    | Print the summary line only and use the same exit codes, so a pipeline can require a review.                                                                                                               |
| `diff`       | `--out FILE`                                 | Also write the full result as JSON.                                                                                                                                                                        |
| `diff`       | `--old PLAN` (repeatable)                    | Another older plan applied since the last removal pass. The removal plan lists the removals of the union of every old plan.                                                                                |
| `diff`       | `--removal-plan FILE`                        | Write the new plan marked as a removal plan, needed by `apply --allow-removal`.                                                                                                                            |
| `export`     | `--out DIR`                                  | Required. The export directory. Every plan command accepts it in place of the plan file.                                                                                                                   |
| AWS commands | `--profile`, `--region`                      | The AWS profile and the Region for Region-bound services.                                                                                                                                                  |
| `validate`   | `--approve`                                  | When every check passes, record the plan file's hash in its manifest so `apply` accepts it.                                                                                                                |
| `validate`   | `--offline`                                  | Skip the Access Analyzer call (no AWS call). All other checks still run.                                                                                                                                   |
| `validate`   | `--accept-type-wide`                         | With `--approve`: accept the statements that give a sensitive action a scope for every resource of a type. They are printed and their hashes recorded in the plan.                                         |
| `validate`   | `--fail-on-wildcard`                         | Exit 4 while the plan still holds a review finding for `Resource: "*"`, a leading wildcard or a scope for every resource of a type, accepted or not. For CI.                                               |
| `validate`   | `--allow-managed-policy ARN`                 | With `--approve`: accept this AWS managed policy that a role attaches and the tool does not list. Repeatable. Recorded in the plan and the manifest. Administrator-equivalent policies are never accepted. |
| `validate`   | `--require-access-analyzer`                  | Exit 6 when Access Analyzer cannot be used.                                                                                                                                                                |
| `validate`   | `--fail-on LEVEL`                            | The lowest Access Analyzer finding type that exits 4. The default is `error`.                                                                                                                              |
| `apply`      | `--apply`                                    | Write to IAM. Without it nothing is written.                                                                                                                                                               |
| `apply`      | `--plan-sha256 HEX`                          | The SHA-256 of the plan file you reviewed, instead of the manifest beside it.                                                                                                                              |
| `apply`      | `--adopt`                                    | Also take over, or with a removal plan delete, a role that exists without the owner tag.                                                                                                                   |
| `apply`      | `--allow-removal`                            | Also run removals. Needs a plan written by `diff --removal-plan`.                                                                                                                                          |
| `finalize`   | `--out FILE`                                 | Required. The finalized plan file. Its review, mapping and manifest files go beside it.                                                                                                                    |
| `finalize`   | `--stack NAME`                               | A stack of the plan to read. Repeatable. The default is every stack of the plan.                                                                                                                           |
| `finalize`   | `--plan-sha256 HEX`                          | The SHA-256 of the plan file you reviewed, instead of the manifest beside it.                                                                                                                              |
| `narrow`     | `--apply`, `--confirm POOL_ID`, `--out FILE` | Write to IAM; confirm each identity pool id (once per pool); write the narrowed plan.                                                                                                                      |
| `narrow`     | `--plan-sha256 HEX`                          | The SHA-256 of the plan file you reviewed, instead of the manifest beside it.                                                                                                                              |

## Exit codes

| Code | Meaning                                                                                                                                                                                                                                                                                                                      |
| ---: | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
|    0 | OK.                                                                                                                                                                                                                                                                                                                          |
|    1 | Usage error.                                                                                                                                                                                                                                                                                                                 |
|    2 | Unsupported or unreadable input: an unknown cloud assembly or `aws-cdk-lib` version, or a missing report key.                                                                                                                                                                                                                |
|    3 | Unresolved reference or CDK token. The message names the role, the statement and the action.                                                                                                                                                                                                                                 |
|    4 | A policy finding of severity error, a `Resource: *` that needs review with `--fail-on-wildcard`, a plan file that differs from its recorded hash, an export directory whose plan, index or role file was edited, or a customer-managed policy to change that another principal also holds. For `plan` the files are written. |
|    5 | The trust guard refused a trust document, in a plan or on a live role. `plan` writes nothing. `apply` stops before the first write when the problem is in the plan or on a live role that the run would not replace first.                                                                                                   |
|    6 | AWS error, no credentials, no `boto3`, credentials of another account or partition, an account quota shortfall, or (with `--require-access-analyzer`) Access Analyzer unavailable.                                                                                                                                           |
|    7 | `audit`: drift between the live roles and the plan. `apply` and `narrow`: a change was blocked, such as a removal, a live trust document that is neither planned nor narrowed, or (`narrow`) a role without this deployment's owner tag.                                                                                     |
|   10 | `diff`: additions or option changes only.                                                                                                                                                                                                                                                                                    |
|   11 | `diff`: removals present (a role, a renamed role, a permission, a boundary or a tag), or a trust document changed.                                                                                                                                                                                                           |
|   70 | A defect in the tool. Report it.                                                                                                                                                                                                                                                                                             |

## Safety rules

The tool refuses the plan changes listed below before it writes anything. Each rule is checked by the tool's own tests, which run against an in-memory stand-in for IAM and never call AWS. The rules are a floor, not a proof that a plan is least-privilege: read the review file, because a statement that no rule refuses is applied as written.

-   **The trust guard has no switch to turn it off.** It runs on every role of every plan. It refuses a `*` principal, `NotPrincipal`, an empty principal, a wildcard in a principal or condition value, a `Service` value that is not a service principal name of the target partition (lower-case `<service>.amazonaws.com`, and in `aws-cn` also `<service>.amazonaws.com.cn`; an ARN, an account id, another domain, another partition's suffix, upper case, a trailing dot or a trailing space is refused), an AWS principal that is not an IAM role ARN of the target account and partition (the account root, a bare account id, an IAM user, an assumed-role session and an ARN of another partition are refused), a statement whose Effect is not Allow or whose Action is not `sts:AssumeRole`, `sts:AssumeRoleWithWebIdentity`, `sts:TagSession` or `sts:SetSourceIdentity`, an ARN outside the target account, a foreign `aws:SourceAccount`, a federated principal other than the target partition's Cognito identity host, a Cognito role without an exact audience condition under plain `StringEquals` (a `ForAllValues:` or `ForAnyValue:` operator does not count), a Cognito audience that is neither the placeholder nor an identity pool of the deployment's core stack (IAM reads condition keys without regard to case, so the value under every spelling of the audience key is checked), and a value that is not a literal. One wildcard is accepted, the one CDK writes for Step Functions: the resource part of an `aws:SourceArn` under `ArnLike` (`arn:<partition>:states:<Region>:<account>:stateMachine:*`), when the account in the ARN is the plan's account and the same statement holds `aws:SourceAccount` equal to it under `StringEquals`. Without that pair the document is refused. A scan that flags every `*` in a condition value lists this pair; it is the own-account confused-deputy condition. A refused document exits 5 and nothing is written.
-   **Placeholder, then narrow.** The Cognito unauthenticated role trusts the identity pool, which does not exist before the first deploy. The plan holds a pool id that no pool can have, under the report's own `StringEquals` condition, listed under `placeholders`. `narrow` replaces it with the real id after the first deploy, and only with a pool that is an `AWS::Cognito::IdentityPool` resource of the deployment's core stack (the stack the owner tag names; `cloudformation:ListStackResources`, nested stacks included) and that `cognito-identity:DescribeIdentityPool` finds in the account. Another identity pool of the same account is refused (exit 6), and `apply` and `audit` apply the same rule to a pool id in the plan or in a live trust document. Before any AWS call (exit 2), the tool refuses a plan that lists more than one core stack, whose roles are in a stack it does not list, or whose core stack holds none of its roles. A plan edited so that both its stack list and its role paths name another deployment's core stack is not told apart offline: the review file lists the stacks of the plan, so check that line before you approve an edited plan. `narrow` writes only to roles that carry this deployment's owner tag (exit 7 otherwise). A wildcard audience is never used, not even for a short time.
-   **References resolve to patterns of the deployment only.** `plan` also resolves four references that earlier versions refused with exit 3, each to a pattern in the deployment's own partition, account and Region: an EFS file system id (`Ref`, `fs-*`) and ARN (`file-system/fs-*`), an EFS access point id (`Ref`, `fsap-*`, written in a condition value), an AgentCore runtime ARN (`runtime/<AgentRuntimeName>-??????????`, plus its `runtime-endpoint/*`; the name must be a literal in the template) and the task definition of the Step Functions `ecs:RunTask` token (`task-definition/<family>:*`, for the action `ecs:RunTask` alone, listed under `Action`; the family is the literal `Family` of the one task definition built next to the role). Any other EFS or AgentCore type or attribute, an `ecs:RunTask` token of another shape, with other actions or in a `NotAction` statement, and a task definition or runtime name that is not certain stay an error (exit 3). The DynamoDB index, SNS topic and Step Functions execution token rules also read the statement's actions, so a `NotAction` statement with one of those tokens is exit 3 as well.
-   **Name patterns stay anchored.** A name generated at deploy time is matched on the prefix CloudFormation really gives it, with partition, Region and account fixed. That is not always `<stack name>-*`: CloudFormation cuts the stack name part of function and bucket names to 25 characters and of queue names to 33. Tables and topics keep the whole `<stack name>-*`, and state machines are `<logical id>-*`. A generated secret name keeps only the first 27 characters of the logical id, so its pattern is that prefix plus `*`, and `finalize` replaces it by the deployed secret's exact ARN; until then it also matches the same pipeline's secret of another deployment in the account and Region. A literal secret `Name` is kept, plus the 6 characters Secrets Manager adds, only when it uses the characters Secrets Manager allows (`A-Za-z0-9/_+=.@-`, at most 512); any other `Name`, and one that is a token or an intrinsic, is exit 3. The live proof found the cut when a fresh deploy failed on `lambda:GetFunction`; see [Scope each role](precreated-iam-roles.md#scope-each-role) for the rule per type. Each pattern is in the review file. An unknown CloudFormation resource type or attribute is an error (exit 3), never a pattern. `finalize` replaces a pattern only with ARNs it already matches, so a statement never gets wider, and only a pattern that carries the logical id of its resource: `<stack name>-*` and the CloudFormation stack patterns stay as they are. A `<stack name>-*` pattern also matches the resources and stacks of a deployment in the same account and Region whose stack name starts with this stack name and a dash (base name `prod-us-east-1-x` next to `prod` in `us-east-1`), so do not give one deployment a base name that starts with another's base name, Region and a dash. The stack names come from the synth's `manifest.json` and must be CloudFormation stack names (exit 2 otherwise). The `AWS::StackId` token of a role statement, and the `[object Object]` value a report of VAMS 2.7.0 or earlier prints in its place, are resolved only for CloudFormation read actions named in full, such as `cloudformation:DescribeStacks`; any other action on them is exit 3.
-   **Roles carry an owner tag.** `apply` tags each role it creates with `vams-iam-roles-owner`, a hash of the account, partition, name prefix and core stack name, so two deployments with the same prefix in one account have different tags. A role that already exists without the tag is not touched until you check it and pass `--adopt`; a role tagged for another deployment is never touched, and `--allow-removal` does not delete a role without the tag unless `--adopt` is passed. The tag tells deployments apart; it does not prove who created a role, so the next rule holds for tagged roles too. A role whose `vams-iam-roles-owner` tag holds a value this tool does not write for the plan, such as a tag written by a development build of the tool, reads as tagged for another deployment and is not changed (exit 4): check the role, remove its `vams-iam-roles-owner` tag and run `apply --adopt`.
-   **No write to a role whose live trust fails the guard.** Before the first write, `apply` runs the trust guard on the live trust document of every existing role it would change. When that trust fails, the role gets no write at all (no tag, policy, attachment or boundary) and `apply` exits 5, unless the first change to that role in the same run replaces the trust with the planned one. A replacement that removes a trust statement is such a change only in a removal plan that lists it.
-   **A shared customer-managed policy is not changed.** A new version of a customer-managed policy changes every principal that holds it, so `apply` gives an existing customer-managed policy a new version only while no IAM user, group or role other than its planned role has it attached (`iam:ListEntitiesForPolicy`). Otherwise it exits 4, names the policy and the other principals, and writes nothing.
-   **Per-role tags come from the synth.** With `app.assetBuckets.runtimeRegistration.enabled`, the synth lists the tags each role must carry in `vams-iam-role-bundle.json` (`vams:stackname` and the access tags of buckets registered at run time). `plan` copies them into the role's `tags`, `apply` sets them on a role it creates and adds a missing or different one to a role that exists, and `export` writes them into the role's file. `plan` exits 2 when the bundle lists tags and cannot be used (another VAMS version or schema), when it lists a tag the tool does not set, or when a role's `vams:stackname` names another stack than the one that holds the role. `--tag` cannot set a `vams:` key. `apply` never removes a tag; `diff` lists a role whose tags changed.
-   **Dry run by default.** `apply` and `narrow` write only with `--apply`.
-   **Additive only.** `apply` creates roles, attaches policies, writes inline and customer-managed policies, adds tags and sets a missing boundary. Anything that would remove something is reported as blocked (exit 7): a detach, a deleted inline policy, a policy that loses a permission, a trust statement that disappears, a different boundary, or a policy version that would have to be pruned. Tags that are not in the plan are left alone.
-   **Removal needs a plan from `diff` and a flag.** Run `diff OLD NEW --removal-plan FILE` and `apply FILE --apply --allow-removal`. The file lists each removal (role, kind, name) and carries a hash of the plan body. `apply` runs only the listed removals, refuses a body edited after `diff`, and keeps every other removal blocked, for example a policy that a person attached to a planned role. A removed role must carry the plan's name prefix followed by `-` and the tool's owner tag. `diff --removal-plan` refuses an old plan of another deployment (a different account, partition, Region, name prefix, role path or set of stack names).
-   **Documents are syntax-checked before any write.** `validate` and `apply` check every inline policy, customer-managed policy and trust document offline (version, effect, action names, resource ARNs of the plan's partition, IAM role ARNs that need a role name) and refuse with exit 4 naming the role and the statement, so IAM does not reject a document after earlier roles were created.
-   **The plan file is checked before any write.** `plan`, `finalize`, `narrow` and `diff --removal-plan` record the SHA-256 of the plan in `<plan>.manifest.json`. `apply`, `finalize` and `narrow` read the plan file once and refuse a plan whose bytes differ from the manifest (exit 4), or from `--plan-sha256`. `diff --removal-plan` checks every plan it reads (the old plan, the new plan and each `--old`) against its own manifest; a plain `diff` writes no plan and reads any plan. A command that writes a new plan also runs the trust guard on the plan it reads and on the plan it writes (exit 5), so a new manifest is never written for a plan that the guard or the manifest check refuses. The manifest sits beside the plan, so it catches an accidental edit, not a deliberate one by someone who can write the directory (that person can rewrite both, or run `validate --approve`). For production, the person who reviews the plan reports the SHA-256 that `validate --approve` prints, and the person who applies passes it as `--plan-sha256`. After a deliberate edit, run `validate <plan> --approve`. An export directory is checked the same way, and its index and role files too; see [Two teams](#two-teams).
-   **Permission rules are a floor.** `apply` and `validate` accept an AWS managed policy under `service-role/` or on the tool's list of the eight that VAMS attaches outside it, and refuse any other (exit 4, naming the role and the ARN; a person can accept one with `validate --approve --allow-managed-policy`). They always refuse `AdministratorAccess`, any policy named `...FullAccess` and `PowerUserAccess`, even with that flag. They also refuse an Allow with Action `*`, `*:*`, `iam:*`, `sts:*` or `NotAction`, and an Allow of the IAM actions that change who can do what (attach or put a policy, set a policy version, update a trust, create a role, user or policy, put or delete a permissions boundary, create credentials), including a wildcard action that covers one of them (`iam:Attach*`, `iam:Put*`). `sts:AssumeRole` and `iam:PassRole` on every role of an account (`*` or `role/*`) are refused as well, and so is either action on a role pattern that is not a literal name or a literal prefix with one trailing `*` (`role/vams-prod-*`): `role/*Admin`, `role/?dmin`, `role/*/vams` and `role/a*b` are refused. A policy variable (`${aws:username}`) in the Resource of any Allow statement is refused too, for every service, and `--accept-type-wide` does not accept it. An action wildcard such as `s3:Get*` on `Resource: "*"` is refused until the plan lists the statement's SHA-256 under `reviewedAllow` (the message prints it), and `iam:PassRole` on `Resource: "*"` is always refused. The reviewed plan file hash is the control that the plan you reviewed is the plan that is applied.
-   **The trust guard runs four times.** On every trust document of the plan before the first call, on the live trust document of every existing role before the first write, on the exact document of each trust write, and on the live trust document of every role after the last write.
-   **A scope for every resource of a type needs a person.** A sensitive action (KMS, Cognito, OpenSearch, Amazon ECR, Bedrock, CloudFront, WAF), or any action on `secret:*` or `arn:aws:s3:::*`, on a scope that names no resource of its own (also `key/???`, `domain/*/*`, an account wildcard) or on `key/*`, `userpool/<Region>_*`, `domain/*`, `collection/*`, `repository/*`, `guardrail/*`, `distribution/*` or `*/webacl/*` reaches resources of the account that VAMS does not own. `validate --approve` and `apply` refuse such a statement (exit 4) until `validate --approve --accept-type-wide` has printed it and recorded its hash in the plan. After the first deploy `finalize` replaces the scope by the exact ARN for every resource it finds in the stacks, and only the remainder needs the flag again. `finalize` never replaces a scope by an ARN the scope does not match. Other broad scopes (Batch jobs and job definitions, SageMaker, Step Functions, network interfaces, the CDK bootstrap bucket) stay review findings that `--fail-on-wildcard` counts. The reviewed scopes are not a limit for the roles themselves: the exact ARN holds only while the resource exists, so run `finalize` and `apply` again after a deploy replaces a key, domain or user pool.
-   **Idempotent.** The trust document, tags, boundary, attached policies and each policy document (compared by content hash, ignoring order) are compared with the live role. A second `apply` writes nothing.
-   **Same account and partition.** The credentials must belong to the plan's account and partition. IAM endpoints are chosen per partition (`aws`, `aws-us-gov`, `aws-eusc`).
-   **Quotas come from the account.** `apply` reads IAM `GetAccountSummary` and checks the number of roles, attached policies per role, customer-managed policies and every document size before the first write (exit 6), so a long trust document fails before the first role is created. A key the summary does not report falls back to the documented IAM limit. A policy that both gains and loses a statement is applied in two steps (the live statements plus the new ones, then the planned document), and the size of that union is checked too.
-   **No secrets in output.** A plan, mapping or review file that looks like it holds a credential is refused, and no log line carries a CDK token or a policy body.

### IAM permissions the tool needs

Read: `sts:GetCallerIdentity`, `iam:GetAccountSummary`, `iam:GetRole`, `iam:ListRoleTags`, `iam:ListAttachedRolePolicies`, `iam:ListRolePolicies`, `iam:GetRolePolicy`, `iam:ListRoles`, `iam:GetPolicy`, `iam:GetPolicyVersion`, `iam:ListPolicyVersions`, `iam:ListEntitiesForPolicy`, `access-analyzer:ValidatePolicy`, `cloudformation:ListStackResources` and `cognito-identity:DescribeIdentityPool`. Besides `finalize`, the commands `apply`, `audit` and `narrow` call `cloudformation:ListStackResources` on the deployment's core stack when a plan or a live trust document holds a real identity pool id, to check that the pool belongs to the deployment. `apply` calls `iam:ListEntitiesForPolicy` for each existing customer-managed policy it would change.

Write (`apply`, `narrow`): `iam:CreateRole`, `iam:UpdateAssumeRolePolicy`, `iam:TagRole`, `iam:PutRolePermissionsBoundary`, `iam:CreatePolicy`, `iam:CreatePolicyVersion`, `iam:AttachRolePolicy` and `iam:PutRolePolicy`.

Removal (removal plans only): `iam:DeleteRole`, `iam:DeleteRolePolicy`, `iam:DetachRolePolicy`, `iam:DeletePolicy`, `iam:DeletePolicyVersion` and `iam:DeleteRolePermissionsBoundary`.

Give the operator the read set for `audit` and `validate`, and add the write and removal sets only for the person who runs `apply`.

## Updating VAMS with the tool

Synthesis fails when a new role has no mapping, but it does not notice new or changed statements on a role that is already mapped (see [Updating with pre-created roles](precreated-iam-roles.md#updating-with-pre-created-roles)). The tool turns the report comparison into one command.

1.  **Before the update**, keep the plan of the deployed version (`plan.json`) from a mapped synthesis with the deployed configuration and mapping.
2.  **Synthesize the new version** with the same configuration and mapping, and write the new plan.

    ```bash
    vams-iam-roles plan cdk.out --out new.json --mapped-report <same options as the first plan>
    vams-iam-roles finalize new.json --out new.final.json
    vams-iam-roles narrow new.final.json --apply --confirm <identity pool id> --out new.narrowed.json
    vams-iam-roles diff plan.json new.narrowed.json --check
    ```

    If the deployed roles were finalized and narrowed, run `finalize` and `narrow` on the new plan **before** `diff`, `apply` and the removal step, and use `new.narrowed.json` from here on. `narrow` finds the roles already narrowed and writes no IAM change. A plain `diff` of the finalized live plan against an unfinalized new plan reports every finalized role as changed, and the removal step would put the generated-name patterns back in place of the exact ARNs. `diff` prints a hint line naming `finalize` and `narrow` when it sees this, and `apply --allow-removal` refuses a removal plan that only undoes `finalize` (exit 7). If the deployment was never finalized, skip the two commands and use `new.json` wherever `new.narrowed.json` appears below.

    Exit 0 means no change (a target that changes no IAM gives 0 after `finalize` and `narrow`), 10 means additions or option changes only, and 11 means removals or a changed trust document. `diff` without `--check` lists them. Use the narrowed plan in the commands below and keep it as the base plan of the next update.

3.  **Add first.** Keep each plan you apply; the removal step needs all of them. Validate and apply the new plan. The additive pass creates the new roles and adds the new statements. It keeps the old ones, so a policy that both gains and loses a statement is written with both until the removal step, and `apply` reports the removals it blocked (exit 7).

    ```bash
    vams-iam-roles validate new.narrowed.json --approve
    vams-iam-roles apply new.narrowed.json --apply
    ```

4.  **Map and deploy.** Add the mappings of any new role from `new.mapping.json`, synthesize and deploy.
5.  **Remove after a good deployment.** Run the end-to-end checks of the manual procedure, then write the removal plan and run the removals it lists. Keep **every plan you applied since the last removal pass** (for example the base plan and each plan applied before or after the deployment) and pass all of them. The live policies hold the union of the statements of those plans, and one `diff` sees only the statements of one old plan. A statement written from a middle plan (for example a pre-deployment plan with a broad pattern that `finalize` later narrows to the exact ARN) is then never listed, stays blocked, and `audit` exits 7. Give the first old plan as the first argument and each other one with `--old`. `audit` names the blocked statements and hints at this when it exits 7 with removals left.

    ```bash
    vams-iam-roles diff plan.json new.narrowed.json --old plan.pre-deploy.json --removal-plan removal.json
    vams-iam-roles apply removal.json --apply --allow-removal
    vams-iam-roles audit removal.json
    ```

    Keeping the old statements until then lets a rollback to the previous version keep working. This rollback was not tested.

A tool upgrade that changes the scopes it writes (for example the generated-name rules) takes the same path as a VAMS upgrade: write the plan with the new tool, `diff` it against the plan that is live, apply the additions first and the removals after a good deployment.

Roles that read a CDK asset object (the source of an image build, bucket deployments) name the object key in a statement, and the key changes whenever the source changes. Expect those roles to appear in every `diff`.

## Partitions

The commercial partition (`aws`), AWS GovCloud (US) (`aws-us-gov`) and the AWS European Sovereign Cloud (`aws-eusc`) are supported by the tool's code. The plan carries the partition in every ARN, `apply` selects the IAM and STS endpoints for that partition, and golden test bundles exist for the three VAMS configuration templates. The tool refuses a `boto3` older than 1.37.30 because older releases send EU Sovereign IAM calls to the wrong endpoint. See [What has not been proven](#what-has-not-been-proven) for what ran where.

## Troubleshooting

| Exit | Message or symptom                                  | What to do                                                                                                                                                                                                                                                                                                                                                                                                                                                      |
| ---: | --------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
|    1 | Usage error                                         | Read the help of the command (`vams-iam-roles <command> --help`). A usage error also covers a `--role-path` other than `/`, an invalid name prefix, suffix or tag, and a permissions boundary outside the plan's account and partition.                                                                                                                                                                                                                         |
|    2 | Unsupported cloud assembly or `aws-cdk-lib` version | The tool reads one list of cloud assembly versions. Use the tool release that belongs to the VAMS release that wrote the `cdk.out` folder. A report key that is missing means the synthesis was not run with `useCustomVamsStackRoles` on.                                                                                                                                                                                                                      |
|    3 | Unresolved reference or CDK token                   | The message names the role, the statement and the action. The tool never guesses: an unknown resource type, attribute or token kind needs a change in the tool. Report the message (it carries no secret) to the VAMS maintainers.                                                                                                                                                                                                                              |
|    4 | Policy finding, or plan file changed                | Read the finding. For a wildcard action on `Resource: "*"`, review the statement and list its hash under `reviewedAllow`, or narrow the resource. For a scope for every resource of a type, read the statement and run `validate <plan> --approve --accept-type-wide`, or run `finalize` after the first deploy. For a changed plan file, run `validate <plan> --approve` after your edit. For a changed export directory, export again from the reviewed plan. |
|    5 | Trust guard refused                                 | The trust document of a role is wide or points outside the account. Fix the plan or the live role. There is no flag to override the guard. A live role found with a wide trust is reported by `audit`, and `apply` writes nothing to it until its trust is replaced with the planned one.                                                                                                                                                                       |
|    6 | AWS error, credentials or quota                     | Read the message. It names a missing credential, a missing `boto3` (install the `aws` extra), credentials from another account or partition, or the quota that is short: the number of roles, a policy size, or a trust document over 2,048 characters (4,096 when the account's quota was raised). Fix the account or split the policy, then run again; nothing was written before the check.                                                                  |
|    6 | Token or session error                              | `ExpiredToken` or an invalid security token means the credentials ended. Refresh them and run the command again. Every command is safe to run again, because `apply` is idempotent.                                                                                                                                                                                                                                                                             |
|    6 | Access Analyzer unavailable                         | `validate` says so when IAM Access Analyzer is not available in the partition or Region, and still runs the offline checks. `--require-access-analyzer` makes that an error. A call that Access Analyzer refuses (`AccessDeniedException`) is an error, not a notice: give the principal `access-analyzer:ValidatePolicy`.                                                                                                                                      |
|    7 | Drift (`audit`) or blocked change (`apply`)         | `audit`: read each difference, and change the live role to match the plan or write a new plan. `apply`: the blocked change would remove something. Review it, and when it is intended follow [removal needs a plan from `diff`](#safety-rules).                                                                                                                                                                                                                 |
|   10 | `diff` additions                                    | Informational. Apply the additions before the deployment.                                                                                                                                                                                                                                                                                                                                                                                                       |
|   11 | `diff` removals                                     | A role, permission, boundary, tag or trust document is gone or changed. Review it. Apply the additive part first and the removals after the new version is deployed.                                                                                                                                                                                                                                                                                            |
|   70 | Defect in the tool                                  | Report it with the command and the exit message. Do not retry with other options.                                                                                                                                                                                                                                                                                                                                                                               |

## What the tool does not do

-   It does not run `cdk synth`, deploy VAMS or read the repository.
-   It does not create the CDK bootstrap roles. Use [Bootstrap roles](precreated-iam-roles.md#bootstrap-roles).
-   It does not create what the report does not list (the instance profile permissions of the GPU Batch pipelines, the `iam:PutRolePolicy` need of provisioned Amazon OpenSearch Service, or resource-based permissions). See [What the report does not list](precreated-iam-roles.md#what-the-report-does-not-list).
-   It does not decide that a role's permissions are enough for what runs. Run every pipeline you use and read the logs, as step 7 of [Steps](precreated-iam-roles.md#steps) describes.
-   It does not change any VAMS authorization decision. It only creates IAM roles outside VAMS.
-   `audit` does not show who else can reach a bucket registered at run time. That bucket's policy admits every role of the account that carries the deployment's `vams:stackname` and an access tag, and whose name matches the name condition if you added one (see [The tagging risk and how to limit it](external-s3-setup.md#the-tagging-risk-and-how-to-limit-it)). `audit` checks only the roles of the plan and the roles whose name starts with the plan's name prefix and `-`:
    -   On a planned role it reports a tag of the plan that is missing or has another value, not a tag the role carries beyond the plan, such as an access tag a newer release no longer lists (`apply` never removes a tag, and `diff` shows the change between the two plans; see [Safety rules](#safety-rules)).
    -   It lists a role with the plan's name prefix that the plan does not hold as `unplanned-role`, without checking its tags (it checks its trust only), and it checks no role of another name, so a role of another name that carries the tags is not reported.
    -   It does not see session tags passed with `sts:TagSession`, and it reads no bucket policy, key policy or service control policy.

## What has been tested and what has not been proven

### What is tested

The tool's own test suite (`tools/VamsIamRoles/tests`) runs in the VAMS continuous integration without AWS access, on Ubuntu with Python 3.12 and 3.13, on Windows and macOS with Python 3.13, with and without `boto3`. It covers:

-   The plan, mapping and review files for golden bundles of the commercial, AWS GovCloud (US) and AWS European Sovereign Cloud templates and for the commercial template with the pipelines that need no external credential turned on. The golden bundles come from a synthesis of a synthetic configuration. Running a cell twice gives the same bytes.
-   The trust guard cases, including the wildcard Cognito audience.
-   Exit codes and the output of `diff`, and that no log line carries a token, a credential or a policy body.
-   `validate`, `apply`, `audit`, `finalize` and `narrow` against an in-memory IAM, STS, Cognito, CloudFormation and Access Analyzer. The stand-in checks every trust document it receives against its own statement of the trust rule, written separately from the tool's guard, so a test fails when a wide or foreign trust is sent at any point. The tests cover idempotence, removals, the gain-and-loss policy, quotas, partitions and error translation.
-   A VAMS test that fails when an `aws-cdk-lib` update moves the cloud assembly version past what the tool supports.

### What has not been proven

The live proof of the tool itself against real AWS accounts is **not done yet** for these cases, so treat each as untested and run your own proof before relying on it:

-   A first deployment (fresh) and an update (upgrade) of a VAMS deployment whose roles the tool created, including the pipelines and the end-to-end checks.
-   AWS GovCloud (US) and AWS European Sovereign Cloud: the IAM and STS endpoints, the availability of Access Analyzer, the Cognito federated host and `DescribeIdentityPool`, and the physical ids of `AWS::Cognito::IdentityPool` need a run in those partitions.
-   A customer managed KMS key (`useKmsCmkEncryption`).
-   An Application Load Balancer instead of Amazon CloudFront, a custom domain, and an external identity provider instead of Amazon Cognito.
-   Amazon OpenSearch Service (Provisioned) and vector search.
-   Pre-created or scoped CDK bootstrap roles, and a restricted deploy principal.
-   A permissions boundary on the roles the tool creates, beyond what the offline tests check. The tool creates roles without a boundary unless you pass `--permissions-boundary`, so set one and limit the identity that runs `apply` (role name prefix, and the `iam:PermissionsBoundary` condition on `iam:CreateRole`).
-   Pipelines other than those the manual proof ran, and the add-ons.
-   The exact ARNs that `finalize` builds were read from a deployed commercial stack (Cognito user pool, OpenSearch Serverless collection, CloudFront distribution, WAF web ACLs, Bedrock guardrail) and checked with the IAM policy simulator. A customer managed key, an Amazon OpenSearch Service domain and an Amazon ECR repository follow the documented `Ref` values and were not read from a deployed stack.
-   Rolling back to the previous VAMS version after an update.
-   Teardown with the removal plan against a live account.

The manual procedure's own proof, which this tool automates, is described in [What is checked and what is not](precreated-iam-roles.md#what-is-checked-and-what-is-not).

## Related resources

-   [Deploy with pre-created IAM roles](precreated-iam-roles.md)
-   [Advanced IAM role customization](configuration-reference.md#advanced-iam-role-customization-appiamroleconfig) and the [`iamRoleConfig.json` format](configuration-reference.md#iamroleconfigjson-format)
-   [Deploy the solution](deploy-the-solution.md)
-   [Update the solution](update-the-solution.md)
