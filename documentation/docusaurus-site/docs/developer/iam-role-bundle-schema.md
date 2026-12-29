# IAM Role Bundle Schema

With pre-created VAMS stack roles (`app.iamRoleConfig.useCustomVamsStackRoles`), the CDK synth writes two files into `cdk.out`:

-   `iam-policy-report.json` and `iam-policy-report.txt`, written by AWS CDK. VAMS does not change them.
-   `vams-iam-role-bundle.json`, written by VAMS (VAMS 2.8.0 and later). This page is its contract.

The bundle answers three gaps of the report:

-   A statement resource that is an unresolved token (`${Token[TOKEN.n]}`) or a construct reference (`(path/To/Resource.Arn)`) is evaluated against the synthesized stacks. What cannot be evaluated is listed with a kind and a reference.
-   A role passed to another service (`iam:PassRole`) is named by its construct path and mapped name. The report shows only `arn:<partition>:iam::<account>:role`.
-   Every role has an explicit status, so a tool does not infer it from `missing role`.

The file is the same for the same input: keys are sorted, nothing has a timestamp, and it holds no secret. Nothing is written with the switch off, and a problem building it never fails the synth.

## When to use it

A tool that reads the bundle accepts it only when `schemaVersion` is a version the tool knows and `vamsVersion` equals the version of the deployment. Otherwise it falls back to the report. Discovery templates (`generateReportOnly: true`) are never deployed; the bundle of a discovery synth only describes them.

## Schema, version 1

```json
{
    "cdkLibVersion": "2.278.0",
    "mode": "discovery",
    "partialReasons": [],
    "partition": "aws",
    "passedRoles": [
        {
            "mappedName": null,
            "passedBy": "<stack>/ApiBuilder2/pipelineService/ServiceRole",
            "passedRolePath": "<stack>/ApiBuilder2/lambdaPipelineRole",
            "statementIndex": 19
        }
    ],
    "reportFile": "iam-policy-report.json",
    "roles": [
        {
            "mappedName": null,
            "path": "<stack>/ApiBuilder2/lambdaPipelineRole",
            "status": "to-create"
        }
    ],
    "schemaVersion": 1,
    "statements": [
        {
            "index": 0,
            "resolved": [
                {
                    "actions": ["dynamodb:GetItem"],
                    "effect": "Allow",
                    "resources": ["arn:aws:dynamodb:us-east-1:111111111111:table/example"]
                }
            ],
            "rolePath": "<stack>/ApiBuilder/addComment/ServiceRole",
            "unresolved": [
                {
                    "kind": "dynamodb-index-no-value",
                    "ref": "<stack>/StorageResourcesBuilder/ExampleTable/Resource"
                }
            ]
        }
    ],
    "status": "complete",
    "vamsVersion": "2.8.0"
}
```

| Field            | Meaning                                                                                                                                                                    |
| ---------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `schemaVersion`  | `1`. A breaking change raises it.                                                                                                                                          |
| `vamsVersion`    | `VAMS_VERSION` of the code that synthesized.                                                                                                                               |
| `cdkLibVersion`  | Version of `aws-cdk-lib` that synthesized.                                                                                                                                 |
| `partition`      | `aws`, `aws-us-gov` or `aws-eusc`, read from the synthesized ARNs, or `unknown`.                                                                                           |
| `mode`           | `discovery` (`generateReportOnly: true`, nothing mapped yet) or `mapped` (`generateReportOnly: false`).                                                                    |
| `reportFile`     | The CDK report the bundle accompanies.                                                                                                                                     |
| `status`         | `complete`, or `partial` when something could not be built or reconciled with the report. A partial bundle explains itself in `partialReasons` and is not a policy source. |
| `partialReasons` | Sorted reasons, empty when complete. A reason never carries a secret.                                                                                                      |

`roles[]` has one entry per role of the report, sorted by `path`:

| Field        | Meaning                                                                                                                                                                                                                                                                                                                                                                                                                                                                                       |
| ------------ | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `path`       | Construct path: the key `precreatedRoles` maps to a role name.                                                                                                                                                                                                                                                                                                                                                                                                                                |
| `status`     | `to-create` (no name mapped), `mapped` (a name is mapped) or `service-linked` (AWS creates it; nothing to map).                                                                                                                                                                                                                                                                                                                                                                               |
| `mappedName` | The mapped role name for `mapped`, otherwise `null`.                                                                                                                                                                                                                                                                                                                                                                                                                                          |
| `tags`       | Present only when the role must carry tags (VAMS 2.8.0 and later): with `app.assetBuckets.runtimeRegistration.enabled`, `vams:stackname` (the name of the top-level stack that holds the role), `vams:assetBucketsRead` and, for a role that writes asset locations, `vams:assetBucketsWrite`, each `true`. These are the tags AWS CDK puts on the role when it creates it. Absent on `service-linked` roles. An optional field added in schema 1: a reader that does not know it ignores it. |

`passedRoles[]` has one entry per `iam:PassRole` target, sorted by `passedBy` and `statementIndex`:

| Field            | Meaning                                                                                                                                                                           |
| ---------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `passedBy`       | Construct path of the role whose statement passes the role.                                                                                                                       |
| `statementIndex` | Index of the statement in that role's `statements`.                                                                                                                               |
| `passedRolePath` | Construct path of the passed role, or `null` when it cannot be named (discovery mode, and the role is not one VAMS records). The statement then lists `passed-role-unidentified`. |
| `mappedName`     | The name the passed role is mapped to, or `null`.                                                                                                                                 |

`trustedRoles[]` (VAMS 2.8.0 and later; present only when there is an entry, an optional field added in schema 1) has one entry per role whose trust names another VAMS role as its principal, sorted by `trustingRolePath`. With `app.assetBuckets.runtimeRegistration.enabled` the bucket validation canary role trusts the validation function's role. A discovery report writes that principal as `arn:<partition>:iam::<account>:role` with no name; `vams-iam-roles plan` writes the trusted role's planned name into the trust, so the trust stays one exact role ARN of the account:

| Field              | Meaning                                                    |
| ------------------ | ---------------------------------------------------------- |
| `trustingRolePath` | Construct path of the role whose trust names another role. |
| `trustedRolePath`  | Construct path of the role the trust names.                |
| `mappedName`       | The name the trusted role is mapped to, or `null`.         |

`statements[]` has one entry per identity-policy statement of each role, sorted by `rolePath` and `index` (the index in the report's `identityPolicyStatements`):

| Field          | Meaning                                                                                                                                                                                                                                                                                    |
| -------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `resolved[]`   | Always one entry: `effect`, sorted `actions`, sorted `resources` whose values were evaluated, and `conditions` when the statement has a Condition. `resources: []` means no resource could be evaluated, not that the statement grants nothing: the `unresolved` entries say what is left. |
| `unresolved[]` | Resource values that could not be evaluated: `kind`, `ref` and, for a value composed of several parts, `pattern`.                                                                                                                                                                          |

A `pattern` is the value with every part that could be evaluated filled in and every other part written as `<kind:ref>`, for example `arn:aws:dynamodb:us-east-1:111111111111:table/<generated-physical-name:<stack>/Table/Resource>/index/*`. A tool that narrows the value after deployment replaces each marker with the deployed name.

Nothing in `unresolved` is widened to `*`. A `*` in `resolved` is a `*` in the report.

Condition values are evaluated the same way. A value that cannot be evaluated is replaced in `conditions` by a `<kind:ref>` marker that matches nothing, and is listed as `condition-value` with that marker as `pattern`; the condition is never dropped and no CloudFormation intrinsic is emitted.

### Statements and roles CDK adds during synthesis

AWS CDK adds roles and statements while it synthesizes (the provider role of the S3 auto-delete custom resource, and the `DenyEniChangesByFunctionCode` Deny that every Lambda role gets with the VPC). VAMS merges them into the bundle from the final report after synthesis. They are not evaluated: a reference in one is listed as `rendered-reference`. After merging, the bundle checks that each role has one statement for each statement of the report; a role or count that does not match makes the bundle `partial` with the reason. A tool that trusts the bundle for policy accepts only `status: "complete"`.

## Unresolved kinds

| Kind                                           | Meaning                                                                                                                                                                                                                           | `ref`                                  |
| ---------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | -------------------------------------- |
| `dynamodb-index-no-value`                      | A DynamoDB index grant of a table that has no index: the token resolves to nothing, so the template has no such resource                                                                                                          | Construct path of the table            |
| `generated-physical-name`                      | The resource has no name set in the stack, so CloudFormation names it at deploy                                                                                                                                                   | Construct path of the resource         |
| `batch-job-queue-name`                         | An AWS Batch job queue ARN (generated name)                                                                                                                                                                                       | Construct path of the queue            |
| `batch-job-definition-name`                    | An AWS Batch job definition ARN                                                                                                                                                                                                   | Construct path of the job definition   |
| `unsupported-resource-type`                    | A resource type whose ARN the bundle does not derive                                                                                                                                                                              | Construct path and CloudFormation type |
| `unsupported-attribute`                        | An attribute other than `Arn`                                                                                                                                                                                                     | Construct path and attribute           |
| `pseudo-parameter`                             | A value known only at deploy (`AWS::StackId`)                                                                                                                                                                                     | Stack path and parameter               |
| `cross-stack-reference`, `parameter-reference` | A reference to another stack or a template parameter                                                                                                                                                                              | The logical id or path                 |
| `intrinsic-function`                           | An intrinsic function the bundle does not evaluate                                                                                                                                                                                | The function name                      |
| `token-no-value`                               | A token that resolves to nothing, outside a DynamoDB statement                                                                                                                                                                    | Construct path of a sibling resource   |
| `role-name-not-mapped`                         | The ARN of a role with no name (`arn:<partition>:iam::<account>:role`), which an unmapped role evaluates to. It is never in `resources`; take the role from the `passedRoles` entry with the same `passedBy` and `statementIndex` | The ARN                                |
| `passed-role-unidentified`                     | An `iam:PassRole` target that cannot be named                                                                                                                                                                                     | The ARN                                |
| `generated-arn-suffix`                         | A resource whose ARN has a random suffix CloudFormation adds (a Secrets Manager secret)                                                                                                                                           | Construct path of the resource         |
| `condition-value`                              | A Condition value that could not be evaluated                                                                                                                                                                                     | `<operator>/<key>`                     |
| `rendered-reference`                           | A resource of a role AWS CDK created during synthesis, as the report renders it                                                                                                                                                   | The report text                        |
| `unsupported-statement-element`                | `NotAction`, `NotResource`, `Principal` or `NotPrincipal` in an identity statement                                                                                                                                                | The element name                       |

Kinds can be added in a version 1 file. A tool treats a kind it does not know as unresolved.

If one role passes two roles that are both unmapped, their ARNs are identical in discovery mode and the two `passedRoles` entries share one statement; the bundle cannot tell the statements apart until the roles are mapped.

## The report and `[object Object]`

Without a VPC, the report of VAMS 2.7.0 and earlier printed `[object Object]` as the first resource of the `cloudformation:DescribeStacks` statement of the asset bucket registration function, and with a VPC it printed a reference to the function's nested stack. VAMS 2.8.0 prints a token for the pseudo parameter `AWS::StackId` there (`${Token[AWS.StackId.n]}`). That is how the report prints a pseudo parameter that is not a construct reference. The synthesized template is the same as before, so it is only what the report shows; the bundle lists it as `pseudo-parameter`. `vams-iam-roles plan` resolves it to the stack that holds the role, which it reads from the template that holds the role's resources and from the nested stack nodes of `tree.json`: `arn:<partition>:cloudformation:<region>:<account>:stack/<stack name>-*/*` for a nested stack (the scope the earlier forms gave this statement) and `arn:<partition>:cloudformation:<region>:<account>:stack/<stack name>/*` for the top-level stack. When the two disagree or neither says, when the tree is split into subtree files, when the statement's actions are not all CloudFormation reads named in full (such as `cloudformation:DescribeStacks`) or it also has `NotAction`, and for any other pseudo parameter token or this one in another position, `plan` stops with exit 3. A report of VAMS 2.7.0 or earlier with `[object Object]` there is scoped to the deployment's nested stacks under the same action rule; on any other statement it is exit 3.

`infra/test/security/iamRoleBundleSynth.test.ts` runs `vams-iam-roles plan` on the discovery and the mapped synth of each configuration it builds and fails on a non-zero exit, so an infra change that adds a statement the tool cannot plan fails its own pull request. The configuration with every pipeline on lists the roles whose statements hold a reference the tool has no rule for yet (Amazon EFS file systems and access points, Amazon Bedrock AgentCore runtimes, one Amazon ECS task token). The test fails when the tool names any other role, and it runs the tool again on both syntheses with those roles' statements removed, so their trust policies and every other role are still checked.

## For VAMS developers

`lib/helper/iamRoleBundle.ts` builds the bundle. A construct that passes a VAMS role to another service with an `iam:PassRole` statement calls `recordPassedRole(grantee.role, passedRole)` beside the statement so discovery mode can name the role. See [CDK Infrastructure Development](cdk.md) and `infra/CLAUDE.md`.
