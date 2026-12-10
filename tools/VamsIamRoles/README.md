# vams-iam-roles

`vams-iam-roles` turns the `cdk.out` bundle of a VAMS synth into a plan of pre-created IAM roles that an
IAM team can read, review and create. It is for deployments that set `app.iamRoleConfig.useCustomVamsStackRoles`
and map every role in `vamsStacks.precreatedRoles` of `infra/config/policy/iamRoleConfig.json`.

CDK writes `cdk.out/iam-policy-report.json` in that mode, but the report is not usable as policy. It holds unresolved
CDK tokens, construct references instead of ARNs, patterns that never match, and trust documents that point at
resources that do not exist yet. The tool resolves every reference from the synthesized templates, refuses what it
cannot resolve, and writes three files: the plan, the role mapping to paste into `iamRoleConfig.json`, and a review
file.

The tool never runs CDK, never needs the VAMS repository and needs no AWS credentials for the commands in this
release. Run `npx cdk synth` on the VAMS checkout, hand the `cdk.out` folder to the IAM team, and run the tool on it.

## Install

Python 3.12 or later. The offline commands use the standard library only.

```bash
pipx install ./tools/VamsIamRoles      # or: pip install ./tools/VamsIamRoles
vams-iam-roles --version
```

Without installing: `cd tools/VamsIamRoles && python -m vams_iam_roles --help`.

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

## Commands

| Command                            | Purpose                                                                                                                                                                                       |
| ---------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `inspect <cdk.out>`                | Validate the bundle; print the CDK and report format versions, the account, partition and Regions, and the role counts.                                                                       |
| `plan <cdk.out> --out <plan.json>` | Resolve references and tokens, apply the trust guard, lay out the policies, write the files above.                                                                                            |
| `diff <old plan> <new plan>`       | New, changed and removed roles, and changes of the plan options (names, boundary, tags, scope). Permissions are compared, not their grouping. A renamed role is a new role and a removed one. |

Options of `plan`: `--mapped-report`, `--mapping FILE`, `--partition` (must match the Region; needed only for a Region the tool does not know), `--name-prefix`, `--name-suffix`, `--tag KEY=VALUE`
(repeatable), `--permissions-boundary ARN`, `--role-path /` (the only supported path), `--scope-match prefix|contains`,
`--fail-on-wildcard`. Every command takes `--json` (one JSON document on stdout, also on failure) and `-v`.
Logs go to stderr and never carry a CDK token, a credential or a policy body.

## Exit codes

| Code | Meaning                                                                                                                   |
| ---: | ------------------------------------------------------------------------------------------------------------------------- |
|    0 | ok                                                                                                                        |
|    1 | usage error                                                                                                               |
|    2 | unsupported or unreadable input (unknown cloud assembly or aws-cdk-lib version, a report key missing)                     |
|    3 | unresolved reference or CDK token: the message names the role, the statement and the action                               |
|    4 | policy findings of severity error, or a `Resource: *` that needs review with `--fail-on-wildcard`. The files are written. |
|    5 | the trust guard refused a trust document. Nothing is written.                                                             |
| 6, 7 | reserved for the AWS commands (`apply`, `audit`)                                                                          |
|   10 | `diff`: additions or option changes only                                                                                  |
|   11 | `diff`: removals present (a role, a renamed role, a permission, a boundary or a tag), or a trust document changed         |

`diff old.json new.json --check` prints the summary line only and uses the same codes, so a pipeline can require a
review when synthesis succeeds but the permissions changed.

## Safety rules

-   The trust guard runs on every role of every plan. It refuses a `*` principal, `NotPrincipal`, a wildcard in a
    principal or condition value, a principal or ARN outside the target account, a foreign `aws:SourceAccount`, a
    federated principal other than Cognito identity, a Cognito role without an exact audience condition, and a value
    that is not a literal.
-   The Cognito unauthenticated role trusts the identity pool, which does not exist before the first deploy. The plan
    holds a never-matching placeholder pool id under the report's own `StringEquals`. It is listed under
    `placeholders` and replaced with the real id after the first deploy.
-   A resource name that is generated at deploy time is matched on `<stack name>-*` (partition, Region and account are
    always fixed). A pattern is listed in the review file. An unknown CloudFormation type or attribute is an error,
    never a pattern.
-   The plan is refused when it holds something that looks like a credential.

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

See `CLAUDE.md` for the layout, the golden bundles and how to regenerate them.
