# Deploy with pre-created IAM roles

This page is the procedure for an organization whose IAM team must create every IAM role before VAMS is deployed, and whose deployment process may not create roles. It covers finding out which roles VAMS needs, creating and mapping them, the roles the report does not list, the CDK bootstrap roles, and how to keep the roles current when VAMS is updated.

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
3. **Run discovery on a superset configuration** with every feature the organization might turn on in the coming year. Pre-create the union of the roles if the security team accepts it. An unused role has no charge, but its permissions are wider than the deployed features need until the feature is turned on, so decide this per feature. The alternative is to pre-create the roles of the enabled features only and follow [Updating with pre-created roles](#updating-with-pre-created-roles) each time a feature is turned on.
4. **Run the final round** on the configuration that will be deployed: regenerate the report, map every role and deploy.
5. **Learn a feature's roles by difference.** Generate the report for two configurations that differ in one feature and compare them (the JSON files compare well). The entries only in the second report are that feature's roles. Keep that list in the runbook, so that turning a feature on later is a known set of roles.

Keep each report next to the configuration it came from. The construct paths start with the stack name, which is built from `name`, `app.baseStackName` and the Region, so changing any of the three changes every key.

## Find out which roles VAMS needs

1. In `infra/config/config.json`, set `app.iamRoleConfig.useCustomVamsStackRoles` to `true`. Set the rest of the configuration (account, Region, `baseStackName`, features) as it will be deployed.
2. In `infra/config/policy/iamRoleConfig.json`, set `vamsStacks.generateReportOnly` to `true` and leave `vamsStacks.precreatedRoles` as `{}`.
3. From the `infra/` directory, run `npx cdk synth`.
4. Read `infra/cdk.out/iam-policy-report.txt` (for people) and `infra/cdk.out/iam-policy-report.json` (for tooling). Each entry has the role's construct path (`roleConstructPath`), its trust policy (`assumeRolePolicy`), its managed policies and its inline policy statements. The text report shows an unmapped role as `<missing role> (<construct path>)`.

:::danger[Never deploy the discovery synth]
With `generateReportOnly` set to `true`, a role that other resources reference by name resolves to `arn:<partition>:iam::<account>:role` with no role name, so the templates point at roles that do not exist. Deploy only after the roles are mapped and `generateReportOnly` is `false`.
:::

## Bootstrap roles

Skip this section when the accounts are bootstrapped with the default CDK roles. Otherwise pick one of three options.

-   **Scope the default roles (no VAMS setting).** Bootstrap with `npx cdk bootstrap --cloudformation-execution-policies <managed policy ARNs>` and `--custom-permissions-boundary <name>`. The scoped CloudFormation execution role needs the additional actions that the [configuration reference](configuration-reference.md#bootstrap-role-customization-bootstrap) lists for VAMS, plus what each resource type VAMS deploys needs.
-   **Pre-create the five roles.** Export the default template with `npx cdk bootstrap --show-template > bootstrap-template.yaml` from `infra/` and give the IAM team its role policies. Then set `useCustomBootstrapRoles` to `true` and fill the `bootstrap` section of `iamRoleConfig.json` as the configuration reference describes. A field left empty keeps the CDK default.
-   **Deploy under the operator's own credentials.** Set `bootstrap.useCliCredentialsSynthesizer` to `true`. No bootstrap roles are used. This does not support cross-account deployments or CDK Pipelines.

When a newer CDK or VAMS version asks for a newer bootstrap version, export the template again and update the roles before deploying.

## Create, map and deploy the application roles

1. **The IAM team creates each role in the report.** For every entry, use the trust policy and permissions from the report, a name from your naming scheme, the root path `/` (IAM role paths are not supported), your tags and your permissions boundary. A pre-created role is not an `AWS::IAM::Role` in the VAMS templates, so the boundary in `environments.aws.PermissionBoundaryArn` is not applied to it. Set the boundary when you create the role.
2. **Also create what the report does not list**, described next in [What the report does not list](#what-the-report-does-not-list).
3. **Map every role.** In `vamsStacks.precreatedRoles`, add one `"<construct path>": "<role name>"` entry per role. Copy the paths from your own report. The value is a role name, not an ARN. Set `generateReportOnly` to `false`.
4. Run `npx cdk synth`. Synthesis fails and names each role that has no entry, so a missing mapping cannot reach a deployment. A successful synthesis has no `AWS::IAM::Role` resource; check with `grep -l '"AWS::IAM::Role"' cdk.out/*.template.json` from `infra/`, which should list no file.
5. Run `npx cdk deploy --all -c configFile=<your configuration file>` as in [Deploy the solution](deploy-the-solution.md#step-8-deploy).

## What the report does not list

The report lists the statements CDK attaches to roles. These items are outside it, so the IAM team adds them separately:

| Item                                    | What to do                                                                                                                                                                                                                                                                         |
| --------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Resource name parameters                | Every VAMS Lambda role has `ssm:GetParameters` on the `.../resourceNamesChunks/*` parameters beside its statement on `.../resourceNames/*`, so a pre-created Lambda role needs both. Without the chunk statement, a function reads every resource name with one call per 10 names. |
| GPU Batch pipelines (instance profile)  | The pipelines create an EC2 instance profile for the mapped instance role. The deploy principal needs `iam:CreateInstanceProfile`, `iam:AddRoleToInstanceProfile` and `iam:PassRole` on that role, and the delete actions on teardown.                                             |
| Amazon OpenSearch Service (Provisioned) | The domain's access policy custom resource attaches a policy to the stack's `VamsAwsCustomResourceRole` at deploy time. The deploy principal needs `iam:PutRolePolicy` and `iam:DeleteRolePolicy` on that one role, or use serverless search.                                      |
| Resource-based permissions              | A statement such as `lambda:InvokeFunction` on the large object copy function is a resource policy and is not in any role policy. A permissions boundary on the roles must not block it.                                                                                           |

The [configuration reference](configuration-reference.md#vams-stack-role-customization-vamsstacks) describes the custom resource role and the instance profiles in more detail.

## Updating with pre-created roles

An update can change IAM in three ways. Synthesis detects only the first.

| Change in the new version                                  | Detected by synthesis?                                                       | What to do                                                                    |
| ---------------------------------------------------------- | ---------------------------------------------------------------------------- | ----------------------------------------------------------------------------- |
| A new role (a new construct path)                          | Yes. Synthesis fails until the role is mapped.                               | Create the role, then add the mapping.                                        |
| New or changed statements on a role that is already mapped | **No.** The role exists, so synthesis succeeds and a call fails at run time. | Compare the reports and update the role before the deployment.                |
| A role the new version no longer needs                     | No.                                                                          | Remove the mapping after a successful deployment, then delete the role later. |

The CloudFormation change set does not show any of these, because the roles are outside the stacks.

1. **Before the update**, run discovery on the version that is deployed now, with the deployed configuration, and keep the report as the baseline.
2. **Check out the new version** and read its entries in [Update the solution](update-the-solution.md), which name new roles and role changes where a version has them.
3. **Run discovery again** on the new code with the same configuration.
4. **Compare the two reports.** The result is three lists: new roles, new or changed statements and managed policies on existing roles, and removed roles.
5. **The IAM team applies the additions first**: create the new roles, then add the new statements to the existing roles. Do not remove anything yet.
6. **Add the new mappings**, set `generateReportOnly` to `false`, run `npx cdk synth` (it must succeed) and deploy.
7. **After the deployment succeeds**, remove the statements and roles that the new report no longer lists. Keeping them until then lets a rollback to the previous version keep working.

## What is checked and what is not

VAMS tests the pre-created roles workflow by synthesis (`infra/test/security/precreatedVamsStackRolesSynth.test.ts` and `infra/test/security/precreatedRolesNoIamWrites.test.ts`):

-   For the commercial, AWS GovCloud (US) and AWS European Sovereign Cloud templates, and for the commercial template with every pipeline on, a discovery synthesis writes the report, every listed role is unmapped and still in the templates.
-   A second synthesis that maps exactly the roles of the report succeeds, and the templates then hold no `AWS::IAM::Role`.
-   No policy VAMS owns is attached to a pre-created role at deploy time; the one exception is the Amazon OpenSearch Service domain access policy of a provisioned domain, which the table above covers.
-   The tests use made-up role names. They do not create roles, deploy a stack, check that a role's permissions are enough for what runs, or run an update. They also do not exercise the failure on an unmapped role; that failure comes from the AWS CDK.

## Risks

-   A configuration change after the roles exist can add roles. Repeat discovery, role creation and mapping for the change.
-   A pre-created role holds the statements of the report at the time it was created. Treat the report as the source of truth and keep it under version control beside the IAM team's role definitions.
-   Role names, and the construct paths in the report, depend on the stack name. Generate a report for each deployment (each account, Region and `baseStackName`).
-   Test the procedure once in a non-production account, including an update to the next version, before the production deployment.

## Related resources

-   [Advanced IAM role customization](configuration-reference.md#advanced-iam-role-customization-appiamroleconfig)
-   [Deploy the solution](deploy-the-solution.md)
-   [Update the solution](update-the-solution.md)
-   [Prerequisites](prerequisites.md)
