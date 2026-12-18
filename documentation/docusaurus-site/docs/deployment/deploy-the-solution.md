# Deploy the solution

This page provides step-by-step instructions for deploying Visual Asset Management System (VAMS) to your AWS account. Before proceeding, ensure you have completed all items on the [Prerequisites](prerequisites.md) page and reviewed the [Plan your deployment](plan-your-deployment.md) page.

:::info[Expected deployment time]
A first-time deployment typically takes **30 to 45 minutes**, depending on the features enabled. Deployments that include Amazon OpenSearch Provisioned or container-based pipelines may take longer.

Synthesis is part of every `cdk synth`, `cdk diff` and `cdk deploy`. Measured on a 16-vCPU, 64 GiB x86_64 Linux machine (Amazon EC2 m5.4xlarge class) whose Docker build cache already held the Lambda layer images, a full `npx cdk synth` of the default commercial configuration took 1 to 2 minutes in a fresh checkout (63 and 104 seconds) and about 30 seconds when repeated in the same checkout. Without a warm Docker build cache, the first synthesis also builds the Lambda layer images and takes longer. On the same machine, an update of an existing deployment with five pipelines enabled took about 17 minutes from `npx cdk deploy` to completion: 36 seconds of synthesis, about 5 minutes building and publishing the changed Lambda and container assets, and 11 minutes of AWS CloudFormation updates.
:::

## Step 1: Clone the repository

Clone the VAMS repository and check out a stable release tag.

```bash
git clone https://github.com/awslabs/visual-asset-management-system.git
cd visual-asset-management-system
```

To use a specific release version, fetch all tags and check out the desired tag:

```bash
git fetch --all --tags
git tag --list
git checkout tags/TAG_NAME
```

Replace `TAG_NAME` with the version you want to deploy (for example, the latest release tag). Stable releases are listed on the [releases page](https://github.com/awslabs/visual-asset-management-system/releases).

:::tip[Production deployments]
Always deploy from a tagged release rather than a development branch. The `main` branch may contain in-progress changes.
:::

## Step 2: Build the frontend

Navigate to the `web/` directory, activate the correct Node.js version, install npm 11, install dependencies, and build the production bundle.

```bash
cd web
nvm use
npm install -g npm@11
npm install
npm run build
```

Node.js 22 bundles npm 10, and the `package.json` files accept npm `>=11.10.0 <12` with `engine-strict` on, so `npm install` fails with `EBADENGINE` under npm 10 or npm 12 until npm 11 is installed. npm 12 is not supported: it blocks dependency install scripts unless an `allowScripts` entry approves them, and VAMS has not approved or tested any (see [Prerequisites](prerequisites.md)). npm 11.21 and later print an `install scripts not yet covered by allowScripts` warning for `esbuild` and `@parcel/watcher`; the warning is expected, and npm 11 still runs those scripts. nvm keeps a separate npm per Node.js version, so run `npm install -g npm@11` after `nvm use`. The install also clones viewer repositories from `github.com`; they are listed on the [Prerequisites](prerequisites.md#network-requirements) page.

The build output is written to `web/dist/`, which the CDK infrastructure references during deployment.

## Step 3: Install CDK dependencies

Navigate to the `infra/` directory and install the CDK project dependencies.

```bash
cd ../infra
npm install
```

## Step 4: Bootstrap AWS CDK

If you have not already bootstrapped your AWS account and Region for CDK, run the bootstrap command from the `infra/` directory. `npx cdk` runs the AWS CDK CLI version pinned in `infra/package.json`.

**Commercial AWS:**

```bash
npx cdk bootstrap aws://ACCOUNT_ID/REGION
```

A CloudFront deployment with AWS WAF enabled (the commercial template default) also creates the CloudFront web ACL stack, `{name}-waf-{baseStackName}-{region}`, in `us-east-1`. When `REGION` is not `us-east-1`, bootstrap `us-east-1` as well:

```bash
npx cdk bootstrap aws://ACCOUNT_ID/us-east-1
```

**AWS GovCloud (US):**

```bash
export AWS_REGION=us-gov-west-1
npx cdk bootstrap aws://ACCOUNT_ID/us-gov-west-1
```

**AWS European Sovereign Cloud:**

```bash
export AWS_REGION=eusc-de-east-1
npx cdk bootstrap aws://ACCOUNT_ID/eusc-de-east-1
```

:::warning[GovCloud and EU Sovereign Cloud endpoint resolution]
You must set the `AWS_REGION` environment variable when bootstrapping AWS GovCloud or AWS European Sovereign Cloud accounts. The AWS SDK requires this to resolve the partition's service endpoints correctly.
:::

Replace `ACCOUNT_ID` with your 12-digit AWS account ID and `REGION` with your target deployment Region.

:::note[Restricted IAM role creation]
If your organization creates IAM roles centrally and the deployment may not create them, follow [Deploy with pre-created IAM roles](precreated-iam-roles.md) for the bootstrap roles and the application roles before you deploy. The [IAM roles tool](precreated-iam-roles-tool.md) automates the role plan for the IAM team.
:::

:::warning[Importing an external VPC]
If you are importing an existing VPC by setting `app.useGlobalVpc.optionalExternalVpcId` in `config.json`, bootstrap also synthesizes the app and will fail with VPC or subnet lookup errors unless the `loadContextIgnoreVPCStacks` flag is set. Set it either as a context flag on the bootstrap command or as `env.loadContextIgnoreVPCStacks: true` in `config.json`:

```bash
npx cdk bootstrap aws://ACCOUNT_ID/REGION --context loadContextIgnoreVPCStacks=true
```

See [Step 7](#step-7-import-an-external-vpc-conditional) for the two-phase deployment that follows.
:::

## Step 5: Configure the deployment

Edit the configuration file at `infra/config/config.json` to set your deployment parameters.

:::tip[Use the interactive configuration builder]
The easiest way to assemble a valid `config.json` is the interactive [Configuration builder](config-builder.mdx). Choose a Commercial, GovCloud, or EU Sovereign Cloud starting template, fill in the fields you need, and download a ready-to-use `config.json` — it validates cross-field rules (such as the GovCloud and authentication constraints) as you go, before you ever run `npx cdk synth`. Place the downloaded file at `infra/config/config.json`.
:::

If you prefer to edit by hand, template files are provided as starting points:

| Template                     | File                                            |
| ---------------------------- | ----------------------------------------------- |
| Commercial AWS               | `infra/config/config.template.commercial.json`  |
| AWS GovCloud                 | `infra/config/config.template.govcloud.json`    |
| AWS European Sovereign Cloud | `infra/config/config.template.eusovereign.json` |

:::note[Audit Log Search is off in the EU Sovereign Cloud template]
Amazon CloudWatch Logs Insights is not currently supported in the AWS European Sovereign Cloud (`aws-eusc`), so audit log search is off there by default and `getConfig()` rejects `true` in `aws-eusc`. Audit recording is unaffected. The EU Sovereign Cloud template sets `app.auditLogging.search.enabled` to `false`, because Audit Log Search runs on Amazon CloudWatch Logs Insights, which is not available in that partition. Setting it to `true` there fails synthesis. The recording of audit events is not affected: the audit log groups are written and can be read in Amazon CloudWatch Logs. See the [configuration reference](configuration-reference.md#audit-logging-appauditlogging).
:::

Copy the appropriate template to `config.json` and customize it:

```bash
cp config/config.template.commercial.json config/config.json
```

:::note[Committing deployment settings]
The tracked `config.json` ships as a copy of the commercial template, and an infra test (`npm test`) fails when the committed `config.json` differs from it. Editing `config.json` in your working copy does not trip it. If you commit deployment settings, such as in a fork, put them in `config/config.<name>.json` rather than `config.json` and select that file with `-c configFile=config.<name>.json` (see [Multiple deployments in the same account](#multiple-deployments-in-the-same-account)). Git ignores `config.<name>.json` files by default, so add yours with `git add -f`.
:::

**Minimum required fields to update:**

| Field                   | Description                                                       | Example             |
| ----------------------- | ----------------------------------------------------------------- | ------------------- |
| `env.region`            | Target AWS Region                                                 | `us-east-1`         |
| `app.adminEmailAddress` | Email for the initial admin account (receives temporary password) | `admin@example.com` |
| `app.adminUserId`       | Username for the initial admin account                            | `administrator`     |
| `app.baseStackName`     | Stack environment name (appended to resource names)               | `prod`              |

For a complete list of configuration options, see the [Configuration Reference](configuration-reference.md). To build the file interactively, use the [Configuration builder](config-builder.mdx).

:::note[Configuration templates]
The GovCloud template pre-configures settings required for AWS GovCloud: VPC enabled, CloudFront disabled, ALB enabled, Location Service disabled, FIPS enabled, and KMS CMK encryption enabled.
:::

## Step 6: Set environment variables (optional)

You can override the Region and stack name at deployment time using environment variables. These take effect only if the corresponding fields in `config.json` are null.

```bash
export AWS_REGION=us-east-1
export STACK_NAME=dev
```

### FIPS endpoints (optional)

To point the AWS CLI and AWS CDK CLI at FIPS endpoints, set the following environment variable. It also turns on `app.useFips` at synthesis, the same as setting `app.useFips` to `true` in `config.json`:

```bash
export AWS_USE_FIPS_ENDPOINT=true
```

In the AWS European Sovereign Cloud, leave the variable unset and `app.useFips` `false`: the partition offers FIPS endpoints for only four services, which do not include AWS STS, AWS CloudFormation or Amazon S3. See the [Configuration Reference](configuration-reference.md) for what `app.useFips` changes.

## Step 7: Import an external VPC (conditional)

:::info[Skip this step]
This step is only required if you are importing an existing VPC by setting `app.useGlobalVpc.optionalExternalVpcId` in `config.json`. If you are creating a new VPC or not using a VPC, proceed to [Step 8](#step-8-deploy).
:::

When importing an external VPC, a two-phase deployment is required. The first phase imports VPC context and deploys non-VPC-dependent stacks:

```bash
npx cdk deploy --all --require-approval never --context loadContextIgnoreVPCStacks=true
```

After this command completes successfully, proceed to Step 8 to deploy all remaining stacks. Run Step 8 without the flag (or with it set to `false`): the first run stored the VPC and subnet lookups in the CDK context, and the later runs read them.

:::warning[Two-phase deployment]
Skipping this step when importing an external VPC will cause the deployment to fail with VPC or subnet lookup errors. The `loadContextIgnoreVPCStacks` context flag instructs CDK to skip VPC-dependent nested stacks during the initial synthesis.
:::

## Step 8: Deploy

:::danger[Container engine must be running]
Ensure Docker (or your configured container engine) is running before deploying. CDK builds container images for AWS Lambda layers and pipeline containers during synthesis. The deployment will fail if a container engine is not available.

If you are using an alternative container engine such as [Finch](https://runfinch.com/) or [Podman](https://podman.io/), set the `CDK_DOCKER` environment variable before deploying (for example, `export CDK_DOCKER=finch`). See the [Prerequisites](prerequisites.md#docker-alternatives) page for setup details.
:::

Run the CDK deploy command from the `infra/` directory:

```bash
npx cdk deploy --all --require-approval never -c configFile=config.json
```

This command synthesizes all AWS CloudFormation templates and deploys every nested stack. The `--require-approval never` flag auto-approves IAM and security-related changes.

:::tip[Check account limits before deploying]
Run `npm run check.quotas` from `infra/` (add `-- --config-file <name>` for another configuration file) before `cdk deploy`. It checks that the Region's Amazon API Gateway **Integration timeout** quota admits `app.api.apiGatewayRest.apiGatewayTimeoutTime`, and, when `app.addStackCloudTrailLogs` is `true`, that the Region has room for the stack's AWS CloudTrail trail (CloudTrail allows five trails per Region; a trail this stack already holds is counted as present). When the Region has fewer than five trails of its own but reaches five with multi-Region or organization trails homed elsewhere, it reports the check as not verified and names those trails, since whether AWS counts them against the Region is not settled. When `app.useGlobalVpc` imports a VPC (`optionalExternalVpcId`), it also reads the free addresses of every subnet in `optionalExternalIsolatedSubnetIds`, `optionalExternalPrivateSubnetIds` and `optionalExternalPublicSubnetIds` and compares them with what the enabled features place in that subnet group, with or without `useForAllLambdas`. It fails a subnet below the low-end figure and warns below the high-end figure (twice the low-end). Lambda creates one network interface in each subnet for every distinct subnet and security group pair its in-VPC functions use (87 in a default deployment), and endpoints, tasks and instances add to that; the figures of every option are in [Existing VPC Deployments](../architecture/networking.md#existing-vpc-deployments). A subnet that is too small fails a fresh deployment about 25 minutes in with `subnet ... is out of IP addresses` and rolls it back, and a subnet shared with other workloads loses the addresses meanwhile. The check runs `ec2:DescribeSubnets` before the deploy, because a synth runs offline and cannot see free addresses. For a deployment whose core stack already exists the finding is a warning, since its interfaces are part of the count. It also reads the account's IAM role count (`iam:GetAccountSummary`, a global figure that every stack in the account shares) and fails when the free roles are fewer than a fresh stack needs, counted from the core stack and nested stack templates of a current `cdk.out` synth of the selected configuration (one that holds its core stack and is newer than the configuration file; templates of other configurations in the same `cdk.out` are not counted). When no such synth exists, or the stack tree cannot be identified in `cdk.out`, the check uses an estimate of about 150 or the figure it found and warns instead of failing, and it also only warns when `app.iamRoleConfig.useCustomVamsStackRoles` is `true`, because the stack then creates few roles. An existing core stack only reports the free roles. When the caller may not read the summary, the check warns and does not block. When VAMS creates the VPC (`app.useGlobalVpc.enabled` without `optionalExternalVpcId`), it also counts the Region's VPCs (`ec2:DescribeVpcs`) against the **VPCs per Region** quota (`L-F678F1CE`), which the VPC adds one to. When that VPC also gets public and private subnets (an ALB in public subnets, or a pipeline or add-on whose compute runs in private subnets), it counts the internet gateways (`ec2:DescribeInternetGateways`) against **Internet gateways per Region** (`L-A4707A72`), which the VPC adds one to, and the Elastic IP addresses (`ec2:DescribeAddresses`) against **EC2-VPC Elastic IPs** (`L-0263D0A3`), which the NAT gateways add one to per Availability Zone (two, or three with a 3-zone provisioned OpenSearch domain). Addresses that Elastic Load Balancing manages for internet-facing load balancers are not counted, since they do not count against that quota. A count with no room fails and names the quota code to raise, or `optionalExternalVpcId` to deploy into an existing VPC instead; for a deployment whose core stack already exists it is a warning, since its VPC, and any gateway and addresses it already has, are part of the count. A count or a quota it cannot read (`servicequotas:GetServiceQuota`) leaves the check not verified. It exits `0` when every check passes, `1` when the deploy would fail, and `2` when a check could not run.
:::

The `configFile` context parameter names the configuration file to deploy and defaults to `config.json`; see [Selecting the configuration file](configuration-reference.md#selecting-the-configuration-file) for how the value resolves, and [Multiple deployments in the same account](#multiple-deployments-in-the-same-account) for keeping one file per deployment.

:::warning[There is no dry run]
`npm run deploy.dev --dry-run` and `npm run deploy.vams --dry-run` run a real deployment: `--dry-run` is consumed by npm and never reaches the AWS CDK CLI, which has no such option. To preview the changes a deployment would make, run `npx cdk diff`.
:::

### What happens during deployment

1. CDK synthesizes the core stack and all nested stacks (VPC, storage, auth, API, static web, search, pipelines, addons).
2. AWS CloudFormation creates resources in dependency order.
3. An Amazon Cognito user account is created using the `adminEmailAddress` from your configuration.
4. A temporary password is sent to the admin email address from `no-reply@verificationemail.com`.
5. If WAF is enabled, the web ACL stacks are deployed first. A regional web ACL stack is always created in the deployment Region for the API Gateway stage (and the ALB on ALB deployments); it is named `{name}-waf-{baseStackName}-{region}` on ALB deployments and `{name}-waf-regional-{baseStackName}-{region}` on CloudFront deployments. A CloudFront deployment additionally creates the CloudFront web ACL stack, `{name}-waf-{baseStackName}-{region}`, in `us-east-1`.
6. A CloudFront deployment first creates the `{name}-origin-verify-{baseStackName}-{region}` stack in the deployment Region, with or without WAF. It holds the AWS Secrets Manager secret whose value CloudFront adds to the API requests it forwards; the regional web ACL stack and the core stack both read it.

:::warning[Wait for every stack to complete before using the deployment]
The solution is usable only after `npx cdk deploy` reports success for every stack. Resource names -- Amazon DynamoDB tables, the auxiliary and artefacts Amazon S3 buckets, and the audit log groups -- are published to AWS Systems Manager Parameter Store by the `ResourceNamesBuilder` nested stack, which AWS CloudFormation creates after the storage stack. The Amazon S3 bucket-sync functions live in that storage stack and resolve their names from those parameters, so on a first deployment into an account an invocation that arrives before the parameters exist fails at initialization. Its Amazon SQS message returns to the queue and is retried, and the event is processed once the remaining stacks finish. Upload files and call the API after the deployment completes.
:::

## Step 9: Verify the deployment

### Find your application URL

The web application URL is the `WebsiteEndpointURLOutput` value that `cdk deploy` prints for the VAMS core stack, in the form `<core stack name>.WebsiteEndpointURLOutput = <URL>`.

**CloudFront deployments:**

The URL format is `https://dXXXXXXXXXXXXX.cloudfront.net`. If you configured a custom domain, the value is `https://` followed by `app.useCloudFront.customDomain.domainHost`.

**ALB deployments:**

The value is `https://` followed by the ALB domain you configured in `app.useAlb.domainHost`.

### Point DNS at the API custom domain (optional)

When `app.api.apiGatewayRest.customDomain` is enabled, the core stack outputs `ApiCustomDomainUrl` (the API base URL, `https://{api-domain}/api/`) and `ApiCustomDomainTarget` (the Regional domain name of the API Gateway custom domain). With `optionalHostedZoneId` set, VAMS creates Amazon Route 53 A and AAAA alias records for the host in that hosted zone. Otherwise, create a DNS record for `domainHost` that points at `ApiCustomDomainTarget` (a `CNAME`, or an alias record in Amazon Route 53) in the DNS service that hosts the domain. The web application uses the custom domain after its users sign out and sign in again, and each VamsCLI profile after `vamscli setup` is run again for it.

### Sign in

1. Navigate to the application URL in a web browser.
2. Check the admin email address for a message from `no-reply@verificationemail.com` containing a temporary password.
3. Sign in with the admin user ID and temporary password.
4. You will be prompted to set a new password on first login.

:::note[With SAML or OIDC federation]
With `app.authProvider.useCognito.useSaml` or `useOidc` enabled, the login page shows only the **Login with \{displayName\}** button, which signs users in through your identity provider. The administrator is a native user pool account, so it cannot sign in on that page. Sign in as the administrator with [VamsCLI](../cli/getting-started.md) instead (`vamscli auth login -u <admin user ID>`, which asks for a new password on the first sign-in), and give federated users their roles from there (`vamscli role user create`) or through a default role (`app.authProvider.authorizerOptions.defaultUserRoleName`). A federated user's VAMS user ID is the username Amazon Cognito gives the user at the first sign-in, not the email address; see [role user create](../cli/commands/permissions.md#role-user-create).
:::

### Create additional users (optional)

After signing in as the administrator, you can create additional users through the web interface under **Admin - Auth > User Management** (when Amazon Cognito authentication is active). With SAML or OIDC federation, the administrator cannot use that page as the native administrator account: create native users with [`vamscli user cognito create`](../cli/commands/users-and-keys.md#user-cognito-create), or on that page after signing in as a federated user who holds an admin role. Federated users need no account in the pool; Amazon Cognito creates one at their first sign-in. For detailed instructions, see the [Permissions Guide](../user-guide/permissions.md).

## Multiple deployments in the same account

You can deploy multiple independent instances of VAMS to the same AWS account by changing the `baseStackName` and optionally the Region in `config.json`:

```bash
# First deployment
# config.json: "baseStackName": "prod", "region": "us-east-1"
npx cdk deploy --all --require-approval never

# Second deployment
# config.json: "baseStackName": "dev", "region": "us-west-2"
npx cdk deploy --all --require-approval never
```

Alternatively, use environment variables to override the stack name and Region:

```bash
export AWS_REGION=us-west-2
export STACK_NAME=staging
npx cdk deploy --all --require-approval never
```

You can also keep one configuration file per deployment in `infra/config/` and select it with the `configFile` context parameter:

```bash
cp config/config.template.commercial.json config/config.dev.json
# edit config/config.dev.json: "baseStackName": "dev", "region": "us-west-2"
npx cdk deploy --all --require-approval never -c configFile=config.dev.json
```

:::note[Use the same configuration file for every command]
Each `cdk` command synthesizes from the file it is given. Pass the same `-c configFile=...` to `cdk synth`, `cdk diff`, `cdk deploy` and `cdk destroy` for a deployment, or the command targets the stacks named in `config.json`. `cdk bootstrap` run from `infra/` without an explicit `aws://ACCOUNT/REGION` environment also synthesizes the app, so pass the parameter there too. To check that deployment's account quotas before deploying, run `npm run check.quotas -- --config-file config.dev.json`.
:::

The parameter selects only the main configuration file. Every deployment from the same checkout shares the other files in `infra/config/` (`policy/*.json`, `saml-config.ts`, `oidc-config.ts`, `csp/cspAdditionalConfig.json`, `custom/customConfig.json`) and the `infra/.env` file; use separate checkouts when deployments need different values in those.

Each deployment creates a fully isolated set of resources with unique stack names derived from the `baseStackName` and Region combination.

## Deploying updates

To deploy customizations or updates to an existing VAMS deployment, rebuild the frontend and redeploy:

```bash
cd web && npm install && npm run build
cd ../infra && npm install
npx cdk deploy --all --require-approval never
```

A CloudFormation changeset is created and applied to your existing stack. Only modified resources are updated.

:::warning[Availability during updates]
Depending on the scope of changes, VAMS may experience partial or full downtime during the deployment. Review the [CHANGELOG](https://github.com/awslabs/visual-asset-management-system/blob/main/CHANGELOG.md) carefully and test changes in a non-production environment first.
:::

:::tip[Major version upgrades]
For major version changes, significant configuration changes (such as switching from CloudFront to ALB, or changing KMS CMK settings), or redeployments to a different Region, use the A/B deployment path with the data migration utility. See `infra/deploymentDataMigration/README.md` for instructions.
:::

## Common deployment errors

| Error                                                                                                          | Cause                                                                                                                                                                     | Resolution                                                                                                                                                                                                                                                                                                                                                                                |
| -------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `Docker daemon not running`                                                                                    | Docker (or your configured container engine) is not started.                                                                                                              | Start Docker Desktop (or your alternative container engine such as Finch or Podman) and retry. If using an alternative, ensure `CDK_DOCKER` is set correctly.                                                                                                                                                                                                                             |
| `Must define a app.assetBuckets.defaultNewBucketSyncDatabaseId`                                                | Missing required configuration field.                                                                                                                                     | Set `app.assetBuckets.defaultNewBucketSyncDatabaseId` in `config.json` (default: `"default"`).                                                                                                                                                                                                                                                                                            |
| `Cannot use ALB deployment without specifying a valid domain hostname and ACM Certificate ARN`                 | ALB enabled without domain or certificate.                                                                                                                                | Provide `app.useAlb.domainHost` and `app.useAlb.certificateArn`.                                                                                                                                                                                                                                                                                                                          |
| `Must specify an initial admin email address`                                                                  | Admin email not configured.                                                                                                                                               | Set `app.adminEmailAddress` to a valid email.                                                                                                                                                                                                                                                                                                                                             |
| `Must specify either none or one openSearch method`                                                            | Both OpenSearch Serverless and Provisioned enabled.                                                                                                                       | Enable only one OpenSearch option or disable both.                                                                                                                                                                                                                                                                                                                                        |
| `Must specify only one authentication method`                                                                  | Both Cognito and External OAuth IdP enabled.                                                                                                                              | Enable only one authentication provider.                                                                                                                                                                                                                                                                                                                                                  |
| `GovCloud must have useGlobalVpc.enabled set to true`                                                          | GovCloud enabled without VPC.                                                                                                                                             | Set `app.useGlobalVpc.enabled: true` for GovCloud deployments.                                                                                                                                                                                                                                                                                                                            |
| `Must define either a global VPC Cidr Range or an External VPC ID`                                             | VPC enabled without network configuration.                                                                                                                                | Provide either `vpcCidrRange` or `optionalExternalVpcId`.                                                                                                                                                                                                                                                                                                                                 |
| `route table already has a route with destination-prefix-list-id`                                              | Imported VPC already has VPC endpoints.                                                                                                                                   | Set `app.useGlobalVpc.addVpcEndpoints: false` and manually add missing endpoints.                                                                                                                                                                                                                                                                                                         |
| `Invalid request provided: Before you can proceed, you must enable a service-linked role`                      | OpenSearch Provisioned service-linked role missing in the account.                                                                                                        | VAMS now creates this role idempotently during deployment, so this should not occur. If it persists (for example, the deploy principal lacks `iam:CreateServiceLinkedRole`), manually create it: `aws iam create-service-linked-role --aws-service-name es.amazonaws.com` (use the partition-correct principal, e.g. `opensearchservice.amazonaws.com`, where applicable), then redeploy. |
| `Properties validation failed ... array items are not unique` (ALB target group)                               | Rare CloudFormation issue with ALB VPC endpoint IP resolution.                                                                                                            | No configuration change needed. Redeploy to resolve.                                                                                                                                                                                                                                                                                                                                      |
| `User: ... already has 5 trails in <region>` / `MaximumNumberOfTrailsExceededException` (AWS CloudTrail trail) | The deployment Region already has five CloudTrail trails, the AWS limit.                                                                                                  | Set `app.addStackCloudTrailLogs: false`, or delete an unused trail in the Region, and redeploy. `npm run check.quotas` detects this before deploying.                                                                                                                                                                                                                                     |
| `<domainHost>-webappaccesslogs already exists (Service: S3, HandlerErrorCode: AlreadyExists)`                  | The web app access logs bucket that an earlier ALB deployment of the same domain host kept. An uninstall and a switch from ALB to CloudFront both keep it, with its logs. | Confirm the bucket belongs to that deployment (check its `vams:stackname` tag), keep a copy of the logs if you need them, empty it including all versions and delete markers, delete it, and redeploy. See [Switching between CloudFront and ALB](#switching-between-cloudfront-and-alb).                                                                                                 |

### Switching between CloudFront and ALB

Under an ALB deployment, the web app bucket and its access logs bucket are named for `app.useAlb.domainHost` — `{domainHost}` and `{domainHost}-webappaccesslogs` — rather than auto-named by AWS CloudFormation. Changing `app.useCloudFront.enabled` or `app.useAlb.enabled` on an existing stack therefore renames both buckets, which AWS CloudFormation performs by creating the new bucket and removing the old one from the stack. The old web app bucket is deleted, and a delete that does not complete leaves it behind. The old access logs bucket is always kept, with its logs. Amazon S3 bucket names are unique across an account, so the next deployment into ALB mode fails with `AlreadyExists` on the name of either bucket that remains. The rollback also reports failures for unrelated resources it had begun creating (the ALB and VPC endpoint security groups and their functions' roles), which makes the single bucket name easy to miss in the event list.

Before enabling ALB mode on a stack that has run in ALB mode before, check for both names and delete any that remain:

```bash
DOMAIN_HOST="vams.example.com"   # app.useAlb.domainHost

# Delete every object version and delete marker of a bucket, 1,000 per call (the
# delete-objects limit), until the bucket is empty. --no-paginate makes one listing call,
# which returns at most 1,000 versions and delete markers together.
empty_bucket_versions() {
    local bucket="$1" batch="$1-versions.json" errors
    while true; do
        aws s3api list-object-versions --bucket "${bucket}" --no-paginate --output json \
            --query '{Objects: [Versions[].{Key:Key,VersionId:VersionId}, DeleteMarkers[].{Key:Key,VersionId:VersionId}][]}' \
            > "${batch}" || break
        grep -q '"Key"' "${batch}" || break
        errors=$(aws s3api delete-objects --bucket "${bucket}" --delete "file://${batch}" \
            --query 'length(Errors || `[]`)' --output text) || break
        if [ "${errors}" != "0" ]; then
            echo "${errors} versions of s3://${bucket} could not be deleted; stopping"
            break
        fi
    done
    rm -f "${batch}"
}

for BUCKET in "${DOMAIN_HOST}" "${DOMAIN_HOST}-webappaccesslogs"; do
    aws s3api head-bucket --bucket "${BUCKET}" 2>/dev/null || continue
    # Confirm the bucket belongs to this deployment before deleting anything
    aws s3api get-bucket-tagging --bucket "${BUCKET}"

    # Both buckets are versioned: delete every version and delete marker, then the bucket
    empty_bucket_versions "${BUCKET}"
    aws s3 rb "s3://${BUCKET}"
done
```

Both buckets hold only the built frontend files and its access logs, so deleting them destroys no asset data; keep a copy of the access logs first if you still need them. The frontend is rebuilt and re-uploaded by the deployment.

## Uninstalling

Before destroying the stack, complete the pre-uninstall steps in [Uninstall the solution](uninstall.md), including the [pre-uninstall steps of each enabled add-on](uninstall.md#pre-uninstall-add-ons). To remove VAMS and all associated resources:

```bash
cd infra
npx cdk destroy --all
```

If the deployment was made with `-c configFile=<name>`, pass the same parameter (`npx cdk destroy --all -c configFile=<name>`); without it the command targets the stacks named in `config.json`.

Some resources (Amazon S3 buckets, Amazon DynamoDB tables) may not be automatically deleted due to retention policies. Remove these manually through the AWS Management Console or AWS CLI; [Uninstall the solution](uninstall.md) lists the resources that remain and how to remove them.

## Next steps

-   [Configuration Reference](configuration-reference.md) -- Comprehensive list of all configuration options.
-   [Deploy with pre-created IAM roles](precreated-iam-roles.md) -- Deploy when your IAM team must create every role.
-   [IAM roles tool](precreated-iam-roles-tool.md) -- Plan, create and check those roles from a `cdk.out` folder.
-   [Permissions Guide](../user-guide/permissions.md) -- Set up roles and access control.
-   [Developer Guide](../developer/setup.md) -- Architecture details and custom development.
