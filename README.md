# Visual Asset Management System (VAMS)

![Logo](./web/logo_dark.png#gh-light-mode-only)
![Logo](./web/logo_white.png#gh-dark-mode-only)

![Build](https://github.com/awslabs/visual-asset-management-system/actions/workflows/ci.yml/badge.svg)
![License](https://img.shields.io/badge/license-Apache%202.0-green)

**[📖 Read the Documentation](https://awslabs.github.io/visual-asset-management-system/)**

## _Notice_

_Visual Asset Management System (VAMS) is an accelerator solution that is non-production-grade at its default. It is community-maintained and community-supported only, though security issues may receive regular fixes. Consult with your organization's security team prior to production use._

_VAMS is categorized as an AWS Spatial Data Plane solution._

## Introduction

**Visual Asset Management System (VAMS)** is a purpose-built, AWS-native solution for managing, visualizing, and processing traditional files to specialized visual assets — including media, 3D models, point clouds, CAD files, geospatial data, IoT, and simulation environments — used in Physical AI and Spatial Computing.

Organizations working with 3D data face a common set of challenges: spatial assets are large and diverse in format, siloed across local systems and specialized tools, difficult to version or track lineage, and inaccessible to non-engineering teams that need them. VAMS solves the challenge of **spatial data sovereignty and access democratization** by providing a single pane of glass for an organization's spatial data source of truth.

Through a web interface, command-line tool, REST API, and MCP server for AI agents, VAMS enables any authorized user — not just engineers — to store, search, visualize, transform, and distribute visual assets without requiring specialized desktop software, restrictive licenses, or direct access to storage systems. The solution deploys entirely within your AWS account as a serverless CDK stack, ensuring full data sovereignty while supporting commercial AWS, AWS GovCloud (US), and AWS European Sovereign Cloud regions.

VAMS can store, manage, and version **any file type**. It includes built-in viewer and pipeline support for 3D meshes (glTF, OBJ, STL, FBX), CAD models (STEP, BREP), point clouds (E57, LAS, LAZ), USD scenes, gaussian splats, IFC/BIM models, georeferenced TIFFs (GeoTIFF, COG), robotics logs (MCAP, ROS bags, PX4 ULog), documents, images, video, and audio, some of them behind a configuration option. Because the platform is extensible through custom viewer plugins and processing pipelines, this represents the current set of native integrations — not a limitation. Associated data such as textures, bills of materials, quality analysis data, and temporal (4D) change tracking can be managed as files or captured through the metadata system.

As an **open-source project**, VAMS is designed for extensibility. Organizations can integrate new viewer plugins, upstream data sources, downstream consumers, and custom workflow pipelines — adapting the platform to their specific requirements without vendor lock-in. Several ISVs have built commercial products on top of VAMS, and enterprise customers across defense, energy, manufacturing, and construction have adopted and contributed to the solution.

_Use cases include:_

-   **Defense and Public Sector** — Digital twins, environment scanning, training and simulation with GovCloud deployment support
-   **Energy and Utilities** — Facility scanning, part replacement tracking, corrosion detection, and maintenance data management at terabyte scale
-   **Construction and AEC** — Live LiDAR scans compared against design plans, BIM management, and build-to-spec verification
-   **Manufacturing** — Digital twins of facilities, equipment fitting analysis, CAD centralization with metadata extraction
-   **Robotics and Physical AI** — Simulation environments, training data management, and AI model training or deployments with NVIDIA WFM/VLA/VLM models
-   **Digital Twins** — Versioned facility scans, BIM models, and point clouds with automated viewer generation and knowledge graph integration
-   **AR/VR/XR and Media** — Optimized 3D content distribution with format conversion, gaussian splatting, and LOD generation
-   **AI and Machine Learning** — Managing and curating training datasets with metadata tagging and automated labeling pipelines
-   **Geospatial** — LiDAR, photogrammetry, and imagery with location-based search and map visualization

## Overview

### Key capabilities

-   **Centralized storage** — Manage 3D models, point clouds, CAD files, and media in Amazon S3 with versioning and access control
-   **Interactive visualization** — View assets in the browser with 26 built-in viewer plugins (Three.js, Potree, Cesium, USD, Gaussian Splat, and more), and compare text files and versions side by side
-   **Automated processing** — Transform assets using configurable pipelines backed by AWS Lambda, Amazon SQS, Amazon EventBridge, or AWS Deadline Cloud, including preview thumbnails for 3D files, images, TGA/TIFF and video
-   **Point cloud labeling** — An optional GPU pipeline detects objects in E57, LAS, LAZ and PLY point clouds with a 3D detection model whose weights you supply, and writes labeled 3D boxes beside the file as a detections sidecar
-   **AI-generated metadata** — A system pipeline records each uploaded file's technical attributes and its map location from GPS or geo data, and writes a description and keywords with Amazon Bedrock
-   **Intelligent search** — Full-text and metadata search powered by Amazon OpenSearch, natural-language search powered by Amazon Bedrock embeddings, and map-based geographic views
-   **Fine-grained permissions** — Attribute-based and role-based access control (ABAC/RBAC) at both API and data entity levels
-   **Compliance and audit** — Check assets against versioned compliance rules, quarantine assets that fail, and search the audit log
-   **Bulk download** (optional) — Download selected files, folders or whole assets as one zip or tar archive
-   **AI agent access** — An MCP server, run locally or self-hosted for remote clients with per-user OAuth sign-in, gives AI agents VAMS tools
-   **Optional add-ons** — Synchronize data to Garnet Framework or Physna, launch Amazon DCV desktops such as NVIDIA Isaac Sim through EDH Workstations, or stream USD files with Miris Spatial Streaming
-   **Multi-region deployment** — Deploy to AWS commercial regions, AWS GovCloud (US), or the AWS European Sovereign Cloud; available features differ by partition (see the [Configuration Reference](https://awslabs.github.io/visual-asset-management-system/deployment/configuration-reference))

## Screenshots

|                                                Asset Search                                                 |                                                                         Asset Detail                                                                          |                                              Asset Versioning                                               |
| :---------------------------------------------------------------------------------------------------------: | :-----------------------------------------------------------------------------------------------------------------------------------------------------------: | :---------------------------------------------------------------------------------------------------------: |
| ![Asset search table view](./documentation/docusaurus-site/static/img/asset_search_table_20261110_v2.7.png) | ![Asset detail page with the file manager and its file operations menu](./documentation/docusaurus-site/static/img/file_manager_operations_20261207_v2.7.png) | ![Asset versions tab](./documentation/docusaurus-site/static/img/view_asset_versions_tab_20261207_v2.7.png) |

|                                              File Viewer                                              |                                                     Map View                                                      |                                             Natural-Language Search                                              |
| :---------------------------------------------------------------------------------------------------: | :---------------------------------------------------------------------------------------------------------------: | :--------------------------------------------------------------------------------------------------------------: |
| ![File viewer page](./documentation/docusaurus-site/static/img/view_file_page_usdz_20261109_v2.7.png) | ![Asset search map view](./documentation/docusaurus-site/static/img/asset_search_mapView__dark_20261110_v2.7.png) | ![Natural-language search results](./documentation/docusaurus-site/static/img/search_nlp_mode_20261110_v2.7.png) |

|                                                                         Isaac Sim Workstation                                                                         |                                                  Audit Log Search                                                  |
| :-------------------------------------------------------------------------------------------------------------------------------------------------------------------: | :----------------------------------------------------------------------------------------------------------------: |
| ![A simulation playing in Isaac Sim on an EDH workstation desktop](./documentation/docusaurus-site/static/img/edh_workstation_isaacsim_simulation_20261112_v2.7.webp) | ![Audit log search results](./documentation/docusaurus-site/static/img/audit_log_search_results_20261208_v2.7.png) |

## Architecture

![Architecture](./documentation/diagrams/Commercial-GovCloud-VAMS_Architecture.png)

VAMS deploys as a serverless architecture using AWS CDK with 16 core nested CloudFormation stacks. Core services include Amazon API Gateway, AWS Lambda, Amazon DynamoDB, Amazon S3, Amazon OpenSearch, and Amazon Cognito.

## Quick start

### Prerequisites

-   Python 3.12+, Docker (or a Docker-compatible CLI such as [Finch](https://runfinch.com/) or [Podman](https://podman.io/)), Node.js 22+, npm 11 (11.10.0 or later; npm 12 is not supported), AWS CLI
-   The AWS CDK CLI is pinned in `infra/package.json` and installed with the `infra/` dependencies; the commands below run it as `npx cdk`

### Deploy

```bash
# 1. Build the web application
#    Viewer plugins are baked in at build time from
#    web/src/visualizerPlugin/config/viewerConfig.json; the shipped defaults work unedited.
#    To change which viewers ship, edit it before building.
#    See documentation/docusaurus-site/docs/additional/viewer-plugins.md
cd web && nvm use && npm install && npm run build

# 2. Install CDK dependencies
cd ../infra && npm install

# 3. Bootstrap CDK (first time only)
#    This Quick start deploys to us-east-1. The Region is env.region in config.json, or
#    your AWS CLI default Region when env.region is empty (as shipped).
#    For any other Region, including AWS GovCloud (US) and the AWS European Sovereign
#    Cloud, and for importing an existing VPC, follow the Bootstrap step in
#    documentation/docusaurus-site/docs/deployment/deploy-the-solution.md
npx cdk bootstrap aws://ACCOUNT_ID/us-east-1

# 4. Configure deployment (edit infra/config/config.json)
#    See documentation/docusaurus-site/docs/deployment/configuration-reference.md

# 5. Deploy
#    -c configFile names the configuration file in infra/config/ to deploy (default: config.json)
npx cdk deploy --all --require-approval never -c configFile=config.json
```

After deployment, find your URL in the CDK output and check your email for temporary credentials.

> For detailed instructions, see the [Deployment Guide](https://awslabs.github.io/visual-asset-management-system/deployment/deploy-the-solution).

## Documentation

Comprehensive documentation is available in the [`documentation/docusaurus-site/`](./documentation/docusaurus-site/) directory, built with [Docusaurus](https://docusaurus.io/).

To view locally:

```bash
cd documentation/docusaurus-site
npm install
npm run start
```

Then open `http://localhost:3000/visual-asset-management-system/` in your browser.

### Documentation sections

| Section                                                                                                   | Description                                                |
| --------------------------------------------------------------------------------------------------------- | ---------------------------------------------------------- |
| [Solution Overview](https://awslabs.github.io/visual-asset-management-system/overview/solution-overview)  | What VAMS is and its capabilities                          |
| [Core Concepts](https://awslabs.github.io/visual-asset-management-system/concepts/overview)               | Databases, Assets, Files, Pipelines, Metadata, Permissions |
| [Architecture](https://awslabs.github.io/visual-asset-management-system/architecture/overview)            | Architecture diagrams, AWS resources, security, networking |
| [Deployment Guide](https://awslabs.github.io/visual-asset-management-system/deployment/prerequisites)     | Prerequisites, configuration, deploy, update, uninstall    |
| [User Guide](https://awslabs.github.io/visual-asset-management-system/user-guide/getting-started)         | Web interface, asset management, search, metadata          |
| [CLI Reference](https://awslabs.github.io/visual-asset-management-system/cli/getting-started)             | Installation, command reference, automation                |
| [Pipelines](https://awslabs.github.io/visual-asset-management-system/pipelines/overview)                  | Built-in pipelines and custom pipeline development         |
| [Developer Guide](https://awslabs.github.io/visual-asset-management-system/developer/setup)               | Backend, frontend, CDK, and viewer plugin development      |
| [API Reference](https://awslabs.github.io/visual-asset-management-system/api/overview)                    | Complete REST API documentation                            |
| [Troubleshooting](https://awslabs.github.io/visual-asset-management-system/troubleshooting/common-issues) | Common issues, known limitations, FAQ                      |

## Access methods

|                      | Web Interface                  | CLI (`vamscli`)          | REST API                  | MCP server (`vams-mcp`)                     |
| -------------------- | ------------------------------ | ------------------------ | ------------------------- | ------------------------------------------- |
| **Best for**         | Interactive use, visualization | Automation, scripting    | Custom integrations       | AI agents, local or remote                  |
| **Asset management** | Visual interface               | Programmatic control     | Full programmatic control | Agent tools; write and delete tools opt-in  |
| **3D viewing**       | 26 interactive viewers         | N/A                      | N/A                       | N/A                                         |
| **Automation**       | Manual                         | Full automation          | Complete control          | Agent-driven, on the user's own permissions |
| **CI/CD**            | Not suitable                   | Designed for integration | Full flexibility          | Not suitable                                |

## Partner integrations

**Open source:** Online 3D Viewer, CesiumJS, Potree, BabylonJS, PlayCanvas, Needle Engine, Three.js, Trimesh, CadQuery, Strands Agents, Blender, 3D Reconstruction Toolkit, Point Cloud Object Detection on AWS, Garnet Framework, NVIDIA Isaac Lab / Cosmos / Gr00t, VAMS Isaac Sim connector, EDH (GPU DCV workstations)

**Licensed:** [RapidPipeline](https://rapidpipeline.com/), [VNTANA](https://www.vntana.com/), [Veerum](https://veerum.com/), [Physna](https://physna.com/), [Miris](https://miris.com/)

## Configuration

See the [Configuration Reference](https://awslabs.github.io/visual-asset-management-system/deployment/configuration-reference) for all deployment options, or start with one of the provided templates:

-   `infra/config/config.template.commercial.json` — AWS commercial regions
-   `infra/config/config.template.govcloud.json` — AWS GovCloud (US)
-   `infra/config/config.template.eusovereign.json` — AWS European Sovereign Cloud

## Uninstall

```bash
cd infra
npx cdk destroy --all
```

Some resources (S3 buckets, DynamoDB tables) are retained by default. See the [Uninstall Guide](https://awslabs.github.io/visual-asset-management-system/deployment/uninstall) for complete cleanup instructions.

## Security

VAMS follows the [AWS Shared Responsibility Model](https://aws.amazon.com/compliance/shared-responsibility-model/). See the [Security documentation](https://awslabs.github.io/visual-asset-management-system/architecture/security) for details on authentication, authorization, encryption, and compliance.

## Costs

Costs depend on deployment configuration, data volume, and usage patterns. See the [Cost Estimation guide](https://awslabs.github.io/visual-asset-management-system/overview/costs) for detailed breakdowns, including every pipeline, feature and add-on option.

The cheapest VAMS deployment costs about $20/month while idle and about $50/month for a small team (US East (N. Virginia) on-demand prices; 10 users, 50,000 API requests, 1,000 new file versions, 10 GB in Amazon S3, and search in use 2 hours a working day). Start from `infra/config/config.template.commercial.json`, which keeps Amazon CloudFront, AWS WAF and the stack AWS CloudTrail trail, and set:

-   `app.openSearch.useServerless`: `nextGen: true`, `minIndexingOcu: 0`, `minSearchOcu: 0`, `maxIndexingOcu: 2`, `maxSearchOcu: 2`, so next-generation Amazon OpenSearch Serverless scales to zero and bills only storage while idle
-   `app.vectorSearch.enabled`, `app.pipelines.useSystemGenAiMetadata.enabled` and `app.pipelines.useConversion3dBasic.enabled`: `false` (every other pipeline and every add-on is already off)
-   `app.useGlobalVpc.enabled` and `app.useLocationService.enabled`: `false`

AWS WAF is optional (`app.useWaf`) and is $18 of the idle cost; turning it off saves that but leaves the web app and the API without a web ACL. From February 1, 2027, AWS WAF bills per protected resource instead of per web ACL and rule, and the two resources VAMS protects cost about $14.60/month, so the cheapest deployment costs about $17/month idle and $46/month for the small team. Turning Amazon OpenSearch off as well (`app.openSearch.useServerless.enabled: false`) is cheaper still, about $24/month for the same small team ($21 from February 2027), without keyword search. See [Cheapest configuration](https://awslabs.github.io/visual-asset-management-system/overview/costs#cheapest-configuration) for the full configuration, each line of the estimate and its assumptions.

The commercial template as shipped holds Amazon OpenSearch Serverless at 2 indexing and 2 search OCUs, about $700/month before any use. Any pipeline that needs the VPC adds its interface endpoints, about $175/month at two Availability Zones before any job runs; NAT gateways and GPU pipelines add more.

Natural-language (vector) search, on in the commercial template, has no hourly charge of its own: each new file version costs about $0.01-0.05 to analyze and embed, and each query about $0.0001 (US East (N. Virginia) estimates). Its optional Fargate renderer requires a VPC, whose interface endpoints add about $175/month. See [Natural-language (vector) search costs](https://awslabs.github.io/visual-asset-management-system/overview/costs#natural-language-vector-search).

## Contributing

See [CONTRIBUTING.md](./CONTRIBUTING.md) for how to contribute.

## Content Security Legal Disclaimer

The sample code; software libraries; command line tools; proofs of concept; templates; or other related technology (including any of the foregoing that are provided by our personnel) is provided to you as AWS Content, as defined in the [Online Customer Agreement](https://aws.amazon.com/agreement/), or the relevant written agreement between you and AWS (whichever applies). You should not use this AWS Content in your production accounts, or on production or other critical data. You are responsible for testing, securing, and optimizing the AWS Content, such as sample code, as appropriate for production grade use based on your specific quality control practices and standards. Deploying AWS Content may incur AWS charges for creating or using AWS chargeable resources, such as running Amazon EC2 instances or using Amazon S3 storage.

## Operational Metrics Collection

To measure the performance of this solution, and to help improve and develop AWS Content, AWS may collect and use anonymous operational metrics related to your use of this AWS Content. We will not access Your Content, as is defined in the [Online Customer Agreement](https://aws.amazon.com/agreement/). Data collection is subject to the [AWS Privacy Policy](https://aws.amazon.com/privacy/). You may opt-out of the operational metrics being collected and used by removing the tag(s) starting with "uksb-" or “SO” from the description(s) in any CloudFormation templates or CDK TemplateOptions.

## License

This project is licensed under the Apache-2.0 License. See [LICENSE](./LICENSE) and [NOTICE.md](./NOTICE.md) for details.

Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.

Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
