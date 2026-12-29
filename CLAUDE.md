# VAMS - Visual Asset Management System

This is the root-level Claude Code steering document for VAMS. It is auto-loaded in every session and provides the project-wide context that all agents need. For component-specific details, see the `CLAUDE.md` files in each subdirectory.

## 🏗️ **Project Overview**

VAMS is an AWS-native Visual Asset Management System for managing, visualizing, and processing 3D assets, point clouds, CAD files, and other visual content. It deploys as a CloudFormation/CDK stack with:

-   **React frontend** (`web/`) — Cloudscape UI, many viewer plugins for 3D/media
-   **Python Lambda backend** (`backend/`) — Casbin ABAC/RBAC auth, DynamoDB, S3
-   **CDK TypeScript infrastructure** (`infra/`) — the core nested stacks listed in `infra/lib/core-stack.ts` plus one per enabled pipeline and add-on, multi-partition support
-   **Python CLI tool** (`tools/VamsCLI/`) — Click framework, profile-based config
-   **Processing pipelines** (`backendPipelines/`) — 3D conversion, coordinate transform, TIF to Cloud Optimized GeoTIFF (COG) conversion, SYSTEM GenAI metadata generation (Amazon Bedrock analysis, attributes, and vector-search embeddings for every uploaded file: dedicated extraction for the types it recognizes, a generic probe for the rest) and its asset summary (one description of a whole asset or folder from its files' descriptions), video SOP/BOM extraction, GenAI CAD STEP agent (Strands), Gaussian splatting, point cloud, SYSTEM 3D preview thumbnails, media previews (images, TGA/TIFF, video; `useMediaPreviews`), NVIDIA Cosmos Predict, NVIDIA Cosmos Reason, NVIDIA Cosmos Transfer, NVIDIA Cosmos 3 (omni), NVIDIA FoundationFlow scene flow, NVIDIA GR00T N1.7 fine-tuning, NVIDIA Isaac Lab training, image to 3D, the zipArchive system pipeline (Download as Zip), and more
-   **Add-ons** (`infra/lib/nestedStacks/addon/`, `backend/backend/handlers/addon/`) — optional, feature-gated integrations deployed from their own nested stacks: Garnet Framework, Physna Sync, EDH Workstations, Miris Spatial Streaming (see `documentation/docusaurus-site/docs/developer/addons-overview.md`)

### **Version Info**

VAMS version: see `infra/config/config.ts` and `tools/VamsCLI/vamscli/version.py`. Python 3.12 (Lambda), 3.13+ (dev). Node 22.x (Lambda). npm `>=11.10.0 <12` (11.10.0 adds min-release-age support; npm 12 skips dependency install scripts that no `allowScripts` entry approves, so `engines.npm` and `engine-strict` refuse it). React 18.3 (Vite build). Pydantic **1.10.13 (v1, NOT v2)** — uses `@root_validator`, `@validator`, `class Config`. CDK: `aws-cdk-lib`.

**Rolling the VAMS version** — the version string is duplicated across ten files; update all of them together in the same change:

1. Root `package.json` (`"version"` field)
2. Root `package-lock.json` (both `project-root` `"version"` fields: top-level and `packages[""]`)
3. `infra/config/config.ts` (`VAMS_VERSION` constant)
4. `tools/VamsCLI/vamscli/version.py` (both `__version__` and `CLI_VERSION`)
5. `tools/VamsCLI/tests/test_log_redaction.py` (the `vamscli/X.Y.Z` User-Agent fixture value and its assertion)
6. `tools/VamsMCP/pyproject.toml` (`[project]` `version`)
7. `tools/VamsMCP/vams_mcp/__init__.py` (`__version__` — what the running MCP server reports; Pattern 7 rule 6)
8. `documentation/VAMS_API.yaml` (`info.version`; `infra/test/config/vamsVersionSync.test.ts` checks it)
9. `tools/VamsIamRoles/vams_iam_roles/__init__.py` (`__version__`; the package metadata reads it, so there is no second copy)
10. `tools/VamsMCP/uv.lock` (the `version` of the `vams-mcp` package entry, which records the `pyproject.toml` version)

The sub-package `package.json`/`package-lock.json` files under `infra/`, `web/`, and `documentation/docusaurus-site/` carry their own versions and are not part of the roll, nor are third-party pins that happen to share the digits (`urllib3`, `pdal`, `cadquery`). Each release also gets a new `## [X.Y.Z] (YYYY-MM-DD)` section at the top of `CHANGELOG.md` and a matching row plus `### X.Y.Z` section in `documentation/docusaurus-site/docs/additional/revisions.md`.

---

## 📁 **Directory Structure**

> **Maintenance note:** Update this tree when adding or removing top-level directories, components, or tools. See Rule 11.

```
root/
├── CLAUDE.md                  # THIS FILE - project-wide guide
├── web/                       # React frontend (Cloudscape, TypeScript, Vite)
│   └── CLAUDE.md              # Frontend development guide (src/addons/ add-on lane, src/custom/ fork lane)
├── backend/                   # Python Lambda handlers
│   └── CLAUDE.md              # Backend development guide (common/addon*.py add-on lane, backend/custom/ fork lane)
├── infra/                     # CDK TypeScript infrastructure
│   └── CLAUDE.md              # CDK development guide (common/addon*.ts add-on lane, common/custom*.ts fork lane)
├── tools/
│   ├── VamsCLI/               # Python CLI tool
│   │   └── CLAUDE.md          # CLI development guide
│   ├── VamsMCP/               # MCP server exposing the VAMS API as agent tools (reuses vamscli)
│   │   └── CLAUDE.md          # MCP development guide
│   ├── VamsIamRoles/          # Standalone `vams-iam-roles` tool: cdk.out of a VAMS synth -> plan of pre-created IAM roles
│   │   └── CLAUDE.md          # IAM roles tool development guide (stdlib only, trust guard, golden bundles)
│   ├── VamsAgentSkill/        # Portable agent skill that operates VAMS via vamscli
│   │   └── SKILL.md           # Canonical skill definition (see /vams-agent)
│   ├── VamsReleaseAutomation/ # Release automation for customer forks (vra engine and MCP server, agent skill, CI/CD lanes)
│   │   └── CLAUDE.md          # Release automation development guide
│   ├── ExternalIntegrations/  # ArcGIS Pro connector, Isaac Sim integration
│   └── permissionsSetup/      # Permission bootstrap scripts
├── backendPipelines/          # Processing pipeline definitions (containers + Lambdas)
│   ├── CLAUDE.md              # Pipeline development guide (S3 output paths, assetId threading, new-pipeline checklist)
│   ├── ci/                    # CI runner for the pipeline suites (one pytest process per tests directory)
│   ├── common/                # Canonical shared helpers a pipeline vendors into its own lambda/ or container/ (compliance_output.py)
│   ├── genAi/
│   │   ├── nvidia/
│   │   │   ├── cosmos/
│   │   │   │   ├── 3/         # NVIDIA Cosmos 3 (omni generation)
│   │   │   │   ├── predict/   # NVIDIA Cosmos Predict (Text2World, Video2World)
│   │   │   │   ├── reason/    # NVIDIA Cosmos Reason (video captioning)
│   │   │   │   └── transfer/  # NVIDIA Cosmos Transfer (control-signal video restyle)
│   │   │   ├── foundationflow/ # NVIDIA FoundationFlow scene flow (its own nested stack, useNvidiaFoundationFlow)
│   │   │   └── gr00t/         # NVIDIA GR00T N1.7 fine-tuning: containerN1.7/ + vamsSchemaN1.7/
│   │   ├── cadStepAgent/      # GenAI CAD STEP agent (Strands; AgentCore Runtime or Batch Fargate); evaluation/ = its quality harness
│   │   ├── imageTo3d/         # Image to 3D (Stable3DGen default, SAM 3D, TRELLIS.2, TripoSR, Step1X-3D, Hunyuan3D-2, Blender agent)
│   │   └── videoSopBom/       # Video SOP/BOM extraction (Amazon Transcribe + Amazon Bedrock)
│   ├── system/
│   │   └── genAiMetadata/     # SYSTEM - GenAI metadata pipeline (lambda/, containers/{blender,media}, vamsSchema/; vamsSchema/assetSummary/ = the asset summary workflow)
│   ├── utility/
│   │   └── zipArchive/        # zipArchive system pipeline (utility-zip-archive): streaming ZIP64/tar writer for Download as Zip and zipArchive runs
│   ├── addon/                 # Add-on pipelines, each built by its add-on's nested stack
│   └── conversion/, preview/, 3dRecon/, simulation/, multi/
├── backendAddons/             # Add-on build sources shipped with the repo, one folder per add-on
├── documentation/             # User guides, API spec, permission templates
│   └── CLAUDE.md              # Documentation development guide
├── .kiro/steering/            # Detailed workflow docs (Kiro steering, supplementary)
├── .claude/commands/          # Claude Code skills (slash commands)
└── infra/deploymentDataMigration/  # Data migration scripts (e.g., v2.6_to_v2.7)
```

---

## 🏛️ **Architecture Summary**

### **Request Flow**

```
User → CloudFront/ALB → API Gateway REST API (v1)
  → Custom Lambda Authorizer (JWT validation + IP check)
    → Lambda Handler (Casbin two-tier enforcement)
      → DynamoDB / S3
```

### **Auth Flow**

```
Cognito/External OAuth → ID Token → Custom Lambda Authorizer
  → Tier 1: API route authorization (can user call this endpoint?)
  → Tier 2: Data entity authorization (can user access this specific resource?)
  → Both tiers MUST allow for access to succeed
```

### **Frontend Architecture**

```
React 18 + Cloudscape → HashRouter → apiClient (fetch-based)
  → Feature switches from GET /secure-config → conditional UI rendering
```

### **Configuration Flow**

```
CDK config (infra/config/config.json)
  → deploys to DynamoDB (feature switches, app settings)
    → Frontend reads from GET /secure-config at runtime
```

### **Pipeline Architecture**

Four creatable execution types: **Lambda** (sync/async invoke), **SQS** (async queue), **EventBridge** (async event), and **DeadlineCloud** (AWS Deadline Cloud job). SQS and EventBridge are async-only with optional Step Functions Task Token callback. DeadlineCloud is async-only with a **mandatory** callback (`waitForCallback` must be `Enabled`), is built by `DeadlineCloudTaskBuilder` + the `deadlineCloudJobCallback` lambda, and is gated by `app.pipelines.deadlineCloudExecutionTypeEnabled` — accepted only in the commercial `aws` partition, and rejected at pipeline create when the deployment has not enabled it.

```
S3 event / API trigger → Lambda → Step Functions → Lambda / SQS / EventBridge → AWS Batch containers (optional)
  backendPipelines/{useCase}/lambda/    -- orchestration
  backendPipelines/{useCase}/container/ -- processing
```

See `backendPipelines/CLAUDE.md` for output path conventions, `assetId` and input-version threading, and the new-pipeline checklist.

Pipelines and workflows registered from a `vamsSchema` bundle may carry `isSystem: true` (a JSON boolean); the importer is the only writer of that flag. System records are read-only through the API except for `enabled` toggles, template `configBody`/`tagSchema`/`webFormJson`, and trigger `enabled`, and each deployment re-asserts their shipped values (`backend/backend/common/workflows/systemRecords.py`; rules in `backendPipelines/CLAUDE.md`). The shipped system pipelines are `system-genai-metadata` (`SYSTEM - GenAI`, `backendPipelines/system/genAiMetadata/`), its asset summary `system-genai-asset-summary` (`SYSTEM - GenAI`, bundle `vamsSchema/assetSummary/`, registered only with the GenAI analysis layer), `preview-3d-thumbnail` (`SYSTEM - Preview`), the media preview thumbnail `preview-media-thumbnail` (`SYSTEM - Preview`, bundle `backendPipelines/preview/3dThumbnail/vamsSchemaMedia/`, registered only when `app.pipelines.useMediaPreviews.enabled`) and the zipArchive pipeline `utility-zip-archive` (`SYSTEM - Utility`, `backendPipelines/utility/zipArchive/`, in `GLOBAL`, registered only when `app.pipelines.useZipDownloads.enabled`).

Download as Zip (`app.pipelines.useZipDownloads`) creates per-user jobs through `handlers/assets/zipDownloadService.py` (the `/download/zip` routes plus, in the same function, the delayed sweep, always deployed and answering 404 while the feature is off; no terminal callback: a job follows its run by the stored `workflowExecutionId` and the read-time reconcile), stores them in `ZipDownloadRequestsStorageTable` (PK `userId`, SK `requestId`, TTL `expiresAt`), and launches the zipArchive system workflow as `SYSTEM_USER` under its own system trigger value `System-ZipDownload` (`common/zipDownloads.ZIP_SYSTEM_TRIGGER`; core only checks the format). The archive is written under `vams.preparedDownloads/` in the asset auxiliary bucket, which always-deployed lifecycle rules expire after a fixed 7 days (`ZIP_DOWNLOAD_RETENTION_DAYS`, also the job row's TTL); the dotted first segment can never be a database id, so none is reserved. Contract: `backend/CLAUDE.md` "Download as Zip (Prepared Downloads)" and `backendPipelines/CLAUDE.md` "System Pipelines".

Two unrelated flags share the name `isSystem`. The one above is the **pipeline/workflow system-record flag** (`systemRecords.py`). A **compliance schema's `isSystem`** (`handlers/compliance/complianceSchemaService.py`) only locks the schema to the system user; it marks no run, and no workflow, execution or system-pipeline code reads it.

A workflow's `systemConfig.concurrencyRestriction` (`perAsset`, `perInputFile`, `perInputFileVersion`) is enforced by conditional-write lock rows in `WorkflowExecutionLocksStorageTable` (`backend/backend/common/workflows/executionLocks.py`): the launch takes them, all or none and in sorted key order, immediately before its first side effect, and takes over a row whose holder never wrote its execution record once the row is older than the launch function's timeout plus a margin; the end-state step, the error handler, the abort route, a launch that fails after acquiring, and the executions read path (for a run stopped outside VAMS) release them, the abort and the failed launch only once the state machine is known to have stopped; each releases before it publishes `workflow.execution.completed`. A release deletes the union of the keys rebuilt from the execution's input rows and the rows the table's holder index lists, each conditional on the holder. A `fileUpload` trigger launch a lock refuses is recorded as one aggregated `SKIPPED` execution per holder and lock key (uuid5 id; configuration and input rows written before the main row's atomic counting `UpdateItem`); manual launches record nothing, abort of a SKIPPED execution answers `400`, and the list routes' `excludeStatus` acts only on rows that pass the read check. Contract: `backend/CLAUDE.md` "Workflow Execution Locks".

Workflow outputs over 1 GiB and API uploads over 5 GiB are copied into their asset by the large object copy engine (fixed engine constants in `common/largeObjectCopy.py`, not configuration; Step Functions + `handlers/assets/largeObjectCopy.py`, resumable multipart copy in child executions so no history nears its quota); a run waits for its copies (ASL v2 `AwaitOutputIngestion`) and ends FAILED naming any file that did not land, and a copy execution that ends outside its states is reconciled. Contract: `backend/CLAUDE.md` "Large Object Copy Engine".

### **Deployment Modes**

| Mode           | Distribution             | Notes                                                                                                                                    |
| -------------- | ------------------------ | ---------------------------------------------------------------------------------------------------------------------------------------- |
| Commercial AWS | CloudFront + S3          | Default                                                                                                                                  |
| GovCloud       | ALB + S3                 | No CloudFront, no Location Service; `useFips` adds only the AWS KMS FIPS endpoint                                                        |
| EU Sovereign   | ALB + S3                 | Deploys with the GovCloud guardrails; no CloudFront, no Location Service (`documentation/docusaurus-site/docs/architecture/overview.md`) |
| Air-gapped     | ALB + S3 + VPC endpoints | Full VPC isolation                                                                                                                       |

---

## 🔑 **Cross-Component Patterns**

These are the critical patterns that span multiple directories. **Every developer must understand these.**

### **Core, add-on and custom**

Every list VAMS aggregates (routes, handlers, models, constants, resource names, feature switches, CDK resources, web routes and navigation, viewers) has three parts, merged in this order:

-   **Core**: upstream code, edited every release.
-   **Add-on**: optional upstream code that is maintained upstream and enabled by configuration (`app.addons.*`, or a viewer's `enabled` flag in `addonViewerConfig.json`). An add-on either integrates VAMS with an external solution deployed and run separately (Garnet Framework, Physna), supplying the VAMS-side components, or is a stand-alone non-core component that VAMS deploys in full when enabled (the licensed VNTANA and VEERUM viewers). Its entries live in add-on files beside the core lists, never in the core file.
-   **Custom**: code an organization adds in its own fork. Upstream ships every custom file empty and never edits it.

Upstream adding an add-on uses the add-on lane; a fork uses the custom lane. Definition and the current add-ons: `documentation/docusaurus-site/docs/developer/addons-overview.md`. The files, list by list: `documentation/docusaurus-site/docs/developer/customizing-vams.md`.

**What is core and what is an add-on.** Core is general-purpose visual asset management built only on tier-1 AWS services. New upstream functionality is an add-on when any of these holds:

1. **It integrates an external solution**: a product or service deployed and run outside VAMS, from a vendor or from AWS.
2. **It depends on an AWS service outside the tier-1 set**, such as Amazon OpenSearch Service.
3. **It implements a use-case lens for an industry**: data models, workflows, pages or rules built for one industry's use case rather than for visual asset management in general.

-   **Tier-1 AWS services**: Amazon S3, Amazon DynamoDB, Amazon API Gateway, AWS Lambda, AWS IAM, Amazon Cognito, Amazon CloudFront, Application Load Balancer, Amazon Route 53, Amazon VPC and its endpoints, AWS CloudFormation, AWS KMS, AWS Step Functions, Amazon EventBridge, Amazon SQS, Amazon SNS, AWS Secrets Manager, AWS Systems Manager Parameter Store, Amazon CloudWatch, AWS CloudTrail, AWS WAF and AWS Certificate Manager. A service joins the list only by a maintainer decision recorded here.
-   **Not add-ons**, even when they call an AWS service outside the tier-1 set or a vendor's service: viewers, each a plugin with its own `enabled` flag (a licensed viewer or an add-on's viewer registers in the add-on viewer files, see "Adding a New Viewer Plugin"); processing pipelines, each its own nested stack behind an `app.pipelines.*` switch, and the pipeline system that runs them, including the execution types and the job control the workflow engine uses for their sub-processes (AWS Batch and Amazon SageMaker jobs) (`backendPipelines/CLAUDE.md`); configuration that points core at a deployment's own resources (an external OAuth, SAML or OIDC identity provider, existing asset buckets, VPC or KMS key); and the client-side connectors in `tools/ExternalIntegrations/`, which run inside the external application and deploy nothing.
-   **Download controls**: the Physna add-on's file sync and viewer are outside the core download controls (`isDistributable`, the extension and content-type blocklist, the quarantine guard and the download audit entry; the sync writes only its own action record) by design (owner, 2026-12-05); the exclusion is stated in `documentation/docusaurus-site/docs/developer/addon/physna-integration.md`. Any other add-on that sends asset files to an external system applies those controls unless a maintainer decision recorded here exempts it.
-   **Every add-on has an on/off toggle in configuration** and is off by default: its block under `app.addons.*` (a new add-on keeps its interface, defaults and validation in its own module under `infra/config/addon/`, joined through `addonConfig.ts`), or a stand-alone viewer's `enabled` flag; a viewer that belongs to an add-on is gated by that add-on's feature switch through `featuresEnabledRestriction`. A deployment with the add-on off shows nothing of it.
-   **Core exceptions**: four core features run on AWS services outside the tier-1 set: search and indexing (Amazon OpenSearch Service, `app.openSearch.*`), the maps (Amazon Location Service, `app.useLocationService`), vector search (Amazon Bedrock, which embeds the query at search time, `app.vectorSearch.enabled`; owner decision 2026-12-05) and the AWS Deadline Cloud pipeline execution type (`app.pipelines.deadlineCloudExecutionTypeEnabled`, off by default). Search and the maps move to the add-on lane later; vector search and the Deadline Cloud execution type stay core, the latter as part of the optional pipeline system. Changes to all four stay in core behind their switches, but no new feature that needs one of those services joins them in core.

A change that meets any of the three conditions and lands in core is a review finding.

### **Pattern 1: Adding a New API Endpoint (multiple files)**

Adding a new API endpoint requires coordinated changes across multiple components:

| Step                      | File                                                          | What to do                                                                                                                                            |
| ------------------------- | ------------------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------- |
| 1. Master route (backend) | `backend/backend/common/apiRoutes.py`                         | Define the `ApiRoute` constant AND add it to the appropriate category group array                                                                     |
| 2. Backend handler        | `backend/backend/handlers/{domain}/{handler}.py`              | Implement Lambda handler with Casbin enforcement; dispatch via `ApiRoute.matches()`                                                                   |
| 2a. Audit action          | `backend/backend/common/auditActions.py`                      | Register each new route-method's action (or exemption with a reason); call `log_action` after the write succeeds                                      |
| 3. Pydantic model         | `backend/backend/models/{domain}.py`                          | Define request/response models (Pydantic **v1**)                                                                                                      |
| 4. Lambda builder         | `infra/lib/lambdaBuilder/{domain}Functions.ts`                | Build Lambda with env vars, permissions, VPC config                                                                                                   |
| 5. API route              | `infra/lib/nestedStacks/apiLambda/apiBuilder2-nestedStack.ts` | Attach Lambda to API Gateway route (prefer `apiBuilder2`; the API stacks stay split and `apiBuilder3` holds the audit search — see `infra/CLAUDE.md`) |
| 6. Frontend service       | `web/src/services/APIService.ts`                              | Add API call method                                                                                                                                   |
| 7. CLI command            | `tools/VamsCLI/vamscli/commands/{group}.py`                   | Add CLI command (if applicable) — also add the endpoint path to `vamscli/constants.py` (Rule 7)                                                       |
| 8. MCP server             | `tools/VamsMCP/vams_mcp/server.py`                            | Expose as an MCP tool if agents should reach it (see Pattern 7)                                                                                       |
| 9. OpenAPI spec (docs)    | `documentation/VAMS_API.yaml`                                 | Add/update the path and its component schemas                                                                                                         |
| 10. API reference (docs)  | `documentation/docusaurus-site/docs/api/{domain}.md`          | Add/update the human-readable endpoint reference (e.g. `api/auth.md` for `/auth/*`)                                                                   |

**Never** add an endpoint without updating all required files. A handler without a route is dead code; a route without a handler will 500. The route group arrays in `apiRoutes.py` feed handler dispatch and the `GET /auth/routes/api` listing, so a missing entry is invisible to constraint authoring and the CLI. **API documentation lives in two places — the OpenAPI `VAMS_API.yaml` AND the Docusaurus `api/{domain}.md` reference page — and both must be updated together.** The parity test `infra/test/api/apiRouteBackendCdkParity.test.ts` proves backend ⊆ CDK with every route-contributing add-on enabled by its `withRouteContributingFeatures` mutate, which calls `enableRouteContributingAddons()` in `infra/test/addon/support/addonTestHooks.ts`, so a new add-on that registers routes extends that hook in the same change.

**In a fork** (a net-new endpoint the fork owns), the same steps target the fork extension points instead of the core files, so upstream merges stay conflict-free: `backend/backend/custom/customApiRoutes.py` (step 1), `backend/backend/handlers/custom/` and `models/custom/` (2–3), `backend/backend/custom/customAuditActions.py` (2a), `infra/lib/nestedStacks/custom/customResources.ts` for the Lambda and its `attachFunctionToApi` route (4–5), `web/src/custom/services/` (6), `tools/VamsCLI/vamscli/custom_constants.py` + `utils/custom_api_client.py` + `commands/custom/` (7), and `tools/VamsMCP/vams_mcp/custom_tools.py` (8). When the fork's entity needs object-level (Tier 2) authorization on its own attributes, register a permission object type and its constraint fields in `backend/backend/custom/customConstants.py`; it grants nothing, even to admin, until the fork adds a constraint for it. Upstream ships each of these empty and never edits it. Add-on code likewise lives in the add-on files beside the core lists (`common/addonApiRoutes.py`, `common/addonAuditActions.py`, `common/addonConstants.py`, `common/addonResourceNames.py`, `models/addon/`, `infra/common/addonAppFeatures.ts`, `infra/common/addonResourceParamKeys.ts`, `web/src/addons/`, `vamscli/addon_constants.py`), never in the core file; an add-on's Lambdas and routes are built in its own nested stack under `infra/lib/nestedStacks/addon/`, which registers each route with `attachFunctionToApi(this, fn, { routePath, method, registry: props.registry })`. Every list merges in the order core, add-on, custom. See `documentation/docusaurus-site/docs/developer/customizing-vams.md`.

### **Pattern 7: Backend → CLI → MCP / Connector Propagation Chain**

The VAMS CLI, the VAMS MCP server, and the external connectors all sit downstream of the backend API. The MCP server imports `vamscli`'s `APIClient` and `ProfileManager` directly; the external connectors shell out to the `vamscli` **executable** and parse its `--json-output`. Changes therefore propagate in one direction and **each hop must be updated in the same change**:

```
backend API (apiRoutes.py + handler + model)
  → tools/VamsCLI (constants.py → utils/api_client.py → commands/{group}.py)
    ├─ tools/VamsMCP (vams_mcp/server.py tools, reusing the CLI APIClient method)
    │    → tools/VamsAgentSkill/SKILL.md (only if an order-of-operations rule changes)
    └─ tools/ExternalIntegrations (subprocess consumers of the CLI executable)
         ├─ isaacsim_vams_integration/vams/connector/isaacsim/vams_cli_service.py
         ├─ arcgispro-connector-for-vams/Services/VamsCliService.cs + Models/VamsModels.cs
         └─ isaacsim_vams_integration/vams/connector/isaacsim/storage_adapter/ (imports `vamscli` Python: see the note below)
```

The Isaac Sim **storage adapter** (`storage_adapter/server.py`, `token_helper.py`) is the one connector component that imports `vamscli` Python instead of shelling out: it builds an `APIClient` from the user's bearer token and calls `list_databases`, `list_asset_files`, `download_asset_file`, `route_path` and `API_DATABASE_ASSETS`, and reads the profile through `ProfileManager` and `get_authenticator`. A rename or signature change of those names breaks the Content window at runtime only, because its unit tests mock the client, so rule 1 applies to it as it does to the MCP server and the change must carry the adapter along. It is not covered by `tools/VamsMCP/tests/api_coverage.py`.

**Rules:**

1. **Any change to a `vamscli` command or `APIClient` method requires reviewing the MCP server in the same change.** Renamed methods, changed parameters, new required arguments, and changed response shapes all break MCP tools silently — the MCP tool calls the CLI method directly, so a signature change surfaces only at agent runtime.
2. **New `APIClient` methods that agents should be able to use get a matching MCP tool** in `tools/VamsMCP/vams_mcp/server.py`, placed in the correct gate section (read / `enable_writes` / `enable_destructive`), plus a unit test, a README tool-list entry and a place in a tool set (`tools/VamsMCP/vams_mcp/toolsets.py`; every named set stays within 100 tools, the most a remote client lists). See `tools/VamsMCP/CLAUDE.md`. Each tool carries a title and its tier's annotation, and an agent-facing description within the budget; when the VAMS MCP server is connected, agents use its tools, and `vamscli` covers only what the server does not expose (`tools/VamsMCP/CLAUDE.md` Rules 11-14). **Every public `APIClient` method (core, add-on and fork mixins) has an entry in the coverage manifest `tools/VamsMCP/tests/api_coverage.py`**: the tools that call it, an exclusion with its reason (uploads, sync and user, role and constraint administration stay CLI-only), or a recorded not-yet-exposed gap. `tools/VamsMCP/tests/test_api_coverage.py` fails CI on a new CLI method with no entry, so adding an `APIClient` method means deciding its MCP side in the same change (`tools/VamsMCP/CLAUDE.md` Rule 15).
3. **Response-shape changes must be checked against MCP pagination.** `VamsClient.paginate()` is driven by the list field name -- whatever field the handler returns the list under, passed as `items_key` -- and unwraps the legacy `message` envelope. Read the handler's response model rather than checking against a list of names: the names in use today are `Items`, `items`, `versions`, `metadata` and the compliance fields `evaluations`, `entries` and `quarantinedAssets`. A handler that changes either one breaks the corresponding MCP tool without any error.
4. **The agent skill (`tools/VamsAgentSkill/SKILL.md`) does not list commands** — it self-discovers them via `vamscli --help`, so ordinary command additions need no skill edit. Update it only when a _structural_ rule changes: entity creation/deletion ordering, identifier semantics, permission scoping, or a new mutating category.
5. **Any change to a CLI command name, subcommand, option/flag, or `--json-output` response shape requires validating the external connectors in the same change.** Unlike the MCP server, the connectors are **not** Python importers of `APIClient` — they build argument strings and parse JSON keys, so nothing at build or import time catches a drift. A renamed flag surfaces as a non-zero CLI exit at connector runtime; a renamed or removed JSON key surfaces as a silently blank field, which is worse. Both must be checked:

    - **IsaacSim** (`vams_cli_service.py`) — argument lists passed to `subprocess.run`, and the `@dataclass` field mappings (`item.get("jsonKey", ...)`) that parse each response.
    - **ArcGIS Pro** (`Services/VamsCliService.cs`) — the interpolated argument strings, plus the `[JsonPropertyName("jsonKey")]` attributes in `Models/VamsModels.cs`.

    Only map JSON keys that the specific command actually returns. `file list` items and the `file info` response are **different shapes** — a listing item carries `dateCreatedCurrentVersion` and no `contentType`/`lastModified`, while `file info` carries `contentType`/`lastModified` and no `dateCreatedCurrentVersion`. Mapping a key onto the wrong command yields a permanently empty value with no error.

    In the ArcGIS models, a computed convenience property whose name matches a mapped JSON field (for example `Key` alongside `[JsonPropertyName("key")]`) **must** carry `[JsonIgnore]`. The deserializer runs with `PropertyNameCaseInsensitive`, so the collision throws `InvalidOperationException` while building type metadata — failing the whole response, not just that field.

6. **Roll the CLI version and MCP version together** when the MCP server's contract with the CLI changes. The MCP version is duplicated, so all three files move in the same change: `tools/VamsCLI/vamscli/version.py`, `tools/VamsMCP/pyproject.toml`, and `tools/VamsMCP/vams_mcp/__init__.py` (`__version__`). Bumping the package metadata without the importable `__version__` leaves a diagnostic that reports the running server version silently wrong.
7. **A change to these rules lands in both steering families** (Rule 11). This pattern is restated for Claude Code in `tools/VamsCLI/CLAUDE.md` and `tools/VamsMCP/CLAUDE.md`, and for Kiro in `.kiro/steering/CLI_DEVELOPMENT_WORKFLOW.md` "Step 9: MCP and Connector Propagation". Editing the chain here without updating those leaves one agent scaffolding the old workflow.
8. **Every CLI or MCP change updates every document it touches in the same change.** Code and docs travel together: a new, renamed or removed `vamscli` command, option or `--json-output` shape, and a new, renamed or removed MCP tool, update (a) the CLI docs-site page under `documentation/docusaurus-site/docs/cli/` (`command-reference.md` and the command's page under `commands/`), (b) the MCP docs-site pages under `documentation/docusaurus-site/docs/mcp/` and, for an add-on tool, the add-on's MCP page, so that every tool the server registers is named on the docs site (not only in `tools/VamsMCP/README.md`), (c) the API reference and user guide pages that describe the same operation, (d) the steering that mentions it (both families), and (e) `CHANGELOG.md` and `documentation/docusaurus-site/docs/additional/revisions.md`. Counts of commands, groups and tools are not typed into prose: state them only where a repo script derives them, and update every place that does. Reviewers reject a CLI or MCP change that leaves one of these pages stale.

Reverse direction applies too: a change to the MCP server or a connector that reveals a missing or wrong `APIClient` method should be fixed in the CLI rather than worked around with raw requests in the consumer.

**In a fork**, the chain runs through the fork extension points: the fork's routes (`backend/backend/custom/customApiRoutes.py`) → `vamscli/custom_constants.py` → `vamscli/utils/custom_api_client.py` (`CustomAPIClientMixin`, inherited by `APIClient`) → `vamscli/commands/custom/` → `vams_mcp/custom_tools.py`, whose tools call the inherited methods as `CLIENT.api.<method>`. Rules 1–3 apply unchanged.

**For an add-on**, the chain runs through the add-on lanes in the same way: `common/addonApiRoutes.py` → `vamscli/addon_constants.py` → `vamscli/utils/addon/<addon>_api_client.py` (aggregated by `AddonAPIClientMixin` in `utils/addon_api_client.py`, inherited by `APIClient`) → `vamscli/commands/addon/` (`ADDON_COMMANDS`) → `vams_mcp/addon_tools/<addon>.py` (registered by `register_addon_tools`). Rules 1–5 apply unchanged.

### **Pattern 2: Two-Tier Authorization**

Authorization is enforced at two tiers everywhere in VAMS:

-   **Tier 1 (API-level)**: Controls which API routes a role can access. Defined via `api` and `web` objectType constraints.
-   **Tier 2 (Object-level)**: Controls which data entities a role can access. Defined via entity-type constraints (`database`, `asset`, `pipeline`, etc.). The object types and their fields are `common/constants.py` core + `common/addonConstants.py` + `custom/customConstants.py`, merged at import with fail-closed rules; a custom type gets no seeded constraint, so even admin is denied on it until a constraint allows it. Never add a seeded admin or read-only grant for an extension type to the `dynamodb-authdefaults-*` constructs: an add-on seeds default constraints for its own object types, while it is enabled, only through `infra/lib/nestedStacks/addon/addonDefaultConstraints.ts`, and a custom type is never seeded.

**Both tiers must allow for access to succeed.** This is defense-in-depth. The backend enforces via `CasbinEnforcer`, and the frontend gates UI routes via the `webRoutes()` API.

```python
# ✅ CORRECT - Backend handler with Casbin enforcement
enforcer = CasbinEnforcer(user_id, role_constraints)
if not enforcer.check_permission(object_type, resource_id, action):
    return {"statusCode": 403, "body": json.dumps({"error": "Forbidden"})}
```

**System user:** The reserved user ID `SYSTEM_USER` is the official identity for all system-process actions (lambda cross-calls, pipeline workflow executions, bucket-sync ingestion, seeded `createdBy`/`modifiedBy` values, `changeUserId` provenance fallbacks). It is seeded into the user and user-roles tables during CDK deployment and assigned to the `admin` role so system actions pass both authorization tiers. Never introduce other variants (`SYSTEM`, `system`, etc.) — handlers compare against the exact string. Import it as `SYSTEM_USER_ID` from `common/constants.py` (CDK: `infra/common/systemIdentity.ts`), never repeat the literal. Only an internal cross-call may act as it: the authorizer refuses it as a token or API key identity, and a person, role assignment or API key cannot be created under it. See `backend/CLAUDE.md`.

### **Pattern 3: Configuration Flows CDK -> DynamoDB -> Frontend**

CDK config (`infra/config/config.json`) drives deployment decisions; a CDK custom resource writes feature switches to DynamoDB at deploy time; the frontend reads features from `/api/secure-config` at runtime. Feature switches are defined in `infra/common/vamsAppFeatures.ts`.

```typescript
// CDK: feature switch enum + push to DynamoDB in core stack
export enum VAMS_APP_FEATURES {
    GOVCLOUD = "GOVCLOUD",
    LOCATIONSERVICES = "LOCATIONSERVICES",
    NEW_FEATURE = "NEW_FEATURE",
}
if (props.config.app.newFeature.enabled) {
    this.enabledFeatures.push(VAMS_APP_FEATURES.NEW_FEATURE);
}
```

```javascript
// Frontend reads at runtime
const config = appCache.getItem("config");
if (config.featuresEnabled.includes("NEW_FEATURE")) {
    // Show feature-specific UI
}
```

`VECTORSEARCH` is the worked example: `core-stack.ts` pushes it beside `NOOPENSEARCH` when `config.app.vectorSearch.enabled`, the CLI mirrors it as `FEATURE_VECTORSEARCH` (a bidirectional contract test pins the mirror), the web reads `featuresEnabled.VECTORSEARCH`, and the two switches are independent — `NOOPENSEARCH` still means "no OpenSearch" and says nothing about vector search.

### **Pattern 4: Resource Names Resolve via SSM Parameter Store**

DynamoDB table names, non-asset S3 bucket names, and audit log group names are **never** hardcoded. Non-pipeline backend Lambdas resolve these from SSM Parameter Store at runtime, with environment variable overrides for development and testing.

```python
# ✅ CORRECT - Resolve at module level
from backend.common.resourceNames import get_table_name, ResourceKeys

try:
    asset_table_name = get_table_name(ResourceKeys.ASSET_STORAGE_TABLE)
    database_table_name = get_table_name(ResourceKeys.DATABASE_STORAGE_TABLE)
except Exception:
    logger.exception("Failed loading resource names")
    raise

# ❌ INCORRECT
ASSET_STORAGE_TABLE_NAME = "vams-asset-storage"  # VIOLATION
```

CDK publishes each resource name as an SSM parameter under `VAMS_RESOURCE_PARAM_PREFIX` (see `ResourceNamesBuilder` nested stack; Lambda env is set via `globalLambdaEnvironmentsAndPermissions`). Keys are defined in `infra/common/resourceParamKeys.ts` (`RESOURCE_PARAM_KEYS.*`) and mirrored in `backend/backend/common/resourceNames.py` (`ResourceKeys`). The `lambdaFunctions/*` and `integration/*` categories (the `vamsSchema` import function name, the orchestration bus ARN and event source prefix, the workflow state-machine role ARN) are read by deployment tooling and by externally owned pipeline bridge stacks at their own deploy time, so only `infra/deploymentDataMigration/tools/ssm_resource_lookup.py` mirrors them. The one handler that reads one is the workflow output step, which resolves `lambdaFunctions/largeObjectCopyEngine` through `common/resourceNames` (`ENGINE_FUNCTION_RESOURCE_KEY` in `common/largeObjectCopy.py`). The `openSearch/*` (endpoint and index names), `web/deployedUrl` and `location/apiKeyArn` categories are deploy-time values that the stacks creating them publish (`publishLateCoreResourceName()`, `infra/lib/nestedStacks/resourceNames/lateCoreResourceNames.ts`), each only when its feature is deployed; their handler mirror is `backend/backend/common/deployTimeValues.py` (`DeployTimeKeys`, `resolve()`, `resolve_together()`), which falls back to the parameters that held them before (`aos/*`, `web/deployedUrl`, `location/apiKeyArn` beside the prefix) only on a `KeyError`. A Parameter Store value that is not a resource name is read through `backend/backend/common/ssmParameters.py` (`backend/CLAUDE.md`, "Other Parameter Store values").

**Resolution order:** environment variable override (break-glass for testing; also how pytest and local utilities work) → 60-minute in-module cache → a short-lived negative record of keys a completed sweep did not carry, so an unpublished parameter costs one sweep per window rather than one per call → a refresh, bounded by `SWEEP_BUDGET_SECONDS` (4 s, its own jittered retries included) and run one at a time per container: the resource-name chunk parameters `<prefix>Chunks/<i>` (every registered core name, the deploy-time core values above and the copy engine's name, and every add-on and custom name, as JSON, built by `infra/lib/nestedStacks/resourceNames/resourceNameChunks.ts`) in one `GetParameters` call per 10 chunks, or, when the chunks cannot be used (none published, one missing, a mismatch, unreadable JSON), one paginated `GetParametersByPath` fetch of everything under the prefix; a key the chunks do not carry costs one `GetParameter`. A refresh that fails on throttling, a service fault, a timeout or a connection failure (a chunk read still throttled when the budget runs out included) opens a back-off window (about 2 s, doubling up to 30 s) in which no sweep starts: a lookup is answered from the cache, stale or not, or refused with `ResourceNameUnavailableError`, which is not a `KeyError`. A refresh refused for any other reason (`AccessDeniedException` on the sweep, for one) opens no window and, for a name the cache does not hold, raises `ResourceNameAccessError`. A failed single-key `GetParameter` is split the same way (a retryable failure opens the window and raises `ResourceNameUnavailableError`; any other raises `ResourceNameAccessError`, naming `ssm:GetParameter` for an `AccessDenied*` code), and one that follows a refresh has only what remains of that refresh's budget, or a single call when none remains. Pipeline Lambdas use legacy environment variables (excluded from SSM resolution).

### **Pattern 5: Multi-Partition Support**

VAMS runs on commercial AWS, GovCloud, and potentially ISO partitions. **Never hardcode AWS partition strings, service endpoints, or regional URLs.**

```typescript
// ✅ CORRECT - Use service-helper for partition-aware values
import { Service } from "../helper/service-helper";
const cognitoEndpoint = Service("COGNITO_IDP").Endpoint;

// ❌ INCORRECT - Hardcoded partition
const arn = `arn:aws:s3:::my-bucket`; // VIOLATION - breaks in GovCloud (arn:aws-us-gov)
```

### **Pattern 6: GovCloud Constraints**

When `config.app.govCloud.enabled` is true: no CloudFront (use ALB for static web distribution); no Location Service (conditionally exclude); partition-aware hostnames from service-helper (FIPS endpoints are not required: `app.useFips`, on in the GovCloud template, only adds the AWS KMS FIPS interface endpoint); certain VPC endpoints are conditional (check partition before creating); the web CSP is a single ALB listener attribute, which synthesis rejects above 1 KB. `'unsafe-eval'` is not a GovCloud rule: the CSP builder adds it to `script-src` only when `app.webUi.allowUnsafeEvalFeatures` is `true`, in every partition, and every shipped config template sets it `false`; a `scriptSrc` entry in `infra/config/csp/cspAdditionalConfig.json` can also add it. No DynamoDB vector search in the AWS European Sovereign Cloud (`vectorSearch.enabled` must be false there — `getConfig()` throws — and it defaults to false whenever `govCloud.enabled` is true).

---

## 🚨 **Critical Rules**

These rules apply project-wide. Violations will cause deployment failures, security issues, or runtime errors.

### **Rule 1: Never Use Pydantic v2 Syntax**

The backend uses Pydantic **1.10.13**. v2 syntax fails at import time in Lambda.

```python
# ✅ v1
from aws_lambda_powertools.utilities.parser import BaseModel, root_validator, validator
from pydantic import Field

class AssetRequest(BaseModel, extra='ignore'):
    assetName: str = Field(..., description="Name of the asset")

    @root_validator(skip_on_failure=True)
    def validate_fields(cls, values):
        return values

# ❌ v2 (will fail)
from pydantic import model_validator             # not in v1
model_config = ConfigDict(extra='ignore')        # v2 syntax, VIOLATION
```

Model classes declare `extra='ignore'` and import `BaseModel` from `aws_lambda_powertools.utilities.parser`; `backend/CLAUDE.md` has the full model pattern.

### **Rule 2: Never Hardcode Table Names or ARNs**

All AWS resource references come from environment variables (Lambda) or CDK constructs (infra). Hardcoding causes failures when stack names change or when deploying to different accounts.

### **Rule 3: Always Validate Configuration in CDK**

Every new configuration option in `config.ts` must include validation in the `getConfig()` function. Unvalidated config leads to silent deployment failures.

```typescript
// ✅ CORRECT - Validate in getConfig()
if (config.app.newFeature.enabled && !config.app.newFeature.requiredSetting) {
    throw new Error("Configuration Error: newFeature requires requiredSetting when enabled");
}
```

### **Rule 4: CDK Nag Suppressions Must Be Justified**

Every CDK Nag suppression requires a detailed reason explaining **why** it is acceptable in the VAMS context — e.g. "Wildcard permissions required for dynamic S3 object access within VAMS asset buckets. Scope is limited to deployment-specific buckets." A `reason: "Suppressed"` placeholder is a violation.

### **Rule 5: Use Custom Lambda Authorizer, Not Built-In**

VAMS uses a custom Lambda authorizer for all API Gateway endpoints. Never use built-in CDK authorizers (like `HttpUserPoolAuthorizer`).

### **Rule 6: Feature Switches Must Be Defined**

New features must have a feature switch in `vamsAppFeatures.ts` and be gated by config in the core stack. Never deploy features unconditionally, with one accepted carve-out: a feature that is **inert until an operator configures it at runtime** — none of its behavior applies until a record is written through its own API (an event-driven Lambda of the feature may run per event and no-op without that record, or keep the feature's own change bookkeeping current at no more than one write per change, so that bookkeeping is already correct when the record is written), nothing beyond idle storage, those invocations and that bookkeeping is billed, the core requests the feature observes cost exactly what they cost without it, and access is governed by Casbin like every other route — may deploy without a switch. Compliance is the example: its tables, Lambdas, the trigger's queue and `/compliance/*` routes always deploy; the trigger consumes the indexer topics through its own queue, records each metadata or link change on the asset row (one conditional UpdateItem per change, in every database, bound or not), removes a permanently deleted asset's compliance record, registers a new asset of a bound database, and evaluates nothing without a binding; the workflow callback no-ops without one. The metadata and link requests themselves do no compliance work, so no compliance behavior applies until a schema is bound to a database or asset. The metadata and link stamps are also written in unbound databases, which is the contract above; the asset-row write they make is one more asset-table stream record per change, so the trigger runs once more (and does nothing without a binding). The search deployment does not reindex for it: the asset table streams both images, the stream relay (`handlers/indexing/snsQueuing.py`) flags a MODIFY that changed only the stamp attributes (`PROVENANCE_STAMP_ATTRIBUTES` in `common/assetProvenance.py`) with `vamsProvenanceOnly`, and the OpenSearch and Garnet asset indexers skip a flagged record, while the compliance trigger still receives it because that MODIFY is what starts an evaluation. A writer that adds an attribute to the stamp adds it to `PROVENANCE_STAMP_ATTRIBUTES` (a parity test fails otherwise); any doubtful record stays unflagged and is reindexed as before. A feature that does work on its own (a poller, a scheduled job, an event consumer that acts on every event) does not qualify. Two features are recorded core carve-outs (owner, 2026-11-29): compliance, which deploys without a switch under the inert-until-configured rule above, and the large object copy engine (its state machine, jobs table and handler), which always deploys because it is part of the file write path and does work only when a workflow output over 1 GiB or an API upload over 5 GiB needs it. An add-on's switch goes in `infra/common/addonAppFeatures.ts` (`ADDON_APP_FEATURES`) and is pushed by `AddonBuilderNestedStack.enabledFeatures`. Each add-on API route, permission object type, web route and navigation entry names the switch it is deployed under (`ApiRoute.addon_feature` and `ADDON_CONSTRAINT_OBJECT_TYPE_FEATURES` in the backend, `featuresEnabledRestriction` in the web app), so a deployment without the add-on neither lists, offers nor mounts it (`backend/CLAUDE.md`, `web/CLAUDE.md`). In a fork, the switch goes in `infra/common/customAppFeatures.ts` and is returned from `buildCustomResources()`, gated on the fork's settings in `infra/config/custom/customConfig.json`. **Audit log search** is the first core feature with a switch that is on by default: `app.auditLogging.search.enabled` (absent or `true` deploys it; the EU Sovereign template ships `false` because Amazon CloudWatch Logs Insights is not available there, and `true` in `aws-eusc` is a configuration error). It started as an unconditional exception (owner, 2026-11-16) and gained the switch on 2026-11-18, for the EU Sovereign Cloud and for deployments that do not want its cost. The switch covers only the search capability (`/audit/*` routes, `handlers/audit/auditLogService.py`, `AuditLogQueriesStorageTable`, the ApiBuilder3 stack, the web page, the CLI commands and the MCP tools); the recording of audit events is always on, and the `auditLog` permission object type and the admin's seeded constraint stay either way. Its routes carry `ApiRoute.addon_feature=CORE_FEATURE_AUDIT_LOG_SEARCH` (`AUDITLOGSEARCH` in `VAMS_APP_FEATURES`), the core stack adds the name to the same `ADDON_FEATURES_ENABLED` list the add-ons use, and the web nav entry, page and compliance cross-link use `featuresEnabledRestriction`. Access, when on, is decided by Casbin (route plus the `auditLog` object per log group, `admin` seeded).

### **Rule 7: All CLI API Endpoints in Constants**

CLI API endpoint paths must be defined in `tools/VamsCLI/vamscli/constants.py`. Never hardcode endpoint paths in command files or API client methods. An add-on's endpoint paths and feature-switch names go in `tools/VamsCLI/vamscli/addon_constants.py` (re-exported from `constants.py`). In a fork, the fork's paths go in `tools/VamsCLI/vamscli/custom_constants.py`.

### **Rule 8: KMS Encryption for All Storage Resources**

All DynamoDB tables, S3 buckets, and other storage resources must use KMS encryption from the shared `storageResources.encryption.kmsKey`.

### **Rule 9: Explicit Stack Dependencies in CDK**

Always use `nestedStack.addDependency(otherStack)` when one nested stack depends on another. Implicit ordering through resource references alone is not sufficient.

### **Rule 10: Frontend Uses HashRouter**

The React app uses `HashRouter`, not `BrowserRouter`. All internal routes use hash-based navigation (`/#/path`). This is required for CloudFront/ALB compatibility where all paths serve the same `index.html`.

### **Rule 11: Keep CLAUDE.md Files Updated**

Structural changes to the codebase require updating the relevant `CLAUDE.md` file(s): adding/removing handler domains, components, commands, nested stacks, or pipeline directories; new DynamoDB tables, S3 buckets, or environment variables; new API routes or CLI commands; new/removed viewer plugins; configuration-system changes (new fields, feature switches); or new dependencies that affect development patterns.

| Change area                                                                                                              | Update this file                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                      |
| ------------------------------------------------------------------------------------------------------------------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| New backend handler/model domain                                                                                         | `backend/CLAUDE.md` (directory structure, handler list)                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                               |
| New CDK nested stack or lambda builder                                                                                   | `infra/CLAUDE.md` (directory structure, stack list)                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                   |
| New frontend component/page/service                                                                                      | `web/CLAUDE.md` (directory structure, key files)                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                      |
| New CLI command group                                                                                                    | `tools/VamsCLI/CLAUDE.md` (command list, directory structure)                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                         |
| New/changed CLI command, option, or `--json-output` shape                                                                | `tools/VamsMCP/vams_mcp/server.py` + `tools/VamsMCP/README.md` tool list; **and** the external connectors (`tools/ExternalIntegrations/isaacsim_vams_integration/.../vams_cli_service.py`, `tools/ExternalIntegrations/arcgispro-connector-for-vams/Services/VamsCliService.cs` + `Models/VamsModels.cs`) — they shell out to the CLI and parse its JSON, so nothing catches drift at build time (Pattern 7 rule 5); `tools/VamsAgentSkill/SKILL.md` only if an order-of-operations rule changed                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                      |
| New MCP tool or MCP module                                                                                               | `tools/VamsMCP/CLAUDE.md` (directory structure, tool sections), `tools/VamsMCP/README.md` (tool list, `autoApprove` sample)                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                           |
| Configuration system (new field, switch, changed default)                                                                | `infra/CLAUDE.md`, `documentation/docusaurus-site/docs/deployment/configuration-reference.md`, and the **ConfigBuilder** component; then run `infra/test/config/configBuilderSync.test.ts`. An add-on's config block lives in its module under `infra/config/addon/` (joined through `addonConfig.ts`) and its ConfigBuilder fields, rules, presets and normalizations in `ConfigBuilder/addon/<addon>.ts` (joined through `ConfigBuilder/addon/index.ts`). The test guards only `schema.ts` fields + `defaults.ts` presets (add-on modules included) — new/changed `getConfig()` validation logic must be hand-ported into `validation.ts` (or the add-on's ConfigBuilder module), and added/changed/removed `getConfig()` auto-mutations into `derived.ts` (or the add-on's ConfigBuilder module) (neither is test-covered)                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                         |
| New/changed S3 bucket, DynamoDB table, or CloudWatch log group                                                           | `documentation/docusaurus-site/docs/architecture/aws-resources.md` and `documentation/docusaurus-site/docs/deployment/uninstall.md` — record removal policy (RETAIN vs DESTROY) and whether the resource has a custom/explicit name (custom-named resources can collide on redeploy). An add-on's resources and teardown go on the add-on's own resources and uninstall pages (`docs/developer/addon/<addon>/`), which `aws-resources.md` and `uninstall.md` point to. See `infra/CLAUDE.md` "Documentation Rule: Storage Resources, Log Groups, and SSM Parameters"                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                  |
| New/changed image-to-3D model, stage, template option, or component licence                                              | `documentation/docusaurus-site/docs/pipelines/image-to-3d-options.md` — the stage/model/option matrix. It is the map of what that pipeline can be asked to do, so it goes stale the moment an option, a model, a stage order or a licence changes. Update it in the same change, including each recorded benchmark round and the guidance drawn from it                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                               |
| New pipeline                                                                                                             | `backendPipelines/CLAUDE.md` (new-pipeline checklist), root `CLAUDE.md` (**both** the Project Overview pipeline list **and** the directory tree — the tree's glyphs assert which entry is a parent's last child), `documentation/docusaurus-site/docs/deployment/configuration-reference.md`                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                          |
| New Python dependency set (layer, pipeline Lambda or container, package)                                                 | `backend/CLAUDE.md` "Updating Python Dependencies (uv-Managed)" if a rule changes; the project's own `pyproject.toml` + `uv.lock` + export, or a reasoned `.github/python-lock-exemptions.json` entry                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                 |
| Cross-component pattern change                                                                                           | `CLAUDE.md` root (cross-component patterns section)                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                   |
| New/changed fork extension point (a `custom` file or its splice), add-on lane file, or new add-on                        | `documentation/docusaurus-site/docs/developer/customizing-vams.md` and the fork section of the component's guide: `backend/CLAUDE.md` "Fork Extension Points", `infra/CLAUDE.md` "Fork Extension Points (core + add-on + custom)", `web/CLAUDE.md` "7.5 Adding Pages in a Fork", `web/src/visualizerPlugin/CLAUDE.md` "Add-on and fork viewers", `tools/VamsCLI/CLAUDE.md` "Adding Commands in a Fork", `tools/VamsMCP/CLAUDE.md` "Adding Tools in a Fork". The custom files themselves ship empty and are never edited upstream once shipped. For a new or reclassified add-on, also `documentation/docusaurus-site/docs/developer/addons-overview.md` (the add-on definition and table); its code goes in the add-on lane files, and core steering gets one line each in the lists it keeps: the root Project Overview add-on list and `backendAddons/` tree line, the `infra/CLAUDE.md` addon tree, `app.addons` list and `ADDON_APP_FEATURES` list, the `backend/CLAUDE.md` handler and models trees, the `web/CLAUDE.md` `src/addons/` tree, and the add-on sections of `tools/VamsCLI/CLAUDE.md` and `tools/VamsMCP/CLAUDE.md`. Everything else about the add-on goes in its own `CLAUDE.md` files beside its code and their `.kiro/steering/ADDON_<ADDON>.md` mirror. Also the `documentation/CLAUDE.md` "New or reclassified add-on" row, and `enableRouteContributingAddons()` in `infra/test/addon/support/addonTestHooks.ts` when the add-on registers routes. Core steering and skills name no add-on beyond those lists. |
| New skill                                                                                                                | `CLAUDE.md` root (Available Claude Code Skills table)                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                 |
| New/changed `vra` command, flag, MCP tool, workflow, exit code, human-only action, ledger or home field, or IAM manifest | `tools/VamsReleaseAutomation/CLAUDE.md` (directory structure, Mandatory Rules) and `.kiro/steering/RELEASE_AUTOMATION_WORKFLOW.md`; `tools/VamsReleaseAutomation/skill/SKILL.md` and the workflow SOP in `skill/workflows/` when agent behaviour changes; the adapters in `tools/VamsReleaseAutomation/adapters/` when the human-only set or the MCP tools change; the user guide under `documentation/docusaurus-site/docs/deployment/release-automation/` (command and configuration reference)                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                     |

Update the directory structure tree, key files tables, and any affected rules or patterns; keep descriptions concise. Run `/refresh-steering-docs` for a comprehensive update.

**Keep Kiro steering in sync (bidirectional).** The `.kiro/steering/` documents mirror the `CLAUDE.md` guidance for the Kiro agent. A change to any `CLAUDE.md` rule, pattern, or convention must land in the corresponding Kiro steering document in the same commit — and vice versa. Mapping:

The mapping covers every `CLAUDE.md` in the repository plus `tools/VamsAgentSkill/SKILL.md` and
`tools/VamsReleaseAutomation/skill/SKILL.md`; a new steering document gets a row here when it is created.

| CLAUDE.md file                                                                                                                                                     | Corresponding Kiro steering document(s)                                                            |
| ------------------------------------------------------------------------------------------------------------------------------------------------------------------ | -------------------------------------------------------------------------------------------------- |
| `CLAUDE.md` (root)                                                                                                                                                 | The relevant workflow doc(s) for the changed area; cross-cutting rules go in all affected docs     |
| `infra/CLAUDE.md`                                                                                                                                                  | `.kiro/steering/CDK_DEVELOPMENT_WORKFLOW.md`, `.kiro/steering/BACKEND_CDK_DEVELOPMENT_WORKFLOW.md` |
| `infra/lib/nestedStacks/pipelines/CLAUDE.md`                                                                                                                       | `.kiro/steering/CDK_DEVELOPMENT_WORKFLOW.md` (pipeline development section)                        |
| `backend/CLAUDE.md`                                                                                                                                                | `.kiro/steering/BACKEND_CDK_DEVELOPMENT_WORKFLOW.md`                                               |
| `backend/tests/CLAUDE.md`                                                                                                                                          | `.kiro/steering/BACKEND_CDK_DEVELOPMENT_WORKFLOW.md` (testing section)                             |
| `backendPipelines/CLAUDE.md`                                                                                                                                       | `.kiro/steering/CDK_DEVELOPMENT_WORKFLOW.md` (pipeline development section)                        |
| `web/CLAUDE.md`                                                                                                                                                    | `.kiro/steering/WEB_DEVELOPMENT_WORKFLOW.md`, `.kiro/steering/WEB_FRONTEND.md`                     |
| `web/e2e/CLAUDE.md`                                                                                                                                                | `.kiro/steering/WEB_DEVELOPMENT_WORKFLOW.md` ("End-to-End Testing (Playwright)")                   |
| `web/src/visualizerPlugin/CLAUDE.md`                                                                                                                               | `.kiro/steering/WEB_FRONTEND.md` (viewer plugin section)                                           |
| `tools/VamsCLI/CLAUDE.md`                                                                                                                                          | `.kiro/steering/CLI_DEVELOPMENT_WORKFLOW.md`                                                       |
| `tools/VamsMCP/CLAUDE.md`                                                                                                                                          | `.kiro/steering/CLI_DEVELOPMENT_WORKFLOW.md` ("Step 9: MCP and Connector Propagation")             |
| `tools/VamsIamRoles/CLAUDE.md`                                                                                                                                     | `.kiro/steering/IAM_ROLES_TOOL.md`                                                                 |
| `tools/VamsAgentSkill/SKILL.md`                                                                                                                                    | No Kiro mirror — the skill is agent-portable and self-discovers commands                           |
| `tools/VamsReleaseAutomation/CLAUDE.md`                                                                                                                            | `.kiro/steering/RELEASE_AUTOMATION_WORKFLOW.md`                                                    |
| `tools/VamsReleaseAutomation/skill/SKILL.md`                                                                                                                       | No Kiro mirror — the skill is agent-portable; the Kiro adapter loads it directly                   |
| `documentation/CLAUDE.md`                                                                                                                                          | `.kiro/steering/DOCUMENTATION_WORKFLOW.md`                                                         |
| An add-on's own `CLAUDE.md` files, beside its code (`backend/backend/handlers/addon/<addon>/`, `infra/lib/nestedStacks/addon/<addon>/`, `web/src/addons/<addon>/`) | `.kiro/steering/ADDON_<ADDON>.md` (one per add-on, a section per component)                        |

### **Rule 12: Keep Claude Code Skills in Sync with Steering Documents**

The skills in `.claude/commands/` scaffold work by restating steering-document rules, patterns, checklists, and file paths. When a steering document changes a rule, pattern, workflow, or file path that a skill references, update the affected skill(s) in the same change — and vice versa. A stale skill actively scaffolds outdated code.

**Which skills depend on which steering content:**

| Skill                          | Sensitive to changes in                                                                                                                                                                                                                                                                                                                                                                                             |
| ------------------------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `/add-api-endpoint`            | Root Pattern 1 and "Core, add-on and custom", `backend/CLAUDE.md` (handler/model patterns, apiRoutes, Fork Extension Points incl. the constants lanes), `infra/CLAUDE.md` (lambda builder, route registry, security helpers, Fork Extension Points), `docs/developer/customizing-vams.md`, `docs/developer/addons-overview.md`                                                                                      |
| `/add-pipeline`                | `backendPipelines/CLAUDE.md` (output paths, assetId threading, lambda dirs, "Pinning a Container's Dependencies", "Decoding Untrusted Images and Video", new-pipeline checklist incl. its fork note), `infra/lib/nestedStacks/pipelines/CLAUDE.md` (pipeline nested stack pattern, VPC builder blocks, config), `docs/developer/customizing-vams.md` (Known Limits: Pipelines), `docs/developer/addons-overview.md` |
| `/generate-permissions`        | Permission model docs, `documentation/permissionsTemplates/`, constraint fields and the constants lanes in `backend/CLAUDE.md`, `docs/developer/customizing-vams.md` (Permission object types), each add-on's own `CLAUDE.md` (its permission templates and object types)                                                                                                                                           |
| `/deploy-check`                | Root development commands (lint/prettier from repo root), config validation rules, the add-on and custom handler and route lanes (`backend/CLAUDE.md`, `infra/CLAUDE.md` Fork Extension Points), the "Deploy checks" section of each add-on's own `CLAUDE.md`                                                                                                                                                       |
| `/update-docs`, `/verify-docs` | `documentation/CLAUDE.md` (writing style, source-to-doc mappings, dual API doc sources), the lane table in `docs/developer/customizing-vams.md`, `docs/developer/addons-overview.md`, each add-on's own `CLAUDE.md` (its page set)                                                                                                                                                                                  |
| `/update-changelog`            | Root git workflow / changelog format                                                                                                                                                                                                                                                                                                                                                                                |
| `/refresh-steering-docs`       | Root Rules 11–13, the add-on and custom lane directories and the lane table in `docs/developer/customizing-vams.md`, the add-on-local `CLAUDE.md` files and their `.kiro/steering/ADDON_*.md` mirrors                                                                                                                                                                                                               |
| `/release-automation`          | `tools/VamsReleaseAutomation/skill/SKILL.md` (canonical definition, human-only list), the exit-code contract in `tools/VamsReleaseAutomation/engine/vra/errors.py`, the human-only actions in `tools/VamsReleaseAutomation/engine/vra/human.py`, the MCP tools in `tools/VamsReleaseAutomation/engine/vra/mcp_server.py`                                                                                            |
| `/vams-agent`                  | `tools/VamsAgentSkill/SKILL.md` (canonical definition), VAMS entity/order-of-operations rules, `tools/VamsCLI` auth and permission commands                                                                                                                                                                                                                                                                         |

### **Rule 13: Label a Temporary Test So It Can Be Found and Removed**

A test written to prove one specific change landed is a different artifact from a test that holds a
rule in place, and **the two are indistinguishable by reading them afterwards.** Both may scan source,
both may assert an absence, and both may carry a careful docstring explaining why. So the distinction
has to be recorded when the test is written — it cannot be reconstructed at release time.

Mark a temporary test at the point of writing:

| Stack                                                                                                                                                           | Marker                                                             |
| --------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------ |
| Python (`backend`, `backendPipelines`, `tools/VamsCLI`, `tools/VamsMCP`, `tools/VamsReleaseAutomation`, `tools/ExternalIntegrations/isaacsim_vams_integration`) | `@pytest.mark.temporary` on the test or its class                  |
| TypeScript (`web`, `infra`)                                                                                                                                     | a `TEMPORARY-TEST` token in a comment directly above the `it(...)` |

Add one line naming what it pins, so a later reader does not have to re-derive it:

```python
@pytest.mark.temporary  # pins the removal of the duplicated tag block in tagService.py
```

Finding them is then one command per stack, which is the whole point of the marker:

```bash
cd backend && python -m pytest -m temporary -q --collect-only     # also tools/VamsCLI, tools/VamsMCP, tools/VamsReleaseAutomation, tools/ExternalIntegrations/isaacsim_vams_integration
grep -rn "TEMPORARY-TEST" web/src web/e2e infra/test
```

The marker is registered in `backend/pytest.ini`, `tools/VamsCLI/pyproject.toml`,
`tools/VamsMCP/pyproject.toml`, `tools/VamsReleaseAutomation/pyproject.toml`, and
`tools/ExternalIntegrations/isaacsim_vams_integration/pytest.ini`.
**`backend`, `tools/VamsCLI`, `tools/VamsReleaseAutomation`, and
`tools/ExternalIntegrations/isaacsim_vams_integration` run `--strict-markers`**, so an unregistered marker fails those suites outright rather than being ignored —
register it in any new Python test tree that runs strict before using it there. `backendPipelines` has
no pytest configuration file and does not run strict; most of its test trees register `unit` through
`pytest_configure` hooks in their `conftest.py` files, but none registers `temporary`, so a marker there
only warns; `-m temporary` still selects correctly.

**Which tests are temporary.** Ask whether a future edit could plausibly reintroduce what the test
forbids:

-   **Durable — do not mark, do not remove.** The forbidden thing is still writable, so the guard can
    still fire for a good reason: a weaker TLS policy, a broader IAM wildcard, a `cdk-nag` suppression,
    `'unsafe-inline'` in the base CSP, a mutating client call from a read-only path, a credential
    reaching a synthesized template. Also durable: a positive or negative **control** for another
    assertion, whose subject is deliberately a string that does not exist.
-   **Temporary — mark it.** The test pins one past edit that nothing would reintroduce: a named file
    that was deleted, a removed test seam, a specific dead branch, a comment string that was reworded.
    It went green once, and its only remaining way to fail is an innocent refactor of the file it reads.

:::warning[Absence of the literal does NOT identify a temporary test]
The tempting shortcut — "the forbidden string appears nowhere in the source, so the test is spent" — is
**wrong**, and it yields confident false positives. A forbid-forever guardrail also has zero
occurrences; that absence is the guard succeeding, not the test expiring. `TLS13_1_3_2025_09`,
`arn:aws:s3:::*`, and an `AwsSolutions-EKS1` suppression each appear nowhere precisely because a test
forbids them. Judge by whether the construct is re-writable, never by counting occurrences.
:::

Scanning source is not the signal either: `backend/tests/common/test_userid_identity_normalization.py`
walks the handler tree and fails on a route that does not normalize, which must keep holding forever.

---

## 🧰 **Development Commands**

```bash
# Frontend (web/)
cd web && npm install
cd web && npm run start                                    # Dev server
cd web && npm run build                                    # Production build
cd web && npm run typecheck                                # Type-check (tsc --noEmit; the build does not)

# Backend (backend/)
cd backend && python -m pytest                             # All tests
cd backend && python -m pytest tests/handlers/assets/ -v   # Specific handler tests

# Pipelines (backendPipelines/) — one pytest process per tests directory, as CI runs them
python backendPipelines/ci/pipeline_tests.py list                                  # Directories, groups, requirements
python backendPipelines/ci/pipeline_tests.py system-packages --group 2             # Ubuntu packages a group needs (xvfb for rendering suites)
python backendPipelines/ci/pipeline_tests.py run --group 1 --work-dir /tmp/pipeline-tests  # One CI group (1-3)

# CDK (infra/)
cd infra && npm install
cd infra && npx cdk synth                                  # Synthesize CloudFormation
cd infra && npx cdk diff                                   # Preview changes
cd infra && npx cdk deploy --all --require-approval never  # Deploy to dev

# CLI (tools/VamsCLI/)
cd tools/VamsCLI && pip install -e .                       # Install in dev mode
cd tools/VamsCLI && python -m pytest                       # Run CLI tests

# MCP server (tools/VamsMCP/) — requires vamscli installed in the same environment
cd tools/VamsMCP && pip install -e ../VamsCLI && pip install -e '.[dev]'
cd tools/VamsMCP && python -m pytest                       # Run MCP tests (no live deployment needed)

# IAM roles tool (tools/VamsIamRoles/) — offline commands need nothing to install; the AWS commands need `pip install "./tools/VamsIamRoles[aws]"`
cd tools/VamsIamRoles && python -m unittest discover -s tests   # Run the tool tests (offline, no AWS credentials)

# Release automation (tools/VamsReleaseAutomation/) — offline; no AWS calls
cd tools/VamsReleaseAutomation && pip install -e '.[dev]'
cd tools/VamsReleaseAutomation && make check               # tests, parse, ledger validate, docs, agent policy, links, neutrality
cd tools/VamsReleaseAutomation/cicd/pipeline && npm ci --ignore-scripts && npm run typecheck && npm test

# Project-wide (run from repo root — lint targets web/src, infra/lib, infra/bin, infra/test and the
# release automation CDK app tools/VamsReleaseAutomation/cicd/pipeline/{lib,bin,test};
# prettier runs over the WHOLE repo, so it also formats backendPipelines, documentation and tools)
npm run lint
npm run lint-fix
npm run prettier-check
npm run prettier-fix
```

> **Always run lint and prettier from the project root directory** — the root `package.json` scripts target the correct paths. Do not run these from subdirectories.

---

## 📐 **Gold Standard Reference Files**

When implementing new features, follow the patterns in these files:

| Component           | Reference File                                               | What It Demonstrates                                           |
| ------------------- | ------------------------------------------------------------ | -------------------------------------------------------------- |
| Backend handler     | `backend/backend/handlers/assets/assetService.py`            | Lambda structure, Casbin auth, error handling, DynamoDB ops    |
| Pydantic model      | `backend/backend/models/assetsV3.py`                         | Request/response models, v1 validators, Field definitions      |
| Lambda builder      | `infra/lib/lambdaBuilder/assetFunctions.ts`                  | Env vars, permissions, VPC config, KMS, CDK Nag                |
| CDK nested stack    | `infra/lib/nestedStacks/apiLambda/apiBuilder-nestedStack.ts` | Route attachment, function integration, API Gateway setup      |
| CLI command         | `tools/VamsCLI/vamscli/commands/roleUserConstraints.py`      | Click decorators, profile support, JSON output, error handling |
| MCP tool            | `tools/VamsMCP/vams_mcp/server.py`                           | Tool decorators, gated write/destructive sections, pagination  |
| API service         | `web/src/services/APIService.ts`                             | apiClient calls, request/response patterns                     |
| Pipeline model      | `backend/backend/models/pipelines.py`                        | Pipeline Pydantic models, execution type enum, validation      |
| Workflow model      | `backend/backend/models/workflows.py`                        | Workflow Pydantic models, Step Functions ASL generation        |
| Permission template | `documentation/permissionsTemplates/database-admin.json`     | Two-tier constraint structure, variable placeholders           |

---

## 🔀 **Git Workflow**

-   **Branch naming**: `release/X.Y.Z` for releases, `feature/description` for features. Main branch is `main`.
-   **Support branches**: `support/X.Y` carries fixes for an older supported line (LTS or Maintenance), cut by maintainers from the last `vX.Y.Z` tag of that line. Fixes land on `development` first and are ported there; contributions never target it. Policy: `documentation/docusaurus-site/docs/additional/support-policy.md`
-   **Current branch**: `release/2.X.0` based on version in `infra/config/config.ts` and `tools/VamsCLI/vamscli/version.py`
-   **Changelog format**: `standard-version` format in `CHANGELOG.md`
-   **Commit style**: descriptive imperative mood ("Fix bugs", "Add cognito user management")

---

## 🔌 **Available Claude Code Skills**

| Skill                    | Description                                                                                                                                                                                                                                                      |
| ------------------------ | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `/generate-permissions`  | Generate VAMS permission constraint JSON templates                                                                                                                                                                                                               |
| `/add-api-endpoint`      | Scaffold a new backend API endpoint across all required files                                                                                                                                                                                                    |
| `/add-pipeline`          | Scaffold a new processing pipeline                                                                                                                                                                                                                               |
| `/update-changelog`      | Generate changelog entries from git commits                                                                                                                                                                                                                      |
| `/deploy-check`          | Pre-deployment validation checklist                                                                                                                                                                                                                              |
| `/refresh-steering-docs` | Update CLAUDE.md directory structures and key file references                                                                                                                                                                                                    |
| `/update-docs`           | Update documentation pages based on recent code changes                                                                                                                                                                                                          |
| `/verify-docs`           | Cross-check documentation accuracy against source code                                                                                                                                                                                                           |
| `/release-automation`    | Operate the release lifecycle of a customer fork of VAMS through the `vra` engine (MCP server or CLI: sync, merge, build, deploy, test, promote, roll back, data copy); read-only by default. Canonical definition: `tools/VamsReleaseAutomation/skill/SKILL.md` |
| `/vams-agent`            | Operate a live VAMS deployment at runtime via `vamscli` (search, inspect, bulk-update, cross-link); self-discovers commands, read-only by default. Canonical definition: `tools/VamsAgentSkill/SKILL.md`                                                         |

---

## 📚 **Supplementary Documentation**

Deep-dive workflow guides in `.kiro/steering/`. Each file starts with `inclusion: fileMatch` front matter naming the paths it governs, so Kiro loads it only when a matching file is in the context, not into every interaction; give a new steering file the same front matter. Rules inside each file are numbered once: the `Mandatory Rules` section holds `Rule N`, and the earlier implementation-standards sections of the CDK, CLI and backend guides hold `Standard N`.

-   `CDK_DEVELOPMENT_WORKFLOW.md` — CDK nested stacks, constructs, lambda builders, security patterns, pipeline development
-   `BACKEND_CDK_DEVELOPMENT_WORKFLOW.md` — End-to-end API endpoint development across backend + CDK
-   `CLI_DEVELOPMENT_WORKFLOW.md` — CLI commands, decorators, testing, profile support, JSON output
-   `RELEASE_AUTOMATION_WORKFLOW.md` — release automation engine, MCP server, shared home, skill, adapters, CI/CD lanes, IAM manifests
-   `WEB_DEVELOPMENT_WORKFLOW.md` — Frontend workflow: rules, templates, review checklist, Playwright end-to-end testing
-   `WEB_FRONTEND.md` — Frontend architecture, components, routing, navigation and the viewer plugin system
-   `DOCUMENTATION_WORKFLOW.md` — Docusaurus documentation: structure, writing style, what to update for each change
-   `ADDON_<ADDON>.md` — One per add-on that has its own steering, with a section per component (backend, CDK, web); see Rule 11

User-facing docs:

-   `documentation/docusaurus-site/docs/concepts/permissions-model.md` — permissions concepts and ABAC/RBAC configuration
-   `documentation/docusaurus-site/docs/deployment/configuration-reference.md` — CDK deployment configuration reference
-   `documentation/docusaurus-site/docs/developer/setup.md` — development environment setup and patterns
-   `documentation/docusaurus-site/docs/deployment/release-automation/` — release automation for customer forks
-   `documentation/docusaurus-site/docs/deployment/productionizing/` — operating VAMS as a production service
-   `documentation/VAMS_API.yaml` — OpenAPI specification for all endpoints

---

## 🔧 **Technology Stack Quick Reference**

Runtime versions are in the Project Overview version table.

-   **Frontend (`web/`)**: Cloudscape Design System, AWS Amplify v6 (auth), custom fetch-based `apiClient` (auto auth headers), HashRouter, TypeScript throughout (`__mocks__/*.js` remain JS). Viewer plugins: Three.js, Needle Engine, Potree, Gaussian Splat, GLTF, USD, IFC/BIM.
-   **Backend (`backend/`)**: Casbin ABAC/RBAC, boto3, AWS Lambda Powertools (logging, tracing). Pydantic v1 only.
-   **Infrastructure (`infra/`)**: AWS CDK (TypeScript), the core nested stacks listed in `infra/lib/core-stack.ts`, CDK Nag security checks, REST API (v1), custom Lambda authorizer (unified JWT + IP).
-   **CLI (`tools/VamsCLI/`)**: Click command framework, profile-based multi-environment config, `--json-output` for machine-readable output.
-   **MCP server (`tools/VamsMCP/`)**: Model Context Protocol server (`mcp` SDK) exposing the VAMS API as agent tools over stdio. Stores no credentials — reuses the `vamscli` profile and `APIClient`. Write and destructive tools are gated off by default via `VAMS_ENABLE_WRITES` / `VAMS_ENABLE_DESTRUCTIVE`.
-   **IAM roles tool (`tools/VamsIamRoles/`)**: standalone `vams-iam-roles` command (Python, standard library only) that turns the `cdk.out` folder of a VAMS synth into a plan of pre-created IAM roles (`inspect`, `plan`, `diff`; with the optional boto3 extra also `validate`, `apply`, `audit`, `finalize`, `narrow`). Not part of `vamscli`; refuses wide trust documents; AWS writes are dry run by default and additive; its version rolls with VAMS.
-   **Agent skill (`tools/VamsAgentSkill/`)**: Portable skill for operating a live deployment through `vamscli`; self-discovers commands, read-only by default. Surfaced in Claude Code as `/vams-agent`.
-   **Release automation (`tools/VamsReleaseAutomation/`)**: Python `vra` engine (argparse, boto3, exact pins) that syncs, merges, builds, deploys, tests and promotes a customer fork, with stable exit codes and its state in a shared home folder (git or custom sync; optional Amazon S3 and Amazon DynamoDB backend); a stdio MCP server (`vra mcp`, MCP Python SDK) with read, write and gated tool tiers; an agent-portable skill with Codex, Claude Code, Kiro and Cursor adapters; automation tiers (`agent`, `hybrid`, `pipeline`, `pipeline+actions`) with an AWS CodePipeline CDK app (cdk-nag) that `vra pipeline` renders from the ledger and deploys, GitHub Actions samples for GitHub Enterprise Cloud and Server, GitLab CI and generic CI lanes; IT role packages for strict-IAM accounts (`vra iam plan|apply|verify`) over VAMS's IAM role customization. Surfaced in Claude Code as `/release-automation`.

---

## ⚙️ **Environment & Deployment Specifics**

### **Environment Variables (Backend)**

Non-pipeline handlers receive `VAMS_RESOURCE_PARAM_PREFIX` (SSM prefix, e.g. `/{config.name}-{baseStackName}/resourceNames`) and resolve DynamoDB table names, auxiliary/artefacts bucket names, and audit log group names from SSM using `get_table_name`, `get_bucket_name`, `get_log_group_name` in `backend.common.resourceNames` (60-minute in-module cache; legacy env vars provide a break-glass path). **Pipeline Lambdas** in `backendPipelines/` are excluded from SSM resolution and continue to use legacy table-name env vars.

All handlers additionally receive `AWS_REGION` (set by the Lambda runtime). `PRESIGNED_URL_TIMEOUT_SECONDS` (S3 presigned URL TTL) is **not** global — only `infra/lib/lambdaBuilder/assetFunctions.ts` sets it, for the asset handlers that mint presigned URLs, and those handlers read it as `os.environ["PRESIGNED_URL_TIMEOUT_SECONDS"]` with no default. A new handler that needs it must set it in its own builder; copying the `os.environ[...]` idiom into a Lambda whose builder does not set it raises `KeyError` at module import, so every request 500s on cold start and CDK synth, lint, and env-patching unit tests all pass. The API Gateway authorizer Lambda also receives `COGNITO_AUTH_ENABLED` — the authorizer resolves the user's MFA status and passes it to handlers as the `vams:mfaEnabled` authorizer context value, so handler Lambdas make no Cognito calls. On a CloudFront deployment it also receives `ORIGIN_VERIFY_SECRET_ARN`, the AWS Secrets Manager secret whose value CloudFront adds to forwarded API requests (`x-vams-origin-verify`, read in `common/auth/originVerify.py`); the environment carries the ARN, never the value. The authorizer likewise resolves the caller's roles from the user roles table (60-second per-user cache) and passes them as `vams:roles`, so roles are present for every auth mode — Cognito, external OAuth IDP, and API keys — and a role change takes effect without re-issuing a token. The Cognito pre-token-generation triggers populate only `vams:tokens` and `email`. Domain-specific handlers receive additional env vars for their resources (e.g. `SEND_EMAIL_FUNCTION_NAME` for notification handlers).

### **DynamoDB Access Pattern**

VAMS uses single-table design with composite keys. Common patterns:

-   **PK**: Entity type + ID (e.g., `ASSET#uuid`)
-   **SK**: Sort key for queries (e.g., `VERSION#v1`)
-   **GSI**: Global secondary indexes for cross-entity queries
-   **Vector index**: the vector embeddings table carries a DynamoDB vector index (`vec-<slug(embeddingModelId)>-<dims>`, cosine, seven `INLINE_FILTER` string attributes including `segmentKind`) queried with `SearchVectors`; one Lambda (`handlers/osVectorSearch/vectorIndexer.py`) is its only writer

### **S3 Bucket Organization**

-   **Asset buckets**: the VAMS-created bucket (`app.assetBuckets.createNewBucket`) plus any `app.assetBuckets.externalAssetBuckets`; each database points at one through `defaultBucketId`
-   **Auxiliary bucket**: Staging, thumbnails, temp files
-   **Web bucket**: Built frontend static assets

---

## 🛡️ **Security Considerations**

-   **S3 TLS enforced** — bucket policy denies `aws:SecureTransport=false`
-   **KMS encryption at rest is opt-in** — with `app.useKmsCmkEncryption.enabled` (on in the GovCloud and EU Sovereign templates, off in the commercial template, required for IL6) the storage resources share one customer managed key; with it off, S3 buckets use SSE-S3, DynamoDB tables the AWS managed key, and SNS topics have no server-side encryption. Some resources keep a service-managed key either way: the web app bucket (SSE-S3), its access logs bucket on the ALB path (SSE-S3), and those listed in `infra/CLAUDE.md` "Encryption at rest for a new resource" and `documentation/docusaurus-site/docs/architecture/security.md` "Encryption at Rest"
-   **IAM least privilege** — Lambda roles get only the permissions they need
-   **CSP headers** — dynamically generated from config
-   **IP range restrictions** — optional, via the custom authorizer
-   **No secrets in code** — use SSM parameters or Secrets Manager
-   **CDK Nag enforcement** — all stacks checked against AWS Solutions rules
-   **No execution data in state machine logs** — every VAMS Step Functions state machine logs every state transition (level ALL) and never the state input and output (`includeExecutionData: false`), because the input carries values such as the workflow task token. CDK machines use `stateMachineLogs()` (`infra/lib/helper/stateMachineLogging.ts`, guard `infra/test/security/stateMachineLogging.test.ts`), runtime-built workflow machines use `STATE_MACHINE_LOGGING_INCLUDE_EXECUTION_DATA` (`backend/backend/common/workflows/stepfunctions_builder.py`). There is no setting to turn it back on; the v2.6-to-v2.7 `workflowStateMachineLogging` migration step updates workflows saved by v2.6.

---

## 🔄 **Common Cross-Component Workflows**

### **Adding a New Feature Switch**

1. Define constant in `infra/common/vamsAppFeatures.ts`
2. Add config option in `infra/config/config.ts` `ConfigPublic` interface
3. Add validation in `getConfig()`
4. Push to `enabledFeatures` array in `infra/lib/core-stack.ts`
5. Read in frontend from the `GET /secure-config` response and gate UI with a feature check
6. Mirror the new option into the **ConfigBuilder** component (`documentation/docusaurus-site/src/components/ConfigBuilder/` — see its `README.md` for which files to touch: `schema.ts`, `defaults.ts`, `validation.ts`, `derived.ts`), then confirm `infra/test/config/configBuilderSync.test.ts` passes. The sync test covers only `schema.ts` fields and `defaults.ts` presets — it does **not** cover `validation.ts` or `derived.ts`, so when `getConfig()` validation logic changes you must hand-port the matching rule into `validation.ts`, and when `getConfig()` adds, changes, or **removes** an auto-mutation (an assignment that rewrites the operator's config, including any feature list that implies such a state) you must mirror that in `derived.ts`. Both rely on review, not the test, to stay in sync. A removed `getConfig()` auto-mutation left in `derived.ts` makes the builder keep rewriting the downloaded `config.json`.

### **Adding a New DynamoDB Table**

1. Create table in `infra/lib/nestedStacks/storage/storageBuilder-nestedStack.ts` and export via `storageResources`
2. Add constant to `ResourceKeys` in `backend/backend/common/resourceNames.py`
3. Add matching entry to `RESOURCE_PARAM_KEYS.dynamoTables` in `infra/common/resourceParamKeys.ts`
4. Add matching constant to `ResourceParamKeys` in `infra/deploymentDataMigration/tools/ssm_resource_lookup.py` (migration scripts resolve names from these SSM parameters)
5. Register descriptor in `resourceNameRegistry` in `storageBuilder-nestedStack.ts`
6. Grant permissions (`grantReadData`, `grantReadWriteData`) in the lambda builder
7. Resolve table name using `get_table_name(ResourceKeys.*)` at module level in the handler

The same three-way constants update applies to new audit CloudWatch log groups. Deprecated tables retained for migration move to `RESOURCE_PARAM_KEYS.dynamoTablesLegacy` (published under `dynamoTables/legacy/`). A value that only deployment tooling or an external bridge stack reads goes in `lambdaFunctions` or `integration` and is mirrored in `ssm_resource_lookup.py` only (step 4), not in `resourceNames.py`; a value produced by a stack that builds after `ResourceNamesBuilder` is published late-bound by that stack (`apiBuilder2-nestedStack.ts`, `searchBuilder-nestedStack.ts`) instead of through the registry.

### **Adding a New Viewer Plugin**

1. Create the viewer component as `web/src/visualizerPlugin/viewers/MyViewerPlugin/MyViewerComponent.tsx` (the registry loads only `*Component.tsx` files) and register it in `web/src/visualizerPlugin/viewers/manifest.ts` and `web/src/visualizerPlugin/config/viewerConfig.json` (full walkthrough: `web/src/visualizerPlugin/CLAUDE.md`). An add-on's viewer, and a licensed viewer that ships disabled (VNTANA, VEERUM), registers in `viewers/addonManifest.ts` + `config/addonViewerConfig.json`; a fork's in `viewers/custom/customManifest.ts` + `config/customViewerConfig.json`
2. List the file extensions it opens in that `viewerConfig.json` entry's `supportedExtensions`
3. Add any required npm dependencies to `web/package.json`
4. If the viewer needs `unsafe-eval`, check `allowUnsafeEvalFeatures` config

### **Adding a New Processing Pipeline**

See `backendPipelines/CLAUDE.md` "Adding a New Processing Pipeline" for the authoritative checklist, S3 output-path conventions, and `assetId` threading pattern; `infra/lib/nestedStacks/pipelines/CLAUDE.md` "Pipeline Nested Stack Pattern" covers the CDK side. In summary: create `backendPipelines/{useCase}/lambda/` (with the required `customLogging/` package) and optional `container/`, author the `vamsSchema/` bundle, add a CDK nested stack under `infra/lib/nestedStacks/pipelines/`, wire config into `config.ts`, register in the pipeline builder, add a feature switch if optional, and — for Batch/ECS/Fargate pipelines — add the flag to the `infra/lib/nestedStacks/vpc/vpcBuilder-nestedStack.ts` condition blocks its subnet placement requires: the pipeline-endpoint block (Batch, ECR API, ECR Docker) for every container pipeline; the subnet-creation and ECS-endpoint blocks only when `pipelineBuilder-nestedStack.ts` places the compute in `pipelineNetwork.privateSubnets.pipeline` (the subnet-creation block adds a NAT gateway per Availability Zone); and a service-endpoint gate (the Bedrock Runtime / Transcribe `if`s) when the container calls a service that has no endpoint yet — the derivation is in `infra/lib/nestedStacks/pipelines/CLAUDE.md`. Pass through all output paths in `vamsExecute`, thread the input's launch version (`inputVersionId`) from `vamsExecute` through `openPipeline` and `constructPipeline` to every read of the input file (on the definition only when there is one, so an image built before the field still parses it) and grant container, job and pod roles `s3:GetObjectVersion` on the asset buckets (`backendPipelines/CLAUDE.md` "Input Version Threading"), use the correct output path in `constructPipeline`, preserve relative paths in container output, register the step's sub-process and log sources on the orchestration bus (the `pipeline.execution.register` event with stage-aware log entries; a Batch pipeline's lambda gets its log-group env from `infra/lib/helper/batchJobLogGroup.ts`), update `documentation/docusaurus-site/docs/deployment/configuration-reference.md` and the license entries in `NOTICE.md` + `documentation/docusaurus-site/docs/additional/notices.md`, and add the pipeline to this document's pipeline list and directory tree (Rule 11).

---

## 📝 **Conventions**

### **Naming Conventions**

| Context                  | Convention            | Example                                |
| ------------------------ | --------------------- | -------------------------------------- |
| Backend handler file     | camelCase             | `assetService.py`, `createAsset.py`    |
| Backend handler function | `lambda_handler`      | Always `lambda_handler` as entry point |
| Pydantic model file      | camelCase             | `assetsV3.py`, `roleConstraints.py`    |
| CDK lambda builder       | `build{Name}Function` | `buildCreateAssetFunction()`           |
| CDK nested stack class   | `{Name}NestedStack`   | `ApiBuilderNestedStack`                |
| CLI command group        | kebab-case (Click)    | `vamscli zip-download list`            |
| Frontend component       | PascalCase            | `AssetViewer.tsx`, `DatabaseList.tsx`  |
| Frontend service         | PascalCase            | `APIService.ts`                        |
| DynamoDB table env var   | UPPER_SNAKE_CASE      | `ASSET_STORAGE_TABLE_NAME`             |

### **Import Patterns**

```python
# ✅ CORRECT - Backend imports
from backend.common.validators import validate_input
from backend.models.assetsV3 import AssetRequest
from backend.handlers.auth.casbinEnforcer import CasbinEnforcer
```

```typescript
// ✅ CORRECT - CDK imports
import * as Config from "../../config/config";
import { storageResources } from "../nestedStacks/storage/storageBuilder-nestedStack";
import { kmsKeyLambdaPermissionAddToResourcePolicy } from "../helper/security";
```

### **Error Response Format (Backend)**

All backend handlers must return API Gateway-compatible responses:

```python
return {
    "statusCode": 200,
    "headers": {
        "Content-Type": "application/json",
        "Access-Control-Allow-Origin": "*",
    },
    "body": json.dumps({"message": "Success", "data": result}),
}
```

### **Comment & Documentation Style (Match Surrounding Code)**

Comments and documentation must be **commensurate with the surrounding material** — match the detail, density, and tone of the file you are editing.

-   **Code comments**: Match the comment density and style already present. CDK stacks, for example, use brief single-line `//` notes and short `/** ... */` section headers. Describe **what** a piece of code is, not why it was added.
-   **No changelog/process narration in code**: Never reference "upgrades", "new in vX", "added for", migrations, or the change request that prompted the edit. Comments should read as if the code had always been there — changelog narration belongs in `CHANGELOG.md`.
-   **Documentation prose**: Match the concise, descriptive AWS-doc style of the page being edited (see `documentation/CLAUDE.md`). Describe how the system behaves. Do not introduce "requirement"/"must" checklists where the surrounding page uses descriptive prose, and do not reference "upgrades" unless the page is an upgrade/migration guide.

---

## 🚫 **Anti-Patterns to Avoid**

1. **Hardcoding AWS partition strings** (`arn:aws:...`) -- use `service-helper.ts`
2. **Importing Pydantic v2 APIs** (`model_validator`, `ConfigDict`) -- use v1
3. **Skipping Tier 2 auth checks** in backend handlers -- both tiers required
4. **Using BrowserRouter** in frontend -- must use HashRouter
5. **Hardcoding DynamoDB table names** -- always resolve via `common.resourceNames`
6. **Creating Lambda without CDK Nag suppression review** -- all resources must pass checks
7. **Adding API routes without corresponding handler** -- causes 500 errors
8. **Deploying features without feature switches** -- breaks conditional deployment (the only exception is the inert-until-configured carve-out in Rule 6; audit log search has a switch, `app.auditLogging.search.enabled`, default on)
9. **Using `HttpUserPoolAuthorizer`** -- must use custom Lambda authorizer
10. **Skipping config validation in `getConfig()`** -- leads to silent deployment failures
11. **Over-documenting or narrating changes in comments** -- match surrounding comment density; never reference "upgrades", "new in vX", or the prompting change request in source comments (see Comment & Documentation Style)
12. **Building add-on functionality into core** -- an integration with an external solution, a feature on an AWS service outside the tier-1 set, or an industry use-case lens goes in the add-on lane behind its own toggle (see "Core, add-on and custom")
13. **Adding Python dependencies without a uv lock, or editing an exported `requirements.txt` by hand** -- every layer, pipeline, container or package gets `pyproject.toml` + `uv.lock` + the committed export, and the `python-dependency-audit` CI job must pass (`backend/CLAUDE.md` "Updating Python Dependencies (uv-Managed)")
