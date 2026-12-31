# Features

This page provides a comprehensive catalog of Visual Asset Management System (VAMS) features, organized by component. VAMS includes capabilities spanning the web interface, REST API, command line interface, backend services, processing pipelines, and infrastructure.

---

## Web Interface Features

The VAMS web interface is a React 18 application built with Vite and the AWS Cloudscape Design System. It provides a complete browser-based experience for asset management and visualization.

### Viewer Plugins

VAMS includes built-in viewer plugins across five categories (3D, Media, Document, Data, and Preview), covering 3D meshes, CAD, point clouds, Gaussian splats, USD, IFC/BIM models, and robotics logs (MCAP, ROS 1 and ROS 2 bags, PX4 ULog). Image viewing covers PNG, JPEG, GIF, SVG, WebP and BMP, and TIFF and TGA files that browsers cannot show are decoded in the page; NVIDIA MDL material files open as text. The plugin-based architecture supports lazy loading, per-plugin dependency management, automatic viewer selection based on file extension, and fullscreen mode. Two additional licensed viewers (VNTANA and VEERUM) provide commercial-grade rendering for GLB models and point clouds, and the Miris Spatial Streaming add-on streams USD files progressively from Miris.

For the complete list of supported file viewers and extensions, see [File Viewers](../concepts/viewers.md).

### Asset Management

-   **Database organization** -- Create and manage multiple databases, each with their own Amazon S3 bucket, metadata configuration, and access controls
-   **Asset versioning** -- Create, browse, compare, edit, archive, and unarchive asset versions with alias naming and comment fields
-   **Version selector** -- Filter the file manager and metadata views to display data from a specific stored version (read-only)
-   **Asset preview thumbnails** -- Display generated preview images in asset detail pages and search results
-   **Cross-database asset linking** -- Create relationships between assets across different databases
-   **File manager** -- Hierarchical file tree with folder expansion, file selection, copy, move, and rename operations
-   **Download as Zip** -- Package selected files, folders, or a whole asset, current or at an asset version, into one zip (ZIP64), tar, or tar.gz archive of up to 5 TiB built in the background, and download it from **Processed Download Queue** (`app.pipelines.useZipDownloads.enabled`)
-   **Drag-and-drop upload** -- Upload files and folders directly through the browser with progress tracking
-   **Metadata management** -- View and edit asset-level and file-level metadata with configurable schemas
-   **Tag management** -- Assign tags to assets using custom tag types for classification
-   **Comments** -- Rich text comments with collaborative review workflows
-   **Subscriptions** -- Subscribe to asset change notifications

### Search

-   **Full-text search** -- Search across asset names, descriptions, metadata fields, and file attributes
-   **Natural-language search** -- Describe what a file shows or contains and rank files by semantic similarity of their generated metadata, extracted text, and renders; works with or without Amazon OpenSearch (`VECTORSEARCH`)
-   **Asset and file search** -- Separate search scopes for assets and files with column-specific filters
-   **Search page views** -- A switch in the Assets and Files page title chooses an asset list or, when a search engine is enabled, a search view with a keyword / natural-language toggle
-   **Preview thumbnails in results** -- Visual asset identification directly in search result listings
-   **Result paging** -- Full result counts with proper pagination

### User Interface

-   **Dark and light themes** -- Toggle between dark mode (default) and light mode from the top navigation settings
-   **Responsive layout** -- AWS Cloudscape Design System components with consistent AWS console styling
-   **Split navigation** -- Admin sections split into "Admin - Auth" and "Admin - Data" categories
-   **Share URLs** -- Generate shareable URLs with toggle between URLs (Embedded Auth) for time-limited presigned access and URLs (API Stream) for long-lasting authorization token URIs
-   **Configurable display names** -- Customize terminology for "Asset", "Database", and "Comment" through the synonyms system
-   **Custom banner messages** -- Display organizational announcements via the `optionalBannerHtmlMessage` configuration

### Administration

-   **Amazon Cognito user management** -- Add, update, remove, and reset passwords for Amazon Cognito users directly from the web interface (no AWS Console required)
-   **API key management** -- Create, update, and delete API keys with user ID impersonation for application-to-application integration
-   **Role management** -- Create and manage roles with two-tier permission constraints
-   **Permission constraint management** -- Define and manage ABAC/RBAC constraints in the web interface; bulk JSON template import is available through the VAMS CLI ([`vamscli role constraint template import`](../cli/commands/permissions.md#role-constraint-template-import)) and the API
-   **Pipeline management** -- Create, edit, and delete processing pipelines with execution type selection (Lambda, SQS, EventBridge, DeadlineCloud)
-   **Workflow management** -- Design multi-step processing workflows with pipeline chaining
-   **Metadata schema management** -- Define and manage metadata schemas for assets, files, databases, and asset links
-   **Compliance management** -- Register compliance schemas, bind them to databases, review quarantined assets, approve cascades, and browse the compliance audit log; a per-database compliance overview and a per-asset Compliance tab show evaluation state

---

## API Features

VAMS exposes a REST API through Amazon API Gateway, secured by a custom Lambda authorizer.

### Core API Capabilities

| Domain           | Endpoints                                                | Description                                                                          |
| ---------------- | -------------------------------------------------------- | ------------------------------------------------------------------------------------ |
| Assets           | CRUD + download + stream                                 | Asset lifecycle management with version-aware operations                             |
| Asset Versions   | Create, update, archive, unarchive                       | Version management with alias naming and metadata restoration                        |
| Asset Links      | CRUD                                                     | Cross-database asset relationships                                                   |
| Databases        | CRUD                                                     | Database lifecycle with metadata and Amazon S3 bucket management                     |
| Files            | Upload, download, copy, move, delete                     | File operations with presigned URL generation                                        |
| Zip Downloads    | Create, list, get, URL, cancel, delete                   | Background archives of files, folders, or a whole asset                              |
| Metadata         | CRUD                                                     | Asset-level and file-level metadata with version support                             |
| Metadata Schemas | CRUD                                                     | Schema definitions for structured metadata validation                                |
| Tags             | CRUD                                                     | Tag assignment and management                                                        |
| Tag Types        | CRUD                                                     | Custom tag type definitions                                                          |
| Pipelines        | CRUD                                                     | Pipeline registration and configuration                                              |
| Workflows        | CRUD + execute                                           | Workflow design and execution                                                        |
| Compliance       | Schemas, bindings, evaluate, quarantine, cascades, audit | Schema-driven compliance evaluation, quarantine, cascade propagation and audit trail |
| Search           | Query                                                    | Full-text, attribute-based, and natural-language (vector) search                     |
| Comments         | CRUD                                                     | Asset-level comments                                                                 |
| Subscriptions    | CRUD                                                     | Change notification subscriptions                                                    |
| Auth             | Routes, constraints, roles, user-roles                   | Permission and authorization management                                              |
| Cognito Users    | CRUD + reset password                                    | User management (Amazon Cognito mode only)                                           |
| API Keys         | CRUD                                                     | API key lifecycle management                                                         |
| Config           | Amplify config, secure config, version                   | Runtime configuration and feature flags                                              |

### API Security

-   **Custom Lambda authorizer** with JWT token validation and optional IP range restrictions
-   **Two-tier authorization** enforcement on every request (API-level and object-level)
-   **Configurable rate limiting** with `globalRateLimit` (default: 50 requests per second) and `globalBurstLimit` (default: 100 requests per second)
-   **Presigned URL generation** for secure direct Amazon S3 access with configurable timeout
-   **CORS support** for cross-origin browser requests

### API Access Patterns

-   **Streaming downloads** with HTTP range-request support, optionally pinned to a specific file or asset version through the `versionId`, `assetVersionId`, and `assetVersionIdAlias` query parameters -- see [Files API](../api/files.md#stream-asset-file)
-   **Presigned URL downloads** for large file transfers
-   **Pagination** using `NextToken`-based continuation for list endpoints -- see [API Overview](../api/overview.md#pagination)
-   **Bulk constraint import** from JSON templates with server-side variable substitution -- see [Import constraint template](../api/auth.md#import-constraint-template) and [Permission templates](../developer/permissions.md#permission-templates)

---

## CLI Features

The VamsCLI is a Python-based command line tool built on the Click framework. It supports profile-based multi-environment configuration and machine-readable JSON output.

### Coverage

The CLI covers the same ground as the web interface: setup and authentication, profiles, feature queries, databases, assets, asset versions, asset links, files, directory synchronization, tags and tag types, metadata and metadata schemas, search, pipelines and their configuration templates, workflows and triggers, executions, roles and permission constraints, Amazon Cognito users, API keys, compliance (schemas, bindings, evaluation, quarantine, cascades, and the audit trail), and a set of industry-specific commands for bill-of-materials assembly, PLM XML import, and spatial GLB combination.

For the full list of command groups and every command in each, see the [Command Reference](../cli/command-reference.md).

### CLI Capabilities

-   **Profile management** -- Configure and switch between multiple VAMS environments
-   **JSON output mode** -- Use `--json-output` flag for machine-readable output in automation scripts
-   **Chunked file upload** -- Large file uploads with progress monitoring and retry logic
-   **Bulk operations** -- Efficient batch processing of assets, files, and metadata
-   **Permission template import** -- Import JSON constraint templates to provision a role's full constraint matrix in one step
-   **CI/CD integration** -- Headless operation mode for build pipeline integration

---

## Backend Features

### Authorization System

-   **Two-tier ABAC/RBAC** -- Attribute-Based and Role-Based Access Control using Casbin policy enforcement
-   **Tier 1 (API-level)** -- Controls access to API routes and web navigation paths
-   **Tier 2 (Object-level)** -- Controls access to specific data entities (databases, assets, pipelines, workflows, metadata schemas, tags, tag types, roles, user roles, and compliance schemas, evaluations and cascades)
-   **GLOBAL keyword** -- Apply constraints across all databases or resources
-   **Deny overlay** -- Layer deny constraints on top of allow constraints for exception-based access patterns
-   **Extension object types** -- A deployment can register object types and constraint fields for the entities its own extensions add; a registered type starts with no access for any role, administrators included, until a constraint grants it
-   **Pre-built templates** -- Pre-built permission profiles in `documentation/permissionsTemplates/`: database-admin, database-user, database-readonly, database-tag-admin, global-readonly, deny-tagged-assets, compliance-admin, compliance-readonly, compliance-global-admin; an add-on's own templates sit beside them (see each add-on's page)

### Metadata System

-   **Configurable schemas** -- Define metadata schemas for assets, files, databases, and asset links
-   **Auto-loaded defaults** -- Default schemas auto-loaded on deployment (configurable)
-   **Version-aware metadata** -- Metadata is versioned alongside asset versions
-   **Metadata on copy/move** -- File metadata is automatically carried forward during copy and move operations

### Audit and Logging

-   **Amazon CloudWatch audit log groups** -- Nine dedicated audit log groups for authentication, authorization, file upload, file download, file download (streamed), auth changes, auth other, actions, and errors
-   **AWS CloudTrail** -- Optional stack-level AWS CloudTrail logging (enabled by default)
-   **Structured logging** -- AWS Lambda Powertools for consistent log formatting and correlation

### Compliance

-   **Compliance schemas** -- Versioned `vams-rules-v1` rule sets with `pipeline`, `metadata`, `relationship`, `fileStructure`, `versionCoverage` and `assetAttributes` rule types and `quarantine`/`warn`/`inform` enforcement levels, scoped to a database or `GLOBAL`, with schema inheritance
-   **Evaluation** -- Automatic evaluation on asset create/update, on-demand evaluation, per-schema sweeps, and asynchronous pipeline rules that run a VAMS workflow and check its measurements against tolerances
-   **Quarantine** -- Quarantine of assets that fail `quarantine`-level rules, with release, documented exceptions, and an optional download block (`app.compliance.quarantineBlocksDownload`)
-   **Cascades** -- Approval-gated re-evaluation of an asset's downstream assets in dependency order
-   **Audit trail** -- Every compliance action recorded and queryable per asset, by event type and by time window

### Search Indexing

-   **Dual-index architecture** -- Separate Amazon OpenSearch indexes for assets (`vams-assets-v3`) and files (`vams-files-v3`)
-   **Event-driven indexing** -- Amazon SNS and Amazon SQS-based automatic index synchronization on asset and file changes
-   **Vector indexing** -- A single vector indexer writes per-file-version Amazon Bedrock embeddings published by the SYSTEM GenAI metadata pipeline into a DynamoDB vector index, tracking latest-version, archive, and delete lifecycle
-   **Preview file indexing** -- `str_previewfilekey` and `str_assetlocationkey` fields in search indexes for optimized UI rendering
-   **Re-index on deploy** -- Optional `app.openSearch.reindexOnCdkDeploy` and `app.vectorSearch.reindexOnCdkDeploy` flags rebuild the OpenSearch indexes or the vector table during a deployment, each independently; both reindexers can also be invoked directly on demand

---

## Pipeline Features

### Execution Types

Pipelines support four execution types for integration with different processing backends:

| Execution Type    | Invocation                                                 | Callback Support                              | Use Case                               |
| ----------------- | ---------------------------------------------------------- | --------------------------------------------- | -------------------------------------- |
| **Lambda**        | Synchronous or asynchronous AWS Lambda invocation          | Yes (native)                                  | Lightweight processing tasks           |
| **SQS**           | Asynchronous message to an Amazon SQS queue                | Optional (via AWS Step Functions Task Tokens) | External processing system integration |
| **EventBridge**   | Asynchronous event to an Amazon EventBridge bus            | Optional (via AWS Step Functions Task Tokens) | Event-driven architecture integration  |
| **DeadlineCloud** | Asynchronous job submission to an AWS Deadline Cloud queue | Required (via AWS Step Functions Task Tokens) | Render farm and batch job submission   |

:::note[Deadline Cloud availability]
The Deadline Cloud execution type requires `app.pipelines.deadlineCloudExecutionTypeEnabled` and deploys only in the commercial AWS partition. It is unavailable in AWS GovCloud and AWS European Sovereign Cloud deployments.
:::

### Built-In Pipelines

VAMS includes thirty-five built-in processing pipelines, each deployable through configuration flags. Pipeline families that ship several model variants register each variant as its own pipeline with its own flag. Pipelines whose category begins with `SYSTEM - ` are [system pipelines](../pipelines/system-pipelines.md), owned by the deployment and read-only through the API.

| Pipeline                                   | Config Flag                                        | Description                                                                                                                                                                                                  | Default  |
| ------------------------------------------ | -------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ | -------- |
| 3D Basic Conversion                        | `useConversion3dBasic`                             | Format conversion between 3D mesh formats using Trimesh                                                                                                                                                      | Enabled  |
| SYSTEM - GenAI Metadata Generation         | `useSystemGenAiMetadata`                           | Stored attributes and promoted `ext_*` attributes for every uploaded file of any type; Amazon Bedrock `genai_*` descriptive metadata with the GenAI layer on; embeddings for vector search                   | Enabled  |
| SYSTEM - GenAI Asset Summary               | `useSystemGenAiMetadata` (with `useGenAiAnalysis`) | Amazon Bedrock description of a whole asset or a folder from its files' generated descriptions, written as `genai_asset_*` metadata                                                                          | Enabled  |
| Coordinate Transform                       | `useConversionCoordinateTransform`                 | Point cloud coordinate reference system reprojection using PDAL and pyproj                                                                                                                                   | Disabled |
| COG Conversion                             | `useCogConversion`                                 | Georeferenced TIFF to a Cloud Optimized GeoTIFF in EPSG:3857 using GDAL, for the Search map                                                                                                                  | Disabled |
| Point Cloud Potree Viewer                  | `usePreviewPcPotreeViewer`                         | Potree octree generation for browser streaming                                                                                                                                                               | Disabled |
| Media Preview Thumbnail (SYSTEM - Preview) | `useMediaPreviews`                                 | JPEG previews for large images, TGA and TIFF files, and animated GIF previews for video; runs on the 3D thumbnail container and needs the Global VPC                                                         | Disabled |
| 3D Preview Thumbnail (SYSTEM - Preview)    | `usePreview3dThumbnail`                            | Animated GIF or static image preview generation                                                                                                                                                              | Disabled |
| 3D Gaussian Splat Toolbox                  | `useSplatToolbox`                                  | 3D Gaussian splat generation from images and video                                                                                                                                                           | Disabled |
| Video SOP/BOM Extraction                   | `useGenAiVideoSopBom`                              | Teardown-video transcription and SOP, LCA BOM, and lab summary extraction via Amazon Transcribe and Amazon Bedrock                                                                                           | Disabled |
| GenAI CAD STEP Agent                       | `useGenAiCadStepAgent`                             | Create or modify CAD STEP files from a prompt with a Strands agent on Amazon Bedrock AgentCore or AWS Batch                                                                                                  | Disabled |
| Image to 3D                                | `useImageTo3d`                                     | Image to 3D mesh generation with a selectable open-weight model or a Blender agent, with optional cleanup, colour and print-readiness stages to a watertight STL                                             | Disabled |
| Image to 3D: refine with the Blender agent | `useImageTo3d.models.blenderagent.enabled`         | The Blender agent's refine mode as a second pipeline: it takes a reconstruction model's mesh and the photograph and refines the mesh into one printable body; registered only with the Blender agent enabled | Disabled |
| NVIDIA Cosmos Text-to-World 2B v2          | `useNvidiaCosmos.modelsPredict.text2world2B_v2`    | Deprecated in v2.8.0. Video generation from text prompts using Cosmos-Predict2.5 2B                                                                                                                          | Disabled |
| NVIDIA Cosmos Text-to-World 14B v2         | `useNvidiaCosmos.modelsPredict.text2world14B_v2`   | Deprecated in v2.8.0. High-quality video generation from text prompts using Cosmos-Predict2.5 14B                                                                                                            | Disabled |
| NVIDIA Cosmos Video-to-World 2B v2         | `useNvidiaCosmos.modelsPredict.video2world2B_v2`   | Deprecated in v2.8.0. Video generation from video and text input using Cosmos-Predict2.5 2B                                                                                                                  | Disabled |
| NVIDIA Cosmos Video-to-World 14B v2        | `useNvidiaCosmos.modelsPredict.video2world14B_v2`  | Deprecated in v2.8.0. High-quality video generation from video and text input using Cosmos-Predict2.5 14B                                                                                                    | Disabled |
| NVIDIA Cosmos Reason 2B                    | `useNvidiaCosmos.modelsReason.reason2B`            | Deprecated in v2.8.0. Vision Language Model for video analysis and captioning using Cosmos-Reason2 2B                                                                                                        | Disabled |
| NVIDIA Cosmos Reason 8B                    | `useNvidiaCosmos.modelsReason.reason8B`            | Deprecated in v2.8.0. Vision Language Model for video analysis and reasoning using Cosmos-Reason2 8B                                                                                                         | Disabled |
| NVIDIA Cosmos Transfer 2B                  | `useNvidiaCosmos.modelsTransfer.transfer2B`        | Deprecated in v2.8.0. Style and content transfer with control signal conditioning using Cosmos-Transfer2.5 2B                                                                                                | Disabled |
| NVIDIA FoundationFlow scene flow           | `useNvidiaFoundationFlow`                          | Dense metric 3D scene flow between two RGB-D frames with NVIDIA FoundationFlow, for non-commercial research or evaluation use                                                                                | Disabled |
| NVIDIA Cosmos 3 Nano (16B)                 | `useNvidiaCosmos3.modelsOmni.nano16B`              | Omnimodal world-model generation using Cosmos3-Nano 16B                                                                                                                                                      | Disabled |
| NVIDIA Cosmos 3 Super (64B)                | `useNvidiaCosmos3.modelsOmni.super64B`             | Omnimodal world-model generation using Cosmos3-Super 64B                                                                                                                                                     | Disabled |
| NVIDIA Cosmos 3 Super Text2Image (64B)     | `useNvidiaCosmos3.modelsOmni.superText2Image64B`   | Image generation from text prompts using Cosmos3-Super 64B                                                                                                                                                   | Disabled |
| NVIDIA Cosmos 3 Super Image2Video (64B)    | `useNvidiaCosmos3.modelsOmni.superImage2Video64B`  | Video generation from an image and text prompt using Cosmos3-Super 64B                                                                                                                                       | Disabled |
| NVIDIA Cosmos 3 Edge (4B)                  | `useNvidiaCosmos3.modelsOmni.edge4B`               | Video and image generation from text or an image, and reasoning on a video or an image, on one GPU, using Cosmos3-Edge 4B                                                                                    | Disabled |
| NVIDIA Cosmos 3 Edge Reason (4B)           | `useNvidiaCosmos3.modelsOmni.edgeReason4B`         | Text answers and descriptions from a video or an image (reasoning), on one GPU, using Cosmos3-Edge 4B                                                                                                        | Disabled |
| NVIDIA Cosmos 3 Nano Reason (16B)          | `useNvidiaCosmos3.modelsOmni.nanoReason16B`        | Text answers and descriptions from a video or an image (reasoning) using Cosmos3-Nano 16B                                                                                                                    | Disabled |
| NVIDIA Gr00t N1.7 3B Fine-Tuning           | `useNvidiaGr00t.modelsFinetune.gr00tN1_7_3B`       | Fine-tuning and open-loop evaluation of the GR00T-N1.7-3B vision-language-action model (NVIDIA Open Model License) on GR00T LeRobot robot datasets                                                           | Disabled |
| Isaac Lab RL Training                      | `useIsaacLabTraining`                              | Reinforcement learning policy training using NVIDIA Isaac Lab                                                                                                                                                | Disabled |
| Isaac Lab RL Evaluation                    | `useIsaacLabTraining`                              | Evaluation of trained reinforcement learning policies using NVIDIA Isaac Lab                                                                                                                                 | Disabled |
| RapidPipeline 3D Processor                 | `useRapidPipeline.useEcs`                          | Licensed 3D model optimization and conversion on Amazon ECS                                                                                                                                                  | Disabled |
| RapidPipeline (EKS)                        | `useRapidPipeline.useEks`                          | Licensed 3D model optimization and conversion on Amazon EKS                                                                                                                                                  | Disabled |
| Zip Archive (SYSTEM - Utility)             | `app.pipelines.useZipDownloads.enabled`            | Streams selected files into a zip (ZIP64), tar, or tar.gz archive for Download as Zip, or into the asset as a new file                                                                                       | Disabled |
| VNTANA ModelOps 3D Optimization            | `useModelOps`                                      | Licensed 3D model optimization and conversion using the VNTANA engine                                                                                                                                        | Disabled |

:::note[Model variant flags]
A model variant flag takes effect only when its family flag is also enabled: `useNvidiaCosmos.enabled` for the Cosmos Predict, Reason, and Transfer variants, `useNvidiaCosmos3.enabled` for the Cosmos 3 variants, `useNvidiaGr00t.enabled` for the Gr00t variant, and `useImageTo3d.enabled` for the Image to 3D refine pipeline (`useImageTo3d.models.blenderagent.enabled`).
:::

### Pipeline Capabilities

-   **Auto-registration** -- Pipelines can auto-register with VAMS on deployment via CDK custom resources
-   **Auto-trigger on upload** -- Configurable automatic pipeline execution when new files are uploaded
-   **Workflow chaining** -- Chain multiple pipelines into multi-step workflows orchestrated by AWS Step Functions
-   **System pipelines** -- Pipelines and workflows a `vamsSchema` bundle marks `isSystem` are owned by the deployment: they are read-only through the API except for their `enabled` switches and template content, and a deployment re-asserts them
-   **Workflow execution locks** -- The `perAsset`, `perInputFile`, and `perInputFileVersion` concurrency restrictions lock the selected assets, files, or file versions for a run's duration, so a conflicting second execution is refused while the first is running
-   **Custom pipeline support** -- Register custom pipelines using the Lambda, SQS, EventBridge, or DeadlineCloud execution types

:::note[VPC Requirement]
Pipelines that use AWS Batch Fargate containers require `useGlobalVpc.enabled` to be set to `true`. VPC endpoints for AWS Batch, Amazon ECR, and Amazon ECR Docker are automatically created when pipelines are enabled.
:::

---

## Infrastructure Features

### Deployment Options

| Feature                       | Configuration                        | Description                                                                                 |
| ----------------------------- | ------------------------------------ | ------------------------------------------------------------------------------------------- |
| **Amazon CloudFront**         | `useCloudFront.enabled`              | Default web distribution with AWS-managed TLS certificate                                   |
| **CloudFront Custom Domain**  | `useCloudFront.customDomain`         | Custom domain with ACM certificate and optional Amazon Route 53 hosted zone                 |
| **Application Load Balancer** | `useAlb.enabled`                     | Alternative web distribution for GovCloud, EU Sovereign Cloud, and VPC-isolated deployments |
| **VPC**                       | `useGlobalVpc.enabled`               | Shared VPC with configurable CIDR range or external VPC import                              |
| **VPC Endpoints**             | `useGlobalVpc.addVpcEndpoints`       | Automatic VPC endpoint creation for all required AWS services                               |
| **External VPC Import**       | `useGlobalVpc.optionalExternalVpcId` | Import existing VPC with isolated, private, and public subnets                              |

### Security

| Feature                     | Configuration                                | Description                                                                                            |
| --------------------------- | -------------------------------------------- | ------------------------------------------------------------------------------------------------------ |
| **AWS KMS CMK Encryption**  | `useKmsCmkEncryption.enabled`                | Customer-managed KMS key for all storage resources                                                     |
| **External KMS Key**        | `useKmsCmkEncryption.optionalExternalCmkArn` | Import an existing AWS KMS CMK                                                                         |
| **AWS WAF**                 | `useWaf`                                     | Web Application Firewall protection for Amazon CloudFront or Application Load Balancer                 |
| **AWS KMS FIPS Endpoint**   | `useFips`                                    | Adds the AWS KMS FIPS interface VPC endpoint when VPC endpoints and AWS KMS CMK encryption are enabled |
| **IP Range Restrictions**   | `authorizerOptions.allowedIpRanges`          | Network-level access control via the custom Lambda authorizer                                          |
| **TLS Enforcement**         | Always on                                    | All Amazon S3 buckets deny non-TLS connections                                                         |
| **CDK Nag**                 | Always on                                    | AWS Solutions security compliance checks on all resources                                              |
| **AWS CloudTrail**          | `addStackCloudTrailLogs`                     | API-level audit logging (enabled by default)                                                           |
| **Content Security Policy** | Dynamic                                      | CSP headers generated based on deployment configuration                                                |

### Authentication Providers

| Provider                     | Configuration                              | Description                                      |
| ---------------------------- | ------------------------------------------ | ------------------------------------------------ |
| **Amazon Cognito**           | `authProvider.useCognito.enabled`          | Default authentication with user pool management |
| **Amazon Cognito with SAML** | `authProvider.useCognito.useSaml`          | SAML federation with Amazon Cognito              |
| **External OAuth2**          | `authProvider.useExternalOAuthIdp.enabled` | External identity provider with PKCE flow        |

### Feature Flags

VAMS uses a feature flag system to conditionally enable capabilities at deployment time. Feature flags are persisted to Amazon DynamoDB and read by the web interface at runtime.

| Feature Flag                    | Description                                                                                                                                                                                                                                                                                                                                                                                                                                              |
| ------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `GOVCLOUD`                      | Indicates AWS GovCloud deployment mode (also set for AWS European Sovereign Cloud deployments)                                                                                                                                                                                                                                                                                                                                                           |
| `ALLOWUNSAFEEVAL`               | Enables viewers requiring `unsafe-eval` CSP (Needle USD, SuperSplat Editor, ThatOpen IFC BIM, Robotics Data Viewer, Online 3D Viewer `.3dm`, Three.js CAD formats, Miris Spatial Streaming)                                                                                                                                                                                                                                                              |
| `LOCATIONSERVICES`              | Enables Amazon Location Service integration for map views                                                                                                                                                                                                                                                                                                                                                                                                |
| `ALBDEPLOY`                     | Indicates Application Load Balancer web distribution                                                                                                                                                                                                                                                                                                                                                                                                     |
| `CLOUDFRONTDEPLOY`              | Indicates Amazon CloudFront web distribution                                                                                                                                                                                                                                                                                                                                                                                                             |
| `NOOPENSEARCH`                  | Indicates Amazon OpenSearch is disabled                                                                                                                                                                                                                                                                                                                                                                                                                  |
| `AUTHPROVIDER_COGNITO`          | Indicates Amazon Cognito authentication                                                                                                                                                                                                                                                                                                                                                                                                                  |
| `AUTHPROVIDER_COGNITO_SAML`     | Indicates Amazon Cognito with SAML federation                                                                                                                                                                                                                                                                                                                                                                                                            |
| `AUTHPROVIDER_COGNITO_OIDC`     | Indicates Amazon Cognito with OIDC federation                                                                                                                                                                                                                                                                                                                                                                                                            |
| `AUTHPROVIDER_EXTERNALOAUTHIDP` | Indicates external OAuth2 authentication                                                                                                                                                                                                                                                                                                                                                                                                                 |
| `ZIPDOWNLOADS`                  | Enables the Download as Zip controls, the asset's **Processed Download Queue** tab, and the **Processed Download Queue** page. Emitted automatically when `app.pipelines.useZipDownloads.enabled` is `true`.                                                                                                                                                                                                                                             |
| `WORKFLOWQUEUE`                 | Caps the workflow runs in flight; a launch over the limit waits as `QUEUED`. Emitted automatically when `app.workflows.executionQueue.enabled` is `true`.                                                                                                                                                                                                                                                                                                |
| `AUDITLOGSEARCH`                | Enables the **Audit Log Search** page and its navigation item, the `vamscli audit` commands and the MCP audit tools. Emitted automatically unless `app.auditLogging.search.enabled` is `false` (the EU Sovereign Cloud template sets it `false`).                                                                                                                                                                                                        |
| `RUNTIMEBUCKETS`                | Enables registering, changing and removing asset buckets at run time through `POST /buckets/register` and `/buckets/{bucketId}`. Emitted only when `app.assetBuckets.runtimeRegistration.enabled` is `true` (off by default).                                                                                                                                                                                                                            |
| `UPLOADSESSIONS`                | Marks a deployment with resumable upload sessions (`app.uploadSessions.enabled`, default `true`). It is a capability marker for the web and CLI clients; the web client shows the **Transfers** page and panel when it is present.                                                                                                                                                                                                                       |
| `DEADLINECLOUD_PIPELINES`       | Enables the AWS Deadline Cloud pipeline execution type in the web interface. Emitted automatically when `app.pipelines.deadlineCloudExecutionTypeEnabled` is `true`.                                                                                                                                                                                                                                                                                     |
| `VECTORSEARCH`                  | Enables natural-language (vector) search: `POST /search/nlp`, the web toggle, and the CLI `search nlp` command. The MCP `search_nlp` tool is registered on every deployment and checks the switch before each call; when the switch is off the route does not exist, and the tool answers that natural-language search is not enabled (`FeatureDisabledError`) without calling the API. Emitted automatically when `app.vectorSearch.enabled` is `true`. |

An enabled add-on adds feature flags of its own, which are listed on the add-on's pages. See [Add-ons Overview](../developer/addons-overview.md).

### Additional Configuration

-   **API rate limiting** -- Configurable `globalRateLimit` and `globalBurstLimit` on Amazon API Gateway
-   **Presigned URL timeout** -- Configurable expiration for Amazon S3 presigned URLs (default: 86400 seconds)
-   **Token timeout** -- Configurable credential token timeout for Amazon Cognito (default: 3600 seconds)
-   **Metadata schema auto-loading** -- Control which default metadata schemas are loaded on deployment
-   **External asset buckets** -- Register existing Amazon S3 buckets with VAMS for asset management
-   **Custom Amazon S3 bucket policies** -- Additional bucket policy statements via `s3AdditionalBucketPolicyConfig.json`
-   **Add-ons** -- Optional, upstream-maintained integrations with external solutions and stand-alone components, enabled by configuration ([Add-ons Overview](../developer/addons-overview.md)): Garnet Framework integration for NGSI-LD digital twin data synchronization; Physna Sync add-on for one-way synchronization of supported 3D/CAD files and metadata to a Physna for geometric and semantic 3D search; the EDH Workstations add-on for Amazon DCV desktops on an EDH cluster; Miris Spatial Streaming add-on for streaming USD files from Miris in the file viewer; the licensed VNTANA and VEERUM viewers

### Fork Extension Points

An organization that runs its own fork of VAMS adds its own features in files that upstream VAMS ships empty and never edits, so merging an upstream release does not conflict with them. See [Extending VAMS in a Fork](../developer/customizing-vams.md).

-   **Backend and API** -- API routes, Lambda handlers and models, SSM resource names, upload deny-list entries (append-only), and permission object types with their constraint fields, which start with no access for any role until a constraint grants it
-   **Infrastructure** -- CDK resources in a nested stack of their own, feature switches and fork settings
-   **Web, CLI and MCP** -- web pages, routes and navigation, viewer plugins and their install steps, CLI commands and client methods, MCP tools
-   **Collision checks** -- an entry that duplicates a core route, resource-name key, feature switch, object type, constraint field, CLI command or viewer is refused rather than replacing the core one
-   **Add-on files** -- the optional add-ons (Physna, Garnet, EDH Workstations, Miris Spatial Streaming) and the licensed viewers (VNTANA, VEERUM) live in add-on files beside the core lists, so add-on code stays off the path of core changes
