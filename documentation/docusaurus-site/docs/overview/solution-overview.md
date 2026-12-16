# Solution Overview

Visual Asset Management System (VAMS) is a purpose-built, AWS-native solution for managing, visualizing, and processing traditional files to specialized visual assets — including media, 3D models, point clouds, CAD files, geospatial data, IoT, and simulation environments — used in Physical AI and Spatial Computing.

Organizations working with 3D data face a common set of challenges: spatial assets are large and diverse in format, siloed across local systems and specialized tools, difficult to version or track lineage, and inaccessible to non-engineering teams that need them. VAMS solves the challenge of **spatial data sovereignty and access democratization** by providing a single pane of glass for an organization's spatial data source of truth.

Through a web interface, command-line tool, and REST API, VAMS enables any authorized user — not just engineers — to store, search, visualize, transform, and distribute visual assets without requiring specialized desktop software, restrictive licenses, or direct access to storage systems. The solution deploys entirely within your AWS account, ensuring full data sovereignty and control while supporting commercial AWS, AWS GovCloud (US), and AWS European Sovereign Cloud regions.

![VAMS Home Page](/img/home_page_20261109_v2.7.png)

### Data types

VAMS can store, manage, and version **any file type** — it is not limited to a fixed set of formats. However, the following data types have built-in viewer and pipeline support out of the box. Because VAMS is extensible through custom viewer plugins and processing pipelines, this list represents the current set of native integrations, not a limitation of the platform.

| Category                        | Formats with Built-in Viewer/Pipeline Support                                                  |
| ------------------------------- | ---------------------------------------------------------------------------------------------- |
| **3D Meshes**                   | glTF, GLB, OBJ, STL, FBX, PLY, DAE, 3DS, 3MF, AMF, OFF, WRL, BIM, 3DM¹                         |
| **CAD Models**                  | STEP, STP, IGES, IGS, BREP                                                                     |
| **BIM**                         | IFC, IFCZIP¹                                                                                   |
| **Point Clouds**                | E57, LAS, LAZ, PLY                                                                             |
| **Geospatial**                  | 3D Tiles tilesets (JSON); GeoTIFF / Cloud Optimized GeoTIFF (map view needs location services) |
| **Universal Scene Description** | USD, USDA, USDC, USDZ                                                                          |
| **Gaussian Splats**             | PLY (splat), SPZ, SOG                                                                          |
| **Robotics Data**               | MCAP, ROS 1 and ROS 2 bags (BAG, DB3), PX4 ULog (ULG, ULOG)¹                                   |
| **Documents and Media**         | PDF, images, video, audio, CSV, FCS, HTML, text                                                |
| **Any other file type**         | Stored and versioned in Amazon S3; viewable via custom viewer plugins                          |

¹ BIM (IFC, IFCZIP), Rhinoceros 3D (3DM) and robotics formats need `app.webUi.allowUnsafeEvalFeatures`, which the shipped templates leave off.

For the complete viewer-to-extension mapping, see [File Viewers](../concepts/viewers.md).

Associated data such as textures, materials, bills of materials, quality analysis data, temporal (4D) change data, and AI training labels can be managed as asset files or captured through the metadata and attribute system.

### Open-source extensibility

As an **open-source project** (Apache 2.0), VAMS is designed for extensibility. Organizations can integrate new viewer plugins, upstream data sources, downstream consumers, and custom workflow pipelines — adapting the platform to their specific requirements without vendor lock-in. Several ISVs have built commercial products on top of VAMS, and enterprise customers across defense, energy, manufacturing, and construction have adopted and contributed to the solution.

:::info[Runtimes and tooling]
For the runtime versions and build tooling VAMS deploys with, and the versions you need to install to deploy it, see [Prerequisites](../deployment/prerequisites.md) and the [Developer Guide](../developer/setup.md).
:::

---

## Key Capabilities

VAMS delivers the following core capabilities:

-   **Asset Management** -- Organize visual assets across databases with metadata, tagging, versioning, and relationship linking
-   **Interactive Visualization** -- View 3D models, point clouds, CAD files, Gaussian splats, USD scenes, robotics logs, and media files directly in the browser through 26 built-in viewer plugins
-   **Automated Processing** -- Execute pipelines for 3D conversion, metadata extraction, point cloud processing, point cloud labeling, preview thumbnail generation (3D files, images, TGA/TIFF and video), and AI-powered metadata generation
-   **Intelligent Search** -- Full-text and attribute-based search powered by Amazon OpenSearch Service, and natural-language (vector) search powered by Amazon Bedrock embeddings in a DynamoDB vector index, across assets and files
-   **Fine-Grained Access Control** -- Two-tier Attribute-Based and Role-Based Access Control (ABAC/RBAC) using Casbin policy enforcement
-   **Compliance Enforcement** -- Bind versioned compliance schemas to databases or assets, evaluate assets automatically, on demand, or in sweeps, and quarantine assets that fail `quarantine`-level rules, with approval-gated cascades and an audit trail
-   **Multi-Region Deployment** -- Deploy to AWS commercial regions, AWS GovCloud (US), or the AWS European Sovereign Cloud with full partition awareness
-   **Optional Add-ons** -- Synchronize data to Garnet Framework or Physna, or launch Amazon DCV desktops through the EDH Workstations add-on ([Add-ons Overview](../developer/addons-overview.md))

---

## Access Methods

VAMS provides three primary methods for interacting with your visual asset management system. Each method is designed for different use cases and user profiles.

| Feature               | Web Interface                        | Command Line Interface (CLI)                | Direct API Access                  |
| --------------------- | ------------------------------------ | ------------------------------------------- | ---------------------------------- |
| **Best for**          | Interactive use, visualization       | Automation, scripting, bulk operations      | Custom integrations, applications  |
| **Asset Management**  | Visual interface with drag-and-drop  | Programmatic control with 27 command groups | Full programmatic control via REST |
| **File Upload**       | Drag-and-drop with progress tracking | Advanced chunking and retry logic           | Custom upload with presigned URLs  |
| **3D Viewing**        | 26 interactive viewer plugins        | Not applicable                              | Not applicable                     |
| **Automation**        | Manual operations                    | Full automation with profile support        | Complete automation control        |
| **Bulk Operations**   | Limited                              | Optimized for bulk tasks                    | Custom bulk implementations        |
| **CI/CD Integration** | Not suitable                         | Designed for pipeline integration           | Full integration flexibility       |
| **Output Modes**      | Visual dashboard                     | JSON output mode (`--json-output`)          | Native JSON responses              |
| **Learning Curve**    | Minimal                              | Moderate                                    | Requires API knowledge             |

### Web Interface

The web-based interface provides an intuitive, browser-based experience for visual asset browsing, interactive 3D model viewing, drag-and-drop file uploads, workflow and pipeline management, and asset organization. The interface supports both dark and light themes, with dark mode as the default.

### Command Line Interface (VamsCLI)

The VamsCLI offers powerful automation capabilities through 27 command groups (26 core groups and the EDH Workstations add-on group) covering assets, databases, files, metadata, pipelines, workflows, executions, directory synchronization, search, permissions, compliance, user management, and API key management. It supports multi-environment profile management and machine-readable JSON output for scripting.

### Direct API Access

The REST API provides full programmatic access for custom application development, third-party system integrations, microservice architectures, and advanced workflow automation. All API endpoints are secured through a custom AWS Lambda authorizer with JWT validation and optional IP range restrictions.

---

## Supported Deployment Modes

VAMS supports three primary deployment modes to meet different organizational and regulatory requirements.

| Deployment Mode                  | Web Distribution                      | Search                                                                            | Key Characteristics                                                                                                                                                                                                          |
| -------------------------------- | ------------------------------------- | --------------------------------------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| **Commercial AWS**               | Amazon CloudFront + Amazon S3         | Amazon OpenSearch Serverless or Provisioned; natural-language search (default on) | Default mode. Full feature set including Amazon Location Service, AWS WAF, and all viewer plugins.                                                                                                                           |
| **AWS GovCloud (US)**            | Application Load Balancer + Amazon S3 | Amazon OpenSearch Provisioned; natural-language search (optional)                 | No Amazon CloudFront. Amazon API Gateway is FIPS-compliant by default, and `useFips` adds the AWS KMS FIPS interface VPC endpoint. VPC required. Supports full VPC isolation with VPC endpoints for restricted environments. |
| **AWS European Sovereign Cloud** | Application Load Balancer + Amazon S3 | Amazon OpenSearch Provisioned; no natural-language search                         | Deploys with the GovCloud guardrails (`app.govCloud.enabled: true`): no Amazon CloudFront, no Amazon Location Service, VPC required.                                                                                         |

:::warning[GovCloud Constraints]
AWS GovCloud deployments require `useGlobalVpc.enabled` set to `true`, `useCloudFront.enabled` set to `false`, and `useLocationService.enabled` set to `false`.
:::

---

## Architecture Overview

VAMS deploys as an AWS CloudFormation stack managed by AWS CDK, organized into nested stacks so that storage, authentication, the API, search, the web distribution, and each optional processing pipeline are provisioned as separable units.

```mermaid
graph TB
    User["User / Application"]

    subgraph "Web Distribution"
        CF["Amazon CloudFront<br/>(Commercial)"]
        ALB["Application Load Balancer<br/>(GovCloud)"]
    end

    subgraph "API Layer"
        APIGW["Amazon API Gateway<br/>REST API (v1)"]
        AUTH["Custom Lambda Authorizer<br/>(JWT + IP Validation)"]
    end

    subgraph "Compute"
        LAMBDA["AWS Lambda<br/>(Python 3.12)"]
        BATCH["AWS Batch Fargate<br/>(Pipeline Containers)"]
        SF["AWS Step Functions<br/>(Workflow Orchestration)"]
    end

    subgraph "Storage"
        S3["Amazon S3<br/>(Asset Buckets)"]
        DDB["Amazon DynamoDB<br/>(40+ Tables)"]
        OS["Amazon OpenSearch<br/>(Search Index)"]
    end

    subgraph "Security"
        COG["Amazon Cognito<br/>/ External OAuth"]
        KMS["AWS KMS<br/>(Encryption)"]
        WAF["AWS WAF<br/>(Optional)"]
    end

    subgraph "Optional Add-ons"
        ADDONAPI["Add-on API Functions"]
        ADDONSYNC["Add-on Sync Functions<br/>via Amazon SQS"]
    end

    User --> CF
    User --> ALB
    CF --> APIGW
    ALB --> APIGW
    APIGW --> AUTH
    AUTH --> LAMBDA
    LAMBDA --> DDB
    LAMBDA --> S3
    LAMBDA --> OS
    SF --> LAMBDA
    SF --> BATCH
    BATCH --> S3
    COG --> AUTH
    KMS --> S3
    KMS --> DDB
    WAF --> CF
    WAF --> ALB
    AUTH --> ADDONAPI
    DDB --> ADDONSYNC
    S3 --> ADDONSYNC
```

The request flow follows this path: users authenticate through Amazon Cognito or an external OAuth provider, then access the application through Amazon CloudFront (commercial) or an Application Load Balancer (GovCloud and European Sovereign Cloud). All API requests pass through the REST API, which invokes a custom Lambda authorizer for JWT validation and IP-based access control before routing to the appropriate Lambda handler.

For a detailed architecture diagram, see the [Architecture Components](../architecture/overview.md) section of the Developer Guide.

---

## Partner and Integration Ecosystem

VAMS integrates with a range of AWS partner solutions and open-source projects for extended visualization and processing capabilities.

### Open-Source Integrations

| Integration                                                                                                                                                 | Category          | Description                                                                                   |
| ----------------------------------------------------------------------------------------------------------------------------------------------------------- | ----------------- | --------------------------------------------------------------------------------------------- |
| [Online 3D Viewer](https://3dviewer.net/)                                                                                                                   | Viewer            | Generalized 3D model viewing for Rhinoceros, AMF, BIM, OFF, and VRML formats                  |
| [Potree](https://potree.github.io/)                                                                                                                         | Viewer + Pipeline | Point cloud viewing and processing for E57, LAS, and LAZ files                                |
| [BabylonJS](https://www.babylonjs.com/)                                                                                                                     | Viewer            | Gaussian splat visualization with WebXR support                                               |
| [PlayCanvas](https://playcanvas.com/)                                                                                                                       | Viewer            | Gaussian splat visualization with orbit camera and sorting                                    |
| [CesiumJS](https://cesium.com/platform/cesiumjs/)                                                                                                           | Viewer            | 3D Tileset viewing with geospatial capabilities                                               |
| [Needle Engine](https://needle.tools/)                                                                                                                      | Viewer            | USD (Universal Scene Description) viewing with WebAssembly support                            |
| [Three.js](https://threejs.org/)                                                                                                                            | Viewer            | Primary viewer for GLTF, GLB, OBJ, FBX, STL, STEP, IGES, and more                             |
| [Trimesh](https://trimesh.org/)                                                                                                                             | Pipeline          | 3D mesh conversion and metadata extraction                                                    |
| [CADQuery](https://github.com/CadQuery/cadquery)                                                                                                            | Pipeline          | Open-standard CAD conversion and metadata extraction                                          |
| [Strands Agents](https://strandsagents.com)                                                                                                                 | Pipeline          | Agent framework for the GenAI CAD STEP agent pipeline                                         |
| [Blender](https://www.blender.org/)                                                                                                                         | Pipeline          | Preview file generation and metadata extraction                                               |
| [3D Reconstruction Toolkit](https://github.com/aws-solutions-library-samples/guidance-for-open-source-3d-reconstruction-toolbox-for-gaussian-splats-on-aws) | Pipeline          | Gaussian splat generation from media files                                                    |
| [Point Cloud Object Detection on AWS](https://github.com/aws-samples/sample-point-cloud-object-detection-on-aws)                                            | Pipeline          | Object detection in point clouds with operator-supplied weights                               |
| [Garnet Framework](https://garnet-framework.tech/)                                                                                                          | Addon             | Data synchronization to external NGSI-LD knowledge graphs                                     |
| [Physna](https://physna.com/)                                                                                                                               | Addon             | One-way sync to Physna of supported 3D/CAD files and metadata for geometric 3D search         |
| [EDH](https://github.com/awslabs/engineering-development-hub)                                                                                               | Addon             | Amazon DCV desktops, desktop AMIs and container jobs on an EDH cluster                        |
| [Miris](https://miris.com/)                                                                                                                                 | Addon             | Progressive spatial streaming of USD assets in the file viewer, with an upload pipeline       |
| [NVIDIA Isaac Lab](https://github.com/isaac-sim/IsaacSim)                                                                                                   | Pipeline          | Reinforcement learning training and evaluation                                                |
| [FFmpeg](https://ffmpeg.org/)                                                                                                                               | Pipeline          | Audio extraction, FLAC encoding, and key-frame extraction from teardown videos (GPL-licensed) |

### Licensed Integrations

| Integration                                 | Category          | Description                                                           |
| ------------------------------------------- | ----------------- | --------------------------------------------------------------------- |
| [RapidPipeline](https://rapidpipeline.com/) | Pipeline          | Spatial data conversions and optimizations                            |
| [VNTANA](https://www.vntana.com/)           | Viewer + Pipeline | ModelOps for spatial data conversions, optimizations, and web viewing |
| [Veerum](https://veerum.com/)               | Viewer            | Advanced point cloud and 3D Tileset viewing                           |

:::tip[Extensibility]
VAMS is designed for extensibility. You can add custom viewer plugins, processing pipelines, and third-party integrations to tailor the system for your specific requirements. See the [Developer Guide](../developer/setup.md) for instructions on writing custom pipelines and viewer plugins.
:::

---

## Resources

| Resource                   | Link                                                                                                                      |
| -------------------------- | ------------------------------------------------------------------------------------------------------------------------- |
| **GitHub Repository**      | [github.com/awslabs/visual-asset-management-system](https://github.com/awslabs/visual-asset-management-system)            |
| **AWS Solutions Guidance** | [Visual Asset Management System on AWS](https://aws.amazon.com/solutions/guidance/visual-asset-management-system-on-aws/) |

---

## Additional links

### AWS Blog posts

-   [GPU-Accelerated Robotic Simulation Training with NVIDIA Isaac Lab in VAMS](https://aws.amazon.com/blogs/physical-ai/gpu-accelerated-robotic-simulation-training-with-nvidia-isaac-lab-in-vams/) — Learn how VAMS integrates with NVIDIA Isaac Lab for reinforcement learning training and evaluation on AWS GPU instances.
-   [Building Production-Ready 3D Pipelines with AWS VAMS and 4D Pipeline](https://aws.amazon.com/blogs/physical-ai/building-production-ready-3d-pipelines-with-aws-visual-asset-management-system-vams-and-4d-pipeline/) — Explore how to build scalable 3D processing pipelines using VAMS with partner integrations.
