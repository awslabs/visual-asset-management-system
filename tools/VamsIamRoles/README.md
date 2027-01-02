# vams-iam-roles

`vams-iam-roles` turns the `cdk.out` bundle of a VAMS synth into a plan of pre-created IAM roles that an
IAM team can read, review and create. It is for deployments that set `app.iamRoleConfig.useCustomVamsStackRoles`
and map every role in `vamsStacks.precreatedRoles` of `infra/config/policy/iamRoleConfig.json`.

CDK writes `cdk.out/iam-policy-report.json` in that mode, but the report is not usable as policy. It holds unresolved
CDK tokens, construct references instead of ARNs, patterns that never match, and trust documents that point at
resources that do not exist yet. The tool resolves every reference from the synthesized templates, refuses what it
cannot resolve, and writes three files: the plan, the role mapping to paste into `iamRoleConfig.json`, and a review
file.

The tool never runs CDK and never needs the VAMS repository. `inspect`, `plan` and `diff` need no AWS credentials.
`validate`, `apply`, `audit`, `finalize` and `narrow` call AWS with the standard boto3 credential chain. Run
`npx cdk synth` on the VAMS checkout, hand the `cdk.out` folder to the IAM team, and run the tool on it.

The user guide is the docs-site page [IAM roles tool](../../documentation/docusaurus-site/docs/deployment/precreated-iam-roles-tool.md); the manual procedure it automates is [Deploy with pre-created IAM roles](../../documentation/docusaurus-site/docs/deployment/precreated-iam-roles.md).

## Install

Python 3.12 or later. The offline commands use the standard library only. The commands that call AWS need `boto3`,
which is the optional extra `aws`.

```bash
pipx install "./tools/VamsIamRoles[aws]"      # or: pip install "./tools/VamsIamRoles[aws]"
vams-iam-roles --version
```

Without installing: `cd tools/VamsIamRoles && python -m vams_iam_roles --help`.

The tool needs Python 3.12 or later (the minimum of `vamscli`). On a host whose default `python3` is older (many Linux
images ship 3.9 to 3.11), name the interpreter: `python3.12 -m pip install "./tools/VamsIamRoles[aws]"`, or
`pipx install --python python3.12 "./tools/VamsIamRoles[aws]"`. The test suite uses `sys.stdlib_module_names` and runs
only on that minimum or later.

## Quick start

```bash
vams-iam-roles inspect cdk.out
vams-iam-roles plan cdk.out --out plan.json --name-prefix acme-vams
```

`plan` writes four files beside `--out`:

| File                 | Content                                                                                                                                                                                                                     |
| -------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `plan.json`          | Schema-versioned plan: per role the trust document, managed policy ARNs, resolved statements, inline or customer-managed policy layout, findings. Sorted keys, no timestamp, byte-identical for the same input and options. |
| `plan.mapping.json`  | `{"vamsStacks": {"generateReportOnly": false, "precreatedRoles": {...}}}`, ready to merge into `iamRoleConfig.json`.                                                                                                        |
| `plan.review.md`     | What a person must read: every `Resource: *` that needs review, every pattern, every placeholder, the largest roles.                                                                                                        |
| `plan.manifest.json` | The time of generation and the plan's SHA-256. The only file with a timestamp.                                                                                                                                              |

After the roles exist and the mapping is in `iamRoleConfig.json`, synthesize again and run
`vams-iam-roles plan cdk.out --out plan.json --mapped-report` to get the plan for the mapped synth. Its report names
the roles that other roles are allowed to pass (`iam:PassRole`), which the first report cannot.

The discovery report writes `arn:<partition>:iam::<account>:role` (no name) for a role that VAMS creates and passes to a
service. The tool assigns the role names, so `plan` completes such an ARN with the planned name when the sidecar
`vams-iam-role-bundle.json` of the same synth (schema version 1, status `complete`, same VAMS version) names the passed
role. Without a usable sidecar the statement cannot be completed: `plan` leaves it out of the policies, lists it under
the role's `pending` with the reason `needs-mapped-report` (and in the review file), and the plan made from the mapped
report writes it. `validate` and `apply` of the first plan treat these as a warning and write everything else.

## Commands

| Command                            | Purpose                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                               |
| ---------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `inspect <cdk.out>`                | Validate the bundle; print the CDK and report format versions, the account, partition and Regions, and the role counts.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                               |
| `plan <cdk.out> --out <plan.json>` | Resolve references and tokens, apply the trust guard, lay out the policies, write the files above.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                    |
| `diff <old plan> <new plan>`       | New, changed and removed roles, and changes of the plan options (names, boundary, tags, scope). Permissions are compared, not their grouping. A renamed role is a new role and a removed one. A placeholder pool id and its narrowed pool id are the same trust. When the old plan was finalized and the new one is not, prints a hint to run `finalize` and `narrow` on the new plan first (exit codes unchanged), and `apply --allow-removal` refuses a removal plan that only undoes `finalize` (exit 7). `--removal-plan FILE` writes the new plan marked as a removal plan. `--old PLAN` (repeatable) adds every other plan that was applied since the last removal pass: the removal plan then lists the removals of the union of all old plans.                |
| `export <plan> --out <dir>`        | Write the plan as plain IAM JSON for a team that applies without `cdk.out`: `roles/<role name>.json` per role (trust document, managed policy ARNs, inline and customer-managed policy documents, tags, permissions boundary, path), `index.json` (role name, file, SHA-256 and the plan's SHA-256) and `plan.json`, `plan.manifest.json`, `plan.mapping.json`, `plan.review.md` unchanged. Offline and deterministic; refuses a plan that differs from its manifest, and checks every document before the first file is written. Re-running is idempotent.                                                                                                                                                                                                           |
| `validate <plan>`                  | Offline checks (trust guard, sizes, quota) and IAM Access Analyzer `ValidatePolicy` for the identity documents and the trust documents. `--approve` also refuses a sensitive action on a scope for every resource of a type until `--accept-type-wide` records it; `--fail-on-wildcard` exits 4 while a review finding of that kind is left. `--offline` skips the Access Analyzer call only: the trust guard, the permission rules, the offline document syntax check, sizes and quotas still run and still decide the exit code. `--approve` records the plan hash; `--allow-managed-policy ARN` (with `--approve`) records an accepted AWS-managed policy. Statements that wait for the mapped report are listed as a warning (`pendingStatements`), not an error. |
| `apply <plan>`                     | Dry run by default; `--apply` writes. Creates roles and adds what is missing; never deletes, detaches or removes.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                     |
| `audit <plan>`                     | Compares the live roles with the plan: trust (guard on the live document), tags, boundary, attached policies, inline and customer-managed policies by content hash, and roles with the plan's name prefix that the plan does not hold.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                |
| `finalize <plan> --out <file>`     | After the first deploy: reads the stack tree from CloudFormation and replaces generated-name patterns by the exact ARNs. Lists the placeholder values that can be narrowed. Changes no live role.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                     |
| `narrow <plan>`                    | Writes the real Cognito identity pool id into the live trust documents (dry run unless `--apply --confirm <pool id> --out <file>`).                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                   |

Every command that takes a plan (`validate`, `apply`, `audit`, `finalize`, `narrow`, `diff`, `export`) also accepts an
export directory, or the `plan.json` inside it. The plan is checked against its manifest, and the index and every
per-role file against what the plan derives; an edited one exits 4. The per-role files are a read-only view for the IT
team's own tooling and are not an import source (they lose the findings, pending narrowings and mapping keys), so
`validate --approve` and `--allow-managed-policy` need the plan file, not the directory.

`apply --apply` writes `roles-applied.json` beside the plan (each logical role path, the created role name and ARN; no
timestamp). Compare it with `plan.mapping.json` before the CDK deploy: `audit` reports a difference as drift (exit 7,
kind `roles-applied-mismatch`).

Each role's own tags come from the synth's `vams-iam-role-bundle.json` (the run-time bucket access tags and `vams:stackname`); `apply` sets them on new roles and adds them to existing ones, and never removes one.

Options of `plan`: `--mapped-report`, `--mapping FILE`, `--partition` (must match the Region; needed only for a Region the tool does not know), `--name-prefix`, `--name-suffix`, `--tag KEY=VALUE` (not a `vams:` key)
(repeatable), `--permissions-boundary ARN`, `--role-path /` (the only supported path), `--scope-match prefix|contains`,
`--fail-on-wildcard`. Every command takes `--json` (one JSON document on stdout, also on failure) and `-v`.
Logs go to stderr and never carry a CDK token, a credential or a policy body.

## Exit codes

| Code | Meaning                                                                                                                                                       |
| ---: | ------------------------------------------------------------------------------------------------------------------------------------------------------------- |
|    0 | ok                                                                                                                                                            |
|    1 | usage error                                                                                                                                                   |
|    2 | unsupported or unreadable input (unknown cloud assembly or aws-cdk-lib version, a report key missing)                                                         |
|    3 | unresolved reference or CDK token: the message names the role, the statement and the action                                                                   |
|    4 | policy findings of severity error, or a `Resource: *` that needs review with `--fail-on-wildcard`. The files are written.                                     |
|    5 | the trust guard refused a trust document. Nothing is written.                                                                                                 |
|    5 | (AWS commands) the guard found a problem in a plan or in a live role; `apply` stops before the first write when it is in the plan                             |
|    6 | AWS error, no credentials, no boto3, credentials of another account or partition, or an account quota shortfall                                               |
|    7 | `audit`: drift between the live roles and the plan. `apply`, `narrow`: a change was blocked (a removal, or a live trust that is neither planned nor narrowed) |
|   10 | `diff`: additions or option changes only                                                                                                                      |
|   11 | `diff`: removals present (a role, a renamed role, a permission, a boundary or a tag), or a trust document changed                                             |

`diff old.json new.json --check` prints the summary line only and uses the same codes, so a pipeline can require a
review when synthesis succeeds but the permissions changed.

## Safety rules

-   The trust guard runs on every role of every plan. It refuses a `*` principal, `NotPrincipal`, an empty principal, a wildcard in a
    principal or condition value, a `Service` value that is not a service principal name of the target partition (lower-case DNS labels and `.amazonaws.com`, in `aws-cn` also `.amazonaws.com.cn`; an ARN, an account id, another domain or another partition's suffix is refused), an AWS principal that is not an IAM role ARN of the target account and partition (the account root, a bare account id, an IAM user, an assumed-role session and another partition are refused), a statement without Effect Allow or with an action other than `sts:AssumeRole`, `sts:AssumeRoleWithWebIdentity`, `sts:TagSession` and `sts:SetSourceIdentity`, an ARN outside the target account, a foreign `aws:SourceAccount`, a
    federated principal other than the target partition's Cognito identity host, a Cognito role without an exact audience condition under plain `StringEquals`, a Cognito audience that is neither the placeholder nor an identity pool of the deployment's core stack (IAM reads condition keys without regard to case, so the value under every spelling of the audience key is checked), and a value
    that is not a literal. One wildcard is accepted: the resource part of an `aws:SourceArn` under an `ArnLike`
    operator, as CDK writes it for Step Functions (`arn:<partition>:states:<Region>:<account>:stateMachine:*`). The
    account in that ARN must be the plan's account and the same statement must also hold `aws:SourceAccount` equal
    to the plan's account under `StringEquals`; without that pair, or with another account in either, the guard
    refuses the document. A scan that flags any `*` in a condition value reports this pair as a wildcard, and it is
    the own-account confused-deputy condition.
-   The Cognito unauthenticated role trusts the identity pool, which does not exist before the first deploy. The plan
    holds a never-matching placeholder pool id under the report's own `StringEquals`. It is listed under
    `placeholders` and replaced with the real id after the first deploy.
-   A resource name that CloudFormation generates is scoped by the rule CloudFormation uses for that type (partition,
    Region and account are always fixed). The name is not simply `<stack name>-*`: CloudFormation cuts the stack name
    part of Lambda function, SQS queue and S3 bucket names to the type's length limit
    (`vams-core-<base>-us-east--PopulateS3AssetBucketsTa-sq5S6my4FoCa`). Lambda functions and S3 buckets keep the first
    25 characters of the stack name and SQS queues the first 33 (the whole `<stack name>-*` when the name is shorter);
    DynamoDB tables, SNS topics and log groups keep it whole (`<stack name>-*`); state machines are `<logical id>-*`;
    a generated secret name is the first 27 characters of the logical id plus `*` (a literal `Name` keeps its value,
    plus the 6 character suffix Secrets Manager adds; a `Name` with characters other than `A-Za-z0-9/_+=.@-`, or one
    that is a token or an intrinsic, is exit 3).
    The rule table is in `resolver.py` (`GENERATED_NAME_FLOOR`) and a test checks every name of a deployed stack tree.
    Two deployments whose base names share their first characters up to the cut (about 15 characters of the base name)
    can match each other's functions and buckets: give them base names that differ early. A `<stack name>-*` pattern
    (tables, topics, log groups and the nested stacks of `stack/<stack name>-*/*`) also matches the resources and stacks
    of a deployment in the same account and Region whose stack name starts with this stack name and a dash, such as
    base name `prod-us-east-1-x` next to `prod` in `us-east-1`: do not give one deployment a base name that starts with
    another's base name, Region and a dash. A pattern is listed in the review file. An unknown CloudFormation type or
    attribute is an error, never a pattern. The stack names come from `manifest.json` and must be CloudFormation stack
    names (a letter, then letters, digits and hyphens, at most 128 characters); any other name is refused (exit 2).
-   The `AWS::StackId` token (`${Token[AWS.StackId.n]}`, ASCII digits only) is resolved to the stack that holds the
    role only in the role's own policy and only for CloudFormation read actions named in full (`Describe*`, `List*`,
    `Get*`, such as `cloudformation:DescribeStacks`); a write action, an action wildcard, a statement that also has
    `NotAction`, or a role whose stack is not certain from the templates and `tree.json` is exit 3. The
    `[object Object]` value that a report of VAMS 2.7.0 or earlier prints there is scoped to the deployment's nested
    stacks under the same action rule, and is exit 3 on any other statement.
-   The plan is refused when it holds something that looks like a credential.

### AWS commands

-   **Dry run first.** `apply` and `narrow` write only with `--apply`. Without it they read the account and list what they would change.
-   **Additive.** `apply` creates roles, attaches policies, writes inline and customer-managed policies, adds tags and
    sets a missing boundary. A change that would remove something is reported as blocked (exit 7): a detach, a deleted
    inline policy, a policy document that loses a permission, a trust statement that disappears, a different boundary,
    a policy version that would have to be pruned. A policy that both gains and loses a statement is applied in two
    steps: the additive pass writes the live statements plus the new ones, and the removal pass writes the planned
    document. A removal needs both `--allow-removal` and a plan written by `diff OLD NEW --removal-plan FILE`. That
    file lists each removal (role, kind, name) and carries a hash of the plan body; `apply` runs only the listed
    removals, refuses a body edited after `diff`, and keeps every other removal (for example a policy a person
    attached to a planned role) blocked. A removed role must carry the plan's name prefix followed by `-` and the tool's owner tag (`vams-iam-roles-owner`; a role without it is only touched with `--adopt`, one tagged for another deployment never). `diff --removal-plan` refuses an old plan of another deployment. Keep every plan applied since the last removal pass and pass the others as `--old PLAN`; the live policies hold the union of their statements, and a diff from one plan leaves the rest blocked (`audit` then exits 7 and says so). Tags that
    are not in the plan are left alone.
-   **The plan file is checked before any write.** `plan`, `finalize`, `narrow` and `diff --removal-plan` write the
    SHA-256 of the plan file into `<plan>.manifest.json`. `apply`, `finalize` and `narrow` read the plan once and refuse a plan whose bytes differ from it (exit 4), or
    from `--plan-sha256`; `diff --removal-plan` checks every plan it reads against its own manifest. A command that writes a new plan also runs the trust guard on the plan it reads and on the plan it writes (exit 5). The manifest sits beside the plan and is not tamper-proof; for production pass the SHA-256 that `validate --approve` prints as `--plan-sha256`. After a deliberate edit run `validate <plan> --approve`: it repeats the checks and, when they
    pass, records the new hash. `apply` also refuses the permissions it will not write. An AWS-managed policy is accepted
    when it is under `service-role/` or on the tool's allow list (`ALLOWED_AWS_MANAGED` in `permissions.py`: the eight
    policies outside `service-role/` that VAMS constructs attach, such as `AWSXrayWriteOnlyAccess`, and a test keeps
    the list equal to the sources). Any other AWS-managed policy exits 4 with the role and the ARN, and can be accepted
    by a person with `validate <plan> --approve --allow-managed-policy <ARN>`, which records the ARN in the plan
    (`allowedManagedPolicies`, covered by the plan hash) and in the manifest. `AdministratorAccess` (and its variants),
    `PowerUserAccess`, `IAMFullAccess` and every policy named `...FullAccess` (which includes the IAM, Organizations
    and STS-wide ones) are always refused, with or without the flag. Also refused: an Allow with Action `*`, `*:*`, `iam:*`, `sts:*` or NotAction, and an Allow of the IAM actions that
    change who can do what (attach or put a policy, set a policy version, update a trust, create credentials, create a role, user or policy, put or delete a permissions boundary, and a wildcard action that covers one of them such as `iam:Attach*`; `sts:AssumeRole` and `iam:PassRole` on every role of an account, meaning any pattern that matches a role outside the plan: `arn:aws:iam::<account>:*`, `role*`, `role/?*`, `arn:aws:*`, or a role pattern that is not a literal name or a literal prefix with one trailing `*`, such as `role/*Admin`, `role/?dmin`, `role/*/vams`; a policy variable `${...}` in the Resource of any Allow statement is refused too). An
    action wildcard (`s3:*`, `s3:Get*`) on `Resource: "*"` is a review finding: `apply` and `validate` refuse it until
    the plan lists the statement's SHA-256 under `reviewedAllow` (the message prints it), and `iam:PassRole` on
    `Resource: "*"` is always refused. A wildcard action on a scoped resource (`aoss:*` on the account's collections)
    is not a finding. The rules are a floor; the file hash is the control that the reviewed plan is the one applied.
-   **Trust guard on four levels.** Before the first call, on every trust document of the plan. Before the first
    write, on the live trust document of every existing role: a role whose live trust fails gets no write at all (no
    tag, policy, attachment or boundary; exit 5) unless the first change to it in the run replaces that trust with the
    planned one, and a replacement that removes a statement counts only in a removal plan that lists it. On the exact
    document of each trust write. And after the last write, on the live trust document of every role (exit 5). A role is never
    created or updated with a wildcard or foreign trust, not even for a moment. A value that is not known before the
    first deploy, such as the Cognito identity pool id, is a never-matching placeholder until `narrow` replaces it.
-   **Idempotent.** The trust document, tags, boundary, attached policies and each policy document (compared by
    content hash, ignoring order) are compared with the live role; a second `apply` writes nothing.
-   **Same account and partition.** The credentials must belong to the plan's account and partition. IAM endpoints are
    chosen per partition (`aws`, `aws-us-gov`, `aws-eusc`). Account quotas (roles, attached policies per role,
    customer-managed policies, trust, inline and managed policy sizes) are read from IAM `GetAccountSummary` and every
    document is checked against them before the first write (exit 6), so a long trust document fails before the first
    role is created. A key the summary does not report falls back to the documented limit: a trust document is 2,048
    characters (4,096 when the account's quota was raised), an inline policy aggregate 10,240, a managed policy 6,144
    ([IAM quotas](https://docs.aws.amazon.com/IAM/latest/UserGuide/reference_iam-quotas.html)). The documents of the
    additive pass that are not the planned ones (the live statements plus the new ones, for a policy that gains and
    loses) are sized too: a union over the policy or role limit exits 6 before any write and names the role and the
    sizes. Split the plan's policies, or run the removal step first (`diff --removal-plan`, `apply --allow-removal`),
    which writes the planned document and skips the union. `validate --offline` refuses a trust document over 4,096
    characters, the most any account can raise the limit to; the account's own limit stays an `apply` check.
-   **Identity pools are looked up.** A pool id that a plan lists under `knownAudiences`, a narrowing names or a live
    trust document holds is accepted only when it is an `AWS::Cognito::IdentityPool` resource of the deployment's core
    stack, the one the owner tag names (`cloudformation:ListStackResources`, nested stacks included, read once and only
    when a real pool id appears), and `cognito-identity:DescribeIdentityPool` finds it in the account. Another pool of
    the same account is refused. Before any AWS call (exit 2; `plan`, `validate`, `apply`, `finalize`, `narrow` and
    `audit`), the tool refuses a plan that lists more than one core stack, whose roles are in a stack it does not list,
    or whose core stack holds none of its roles. A plan edited so that both its stack list and its role paths name
    another deployment's core stack is not told apart offline: the review file lists the plan's stacks, so check that
    line before you approve an edited plan. `narrow` writes only to roles that carry this deployment's owner tag (exit 7
    otherwise).
-   **A shared customer-managed policy is not changed.** `apply` gives an existing customer-managed policy a new
    version only while no IAM user, group or role other than its planned role has it attached
    (`iam:ListEntitiesForPolicy`); otherwise it exits 4 and writes nothing.
-   **The owner tag names the deployment.** `vams-iam-roles-owner` is a hash of the account, partition, name prefix and
    core stack name, so two deployments with the same prefix in one account do not take over each other's roles. It
    tells deployments apart and does not prove who created a role; the live trust check above holds for tagged roles too.
    A role whose `vams-iam-roles-owner` tag holds a value this tool does not write for the plan, such as a tag written
    by a development build of the tool, reads as tagged for another deployment and is not changed (exit 4): check the
    role, remove its `vams-iam-roles-owner` tag and run `apply --adopt`.
-   **Access Analyzer may be missing.** `validate` says so when IAM Access Analyzer is not available in a partition or
    Region and still runs the offline checks; `--require-access-analyzer` makes that exit 6. A call that Access Analyzer
    refuses (`AccessDeniedException`) is exit 6, not a notice. `validate` runs the permission rules above too.
-   **boto3 1.37.30 or later.** Releases from 1.37.27 resolve the IAM and STS endpoints of `eusc-de-east-1` (1.37.26 sends IAM to the commercial endpoint); 1.37.30 is the floor. The
    tool refuses an older one that resolves a wrong endpoint for GovCloud or EU Sovereign.
-   **Partition validation needed (GovCloud, EU Sovereign).** The commands are unit-tested against an in-memory IAM and the
    endpoint names are checked, but they have not run against a GovCloud or EU Sovereign account: the IAM and STS
    endpoints, the availability of Access Analyzer, the Cognito federated host and `DescribeIdentityPool`, and the
    `AWS::Cognito::IdentityPool` physical ids still need a run in those partitions.

### After the first deploy

```bash
vams-iam-roles finalize plan.json --out plan.final.json            # exact ARNs; lists narrowings
vams-iam-roles narrow plan.final.json                                # dry run
vams-iam-roles narrow plan.final.json --apply --confirm <identity pool id> --out plan.narrowed.json
vams-iam-roles audit plan.narrowed.json
```

`finalize` rewrites a generated-name pattern only when it carries the logical id of the resource it was made for and
replaces it only by ARNs that the pattern already matches, so a statement never gets wider. A deliberately broad
pattern such as `stateMachine:vams-*` stays, and so does every pattern without a logical id, such as `<stack name>-*`
and the CloudFormation stack patterns. A generated secret name pattern carries the logical id cut to 27 characters,
and `finalize` replaces it by the deployed secret's exact ARN.

`plan` also resolves four references that earlier versions refused with exit 3, each to a pattern in the deployment's own partition, account and Region: an EFS file system id (`Ref`, `fs-*`) and ARN (`file-system/fs-*`), an EFS access point id (`Ref`, `fsap-*`, written in a condition value), an AgentCore runtime ARN (`runtime/<AgentRuntimeName>-??????????`, plus its `runtime-endpoint/*`; the name must be a literal in the template) and the task definition of the Step Functions `ecs:RunTask` token (`task-definition/<family>:*`, for the action `ecs:RunTask` alone, listed under `Action`; the family is the literal `Family` of the one task definition built next to the role). A token rule that reads the statement's actions (this one, and the DynamoDB index, SNS topic and Step Functions execution rules) never applies to a `NotAction` statement, which is exit 3. A DynamoDB table ARN that a stack builds from the table's name (`Ref` of the table, as `Table.fromTableAttributes({ tableName })` writes it) resolves to the same scope as the table's `Arn`, and its index token to the same `/index/*` scope.

A scope for every resource of a type needs a person until `finalize` has run. `finalize` replaces `key/*`, `userpool/<Region>_*`, `domain/*`, `collection/*`, `repository/*`, `guardrail/*`, `distribution/*`, `*/webacl/*`, CodeBuild project, Batch job queue, subnet and EFS file system scopes by the exact ARN of the construct the plan recorded for them (`typeWideRefs` of each role), built from the physical id CloudFormation reports and kept only when the old scope matches it. `validate --approve` and `apply` refuse a statement that gives a KMS, Cognito, OpenSearch, ECR, Bedrock, CloudFront or WAF action such a scope until `validate <plan> --approve --accept-type-wide` has printed it and recorded its SHA-256 (`acceptedTypeWide`, covered by the plan hash). `validate --fail-on-wildcard` counts every review finding of that kind, accepted or not.

The IAM actions the AWS commands use: `sts:GetCallerIdentity`, `iam:GetAccountSummary`, `iam:GetRole`, `iam:ListRoleTags`,
`iam:ListAttachedRolePolicies`, `iam:ListRolePolicies`, `iam:GetRolePolicy`, `iam:ListRoles`, `iam:GetPolicy`,
`iam:GetPolicyVersion`, `iam:ListPolicyVersions`, `iam:ListEntitiesForPolicy` (read); `iam:CreateRole`, `iam:UpdateAssumeRolePolicy`, `iam:TagRole`,
`iam:PutRolePermissionsBoundary`, `iam:CreatePolicy`, `iam:CreatePolicyVersion`, `iam:AttachRolePolicy`,
`iam:PutRolePolicy` (write); `iam:DeleteRole`, `iam:DeleteRolePolicy`, `iam:DetachRolePolicy`,
`iam:DeletePolicy`, `iam:DeletePolicyVersion`, `iam:DeleteRolePermissionsBoundary` (removal plans only);
`access-analyzer:ValidatePolicy`, `cloudformation:ListStackResources`, `cognito-identity:DescribeIdentityPool`.

## Supported formats

The tool reads cloud assembly schema major 55 (`manifest.json`) written by `aws-cdk-lib` 2.x, and the report keys
`roleConstructPath`, `roleName`, `assumeRolePolicy`, `managedPolicyArns`, `identityPolicyStatements` and
`managedPolicyStatements`. The cloud assembly major follows the `aws-cdk-lib` version VAMS installs, not the VAMS version: `infra/test/config/vamsIamRolesToolFormat.test.ts` fails when an `aws-cdk-lib` bump moves it past what the tool supports. A release of the tool is bound to a VAMS release and carries its version number.
Golden bundles for the commercial, GovCloud and EU Sovereign templates are in `tests/fixtures/golden`.

## Development

```bash
cd tools/VamsIamRoles
python -m unittest discover -s tests -v
```

The AWS commands are tested against an in-memory stand-in for IAM (`tests/fakeaws.py`); no test calls AWS. Tests that
need boto3 are skipped when it is not installed. CI runs the suite without boto3 (to prove the offline commands) and
with boto3 from `uv.lock` (`uv sync --frozen --extra aws`).

See `CLAUDE.md` for the layout, the golden bundles and how to regenerate them.
