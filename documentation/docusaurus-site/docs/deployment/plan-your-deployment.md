# Plan your deployment

Before deploying Visual Asset Management System (VAMS), review the decisions on this page to determine the architecture, authentication method, and optional features that best fit your environment.

## Deployment modes

VAMS supports three deployment modes. Your choice depends on the AWS partition, network isolation requirements, and organizational security policies.

| Mode                   | Web distribution                      | Partition    | VPC required | Description                                                                                                                                                                                                                       |
| ---------------------- | ------------------------------------- | ------------ | ------------ | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| **Commercial**         | Amazon CloudFront + Amazon S3         | `aws`        | Optional     | Default mode. Uses Amazon CloudFront for global edge caching and static website hosting.                                                                                                                                          |
| **GovCloud**           | Application Load Balancer + Amazon S3 | `aws-us-gov` | Yes          | For AWS GovCloud (US) Regions. Amazon CloudFront is not available; an Application Load Balancer (ALB) serves the web application. Supports full VPC isolation with VPC endpoints for restricted environments.                     |
| **EU Sovereign Cloud** | Application Load Balancer + Amazon S3 | `aws-eusc`   | Yes          | For the AWS European Sovereign Cloud (Region `eusc-de-east-1`). Deploys with the GovCloud guardrails (`app.govCloud.enabled: true`): no Amazon CloudFront, no Amazon Location Service. The Region exposes two Availability Zones. |

:::info[GovCloud and EU Sovereign Cloud constraints]
When deploying to AWS GovCloud or the AWS European Sovereign Cloud, the following services are unavailable or restricted. Configuration validation rejects a deployment that enables any of them.

-   A VPC is required. Set `app.useGlobalVpc.enabled` to `true`.
-   Amazon CloudFront is not supported. Use the ALB deployment mode.
-   Amazon Location Service is not supported. Disable `app.useLocationService.enabled`.
-   AWS Deadline Cloud is not supported. Disable `app.pipelines.deadlineCloudExecutionTypeEnabled`.
-   Amazon Cognito SAML and OIDC federation are not supported — both use the Amazon Cognito hosted UI. Disable `useCognito.useSaml` and `useCognito.useOidc`, and use the external OAuth identity provider option for federated sign-in.
-   Next-generation Amazon OpenSearch Serverless collections are not supported. Set `app.openSearch.useServerless.nextGen` to `false`.
-   Amazon OpenSearch Serverless is not offered at all in the AWS European Sovereign Cloud. Set `app.openSearch.useServerless.enabled` to `false` and use `app.openSearch.useProvisioned` there.
-   DynamoDB vector search is not available in the AWS European Sovereign Cloud, and configuration validation accepts `app.vectorSearch.enabled` only in the commercial and AWS GovCloud (US) partitions. Set it to `false` there. In AWS GovCloud (US) it defaults to `false` and is supported once the Amazon Bedrock models are enabled in both linked accounts.
-   Amazon Cognito advanced security (`AdvancedSecurityMode`) is not available. VAMS does not configure it and suppresses the corresponding check automatically, so no configuration change is needed.

Some features are refused in these partitions only when they are turned on, for example an API custom domain in the AWS European Sovereign Cloud or the GenAI CAD STEP agent's `agentcore` runtime outside the commercial partition. For the authoritative per-field list and those feature-level refusals, see [Restricted-partition constraints](configuration-reference.md#restricted-partition-constraints).
:::

:::note[Asset notifications in AWS GovCloud (US)]
Each asset's Amazon SNS topic is named with its database ID and asset ID, and the subscription emails sent through it carry asset names and IDs. VAMS has no setting that turns subscription email off. Before you use subscriptions in AWS GovCloud (US), see [AWS GovCloud (US)](../concepts/subscriptions.md#aws-govcloud-us) on the Subscriptions page for what each notification carries and the AWS guidance on export-controlled content in Amazon SNS.
:::

## Key decisions

### Authentication provider

VAMS supports four authentication approaches. You must choose exactly one.

| Option                       | Configuration                                               | Description                                                                                                                                                                                                     |
| ---------------------------- | ----------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| **Amazon Cognito** (default) | `authProvider.useCognito.enabled: true`                     | VAMS creates and manages an Amazon Cognito user pool. Users receive a temporary password by email. Supports optional SAML or OIDC federation.                                                                   |
| **Amazon Cognito with SAML** | `authProvider.useCognito.enabled: true` and `useSaml: true` | Amazon Cognito with federated SAML from an external identity provider (IdP). Provider details are configured in `infra/config/saml-config.ts`.                                                                  |
| **Amazon Cognito with OIDC** | `authProvider.useCognito.enabled: true` and `useOidc: true` | Amazon Cognito with federated OpenID Connect from an external IdP (for example, Okta, Microsoft Entra ID, PingFederate). Provider details are configured in `infra/config/oidc-config.ts`.                      |
| **External OAuth IdP**       | `authProvider.useExternalOAuthIdp.enabled: true`            | Bring your own OAuth 2.0 / OpenID Connect identity provider without an Amazon Cognito user pool. Requires configuring multiple IdP endpoint URLs and client credentials, plus a custom JWT issuer and audience. |

:::note[Cognito federation constraints]
`useSaml` and `useOidc` are mutually exclusive, and both require `useCognito.enabled` to be `true` — they are ignored when it is `false`. Both use the Amazon Cognito hosted UI, which is available only in the commercial `aws` partition, so neither can be used in AWS GovCloud or the AWS European Sovereign Cloud. Use the external OAuth IdP option for federated sign-in there.
:::

### Web distribution

| Option                                   | When to use                                                                                                                                                             | Configuration                                                   |
| ---------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------- | --------------------------------------------------------------- |
| **Amazon CloudFront**                    | Commercial AWS. Provides global edge caching, AWS-managed TLS, and a generated domain URL.                                                                              | `useCloudFront.enabled: true`                                   |
| **Amazon CloudFront with custom domain** | Commercial AWS with organizational branding requirements. Requires an AWS Certificate Manager (ACM) certificate in `us-east-1`.                                         | `useCloudFront.customDomain.enabled: true`                      |
| **Application Load Balancer**            | AWS GovCloud, the AWS European Sovereign Cloud, or when CloudFront is not permitted. Requires a registered domain name and an ACM certificate in the deployment Region. | `useAlb.enabled: true`                                          |
| **API only (no web UI)**                 | Headless deployments driven entirely through API or CLI.                                                                                                                | Both `useCloudFront.enabled: false` and `useAlb.enabled: false` |

:::danger[Mutual exclusion]
You cannot enable both Amazon CloudFront and ALB simultaneously. The deployment will fail validation if both are set to `true`.
:::

### Search capability

Amazon OpenSearch Service provides keyword search, metadata filtering, and map-view functionality in the VAMS web interface. Natural-language (vector) search is a separate capability that stores Amazon Bedrock embeddings in a DynamoDB vector index and works with or without OpenSearch.

| Option                               | Configuration                             | Notes                                                                                                                                                                                                                                                                                                                                                                                                                                                                           |
| ------------------------------------ | ----------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| **OpenSearch Serverless**            | `openSearch.useServerless.enabled: true`  | Fully managed, pay-per-use. No VPC required. Default for commercial deployments.                                                                                                                                                                                                                                                                                                                                                                                                |
| **OpenSearch Provisioned**           | `openSearch.useProvisioned.enabled: true` | Dedicated cluster with configurable instance types. Requires a VPC spanning `availabilityZoneCount` Availability Zones (`2` by default, optionally `3`).                                                                                                                                                                                                                                                                                                                        |
| **No OpenSearch**                    | Both set to `false`                       | Keyword search, metadata filtering, and map view are disabled. The assets page lists all authorized assets without filtering; natural-language search remains available when vector search is enabled.                                                                                                                                                                                                                                                                          |
| **Natural-language (vector) search** | `vectorSearch.enabled: true`              | Requires `pipelines.useSystemGenAiMetadata` enabled with its file-upload trigger armed, and Amazon Bedrock model access (see [Prerequisites](prerequisites.md#amazon-bedrock-model-access)). No VPC required. Default `true` in the commercial template, `false` in GovCloud, not available in the EU Sovereign Cloud. See [Vector search](../concepts/vector-search.md), and [Cost](../overview/costs.md#natural-language-vector-search) for its per-file and per-query costs. |

:::note[Choose only one]
You cannot enable both OpenSearch Serverless and OpenSearch Provisioned at the same time.
:::

:::warning[The shipped commercial configuration sends every upload to Amazon Bedrock]
The shipped `config.json` and the commercial template turn on the SYSTEM GenAI metadata pipeline with its upload trigger, GenAI analysis and vector search. On a new commercial deployment every uploaded file is analysed with Amazon Bedrock and embedded, and Amazon Bedrock bills that use. Set `pipelines.useSystemGenAiMetadata.enabled` and `vectorSearch.enabled` to `false` before the first deploy if you do not want it. See [Costs](../overview/costs.md).
:::

:::warning[Provisioned is for advanced deployments only]
Amazon OpenSearch Serverless is the recommended option for most deployments. Provisioned is intended for advanced use cases that require dedicated capacity, custom instance sizing, or features unsupported by Serverless. It can complicate stack deployments — domain configuration changes trigger blue/green updates that may exceed the AWS CloudFormation custom-resource timeout, and major-version engine upgrades can fail in place and require redeploying with OpenSearch disabled before re-enabling. See the [OpenSearch configuration reference](configuration-reference.md#amazon-opensearch-service-appopensearch) for the full caveat list.
:::

### VPC configuration

| Option                  | Configuration                                             | Notes                                                                                                                                                                                                                                                                                                                                         |
| ----------------------- | --------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| **No VPC**              | `useGlobalVpc.enabled: false`                             | Simplest deployment. Not compatible with ALB, OpenSearch Provisioned, or container-based pipelines.                                                                                                                                                                                                                                           |
| **VAMS-managed VPC**    | `useGlobalVpc.enabled: true` with `vpcCidrRange`          | VAMS creates a new VPC with isolated, private, and public subnets. Specify a CIDR range (for example, `10.1.0.0/16`). The subnet sizes are set with `isolatedSubnetCidrMask`, `privateSubnetCidrMask` and `publicSubnetCidrMask`; see [Subnet Masks and Recommended Sizes](../architecture/networking.md#subnet-masks-and-recommended-sizes). |
| **Import existing VPC** | `useGlobalVpc.enabled: true` with `optionalExternalVpcId` | Import an existing VPC by ID. Requires providing isolated subnet IDs and optionally private and public subnet IDs. See [Deploy the solution](deploy-the-solution.md) for the two-phase deployment process.                                                                                                                                    |

:::warning[VPC is required for some features]
Some features require a VPC and `useGlobalVpc.enabled` must be `true` when they are enabled. If any of the following are turned on while `useGlobalVpc.enabled` is `false`, deployment fails with a configuration error that lists the offending features — set `useGlobalVpc.enabled` to `true` (or disable those features): ALB deployment, OpenSearch Provisioned, a private OpenSearch Serverless collection (`allowPublic: false`), Download as Zip (`app.pipelines.useZipDownloads`), the EDH Workstations add-on, or any container-based pipeline (Potree viewer, 3D preview thumbnail, Coordinate Transform, Gaussian splatting, RapidPipeline, ModelOps, Isaac Lab, media previews, NVIDIA Cosmos, NVIDIA Cosmos 3, NVIDIA Gr00t, NVIDIA FoundationFlow, Image to 3D, Video SOP/BOM Extraction, the GenAI CAD STEP agent, and the SYSTEM GenAI metadata pipeline's Fargate renderer, `useSystemGenAiMetadata.useFargateRenderer`). The SYSTEM GenAI metadata pipeline itself and natural-language search run on AWS Lambda and need no VPC.
:::

**Subnet sizing guidance:**

| Feature                   | IPs per subnet                     |
| ------------------------- | ---------------------------------- |
| ALB                       | Up to 8 (scales during runtime)    |
| Container-based pipelines | ~2 per active workflow execution   |
| Lambda functions in VPC   | 1 per deployed function per subnet |
| VPC interface endpoints   | 1 per endpoint per subnet          |

A minimum of 128 IPv4 addresses per subnet is recommended.

### Encryption

| Option                         | Configuration                        | Notes                                                                                                                                                 |
| ------------------------------ | ------------------------------------ | ----------------------------------------------------------------------------------------------------------------------------------------------------- |
| **AWS-managed keys** (default) | `useKmsCmkEncryption.enabled: false` | Uses default or AWS-managed encryption for Amazon S3, Amazon DynamoDB, Amazon SQS, and Amazon SNS.                                                    |
| **Customer-managed KMS key**   | `useKmsCmkEncryption.enabled: true`  | VAMS creates a customer-managed AWS KMS key and applies it to all storage resources. Optionally import an existing key with `optionalExternalCmkArn`. |

### Deployments sharing an account and Region

VAMS AWS Lambda functions read their resource names from AWS Systems Manager Parameter Store when they start, and Parameter Store throughput is shared by every application in an account and Region. Several deployments in one account and Region share that throughput; see [Requests time out or workflow runs fail after an idle period](../troubleshooting/common-issues.md#requests-time-out-or-workflow-runs-fail-after-an-idle-period) for the symptoms and the higher-throughput setting.
