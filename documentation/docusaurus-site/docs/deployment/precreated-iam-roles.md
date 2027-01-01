# Deploy with pre-created IAM roles

This page is the procedure for an organization whose IAM team must create every IAM role before VAMS is deployed, and whose deployment process may not create roles. It covers finding out which roles VAMS needs, creating and mapping them, the roles the report does not list, the CDK bootstrap roles, and how to keep the roles current when VAMS is updated.

Figures marked "in the proof" come from one full test run on a deployed test environment: roles built from the report, a fresh deployment, an update to a newer VAMS version and the role changes it needed.

The [IAM roles tool](precreated-iam-roles-tool.md) (`vams-iam-roles`) automates the report translation, the role creation, the update comparison and the narrowing after the first deploy that this page describes by hand. Its page names the step each command performs.

The fields of `app.iamRoleConfig` and `infra/config/policy/iamRoleConfig.json` are defined in [Advanced IAM role customization](configuration-reference.md#advanced-iam-role-customization-appiamroleconfig). This page does not repeat them.

:::info[Use this only when role creation is restricted]
When both settings are off, VAMS creates all roles itself and keeps each role's permissions in step with the resources it protects. That is the recommended default. If VAMS may create roles within guardrails, set a role name prefix and a permissions boundary under `environments.aws` in `cdk.json` instead of pre-creating roles.
:::

## What VAMS offers

Two independent settings under `app.iamRoleConfig` in `config.json`, both `false` by default:

| Setting                   | Covers                                                                                                                                                                                        | Section in `iamRoleConfig.json` |
| ------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------- |
| `useCustomBootstrapRoles` | The AWS CDK bootstrap roles used to deploy: deploy, AWS CloudFormation execution, lookup, file publishing and image publishing.                                                               | `bootstrap`                     |
| `useCustomVamsStackRoles` | The roles VAMS creates inside its stacks (Lambda execution roles, AWS Step Functions roles, AWS Batch roles, custom resource roles), in the WAF stack, the core stack and every nested stack. | `vamsStacks`                    |

`useCustomVamsStackRoles` makes VAMS call `iam.Role.customizeRoles` on the CDK app (`infra/lib/helper/iamRoleCustomization.ts`, `applyVamsStackRoleCustomization`, called from `infra/bin/infra.ts`). The AWS CDK then writes the IAM policy report and either keeps the roles in the templates (discovery) or replaces each one with the role name you mapped.

## Plan for rounds when the configuration is not final

The set of roles depends on the configuration. Each enabled feature, pipeline and add-on, and several options (Amazon CloudFront or an Application Load Balancer, the KMS key setting, the search type, the Global VPC), adds roles, and a role's statements follow the resources it works with. There is no fixed list. The report is generated from the configuration it is run with, so run it again whenever the configuration changes.

When the final configuration is still open, work in rounds:

1. **Settle the bootstrap roles first** ([Bootstrap roles](#bootstrap-roles)). They do not depend on which VAMS features are on, apart from the extra actions the configuration reference lists for a scoped CloudFormation execution role.
2. **Run discovery on the current candidate configuration** and give the report to the IAM team to size their work: the number of roles, the naming scheme, the trust policies and the permissions boundary.
3. **Run discovery on a superset configuration** with every feature the organization might turn on in the coming year. Pre-create the union of the roles if the security team accepts it. An unused role has no charge, but its permissions are wider than the deployed features need until the feature is turned on, so decide this per feature. Anyone in the account who holds `iam:PassRole` on an unused role can still hand it to the service its trust names, so keep `iam:PassRole` scoped to the roles each principal needs. The alternative is to pre-create the roles of the enabled features only and follow [Updating with pre-created roles](#updating-with-pre-created-roles) each time a feature is turned on.
4. **Run the final round** on the configuration that will be deployed: regenerate the report, map every role and deploy.
5. **Learn a feature's roles by difference.** Generate the report for two configurations that differ in one feature and compare them (the JSON files compare well). The entries only in the second report are that feature's roles. Keep that list in the runbook, so that turning a feature on later is a known set of roles.

Keep each report next to the configuration it came from. The construct paths start with the stack name, which is built from `name`, `app.baseStackName` and the Region, so changing any of the three changes every key.

## Find out which roles VAMS needs

1. In `infra/config/config.json`, set `app.iamRoleConfig.useCustomVamsStackRoles` to `true`. Set the rest of the configuration (account, Region, `baseStackName`, features) as it will be deployed.
2. In `infra/config/policy/iamRoleConfig.json`, set `vamsStacks.generateReportOnly` to `true` and leave `vamsStacks.precreatedRoles` as `{}`.
3. From the `infra/` directory, run `npx cdk synth`. The synthesis needs the web build in `web/dist`, so build the web app first.
4. Read `infra/cdk.out/iam-policy-report.txt` (for people) and `infra/cdk.out/iam-policy-report.json` (for tooling). VAMS 2.8.0 and later also write `infra/cdk.out/vams-iam-role-bundle.json`, which resolves the tokens and names the passed roles; see the [IAM role bundle schema](../developer/iam-role-bundle-schema.md). The [IAM roles tool](precreated-iam-roles-tool.md) reads the `cdk.out` folder and its `inspect` command checks it.

:::danger[Never deploy the discovery synth]
With `generateReportOnly` set to `true`, a role that other resources reference by name resolves to `arn:<partition>:iam::<account>:role` with no role name, so the templates point at roles that do not exist. Deploy only after the roles are mapped and `generateReportOnly` is `false`.
:::

### Reading the report

Each entry has the role's construct path (`roleConstructPath`), its trust policy (`assumeRolePolicy`), its managed policies and its inline policy statements. The text report shows an unmapped role as `<missing role> (<construct path>)`. Four things stop the IAM team from using the statements as they are:

-   **Some entries are not roles to create.** An entry whose name is not `missing role` is an existing service-linked role, such as the Amazon DynamoDB auto scaling role (65 of 223 entries in the proof). It needs nothing.
-   **Resources are construct references, not ARNs.** A statement's `Resource` reads like `(<construct path>.Arn)`. Almost every table, bucket and function it points to has no name until the first deploy, so the IAM team cannot paste the value.
-   **The report holds unresolved CDK tokens.** Values such as `${Token[TOKEN.1804]}` (526 in 85 roles in the proof) stand for something CloudFormation resolves at deploy time. IAM rejects a policy that contains one, and the token numbers change on every synthesis, so a token cannot be looked up by number. In the proof, the first three kinds below appeared; a current synthesis also prints the fourth:
    -   An index ARN on a table without an index (514 of 526). CloudFormation drops these, so drop the entry.
    -   The Amazon SNS asset topic wildcard (11). Resolve it to `arn:<partition>:sns:<region>:<account>:AssetTopic*`.
    -   A child state machine name inside an AWS Step Functions execution ARN (1). Resolve it to the machine's name from the template.
    -   The ID of the stack that holds the asset bucket registration function, `${Token[AWS.StackId.<n>]}` in its `cloudformation:DescribeStacks` statement. That function is in a nested stack, so resolve it to `arn:<partition>:cloudformation:<region>:<account>:stack/<core stack name>-*/*`.
-   **Passed roles have no name in the discovery report.** In discovery mode every role shows as `missing role`, even a mapped one, and an `iam:PassRole` statement for a role VAMS creates names no role.

The tool's `plan` command does this translation. Otherwise, translate the report into policies in a step of your own that resolves the tokens (drop, substitute or use a pattern) and writes the resource scopes described under [Scope each role](#scope-each-role). Build the final policies from the report of a **mapped synthesis** (all roles created and mapped, `generateReportOnly` set to `false`), not from the discovery report. The mapped synthesis writes the same report again, names every mapped role and resolves the passed roles to their mapped names. It still holds the CDK tokens.

## Bootstrap roles

Skip this section when the accounts are bootstrapped with the default CDK roles. Otherwise pick one of three options.

-   **Scope the default roles (no VAMS setting).** Bootstrap with `npx cdk bootstrap --cloudformation-execution-policies <managed policy ARNs>` and `--custom-permissions-boundary <name>`. The scoped CloudFormation execution role needs the additional actions that the [configuration reference](configuration-reference.md#bootstrap-role-customization-bootstrap) lists for VAMS, plus what each resource type VAMS deploys needs.
-   **Pre-create the five roles.** Export the default template with `npx cdk bootstrap --show-template > bootstrap-template.yaml` from `infra/` and give the IAM team its role policies. Then set `useCustomBootstrapRoles` to `true` and fill the `bootstrap` section of `iamRoleConfig.json` as the configuration reference describes. A field left empty keeps the CDK default.
-   **Deploy under the operator's own credentials.** Set `bootstrap.useCliCredentialsSynthesizer` to `true`. No bootstrap roles are used. This does not support cross-account deployments or CDK Pipelines.

When a newer CDK or VAMS version asks for a newer bootstrap version, export the template again and update the roles before deploying.

## Create, map and deploy the application roles

### Rules for the IAM team

1. **Never accept or create a widened trust policy, even for a short time.** A trust names only exact principals of your own account: each principal is one service principal, one role by its full ARN, or one of the two federated forms described under [Trusts that name a resource the deploy creates](#trusts-that-name-a-resource-the-deploy-creates). No `*` principal, no wildcard or pattern in a principal or a federated provider ARN, no `*` or `:*` audience, no `StringLike` or other pattern operator on an `aud` or `sub` condition key, no account other than your own, and not your account's root. Every other trust in the report names one service principal or one role by its exact ARN; create it as the report gives it, apart from the EKS cluster's creation role, which needs one more role (see the same section). A trust that names a role can only be created once that role exists, so create the named role first.
2. **Create no inline policy for a role without statements.** IAM rejects an empty `Statement` list. A few roles have only a trust policy and managed policies (5 of 158 in the proof, including the Cognito unauthenticated role and the API Gateway logging role).
3. **Use the root path `/`** (IAM role paths are not supported), your naming scheme, your tags and your permissions boundary. A pre-created role is not an `AWS::IAM::Role` in the VAMS templates, so the boundary in `environments.aws.PermissionBoundaryArn` is not applied to it. Set the boundary when you create the role. With `app.assetBuckets.runtimeRegistration.enabled`, also give each role the tags the synthesis lists for it in `cdk.out/vams-iam-role-bundle.json` (`roles[].tags`, described in the [IAM role bundle schema](../developer/iam-role-bundle-schema.md)): `vams:stackname`, `vams:assetBucketsRead` and, for a role that writes asset locations, `vams:assetBucketsWrite`. The IAM policy report does not list them. The bucket policy of a bucket registered at run time admits the deployment's roles by these tags, so a role without them cannot reach such a bucket ([Access for buckets registered at run time](external-s3-setup.md#access-for-buckets-registered-at-run-time)). The tool's `plan` and `apply` set them. Do not use a `vams:` key in your own tags; the tool refuses one in `--tag`.
4. **Validate every policy and trust document before creating the roles** with IAM Access Analyzer (`aws accessanalyzer validate-policy`: policy type `IDENTITY_POLICY` for permissions, and policy type `RESOURCE_POLICY` with `--validate-policy-resource-type AWS::IAM::AssumeRolePolicyDocument` for trust documents; see the [AWS CLI reference](https://docs.aws.amazon.com/cli/latest/reference/accessanalyzer/validate-policy.html)). In the proof it found every malformed policy except a pattern under an exact-match condition operator, so also read the condition operators. A condition value that is a pattern needs `StringLike` or `ArnLike`, not `StringEquals` or `ArnEquals`.
5. **Respect the inline policy size limit of 10,240 characters per role.** The largest policy in the proof was 5,100 characters with name patterns. Exact ARNs for every resource would have pushed six roles to between 12,880 and 17,652 characters. Keep name patterns where the name carries the stack name, and use exact names where it does not.

### Trusts that name a resource the deploy creates

Two kinds of role have a trust that names a resource the first deploy creates. Create each with a restricted placeholder, deploy, then narrow it to the exact trust with `iam:UpdateAssumeRolePolicy`: validate the new trust document as rule 4 describes, then apply it with `aws iam update-assume-role-policy --role-name <role name> --policy-document file://<trust document>.json`. The narrowing is an IAM-only change: CloudFormation does not read the trust policy of a mapped role, so the deploy does not need the real value. Never get past the ordering with a wider trust.

**The Cognito identity pool role.** Its trust names the stack's identity pool, which the first deploy creates. Create the role with the report's whole trust policy: the federated principal, `sts:AssumeRoleWithWebIdentity`, the `StringEquals` condition on the `aud` key and the `ForAnyValue:StringLike` condition on the `amr` key (`unauthenticated`). Replace only the pool id in the `aud` condition, with a placeholder that no pool can have, such as `us-east-1:00000000-0000-0000-0000-000000000000` (your Region, a zero UUID). After the deploy, set the real pool id in the same place and keep the rest of the trust as it is. Do not drop the `amr` condition, which keeps other identities of the same pool from assuming the role. A wildcard audience, even for a few minutes, lets any identity pool in any account assume the role.

**The Amazon EKS service-account roles** (with `app.pipelines.useRapidPipeline.useEks.enabled`). The pods of the RapidPipeline cluster get AWS credentials through IAM roles for service accounts. Two roles use it:

| Role (construct path ends with)          | Service account                                                                                                                              |
| ---------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------- |
| `EksCluster/PipelineServiceAccount/Role` | `rapid-pipeline-sa` in namespace `default`                                                                                                   |
| `CloudWatchServiceAccount/Role`          | `cloudwatch-agent` in namespace `amazon-cloudwatch`, only with `app.pipelines.useRapidPipeline.useEks.observability.enableContainerInsights` |

Their trust names the cluster's IAM OIDC identity provider, and their `aud` and `sub` condition keys start with the cluster's issuer. The deploy creates the cluster, its issuer and the provider, so none of them exists before the first deploy.

1. **Before the first deploy**, create a dedicated placeholder role in your own account. It exists only to hold this place: it has no permissions policies, no instance profile, and nothing uses it (for example, a role whose own trust names one service principal and that no resource of that service is set up to use). Then create each service-account role with its permissions from the report and a placeholder trust whose only principal is that placeholder role, named by its exact ARN, with `sts:AssumeRole`. One placeholder role can serve both service-account roles. Do not use a role that is in use, such as the role that runs the deployment: in one account, the trust alone lets the role it names assume the service-account role, so that role and everyone who can assume it would have the pipeline's access to the asset buckets until step 3. Name no federated principal yet. The pods get no credentials from this trust, so RapidPipeline jobs and the CloudWatch agent fail until step 3.
2. **The deploy creates the provider** through a custom resource whose role is in the report with `iam:CreateOpenIDConnectProvider`, `iam:DeleteOpenIDConnectProvider`, `iam:UpdateOpenIDConnectProviderThumbprint`, `iam:AddClientIDToOpenIDConnectProvider` and `iam:RemoveClientIDFromOpenIDConnectProvider`. These are IAM writes that the deployment makes. If your organization does not allow them, do not use `useEks` with pre-created roles.
3. **After the deploy**, read the issuer with `aws eks describe-cluster --name rapid-pipeline-eks-<name>-<baseStackName>-<region> --query cluster.identity.oidc.issuer --output text`. The value is `https://<issuer>` (in the commercial partition, `<issuer>` is `oidc.eks.<region>.amazonaws.com/id/<id>`), and `aws iam list-open-id-connect-providers` lists `arn:<partition>:iam::<account-id>:oidc-provider/<issuer>`. Replace each role's whole trust with this one, with the `sub` value of that role's service account:

    ```json
    {
        "Version": "2012-10-17",
        "Statement": [
            {
                "Effect": "Allow",
                "Principal": {
                    "Federated": "arn:<partition>:iam::<account-id>:oidc-provider/<issuer>"
                },
                "Action": "sts:AssumeRoleWithWebIdentity",
                "Condition": {
                    "StringEquals": {
                        "<issuer>:aud": "sts.amazonaws.com",
                        "<issuer>:sub": "system:serviceaccount:default:rapid-pipeline-sa"
                    }
                }
            }
        ]
    }
    ```

    For the CloudWatch agent role, the `sub` value is `system:serviceaccount:amazon-cloudwatch:cloudwatch-agent`. Use `StringEquals` with exactly one value for each key, and this cluster's provider only. Run RapidPipeline only after this step.

4. **If the cluster is created again** (for example after `useEks` is turned off and on, or an update that replaces the cluster), it has a new issuer. Repeat step 3.

The cluster's other roles trust a service principal (`eks.amazonaws.com`, `ec2.amazonaws.com`, `lambda.amazonaws.com` or `states.amazonaws.com`), except its creation role (`EksCluster/Resource/CreationRole`), which trusts the cluster's handler roles by their exact ARNs. The report gives that trust incomplete. The mapped report lists two of the roles (the discovery report shows them without names), the `OnEventHandler` and `IsCompleteHandler` service roles of the cluster resource provider, but the AWS CDK adds the third, the kubectl handler role (`EksCluster/KubectlHandlerRole`), after the report has recorded the trust. Add the kubectl handler role to the creation role's trust by its exact ARN: it assumes the creation role to apply every Kubernetes manifest of the cluster. Create the three handler roles before the creation role. The kubectl handler role's managed policies in the report also hold an unresolved token, which stands for `AmazonElasticContainerRegistryPublicReadOnly` in the commercial partition and for no policy in the other partitions.

The report grants the creation role `iam:CreateServiceLinkedRole` on every resource with no condition, because a pre-created role is not rewritten by the deployment. Scope it in your own role policy: allow `iam:CreateServiceLinkedRole` only with `iam:AWSServiceName` equal to `eks.amazonaws.com` or `eks-nodegroup.amazonaws.com` (the same names in every partition), as a generated deployment does.

### Scope each role

Whether the IAM team can scope a statement before the first deploy depends on how the resource gets its name:

| Resource type                                                                                   | Name before the first deploy                                                                  | Scope                                                                                                                             |
| ----------------------------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------- |
| Tables, topics                                                                                  | Generated: `<stack name>-<logical id>-<random>`, the whole stack name.                        | `<stack name>-*`.                                                                                                                 |
| Functions, buckets                                                                              | Generated, with the stack name part cut to 25 characters (see below).                         | The first 25 characters of the stack name, then `*` (lower case for buckets).                                                     |
| Queues                                                                                          | Generated, with the stack name part cut to 33 characters (see below).                         | The first 33 characters of the stack name, then `*`.                                                                              |
| The event bus                                                                                   | Set by the template: `vams-<base>-<Region>-orchestration`.                                    | The literal name.                                                                                                                 |
| State machines                                                                                  | `<LogicalId>-<random>`, without the stack name.                                               | Use `<LogicalId>-*` or the deployed name.                                                                                         |
| The CodeBuild project, Batch queues, secrets, explicitly named log groups, subnets, Cognito ids | Not derived from the stack name (4 of 6 state machines and 21 of 23 log groups in the proof). | Use the literal name where the template sets one. Otherwise use a pattern and narrow to the physical name after the first deploy. |

**A generated name is not simply `<stack name>-*`.** CloudFormation builds a generated name from the stack name, the logical id and 12 random characters, and cuts it to the length limit of the type. Resources in a nested stack carry the name of the nested stack, which starts with the root stack name and a dash. When the name is too long, CloudFormation shortens the stack name part first. The live proof found this when a fresh deploy failed with `AccessDenied` on `lambda:GetFunction`, because the role was scoped to `function:vams-core-example-us-east-1-*` and the real function was named `vams-core-example-us-east--PopulateS3AssetBucketsTa-sq5S6my4FoCa` (the stack name cut to 25 characters, then a dash, the logical id cut, then a random suffix). The rule per type, checked against the physical names of a deployed stack tree (125 functions, 27 queues, 6 buckets, 67 tables, 6 topics, 4 state machines):

| Type            | Generated name                                                | Scope the plan writes                                                                     | Names checked |
| --------------- | ------------------------------------------------------------- | ----------------------------------------------------------------------------------------- | ------------- |
| Lambda function | stack part cut to 25 characters, logical id, random (63 long) | first 25 characters of the stack name + `*`, or `<stack name>-*` when it is 25 or shorter | 125           |
| SQS queue       | stack part cut to 33 characters (80 long)                     | first 33 characters of the stack name + `*`, or `<stack name>-*` when it is shorter       | 22            |
| S3 bucket       | like functions, lower case (63 long)                          | as functions, in lower case                                                               | 6             |
| DynamoDB table  | the whole stack part (limit 255)                              | `<stack name>-*`                                                                          | 67            |
| SNS topic       | the whole stack part (limit 256)                              | `<stack name>-*`                                                                          | 6             |
| State machine   | `<logical id>-<random>`, no stack part                        | `<logical id>-*`                                                                          | 2             |

For a stack named `vams-core-example-us-east-1`, the function and bucket scope is `vams-core-example-us-east*` and the queue scope is `vams-core-example-us-east-1-*`. The tool (`vams-iam-roles plan`) writes these scopes. Two deployments whose stack names share the first 25 characters (about 15 characters of `baseStackName`) in one account and Region can match each other's functions and buckets, so give such deployments base names that differ early. A `<stack name>-*` scope also matches the resources and nested stacks of a deployment in the same account and Region whose stack name starts with this stack name and a dash: `vams-core-prod-us-east-1-*` also matches the stacks and tables of the base name `prod-us-east-1-x` in `us-east-1`. Do not give one deployment a base name that starts with another's base name, Region and a dash. Every type that a deploy needs while the stack is created (functions, buckets, queues, tables, topics) is scoped correctly before the first deploy; afterwards `finalize` narrows to exact ARNs only the patterns that carry the logical id of their resource, so `<stack name>-*` scopes stay. A KMS key, Cognito user pool, OpenSearch domain or collection, Amazon ECR repository, Bedrock guardrail, CloudFront distribution or WAF web ACL does not exist before the first deploy, so its statements hold a scope for every resource of that type until `finalize` replaces it; the tool refuses to apply such a statement on a sensitive action until a person accepts it (see the [tool page](precreated-iam-roles-tool.md)). A state machine logical id longer than 67 characters is cut by CloudFormation in a way the corpus does not show, so the tool keeps the first 33 characters of it.

A name that sits inside an ARN, such as the CodeBuild log group `/aws/codebuild/<project name>` and its report group, needs the project name, not a whole ARN. The report puts the name there.

Write each pattern as a full ARN with a fixed partition, Region and account (`arn:aws:<service>:<region>:<account-id>:<resource type>/<stack name prefix>*`, using your partition). The synthesized templates do not hold the generated names, because CloudFormation generates them at deploy time. The prefix known before the first deploy is the stack name: a generated name starts with the name of the stack that holds the resource, and the name of every nested stack starts with the core stack name, `<name>-core-<baseStackName>-<region>` (in lower case for buckets). A resource of another VAMS stack, such as a WAF stack, starts with that stack's name. Where a resource type limits the length of a name, CloudFormation can shorten the stack name inside it, so check each pattern against the deployed names after the first deploy. The orchestration event bus has the literal name `<name>-<baseStackName>-<region>-orchestration`, without `-core-`. A leading wildcard such as `*<baseStackName>*` also matches unrelated resources in the account, and a short or common base name makes that worse, so do not use one and do not use a short or common `baseStackName` with patterns. Review every statement that has `Resource: *` and keep it only for actions that do not support resource-level scoping.

A scope that is too narrow shows only at run time. In the proof the failures were `states:StartExecution` on a pipeline state machine (the pipeline execution failed at start) and `logs:CreateLogStream` on the CodeBuild log group (the image build failed while queued). Run every pipeline you use end to end and read the logs for `AccessDenied`.

### Steps

1. **The IAM team creates each role in the report** following the rules above (the tool's `validate` and `apply` commands do this from a plan), and the roles the report does not list ([next section](#what-the-report-does-not-list)).
2. **Map every role.** In `vamsStacks.precreatedRoles`, add one `"<construct path>": "<role name>"` entry per role. Copy the paths from your own report. The value is a role name, not an ARN. Set `generateReportOnly` to `false`.
3. Run `npx cdk synth`. Synthesis fails and names each role that has no entry, so a missing mapping cannot reach a deployment. A successful synthesis has no `AWS::IAM::Role` resource; check with `grep -l '"AWS::IAM::Role"' cdk.out/*.template.json` from `infra/`, which should list no file. One `AWS::IAM::InstanceProfile` remains for each GPU Batch pipeline, and an add-on can add one of its own (see the next section).
4. Run the mapped synthesis report through the translation step and update the roles with the final scopes and validated policies.
5. Run `npx cdk deploy --all -c configFile=<your configuration file>` as in [Deploy the solution](deploy-the-solution.md#step-8-deploy).
6. **After the first deploy, narrow what could not be exact before it.** Replace the placeholder trusts as [Trusts that name a resource the deploy creates](#trusts-that-name-a-resource-the-deploy-creates) describes: the real Cognito identity pool id, and with `useEks` the exact trust of each EKS service-account role. Replace subnet patterns, state machine, CodeBuild and log group patterns with the deployed physical names, read from the stack's resources, and check the stack name prefixes against the deployed names.
7. **Prove the scopes.** Sign in, create a database and an asset, upload a file, and let every enabled pipeline run to completion. Call a list endpoint with a page size of 1 and follow the second page (for example `vamscli pipeline list --page-size 1`). Search the log groups for `AccessDenied`.

## What the report does not list

The report lists the statements CDK attaches to roles. These items are outside it, so the IAM team adds them separately:

| Item                                    | What to do                                                                                                                                                                                                                                                                                                                                                                                                                                                                                        |
| --------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Instance profiles                       | The GPU Batch pipelines (including 3D Basic Conversion native CAD in its default GPU mode), and an add-on that builds machine images, create an EC2 instance profile for the mapped instance role. The deploy principal needs `iam:CreateInstanceProfile`, `iam:AddRoleToInstanceProfile` and `iam:PassRole` on that role, and the delete actions on teardown. The proof ran with the default CloudFormation execution role (administrator access), so a restricted deploy principal is untested. |
| Amazon OpenSearch Service (Provisioned) | The domain's access policy custom resource attaches a policy to the stack's `VamsAwsCustomResourceRole` at deploy time. The deploy principal needs `iam:PutRolePolicy` and `iam:DeleteRolePolicy` on that one role, or use serverless search. Not part of the proof.                                                                                                                                                                                                                              |
| Resource-based permissions              | A statement such as `lambda:InvokeFunction` on the large object copy function is a resource policy and is not in any role policy. A permissions boundary on the roles must not block it.                                                                                                                                                                                                                                                                                                          |

The report does include the `ssm:GetParameters` statement on `.../resourceNamesChunks/*` that every VAMS Lambda role needs, beside the statement on `.../resourceNames/*`. The [configuration reference](configuration-reference.md#vams-stack-role-customization-vamsstacks) describes the custom resource role and the instance profiles in more detail.

## Updating with pre-created roles

An update can change IAM in three ways. Synthesis detects only the first.

| Change in the new version                                  | Detected by synthesis?                                                       | What to do                                                                    |
| ---------------------------------------------------------- | ---------------------------------------------------------------------------- | ----------------------------------------------------------------------------- |
| A new role (a new construct path)                          | Yes. Synthesis fails until the role is mapped.                               | Create the role, then add the mapping.                                        |
| New or changed statements on a role that is already mapped | **No.** The role exists, so synthesis succeeds and a call fails at run time. | Compare the reports and update the role before the deployment.                |
| A role the new version no longer needs                     | No.                                                                          | Remove the mapping after a successful deployment, then delete the role later. |

The CloudFormation change set does not show any of these, because the roles are outside the stacks.

In the proof, an upgrade to a newer VAMS version changed 22 roles and added none. The deployment reached `UPDATE_COMPLETE` with the old role statements. Every list call that takes a paging token (the pipeline, workflow, database and execution lists) then failed with HTTP 500 for a page size of 1, because the functions could not read the new paging token key. A list that fits on one page kept working, so a quick smoke test misses it, and the logs said only `ClientError`, not the error code, so a scan for `AccessDenied` finds nothing. The calls worked after the new statements were added.

1. **Before the update**, build the mapped synthesis report of the version that is deployed now, with the deployed configuration and mapping, and keep it as the baseline.
2. **Check out the new version** and read its entries in [Update the solution](update-the-solution.md), which name new roles and role changes where a version has them.
3. **Run the mapped synthesis again** on the new code with the same configuration and mapping. If it fails, a new role needs a mapping: create it and add it first. Do not compare discovery reports, because they list every role as unmapped.
4. **Compare the two mapped reports.** Normalise the CDK token numbers first (replace each `${Token[TOKEN.<n>]}` with a fixed marker), or every token line differs. The result is three lists: new roles, new or changed statements and managed policies on existing roles, and removed roles. Roles that read a CDK asset object (the CodeBuild source of an image build, bucket deployments) name the object key in a statement, and that key changes whenever the source changes, so expect those roles to change on every update.
5. **The IAM team applies the additions first** (the tool's `diff` and `apply` commands): create the new roles, then add the new statements to the existing roles. Keep the old statements for now.
6. **Add the new mappings**, run `npx cdk synth` (it must succeed) and deploy.
7. **After the deployment succeeds**, run the end-to-end checks from step 7 of the deployment procedure, then remove the statements and roles that the new report no longer lists. Keeping them until then is meant to let a rollback to the previous version keep working; this was not tested.

## Time and IAM headroom

In one full proof the whole cycle took about 3.5 hours: discovery, role creation, a fresh deployment, smoke tests, an update to a newer version with 22 changed roles, and the removals. About 1.5 hours of that was the procedure itself, and the rest was account blockers and plan corrections. For a first round without blockers, plan about 30 minutes for discovery and the translation step, minutes for role creation, about 25 minutes for the deployment and about 30 minutes for the smoke tests. An update round takes about one hour plus the role changes.

The configuration of the proof (CloudFront, Cognito, Amazon OpenSearch Serverless, Global VPC, two pipelines) needed:

| Item                               | Count                                 |
| ---------------------------------- | ------------------------------------- |
| Roles                              | 158                                   |
| Inline policies                    | 153 (one per role, 5 roles have none) |
| Managed policy attachments         | 282 (AWS managed policies only)       |
| Instance profiles (CloudFormation) | 1                                     |
| Characters in all trust documents  | 21,878                                |

Check the account's Roles quota (in Service Quotas) against the count of roles already in the account before you start, and the DynamoDB table quota, because a failed deployment can leave tables behind that count against it.

## What is checked and what is not

VAMS tests the pre-created roles workflow by synthesis (`infra/test/security/precreatedVamsStackRolesSynth.test.ts` and `infra/test/security/precreatedRolesNoIamWrites.test.ts`):

-   For the commercial, AWS GovCloud (US) and AWS European Sovereign Cloud templates, and for the commercial template with every pipeline on except RapidPipeline (its Amazon ECS and Amazon EKS variants stay off), a discovery synthesis writes the report, every listed role is unmapped and still in the templates.
-   A second synthesis that maps exactly the roles of the report succeeds, and the templates then hold no `AWS::IAM::Role`.
-   No policy VAMS owns is attached to a pre-created role at deploy time; the one exception is the Amazon OpenSearch Service domain access policy of a provisioned domain, which the table above covers.
-   The tests use made-up role names. They do not create roles, deploy a stack, check that a role's permissions are enough for what runs, or run an update. They also do not exercise the failure on an unmapped role; that failure comes from the AWS CDK.

The full cycle was also run once on a test deployment: roles built from the report, a fresh deployment with no `AWS::IAM::Role` in any template, sign-in with the command line tool and the web application, two pipelines run to the end, a GPU image build, and an update to a newer version with the role changes applied before the deployment and the removals after it. The run found each gap this page describes (unresolved tokens, a widened trust, resource scopes that did not match, and the run-time failure after an update).

### What this procedure has not been proven for

Treat these as untested and run your own proof before relying on the procedure for them:

-   AWS GovCloud (US) and AWS European Sovereign Cloud (partition names in the statements, and the roles of those templates beyond the synthesis tests).
-   A customer managed KMS key (`useKmsCmkEncryption`): the key policy and the KMS statements on every role.
-   An Application Load Balancer instead of Amazon CloudFront, a custom domain, and an external identity provider instead of Amazon Cognito.
-   Amazon OpenSearch Service (Provisioned) and vector search.
-   Pre-created or scoped CDK bootstrap roles, a scoped CloudFormation execution role, and a restricted deploy principal for the instance profile actions.
-   A permissions boundary on the pre-created roles.
-   RapidPipeline on Amazon EKS (`useEks`): the placeholder and narrowing steps of the service-account roles, and the deploy-time creation of the cluster's OIDC identity provider by a pre-created role.
-   An external VPC, `useForAllLambdas` set to `true`, the add-ons, and every pipeline except the 3D preview thumbnail and system GenAI metadata pipelines, which ran to the end, and the splat toolbox pipeline, of which only the image build ran (no GPU job).
-   Rolling back to the previous VAMS version after an update (the reason to keep old statements until the deployment succeeds, step 7 above, is untested).
-   Behaviour in other partitions: Access Analyzer validation, quota defaults and policy statements need validating in AWS GovCloud (US) and AWS European Sovereign Cloud.
-   Teardown (`cdk destroy`) and deleting the roles afterwards.
-   A VAMS version that adds a new role. The proof update changed existing roles only; detection of a new role was checked with a removed mapping.

## Risks

-   A configuration change after the roles exist can add roles. Repeat discovery, role creation and mapping for the change.
-   A pre-created role holds the statements of the report at the time it was created. Treat the report as the source of truth and keep it under version control beside the IAM team's role definitions.
-   Role names, and the construct paths in the report, depend on the stack name. Generate a report for each deployment (each account, Region and `baseStackName`).
-   A missing statement shows at run time, and some VAMS errors log only `ClientError`. Always finish a deployment or an update with the end-to-end checks.
-   Test the procedure once in a non-production account, including an update to the next version, before the production deployment.

## Related resources

-   [Advanced IAM role customization](configuration-reference.md#advanced-iam-role-customization-appiamroleconfig)
-   [Deploy the solution](deploy-the-solution.md)
-   [IAM roles tool (`vams-iam-roles`)](precreated-iam-roles-tool.md)
-   [Update the solution](update-the-solution.md)
-   [Prerequisites](prerequisites.md)
