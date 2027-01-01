# Architecture Overview

VAMS (Visual Asset Management System) is a serverless, event-driven application built on AWS that provides comprehensive management, visualization, and processing capabilities for 3D assets, point clouds, CAD files, and other visual content. This page describes the high-level architecture, key design principles, and supported deployment modes.

## High-Level Architecture

VAMS is organized into three distinct layers that separate concerns across the client interface, application deployment, and underlying AWS services.

```mermaid
graph TB
    subgraph Client Layer
        WebApp["React Web Application<br/>(Cloudscape UI)"]
        CLI["VAMS CLI Tool<br/>(Python Click)"]
        ExtAPI["External API Consumers"]
    end

    subgraph VAMS Deployment
        CF["Amazon CloudFront<br/>or ALB"]
        APIGW["Amazon API Gateway<br/>REST API (v1)"]
        AUTH["Custom Lambda Authorizer<br/>(JWT + IP Check)"]
        HANDLERS["Lambda Handlers<br/>(Casbin ABAC/RBAC)"]
        WORKFLOWS["AWS Step Functions<br/>(Pipeline Orchestration)"]
        SEARCH["Amazon OpenSearch<br/>(Serverless or Provisioned)"]
    end

    subgraph AWS Services
        DDB["Amazon DynamoDB<br/>(28+ Tables)"]
        S3["Amazon S3<br/>(Asset + Auxiliary Buckets)"]
        COG["Amazon Cognito<br/>or External OAuth IDP"]
        SNS["Amazon SNS<br/>(Event Notifications)"]
        SQS["Amazon SQS<br/>(Async Processing)"]
        BATCH["AWS Batch<br/>(Pipeline Compute)"]
        KMS["AWS KMS<br/>(Encryption)"]
    end

    WebApp --> CF
    CLI --> APIGW
    ExtAPI --> APIGW
    CF --> APIGW
    APIGW --> AUTH
    AUTH --> HANDLERS
    HANDLERS --> DDB
    HANDLERS --> S3
    HANDLERS --> WORKFLOWS
    WORKFLOWS --> BATCH
    HANDLERS --> SEARCH
    AUTH --> COG
    HANDLERS --> SNS
    SNS --> SQS
```

## Request Flow

Every authenticated request to VAMS follows a consistent path through the system, with two tiers of authorization enforced at each step.

```mermaid
sequenceDiagram
    participant User
    participant Distribution as CloudFront / ALB
    participant APIGW as API Gateway REST API
    participant Authorizer as Custom Lambda Authorizer
    participant Handler as Lambda Handler
    participant DB as DynamoDB / S3

    User->>Distribution: HTTPS Request
    Distribution->>APIGW: Forward to API Gateway
    APIGW->>Authorizer: Invoke Authorizer (JWT + IP)
    Authorizer->>Authorizer: Validate Token (Cognito/OAuth)
    Authorizer->>Authorizer: Check IP Allowlist (optional)
    Authorizer-->>APIGW: Allow / Deny
    APIGW->>Handler: Invoke Lambda Handler
    Handler->>Handler: Tier 1 - Casbin API Route Auth
    Handler->>DB: Query Resource
    Handler->>Handler: Tier 2 - Casbin Object Auth
    Handler-->>APIGW: API Gateway Response
    APIGW-->>Distribution: Forward Response
    Distribution-->>User: HTTPS Response
```

:::info[Two-Tier Authorization]
Every request is authorized at two levels. **Tier 1** checks whether the user's role grants access to the API route itself. **Tier 2** checks whether the user has permission to access the specific data entity being requested. Both tiers must allow for the request to succeed. This defense-in-depth model is enforced by the Casbin policy engine in every Lambda handler.
:::

## Key Architectural Principles

### Serverless-First Design

Core VAMS compute runs on serverless and managed services. AWS Lambda handles API request processing and event-driven logic. AWS Step Functions orchestrates multi-step pipeline workflows. AWS Batch manages container-based processing tasks on AWS Fargate, or on Amazon EC2 GPU instances for the GPU pipelines. This eliminates server management overhead and provides automatic scaling.

### Event-Driven Data Flow

VAMS uses event-driven patterns throughout the system. Amazon S3 event notifications trigger file indexing and workflow auto-execution. Amazon DynamoDB Streams drive search index updates through Amazon SNS and Amazon SQS queues. This decoupled architecture ensures that data changes propagate reliably without tight coupling between components.

### Defense-in-Depth Security

Security is enforced at every layer. The custom Lambda authorizer validates JWT tokens and optionally checks IP allowlists. The Casbin policy engine provides fine-grained ABAC/RBAC authorization within every handler. All data at rest is encrypted using AWS KMS or Amazon S3 managed keys. All data in transit requires TLS. For details, see the [Security Architecture](security.md) page.

### Multi-Partition Support

VAMS is designed to run on the commercial AWS, AWS GovCloud (US), and AWS European Sovereign Cloud partitions. A partition-aware service helper generates correct ARNs, endpoints, and service principals for any target partition. No AWS partition strings, service endpoints, or regional URLs are hardcoded anywhere in the codebase.

### Configuration-Driven Deployment

A centralized configuration system (`config.json`) controls which features, pipelines, and deployment options are enabled. Feature switches stored in Amazon DynamoDB propagate to the frontend at runtime, enabling conditional UI rendering without redeployment. See [Detailed Architecture](details.md) for the full configuration flow.

## Jobs

Long-running operations share one core Jobs layer instead of each owning a table, routes and status vocabulary. A job is one record in `JobsStorageTable` with one state machine (`QUEUED`, `RUNNING`, `SUCCEEDED`, `FAILED`, `CANCELLED`, `EXPIRED`). A feature registers a job kind (core, add-on or fork lane) that supplies its params model, its authorization checks, how to launch and cancel its backend, and how to read the backend's state. The `jobsService` function serves the `/jobs` routes for every kind. A kind whose backend is a workflow run delegates to the core workflow engine, so the execution queue and its limits apply. Jobs do not replace the workflow engine. See [Jobs API](../api/jobs.md).

## Deployment Modes

VAMS supports three deployment modes to accommodate different compliance and network isolation requirements.

| Deployment Mode                  | Web Distribution                      | API Access    | VPC      | Notes                                                                                                                                                               |
| -------------------------------- | ------------------------------------- | ------------- | -------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| **Commercial AWS**               | Amazon CloudFront + Amazon S3         | REST API (v1) | Optional | Default mode. Regional or private endpoint. Supports optional Amazon Location Service.                                                                              |
| **AWS GovCloud (US)**            | Application Load Balancer + Amazon S3 | REST API (v1) | Required | No Amazon CloudFront. Regional or private endpoint, FIPS-compliant by default. No Amazon Location Service. Supports full VPC isolation for restricted environments. |
| **AWS European Sovereign Cloud** | Application Load Balancer + Amazon S3 | REST API (v1) | Required | Deploys with the GovCloud guardrails. No Amazon CloudFront. No Amazon Location Service. Region exposes two Availability Zones.                                      |

In AWS GovCloud (US), Amazon API Gateway APIs are FIPS-compliant by default. The `app.useFips` option, which the GovCloud configuration template turns on, adds the AWS KMS FIPS interface VPC endpoint when VPC endpoints and AWS KMS CMK encryption are enabled; it does not move other VAMS service calls to FIPS endpoints. See [FIPS Endpoints](security.md#fips-endpoints).

:::note[GovCloud and EU Sovereign Cloud Requirements]
When deploying to AWS GovCloud (US) or the AWS European Sovereign Cloud, the VPC must be enabled, Amazon CloudFront must be disabled, and Amazon Location Service must be disabled.
:::

## Architecture Diagram

The following diagram provides a visual overview of the VAMS architecture across commercial and GovCloud/EU Sovereign Cloud deployments.

![VAMS Architecture Diagram](/img/Commercial-GovCloud-VAMS_Architecture.png)

## CDK Stack Organization

VAMS deploys as a set of nested AWS CloudFormation stacks managed by the AWS CDK. The root stack (`CoreVAMSStack`) creates every nested stack, and the diagram below shows the deployment order between them.

```mermaid
graph TD
    Core["CoreVAMSStack<br/>(Root Orchestrator)"]
    VPC["VPCBuilder<br/>(Conditional)"]
    Layers["LambdaLayers"]
    Storage["StorageResourcesBuilder<br/>(DynamoDB, S3, SNS, SQS, KMS)"]
    Names["ResourceNamesBuilder<br/>(SSM Resource Names)"]
    Auth["AuthBuilder<br/>(Cognito / OAuth)"]
    APIBuilder["ApiBuilder<br/>(Primary API Route Wiring)"]
    APIBuilder2["ApiBuilder2<br/>(Secondary API Route Wiring)"]
    APIBuilder3["ApiBuilder3<br/>(Audit Log Search and run-time<br/>bucket registration, when enabled)"]
    Search["SearchBuilder<br/>(OpenSearch, vector indexing, /search/nlp)"]
    Pipelines["PipelineBuilder<br/>(Processing Pipelines)"]
    Addons["AddonBuilder<br/>(Garnet Framework, Physna Sync,<br/>EDH Workstations, Miris Spatial Streaming)"]
    Custom["CustomBuilder<br/>(Fork Extension Point)"]
    API["RestApi<br/>(SpecRestApi + Authorizer)"]
    StaticWeb["StaticWeb<br/>(CloudFront or ALB, Conditional)"]
    Location["LocationService<br/>(Conditional)"]
    Features["CustomFeatureEnabledConfig<br/>(Feature Flags to DynamoDB)"]

    Core --> VPC
    Core --> Layers
    Core --> Storage
    Core --> Location
    Core --> Features
    Storage --> Names
    Storage --> Auth
    Names --> Auth
    Storage --> APIBuilder
    Names --> APIBuilder
    Storage --> APIBuilder2
    Names --> APIBuilder2
    Storage --> APIBuilder3
    Names --> APIBuilder3
    APIBuilder --> APIBuilder2
    Storage --> Search
    Names --> Search
    APIBuilder2 --> Search
    Storage --> Pipelines
    APIBuilder2 --> Pipelines
    Pipelines -.->|vectorSearch.enabled| Search
    Storage --> Addons
    Names --> Addons
    APIBuilder -.-> Addons
    APIBuilder2 -.-> Addons
    Storage --> Custom
    Names --> Custom
    Storage --> API
    Auth --> API
    APIBuilder --> API
    APIBuilder2 --> API
    APIBuilder3 --> API
    Search --> API
    Addons --> API
    Custom --> API
    Storage --> StaticWeb
    API --> StaticWeb
    Auth --> StaticWeb
    StaticWeb --> Location
```

:::tip[Stack Dependencies]
Each solid arrow is an explicit `addStackDependency()` call in `infra/lib/core-stack.ts`, drawn from the prerequisite stack to the stack that deploys after it; the arrows from the root mark the stacks that declare none, except LocationService, which declares its dependency on StaticWeb when the static web stack is built. The dashed arrows are declared only under a condition: AddonBuilder deploys after ApiBuilder only while an enabled add-on invokes a function built there and after ApiBuilder2 only while an enabled add-on registers a pipeline through the `vamsSchema` import function built there (the Miris upload pipeline), and SearchBuilder after PipelineBuilder only when `vectorSearch.enabled` is `true`. `SearchBuilder` depends on `ApiBuilder2`, whose `executeWorkflow` function name the vector indexing construct's system-workflow launcher invokes, and, when `vectorSearch.enabled` is `true`, on `PipelineBuilder` as well, so the vector reindex custom resource runs after the system pipelines it launches exist. CustomFeatureEnabledConfig declares no stack dependency; it reads the feature table and AWS KMS key from `storageResources`, so AWS CloudFormation orders it after StorageResourcesBuilder through those references. See [Nested Stack Dependency Chain](details.md#nested-stack-dependency-chain) for the stacks that are built only under certain configurations.
:::

## Next Steps

-   [Detailed Architecture](details.md) -- Authentication flow, data indexing, pipeline execution, and configuration flow
-   [AWS Resources](aws-resources.md) -- Complete inventory of deployed AWS resources
-   [Security Architecture](security.md) -- Encryption, authorization, CSP, and compliance
-   [Network Architecture](networking.md) -- VPC configuration, endpoints, and deployment modes
-   [Data Model](data-model.md) -- DynamoDB schemas, S3 organization, and OpenSearch indexes
