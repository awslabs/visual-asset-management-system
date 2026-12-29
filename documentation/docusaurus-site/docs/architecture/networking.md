# Network Architecture

VAMS supports multiple network deployment configurations to accommodate commercial AWS, AWS GovCloud, and the AWS European Sovereign Cloud. This page describes the network topology for each deployment mode, VPC configuration options, VPC endpoints, and subnet architecture.

## Deployment Modes

### Amazon CloudFront Deployment (Commercial AWS)

The default deployment mode uses Amazon CloudFront as the global content delivery network for both the web application and API requests.

```mermaid
graph LR
    subgraph Internet
        USER["Users"]
    end

    subgraph AWS Cloud
        CF["Amazon CloudFront<br/>Distribution"]
        WAFCF["AWS WAF<br/>(CLOUDFRONT scope, us-east-1)"]
        WAFR["AWS WAF<br/>(REGIONAL scope)"]
        S3W["Amazon S3<br/>(Web App Bucket)"]
        APIGW["Amazon API Gateway<br/>REST API (v1)"]
        AUTH["Custom Lambda<br/>Authorizer"]
        HANDLERS["Lambda Handlers"]
    end

    USER -->|HTTPS| CF
    WAFCF -.->|Protects| CF
    WAFR -.->|Protects| APIGW
    CF -->|Static Assets| S3W
    CF -->|API Requests| APIGW
    APIGW --> AUTH
    AUTH --> HANDLERS
```

![CloudFront Network Architecture](/img/web_app_network_cf.jpeg)

In this mode:

-   Amazon CloudFront serves the React web application from an Amazon S3 origin bucket
-   CloudFront forwards `/api/amplify-config` and `/api/version` to the REST API with an originPath of `/api` (the REST API stage), and every other `/api/*` path to the stage without an origin path, so `https://{web-domain}/api/{route}` reaches the same route as the stage-inclusive invoke URL; the web application reads the API base URL from `/api/amplify-config` and sends its API requests to that base URL (see [Stage Path Fronting](#stage-path-fronting))
-   When AWS WAF is enabled, a `CLOUDFRONT`-scoped Web ACL (deployed in `us-east-1`) protects the distribution, and a separate regional Web ACL protects the API Gateway stage (see [WAF Protection Scope](#waf-protection-scope))
-   Custom domain names are supported via `useCloudFront.customDomain` configuration with an AWS Certificate Manager certificate and optional Amazon Route 53 hosted zone
-   The REST API can also be served on a custom domain name of its own through `app.api.apiGatewayRest.customDomain` (see [Stage Path Fronting](#stage-path-fronting))
-   The API endpoint type is configurable: `REGIONAL` (default, public; not routed through any VPC endpoint) or `PRIVATE` (VPC interface endpoint only, incompatible with CloudFront)

### Application Load Balancer Deployment (GovCloud / ALB Mode)

For AWS GovCloud or environments requiring an Application Load Balancer, VAMS deploys an ALB as the entry point.

```mermaid
graph LR
    subgraph Network
        USER["Users"]
    end

    subgraph AWS Cloud - VPC
        ALB["Application Load<br/>Balancer"]
        WAF["AWS WAF<br/>(Optional, Regional)"]
        S3W["Amazon S3<br/>(Web App Bucket)"]
        APIGW["Amazon API Gateway<br/>REST API (v1)"]
        AUTH["Custom Lambda<br/>Authorizer"]
        HANDLERS["Lambda Handlers<br/>(VPC Isolated Subnets)"]
    end

    USER -->|HTTPS| ALB
    WAF -.->|Protects| ALB
    WAF -.->|Protects| APIGW
    ALB -->|Static Assets| S3W
    ALB -.->|API Redirect| APIGW
    APIGW --> AUTH
    AUTH --> HANDLERS
```

![ALB Network Architecture](/img/web_app_network_alb.jpeg)

In this mode:

-   An Application Load Balancer serves the web application and redirects API requests to the REST API stage
-   The ALB requires a domain host name and an AWS Certificate Manager certificate ARN
-   The ALB answers `/api/*` and `/secure-config*` paths with a temporary (302) redirect to the same REST API stage URL that the CloudFront behaviors reach (see [Stage Path Fronting](#stage-path-fronting)); it forwards no API request
-   The ALB can be deployed in public subnets (`useAlb.usePublicSubnet = true`) or isolated subnets (`useAlb.usePublicSubnet = false`)
-   When AWS WAF is enabled, a single regional Web ACL protects both the ALB and the API Gateway stage
-   VPC is required (`useGlobalVpc.enabled = true`)
-   A dedicated Amazon S3 interface VPC endpoint forwards static web file requests from the ALB to the Amazon S3 web-app bucket (see [ALB Amazon S3 interface endpoint](#vpc-endpoints))
-   The API endpoint type is configurable: `REGIONAL` (public; not routed through any VPC endpoint) or `PRIVATE` (VPC interface endpoint only)

### VPC-Isolated Deployment (GovCloud)

For restricted environments, GovCloud and AWS European Sovereign Cloud deployments can use full VPC isolation with all AWS service access routed through VPC endpoints and no internet egress. This full-isolation topology applies when `useGlobalVpc.useForAllLambdas` is `true`, which places the VAMS Lambda functions that serve requests and run pipelines inside the VPC (the functions that stay outside are listed after this paragraph). The GovCloud and European Sovereign Cloud templates set `useForAllLambdas` to `false` by default — only the Lambda functions that require the VPC run inside it — and you set it to `true` when stricter network isolation is needed or the Lambda functions must reach specific VPC network components.

With `useForAllLambdas` set to `true`, these functions stay outside the VPC:

-   The Amazon Cognito pre-token-generation Lambda function, which Amazon Cognito invokes.
-   The two anonymous API Lambda functions, `amplify-config` and `version`.
-   The origin-verify secret rotation Lambda function (CloudFront topology).
-   The `WebAppGetVpcEndpointIps` lookup function (Application Load Balancer topology).
-   The deploy-time functions that seed the asset bucket table, decide whether to reuse the API Gateway account CloudWatch role, and populate the Physna add-on and NVIDIA Hugging Face token secrets; and the AWS CDK-managed helper functions that run only while AWS CloudFormation creates or updates the stack (custom resource and provider framework handlers, bucket deployment, bucket notification, and auto-delete handlers).
-   For each pipeline built with AWS CodeBuild (`useCodeBuild`), the functions that start the build and wait for it to finish.
-   The OpenSearch Serverless schema-deploy function, unless the collection is private and the function reaches it through a VPC endpoint (see [OpenSearch Serverless Interface Endpoint](#opensearch-serverless-interface-endpoint)).

```mermaid
graph TD
    subgraph VPC
        subgraph Public Subnets
            ALB["Application Load Balancer"]
        end
        subgraph Isolated Subnets
            HANDLERS["Lambda Handlers"]
            VPCE["VPC Endpoints"]
        end
        subgraph Private Subnets
            BATCH["AWS Batch<br/>(Pipeline Compute)"]
        end
    end

    subgraph AWS Services via VPC Endpoints
        S3["Amazon S3"]
        DDB["Amazon DynamoDB"]
        SQS["Amazon SQS"]
        SNS["Amazon SNS"]
        STS["AWS STS"]
        SSM["AWS Systems Manager"]
        CW["Amazon CloudWatch"]
        SFN["AWS Step Functions"]
        APIGW["Amazon API Gateway"]
        LAMBDA["AWS Lambda"]
    end

    ALB --> HANDLERS
    HANDLERS --> VPCE
    VPCE --> S3
    VPCE --> DDB
    VPCE --> SQS
    VPCE --> SNS
    VPCE --> STS
    VPCE --> SSM
    VPCE --> CW
    VPCE --> SFN
    VPCE --> APIGW
    VPCE --> LAMBDA
    BATCH --> VPCE
```

## REST API Endpoint Types and Access Control

VAMS uses an Amazon API Gateway REST API with configurable endpoint types that control network access to the backend.

### Endpoint Type Configuration

| Endpoint Type | Configuration                         | Network Access                                                                                                                                                                                                         | Compatible Distributions  |
| ------------- | ------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------- |
| `REGIONAL`    | `app.api.apiGatewayRest.endpointType` | Publicly addressable. Does not route through any VPC endpoint, even when a VPC and its endpoints are enabled.                                                                                                          | CloudFront or ALB         |
| `PRIVATE`     | `app.api.apiGatewayRest.endpointType` | Reachable only through an execute-api VPC interface endpoint. Requires `useGlobalVpc.enabled` and either `useGlobalVpc.addVpcEndpoints = true` (VAMS creates the endpoint) or `optionalExternalPrivateApigVPCEId` set. | ALB only (not CloudFront) |

:::warning[PRIVATE endpoint constraints]
A `PRIVATE` API endpoint is incompatible with Amazon CloudFront, which cannot reach a private API. When deploying with `endpointType: "PRIVATE"`, you must front it with the ALB (`useCloudFront.enabled = false`, `useAlb.enabled = true`), and that ALB must run in isolated (non-public) subnets (`useAlb.usePublicSubnet = false`) — a public-subnet ALB would expose an internet-facing path to the private API. Configuration validation enforces `useGlobalVpc.enabled = true`, the ALB requirements, and that an execute-api endpoint is available — either created by VAMS (`useGlobalVpc.addVpcEndpoints = true`) or supplied through `app.api.apiGatewayRest.optionalExternalPrivateApigVPCEId`.
:::

### Stage Path Fronting

The REST API deployment stage is named `api` (a fixed internal value, not a configuration option). Every route is served under that stage, so the stage-inclusive invoke URL, `https://{restApiId}.execute-api.{region}.amazonaws.com/api`, is the base of every API path. Each front maps the web application's `/api/*` paths onto the stage:

-   **CloudFront**: Two behaviors forward the exact paths `/api/amplify-config` and `/api/version` with `originPath: "/api"`, which CloudFront prepends to the request path, so `https://{web-domain}/api/version` reaches `https://{restApiId}.execute-api.{region}.amazonaws.com/api/api/version`: the `/api/version` route of the `api` stage. A third behavior, `/api/*`, forwards every other path with no origin path, so `https://{web-domain}/api/database/{databaseId}/assets` reaches `.../api/database/{databaseId}/assets`: the `/database/{databaseId}/assets` route of the stage. CloudFront evaluates the two exact paths before `/api/*`. The `/api/*` behavior uses the managed `CachingDisabled` cache policy and the managed `AllViewerExceptHostHeader` origin request policy, so CloudFront caches no API response and forwards every viewer header except `Host`, every cookie, every query string and the request body. Its origin response timeout is one second above `app.api.apiGatewayRest.apiGatewayTimeoutTime`, so Amazon API Gateway answers a timed-out integration before CloudFront does, capped at 60 seconds to stay within the default CloudFront origin response timeout quota.
-   **ALB**: Two listener rules answer `/api/*` paths with a temporary (302) redirect to the stage URL that CloudFront forwards the same path to. The first matches the exact paths `/api/amplify-config` and `/api/version` and prepends the stage, so `https://{web-domain}/api/version` redirects to `https://{restApiId}.execute-api.{region}.amazonaws.com/api/api/version`. The second matches every other `/api/*` path and keeps it, so `https://{web-domain}/api/database/{databaseId}/assets` redirects to `.../api/database/{databaseId}/assets`. The listener evaluates the exact paths first and both rules before the rules that serve the web application, so an API path that contains a dot is not served from Amazon S3. A third rule redirects `/secure-config*` to the stage's `/secure-config` route. `/api` itself and paths such as `/apifoo` are not API paths, and the listener answers them like any other web application path. The redirect keeps the query string. A client that follows it sends a `POST` again as a `GET` without its body, and a browser drops the `Authorization` header when it follows a redirect to another origin, so authenticated and non-`GET` requests go to the base URL that `/api/amplify-config` returns. The ALB forwards no request to API Gateway.
-   **API custom domain** (optional, `app.api.apiGatewayRest.customDomain`): A Regional API Gateway custom domain name maps the base path `api` to the `api` stage, so `https://{api-domain}/api/{route}` reaches the same route as the invoke URL, and the two unauthenticated routes are at `https://{api-domain}/api/api/version` and `https://{api-domain}/api/api/amplify-config`. The execute-api endpoint stays enabled alongside it. API Gateway hands a request made through the custom domain to the Lambda functions with the base path still in its path, and VAMS removes it, so the API handlers and the authorizer see the same stage-relative route path on every host.

Only the two unauthenticated routes, `/api/amplify-config` and `/api/version`, are registered under the stage's own `/api/` path. Synthesis fails for any other route registered with that prefix, because the CloudFront `/api/*` behavior and the ALB `/api/*` redirect pass its web path to the stage without adding the prefix. Through the ALB, the exact-path redirect reaches those two routes, the `/api/*` redirect every other route, and the `/secure-config*` redirect the stage's `/secure-config` route.

The web application, the VamsCLI and the VAMS MCP server read the API base URL from `/api/amplify-config` and send every API request to it. The function returns the stage's invoke URL (`https://{restApiId}.execute-api.{region}.amazonaws.com/api/`), or `https://{api-domain}/api/` when the API custom domain is enabled. With the API custom domain enabled, the web application's Content Security Policy allows both the custom domain and the execute-api host, and the web application picks up the custom domain at its next sign-in; a VamsCLI profile picks it up when `vamscli setup` is run again. The stage name is shared with the VamsCLI endpoint constants, so it is fixed in the codebase rather than configurable.

### WAF Protection Scope

When AWS WAF is enabled (`app.useWaf = true`), VAMS always creates a **regional** Web ACL in the deployment Region and associates it with the API Gateway stage — for both `REGIONAL` and `PRIVATE` endpoint types. The API's `execute-api` endpoint stays directly reachable in every fronting configuration (CloudFront forwards `/api/*` to the stage, the ALB redirects `/api/*` to it, and the API custom domain maps to it), so protecting the API stage itself closes a path that fronting alone does not cover. Because the regional Web ACL is associated with the stage, it also filters every request that arrives through the API custom domain.

The web distribution determines whether a second Web ACL is also created:

-   **CloudFront deployment**: A `CLOUDFRONT`-scoped Web ACL (deployed in `us-east-1`) protects the distribution, **and** the regional Web ACL protects the API Gateway stage. Two Web ACLs are required because AWS WAF does not allow a CloudFront-associated Web ACL to be shared with any other resource type, and API Gateway requires a regional-scoped Web ACL in the deployment Region. This holds even when the deployment Region is `us-east-1`.
-   **ALB deployment (without CloudFront)**: A single regional Web ACL protects both the REST API stage and the ALB.
-   **No CloudFront or ALB**: The regional Web ACL protects the API Gateway stage.

A request forwarded through the CloudFront `/api/*` behavior passes both Web ACLs: the `CLOUDFRONT`-scoped Web ACL observes the viewer's address, and the regional Web ACL observes the CloudFront edge address that forwarded the request. CloudFront adds the deployment's origin verification header (`x-vams-origin-verify`, an AWS Secrets Manager value rotated every 45 days) to every request it forwards to the API, and the regional rate-based rule counts only requests that do not carry a valid value. Requests through CloudFront are therefore rate-limited by the `CLOUDFRONT`-scoped Web ACL per viewer address, and requests sent directly to the `execute-api` endpoint or the API custom domain by the regional Web ACL. The REST authorizer reads the same header when it resolves the client address.

Both Web ACLs (when two exist) are built from the same `config/policy/wafPolicyConfig.json` rule policy. This ensures every request is filtered by WAF at the entry point, whether it arrives through CloudFront, through the ALB, or directly against the API Gateway endpoint. Within that policy, the AWS Common Rule Set runs ten rules in count (non-blocking) mode through per-rule `ruleActionOverrides` entries, each matching an ordinary VAMS request shape the backend already validates: `SizeRestrictions_BODY` (request bodies up to the API Gateway REST maximum of 10 MB, such as multi-part upload requests), `SizeRestrictions_QUERYSTRING` (long query strings — the SuperSplat viewer passes a presigned Amazon S3 URL in a `?load=` parameter, which exceeds the rule's 2048-byte threshold), `SizeRestrictions_URIPATH` (URL-encoded asset file keys over 1024 bytes on the file stream routes), `RestrictedExtensions_URIPATH` and `RestrictedExtensions_QUERYARGUMENTS` (file names with configuration-style extensions such as `.log` or `.ini` that the backend upload blocklist admits), `GenericLFI_URIPATH`, `GenericLFI_QUERYARGUMENTS`, and `GenericLFI_BODY` (encoded `../` sequences, which every backend path validator rejects), and `GenericRFI_QUERYARGUMENTS` and `GenericRFI_BODY` (URLs that name an IPv4 address in metadata values or search strings, which the backend stores as data and never fetches). The rest of the managed rules continue to block. The per-rule rationale is in the [configuration reference](../deployment/configuration-reference.md#waf-rule-policy-configpolicywafpolicyconfigjson).

## VPC Configuration Options

VAMS supports three VPC modes:

| Mode                    | Configuration                                             | Description                                               |
| ----------------------- | --------------------------------------------------------- | --------------------------------------------------------- |
| **No VPC**              | `useGlobalVpc.enabled = false`                            | Default for commercial. Lambda functions run outside VPC. |
| **VAMS-Managed VPC**    | `useGlobalVpc.enabled = true`, no `optionalExternalVpcId` | VAMS creates a new VPC with configured CIDR range.        |
| **External VPC Import** | `useGlobalVpc.enabled = true` + `optionalExternalVpcId`   | VAMS imports an existing VPC and specified subnets.       |

### VAMS-Managed VPC Configuration

When VAMS creates its own VPC, the following subnet types are provisioned. The usable address counts exclude the 5 addresses AWS reserves in every subnet, and [CIDR and IP Address Planning](#cidr-and-ip-address-planning) gives the VPC range each combination of subnet types needs.

| Subnet Type                         | Default CIDR Mask    | Setting                               | Purpose                                       | Always Created |
| ----------------------------------- | -------------------- | ------------------------------------- | --------------------------------------------- | -------------- |
| **Isolated** (`PRIVATE_ISOLATED`)   | /23 (507 usable IPs) | `useGlobalVpc.isolatedSubnetCidrMask` | Lambda functions, VPC endpoints               | Yes            |
| **Private** (`PRIVATE_WITH_EGRESS`) | /26 (59 usable IPs)  | `useGlobalVpc.privateSubnetCidrMask`  | Pipeline compute (AWS Batch with NAT Gateway) | Conditional    |
| **Public**                          | /26 (59 usable IPs)  | `useGlobalVpc.publicSubnetCidrMask`   | ALB, pipeline compute requiring internet      | Conditional    |

Each mask is a whole number from 16 to 28 and is the same for every Availability Zone. A key that is left out keeps its default, and the VPC then synthesizes exactly the subnets it did before the settings existed. The masks apply to a VPC that VAMS creates; combining a non-default mask with an imported VPC (`optionalExternalVpcId`) is rejected. [Sizing the VAMS-Managed VPC](#sizing-the-vams-managed-vpc) gives recommended masks and the `vpcCidrRange` each needs.

Private and public subnets are created when any of the following are enabled:

-   ALB with public subnet (`useAlb.usePublicSubnet`)
-   RapidPipeline ECS or EKS
-   ModelOps pipeline
-   Splat Toolbox pipeline
-   Isaac Lab Training pipeline
-   NVIDIA Cosmos pipeline (Predict, Reason, or Transfer)
-   NVIDIA Cosmos 3 pipeline
-   NVIDIA Gr00t pipeline
-   Image to 3D pipeline
-   GenAI CAD STEP agent pipeline on its `fargate` runtime (the `agentcore` runtime runs outside the VPC)
-   An add-on configured to place its functions in private subnets (the add-on's own pages name the setting)

The AWS Batch pipelines that run in the isolated subnets — the 3D Basic Conversion AWS Batch tier, Coordinate Transform, COG Conversion, Potree Point Cloud Viewer, 3D Preview Thumbnail and Media Preview Thumbnail, the SYSTEM GenAI metadata pipeline's AWS Fargate renderer, Video SOP/BOM Extraction, and the Zip Archive pipeline of Download as Zip — add neither subnet type and no NAT gateway.

### Availability Zone Configuration

VAMS provisions a fixed number of Availability Zones for every subnet type it creates. The isolated subnets are always created across this AZ count, and the conditional private and public subnets (when created) use the same count. Keeping the AZ count stable across feature toggles avoids subnet add/remove churn between deployments.

| Condition                               | AZ Count                                    |
| --------------------------------------- | ------------------------------------------- |
| Amazon OpenSearch Service (Provisioned) | `availabilityZoneCount` (2 or 3, default 2) |
| All other configurations (baseline)     | 2 AZs                                       |

When Amazon OpenSearch Service (Provisioned) is enabled, the AZ count follows `openSearch.useProvisioned.availabilityZoneCount` (`2` or `3`, default `2`), with one data node per zone. At `2` the domain runs zone-aware **without** Standby (two data nodes, single index copy). At `3` the domain runs as **Multi-AZ with Standby** (three data nodes, and the asset/file indexes are created with two replicas so each has three copies, which Standby requires). Set it to `2` for Regions or partitions that expose only two Availability Zones, such as the AWS European Sovereign Cloud Region `eusc-de-east-1`; the configuration validation rejects an `availabilityZoneCount` greater than `2` for that Region.

:::warning[Enabling Standby on an existing domain]
Multi-AZ with Standby requires every index to have copies in a multiple of three. VAMS creates the indexes with the correct replica count for the chosen Availability Zone count, but a **3-AZ Standby domain must be created fresh** — switching an existing 2-AZ (single-copy) domain to `availabilityZoneCount: 3` in place is rejected by Amazon OpenSearch Service, because the domain configuration is validated against the existing indexes before their replica count can change. To move an existing domain to 3-AZ Standby, deploy with OpenSearch disabled to remove the domain, then re-enable it with `availabilityZoneCount: 3` to create a fresh domain, and run the reindex tool to repopulate it.
:::

The number of primary shards per index is set by `openSearch.useProvisioned.numberOfShards` (default `1`). As a sizing guideline, an index expected to exceed roughly 60 GB — about 3 million asset or file records for VAMS — should use more than one shard. Like the replica count, the shard count is fixed at index creation: changing it requires re-creating the index (disable and re-enable OpenSearch, then reindex); existing indexes are not re-sharded in place.

### External VPC Import

When importing an existing VPC, subnet IDs must be provided for each subnet type. The free addresses each subnet needs are given in [CIDR and IP Address Planning](#existing-vpc-deployments).

| Configuration                       | Description                         |
| ----------------------------------- | ----------------------------------- |
| `optionalExternalVpcId`             | VPC ID to import                    |
| `optionalExternalIsolatedSubnetIds` | Comma-separated isolated subnet IDs |
| `optionalExternalPrivateSubnetIds`  | Comma-separated private subnet IDs  |
| `optionalExternalPublicSubnetIds`   | Comma-separated public subnet IDs   |

:::warning[Context Loading: a first synth with the flag on, then off]
When you import a VPC, the first synth or deploy must run once with `loadContextIgnoreVPCStacks` set to `true` (the `--context loadContextIgnoreVPCStacks=true` option, or `env.loadContextIgnoreVPCStacks: true` in `config.json`). That run stores the VPC and subnet lookups in the CDK context. Every later synth and deploy runs with the flag `false` (or unset). A plain deploy without the first run fails with `Existing Isolated Subnet ID ... provided does not exist in the provided VPC`, because the subnet lookup has no stored data to read. The steps are in [Deploy the solution](../deployment/deploy-the-solution.md#step-7-import-an-external-vpc-conditional).
:::

## CIDR and IP Address Planning

This section sizes the IP address space of the VPC that VAMS creates, and the free addresses that the subnets of an imported VPC need. Every figure comes from the infrastructure code and from the AWS documentation named with it; where an amount depends on the internals of an AWS managed service, the section says so and links to the AWS page.

A VPC is optional in the commercial partition. With `app.useGlobalVpc.enabled = false` (the default for the commercial template) no VAMS resource is attached to a VPC and nothing on this page applies. AWS GovCloud (US) and the AWS European Sovereign Cloud require the VPC: with `app.govCloud.enabled`, which both of their templates set, configuration validation rejects `useGlobalVpc.enabled = false`. The features that need a VPC are listed by `getConfig()` in `infra/config/config.ts`; the [VPC resource usage table](../deployment/configuration-reference.md#vpc-resource-usage-by-feature) in the configuration reference gives the figures for each of them.

### Planning Assumptions

| Assumption                         | Value used                                                                                                                                                                                                                                                                    |
| ---------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Availability Zones                 | 2, or `openSearch.useProvisioned.availabilityZoneCount` (2 or 3) when Amazon OpenSearch Service (Provisioned) is on. See [Availability Zone Configuration](#availability-zone-configuration).                                                                                 |
| Subnet sizes in a VAMS-created VPC | Isolated /23 (507 usable addresses), private /26 (59 usable), public /26 (59 usable) by default. The masks are set with `useGlobalVpc.isolatedSubnetCidrMask`, `privateSubnetCidrMask` and `publicSubnetCidrMask` and do not follow `vpcCidrRange`.                           |
| Reserved addresses                 | AWS reserves 5 addresses in every subnet ([subnet CIDR blocks](https://docs.aws.amazon.com/vpc/latest/userguide/subnet-sizing.html)). Each figure below is added to those 5 when a subnet is sized.                                                                           |
| Unit                               | Addresses of one subnet, that is, per Availability Zone. An interface endpoint, a NAT gateway, an AWS Lambda function in the VPC and an Amazon EFS mount target each take one address in each subnet they use.                                                                |
| Low-end                            | The addresses the enabled option takes at its configured or built-in maximum, spread evenly across the Availability Zones.                                                                                                                                                    |
| High-end (the one buffer rule)     | Twice the low-end figure. The buffer covers the replacement of an interface endpoint, a compute environment or an Amazon OpenSearch Service node during an upgrade (the old and the new resource hold addresses at the same time) and an uneven spread of tasks across zones. |

The 256 vCPU maximum of the isolated AWS Fargate environments, and of an add-on environment that sets none, is the default of the AWS CDK library, because VAMS sets no `maxvCpus` there; a CDK upgrade can change those task counts, so reassess these figures when the library is upgraded.

The totals add the figures of every enabled option and the 5 reserved addresses. A task or an instance that cannot get an address does not start, so a subnet that is too small limits the concurrency of a pipeline while the deployment succeeds.

### IP Addresses by Option

All figures are per Availability Zone subnet for a deployment of 2 zones. An option that is not listed (for example, a change to a pipeline's model list) takes no address.

#### Core and Search

| Option                                                                                                                                      | Needs a VPC | Subnet group                                      | Low-end | High-end | Basis                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                     |
| ------------------------------------------------------------------------------------------------------------------------------------------- | ----------- | ------------------------------------------------- | ------- | -------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Common interface endpoints (`useGlobalVpc.addVpcEndpoints = true`)                                                                          | Yes         | Isolated                                          | 9       | 18       | One endpoint ENI per subnet for AWS Systems Manager, AWS Lambda, AWS STS, Amazon CloudWatch Logs, AWS Step Functions, Amazon SNS, Amazon SQS, Amazon EventBridge and AWS Secrets Manager. `addVpcEndpoints = false` creates none; the operator-managed endpoints then take the addresses.                                                                                                                                                                                                                                                                                 |
| AWS KMS endpoint (`useKmsCmkEncryption.enabled`)                                                                                            | Yes         | Isolated                                          | 1       | 2        | One endpoint. A second endpoint (`kms-fips`) is added with `useFips`, so 2 and 4.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                         |
| Execute-API endpoint (`api.apiGatewayRest.endpointType = "PRIVATE"`)                                                                        | Yes         | Isolated                                          | 1       | 2        | One endpoint, created only for a private REST API with `addVpcEndpoints`.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                 |
| Cross-Region Amazon S3 endpoint (`addCrossRegionS3Endpoints`)                                                                               | Yes         | Isolated                                          | 1       | 2        | One endpoint for each Region that holds an external asset bucket outside the deployment Region. Commercial partition only: elsewhere configuration validation rejects `true` when such a bucket is configured, so set `false` and provide the network path to Amazon S3 yourself.                                                                                                                                                                                                                                                                                         |
| All Lambda functions in the VPC (`useGlobalVpc.useForAllLambdas`)                                                                           | Yes         | Isolated                                          | 87      | 174      | Lambda keeps one Hyperplane ENI for each distinct subnet and security group pairing ([AWS Lambda VPC networking](https://docs.aws.amazon.com/lambda/latest/dg/configuration-vpc.html)). With `useForAllLambdas` on and a private Serverless collection, the otherwise default configuration places 101 functions in the VPC, which use 87 distinct security groups. Every pairing figure on this page counts the distinct security groups of the synthesized templates in each subnet, and a security group of the same name in another nested stack is a separate group. |
| Search Lambda functions in the VPC (provisioned OpenSearch or a private Serverless collection, `useForAllLambdas` off)                      | Yes         | Isolated                                          | 9       | 18       | Nine search, indexing and vector search functions, each with its own security group. Already counted in the 87 above when `useForAllLambdas` is on.                                                                                                                                                                                                                                                                                                                                                                                                                       |
| Amazon Bedrock Runtime endpoint (vector search with in-VPC search functions, or `useForAllLambdas` with the SYSTEM GenAI metadata pipeline) | Yes         | Isolated                                          | 1       | 2        | One endpoint, shared by every caller in the VPC. The Video SOP/BOM pipeline also creates it.                                                                                                                                                                                                                                                                                                                                                                                                                                                                              |
| Private Amazon OpenSearch Serverless collection (`openSearch.useServerless.allowPublic = false`)                                            | Yes         | Isolated                                          | 1       | 2        | One `aoss-data` interface endpoint across 2 zones. Not available in the AWS European Sovereign Cloud, where configuration validation rejects Amazon OpenSearch Serverless (use Amazon OpenSearch Service (Provisioned)); in AWS GovCloud (US) `openSearch.useServerless.nextGen` must be `false`.                                                                                                                                                                                                                                                                         |
| Amazon OpenSearch Service (Provisioned) (`openSearch.useProvisioned`)                                                                       | Yes         | Isolated                                          | 3       | 6        | AWS reserves 3 × the number of data nodes per zone in each subnet ([AWS documentation](https://docs.aws.amazon.com/opensearch-service/latest/developerguide/vpc.html#reserving-ip-vpc-endpoints)). VAMS runs one data node per zone. The same figure applies with 3 zones.                                                                                                                                                                                                                                                                                                |
| Application Load Balancer (`useAlb`)                                                                                                        | Yes         | Public, or isolated for an internal load balancer | 9       | 18       | AWS requires 8 free addresses and a /27 or larger subnet for each load balancer zone ([AWS documentation](https://docs.aws.amazon.com/elasticloadbalancing/latest/application/application-load-balancers.html)), plus 1 for the Amazon S3 interface endpoint (`addAlbS3SpecialVpcEndpoint`).                                                                                                                                                                                                                                                                              |
| NAT gateway (created with the private subnet group)                                                                                         | Yes         | Public                                            | 1       | 2        | One gateway for each zone. Present whenever the VPC builder creates private subnets.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                      |
| AWS Deadline Cloud endpoint (`deadlineCloudExecutionTypeEnabled` with `useForAllLambdas`)                                                   | Yes         | Isolated                                          | 1       | 2        | One `deadline.management` endpoint. Commercial partition only, as AWS Deadline Cloud is.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                  |
| Amazon Bedrock AgentCore endpoint (`useGenAiCadStepAgent` with `runtime: "agentcore"` and `useForAllLambdas`)                               | Yes         | Isolated                                          | 1       | 2        | One `bedrock-agentcore` endpoint, which the CAD STEP agent's invoke function calls from the isolated subnets. Commercial partition only, as the `agentcore` runtime is.                                                                                                                                                                                                                                                                                                                                                                                                   |

#### Pipelines on AWS Fargate in the Isolated Subnets

Each AWS Fargate task takes one network interface ([Fargate task networking](https://docs.aws.amazon.com/AmazonECS/latest/developerguide/fargate-task-networking.html)). The number of tasks that run at once is the compute environment's `maxvCpus` divided by the vCPUs of one job. Low-end figures are half the task count (2 zones); the table gives the task count for the whole environment.

| Option                                                                                | Needs a VPC | Tasks at maximum | Low-end | High-end | Basis                                                                                                                                                                                                                                                                 |
| ------------------------------------------------------------------------------------- | ----------- | ---------------- | ------- | -------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| 3D Basic Conversion, AWS Batch tier (`useConversion3dBasic.batchTier`)                | Yes         | 32               | 16      | 32       | 128 vCPU environment, 4 vCPU jobs.                                                                                                                                                                                                                                    |
| 3D Preview Thumbnail and Media Previews (`usePreview3dThumbnail`, `useMediaPreviews`) | Yes         | 64               | 32      | 64       | One shared 256 vCPU environment, 4 vCPU jobs on the standard tier (`computeTiers.standard.vcpu`); the large tier runs 16 vCPU jobs, so it holds fewer tasks.                                                                                                          |
| SYSTEM GenAI metadata, Fargate renderer (`useSystemGenAiMetadata.useFargateRenderer`) | Yes         | 16               | 8       | 16       | 256 vCPU environment, 16 vCPU jobs.                                                                                                                                                                                                                                   |
| Point cloud Potree viewer (`usePreviewPcPotreeViewer`)                                | Yes         | 32               | 16      | 32       | Two environments (PDAL and Potree) of 256 vCPU with 16 vCPU jobs.                                                                                                                                                                                                     |
| Point cloud coordinate transform (`useConversionCoordinateTransform`)                 | Yes         | 16               | 8       | 16       | 256 vCPU environment, 16 vCPU jobs.                                                                                                                                                                                                                                   |
| TIF to COG conversion (`useCogConversion`)                                            | Yes         | 32               | 16      | 32       | 256 vCPU environment, 8 vCPU jobs.                                                                                                                                                                                                                                    |
| Video SOP/BOM extraction (`useGenAiVideoSopBom`)                                      | Yes         | 64               | 32      | 64       | 256 vCPU environment, 4 vCPU jobs. Also creates the Amazon Transcribe and Amazon Bedrock Runtime endpoints (1 address each).                                                                                                                                          |
| Download as Zip (`useZipDownloads`)                                                   | Yes         | 16               | 8       | 16       | 256 vCPU environment; `computeVcpu` 16 (default) gives 16 tasks, 8 gives 32 and 4 gives 64.                                                                                                                                                                           |
| Shared AWS Batch endpoints (any pipeline above, or any other container pipeline)      | Yes         | None             | 3       | 6        | AWS Batch, Amazon ECR API and Amazon ECR Docker endpoints. Amazon EFS (1 more) and Amazon ECS (private subnets) are listed with the pipelines that need them.                                                                                                         |
| Lambda functions of these pipelines with `useForAllLambdas`                           | Yes         | None             | 23      | 46       | The isolated-subnet Fargate pipelines (every option in this table) add 23 distinct subnet and security group pairings to the default configuration, all in the isolated subnets. The pipelines of the private subnets add their own pairings, counted in their table. |

#### Pipelines on GPU Instances and Amazon ECS in the Private Subnets

An Amazon EC2 instance of an AWS Batch compute environment takes one network interface (the VAMS launch templates define no additional or EFA interfaces). The instance count at maximum is the environment's `maxvCpus` divided by the vCPUs of the smallest instance type the environment allows. The GPU environments allow twice the `maxVCpus` of the model configuration as headroom.

| Option                                                                                                                                                                                                 | Needs a VPC | Instances or tasks at maximum                | Low-end                 | High-end | Basis                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                |
| ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ | ----------- | -------------------------------------------- | ----------------------- | -------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Gaussian splatting (`useSplatToolbox`)                                                                                                                                                                 | Yes         | 4                                            | 2                       | 4        | 64 vCPU environment, `g5.4xlarge` (16 vCPU) smallest.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                |
| NVIDIA Cosmos Predict 2B and Cosmos Reason, each environment (`useNvidiaCosmos`; the two 2B Predict models share one, the two Reason models another)                                                   | Yes         | 8                                            | 4                       | 8        | 384 vCPU environment (`maxVCpus` 192 × 2), 48 vCPU smallest instance.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                |
| NVIDIA Cosmos Predict 14B (`modelsPredict.text2world14B_v2`, `video2world14B_v2`, one shared environment)                                                                                              | Yes         | 2                                            | 1                       | 2        | 384 vCPU environment; the default instance types (`g6e.48xlarge`, `p5.48xlarge`) are all 192 vCPU.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                   |
| NVIDIA Cosmos Transfer (`useNvidiaCosmos.modelsTransfer`)                                                                                                                                              | Yes         | 2                                            | 1                       | 2        | 384 vCPU environment, 192 vCPU smallest instance.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                    |
| NVIDIA FoundationFlow (`useNvidiaFoundationFlow`)                                                                                                                                                      | Yes         | 16                                           | 8                       | 16       | 64 vCPU environment (`maxVCpus` 32 × 2), `g6e.xlarge` (4 vCPU) smallest default type. Not part of the Full profile below.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                            |
| NVIDIA Cosmos 3 Nano (`useNvidiaCosmos3.modelsOmni.nano16B`)                                                                                                                                           | Yes         | 8                                            | 4                       | 8        | 384 vCPU environment, 48 vCPU smallest instance.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                     |
| NVIDIA Cosmos 3 Super (the `super*64B` models of `modelsOmni`, one shared environment)                                                                                                                 | Yes         | 2                                            | 1                       | 2        | 384 vCPU environment that allows only the instance types every enabled Super model allows: `p5.48xlarge` and `p5e.48xlarge` (192 vCPU) by default. With `superText2Image64B` off, the defaults also allow `p4de.24xlarge` (96 vCPU): 4 instances, 2 per zone.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                        |
| NVIDIA Gr00t fine-tuning (`useNvidiaGr00t`)                                                                                                                                                            | Yes         | 24                                           | 12                      | 24       | 384 vCPU environment, `g6e.4xlarge` (16 vCPU) smallest.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                              |
| Image to 3D (`useImageTo3d`)                                                                                                                                                                           | Yes         | 12, and 24 more with the Blender agent model | 6 (+12)                 | 12 (+24) | 48 vCPU GPU environment (`maxVCpus`), `g6e.xlarge` (4 vCPU) smallest. Enabling `models.blenderagent` adds a CPU environment of the same `maxVCpus` with `optimal` instance types, up to `maxVCpus` / 2 instances at the 2 vCPU smallest size.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                        |
| 3D Basic Conversion native CAD converter, GPU mode (`useConversion3dBasic.nvidiaCadConverter.enabled`, `cpuOnlyWithLicense` off)                                                                       | Yes         | 16 (8 in GovCloud and EU Sovereign)          | 8 (4)                   | 16 (8)   | 128 vCPU environment in the isolated subnets, `g5.2xlarge` or `g6.2xlarge` (8 vCPU) smallest by default; the GovCloud and EU Sovereign templates list `g6.4xlarge` (16 vCPU) to `g6.16xlarge` only. Scales to zero when idle. With `cpuOnlyWithLicense` the jobs are Fargate and the 3D Basic Conversion Batch tier row above applies.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                               |
| Isaac Lab training (`useIsaacLabTraining`)                                                                                                                                                             | Yes         | 32                                           | 16                      | 32       | 256 vCPU environment, `g6e.2xlarge` (8 vCPU) smallest.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                               |
| Amazon EFS mount target of Cosmos, FoundationFlow, Gr00t and Image to 3D (one file system each)                                                                                                        | Yes         | None                                         | 1                       | 2        | One mount target for each zone in the private subnets. Isaac Lab training places its mount targets in the isolated subnets. Add the Amazon EFS interface endpoint (1 address, isolated).                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                             |
| Amazon ECS interface endpoint (RapidPipeline, ModelOps, Gaussian splatting, Cosmos, FoundationFlow, Gr00t, Image to 3D, CAD STEP `fargate`, Isaac Lab training, 3D Basic Conversion native CAD on GPU) | Yes         | None                                         | 1                       | 2        | One endpoint, placed in the private subnets (in the isolated subnets when only Isaac Lab training or the native CAD converter on GPU instances needs it). Isaac Lab training and the native CAD converter on GPU instances add the Amazon ECS Agent and Amazon ECS Telemetry endpoints (1 each, isolated). With `nvidiaCadConverter.cpuOnlyWithLicense` the converter runs on Fargate and adds none of the three.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                    |
| GenAI CAD STEP agent, `fargate` runtime (`useGenAiCadStepAgent`)                                                                                                                                       | Yes         | 128                                          | 64                      | 128      | 256 vCPU environment, 2 vCPU jobs. The `agentcore` runtime (commercial partition only) runs the agent outside the VPC; with `useForAllLambdas` its 5 functions take 5 / 10 isolated-subnet addresses (5 distinct security groups), and it adds the Amazon Bedrock AgentCore endpoint (core table).                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                   |
| RapidPipeline on Amazon ECS and ModelOps (`useRapidPipeline.useEcs`, `useModelOps`)                                                                                                                    | Yes         | Planning figure: 10 each                     | 5                       | 10       | One address for each concurrent task. VAMS sets no limit; the figure assumes 10 concurrent executions and the AWS Fargate vCPU quota of the account is the actual limit.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                             |
| RapidPipeline on Amazon EKS (`useRapidPipeline.useEks`)                                                                                                                                                | Yes         | 2 to 10 nodes                                | 24                      | 48       | 7 cluster and kubectl handler functions (6 network interfaces: the kubectl handler and its provider function share the cluster security group), 2 of the 2 to 4 cluster ENIs ([Amazon EKS networking](https://docs.aws.amazon.com/eks/latest/userguide/network-reqs.html)), and 16 for the 2 `desiredNodes` (1 node address and 15 warm pod addresses for each node, the Amazon VPC CNI default of one spare interface). At `maxNodes` of 10 the pods of an `m5.2xlarge` node (4 interfaces of 15 addresses) can take about 300 addresses in each zone, more than a /26 holds.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                       |
| Lambda functions of these pipelines with `useForAllLambdas`                                                                                                                                            | Yes         | None                                         | 34 (42 with Amazon EKS) | 68 (84)  | The functions of these pipelines run in the private subnets with their compute. Distinct subnet and security group pairings, with every model on: Gaussian splatting 3, Cosmos and Cosmos 3 together 23 (one nested stack, 2 for each model), Gr00t 3, Image to 3D 3, Isaac Lab training 1, CAD STEP `fargate` 5. Each of these figures except CAD STEP includes the one pairing they share (the security group of the VPC endpoints), so the figures add up to 38 and count 34 together. NVIDIA FoundationFlow, which is not part of the Full profile, counts 3 on the same basis (2 of its own and the shared pairing). RapidPipeline on Amazon EKS adds 8: its pipeline functions and the 6 pairings of the cluster and kubectl handler functions that its own row also counts, so count those once. The functions of RapidPipeline on Amazon ECS and ModelOps run in the isolated subnets, where every pipeline together brings the pairings to 115 (87 + 23 + 5: RapidPipeline on Amazon ECS 2, ModelOps 2 and the AWS Deadline Cloud job callback function 1). |

`useWarmInstances` with `warmInstanceCount` (Cosmos, Cosmos 3, Gr00t) and `keepWarmInstance` (Isaac Lab) keep that number of instances running, so those instances hold their address continuously; the figures above already count them as part of the maximum.

With `useCodeBuild: true`, the container images of Gaussian splatting, Cosmos (Predict, Reason and Transfer), Cosmos 3, FoundationFlow, Gr00t, Image to 3D (one project for each enabled model) and Isaac Lab training are built by AWS CodeBuild projects in the private subnets. Each build holds one network interface while it runs during a deployment and none afterwards: 9 projects with all of these pipelines on and the default Image to 3D model, 15 with every Image to 3D model, so about 5 to 8 addresses in each zone at deploy time only. The high-end buffer covers them.

#### Add-ons

An enabled add-on can place functions, interface endpoints or compute in the VPC. The add-on's own pages give its addresses, in the same low-end and high-end terms, in the network section of its resources or networking page (see [Add-ons Overview](../developer/addons-overview.md)). The Garnet Framework and Physna Sync add-ons use the VPC only through `useForAllLambdas`:

| Option                                         | Needs a VPC                  | Subnet group | Low-end | High-end | Basis                                                                                                                    |
| ---------------------------------------------- | ---------------------------- | ------------ | ------- | -------- | ------------------------------------------------------------------------------------------------------------------------ |
| Garnet Framework (`addons.useGarnetFramework`) | Only with `useForAllLambdas` | Isolated     | 3       | 6        | The functions use 3 distinct subnet and security group pairings. Without `useForAllLambdas` the add-on takes no address. |
| Physna Sync (`addons.usePhysnaSync`)           | Only with `useForAllLambdas` | Isolated     | 3       | 6        | As for Garnet Framework. The add-on needs an outbound internet path from the VPC.                                        |

#### Options That Need No VPC

These options take no address and place no requirement on the CIDR range. Each runs outside the VPC unless `useGlobalVpc.useForAllLambdas` places its functions in it, in which case the Lambda rows above apply.

-   The 3D Basic Conversion pipeline on its AWS Lambda tier (the default), and the SYSTEM GenAI metadata pipeline on its Lambda renderer.
-   Vector search and Amazon OpenSearch Serverless with `allowPublic = true`.
-   Amazon Location Service, Amazon Cognito, AWS WAF, Amazon CloudFront and the REST API with a `REGIONAL` endpoint. Amazon CloudFront and Amazon Location Service are commercial partition only: with `app.govCloud.enabled`, configuration validation rejects both.
-   The Garnet Framework and Physna Sync add-ons without `useForAllLambdas`, and any add-on whose pages say it runs outside the VPC.

### Sizing the VAMS-Managed VPC

The VPC builder allocates the subnets in order, isolated first, from `useGlobalVpc.vpcCidrRange`. The address space the allocation needs follows from the subnet groups, their masks and the Availability Zone count. The first table gives the default masks (/23, /26, /26); [Subnet Masks and Recommended Sizes](#subnet-masks-and-recommended-sizes) gives the larger ones.

| Subnet groups created                              | Availability Zones | Address space allocated | Smallest VPC CIDR that synthesizes |
| -------------------------------------------------- | ------------------ | ----------------------- | ---------------------------------- |
| Isolated only                                      | 2                  | 2 × 512 = 1,024         | /22                                |
| Isolated, private and public                       | 2                  | 1,024 + 4 × 64 = 1,280  | /21                                |
| Isolated only (Amazon OpenSearch Service, 3 zones) | 3                  | 3 × 512 = 1,536         | /21                                |
| Isolated, private and public (3 zones)             | 3                  | 1,536 + 6 × 64 = 1,920  | /21                                |

A `/22` with the private and public groups fails at synthesis, because the allocation does not fit; the VPC cannot be resized in place, so enabling the first pipeline that needs the private subnets later requires a new VPC range. The private and public groups are created by the features listed in [VAMS-Managed VPC Configuration](#vams-managed-vpc-configuration).

| Profile                                                                       | Low-end VPC CIDR | High-end VPC CIDR | Reason for the high-end range                                                                  |
| ----------------------------------------------------------------------------- | ---------------- | ----------------- | ---------------------------------------------------------------------------------------------- |
| Isolated subnets only, 2 zones (endpoints, search, isolated-subnet pipelines) | /22              | /21               | The /21 also holds the private and public groups that a later pipeline adds without a new VPC. |
| Any profile with a private and public group, or with 3 zones                  | /21              | /20               | Twice the allocated space, which holds a further subnet group and subnets that are not VAMS's. |

The high-end range follows the same buffer rule as the address figures: twice the space of the low-end range. The default `10.1.0.0/16` holds every profile above. Choose a smaller range when the VPC is peered or attached to a transit gateway, because the ranges of connected networks must not overlap. A larger `vpcCidrRange` does not enlarge a subnet; the masks do.

#### Subnet Masks and Recommended Sizes

The default masks (isolated /23, private /26, public /26) hold the low-end figure of every profile except the private subnets of the Full profile (122 addresses against 59 usable), and they do not hold the high-end figure of the larger profiles (see [Does Each Subnet Fit?](#does-each-subnet-fit)). A VPC that VAMS creates for those profiles needs larger masks. The recommended masks are:

| Subnet group | Default | Recommended | Usable addresses at the recommended mask | Why                                                                                                                                                 |
| ------------ | ------- | ----------- | ---------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------- |
| Isolated     | /23     | /22         | 1,019                                    | Holds the high-end figure of the Full profile (593) and of the Standard profile with the isolated-subnet Fargate pipelines (525).                   |
| Private      | /26     | /24         | 251                                      | Holds the high-end figure of the Full profile (239). Use /23 (507) with the EKS pipeline at its maximum of 10 nodes, whose pod addresses add to it. |
| Public       | /26     | /26         | 59                                       | Holds the high-end figure of the Full profile (7) with the ALB (+18). An ALB needs /27 or larger.                                                   |

The VPC builder allocates the subnets one after another from the start of `vpcCidrRange`, each aligned to its own size, in the order isolated, public, private. The smallest `vpcCidrRange` that holds each combination follows from that allocation; `getConfig()` computes the same layout and names the smallest range that fits when the range is too small:

| Masks (isolated / private / public) | Subnet groups created        | Availability Zones | Address space allocated | Smallest VPC CIDR that synthesizes |
| ----------------------------------- | ---------------------------- | ------------------ | ----------------------- | ---------------------------------- |
| /23 / /26 / /26 (default)           | Isolated only                | 2                  | 1,024                   | /22                                |
| /23 / /26 / /26 (default)           | Isolated, private and public | 2                  | 1,280                   | /21                                |
| /23 / /26 / /26 (default)           | Isolated, private and public | 3                  | 1,920                   | /21                                |
| /22 / /24 / /26 (recommended)       | Isolated only                | 2                  | 2,048                   | /21                                |
| /22 / /24 / /26 (recommended)       | Isolated, private and public | 2                  | 2,816                   | /20                                |
| /22 / /24 / /26 (recommended)       | Isolated, private and public | 3                  | 4,096                   | /20                                |
| /22 / /23 / /26 (recommended, EKS)  | Isolated, private and public | 2                  | 3,584                   | /20                                |
| /22 / /23 / /26 (recommended, EKS)  | Isolated, private and public | 3                  | 5,120                   | /19                                |

The recommended masks therefore need a `vpcCidrRange` of /20 or larger; the default `10.1.0.0/16` holds all of them. `getConfig()` also rejects a mask outside /16 to /28, the masks together with an imported VPC, and a mask longer than /27 for the subnets the ALB uses: an Application Load Balancer needs /27 or larger, so `publicSubnetCidrMask` when the ALB is in the public subnets (`useAlb.usePublicSubnet`), and `isolatedSubnetCidrMask` when an internal ALB (`usePublicSubnet` false) is placed in the isolated subnets.

:::warning[Set the masks before the subnets exist]
The masks fix the CIDR of each subnet, and a subnet's CIDR cannot change in place: changing the mask of a subnet group that is already deployed makes CloudFormation replace every subnet of that group. The replacement can fail on the overlapping CIDR while Lambda functions, endpoints, NAT gateways or mount targets still use the old subnets, and where it succeeds it interrupts them. The settings are safe in these cases:

-   Leaving the keys out, or setting them to the defaults, changes nothing on an upgrade.
-   Enabling the first pipeline that needs the private and public groups with the masks already set creates those two groups at the chosen size. The isolated subnets keep their CIDRs, because the isolated group is always allocated first.
-   Setting the masks on a new deployment.

To move an existing deployment to larger subnets, deploy a second stack under a new `app.baseStackName` with the new masks and move the data to it. Where the pipeline offers a concurrency setting (`maxVCpus`, `computeVcpu`, the compute tiers), lowering it keeps the pipeline inside the existing subnets until then. The masks of an existing group cannot be resized in place.
:::

#### Does Each Subnet Fit?

The totals add the options of a profile and the 5 reserved addresses. A profile column marked **No** needs fewer concurrent tasks than the maximum, or an imported VPC with larger subnets.

| Profile                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                             | Isolated low / high (fits /23: 507) | Private low / high (fits /26: 59) | Public low / high (fits /26: 59) |
| ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ----------------------------------- | --------------------------------- | -------------------------------- |
| Minimal: VPC with the common endpoints, no `useForAllLambdas`, no VPC pipeline                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                      | 14 / 23 (Yes)                       | None                              | None                             |
| Standard with search: `useForAllLambdas` and a private Serverless collection (87 Lambda, 11 endpoints)                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                              | 103 / 201 (Yes)                     | None                              | None                             |
| Standard with Amazon OpenSearch Service (Provisioned), no `useForAllLambdas` (9 Lambda, 10 endpoints, 3 for the data node)                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                          | 27 / 49 (Yes)                       | None                              | None                             |
| Standard with search and the isolated-subnet Fargate pipelines (110 Lambda, 15 endpoints, 136 tasks)                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                | 266 / 527 (high-end: No)            | None                              | None                             |
| Full: every pipeline with every model (RapidPipeline on both Amazon ECS and Amazon EKS at `desiredNodes`, CAD STEP on `fargate`), AWS Deadline Cloud, `useForAllLambdas`, a private Serverless collection, and the add-ons that place functions in the VPC with `useForAllLambdas` (an add-on that cannot combine with `useForAllLambdas` is sized on its own page). Isolated: 115 Lambda, 6 add-on, 19 endpoints, 136 tasks, 1 Isaac Lab EFS mount target. Private: 42 Lambda, 137 instances and tasks, 18 for the Amazon EKS cluster interfaces, nodes and pods, 3 EFS mount targets, the Amazon ECS endpoint. Without Amazon EKS the private figure is 180 / 355 | 282 / 559 (high-end: No)            | 206 / 407 (No)                    | 6 / 7 (Yes)                      |
| Application Load Balancer, internet-facing, added to any profile                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                    | No change                           | No change                         | +9 / +18 (Yes)                   |

Figures not shown follow from the tables above. The private subnets of a full deployment cannot hold every GPU environment and the CAD STEP Fargate environment at their maximum at the same time. Where `maxVCpus` is configurable (Cosmos, Cosmos 3, FoundationFlow, Gr00t, Image to 3D) the concurrency can be reduced; for the others, import a VPC whose private subnets are larger than /26 (a /23 holds the Full profile's high-end figure).

### Existing VPC Deployments

An imported VPC (`optionalExternalVpcId`) supplies the subnets, and VAMS allocates nothing. For each subnet group that you list, the subnet in each Availability Zone needs the **low-end** figure of its profile as free addresses and should be sized for the high-end figure plus 5:

| Profile (isolated subnet)                                      | Free addresses at low-end | Subnet to provide for the high-end figure |
| -------------------------------------------------------------- | ------------------------- | ----------------------------------------- |
| Minimal                                                        | 9                         | /27                                       |
| Standard with search                                           | 98                        | /24                                       |
| Standard with Amazon OpenSearch Service (Provisioned)          | 22                        | /26                                       |
| Standard with search and the isolated-subnet Fargate pipelines | 261                       | /22                                       |
| Full (isolated subnet)                                         | 277                       | /22                                       |
| Full (private subnet, Amazon EKS at `desiredNodes` included)   | 201                       | /23                                       |

-   Provide the subnet IDs per group (`optionalExternalIsolatedSubnetIds`, `optionalExternalPrivateSubnetIds`, `optionalExternalPublicSubnetIds`), spread across at least the Availability Zone count of the deployment, and keep each subnet's free addresses above the figure for the options you enable. The Application Load Balancer needs a /27 or larger subnet with 8 free addresses in each zone it uses.
-   `npm run check.quotas` derives the free addresses each imported subnet group needs from the enabled features, with the figures of the tables above (low-end and high-end, per Availability Zone, for the zone count of the deployment), and reads each listed subnet before the deployment. A subnet with fewer free addresses than the low-end fails the check (it only warns when the core stack already exists, because its interfaces are part of the count), and one below the high-end warns. EC2 does not count the 5 reserved addresses as free, so the check compares the figures without them. It reads the configuration only, so the figures are the same in every partition. The figures for a pipeline scale with its configured `maxVCpus`, `computeVcpu` and tier settings; the 23 Lambda pairings of the isolated-subnet Fargate pipelines are shared out by the number of those pipelines that are enabled, so a partial set is an estimate.
-   With `addVpcEndpoints = false`, VAMS creates no interface endpoint, so the endpoint rows of the tables are the operator's. The endpoints you create in the imported VPC still take one address each in every subnet they span.
-   The Amazon ECS interface endpoint is one endpoint for each VPC; VAMS places it in the private subnets when any private pipeline needs it.
-   The EKS pipeline needs at least 6 free addresses in each cluster subnet (16 recommended) in addition to the nodes and pods ([Amazon EKS subnet requirements](https://docs.aws.amazon.com/eks/latest/userguide/network-reqs.html#cluster-subnets)).

### Settings That Set the Number of Tasks and Instances

| Setting                                                                                                                            | Effect on addresses                                                                                                                                                                                     |
| ---------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `useNvidiaCosmos` (per model), `useNvidiaCosmos3` (per model), `useNvidiaGr00t` (per model), `useNvidiaFoundationFlow`: `maxVCpus` | The environment holds `maxVCpus` × 2 vCPUs, so the instance count at maximum scales with it.                                                                                                            |
| `useImageTo3d.maxVCpus`                                                                                                            | The GPU environment holds `maxVCpus` vCPUs, divided by the smallest allowed instance type. With `models.blenderagent` on, a CPU environment of the same `maxVCpus` adds up to `maxVCpus` / 2 instances. |
| `useNvidiaCosmos`, `useNvidiaCosmos3`, `useNvidiaGr00t`: `useWarmInstances`, `warmInstanceCount`                                   | Each warm instance keeps one address in the private subnets all the time. `useIsaacLabTraining.keepWarmInstance` does the same.                                                                         |
| `useZipDownloads.computeVcpu` (4, 8 or 16)                                                                                         | Tasks at maximum are 256 divided by `computeVcpu`.                                                                                                                                                      |
| `usePreview3dThumbnail.computeTiers.standard.vcpu` and `.large.vcpu`                                                               | Tasks at maximum are 256 divided by the vCPUs of a job on that tier.                                                                                                                                    |
| `useRapidPipeline.useEks.minNodes`, `desiredNodes`, `maxNodes`, `nodeInstanceType`                                                 | Node and pod addresses; the instance type sets the pod addresses for each node.                                                                                                                         |
| `openSearch.useProvisioned.availabilityZoneCount`                                                                                  | Sets the zone count of every subnet group and the 3 reserved addresses of the domain in each subnet.                                                                                                    |

The other AWS Fargate and GPU environments use the maximums built into the pipeline constructs (`infra/lib/nestedStacks/pipelines`); a change to them is a code change.

## VPC Endpoints

When `useGlobalVpc.addVpcEndpoints = true`, VAMS creates VPC endpoints to enable AWS service access from isolated subnets without internet connectivity.

:::warning[SSM, Secrets Manager and SNS routes required for operator-managed endpoints]
When `useGlobalVpc.addVpcEndpoints = false` (operator-created endpoints) with `useForAllLambdas = true`, the AWS Systems Manager (SSM) interface endpoint must exist in the VPC. Every VAMS Lambda function resolves its DynamoDB table, S3 bucket, and audit log group names from SSM Parameter Store at cold start and fails to initialize without a path to SSM.

With the same settings, on any deployment, the Amazon CloudWatch Logs interface endpoint (`com.amazonaws.{region}.logs`, or another route to CloudWatch Logs) must also exist. The REST authorizer writes its authorization audit record to CloudWatch Logs before it returns its decision. The write waits at most about two seconds: without a path to CloudWatch Logs the authorizer still returns its decision, reports the record as undelivered in its own function log (counted in the `AuditWriteUnconfirmed` metric, and in `AuditWriteFailures` as well when its write later fails), and authenticated calls are not delayed beyond that. Alarm on `AuditWriteUnconfirmed` to see a missing route at once: the `AuditWriteFailures` count comes only when the write times out, and not at all when the execution environment ends first. Audit records of the authorizer are then missing from the audit log group, so create the endpoint to keep the audit trail complete. Functions that write their audit records through the bounded request audit context give up after about two seconds in the same way.

On a CloudFront deployment with the same settings, the AWS Secrets Manager interface endpoint (or another route to Secrets Manager) must also exist. The REST authorizer reads the origin verification secret to recognise the requests CloudFront forwards. Without a path to Secrets Manager each read fails after several seconds, which delays the request that triggered it, and the authorizer treats every request as not forwarded by CloudFront: it uses the CloudFront edge address instead of the viewer's address for `allowedIpRanges` and the audit record.

With the same settings, on any deployment, the API listing functions that seal their continuation tokens (`NextToken`), and the compliance sweep and Evaluate All, also need a route to Secrets Manager: they read the key that seals those tokens from a Secrets Manager secret. Without one, such a listing still answers when it fits on one page, but each of its requests that returns or sends a `NextToken` answers `500` once the read times out (a few seconds).

With the same settings, on any deployment, the Lambda functions that call Amazon SNS also need a route to it (the SNS interface endpoint or another route):

-   The notification send and compliance functions call `Publish`, `ListSubscriptionsByTopic` (to check that a recipient is still subscribed) and `Unsubscribe` (to remove one). Without a route the recipient check fails closed and no notification is published.
-   The indexing functions publish to the indexer topics: the bucket sync functions publish bucket events to the file indexer topic, and the stream relay functions publish the file, asset and database records they relay to their indexer topics. Without a route, uploads and changes are not indexed.
-   The subscription functions call `CreateTopic` (when an asset is first subscribed), `Subscribe`, `ListSubscriptionsByTopic`, `Unsubscribe` and `DeleteTopic`. Without a route, subscribe and unsubscribe fail.
-   The asset service calls `DeleteTopic` to remove an asset's notification topic when the asset is deleted. Without a route, that cleanup fails.

:::

:::warning[Amazon Cognito needs a route that you provide when all Lambda functions run in the VPC]
With `useGlobalVpc.useForAllLambdas = true` and `app.authProvider.useCognito.enabled = true`, the API Gateway authorizer runs inside the VPC and must download Amazon Cognito's public signing keys (the JWKS) to verify each sign-in token. VAMS creates no Amazon Cognito VPC interface endpoint, and the isolated subnets that hold the Lambda functions have no route to the internet (the NAT gateways that some pipelines add sit in other subnets, which do not hold the authorizer), so with no other route the download times out and every authenticated API call returns `500`. The setting is allowed, but you provide the route: import a VPC (`optionalExternalVpcId`) whose subnets reach Amazon Cognito through a NAT gateway or other egress, or add your own path before you deploy. Enabling a pipeline that adds NAT gateways does not give the authorizer a route. The Amazon Cognito MFA check stays off in this layout (see [Security](security.md)). A built-in fix is tracked in [#916](https://github.com/awslabs/visual-asset-management-system/issues/916).
:::

### Gateway Endpoints (No Cost)

These gateway endpoints are always created when VPC endpoints are enabled:

| Endpoint        | Service                                 | Subnets  |
| --------------- | --------------------------------------- | -------- |
| Amazon S3       | `GatewayVpcEndpointAwsService.S3`       | Isolated |
| Amazon DynamoDB | `GatewayVpcEndpointAwsService.DYNAMODB` | Isolated |

### Common Interface Endpoints

These interface endpoints are always created when VPC endpoints are enabled:

| Endpoint                  | Service           | Purpose                                                                                                                                                                                                                                                                                                                                                                                                   |
| ------------------------- | ----------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Execute-API               | `EXECUTE_API`     | REST API invoke access for a `PRIVATE` endpoint. Created only when `endpointType="PRIVATE"` and `useGlobalVpc.addVpcEndpoints` is `true`. A `REGIONAL` endpoint is public and does not use it.                                                                                                                                                                                                            |
| AWS Systems Manager (SSM) | `SSM`             | Parameter Store access. Required by every VAMS Lambda function, which resolves DynamoDB table, S3 bucket, and audit log group names from Parameter Store at cold start.                                                                                                                                                                                                                                   |
| AWS Lambda                | `LAMBDA`          | Lambda-to-Lambda invocations                                                                                                                                                                                                                                                                                                                                                                              |
| AWS STS                   | `STS`             | Credential federation                                                                                                                                                                                                                                                                                                                                                                                     |
| Amazon CloudWatch Logs    | `CLOUDWATCH_LOGS` | Log delivery                                                                                                                                                                                                                                                                                                                                                                                              |
| AWS Step Functions        | `STEP_FUNCTIONS`  | Workflow execution                                                                                                                                                                                                                                                                                                                                                                                        |
| Amazon EventBridge        | `EVENTBRIDGE`     | Orchestration bus access (`events`). In-VPC Lambdas publish and consume events on the workflow orchestration bus — file-upload trigger dispatch, pipeline sub-process registration, and the `workflow.execution.completed` event the workflow functions put when an execution reaches a terminal status.                                                                                                  |
| Amazon SNS                | `SNS`             | Event notifications                                                                                                                                                                                                                                                                                                                                                                                       |
| Amazon SQS                | `SQS`             | Queue operations                                                                                                                                                                                                                                                                                                                                                                                          |
| AWS Secrets Manager       | `SECRETS_MANAGER` | Secret retrieval. Used by add-on Lambda functions that hold third-party credentials, by the pipeline container execution roles that inject access tokens into AWS Batch jobs, on a CloudFront deployment by the REST authorizer, which reads the origin verification secret, and by the API listing functions and the compliance sweep and Evaluate All, which read the key of their continuation tokens. |

:::info[Execute-API VPC endpoint]
The execute-api interface VPC endpoint (`com.amazonaws.{region}.execute-api`) is created only for a `PRIVATE` REST API — that is, when `endpointType="PRIVATE"` and `useGlobalVpc.addVpcEndpoints` is `true`. A `PRIVATE` endpoint is reachable **only** through it (or through an operator-supplied endpoint via `optionalExternalPrivateApigVPCEId`). A `REGIONAL` endpoint is publicly addressable and does **not** route through any execute-api VPC endpoint, even when a VPC and its endpoints are enabled.
:::

:::info[AWS Secrets Manager VPC endpoint]
The AWS Secrets Manager interface VPC endpoint (`com.amazonaws.{region}.secretsmanager`) is part of the common endpoint set: it is created for every deployment with `useGlobalVpc.addVpcEndpoints = true`, independently of which add-ons and pipelines are enabled. Because it is created with `privateDnsEnabled: true`, it carries **every** in-VPC AWS Secrets Manager call, including the AWS Batch pipeline task execution roles that read a third-party access token from a secret. Only the standard endpoint is created; VAMS Lambda functions and task execution roles resolve the default regional AWS Secrets Manager endpoint rather than the `secretsmanager-fips` variant, so no FIPS endpoint is created when `useFips = true`.
:::

:::warning[The Physna Sync add-on requires VPC egress]
The Physna Sync add-on (`app.addons.usePhysnaSync.enabled`) calls the Physna software as a service API and its authorization token endpoint over the public internet. The AWS Secrets Manager endpoint covers the add-on's credential retrieval, but there is no VPC endpoint for a third-party service, so the add-on's Lambda functions need an outbound internet path. With `useGlobalVpc.useForAllLambdas = true` those functions run in the isolated subnets, which have no egress, and every Physna API call fails. Enable the add-on only in a VPC that provides egress to the Physna endpoints — for example, an imported VPC (`optionalExternalVpcId`) whose `optionalExternalIsolatedSubnetIds` name subnets with a NAT gateway route, or a deployment left at `useForAllLambdas = false` so the add-on's Lambda functions run outside the VPC. Configuration validation does not reject the combination, so it is a deployment-planning consideration rather than a synth-time error.
:::

### Conditional Interface Endpoints

These non-pipeline endpoints are created based on the deployment configuration:

| Endpoint                                        | Condition                                                                                                                                                                                                                                                                                                          | Purpose                                                                                                                                                                                             |
| ----------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| AWS KMS                                         | `useKmsCmkEncryption.enabled`                                                                                                                                                                                                                                                                                      | KMS key operations                                                                                                                                                                                  |
| AWS KMS (FIPS)                                  | `useKmsCmkEncryption.enabled` + `useFips`                                                                                                                                                                                                                                                                          | FIPS-compliant KMS                                                                                                                                                                                  |
| Amazon S3 (ALB web)                             | ALB mode + `useAlb.addAlbS3SpecialVpcEndpoint`                                                                                                                                                                                                                                                                     | ALB-to-S3 static web file serving                                                                                                                                                                   |
| AWS Deadline Cloud                              | `pipelines.deadlineCloudExecutionTypeEnabled` + `useGlobalVpc.useForAllLambdas`                                                                                                                                                                                                                                    | `deadline.management` — read a job's status and cancel a farm job. AWS Deadline Cloud is unavailable in GovCloud / EU Sovereign, so the execution type (and this endpoint) cannot be enabled there. |
| Amazon Bedrock AgentCore                        | `useGenAiCadStepAgent` with `runtime: "agentcore"` + `useGlobalVpc.useForAllLambdas`                                                                                                                                                                                                                               | `bedrock-agentcore` — the GenAI CAD STEP agent's invoke Lambda calls `InvokeAgentRuntime` from the isolated subnets. The `agentcore` runtime is commercial-only, so this endpoint is too.           |
| Amazon Bedrock Runtime                          | (`useGlobalVpc.useForAllLambdas` and either `pipelines.useSystemGenAiMetadata.enabled` with its `useGenAiAnalysis` layer on, or `vectorSearch.enabled`) or (`vectorSearch.enabled` and the search Lambda functions are in the VPC: provisioned OpenSearch, a private Serverless collection, or `useForAllLambdas`) | `bedrock-runtime` — the SYSTEM GenAI metadata pipeline's analysis calls and natural-language search's embedding calls from Lambda functions in the VPC                                              |
| Amazon S3 (cross-Region, one per bucket Region) | `useGlobalVpc.addCrossRegionS3Endpoints` + an external asset bucket in another Region                                                                                                                                                                                                                              | `com.amazonaws.<bucketRegion>.s3` with `ServiceRegion` set — reaches an asset bucket in another Region from the isolated subnets. Commercial partition only.                                        |

:::warning[BYO-VPC deployments must supply the Bedrock endpoint]
When a VPC is imported with `useGlobalVpc.addVpcEndpoints: false`, VAMS creates none of the endpoints above. A deployment whose in-VPC Lambda functions call Amazon Bedrock — the SYSTEM GenAI metadata pipeline under `useForAllLambdas`, or natural-language search with in-VPC search functions — needs an operator-managed `bedrock-runtime` interface endpoint, and its route to Amazon DynamoDB (the gateway endpoint or an equivalent) must reach the DynamoDB vector search hostnames that `SearchVectors` uses.
:::

An enabled add-on can add interface endpoints, and security groups for its own functions, to the VPC; the add-on's page lists them (see [Add-ons Overview](../developer/addons-overview.md)).

VAMS does not create Amazon Cognito interface endpoints. See [MFA-Aware Roles](security.md#mfa-aware-roles) for what that means for Lambda functions running in the VPC.

:::info[ALB Amazon S3 interface endpoint]
In Application Load Balancer deployment mode, VAMS creates a dedicated Amazon S3 **interface** VPC endpoint (separate from the S3 **gateway** endpoint above) so the ALB can forward requests for the React web application to the Amazon S3 web-app bucket. This endpoint is created by the static web construct (not the VPC builder) and differs from the common interface endpoints in several ways:

-   It is gated by `useAlb.addAlbS3SpecialVpcEndpoint` (default `true`) and is created **independently of** `useGlobalVpc.addVpcEndpoints` — with the default `true` it exists whenever ALB mode is used, because the ALB listener/target group depends on it. With `false`, VAMS creates no endpoint, registers no targets, and leaves the web bucket policy's `aws:SourceVpce` condition empty: the operator adds an Amazon S3 interface endpoint with a security group that admits TCP 443 from the ALB's security group and an endpoint policy that allows anonymous `s3:GetObject` on the web bucket's objects, registers its network interface IPs as targets on port 443 in the web target group, and sets `aws:SourceVpce` to its ID, and the web app does not load until all three are done. A later deployment that updates the web bucket policy writes the empty `aws:SourceVpce` back, and one that replaces the target group drops the registered targets.
-   It is created with `privateDnsEnabled: false` and placed in the ALB (web app) subnets rather than the isolated subnets.
-   Its endpoint policy allows only object reads (`s3:GetObject`) on the web-app Amazon S3 bucket's objects, the same grant as the web-app bucket policy statement, which is further restricted to requests through this endpoint (`aws:SourceVpce`). Because neither policy grants `s3:ListBucket`, a request for a file that does not exist is answered with `403` rather than `404`. With the default `true`, a Lambda-backed custom resource registers the endpoint's network interface IPs as ALB targets.
    :::

:::info[Cross-Region Amazon S3 interface endpoints]
The Amazon S3 **gateway** endpoint serves buckets in the deployment Region only. For each Region that holds an external asset bucket outside the deployment Region, the VPC builder creates a cross-Region AWS PrivateLink **interface** endpoint (`S3CrossRegionEndpoint-<bucketRegion>`) in the isolated subnets with private DNS, so `s3.<bucketRegion>.amazonaws.com` and the bucket's virtual-hosted name resolve to it from inside the VPC and no internet egress is needed. It uses the shared VPC endpoint security group, is billed per endpoint hour per Availability Zone plus per gigabyte processed (inter-Region data transfer is billed separately), takes longer to provision than a same-Region endpoint, and requires `vpce:AllowMultiRegion` on the deploying principal. Such an endpoint does not serve `CopyObject` between Regions, so in-VPC Lambda functions stream a cross-Region copy instead. Cross-Region PrivateLink is offered in the commercial partition only; `app.useGlobalVpc.addCrossRegionS3Endpoints` is rejected elsewhere when a cross-Region bucket is configured, and the operator supplies the path. See [External S3 setup](../deployment/external-s3-setup.md#cross-region-buckets).
:::

### OpenSearch Serverless Interface Endpoint

A **private** Amazon OpenSearch Serverless collection (`openSearch.useServerless.allowPublic = false`) is reached only through a VPC endpoint into which the OpenSearch-facing Lambda functions (search and indexers) connect. The endpoint is created by the OpenSearch Serverless construct (not the VPC builder) and is placed in the isolated subnets across two Availability Zones.

The endpoint **type is determined by the collection generation**, because the two generations expose different collection endpoint hostnames:

| Generation                       | Collection hostname                           | VPC endpoint                                                                                                                                    |
| -------------------------------- | --------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------- |
| Next-generation (`nextGen=true`) | `{collection-id}.aoss.{region}.on.aws`        | Standard AWS PrivateLink interface endpoint (`ec2.InterfaceVpcEndpoint`, service `com.amazonaws.{region}.aoss-data`), `privateDnsEnabled: true` |
| Classic (`nextGen=false`)        | `{collection-id}.{region}.aoss.amazonaws.com` | Amazon OpenSearch Serverless-managed endpoint (`CfnVpcEndpoint`), which provisions its own Amazon Route 53 private hosted zone                  |

VAMS creates the correct endpoint type for the configured generation. The in-VPC Lambda functions connect over private DNS on port 443 using SigV4 signing with service name `aoss`. The endpoint's id is added to the collection's network access policy (`SourceVPCEs`).

The next-generation endpoint is a standard Amazon EC2 interface endpoint, so it follows the global `useGlobalVpc.addVpcEndpoints` setting like every other interface endpoint. The classic managed endpoint is an Amazon OpenSearch Serverless resource rather than an Amazon EC2 interface endpoint, so it is **not** governed by `addVpcEndpoints` and is always created for a private classic collection.

| Generation | `addVpcEndpoints` | VAMS creates endpoint + network policy?          |
| ---------- | ----------------- | ------------------------------------------------ |
| NextGen    | `true`            | Yes                                              |
| NextGen    | `false`           | **No** — deferred to manual creation             |
| Classic    | `true` or `false` | Yes (managed endpoint, not governed by the flag) |

:::warning[Private next-gen with `addVpcEndpoints=false`]
When a private next-generation collection is deployed with `useGlobalVpc.addVpcEndpoints = false`, VAMS does **not** create the `aoss-data` interface endpoint or the collection's VPC network access policy — both must be created manually after deployment. The deployment still succeeds (the OpenSearch SSM parameters are written and index creation is skipped). For the step-by-step procedure to create the endpoint, tie it to the collection through a network access policy, deploy the deferred index schema, and populate the indexes, see [OpenSearch — deferred next-gen setup](../developer/opensearch.md#deferred-next-gen-setup-manual-vpc-endpoint).
:::

:::info[Dedicated security group]
When VAMS creates the OpenSearch Serverless VPC endpoint, it uses its own security group (separate from the common VPC endpoint security group described below), allowing inbound HTTPS (port 443) from the VPC CIDR. Each OpenSearch-facing Lambda's security group is additionally granted inbound access on the endpoint.
:::

### Pipeline Interface Endpoints

VPC-requiring pipelines (AWS Batch Fargate and GPU pipelines) create their own interface endpoints — a shared set of **AWS Batch**, **Amazon ECR API**, and **Amazon ECR Docker** whenever any AWS Batch pipeline is enabled, plus additional per-pipeline endpoints (Amazon ECS, Amazon ECS Agent, Amazon ECS Telemetry, Amazon EFS, Amazon Transcribe) depending on which pipelines are enabled. The Amazon Bedrock Runtime endpoint is listed with the conditional endpoints above because it is shared by pipelines and by search.

The authoritative per-pipeline endpoint matrix lives with the pipeline documentation. See [Pipeline System Overview — VPC and Network Requirements](../pipelines/overview.md#vpc-and-network-requirements) for the full chart of which interface endpoints each pipeline requires.

## Security Groups

### VPC Endpoint Security Group

A single security group is created for all VPC endpoints with the following rules:

| Direction | Protocol | Port | Source    | Purpose                   |
| --------- | -------- | ---- | --------- | ------------------------- |
| Ingress   | TCP      | 443  | VPC CIDR  | HTTPS access to endpoints |
| Ingress   | TCP      | 53   | VPC CIDR  | DNS resolution for ECR    |
| Ingress   | UDP      | 53   | VPC CIDR  | DNS resolution for ECR    |
| Egress    | All      | All  | 0.0.0.0/0 | Allow all outbound        |

### Pipeline Security Groups

Each pipeline construct creates its own security group with VPC CIDR-based ingress rules for communication between AWS Batch compute environments and VPC endpoints.

## VPC Flow Logs

When VAMS creates a managed VPC, VPC flow logs are automatically enabled:

| Setting      | Value                                          |
| ------------ | ---------------------------------------------- |
| Destination  | Amazon CloudWatch Logs                         |
| Traffic Type | ALL                                            |
| Log Group    | `/aws/vendedlogs/VAMSCloudWatchVPCLogs-{hash}` |
| Retention    | 1 year                                         |

The retention period comes from the `LogRetentionAspect` CDK aspect, which sets it on every CloudWatch log group in the stack and overwrites any value declared on an individual construct. Change it for the whole deployment at the single `new LogRetentionAspect(...)` call site in `infra/lib/core-stack.ts` — see [Configuring Log Retention](../developer/audit-logging.md#configuring-log-retention).

## DNS Configuration

Interface VPC endpoints are created with `privateDnsEnabled: true`. This allows Lambda functions and containers within the VPC to use standard AWS service hostnames (e.g., `dynamodb.us-east-1.amazonaws.com`) without custom DNS configuration. The VPC endpoint private DNS automatically resolves these hostnames to the endpoint's private IP addresses. The same applies to the standard OpenSearch Serverless next-generation endpoint, which resolves the `*.aoss.{region}.on.aws` collection hostnames through private DNS. The two exceptions are the ALB Amazon S3 interface endpoint (created with `privateDnsEnabled: false`) and the OpenSearch Serverless-managed Classic endpoint, which provisions its own Amazon Route 53 private hosted zone for the `*.aoss.amazonaws.com` collection hostnames rather than using the standard private-DNS toggle.

VAMS VPCs are created with:

-   `enableDnsHostnames: true`
-   `enableDnsSupport: true`

## FIPS Endpoint Usage

The `SERVICE_LOOKUP` table in `const.ts` maps each service to its standard and FIPS hostname per partition, and the partition-aware service helper (`service-helper.ts`) returns the FIPS hostname when `useFips = true` to a caller that does not ask for the standard one. Every caller in VAMS asks for the standard hostname except the Amazon Cognito hosted UI domain (SAML or OIDC federation, commercial partition only), whose entry carries the standard `auth.{region}.amazoncognito.com` domain in both fields, so the web Content Security Policy names the standard hostnames either way. The Lambda functions receive no FIPS endpoint setting and call each service's default regional endpoint. The resource `useFips` adds is the AWS KMS (FIPS) interface endpoint listed under [Conditional Interface Endpoints](#conditional-interface-endpoints). No FIPS variant exists for the Amazon Transcribe or Amazon Bedrock Runtime interface endpoints the Video SOP/BOM Extraction pipeline uses. The flag can be set in `config.json`, as the `useFips` CDK context value, or through the `AWS_USE_FIPS_ENDPOINT=true` environment variable at synthesis time.

The lookup table records, for example:

| Service         | Standard Hostname                 | FIPS Hostname                          |
| --------------- | --------------------------------- | -------------------------------------- |
| Amazon S3       | `s3.{region}.amazonaws.com`       | `s3-fips.{region}.amazonaws.com`       |
| Amazon DynamoDB | `dynamodb.{region}.amazonaws.com` | `dynamodb-fips.{region}.amazonaws.com` |
| AWS STS         | `sts.{region}.amazonaws.com`      | `sts-fips.{region}.amazonaws.com`      |

:::note[GovCloud FIPS]
Some AWS GovCloud (US) service endpoints are FIPS-validated by default and others publish a separate `-fips` hostname; the AWS GovCloud (US) User Guide lists which applies to each service. VAMS does not require `useFips` in AWS GovCloud (US); the GovCloud configuration template sets it to `true`, which adds the AWS KMS (FIPS) interface endpoint described above. The API Gateway endpoint URL always uses the non-FIPS variant regardless of the `useFips` setting, as documented by AWS.
:::

:::note[AWS European Sovereign Cloud]
The AWS European Sovereign Cloud (`aws-eusc`) offers FIPS endpoints for only four services (AWS KMS, Amazon EFS, Amazon ElastiCache and AWS WAF), so configuration validation warns when `useFips` is `true` there. The shipped `config.template.eusovereign.json` sets it to `false`.
:::

## Next Steps

-   [Security Architecture](security.md) -- Encryption, authorization, and compliance
-   [AWS Resources](aws-resources.md) -- Complete resource inventory
-   [Architecture Overview](overview.md) -- High-level system design
