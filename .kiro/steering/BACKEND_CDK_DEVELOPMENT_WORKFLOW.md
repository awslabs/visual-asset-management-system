---
inclusion: fileMatch
fileMatchPattern: ["backend/**", "backendPipelines/**"]
---

# VAMS Backend + CDK Development Workflow & Rules

This document provides comprehensive guidelines for developing and extending VAMS backend APIs and CDK infrastructure. Follow these rules to ensure consistency, quality, and maintainability across all backend and infrastructure implementations.

> **Steering Document Sync (bidirectional):** This document mirrors the Claude Code steering in `backend/CLAUDE.md` and `infra/CLAUDE.md` (and cross-cutting rules in the root `CLAUDE.md`). Its testing sections are also the Kiro counterpart for `backend/tests/CLAUDE.md`. Whenever you change a rule, pattern, or convention here, make the equivalent change in the matching `CLAUDE.md` file(s) in the same change — and whenever those `CLAUDE.md` files change, reflect it back here. Keep the two sets of documents saying the same thing.

> **Add-on steering:** an add-on's own steering lives in `.kiro/steering/ADDON_*.md` (`inclusion: fileMatch`), which loads when you edit that add-on's files; this document covers core and the lanes an add-on plugs into.

## 🏗️ **Architecture Overview**

### **File Structure Standards**

```
backend/
├── backend/
│   ├── handlers/                # Lambda function handlers (one per API domain)
│   │   ├── assets/             # Asset-related handlers
│   │   │   ├── assetService.py # GOLD STANDARD implementation
│   │   │   ├── createAsset.py  # Asset creation handler
│   │   │   └── uploadFile.py   # File upload handler
│   │   ├── databases/          # Database-related handlers
│   │   └── [domain]/           # Other domain handlers
│   ├── models/                 # Pydantic request/response models
│   │   ├── assetsV3.py        # Asset API models (GOLD STANDARD)
│   │   ├── common.py          # Common response models
│   │   ├── addon/             # Add-on models (physnaViewer.py, edh.py, miris.py, assetDataCatalog.py)
│   │   ├── custom/            # FORK EXTENSION POINT: fork models (shipped empty)
│   │   └── [domain].py        # Domain-specific models
│   ├── common/                # Shared utilities
│   │   ├── constants.py       # Constants and configuration (object types, fields, blocklists: core + add-on + custom)
│   │   ├── addonConstants.py  # Add-on object types, constraint fields, blocklist entries, log keys, system-pipeline ids
│   │   ├── addonResourceNames.py  # Add-on resource-name keys (AddonResourceKeys)
│   │   ├── validators.py      # Input validation functions
│   │   ├── assetLocations.py  # What an assetLocation.Key covers (folder ending in '/', else a single file with its companion folder and previews); the location index (resolve_owner, find_conflicts, first_aux_overlap) and index_ready()
│   │   ├── downloadEligibility.py  # Download eligibility checks (asset, key containment, version pin, 410, blocklist)
│   │   └── dynamodb.py        # DynamoDB utilities (query_all_items, query_has_match, batch_get_items, …)
│   ├── custom/                # FORK EXTENSION POINT: customApiRoutes.py, customAuditActions.py, customResourceNames.py, customConstants.py
│   ├── customResources/       # CloudFormation custom-resource handlers (getVpcEndpointIps.py)
│   └── customLogging/         # Logging utilities
├── tests/                     # Test files (mirror handler structure)
│   ├── handlers/              # Handler tests
│   ├── models/                # Model tests
│   └── conftest.py           # Test configuration
└── requirements.txt          # Python dependencies

infra/
├── lib/
│   ├── nestedStacks/
│   │   ├── apiLambda/         # API Gateway and Lambda definitions
│   │   │   ├── apiBuilder-nestedStack.ts  # API route definitions
│   │   │   └── constructs/    # Custom constructs
│   │   └── storage/           # Storage resource definitions
│   │       └── storageBuilder-nestedStack.ts  # DynamoDB, S3, SNS
│   ├── lambdaBuilder/         # Lambda function builders
│   │   ├── assetFunctions.ts  # Asset lambda builders
│   │   └── [domain]Functions.ts  # Domain lambda builders
│   └── helper/                # CDK helper utilities
└── config/                   # Configuration files
```

### **Handler Domains (`backend/backend/handlers/`)**

One folder per domain. The current domains:

-   `assets/` — Asset handlers (`assetService.py` is the GOLD STANDARD; `assetVersions.py` covers version CRUD + archive/unarchive + update; `assetHistory.py` serves the paged asset lifecycle history lookup)
-   `auth/` — Auth handlers (authorizer, constraints, cognito, preTokenGen, apiKeyService)
-   `authz/` — Casbin ABAC/RBAC enforcer (`CasbinEnforcer` proxy)
-   `assetLinks/` — Asset relationship management
-   `buckets/` — Asset bucket registrations: `bucketService.py` (run-time registration routes, `RUNTIMEBUCKETS` switch), `bucketValidation.py` (asynchronous validation run), `crPopulateS3AssetBucketsTable.py` (deploy-time table populator: configured rows, adoption, retirement), `runtimeBucketRules.py` (rules reconcile of the run-time ingest). Shared state helpers in `common/bucketRegistrations.py` and `common/runtimeBucketEvents.py`; models in `models/buckets.py`
-   `comments/` — Comment CRUD
-   `compliance/` — Compliance (schemas, bindings, evaluation, quarantine, cascades, audit). API handlers `complianceSchemaService`, `complianceSchemaBindingService`, `complianceEvaluateService`, `complianceQuarantineService`, `complianceCascadeService`, `complianceAuditService`; event-driven `complianceTrigger` (its own SQS queue subscribed to the asset and file indexer topics), `complianceWorkflowCallback` (EventBridge `workflow.execution.completed`; then launches the pipeline rules waiting for that workflow from `PipelineRuleWaitIndex` through the execute Lambda) and `complianceCascadeExecutor` (async Lambda invoke from `complianceCascadeService`, event `{"cascadeId"}`; `retryAttempts: 0`: a run with less than `RUN_DEADLINE_MARGIN_MS` left records its progress and `heartbeatAt` and invokes itself with `{"cascadeId", "run"}`, fenced on `runNumber`, and a reader aborts a cascade with no heartbeat for `CASCADE_RUN_STALE_SECONDS`); shared `complianceEvaluationStore` (all AWS access + `run_evaluation`; it reads the asset row, the asset's current-file listing (one `list_object_versions` walk through the Region-routing S3 client) and the asset file-versions table only when a rule of a type that uses them is present, and the file-metadata, file-attribute and asset-links-metadata tables only for a metadata rule of the `files`, `fileAttributes` or `links` scope; every binding write stamps `bindingChangedAt` on the record and `evaluation_ownership_condition` refuses an evaluation that began at or before it, a claim whose evaluation raises before it launched a workflow or recorded a wait (`launched` empty) is undone from the claim's own copy (`LandedClaim`, `_undo_claim`; a row it wrote is marked `notApplied` `notRecorded`; after a launch the claim stays), and a write the binding fence refuses marks the row `notApplied` `bindingChanged`, a stale `pending_pipeline` claim with no evaluation row no longer covers a change (`claim_orphaned`), an evaluation naming a schema other than the bound one is `dry_run_evaluation` (no write, no workflow), and a rule that cannot be read or an unresolved `extends` parent gives verdict `error` and launches no pipeline rule), `complianceNotifications`. A database binding change's records phase walks the live then the `<db>#deleted` records, updating existing ones only; the schema listing pages the sparse `LatestVersionIndex` (a save moves the `latestVersion` marker in one `TransactWriteItems`; the first listing marks pre-marker rows once, bounded and conditional); a scope move that would leave a binding outside the new scope is refused; sweep and Evaluate All read bound records a page at a time with a phase + cursor `NextToken`. Pure rule logic for the six `vams-rules-v1` rule types (`pipeline`, `metadata`, `relationship`, `fileStructure`, `versionCoverage`, `assetAttributes`) lives in `common/compliance/evaluationEngine.py`; creating or reverting to an asset version stamps `lastChangeSource: assetVersion` on the asset row (`common/assetProvenance.py`), an asset edit that changes its name, description or tags stamps `assetEdit`, a metadata write and an asset-link create or delete are stamped `metadataEdit` / `linkChange` by the trigger itself from the metadata, file-attribute, asset-link and asset-link-metadata stream records (`record_indexed_change`, one conditional UpdateItem with the change's own instant, in every database), so those requests carry no compliance work and the stamp's MODIFY re-evaluates the asset (a workflow execution's metadata write-back marks the rows it writes or deletes with its execution id, which the trigger stamps `workflowExecution` and skips), the quarantine-blocks-download guard shared by seven Lambdas, the five asset download Lambdas (`downloadAsset`, `streamAsset`, `assetExportService`, `streamAuxiliaryPreviewAsset`, `zipDownloadService`) plus `assetFiles` (a copy to another asset) and `executeWorkflow` (a caller's run inputs), in `common/compliance/quarantineGuard.py` (called after Tier-1 + Tier-2 authorization), the one audit-row builder `build_audit_item` (sets the constant `allListPartition` that `AuditByDateGSI` is partitioned on; every audit `put_item` goes through it, guard-tested) in `common/compliance/auditRecord.py`, models in `models/compliance.py`. A failed pipeline rule records its execution's failure reason (`executionFailureReason`, and `quarantineExecutionFailures` on the asset-state row) beside the generic message; every compliance read that returns one passes it through `common/compliance/executionFailureAccess.py`, which keeps it only for a caller the execution details route would serve — that route's Tier-1 check plus the shared execution read rule in `common/workflows/executionAccess.py`, which the execution routes also decide through. Casbin object types `complianceSchema` (`databaseId` = the schema's scope or `GLOBAL`, `complianceSchemaName`), `complianceEvaluation` (`databaseId`, `complianceState`), `complianceCascade` (`databaseId` = the parent asset's database, `cascadeId`), `complianceBinding` (`databaseId`); every check passes `databaseId`. Tests in `tests/handlers/compliance/`
-   `config/` — System configuration
-   `osVectorSearch/` — Vector search family: `vectorIndexer.py` (single writer of the vector embeddings table, driven by `vector.embedding.ready` events and file/asset lifecycle records), `vectorReindexer.py` (`clear`/`enqueue`/`both`; direct invoke or CDK custom resource), `systemWorkflowLauncher.py` (SQS consumer that invokes `executeWorkflow` as `SYSTEM_USER`, at most `indexingConcurrency` reindex runs at once through the reindex slots), `vectorSearchService.py` (`POST /search/nlp`). Shared code: `common/vectorsearch/{embeddings,vectorStore,fileClassIntent}.py`, `common/indexing/{documentIds,fileEnumeration}.py`, `common/databaseAccess.py`, `common/workflows/{executionLocks,systemRecords,executeWorkflowInvoke}.py`
-   `databases/` — Database CRUD
-   `indexing/` — Core indexing (every deployment): `sqsBucketSync.py` (S3 bucket synchronization), `snsQueuing.py` (SNS→SQS shims), `crReindexer.py` (row-rewriting reindexer that feeds every indexer family; direct invoke or CDK custom resource)
-   `metadata/` — Metadata CRUD
-   `metadataschema/` — Metadata schema management
-   `pipelines/` — Pipeline management (Pydantic models; Lambda/SQS/EventBridge/DeadlineCloud execution types — `PIPELINE_EXECUTION_TYPES` in `models/pipelines.py`. DeadlineCloud is async-only with a mandatory task-token callback: `waitForCallback` must be `Enabled` or create returns 400, and it is gated by `app.pipelines.deadlineCloudExecutionTypeEnabled` in the commercial `aws` partition only)
-   `roles/` — Role CRUD
-   `osSemanticSearch/` — OpenSearch semantic search family: `search.py` (keyword `/search` route), `osFileIndexer.py` and `osAssetIndexer.py` (DynamoDB/S3 stream consumers writing the OpenSearch file and asset indexes)
-   `sendEmail/` — Email notification Lambda
-   `subscription/` — Asset subscription management
-   `tags/` — Tag CRUD
-   `tagTypes/` — Tag type management
-   `userRoles/` — User-role assignment
-   `workflows/` — Step Functions workflow management (Pydantic models, builder pattern for ASL generation: Lambda/SQS/EventBridge/DeadlineCloud task states; `sfn/deadlineCloudJobCallback` resolves Deadline Cloud job task tokens from default-bus events)
-   `addon/` — Add-on integrations (`garnetFramework/` Garnet NGSI-LD indexer Lambdas; `physna/` Physna Sync Lambdas: physnaFileSync, physnaAssetSync, physnaViewer; physnaCommon.py holds shared client/auth helpers; `miris/` Miris Spatial Streaming add-on Lambdas, steered by `backend/backend/handlers/addon/miris/CLAUDE.md`; `edh/` EDH Workstations add-on Lambdas, shared modules in `edh/common/`, steered by `backend/backend/handlers/addon/edh/CLAUDE.md` and `.kiro/steering/ADDON_EDH_WORKSTATIONS.md`; `assetDataCatalog/` Asset Data Catalog add-on Lambdas, steered by `backend/backend/handlers/addon/assetDataCatalog/CLAUDE.md` and `.kiro/steering/ADDON_ASSET_DATA_CATALOG.md`)
-   `custom/` — Fork extension point: handlers a fork adds (`handlers.custom.<name>.lambda_handler`); shipped empty

#### **Fork Extension Points (backend + CDK)**

An add-on is optional, upstream-maintained code enabled by configuration: it either integrates VAMS with an external solution deployed and run separately (Garnet Framework, Physna), supplying the VAMS-side components, or is a stand-alone non-core component that VAMS deploys in full when enabled (the licensed VNTANA and VEERUM viewers). Custom is fork code, which upstream ships empty. Upstream functionality goes in the add-on lane when it integrates an external solution, depends on an AWS service outside the tier-1 set, or implements a use-case lens for an industry; viewers and pipelines (with the pipeline system that runs them) keep their own lanes, and a fork uses the custom lane. The tier-1 AWS services are Amazon S3, DynamoDB, API Gateway, Lambda, IAM, Cognito, CloudFront, Application Load Balancer, Route 53, Amazon VPC and its endpoints, CloudFormation, AWS KMS, Step Functions, EventBridge, SQS, SNS, Secrets Manager, Systems Manager Parameter Store, CloudWatch, CloudTrail, AWS WAF and Certificate Manager. Search (Amazon OpenSearch Service) and the maps (Amazon Location Service) are core today and move to the add-on lane later, vector search (query-time Amazon Bedrock embedding, `app.vectorSearch.enabled`) is a recorded core exception behind its switch, and the AWS Deadline Cloud pipeline execution type (`app.pipelines.deadlineCloudExecutionTypeEnabled`) stays core as part of the optional pipeline system; no new feature that needs one of those services joins them in core. Every add-on has an on/off toggle in configuration and is off by default, except the Asset Data Catalog add-on, which is on by default in the commercial templates and off in the GovCloud and EU Sovereign templates. Definition, exemptions and current add-ons: `documentation/docusaurus-site/docs/developer/addons-overview.md`.

Every list VAMS aggregates is `core + add-on + custom`. The custom part is fork-owned: upstream ships it empty and never edits it, so a fork adds net-new endpoints and resources without conflicting on upgrade. Each such file opens with the "Fork extension point" header. Full walkthrough: `documentation/docusaurus-site/docs/developer/customizing-vams.md`.

| Layer                                       | Add-on file (upstream-owned)                                                                                                            | Custom file (fork-owned, shipped empty)                                                                                                            |
| ------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------- |
| API routes                                  | `backend/backend/common/addonApiRoutes.py` (`ADDON_ROUTES`)                                                                             | `backend/backend/custom/customApiRoutes.py` (`CUSTOM_ROUTES`)                                                                                      |
| Audit actions                               | `backend/backend/common/addonAuditActions.py` (`ADDON_AUDIT_ROUTE_ACTIONS`)                                                             | `backend/backend/custom/customAuditActions.py` (`CUSTOM_AUDIT_ROUTE_ACTIONS`)                                                                      |
| Audit log groups                            | `backend/backend/common/addonAuditActions.py` (`ADDON_AUDIT_LOG_GROUPS`)                                                                | `backend/backend/custom/customAuditActions.py` (`CUSTOM_AUDIT_LOG_GROUPS`, optional), merged by `common/auditLogGroups.py`                         |
| Handlers                                    | `backend/backend/handlers/addon/`                                                                                                       | `backend/backend/handlers/custom/`                                                                                                                 |
| Models                                      | `backend/backend/models/addon/`                                                                                                         | `backend/backend/models/custom/`                                                                                                                   |
| Object types, constraint fields, deny lists | `backend/backend/common/addonConstants.py`                                                                                              | `backend/backend/custom/customConstants.py`, merged by `common/constants.py`                                                                       |
| Log redaction keys                          | `backend/backend/common/addonConstants.py` (`ADDON_LOG_SENSITIVE_KEYS`)                                                                 | `backend/backend/custom/customConstants.py` (`CUSTOM_LOG_SENSITIVE_KEYS`), merged by `common/constants.py`                                         |
| System-owned folder names                   | `backend/backend/common/addonConstants.py` (`ADDON_SYSTEM_OWNED_FOLDERS`, `ADDON_SYSTEM_OWNED_USER_PATHS`)                              | `backend/backend/custom/customConstants.py` (`CUSTOM_SYSTEM_OWNED_FOLDERS`, `CUSTOM_SYSTEM_OWNED_USER_PATHS`), merged by `common/systemFolders.py` |
| Asset capabilities                          | `backend/backend/common/addonAssetCapabilities.py` ↔ `infra/common/addonAssetCapabilities.ts` (location checks in the same Python file) | `backend/backend/custom/customAssetCapabilities.py` ↔ `infra/common/customAssetCapabilities.ts`, merged by `common/assetCapabilities.py`           |
| Resource names                              | `backend/backend/common/addonResourceNames.py` ↔ `infra/common/addonResourceParamKeys.ts`                                               | `backend/backend/custom/customResourceNames.py` ↔ `infra/common/customResourceParamKeys.ts`                                                        |
| CDK resources                               | `infra/lib/nestedStacks/addon/addonBuilder-nestedStack.ts`                                                                              | `infra/lib/nestedStacks/custom/customResources.ts` (built inside the `CustomBuilder` stack)                                                        |
| Feature switches                            | `infra/common/addonAppFeatures.ts`, pushed by `AddonBuilderNestedStack.enabledFeatures`                                                 | `infra/common/customAppFeatures.ts`, returned by `buildCustomResources()`                                                                          |
| CSP / default routes                        | `addon/addonCsp.ts`, `addon/addonDefaultRoutes.ts`                                                                                      | CSP: the existing `infra/config/csp/cspAdditionalConfig.json`                                                                                      |
| Default constraints, VPC endpoints          | `addon/addonDefaultConstraints.ts`, `addon/addonVpcEndpoints.ts`                                                                        | no lane: a fork type gets no seeded constraint, and a fork builds its own resources in `customResources.ts`                                        |
| WAF rule exclusions                         | `addon/addonWafExclusions.ts`, passed by `buildWafStacks()` (`infra/lib/cf-waf-stack.ts`)                                               | none; a fork edits `infra/config/policy/wafPolicyConfig.json`                                                                                      |
| Fork settings                               | `app.addons.*` in `config.json`, declared through `infra/config/addon/addonConfig.ts` (`ConfigAddonLane`)                               | `infra/config/custom/customConfig.json`, read with `loadCustomConfig()`                                                                            |

An add-on route (`ApiRoute.addon_feature`) and an add-on object type (`ADDON_CONSTRAINT_OBJECT_TYPE_FEATURES`) name the feature switch they are deployed under (`backend/backend/common/addonFeatures.py`, mirroring `ADDON_APP_FEATURES`). The core stack sets `ADDON_FEATURES_ENABLED` (the enabled add-on switches) on the routes, constraints and constraint-template Lambdas, so a disabled add-on's routes and object types are not listed or probed, and a new constraint or template naming its types is refused; stored ones still read. The web route table filters add-on routes by their `featuresEnabledRestriction`.

Custom routes go through `attachFunctionToApi` with the shared `RouteRegistry` (so they get the `VamsAuthorizer` scheme) and cannot be anonymous: `CustomBuilderNestedStack` fails synth on an `allowAnonymous` custom route and on an earlier route made anonymous, and `RouteRegistry` stores frozen descriptors. It also fails synth when `buildCustomResources()` returns a core `VAMS_APP_FEATURES` or add-on `ADDON_APP_FEATURES` value. `publishCustomResourceName()` (`custom/customStackHelpers.ts`) and `publishAddonResourceName()` (`addon/addonStackHelpers.ts`) fail synth on a key equal to a core key or one the other lane declares; the parameters hold names only, never a secret. The backend constants lanes are merged by `common/constants.py` at import and fail closed on a broken rule (names `^[A-Za-z][A-Za-z0-9]{1,63}$`, no reserved key, no field named as a Python keyword or an `EVALUATOR_RESERVED_ATTRIBUTES` name, no redefinition, fields that exist, samples `""`/`[]` with list-valued fields taking only `is_one_of` / `is_not_one_of`, append-only lower-case deny entries). Type and field names are compared ignoring letter case when checking for a repeat, so `Asset` repeats `asset` and `DatabaseId` repeats `databaseId`; authorization still matches a name exactly. The log-key lists follow the same shape: `CORE_LOG_SENSITIVE_KEYS` (the structured logger) and `CORE_LOG_TEXT_SENSITIVE_KEYS` (the free-text redactor) become `LOG_SENSITIVE_KEYS` and `LOG_TEXT_SENSITIVE_KEYS`, both extended by the one lane list `ADDON_LOG_SENSITIVE_KEYS` / `CUSTOM_LOG_SENSITIVE_KEYS`, append-only; a log key matches `^[A-Za-z][A-Za-z0-9_-]{1,63}$` and repeats no core or other-lane key in any letter case, because both redactors match keys case-insensitively. An extension object type gets no seeded constraint, so even admin is denied on it until the fork adds one, and the `dynamodb-authdefaults-*` constructs are never extended for it. The one exception is an add-on, which may seed constraints for its own object types while it is enabled, through `infra/lib/nestedStacks/addon/addonDefaultConstraints.ts`; the constructs append those after their core items, so the index-based ids of the core custom resources do not move. Naming conventions (`/custom/` routes, `custom/` keys, `CUSTOM_*` switches) are recommended, not enforced. `customConfigCommon/` is the separate place for overriding **existing** behaviour (authorizer MFA check, login profile).

#### **Workflow Execution Storage**

Workflow executions are workflow-keyed: the `executionId` is a VAMS GUID passed as the Step Functions execution name, so `$$.Execution.Name == executionId`. Asset/database linkage is not on the main row — it lives in `WorkflowExecutionInputsStorageTable`, queried via the `WorkflowExecInputsByAssetGSI` GSI for the asset-scoped execution listing. `executeWorkflow` writes the V2 main execution row plus the workflow inputs/configuration rows, one `PipelineExecutions` row per pipeline in the workflow, and the first-pipeline input rows (files/metadata/configuration). `processWorkflowExecutionOutput` writes the end-state pipeline's output/metadata/log rows and the completion status back to the main row. The pure record-building logic (key construction, S3 prefix derivation, record-dict builders, text truncation) lives in `common/workflows/executionRecords.py` and is unit-tested in isolation. The execution details/logs read side keeps its pure logic in the same package: `common/workflows/subExecutionStages.py` folds a sub-state-machine's ASL definition and execution history into per-stage status, and `common/workflows/availableLogs.py` identifies a pipeline execution's log sources by location (`logId`), plans each read and classifies its outcome; `executionService.py` holds only the memoised `DescribeStateMachine`, `DescribeExecution`/`DescribeJobs`/SageMaker `Describe*`, paged `GetExecutionHistory` and `FilterLogEvents` calls around them. The sub-process stop helper and `ABORTABLE_RESOURCE_TYPES` (Step Functions executions, Batch jobs, Deadline Cloud jobs, SageMaker training jobs and pipeline executions) live in `common/workflows/executionOutputs.py` and are shared by the abort API and the failure path (`sfn/handleExecutionError.py`); a registered type outside the set is displayed with `abortable: false` and listed under `notAbortable` on the abort response rather than stopped.

**Direct-write workflow provenance.** `common/workflows/workflowProvenance.py` builds the stamp a workflow puts on an object it writes into an asset itself: `build_workflow_provenance_metadata(database_id, asset_id, change_user_id, workflow_id, workflow_execution_id)` returns the six S3 metadata keys (`databaseid`, `assetid` and the four `vams-change*` keys) and raises `ValueError` for an empty id; `workflow_change_keys(change_user_id, workflow_id, workflow_execution_id)` returns the four change keys and is what `build_workflow_change_metadata` in `uploadFile.py` and `sqsUploadFileLarge.py` returns. The module is standard library only so a pipeline can vendor a byte-identical copy; its literals match `common/s3MetadataKeys.py` and `common/constants.SYSTEM_USER_ID` (pinned by `tests/common/test_workflowProvenance.py`). Bucket sync records such a version under its workflow (`changeSource` `workflowExecution`) and never rewrites the object; see `backendPipelines/CLAUDE.md` "Direct Stamped Writes".

A workflow's `perAsset`, `perInputFile` and `perInputFileVersion` concurrency restrictions are lock rows in `WorkflowExecutionLocksStorageTable` (`common/workflows/executionLocks.py`; mirrors `backend/CLAUDE.md` "Workflow Execution Locks"). `executeWorkflow` alone acquires them: conditional `PutItem`s in sorted key order, all or none, immediately before the launch's first side effect, answering `400` on a conflict (the scope's fixed message plus `code: "EXECUTION_LOCK_CONFLICT"`, `ERROR_CODE_EXECUTION_LOCK_CONFLICT` in `models/common.py`) and taking over a row whose holder has no main execution row once it is older than `EXECUTE_WORKFLOW_TIMEOUT_SECONDS` plus `LOCK_TAKEOVER_MARGIN_SECONDS`. The end-state step, the error handler, the abort route and the executions read path release them through `release_locks_for_execution` (the keys rebuilt from the input rows plus those the `WorkflowExecutionLocksByHolderGSI` holder index lists, each delete conditional on the holder); a launch that fails after acquiring releases from memory. The abort and a failed launch release only when `StopExecution` succeeded or `sfn_execution_has_ended` shows the execution ended. Each lock handler's grants sit in its own `ExecutionLockPolicy` (`attachExecutionLockPolicy`), never its role's default policy. Concurrency slots (mirrors `backend/CLAUDE.md` "Workflow Execution Locks"): a marked system-pipeline launch whose `systemExecution` carries `concurrencySlots` `{count, candidates}` (count 1..1000, at most 16 distinct candidates below it; a malformed field is a `400`) also claims one of `count` slot rows `{workflowDatabaseId}:{workflowId}|systemSlot|{n}` after its locks; with every candidate held it releases them and answers `429` with no audit record, which its launcher treats as a wait. The slot is released with the locks (through the holder index, by key, so an earlier key shape such as `|reindexSlot|` is freed too), expires after the pipelines' timeouts plus 30 minutes, and is taken over from a holder with no record or an ended one; every other launch never claims one. Skip records (mirrors `backend/CLAUDE.md` "Workflow Execution Locks"): A conflict on a `fileUpload` trigger launch (`triggerType` File-Upload, executing user `SYSTEM_USER`) also writes a `SKIPPED` execution (`executeWorkflow._record_skipped_launch`), best-effort and with the same `400`; a manual or API launch writes nothing. The id is `er.skip_record_execution_id(lockKey, holder)` (uuid5), so every refusal by one holder on one key lands on one record. Rows are written in this order, so the main row (which lists and details read) exists only once its authorization rows do: (1) the configuration row (`build_workflow_configuration_record` with the trigger's output target and `pipelineExecutionParameters`, the trigger's template parameters a re-run replays), a put conditional on `attribute_not_exists`, whose existing item supplies the first-skip date to later refusals; (2) the workflow-input rows (`er.build_workflow_execution_input_record`, never pinned, dated with that first-skip date) while the main row's `skippedLaunchCount` is below `MAX_SKIP_RECORD_INPUT_ROWS` (100); (3) the main row, `er.build_skip_record_update`: one `UpdateItem` that sets the identity fields `if_not_exists`, overwrites `lastSkippedDate` and `ADD`s one to `skippedLaunchCount`. A failure in (1) or (2) writes no main row. No pipeline or lock row is written, and a conflict with no known holder records nothing. `SKIPPED` is in both `TERMINAL_STATUSES` tuples, so no reconcile or terminal writer rewrites it. Reads: the lists add `er.skip_list_fields` (count, scope, reason; never the holder) to SKIPPED rows only; the details view adds `skip` (`skip_details_block`), whose `blockingExecutionId` is set only when `_caller_may_read_execution` passes the same Tier-2 GET check on the holder (missing and denied look the same); the logs route answers `SKIPPED_EXECUTION_LOG_MESSAGE` without reading CloudWatch; a single abort answers `400` `SKIPPED_EXECUTION_ABORT_MESSAGE` after authorization and writes nothing, and a group abort reports the member as `skipped-terminal`; re-run uses the configuration row's `pipelineExecutionParameters` when the record has no pipeline rows, and a record holding more than one file on a workflow whose own `inputFileArity` is `one` is refused `400` before the invoke (`executionService._skip_record_rerun_refusal`: the count and "one at a time"; the re-run response is otherwise unchanged). Both list routes take `excludeStatus` (`models.executions.parse_list_status_filter`: known statuses only, no conflict with `status`, fixed 400s): the global list adds it to the FilterExpression (no signal beyond the `status` filter); the asset list drops a candidate only after it has passed the per-execution read check (`_authorize_candidate`, memoized and shared with the authorization pass), so a candidate the caller may not read is handled exactly as without the parameter; at most `MAX_EXECUTIONS_INSPECTED` drops per page (a spent budget stops with a cursor and a warning), re-applied after reconcile. The execute role's main-table `GetItem`/`UpdateItem` and configuration/input `PutItem` cover the writer (`test_execute_workflow_dynamodb_calls.py`). A trigger launch refused because the workflow's state machine could not be brought up to date (the `409` of `_ensure_current_deployment`) is recorded the same way, through `_DeploymentRefusal` (scope `deployment`, no holder, the record keyed on the workflow, the launch's input assets and the refusal's reason), once the launch's input checks pass, before the same `409` is answered; a launch that fails one of them answers that check and records nothing (mirrors `backend/CLAUDE.md`). `executingRequestContext` in the Step Functions input carries only the `authorizer` object and an `http` block with the method and path; the caller's identity, source IP address and user agent stay out, because the workflow state machine logs its execution data. A metadata schema name is unique within its database and entity type (`metadataSchemaService._schema_name_in_use`; create and rename answer `400` with a message that does not echo the name); `schemaName` is trimmed in the request models, and a rename is authorized on the new name before the check.

Workflow outputs over 1 GiB (`common/largeObjectCopy.py` `LARGE_FILE_THRESHOLD_BYTES`, the one value `uploadFile.py` and the output step read) and API uploads over `API_UPLOAD_ENGINE_THRESHOLD_BYTES` (5 GiB; the engine values `MIN_PART_SIZE_BYTES`, `PARTS_PER_BATCH`, `THREADS_PER_BATCH`, `MAX_CONCURRENT_BATCHES` and `MAX_OUTPUT_INGESTION_WAIT_HOURS` are fixed constants in the same module, not deployment configuration or environment variables; `MAX_CONCURRENT_BATCHES` mirrors the construct's fixed Map `MaxConcurrency`, pinned by the infra test) are copied into their asset by the large object copy engine: the `LargeObjectCopy-<coreStackName>` Standard state machine (`infra/lib/lambdaBuilder/assetFunctions.ts`) running `handlers/assets/largeObjectCopy.py` (prepare / copyBatch / complete / fail / notify). Progress is the destination multipart upload (`ListParts` before each batch, so a retried task resumes); metadata, content headers and the `bucket-owner-full-control` ACL are set once on `CreateMultipartUpload`, so large outputs skip the provenance self-copy. State is `LargeObjectCopyJobsStorageTable` (job rows `{scope}#{hash}`, batch rows `batch#{executionId}`, index `WorkflowExecutionIdIndex`, TTL `expiresAt`). The output step (`processWorkflowExecutionOutput.py`) has three modes: `ingest` hands large files to jobs through `complete_external_upload` (`ingestionBatchId` = the execution id), defers file-level metadata targeting them, saves its state to the run bucket and leaves the row RUNNING with `executionPhase = INGESTING_OUTPUTS`; `await` (ASL v2 `AwaitOutputIngestion`, task token, timeout `MAX_OUTPUT_INGESTION_WAIT_HOURS`) registers the token; `finalize` records the outcome, naming each failed file. Exactly one caller reports a finished batch (`claim_notification`). A run on an ASL v1 definition is finalized by the engine (`legacy` batch) and the read-path reconcile holds it (`ingestion_hold`). The output step holds no copy grant: its batch record, task-token registration, outcome read and cancel go through the engine (`loc.call_engine`, the engine's `outputStep` action), and the token is still answered only once every job is counted terminal (#1123); a throttled engine call waits and then raises `LargeObjectCopyEngineBusy`, which the ASL retries (`ENGINE_BUSY_RETRIER`), never failing the run (#1123 H1); a batch row write rejected with `TransactionConflictException` (it met a job's count transaction) is waited out the same way, because `TRANSIENT_ERROR_CODES` lists it. Abort, group abort and the error handler call `cancel_execution_copy_jobs` (StopExecution + AbortMultipartUpload); a stopper records `stopRequestedAt` before it aborts, each CopyBatch task stops and aborts again after its own last part, and `_finish` / the reconcile abort until ListParts answers NoSuchUpload; since that answer is not final, every stopper and `_finish` also start the job's delayed sweep (`loc.schedule_delayed_sweep`, the copy state machine's sweep branch, about 5 and 16 minutes later, aborting only the row's recorded upload when still listed), so a stopped copy leaves no part (#1123 D5). The job row's `destRegion` signs the cancel path's abort for the bucket's Region (#1123 D6). A completion whose files are all accepted asynchronously answers `overallSuccess` true (`accepted_asynchronously`), and only files copied synchronously update the asset type (`landed_synchronously`). `ASL_SCHEMA_VERSION` is 2; `deployment_matches` also requires the stored `aslSchemaVersion`, so a launch redeploys an older definition first. (mirrors `backend/CLAUDE.md` "Large Object Copy Engine".) Audit (`common/auditActions.py`): the engine's entrypoint is `@audited_handler` and it records `fileUpload` (system action, `log_file_upload`) when a copy lands; the output step records `workflowOutputIngest` and `workflowExecutionEnd` once per run, from the finalize mode for a run whose large outputs were handed to copy jobs (never at the hand-off), for the entrypoint's own event; `GET /uploads/{uploadId}` records `uploadStatusGet`.
The process-output state is retried on `States.Timeout` and transient Lambda faults, and ingestion moves each output out of the staged prefix, so `processWorkflowExecutionOutput` keeps a per-run ingest ledger (mirrors `backend/CLAUDE.md` "Workflow Output Step Retries: the Ingest Ledger"; helpers in `common/workflows/executionOutputs.py`): rows in `PipelineExecutionOutputFilesStorageTable` under the partition `ingest#<workflowExecutionId>`, `moving` before the hand-off to ingestion (with the upload id) and `ingested` once it landed, a failed output's row dropped. `moving` is a conditional claim (holder = the attempt's Lambda request id, `movingSince`), never written over an `ingested` row or a live attempt's `moving` row, taken over after `INGEST_TAKEOVER_SECONDS` or once its upload finished and the row stayed unsettled. Attempts overlap (a state timeout leaves the Lambda running), so each attempt waits (bounded) while another live attempt holds rows, decides from the ledger read after the wait, leaves held outputs to their holder (raising `EarlierIngestionInProgress` if they are not `ingested` in time), and records the re-read ledger's outputs with its own. `uploadFile` skips the copy when `destination_written_by_execution` finds this run's version in place, deleting only the staged source. An output the completion hands to a copy job becomes `engine-copying` with `engineJobId` (`eo.mark_engine_copying`): never claimed, waited on, taken over or deleted from staging by the step (the job pinned that version and deletes it once it lands); its deterministic job id (`job_id_for`) makes a re-hand-off of a taken-over `moving` row a no-op; FinalizeOutputs settles it (`eo.settle_engine_rows`: `ingested` on SUCCEEDED, deleted otherwise), and also a `moving` row whose staged key an ended copy job of the run read from (hand-off never recorded); a `moving` row no job reads from is never touched. Each completion chunk claims under its own upload record. No workflow output reaches `sqsUploadFileLarge`, which holds no claim. Readers query by `pipelineExecutionId`, so ledger rows never show as outputs; `permanent_delete_execution` deletes the partition; no new table.

#### **Workflow State Machine Deployment**

A workflow's Step Functions definition encodes each referenced pipeline's execution settings, so it is rebuilt whenever one changes (mirrors `backend/CLAUDE.md` "Workflow State Machine Deployment" and "Internal Actions"):

-   **One deploy routine.** Create, update, the pipeline-change refresh and the launch-time check all deploy through `workflowService._deploy_fields`, which writes `workflow_arn`, `workflowVersionArn` (every deploy publishes a version; older ones past `MAX_RETAINED_STATE_MACHINE_VERSIONS` are deleted, but only those older than the version the record named when the deploy read it), `jobNames` (reused while the steps are unchanged), `pipelineFingerprints` (sha256 of `workflowAsl.to_asl_pipeline_dict` minus `name`, keyed `pipelineDatabaseId:pipelineId`) and `deploymentRevision` together. The refresh writes conditionally on the revision it read.
-   **Everything the ASL builders read from a pipeline record goes through `to_asl_pipeline_dict`**, because that dict is what is fingerprinted.
-   **A workflow save checks each step's `defaultTemplateId`; an unresolvable default bucket answers 400 (#1411, #1926, #1151).** `workflowService._check_default_templates` reads the pipeline's template row (the workflow service has read on the templates table) and refuses a reference that is new or changed in the save with a 400, while an unchanged reference that went stale (the template was deleted) is a save warning, as for an archived pipeline. `workflowTriggerService._check_default_templates_exist` does the same for a trigger's `defaultTemplateIds` after the scope check (a caller without pipeline access gets the scope answer either way). `pipelineTemplateService.delete_template` warns about workflow steps that name the template (`workflows_referencing_template`, the bounded workflow walk of `triggerTemplateValidation`), next to its trigger warning. `DEFAULT_BUCKET_UNRESOLVED_MESSAGE` (`common/workflows/defaultBucket.py`) is the one 400 that upload, execute and template create/update answer when the default bucket cannot be resolved; the trigger save still saves and lists each template whose headless check it could not run in `warnings`. Execute adds a warning for `templateTags` sent to a pipeline that resolved no template and no override (`_ignored_template_tag_warnings`), and reads no per-file metadata for a key ending in `/` (a folder selection keeps its empty record).
-   **A workflow's state machine logs state transitions, never execution data (#345).** `stepfunctions_builder.create_state_machine` and `update_state_machine` send `includeExecutionData` from the module constant `STATE_MACHINE_LOGGING_INCLUDE_EXECUTION_DATA` (`False`), level ALL, because the state input carries the workflow's task token. A published version snapshots the logging configuration, so a workflow created or last saved by v2.6 keeps logging data until it is saved again or the v2.6-to-v2.7 `workflowStateMachineLogging` migration step publishes a new version and updates `workflowVersionArn`. There is no setting to turn it back on (test: `tests/common/workflows/test_stepfunctions_builder_logging.py`).
-   **A new state machine is tagged, best effort, and VAMS never deletes one (#3101).** `workflowAsl.deploy_state_machine` calls `_tag_state_machine` right after `create_state_machine`: `VAMS:createdBy` (`VAMS workflow`) and `VAMS:stack` (`VAMS_STACK_NAME`) through a separate `TagResource`, so a refused tag (a pre-created role without `states:TagResource`, an organization tag policy) is logged and never fails the save. The state machine is not a stack resource; the uninstall guide selects a deployment's state machines by its workflow role, and by these tags once the stack is gone.
-   **The scaffolding states wait out a refused resource-name lookup.** Process-output, the ingestion wait, finalize, the interim tracking and the error handler carry `RESOURCE_NAME_UNAVAILABLE_RETRIER` (`ResourceNameUnavailableError`, 15 s doubling to 60 s, full jitter, 12 attempts), right after `THROTTLE_RETRIER` on the output states and ahead of the `States.ALL` retrier on the interim and error-handler states, since Step Functions uses the first matching retrier. Their handlers resolve names at import, so their own lookups raise it only from init, before anything ran; a name resolved inside a function in those handlers stays inside a `try` that catches it (`tests/common/workflows/test_resource_name_unavailable_retry.py`). Pipeline task states do not carry it: pipeline functions do not use `common.resourceNames`. A refusal a retry cannot fix, `ResourceNameAccessError` (for example `AccessDeniedException` when the role may not call `ssm:GetParametersByPath`), is deliberately not in its `ErrorEquals`: the output states send it to their Catch at once, and the interim and error-handler states retry it only through their own short `States.ALL` retrier. A builder change like this bumps `ASL_SCHEMA_VERSION`, which redeploys each workflow at its next launch. `THROTTLE_RETRIER` also retries `CrossCallThrottled`, the error the output step raises when a synchronous cross-call stayed throttled (schema version 6, #1857).
-   **A refused synchronous callee ends the output step's attempt.** When the file ingestion function, the metadata service or the copy engine answers a synchronous invoke with an unhandled function error whose `errorType` is `ResourceNameUnavailableError`, the callee never ran its handler. The output step then releases that call's ingest-ledger claims and raises `ResourceNameUnavailableError` for the state's retrier instead of recording a failed write-back, so the retried attempt ingests the rest once. Any other callee error keeps the recorded write-back failure. Metadata writes are repeated with the same values on a retry.
-   **A pipeline change refreshes its workflows.** `pipelineService.update_pipeline` invokes the workflow service's `refreshPipelineReferences` internal action asynchronously when the fingerprint changes; the service walks every non-archived referencing workflow to exhaustion and records a failed redeploy as `deploymentStale` + `deploymentStaleReason`.
-   **The redeploy path reads strongly consistent.** `workflowService.redeploy_workflow` (behind both internal actions) reads the workflow and each pipeline with `ConsistentRead=True` via the `consistent_read` parameter of `get_workflow_item`, `_get_pipeline_record` and `_resolve_snapshot_pipeline_records`: the refresh runs right after the pipeline write, and the re-read after a lost conditional write must see the other writer's deployment. API reads keep the default.
-   **A launch never runs a stale definition.** `executeWorkflow._ensure_current_deployment` compares stored and live fingerprints, invokes `redeployWorkflow` synchronously on a mismatch, starts on `workflowVersionArn`, and returns `409` without starting when the deployment cannot be made current.
-   **Internal actions are not API-reachable.** They dispatch on a top-level `vamsInternalAction` key only for a `SYSTEM_USER` `lambdaCrossCall` with no `requestContext`; callers hold `lambda:InvokeFunction` on the workflow service ARN only (`grantWorkflowServiceInternalInvoke`). `executeWorkflow` applies the same envelope rule to the trigger type: a `triggerType` other than `manual` (`fileUpload`, `systemReindex`) is accepted only on a `SYSTEM_USER` `lambdaCrossCall` (`_is_system_cross_call`), which the upload trigger dispatcher and the vector reindex launcher send; any other request that names one is refused with `400`.
-   **System records rest on the same envelope.** `common/workflows/systemRecords.is_schema_import_call` is true only for a `lambdaCrossCall` with `userName` `SYSTEM_USER` **and** `source` `vamsSchemaImport`, which only `importGlobalPipelineWorkflow` sends; that caller alone may set `isSystem` (a JSON boolean, read from the raw body) or change a system record. `pipelineService`, `pipelineTemplateService`, `workflowService` and `workflowTriggerService` run the guard after Tier-2 and before any write, refuse with a `400` naming the field or action, and refuse a mixed allowed-and-refused request as a whole. A new `lambda:InvokeFunction` grant on any of the four, or on the import function, widens who can register or change system records.
-   **System pipeline runs rest on the same envelope** (mirrors `backend/CLAUDE.md` "System Pipeline Runs"). `common/workflows/systemPipelines.resolve_system_execution` sets a system trigger value and a server-only context (a JSON object, at most 4096 bytes serialized) only for a `lambdaCrossCall` with `userName` `SYSTEM_USER` **and** `source` `vamsSystemPipeline` plus a top-level `systemExecution` object; every other event gets an ordinary run, and the public request model refuses a system value. The trigger value is generic: the feature picks it, core validates only the format (`System-` plus ASCII alphanumeric words joined by single hyphens, at most 64 characters, `is_system_trigger`) and stores it as given; nothing keys on a named value. The context goes to pipeline 1's manifest and the main row only, never `systemConfig`, the Step Functions input, list/details projections or a re-run. A re-run of a system run is `400`. A Step Functions status change event (EventBridge rule) reaches `executionService.handle_sfn_status_change` before the request log line and runs the details reconcile with the poll interval skipped, only for an execution with a row in this deployment whose `workflow_execution_arn` matches; it raises on a failed read, describe or write (never on a lost guard) so Lambda retries the event. There is no terminal callback: A feature that runs a workflow tracks it by storing the `workflowExecutionId` on its own record and reading the run status from the existing execution tracking (execution rows, read-time reconcile, the status-change rule) when its own record is read; it does not register a callback with the workflow core. Core workflow code never names or calls a specific pipeline. Clean up a feature's leftover artefacts with S3 lifecycle rules (e.g. abort incomplete multipart uploads) rather than a terminal hook. Invoke permission on `executeWorkflowV2` equals the right to launch system runs; the holders that send the marker are listed in `backend/CLAUDE.md` "Trust boundary" (today the vector-search `systemWorkflowLauncher`, under `System-Reindex`, and the zip download service `zipDownloadService`, under `System-ZipDownload`, and each enabled add-on's system-pipeline launcher, named in that add-on's steering). A run listing narrowed to a system trigger value or to one execution group shows system runs by default.
-   **The trigger dispatcher counts every decision and writes the counts as one metric line per invocation** (mirrors `backend/CLAUDE.md`, #2843). `workflowTriggerDispatch` adds each decision to the module-level `_counters` in `common/workflows/dispatchMetrics.py` (reset per invocation beside the workflow-row memo) and writes them as one embedded-metric log line in a `finally`, so a batch that raises still reports. Namespace `VAMS/WorkflowTriggerDispatch`, dimension `Deployment` (`<configuration name>-<app.baseStackName>-<Region>`, from `metric_deployment()`), all counts, every counter on every line, zeros included. A new decision point adds a counter name there and one `_counters.add(...)` at the point; never a per-file metric line or a `PutMetricData` call. Pinned by `tests/handlers/workflows/test_trigger_dispatch_metrics.py` and the golden launch list in `test_trigger_dispatch_golden_launches.py`.
-   **A fileUpload trigger's `triggerConfig.excludeAssetCapabilities` keeps it from firing for an asset that holds any listed capability** (mirrors `backend/CLAUDE.md`, #2844). A list of at most 16 capability ids (shape `^[a-z][a-zA-Z0-9]{2,63}$`, no repeats; `models/workflows.py` `validate_trigger_exclude_asset_capabilities`) checked against the asset row's `assetCapabilities`. Core code names no capability and checks no registry: an id no asset holds excludes nothing, and a stored id is never re-validated on an unrelated save. `_resolve_asset_relative_key` returns the row's list (no extra read); `triggerMatching.match_fileupload_triggers(asset_capabilities=..., on_excluded=...)` skips the trigger after the filters and the chaining rule and calls `on_excluded`, which the dispatcher counts as `LaunchesExcludedByCapability`. No SKIPPED record is written, an unreadable list fails open, a manual execute never passes the matcher, and files uploaded before the asset holds the capability still start their workflows. A save keeps the stored list when the field is absent, clears it on an empty list, and stores the key only when the list is not empty. The field is in `TRIGGER_LOCKED_FIELDS` (the API refuses to change it on a system trigger; the import custom resource sets it). The deploy-time source is `infra/common/triggerExclusions.ts`, passed per registration as `triggerExclusionOverrides`. Pinned by `tests/handlers/workflows/test_trigger_exclude_asset_capabilities.py` and `tests/models/test_trigger_exclude_asset_capabilities_model.py`.
-   **A fileUpload trigger's launches can be rate limited with `systemConfig.launchRate {perAssetPerMinute, perWorkflowPerMinute}`** (mirrors `backend/CLAUDE.md`, #2846). Whole numbers 1 to 6000; absent, null or 0 is unlimited (`launchThrottle.validate_launch_rate`; a workflow-only key). `common/workflows/launchThrottle.py` holds the parsing, the delay arithmetic (`defer_delay_seconds`: 15 s doubling to 900 s, cut by up to half at random, `MAX_RATE_DEFERS` 10) and `LaunchRateLimiter`, which raises one counter row per workflow and per asset per UTC minute with a conditional `UpdateItem` in `WorkflowExecutionLocksStorageTable` (rows carry `lockScope = launchRate` and no holder). A workflow with no `launchRate` touches no counter. Over a cap, `_admit_launch` sends a `vamsDeferredLaunch` descriptor back to the dispatch queue with `DelaySeconds`, and past the last deferral to the dead-letter queue with reason `launchRateDeferLimit`; a replay launches only that workflow, after checking the descriptor, that the workflow still has an enabled fileUpload trigger and is dispatchable, the trigger's capability exclusion again, and the limit again. An unreadable counter, a failed send or a missing queue URL launches: a limit never loses a launch. Manual executes are never limited. The workflow row is read through the boto3 DynamoDB resource, which returns every number as a `Decimal`: `launchThrottle._as_int` accepts an int or a whole-number finite `Decimal` and refuses a fractional one, and a test of any numeric read from that row feeds it as the resource returns it. A shipped (system) workflow gets its limit from the deployment (`launchRateOverride`, `vamsSchemaImport.apply_launch_rate_override`). Pinned by `tests/common/workflows/test_launchThrottle.py`, `tests/handlers/workflows/test_launch_rate_override_import.py` and `tests/handlers/workflows/test_trigger_dispatch_launch_rate.py`.

#### **Download as Zip (Prepared Downloads)**

Mirrors `backend/CLAUDE.md` "Download as Zip (Prepared Downloads)".

`handlers/assets/zipDownloadService.py` serves `ZIP_DOWNLOAD_ROUTES` (create, per-asset, all-users and global list, get, cancel/delete, presigned URL), and in the same function the delayed sweep's passes. `lambda_handler` dispatches on the event envelope, never the body: an event with `requestContext` (every API Gateway event has one, and API Gateway cannot add top-level keys) always takes the API path (`handle_api_request`, Tier 1 then Tier 2); without one, a top-level `action` `sweep` goes to `handle_sweep`; any other shape (a terminal callback payload included) is logged and ignored with no read or write (`tests/handlers/zipDownloads/test_zipDownloadService_event_dispatch.py`). Only the sweep state machine invokes it directly. **No terminal callback:** the zip download service is not registered in the system-pipeline callback registry, and a run sends its job nothing when it ends. The job follows its run by the `workflowExecutionId` stored at launch, and the read-time reconcile (`_reconcile`, run by get, both lists, the URL route and the cap check) finalizes it from the run's main execution row on the next read (`tests/handlers/zipDownloads/test_zipDownloadService_run_end_reconcile.py`). An incomplete upload no reader or sweep aborted is removed by the `vams.preparedDownloads/` lifecycle rule (`AbortIncompleteMultipartUpload` after one day). The routes and `ZipDownloadRequestsStorageTable` deploy always; with `ZIPDOWNLOADS_ENABLED` false every route answers 404 `Zip downloads are not enabled for this deployment`, checked after Tier 1. The rules:

-   **Ownership.** Jobs are keyed `userId` (the authenticated caller, never a request value) + `requestId` (`common/zipDownloads.new_request_id`, time-sortable); `UserAssetIndex` (`userAssetKey` = `userId#databaseId#assetId`) serves the caller's asset list. On get, cancel and delete another user's job, or one named under another asset's path, answers the same 404 as a missing one (the URL route's shared view is below). The handler writes no record for such a miss: the request outcome records the 404 as the route's action, failed, `notFound`. Every route also re-checks Tier-2 asset `GET`, and an asset the caller may not read answers exactly as a missing one (#1125 D29): create and both asset lists give the same 404 `Asset not found` (`_asset_not_found`; only the record tells them apart: an existing asset is a denial of the route's action, a missing one the request outcome's failed `notFound`), and the job routes the job-level 404; a `startingToken` must name the caller's own partition.
-   **Shared view (the Download Queue's "Show all users").** `GET /database/{databaseId}/assets/{assetId}/download/zip-all-users` (`API_ZIP_DOWNLOADS_ASSET_ALL_USERS`, a separate path so a role can be granted or denied it) lists every user's unexpired jobs for one asset through `AssetIndex` (`assetKey` = `databaseId#assetId`, written on each job from creation; a row without it is listed only to its requester), one bounded page per call with a `startingToken` that must name the same asset. Tier 1 on the route, then Tier 2 asset `GET`; a caller who may not read the asset, or a missing asset, gets the same 404 `Asset not found`, recorded as for the asset list. Other users' rows (`zd.to_shared_job_item`) carry `requestedBy`, status, dates, size and the selection summary (no preview, no keys, no run id), plus the API's advisory flags for the caller, which every list returns from one definition, `_row_flags` (#1125 D36, D37; the per-user and per-asset lists carry them on the caller's own rows through `zd.to_own_job_item`): `canDownload` (SUCCEEDED, Tier 1 on the row's URL route, for another user's job Tier 1 on the asset's file download route `POST /database/{databaseId}/assets/{assetId}/download`, and not refused by the compliance quarantine block: `_quarantine_refuses_download` runs the create and URL routes' `check_quarantine_block` once per distinct asset per call, only for a row that could otherwise be downloaded, never per row; an unreadable state leaves the flag to the URL route) and `canRemove` (the requester only, Tier 1 on the row's DELETE route). The flags use `_route_allowed` (the enforcer's service object, no audit: advisory); every real call is still checked. `tests/handlers/zipDownloads/test_zip_own_row_flags.py`. The URL route signs another user's archive (`_shared_row`: one `AssetIndex` query on `assetKey` + `requestId`, then a consistent read of the row) only after Tier 2 asset `GET` and Tier 1 on the file download route (the file download path's own checks). Every archive, the requester's own included, then passes `require_distributable_asset` (with the quarantine block, so a quarantined asset answers its 400 before any member is read), the reconcile's 409 and `_recheck_members`: every member in the job's `resolved-manifest.jsonl` must still be present, not archived (delete marker, `vams-status`, archive storage class) and not blocklisted, head-checked on the head-check pool up to `HEAD_CHECK_MAX_FILES`, otherwise from `ListObjectsV2` listings (current objects only, no delimiter) of the sorted member keys in runs of `SHARED_RECHECK_LIST_RUN` (1,000), each under its run's common prefix, starting just below its first member and, when a page ends short of the next unconfirmed member, restarting just below that member instead of continuing (so the unselected files between members cost at most one page per stretch), also on the pool (`_member_run_ok`). The call count follows the member count, not the folder count or the version history; a delete marker leaves a member unlisted, and a listed key that sorts past an unconfirmed member refuses; the listing confirms presence, storage class and extension, while `vams-status` and the content type are read only by a head check. Never a whole listing of the asset root, and never its versions: each run starts just below its first member and stops at its last. A member that fails, or an unreadable member record, refuses with 400 `zd.MSG_ARCHIVE_FILE_UNAVAILABLE` (its own sentence: the archive is built, so it names no selection; create keeps `zd.MSG_ARCHIVED_IN_SELECTION`) (recorded as `zipDownloadUrl` failed, `validation`). Both checks run within `ZIP_DOWNLOAD_SHARED_RECHECK_MAX_SECONDS` (15 s): when it runs out (`MemberCheckIncomplete`) nothing is signed and the route answers 503 `zd.MSG_ARCHIVE_CHECK_INCOMPLETE` ("try again"), never the archived-or-deleted refusal (recorded as `zipDownloadUrl` failed, `internal`). `tests/handlers/zipDownloads/test_zip_large_archive_member_check.py`. A refused permission answers the same 404 and is recorded as a `zipDownloadUrl` denial. A URL issued for another user's archive is recorded as `zipDownloadUrl` with `shared`, `requestedBy` and `downloadedBy` in `details`. Get, cancel and delete stay requester-only (`_owned_row`). `tests/handlers/zipDownloads/test_zip_shared_view.py`, `test_zip_requester_member_recheck.py`.
-   **Audit records.** `lambda_handler` carries `@audited_handler`, and every route records its registered action (`common/auditActions.py`, entity `export`) with `log_action` on success: `zipDownloadList` / `zipDownloadListAllUsers` / `zipDownloadGet` (reads: `requestParameters` page bounds, never the token; `itemCount`), `zipDownloadCreate` (`changes`: the job fields written; `fileCount`, `bytes`, `executionId`), `zipDownloadUrl` (a download, in the file download group: `bytes` = the archive size), `zipDownloadDelete` (`previous` status) and the DELETE route's secondary `zipDownloadCancel` (`changes` / `previous` status, or `details.result` `ended` / `alreadyCancelled`). `_reconcile` records `zipDownloadReconcile` (secondary) for the request's own event (`current_audit_context()`), only when its finalize write took effect, and a delayed sweep pass that acted records the system action `zipDownloadSweep` with `on_behalf_of` the requester. Error responses record nothing in the handler; the request outcome records them. A data-level denial (`_denied`) is recorded under the route's own action, `denied`/`forbidden` (a denied DELETE as `zipDownloadDelete` with `details.intent`), and its 404 is built without the event, so it is the request's one outcome: no failed record from the decorator and none in the errors group (#1125 D34; `test_zip_denial_one_outcome.py`). `tests/handlers/zipDownloads/test_zip_audit_records.py`.
-   **Refuse the whole job.** Create refuses an asset whose location names one object (a single-file asset, `common/assetLocations.is_folder_location`), before any resolution. It refuses on any archived (`vams-status`, GLACIER, DEEP_ARCHIVE), delete-marker or blocklisted file in the resolved selection, through `common/downloadEligibility.py`. Folder and whole-asset entries are pre-scanned within a budget (`ZIP_DOWNLOAD_PRESCAN_MAX_OBJECTS` / `_SECONDS`); the zipArchive container checks every member again before writing, so run time enforces what the budget left. A refusal answers its message without the "VAMS General Error: " prefix (`_refusal_message`, reading `VAMSGeneralErrorResponse.user_message`), the sentence the zip pages quote, with its own status (#1638).
-   **Version pinning.** Per-file `versionId`, or one `assetVersionId` / `assetVersionIdAlias` resolved through `handlers/assets/assetVersions.py` into the manifest's `pinnedFiles`. The resolvers never echo the requested id or alias (#1134).
-   **Preview companions are left out (#1622).** `{file}.previewFile.{ext}` keys (`common/s3PathPatterns.PREVIEW_FILE_PATTERN`), which the file list hides and the export folds, are skipped by the create's pre-scan, explicit-file and asset-version resolution (an explicitly selected one is dropped, not refused; a selection left empty answers `zd.MSG_NO_FILES`), and the request manifest records `zd.INCLUDE_PREVIEW_FILES_KEY` (`includePreviewFiles`) as `zd.ZIP_DOWNLOAD_INCLUDE_PREVIEW_FILES` (`false`), which the container applies.
-   **Launch.** A `SYSTEM_USER` cross-call to the execute function carrying the system-pipeline marker and `systemExecution` (trigger `zd.ZIP_SYSTEM_TRIGGER` `System-ZipDownload`, the zip's own value, which core checks for format only and stores as given; nothing in the zip feature reads it back, so runs recorded under the earlier `Zip-Download` still reconcile by their stored `workflowExecutionId`; context `{v, requestId, userId, databaseId, assetId, manifestKey}`); the request manifest at `vams.preparedDownloads/<db>/<asset>/<userHash>/<requestId>/manifest.json` (auxiliary bucket) is the container's authority.
-   **Status.** `QUEUED` -> `RUNNING` -> `SUCCEEDED` / `FAILED` / `CANCELLED`; every terminal write is `common/zipDownloads.finalize_row` (conditional on a non-terminal status, and on the run id where known). The container writes progress and its own refusal reasons (`ZIPDOWNLOAD:`-prefixed). The read-time reconcile finalizes the rest with `decide_finalization` on the job's next read; a run aborted from the executions views ends FAILED `Cancelled from workflow executions`. Raw execution errors are never shown. **Neither the cancel nor the reconcile waits on a status event.** The user's cancel records CANCELLED itself before it aborts the run. It first records the cancel (`zd.request_cancel`: `cancelRequestedAt`, `cancelRequestedBy` and the stop marker, before anything stops the run); from then on no writer records FAILED (`finalize_row(unless_cancel_requested=True)` in `finalize_ended_run` and the launch-failed reconcile, and the container's `StatusWriter.failed`, condition on the marker being absent) and `decide_finalization` records CANCELLED by the user for a job with the marker and no landed archive, so a reconcile of the run the cancel's own stop ended still ends the job CANCELLED (#1125 D22). A cancel never deletes a job: one that finished before the cancel was recorded keeps its outcome and the DELETE answers `action: ended` with its `status`; only a DELETE of an already finished job deletes it (`tests/handlers/zipDownloads/test_zip_cancel_reconcile_race.py`). The DELETE takes an additive `intent=cancel` (`DeleteZipDownloadQueryModel`): with it a job that is already terminal at read is never deleted (`ended`, or `cancelled` for a CANCELLED job), so a cancel confirmed after the job finished (an open dialog, the CLI's check then DELETE) keeps it; web, CLI and MCP cancels always send it, and without it the route is unchanged (#1125 D23). The container never finalizes a job on SIGTERM: `StatusWriter.stopped` records `stopReason` only, and the read-time reconcile decides from the run's status (ABORTED -> `Cancelled from workflow executions` with `cancelledBy` execution, TIMED_OUT -> timed out, FAILED -> the recorded stop). **A stop outside VAMS ends the run (#1125 D26):** on a SIGTERM no VAMS stopper recorded (no `stopRequestedAt`/`cancelRequestedAt`, job still open: a Batch terminate outside VAMS) the container answers its own task token with `ZipArchiveContainerStopped` after recording `stopReason`, so the run ends FAILED and the reconcile shows `zd.MSG_JOB_STOPPED`; it also heartbeats that token every 2 minutes and the `ZipArchiveBatchJob` state has a 30-minute heartbeat timeout, so a container killed without a SIGTERM ends the wait within 30 minutes. Step Functions records a heartbeat expiry as `States.Timeout`, the same error as the wait's 11-hour bound, so the zipArchive `pipelineEnd` looks the run's job up and names the end: `ZipArchiveHeartbeatLost` (ran inside the bound; mapped to `zd.MSG_JOB_LOST` `The archive job stopped responding`), `ZipArchiveJobQueued` (still queued) or `ZipArchiveJobNotStarted` (failed before start), or `States.Timeout` kept at the bound (`zd.MSG_JOB_TIMED_OUT`); it ends a job still queued or running. The three names are read before the timeout and the recorded stop; the queued and not-started ones map to `zd.MSG_JOB_QUEUED` / `zd.MSG_JOB_NOT_STARTED` (matched by the fixed error names only, never showing the raw error). With a VAMS stop recorded nothing is sent, as before, whichever acts first; `finalize_ended_run` removes the working objects whenever the job ended without its archive, also when another writer's final write won (#1125 D24, `tests/handlers/zipDownloads/test_zip_cancel_intent_and_abort_reason.py`). The read-time reconcile decides from the run's main row. A run that ended outside VAMS reaches that row only through its Step Functions status change event or the execution service's details read, so when a job's row has been idle `RUN_CHECK_IDLE_SECONDS` and the main row is not terminal, the reconcile claims `runCheckedAt` (once per `RUN_CHECK_INTERVAL_SECONDS` per job, at most `RUN_CHECKS_PER_CALL` per list) and makes that details read as SYSTEM_USER (`zipDownloadService._check_run_ended`, the abort's grant), then decides from the re-read row. That is the backstop for a lost event: without it the job would hold a cap slot until it expires. An abort from the executions views writes `ABORTED` on the main row, which the next read of the job finds; a create at the per-user cap reconciles the caller's active jobs before it refuses.
-   **Cleanup.** Cancel aborts the run through the execution service's abort (cross-call) and the open multipart uploads; delete removes every version under the job prefix and the row. A permanent delete of the asset removes every user's jobs of it before any asset record (#2185): the rows (from `AssetIndex`) first, then the open uploads and every version under `vams.preparedDownloads/<databaseId>/<assetId>/`; a cleanup that leaves something answers 400 with the asset kept. A running job stops once its row is gone, and its run ends FAILED (it is not aborted). A job created while the delete runs may not be found: its row reads as not found and it expires with the 7-day rule. `common/zipDownloads` refuses any cleanup prefix that is not exactly one job's, except the permanent delete's, which is exactly one asset's. Retention is the table TTL plus the `vams.preparedDownloads/` lifecycle rule, and reads hide rows past `expiresAt`.
-   **No reserved database id.** Other auxiliary objects live under `{databaseId}/`; the prefix's first segment `vams.preparedDownloads` has a dot, which a database id (`^[-_a-zA-Z0-9]{3,63}$`) never has, so the lifecycle rule can never match a database's data and no id is reserved (a database named `preparedDownloads` is ordinary).

Retention is the fixed `common/zipDownloads.ZIP_DOWNLOAD_RETENTION_DAYS` (7; CDK mirror `ZIP_DOWNLOAD_RETENTION_DAYS` in `storageBuilder-nestedStack.ts`, which the `vams.preparedDownloads/` lifecycle rule uses). Environment: `ZIPDOWNLOADS_ENABLED`, `ZIP_DOWNLOAD_MAX_FILES_PER_REQUEST`, `ZIP_DOWNLOAD_MAX_TOTAL_BYTES_PER_REQUEST`, `ZIP_DOWNLOAD_MAX_ACTIVE_PER_USER`, `ZIP_DOWNLOAD_SHARED_RECHECK_MAX_SECONDS` (optional), `ZIP_ARCHIVE_WORKFLOW_DATABASE_ID`, `ZIP_ARCHIVE_WORKFLOW_ID`, `EXECUTE_WORKFLOW_V2_LAMBDA_FUNCTION_NAME`, `EXECUTION_SERVICE_FUNCTION_NAME`, `PRESIGNED_URL_TIMEOUT_SECONDS`; the zip table via `ResourceKeys.ZIP_DOWNLOAD_REQUESTS_STORAGE_TABLE`.

#### **Zip Download Stops, Landed Archives and the Delayed Sweep**

Mirrors the rest of the "Status" rule in `backend/CLAUDE.md` "Download as Zip (Prepared Downloads)".

-   **A run that ended without the archive.** `finalize_ended_run` records a run that SUCCEEDED without the archive as FAILED `The archive was not produced`, and a FAILED or TIMED_OUT run the container did not report as FAILED with its documented message. A create at the per-user cap reconciles the caller's active jobs before it refuses (`_cap_reached`, the same run-check budget), so a job whose run ended unseen frees its slot on the next create.
-   **A landed archive wins with one outcome.** StopExecution and a Batch terminate do not stop a container still writing, so `finalize_ended_run` (the read-time reconcile) and `cancel_job` (the user's cancel) abort the job's open multipart uploads before they decide, and record SUCCEEDED whenever the key's current object is the one this job's upload created, whatever the run's status and whatever the abort answered: S3 answers 204, not NoSuchUpload, to an abort sent during or after a Complete that succeeds, and the object stays (#1123 D1; `tests/handlers/zipDownloads/test_zip_abort_204.py`). "Landed" is identity, never presence or size: the container records a fresh `archiveUploadToken` on the row in its RUNNING write and stamps it as object metadata (`ARCHIVE_UPLOAD_TOKEN_METADATA`, the same `common/s3MetadataKeys.VAMS_COPY_UPLOAD_TOKEN_METADATA_KEY` the large object copy engine stamps its `destUploadToken` under) on CreateMultipartUpload; `landed_archive` compares the two with the helper the engine's `landed_object_version` also uses (`s3MetadataKeys.is_own_upload_object`; `tests/handlers/assets/test_upload_token_shared.py`), and the finalizers re-read the row after the abort. A row without a token has no landed archive, and a cancel that finds the archive landed records SUCCEEDED and keeps the job (`action: ended`). The container side is in `backendPipelines/CLAUDE.md` (archive); `backendPipelines/utility/zipArchive/container/tests/test_terminal_races.py` drives the real container and these finalizers through every ordering.
-   **No part is left behind (#1125 D16).** S3 keeps a part whose UploadPart was in flight during an abort, so every stopper first records `stopRequestedAt` on the open job (`zd.request_stop`, no status change; the container's sink reads the job before each part and uploads nothing further), then `abort_open_uploads` aborts each upload until ListParts answers NoSuchUpload (`zd.abort_until_gone`, at most `ABORT_SWEEP_ATTEMPTS`, waiting only while it is still listed; the zip download service's role holds `s3:ListMultipartUploadParts` on `vams.preparedDownloads/*`). `tests/handlers/zipDownloads/test_zip_late_parts.py`.
-   **The delayed sweep.** An upload whose abort answered, and whose ListParts then answered NoSuchUpload, can be listed again minutes later. So `_abort_then_reread` (`cancel_job`, `finalize_ended_run`) and `delete_job` (before the row is removed) also start the job's delayed sweep (`zd.schedule_delayed_sweep`, a no-op unless `ZIP_DOWNLOAD_SWEEP_STATE_MACHINE_ARN` is set, which happens only with the feature on; a job stopped without it logs a warning): an execution of `ZipDownloadSweep-<coreStackName>` (`assetFunctions.buildZipDownloadSweep`) named `zipsweep-<hash(userId#requestId)>`, so there is one per job and `ExecutionAlreadyExists` counts as scheduled. Its input `{"zipSweep": zd.sweep_request(row)}` carries the identity plus a snapshot of `archiveKey` and the recorded upload ids, for a row deleted before the passes run. It runs Wait 300, the service with `{"action": "sweep", "final": false}`, Wait 600, then the final pass. Each pass (`zd.sweep_recorded_uploads`) reads the row when it exists: it skips SUCCEEDED and running jobs without `stopRequestedAt`, checks `landed_archive` first, then lists the uploads with the exact archive key as prefix and aborts only the ids in `archiveUploadIds`, which the container records right after CreateMultipartUpload (`StatusWriter.record_upload`). Without the row it uses the snapshot, confined to the job's prefix. Tests: `tests/handlers/zipDownloads/test_zip_delayed_sweep.py` (`GhostS3`).
-   **Auxiliary bucket Region (#1125 D17).** The service registers the auxiliary bucket (the stack's own) for the deployment Region at load (`register_bucket_region`), so the region-routing client never queries `bucketNameGSI` for it on the reconcile and sweep paths.

## 📋 **Development Workflow Checklist**

### **Phase 1: Pre-Implementation**

-   [ ] **Analyze Requirements**: Understand the new API/feature requirements
-   [ ] **Review Gold Standard**: Study `assetService.py` for implementation patterns
-   [ ] **Plan API Design**: Design request/response models and endpoints
-   [ ] **Plan CDK Changes**: Identify required infrastructure changes
-   [ ] **Plan Authorization**: Determine permission requirements and object types
-   [ ] **Plan Frontend Integration**: Identify frontend service changes needed
-   [ ] **Plan CLI Integration**: Identify CLI command changes needed
-   [ ] **Plan Documentation**: Identify documentation updates required

### **Phase 2: Implementation**

#### **Step 1: Backend Models (Pydantic)**

-   [ ] **Create Request Models**: Add Pydantic models in `models/[domain].py`
-   [ ] **Create Response Models**: Add response models with proper typing
-   [ ] **Add Validation Logic**: Include `@root_validator` for complex validation
-   [ ] **Follow Gold Standard**: Use `assetsV3.py` patterns for validation
-   [ ] **Import in Models**: Add new models to appropriate `__init__.py`

#### **Step 2: Backend Handler Implementation**

-   [ ] **Create Handler File**: Add handler in `handlers/[domain]/[handler].py`
-   [ ] **Follow Gold Standard**: Use `assetService.py` patterns for structure
-   [ ] **Normalize the REST event**: Call `request_to_claims(event)` as the first event access (it normalizes internally). Only if the handler reads `requestContext['http']` _before_ claims, `import normalize_event` from `common.auth.apiEvent` and call it as the first statement of `lambda_handler` (see Rule 1)
-   [ ] **Implement Error Handling**: Use comprehensive try/catch with proper exceptions
-   [ ] **Add Authorization**: Include Casbin enforcement with object-type checking
-   [ ] **Add Logging**: Use `safeLogger` for structured logging. It redacts credential keys (`authorization`, `idJwtToken`, `Credentials`, `AccessKeyId`, `SecretAccessKey`, `SessionToken`, `apiKey`, `apiKeySecret`, `rawKey`, the credential headers `x-vams-origin-verify`, `cookie`, `set-cookie`, `x-api-key`, `proxy-authorization`, `x-amz-security-token`, the authorizer context key `vams:originVerifyDigest`, plus the keys the add-on and fork constants lanes register in `ADDON_LOG_SENSITIVE_KEYS` and `CUSTOM_LOG_SENSITIVE_KEYS`) and caller-authored content keys (`configBody`, `templateTags`, `tagValues`, `customTemplateOverride`, `webFormJson`, `inputInstructions`), at every nesting level in dicts, lists, and tuples, and inside a request `body` that arrives as a JSON string. `common/logRedaction.py`, which redacts the free-text log lines returned to callers, reads `LOG_TEXT_SENSITIVE_KEYS`: its own core keys plus the same lane keys. Redaction is key-driven, so an f-string interpolating a payload value bypasses it — log identifiers and counts, never rendered template bodies or tag values. An event-source handler logs `event_log_summary(event)` (`common/eventLogSummary.py`) at entry and the record's ids where it handles it, never the whole event, stream record or DynamoDB image (a metadata row's field name is a value, so even a structured dict escapes redaction); a search-service exception quotes the rejected field value, so an indexing path logs `exception_log_summary(e)` with `logger.error`, not the exception text or `logger.exception`. An API handler, an identity provider trigger or a state machine task logs `event_log_summary(event)` at entry too (route template, path parameter names, query and body sizes, never the typed text), and a search path logs `query_clause_log_summary(clause)` for a generated query; `tests/handlers/test_handlers_log_no_whole_events.py` scans every module under `backend/backend` for log calls (`logger.*`, `self.logger.*`, `log.*`, `print`, including `extra=`, `%` and `.format` formatting, concatenation and f-strings) that pass a request-content name (`event`, `body`, `query_params`, `query_clause`, `item`, `asset_object`, `result`, a stream record or image) outside a summary helper, and fails on one that is not in its reviewed allow-list (each entry has a reason, and a stale entry fails too). A `name['key']`, `name.get('key')` or `name.key` of those names passes only when the key is on the test's reviewed list of identifier keys (ids, counts, status, table keys), so `item['commentBody']`, `event['headers']`, `event['requestContext']`, `record['dynamodb']['NewImage']` and `request_model.dict()` are flagged; `queryParameters`, `request_model`, `requestBody` and `payload` are content names too. The scan cannot see request content bound to a variable name outside that set (`typed = json.loads(event['body'])` then `logger.info(typed)`), content returned by a helper, a listed identifier key that holds text in one module, or a logger whose name does not contain "log"; review new log calls by hand and keep the live log search in the smoke plan. Comment handlers log the comment id and the length of its text, an identity provider trigger logs its trigger source, and a search that sends a query to the engine logs the error by class and status, since the engine's text can quote the query (#1552)
-   [ ] **Resolve Resource Names**: Use `get_table_name(ResourceKeys.*)`, `get_bucket_name(ResourceKeys.*)` from `common.resourceNames` at module level in try/except
-   [ ] **Add AWS Clients**: Configure AWS clients with retry configuration
-   [ ] **Implement Business Logic**: Separate business logic from request handling
-   [ ] **Add Response Enhancement**: Include version info and bucket details where applicable

#### **Step 3: CDK Infrastructure**

-   [ ] **Update Storage Resources**: Add new DynamoDB tables/S3 buckets in `storageBuilder-nestedStack.ts`
-   [ ] **Register Resource Names**: Add constants to `infra/common/resourceParamKeys.ts`, `backend/backend/common/resourceNames.py`, AND `infra/deploymentDataMigration/tools/ssm_resource_lookup.py` (data-migration scripts resolve table/log-group names from these SSM parameters); register descriptor in `resourceNameRegistry`. An add-on table is created in the add-on's own nested stack with `addonDynamoDbTableDefaults()` (`infra/lib/nestedStacks/addon/addonStackHelpers.ts`), and its key goes in the add-on lane instead: `infra/common/addonResourceParamKeys.ts`, mirrored by `AddonResourceKeys` in `backend/backend/common/addonResourceNames.py` and published by the add-on stack with `publishAddonResourceName()`; `ssm_resource_lookup.py` carries no add-on key Exception: a table whose records must outlive an add-on's disable is created in the storage stack with a generic name, follows the core steps (three-way constants included), and is granted only by the add-on's Lambda builders.
-   [ ] **Create Lambda Builder**: Add lambda function builder in `lambdaBuilder/[domain]Functions.ts`
-   [ ] **Configure Environment Variables**: Add handler-specific env vars only (resource names resolved from SSM via `globalLambdaEnvironmentsAndPermissions`)
-   [ ] **Configure Permissions**: Grant appropriate DynamoDB/S3/SNS permissions
-   [ ] **Configure VPC**: Add VPC/subnet configuration based on config flags
-   [ ] **Add KMS Permissions**: Include KMS key permissions for encryption
-   [ ] **Add API Routes**: Register routes in `apiBuilder2-nestedStack.ts` (preferred; the two API stacks stay split so each keeps its own CloudFormation per-template budget — see Rule 6)
-   [ ] **Follow Naming Conventions**: Use consistent naming patterns

#### **Step 4: API Gateway Integration**

-   [ ] **Add Route Definitions**: Use `attachFunctionToApi` for route registration
-   [ ] **Configure HTTP Methods**: Set appropriate HTTP methods for each endpoint
-   [ ] **Add Security**: Confirm the route resolves through the custom VAMS Lambda authorizer (never a built-in CDK authorizer); set `allowAnonymous` only for a deliberately unauthenticated path
-   [ ] **Test Route Paths**: Verify route paths match API documentation

### **Phase 3: Quality Assurance**

#### **Step 5: Testing**

-   [ ] **Write Unit Tests**: Create tests in `tests/handlers/[domain]/`
-   [ ] **Test Success Cases**: Test normal operation flows
-   [ ] **Test Error Cases**: Test all error scenarios and exception handling
-   [ ] **Test Authorization**: Test Casbin enforcement scenarios
-   [ ] **Test Validation**: Test Pydantic model validation
-   [ ] **Mock AWS Services**: Use proper mocking for DynamoDB, S3, SNS
-   [ ] **Run All Tests**: Ensure `pytest` passes with coverage

The add-on and custom lane modules (`common/addonConstants.py`, `common/addonResourceNames.py`, `custom/`) are pure data and need no mock under `tests/mocks/`. `common` is a `MagicMock` in `tests/conftest.py`, so the conftests register `common.addonConstants` in `sys.modules` by path before `constants.py` loads, as they do for `common.apiRouteTypes` and `common.addonApiRoutes`; `tests/conftest.py` also registers `common.addonFeatures`, which both route modules import, and `common.addonAssetCapabilities` and `common.assetCapabilities` (the capability registry, which the asset and database models import at module level; the test harness registers them again for each test, so a test patching them for an already-loaded handler uses `tests/assetCapabilityProbes.install(..., namespace=<function>.__globals__)`), and `common.addonResourceNames`, because add-on handlers import it at module load. `common/addonFeatures.py` reads `ADDON_FEATURES_ENABLED` on every call, and with the variable unset the route and object-type listings include every add-on entry, so a test of a listing that leaves a disabled add-on out sets or deletes the variable with `monkeypatch` (`tests/handlers/auth/test_addon_listings_follow_deployment.py`). The `handlers.auth` mock carries `AUTH_METHOD_JWT` and `AUTH_METHOD_API_KEY`, pinned to the real module's values by `tests/handlers/auth/test_request_to_claims_authMethod.py`. The root `conftest.py` also loads `common.vectorsearch.fileClassIntent` by path early, because `models/vectorsearch` reads its class ids at module level when the model tests are collected. A test that needs populated lanes loads a private copy of `constants.py` with stand-in lane modules (`tests/common/test_constants_extension_lanes.py`). Tests that pin the constraint lists pin the `CORE_*` lists, so they hold in a fork that fills the lanes. `customLogging/logger.py` and `common/logRedaction.py` import their merged key lists from `common.constants`, so `tests/conftest.py` also loads the real `constants.py` once by path and pins `LOG_SENSITIVE_KEYS` and `LOG_TEXT_SENSITIVE_KEYS` on the mock `common.constants`; a redactor imported under the mock then redacts the real keys.

An add-on's tests sit under `tests/handlers/addon/<add-on>/`, and its own test-suite rules (harness modules, captured fixtures) live in that add-on's `CLAUDE.md` and Kiro `ADDON_*.md` file. An add-on that ships routes records, per shipped permission template, the methods each template allows on them as `ROUTE_GRANTS` in `tests/handlers/addon/<add-on>/addonRouteGrants.py`: `tests/handlers/auth/test_permission_templates_addon_routes.py` merges every such file, refuses a route two sources decide, and evaluates each decision through the real policy generation and Casbin evaluation.

#### **Step 6: Frontend Integration**

-   [ ] **Update API Service**: Add methods to `web/src/services/APIService.ts` (or update existing API Paths that may not be always in this file)
-   [ ] **Follow Frontend Patterns**: Use boolean/message return patterns
-   [ ] **Handle Response Formats**: Support both legacy and new response formats
-   [ ] **Add Error Handling**: Include proper error message extraction
-   [ ] **Test Frontend Integration**: Verify frontend can consume new APIs

#### **Step 7: CLI Integration**

-   [ ] **Update API Client**: Add methods to `tools/VamsCLI/vamscli/utils/api_client.py`
-   [ ] **Add Constants**: Add API endpoints to `constants.py`
-   [ ] **Add Exceptions**: Create specific exceptions for new error scenarios
-   [ ] **Add Commands**: Create CLI commands if needed
-   [ ] **Test CLI Integration**: Verify CLI can consume new APIs

#### **Step 8: Documentation Updates**

-   [ ] **Update API docs in BOTH places**: API documentation lives in two independent sources that must be kept in sync — (1) the OpenAPI spec `documentation/VAMS_API.yaml` (paths + component schemas), and (2) the Docusaurus reference page `documentation/docusaurus-site/docs/api/{domain}.md` (e.g. `api/auth.md` for `/auth/*`). Add/rename/change the endpoint in **both**; updating only one leaves the docs inconsistent.
-   [ ] **Update Docusaurus developer docs (`documentation/docusaurus-site/docs/developer/`)**: Add architecture and usage information
-   [ ] **Update Docusaurus permissions docs (`documentation/docusaurus-site/docs/concepts/permissions-model.md`)**: Add authorization mappings for new endpoints
-   [ ] **Update README**: Update overview if major features added
-   [ ] **Add Code Examples**: Include usage examples in documentation

#### **Step 9: Code Quality**

-   [ ] **Run Black**: Format code with `black backend/`
-   [ ] **Run MyPy**: Type check backend code
-   [ ] **Run Flake8**: Lint backend code
-   [ ] **Check CDK Lint**: Run CDK linting on infrastructure code
-   [ ] **Review Error Messages**: Ensure user-friendly error messages
-   [ ] **Review Logging**: Ensure proper structured logging

## 📐 **Handler Standards** (numbered separately from the Mandatory Rules below)

### **Standard 1: Follow Gold Standard Implementation (assetService.py)**

### **Standard 2: Page S3 and DynamoDB listings to exhaustion when the full set is needed**

S3 `list_object_versions` / `list_objects_v2` and DynamoDB queries cap a single
call (`MaxKeys`, `Limit`, one page). When the result must be complete, page to
exhaustion — a bare `list_object_versions(..., MaxKeys=N)` silently drops versions
beyond `N`, producing wrong archive status and truncated history. For S3
versions/objects use the shared helpers `common.s3.list_all_object_versions()` /
`list_all_objects()` (page-size constants `S3_VERSIONS_PAGE_SIZE` /
`S3_OBJECTS_PAGE_SIZE`; both accept an optional `max_keys` / `max_objects` cap for
best-effort sampling). Existence-only checks (`MaxKeys=1`) are the allowed
exception.

To check whether a single key or a specific `versionId` is archived, do **not**
list versions — use `common.s3.is_object_version_archived()`, which issues one
`HeadObject` (405 MethodNotAllowed = delete marker, 200 = live, 404 = missing) and
is O(1) regardless of version count. Handler-local `is_file_archived` helpers must
delegate to it.

**A DynamoDB `FilterExpression` is applied AFTER the page is read, so a single filtered
call is not a lookup and not an existence check.** DynamoDB reads up to 1 MB (or `Limit`
items) and only then discards the non-matching ones. Empty `Items` alongside a present
`LastEvaluatedKey` is the normal shape for "the match is on a later page" — it does not
mean "no such item". Three consequences, each of which has occurred in this codebase:

-   `len(response['Items']) > 0` as an existence test is a **false negative** once the
    table outgrows one page. The caller then accepts a duplicate, accepts a link that
    closes a cycle, or treats a node with children as a leaf.
-   A filtered `scan` used to fetch **one** row by a non-key attribute returns `None` for a
    row that exists. Query a GSI on that attribute instead of scanning.
-   `Limit=N` bounds items **evaluated**, not items returned, so a narrow filter over a wide
    window legitimately returns an empty page plus a `NextToken`.

This is the one place the S3 exception above does not carry over: S3 applies `Prefix`
server-side before `MaxKeys`, so `MaxKeys=1` genuinely answers "does this exist".

What a `Prefix` + `MaxKeys=1` listing answers is "does anything under this prefix exist" —
not "does this exact key exist". `Prefix` is a prefix match, so the listing also returns
longer keys (`file.glb` matches `file.glb.previewFile.png`). Counting the returned entries
therefore attributes a sibling's state to the requested key; match each entry's `Key` back
to the key being asked about.

When the **handler** needs every row (cascade delete, cycle check, existence test,
descendant walk), reach for the shared helpers in `common.dynamodb` first:
`query_all_items(table, **query_kwargs)` returns every matching item and
`query_has_match(table, **query_kwargs)` answers an existence check, stopping at the first page
that yields one. Hand-roll the loop only for a `scan`, or where the walk needs its own bound —
loop on `LastEvaluatedKey`:

```python
from boto3.dynamodb.conditions import Key

rows = []
query_kwargs = {'KeyConditionExpression': Key('databaseId').eq(database_id)}
while True:
    response = table.query(**query_kwargs)
    rows.extend(response.get('Items', []))
    if 'LastEvaluatedKey' not in response:       # presence, not truthiness
        break
    query_kwargs['ExclusiveStartKey'] = response['LastEvaluatedKey']
```

Two details decide whether that loop is correct:

-   **Test key presence, not truthiness.** DynamoDB omits `LastEvaluatedKey` when the walk
    is complete and never returns a falsy one, so both forms agree in production but not
    under test: `response.get('LastEvaluatedKey')` against a bare `MagicMock` is truthy on
    every iteration and the loop never terminates, while `in` resolves `False` and exits.
-   **Assign any "drained"/"complete" flag on every exit path.** A flag set only on the
    `LastEvaluatedKey`-absent branch reports the opposite of the truth whenever an early
    `break` (a page cap, a found-it short-circuit) leaves the loop first.
-   **An existence check fails the OPPOSITE way under a stub, so converting one to
    `query_has_match` inverts what an unpatched table does to its test.** `MagicMock.__len__`
    defaults to `0` while `__bool__` defaults to `True`, so
    `len(response.get('Items', [])) > 0` answers `False` against an under-stubbed reader
    (failing safe), whereas `query_has_match` — which returns on the first non-empty page
    via `if response.get('Items')` — answers `True` after one read. A test asserting
    `assert has_children is True` then **passes having read nothing**, retiring the
    assertion rather than failing inconclusively. Defend with both: assert a read count or
    `Pager.assert_paged_to_exhaustion()` in-band on your own double, and patch the object
    the function's `__globals__` actually resolves (`patch.object` is effective only when
    `function.__globals__ is module.__dict__`; one source file loaded twice yields two
    module objects sharing a `__file__` but owning separate globals).

**Batch reads.** Resolving many rows by full primary key (the assets a page of executions
references, the pipelines a page of workflows references, the assets in a link tree, the
current-version rows of a page of listed assets) goes through
`common.dynamodb.batch_get_items(dynamodb, table_name, keys, *, max_retries=3,
backoff_seconds=0.05)`, never a hand-rolled `batch_get_item` loop. It chunks at the 100-key
per-call limit, deduplicates keys (DynamoDB rejects a chunk carrying a duplicate), and
re-requests `UnprocessedKeys` with exponential backoff — the shape a partial throttle or a
16 MB response takes, which arrives as HTTP 200 and so sits outside the botocore retry config.

It returns `(rows, unresolved_keys)`. A key absent from both is an item that does not exist;
a key in `unresolved_keys` is one the read did not complete within the budget. Keep the two
apart in the caller — a throttled read must not be reported as a deleted asset or, after
authorization, as a denial — and decide what to do with the leftover: read it per-item
(`executionService`, `assetExportService`, `assetService` listings), report it as unresolved
(`assetLinksService`), or log and degrade with `max_retries=0` where the data is a display-only
hint (`workflowService`). A `ClientError` propagates; the caller owns its fallback.

**Targeted updates.** `common.dynamodb.to_update_expr(record)` returns the names map, values map and
`SET` expression for an `update_item`. The helper names its placeholders `#u<i>` / `:u<i>`, so a boto3
condition object (`ConditionExpression=Attr("rev").eq(n)`) is safe in the same call: boto3 renders it with
`#n<i>` / `:v<i>` and merges those into the maps, replacing any entry of the same name. A hand-built update
expression combined with a condition object must avoid `#n<i>` / `:v<i>` for the same reason.

### **Standard 3: Paginate large GET responses; never return an unbounded in-memory set**

A response that can exceed the AWS Lambda synchronous response limit (6 MB) must
page externally: accept `maxItems`/`pageSize`/`startingToken` and return
`NextToken`, defaulting the sizes to named constants (mirror the asset-listing and
metadata-listing handlers). Do not use DynamoDB `paginator.build_full_result()` to
accumulate every record for a user-facing GET. When ordering or enrichment requires
the full set first (e.g. metadata schema injection/ordering), enrich the full set,
then offset-slice to the page. Limits that bound response size or protect Lambda
runtime (e.g. `MAX_TOTAL_PARTS_PER_UPLOAD_REQUEST`, worker-pool caps) stay as named
constants with a rationale comment — keep them. A count cap does not bound a response
whose items vary in size: upload initialization (`uploadFile.py` `initialize_upload`)
also estimates its presigned-URL response from each file's part count and key
(`MAX_UPLOAD_INITIALIZE_RESPONSE_BYTES` and the overhead constants in `models/assetsV3.py`)
and refuses an over-budget request with a generic `400` before it creates any multipart
upload. CLI and web clients that consume a paginated GET must follow `NextToken` to
retrieve the complete set.

**The token must round-trip, and nothing checks that for you.** The value the handler emits
has to be something the request model accepts back, on the parameter the handler actually
reads. Emitting the raw `LastEvaluatedKey` **dict** as `NextToken` while the request model
declares `startingToken: Optional[str]` yields a token no client can return: page one looks
correct, every later page is unreachable, and no error is raised anywhere. Build the token with
`common.pagingToken.issue_token` and read it with `read_token` (after `bind_request(event,
claims_and_roles)` in the handler): the token is a string, opaque, tied to the caller and the
request, and expires after 24 hours, so clients cannot depend on its interior. Never encode a
cursor by hand. Pin it with a test that takes the token from page one, feeds it back, and asserts page two begins
where page one stopped — asserting only that `NextToken` is present passes on a token that
cannot be used.

### **Standard 4: Keep handlers portable across AWS partitions**

Handlers run in `aws`, `aws-us-gov`, `aws-eusc` (EU Sovereign, region
`eusc-de-east-1`), and potentially `aws-cn` / `aws-iso*`. A partition defect is
invisible in commercial tests and surfaces as a runtime 500 or a validation
rejection that reproduces **only** in the affected partition. There is deliberately
no central partition helper in the backend — these four rules are the contract.

1. **Never build an ARN from a hardcoded partition.** Either parameterize it
   (`common/workflows/stepfunctions_builder.py` threads a `partition` argument
   through every state-machine integration ARN, sourced from the `AWS_PARTITION`
   Lambda env var read in `common/workflows/workflowAsl.py`), or parse an ARN you
   already hold (`handlers/workflows/executionService.py` splits a resource ARN,
   falling back to the execution log-group ARN, to recover
   partition/region/account). Prefer parsing when an ARN is in hand — no env var,
   cannot drift. `AWS_PARTITION` is set on the `workflowService` Lambda only, so a
   handler needing it must have its CDK builder updated or derive it from an ARN.

2. **Never hardcode an endpoint hostname or DNS suffix.** Suffixes differ per
   partition — `amazonaws.com`, `amazonaws.com.cn`, **`amazonaws.eu`** (EU
   Sovereign), `c2s.ic.gov`, `sc2s.sgov.gov`, `cloud.adc-e.uk`, `csp.hci.ic.gov`.
   Construct plain boto3 clients with **no `endpoint_url`** and let the SDK resolve
   per region; read service endpoints (e.g. the OpenSearch host) from SSM. Region
   comes from `os.environ["AWS_REGION"]` — avoid a `"us-east-1"` default, which
   silently points at the wrong partition if the variable is ever missing.

    **Asset buckets may be in another Region, so every S3 call on an asset bucket
    goes through `common.s3`'s Region-routing client**, never a module-level
    `boto3.client('s3', ...)` of the handler's own: `s3 = region_routing_s3_client()`
    (or `region_routing_s3_resource()`) signs each call for the Region of the
    `Bucket` it names, resolved from the bucket details the handler read
    (`bucket_region_fields(row)` spreads `bucketRegion`/`bucketAccountId` into every
    bucket-details dict) or from the buckets table's `bucketNameGSI`.
    `copy_s3_object()` is the one copy path: a managed copy by the destination-Region
    client, or a streamed GET→PUT when `VAMS_LAMBDAS_IN_VPC` is `true` and the
    Regions differ, since an S3 interface endpoint does not serve cross-Region
    `CopyObject`. The final copy of an upload or workflow output goes through
    `copy_s3_object_repeat_safe()` instead (#1848): below 8 MiB each attempt is one
    request on the one-attempt client (`S3_ASSET_SINGLE_ATTEMPT_CLIENT_CONFIG`, a
    departure recorded under `backend/CLAUDE.md` critical rule 6), and after a retryable error it checks by the
    caller's fresh `vams-copyuploadtoken` whether the attempt landed before it
    copies again, so a throttled copy S3 already stored is not written twice.
    Ratchet: `backend/tests/handlers/databases/test_buckets_listing_region.py`;
    mock parity: `backend/tests/common/test_s3_region_routing.py`; the repeat-safe
    copy: `backend/tests/common/test_s3_repeat_safe_copy.py`.

    **`ExpectedBucketOwner` is added in `common.s3`, never in a handler.** A bucket
    row with a 12-digit `bucketAccountId` (cross-account external registration)
    makes every request the asset clients send for it carry `ExpectedBucketOwner`
    (`ExpectedSourceBucketOwner` for a copy source), so a re-registered bucket name
    owned by another account answers `AccessDenied`. `register_bucket_owner()` is
    filled by `bucket_region_fields(row)`, `s3_client_for_bucket` and the
    `bucketNameGSI` lookup (a registration without the field clears it); a botocore
    `before-parameter-build.s3` hook on every `common.s3` client adds the parameter,
    and an `after-call.s3` hook logs a warning (bucket name only) when S3 answers
    AccessDenied to a request that carried it. Pipeline coverage is narrow: only
    the five `manifestHelper.s3_client_for_region()` call sites; most pipeline
    Lambdas and all containers do not pass the owner. It fails open (no known owner: called as
    before), keeps a caller-set value, and never touches presigned URLs. An S3 client
    built outside `common.s3` is not covered. Test:
    `backend/tests/common/test_s3_expected_bucket_owner.py`.

    **S3 Transfer Acceleration is decided in `common.s3`, never in a handler.** A
    bucket row with `isAccelerated: true` (BOOL, missing is false) makes the router
    sign `get_object`, `upload_part` and `put_object` presigned URLs for
    `<bucket>.s3-accelerate.amazonaws.com`, in the commercial partition (`aws`)
    only; the flag is ignored and a warning logged elsewhere. Every other operation
    keeps the ordinary client, and a bucket without the flag signs the same
    path-style URL as before. An accelerate problem (a name with a period or one
    botocore cannot virtual-host, a FIPS endpoint setting, any signing error) is
    logged once per bucket per cache window and the ordinary URL is returned.
    `s3_accelerated_client_for_region(region)` is `S3_ASSET_CLIENT_CONFIG` plus
    `use_accelerate_endpoint`, one per Region. `bucket_is_accelerated(name)` reads
    the row through `bucketNameGSI` and caches it for 600 s (the Region cache never
    expires, the flag must); a failed read keeps the last known value and is retried
    after 30 s. The auxiliary bucket has no row and follows the effective default
    asset bucket; the artefacts and staging buckets are never accelerated.
    Server-side consumers never presign. Tests:
    `backend/tests/common/test_s3_transfer_acceleration.py` (includes a ratchet that
    every presigning module holds `region_routing_s3_client()`).

3. **New ARN/URL validators must accept every partition.** Compose them from
   `aws_partition_group` (`aws`, `-us-gov`, `-cn`, `-eusc`, `-iso[-x]`) and
   `aws_dns_suffix_group` in `common/validators.py`; never inline `arn:aws:`. A
   commercial-only pattern passes every commercial test and rejects legitimate
   input only in the affected partition — the hardest failure to attribute.
   `infra/lib/helper/const.ts` (`SERVICE_LOOKUP`) is the authoritative partition +
   suffix list; keep these groups in step with it.

4. **A service or model may not exist everywhere.** Bedrock model ids differ (both
   restricted config templates pin an older Sonnet), OpenSearch engine versions
   differ, and some services are absent. Take such values from configuration the
   CDK layer supplies per partition rather than hard-coding them.

The `GOVCLOUD` feature switch is present in `featuresEnabled` for **both** GovCloud
and EU Sovereign (both templates set `app.govCloud.enabled: true`), so treat it as
"restricted partition" rather than literally GovCloud. The CDK-side rules —
including the `AWS::Lambda::EventSourceMapping` tag restriction that fails a
GovCloud deploy outright — are in `.kiro/steering/CDK_DEVELOPMENT_WORKFLOW.md`.

### **Indexing event envelopes** (mirrors `backend/CLAUDE.md`)

**Indexing event envelopes.** `common/indexing/envelopeWalker.py` is the one walk over an indexing consumer's SQS batch. `iter_units(event)` yields `(sqs_record, kind, payload)` with `kind` one of `s3`, `dynamodb`, `reconcile` or `decodeFailure`, reading the SNS `Notification` of S3 records, the bucket-sync nested shape, a DynamoDB stream message, and the raw `vams:reconcile` body (`RECONCILE_EVENT_SOURCE`, `eventSource` at the body's top level, no SNS envelope). An `s3` unit carries the innermost `ASSET_BUCKET_ID` stamp of its envelopes, which the consumer passes to `fileAttribution.attribute_object(registration_bucket_id=...)`. `walk_with_failures(event, handlers)` runs one handler per kind and reports a failed SQS record once (a record with no identifier is logged, not reported); it logs only kinds, identifiers, counts and `exception_log_summary`. A consumer that needs only the S3 records keeps `common/indexerEvents.s3_records_from_indexer_message`; the walker's docstring lists the four ways the two differ. Import the leaf module (`from common.indexing.envelopeWalker import ...`), which both conftest files register.

### **Standard 5: Feature-gated families do not import each other**

A capability a deployment can switch off wholesale is a **family**: its handlers, its
`common/` package, and its models are all absent when the flag is off. Two exist today —
the OpenSearch semantic search family (`handlers/osSemanticSearch`: the keyword `/search`
route plus the `osFileIndexer` / `osAssetIndexer` stream consumers, on the OpenSearch mode
flags) and the vector family (`handlers/osVectorSearch`, `common/vectorsearch`,
`models/vectorsearch`, on `app.vectorSearch.enabled`). Between them sits `handlers/indexing`,
the **core** that runs in every deployment: `sqsBucketSync`, the `snsQueuing` shims, and
`crReindexer`. Either family deploys without the other, so a module-level import across a
boundary fails the surviving code at cold start — a `500` on every request that synth
cannot see and a suite importing everything never reaches.

-   **A family owns its packages and imports only `common/`.** Behaviour both families
    need lives in a neutral `common/` module, never in either family:
    `common/indexing/{documentIds,fileEnumeration}.py` define "what is an asset file" once
    for the core reindexer and the vector reindexer.
-   **Core never imports a family, and a family never imports core.** Core reaches a
    family through the registry seams every table and route already uses — a `ResourceKeys`
    constant, an `ApiRoute`, a feature switch — and through events: `sqsBucketSync` publishes
    to the storage stack's SNS fan-out topics both families' queues subscribe to, and the
    pipeline publishes `vector.embedding.ready` on the orchestration bus for the vector
    indexer.
-   **A runtime cross-group read is function-scoped and gated.** Two are admitted:
    `vectorSearchService._opensearch_module` imports `handlers.osSemanticSearch.search` inside
    the function, which its callers reach only after `OPENSEARCH_DISABLED` is ruled out: for
    keyword search's API deadline (`_api_deadline`, taken when the handler starts; each query
    of the OpenSearch step waits at most the time it leaves, with no retry) and for
    `_opensearch_step` (a file answer is constrained and
    enriched on the file index; an asset answer on the asset index alone, where
    `_asset_index_step` applies the constraints built for that index and reads each returned
    asset's location through the same client, so it stays one crossing), and
    `crReindexer.ReindexUtility.clear_opensearch_indexes` imports `opensearchpy` inside the
    method. Both are named with a site count in
    `tests/common/test_indexer_families_import_boundary.py`, which walks the tree and fails
    on a module-level import in any direction, an unlisted function-scoped one, or an
    exemption whose site no longer exists. The CDK half (no cross-gated function, no
    cross-wired queue) is `infra/test/platform/t1VectorIndexingWiring.test.ts`.
-   **Each family has its own reindexer when its rows are not derivable from metadata.**
    `crReindexer` re-writes DynamoDB rows so stream consumers re-process them, which is
    enough for OpenSearch documents; a vector row is the output of a Bedrock run, so
    `vectorReindexer` enqueues one system-workflow launch per latest live file version. With `skipIndexed` (`enqueue` only, vector search on) it leaves out a file whose current S3 version already has a whole-file vector item written by the deployment's embedding model (`DynamoDbVectorStore.item_exists_for_model`; one HEAD and one keys-only read per file, a failed check enqueues the file), and reports `skipped` (#2165).
    Both are invoked directly or as a CDK custom resource on deploy
    (`app.openSearch.reindexOnCdkDeploy` / `app.vectorSearch.reindexOnCdkDeploy`).
    `vectorReindexer` and `systemWorkflowLauncher` are also deployed with vector search off
    whenever the system GenAI metadata pipeline is on and registered; the reindexer then gets
    `VECTOR_SEARCH_ENABLED=false` and refuses `clear` and `both` (`enqueue` is unchanged).

A new family takes the same shape: its own `handlers/<family>` and `common/<family>`
packages, its own SQS queue subscribed to the storage stack's SNS fan-out topics (as the
Garnet and Physna add-ons and the vector indexer do), its own tables registered through
`ResourceKeys`, its own reindexer if needed, and an entry in that guard's family table.

## 🔐 **Security Guidelines for Exception Handling**

### **Critical Security Rule: Secure Exception Handling**

**ALL inner raises of custom exception types (not the final catch wrappers) MUST NOT contain:**

-   Input parameters that reveal system internals
-   `str(e)` exception information from caught exceptions
-   Function names, file paths, or AWS resource details
-   Database schema, table names, or configuration details
-   Lambda function names or internal service identifiers
-   S3 bucket names, keys, or path structures
-   Any information that could aid in system reconnaissance

### **Secure Exception Patterns**

#### **✅ SECURE Pattern - Inner Business Logic:**

```python
# Inner business logic exceptions - Generic messages only
if not bucket_name or not base_assets_prefix:
    raise VAMSGeneralErrorResponse("Database configuration invalid")

if not asset:
    raise VAMSGeneralErrorResponse("Resource not found")

# The empty-token guard is a separate statement before enforce(), never a wrapper
# around it — see "Two-Level Authorization" below.
if len(claims_and_roles["tokens"]) == 0:
    raise VAMSGeneralErrorResponse("Access denied")

if not casbin_enforcer.enforce(resource, "GET"):
    raise VAMSGeneralErrorResponse("Access denied")

# Validation failures - No input parameter details
if len(asset_id) < 3:
    raise VAMSGeneralErrorResponse("Invalid resource identifier")
```

#### **✅ SECURE Pattern - Final Catch Wrappers:**

```python
# Final catch wrappers - Log details internally, return generic messages
try:
    # Business logic here
    result = process_asset(asset_data)
    return result
except VAMSGeneralErrorResponse as e:
    # Re-raise VAMS exceptions as-is (already secure)
    raise e
except Exception as e:
    # Log full details for debugging (internal only)
    logger.exception(f"Error processing asset {asset_id}: {e}")
    # Return generic message to user
    raise VAMSGeneralErrorResponse("Error processing request")
```

#### **❌ INSECURE Patterns - DO NOT USE:**

```python
# ❌ NEVER expose internal exception details
raise VAMSGeneralErrorResponse(f"Error getting bucket details: {e}")

# ❌ NEVER expose input parameters in exceptions
raise ValueError(f"Database {database_id} does not exist")

# ❌ NEVER expose function or service names
raise Exception(f"Error invoking lambda function {function_name}: {e}")

# ❌ NEVER expose file paths or system details
raise Exception(f"Error getting database default bucket details: missing bucket_name")

# ❌ NEVER expose AWS resource details
raise VAMSGeneralErrorResponse(f"S3 bucket {bucket_name} access denied: {str(e)}")
```

### **Failures That Decide Whether Records Are Removed**

-   **Never swallow an exception silently.** Log it, then raise, translate it to a `VAMSGeneralErrorResponse`, or continue with a documented best-effort behavior. `common.assetHistory` and `common.syncTracking` are the deliberate best-effort exceptions.
-   **A delete whose result decides whether records are removed reports a failure, not an empty result.** `assetFiles.delete_s3_prefix_all_versions` raises `S3PrefixDeleteIncomplete` (the keys it deleted and the keys it kept) when it cannot list the prefix or a key keeps a version or delete marker. A `NoSuchBucket` listing is empty; every other listing error, `AccessDenied` included, is a failure. An asset a v2.6 to v2.7 `move` converted (the row's `assetLocationConversion`, `mode` `move`) still holds the old versions of its former file key `K` and of `K.previewFile.{ext}`, outside its location `K/`: the permanent delete, and the single-file delete of the moved file `K/{name}`, first run `common/assetLocationConversion.delete_moved_source_versions`, which reads the conversion record and deletes, at those exact keys, the versions the copies name in `vams-changeassetfileversionfrom` (a `fileRelocate` copy stamped with this asset's database and id), then a key's delete markers once no version is left, each step on a pool of `OLD_VERSION_WORKERS` (8, the version-row pool's limit) that finishes before the next starts; a version no copy names stays. A refused S3 call raises `MovedVersionsDeleteIncomplete` and the delete answers its incomplete message with nothing else deleted; a `pending` move refuses both deletes (`MOVE_PENDING_REFUSAL`), the file delete after authorization and before it looks the moved file up, which the move's first copy may not have written yet. Legacy: it is removed with the single-file location code in the next feature release (`tests/handlers/assets/test_permanent_delete_moved_file_versions.py`).
-   The asset permanent delete deletes the S3 objects before any record and stops on that exception: the files that are gone lose their file records (`delete_files_metadata`: per-file reads up to `FILE_RECORDS_PER_FILE_QUERY_LIMIT` files, above that the asset's rows a bounded page at a time) and auxiliary data (`delete_auxiliary_files_of_keys`), and the asset keeps the rest for a retry. A single-file delete lists the file's previews and checks the file's own delete before it removes its previews and auxiliary data; a preview S3 keeps fails the delete, and a second delete removes it.
-   The refusal message says what to check and echoes no input. See `backend/CLAUDE.md` "Swallowing exceptions silently" and `tests/handlers/assets/test_permanent_delete_s3_failures.py`.

### **Validation and Model Guidelines**

#### **Validator Integration**

-   **Validators Path**: `backend/backend/common/validators.py`
-   **Models Path**: `backend/backend/models/`
-   **Use existing validators** where a validation type exists (see available types below)
-   **Add new validator types** for repetitive validations instead of duplicating logic
-   **Request model verification** for complex business logic that cannot be handled by simple validators

#### **Available Validator Types** (from `backend/backend/common/validators.py`):

```python
# Identity and Reference Validators
'ID'                    # General IDs (3-63 chars, alphanumeric + hyphens/underscores)
'ASSET_ID'              # Asset identifiers (up to 256 chars)
'UUID'                  # Standard UUID format
'EMAIL'                 # Email address format
'USERID'                # User identifier format
'IDENTITY_USERID'       # USERID that also refuses the reserved SYSTEM_USER identity (people, role assignments, API keys)

# String Length Validators
'STRING_30'             # Max 30 characters
'STRING_256'            # Max 256 characters
'STRING_16384'          # Max 16384 characters (free-form caller text, e.g. commentBody)
'STRING_256_ARRAY'      # Array of strings, each max 256 chars

# File and Path Validators
'FILE_NAME'             # Valid filename format
'FILE_EXTENSION'        # File extension format (.ext)
'RELATIVE_FILE_PATH'    # Relative file path format
'ASSET_PATH'            # Asset path format (with isFolder option)
'ASSET_PATH_PIPELINE'   # Pipeline-specific asset paths
'ASSET_AUXILIARYPREVIEW_PATH'  # Auxiliary preview paths

# Object and Content Validators
'OBJECT_NAME'           # Object name format
'OBJECT_NAME_ARRAY'     # Array of object names
'STRING_JSON'           # Valid JSON string format
'REGEX'                 # Valid regex pattern
'NUMBER'                # Numeric value
'BOOL'                  # Boolean value

# Array Validators
'ID_ARRAY'              # Array of IDs
'UUID_ARRAY'            # Array of UUIDs
'EMAIL_ARRAY'           # Array of email addresses
'USERID_ARRAY'          # Array of user IDs

# Specialized Validators
'SAGEMAKER_NOTEBOOK_ID' # SageMaker notebook naming

# Sub-Process Registration Validators (partition-aware where they name a resource)
'ARN'                       # Any AWS resource ARN
'CLOUDWATCH_LOG_GROUP_ARN'  # Log-group ARN
'CLOUDWATCH_LOG_GROUP_NAME' # 1-512 chars, -_./# + alnum
'LOG_STREAM_NAME'           # 1-512 chars, no ':' or '*' (stream names and prefixes)
'SFN_STATE_NAME'            # 1-80 printable chars, no control characters (an ASL state name)
'DISPLAY_LABEL'             # 1-128 printable chars, no control characters
'LOG_SOURCE_TYPE'           # stateMachine | lambda | batch | ecs | container | custom (unknown -> custom)
```

A new validator name is one `_VALIDATOR_DISPATCH` entry **plus** one `LEGITIMATE_VALUES` row in
`backend/tests/common/test_validator_name_dispatch.py` (the table-equality test
`test_the_table_covers_every_implemented_name` fails otherwise) and a negative sample in
`backend/tests/common/test_mock_validators_delegates.py`.

**A new asset ID follows a narrower rule than `ASSET_ID`.** `ASSET_ID` (`filename_pattern`) is checked on every read path, so an ID an earlier release stored stays addressable. Where a caller or bucket sync names a NEW asset, `new_asset_id_pattern` (`new_asset_id_regex`) applies as well: `models/assetsV3.validate_ascii_asset_id` in `createAsset.create_asset` (reached by `POST /assets` and both ingest stages; ASCII and printable only, each refusal with its own `400` message), and bucket sync's auto-create gate and `create_new_asset`. A new ID ends with a letter, digit, `_`, `,`, `'` or `-` (#1946) and holds no two dots in a row (#2184). A folder name the rule refuses gets no asset (`Asset ID ... is not valid`, logged at INFO).

The file-key validators (`RELATIVE_FILE_PATH`, `RELATIVE_FILE_PATH_ARRAY`, `DOWNLOAD_KEY_ARRAY`,
`ASSET_PATH`, `ASSET_AUXILIARYPREVIEW_PATH`) also refuse a key whose **UTF-8 encoding** exceeds
`MAX_S3_OBJECT_KEY_BYTES` (1024, the Amazon S3 object-key limit) — bytes, not characters. The
validator sees only the asset-relative part, so the handlers that resolve a key against the asset prefix
re-check the RESOLVED key before their first S3 call and answer a generic `400` that does not echo the
key: `streamAsset.py`, `streamAuxiliaryPreviewAsset.py`, `downloadAsset.py` and `assetFiles.py`
`create_folder` / `move_file` / `copy_file` (destination key). `uploadFile.py` `initialize_upload` holds
the final key to the upload bound `common/s3PathPatterns.max_uploaded_file_key_bytes(baseAssetsPrefix)`
(998 at a bucket root; the per-upload `temp-uploads/{upload tag}/` staging key must fit too), in the
pre-loop block so a refused batch creates no multipart upload, and its `400` names that bound
(`File key is too long to upload: a file key, including its asset location, may be at most N bytes`).
Every guard calls `common/validators.exceeds_s3_object_key_limit(key[, limit])` rather than
re-implementing the byte comparison; an over-long key is a `400`, never an S3 `ClientError` reported as a `500` (issue #407).

#### **Request/Response Model Strategy**:

1. **Use validators first** where a validation type exists
2. **Add custom `@root_validator`** for complex business logic validation
3. **Create new validator types** for repetitive validation patterns — a new name is **one entry in
   `_VALIDATOR_DISPATCH`** in `common/validators.py`, and nothing else. That mapping is the list of
   valid names, so there is no second set to keep in step with it. A name with no entry has no rule
   to apply, so `validate()` raises rather than reporting the field valid unchecked. The name is
   resolved **after** the empty/optional short-circuits, so an optional field left empty is skipped
   before its validator is consulted — naming one is not required to say there is nothing to check.
4. **Keep validation logic in models**, not in business logic functions

#### **User IDs: Unicode, Normalized Before Validation and Storage**

`USERID` keeps the Unicode-aware `\w` class, so an external IDP's non-Latin username is accepted.
Call `normalize_userid()` / `normalize_userid_array()` from `common.validators` on a caller-supplied
user id **before** validating it and before storing or looking it up. NFKC folds two compatibility
spellings of one name together, and normalizing on only some paths is worse than not normalizing at
all — the mismatch makes a lookup miss a row that exists. `request_to_claims()` normalizes the
caller's own identity, so a handler working from `claims_and_roles["tokens"]` needs no further call.

`confusable_skeleton()` / `find_confusable_userid()` compare how two ids **look** (Cyrillic `а` folds
onto `a`) and belong at **user creation only** — `create_cognito_user` refuses an id that reads the
same as one already in the pool, while an id already stored keeps working. The mapping covers the
Cyrillic and Greek lookalikes and is deliberately partial.

#### **`REGEX` Values Are Checked for Complexity, and Only on Save**

`validate_regex` rejects three things on top of the compile check: a repeating quantifier applied to a
group that itself repeats or alternates (`(a+)+`, `(a|a)*`), a backreference, and more quantifier
ambiguity than one evaluation can afford — the estimated worst-case backtracking search space against a
256-character subject must stay under `MAX_REGEX_SEARCH_SPACE`, which admits at most three unbounded
quantifiers (`.*`, `+`, `{n,}`). The budget is calibrated by measurement: three unbounded quantifiers
separated by literals match in ~16 ms, four in ~1 s, and five do not finish in 25 s. A value that runs
against longer subjects is checked at its own length: `validate_regex(subject_length=...)`, or
`subjectLength` in the `REGEX` spec (`models/compliance.py` checks path patterns at
`MAX_S3_OBJECT_KEY_BYTES`, 1024, which admits two). A value evaluated with `re.search` passes
`searched` (`searched: True` in the spec): unless it begins with `^` (`_anchored_at_start`), the
start positions the search tries count as one more unbounded quantifier; every compliance rule
pattern is searched. This matters because
a constraint criterion value becomes a Casbin `regexMatch(...)` pattern re-evaluated for every policy line
on every authorization decision. General regex stays accepted (literals, character classes, anchors, `.*`, `|`,
un-quantified groups). The check runs on the **save** paths — `ConstraintCriteriaModel`, plus
`validate_substituted_criteria_values()` in the template importer, which re-checks the value produced
by variable substitution because that is what gets stored — and deliberately not on read, where
`ConstraintResponseModel` uses the rule-free `ConstraintCriteriaResponseModel` so a constraint stored
by an earlier release keeps reading back as stored.

The importer also refuses the whole request with a 400 (`TemplateRoleNotFound`, message names the `ROLE_NAME` the caller sent and no other role) when that role is not in the roles table, before any constraint is written. `lookup_role_exists()` is three-state: a lookup that cannot complete raises `RoleLookupError`, which the handler returns as a 500; it is never read as present or absent. Authorization runs first, unchanged.

The policy builder writes each criterion value into its line's `obj_rule` as source escapes, one
`\xNN` / `\uNNNN` / `\UNNNNNNNN` per character (`CasbinEnforcerService._escape_rule_value`), never as
plain text: Casbin's policy reader splits lines on commas outside brackets, and pycasbin rewrites `p.` /
`r.` and `&&` / `||` / `!` throughout the rule text, string literals included, before compiling it. Only
the object-type check every line opens with, `regexMatch(r.obj.object__type, '^<type>\Z')`, carries a
registered type name as plain text (`_object_type_rule`).

#### **Example: Secure Model with Validator Integration**

```python
class CreateAssetRequestModel(BaseModel, extra='ignore'):
    """Secure request model with proper validation"""
    assetId: str = Field(min_length=1, max_length=256)
    assetName: str = Field(min_length=1, max_length=256, regex=object_name_pattern)
    databaseId: str = Field(min_length=4, max_length=63, regex=id_pattern)

    @root_validator(skip_on_failure=True)
    def validate_fields(cls, values):
        # Use existing validators where possible
        (valid, message) = validate({
            'assetId': {
                'value': values.get('assetId'),
                'validator': 'ASSET_ID'
            },
            'databaseId': {
                'value': values.get('databaseId'),
                'validator': 'ID'
            },
            'assetName': {
                'value': values.get('assetName'),
                'validator': 'OBJECT_NAME'
            }
        })
        if not valid:
            # Validator messages are safe to return - they explain restrictions without exposing input values
            logger.error(message)
            raise ValueError(message)
        return values
```

## 🚨 **Mandatory Rules**

### **Rule 1: Follow Gold Standard Implementation (assetService.py)**

All backend handlers MUST follow the patterns established in `assetService.py`:

```python
# ✅ CORRECT - Follow assetService.py patterns
import os
import boto3
import json
from datetime import datetime
from boto3.dynamodb.conditions import Key
from botocore.exceptions import ClientError
from botocore.config import Config
from aws_lambda_powertools.utilities.typing import LambdaContext
from aws_lambda_powertools.utilities.parser import parse, ValidationError
from backend.common.resourceNames import get_table_name, get_bucket_name, ResourceKeys
from common.constants import STANDARD_JSON_RESPONSE
from common.validators import validate
from handlers.authz import CasbinEnforcer
from handlers.auth import request_to_claims
from customLogging.logger import safeLogger
from models.common import APIGatewayProxyResponseV2, internal_error, success, validation_error, general_error, authorization_error, VAMSGeneralErrorResponse
from models.[domain] import [RequestModel], [ResponseModel]

# Configure AWS clients with retry configuration
retry_config = Config(
    retries={
        'max_attempts': 5,
        'mode': 'adaptive'
    }
)

dynamodb = boto3.resource('dynamodb', config=retry_config)
s3 = boto3.client('s3', config=retry_config)
logger = safeLogger(service_name="[ServiceName]")

# Global variables for claims and roles
claims_and_roles = {}

# Load resource names and environment variables
try:
    # Resolve DynamoDB table names from SSM Parameter Store
    required_table_name = get_table_name(ResourceKeys.REQUIRED_STORAGE_TABLE)
    required_bucket = get_bucket_name(ResourceKeys.REQUIRED_BUCKET)
except Exception as e:
    logger.exception("Failed loading environment variables and resource names")
    raise e

def lambda_handler(event, context: LambdaContext) -> APIGatewayProxyResponseV2:
    """Lambda handler for [service] APIs"""
    global claims_and_roles
    claims_and_roles = request_to_claims(event)

    try:
        # Parse request
        path = event['requestContext']['http']['path']
        method = event['requestContext']['http']['method']

        # Check API authorization
        method_allowed_on_api = False
        if len(claims_and_roles["tokens"]) > 0:
            casbin_enforcer = CasbinEnforcer(claims_and_roles)
            if casbin_enforcer.enforceAPI(event):
                method_allowed_on_api = True

        if not method_allowed_on_api:
            return authorization_error()

        # Route to appropriate handler
        if method == 'GET':
            return handle_get_request(event)
        elif method == 'POST':
            return handle_post_request(event)
        # ... other methods

    except ValidationError as v:
        logger.exception(f"Validation error: {v}")
        return validation_error(body={'message': str(v)}, event=event)
    except VAMSGeneralErrorResponse as v:
        logger.exception(f"VAMS error: {v}")
        return general_error(body={'message': str(v)}, event=event)
    except Exception as e:
        logger.exception(f"Internal error: {e}")
        return internal_error(event=event)
```

**Event normalization (`normalize_event`):** The REST API (v1) proxy event differs from the
HTTP API v2 layout handlers are written against in **two** ways that `normalize_event(event)`
(from `common.auth.apiEvent`) reconciles. It mutates in place, is idempotent, and no-ops on
`lambdaCrossCall` events.

1.  **`requestContext.http` block.** Handlers read
    `event['requestContext']['http']['path']` / `['method']` / `['sourceIp']`; the REST event
    exposes these as top-level `path` / `httpMethod` and `requestContext.identity.sourceIp`.
    `normalize_event` injects the v2-style `requestContext.http` block. The injected path is
    stage-relative on every host: through the optional REST API custom domain the event's
    `path` keeps the base path (`/api/database` where execute-api delivers `/database`), and
    `normalize_event` removes that one segment when `requestContext.domainName` is the
    configured domain (`API_CUSTOM_DOMAIN_NAME` / `API_CUSTOM_DOMAIN_BASE_PATH`, set by the CDK
    only when the domain is enabled). The top-level `path` is left as delivered, so dispatch
    on `requestContext.http.path`, never on `event['path']`.
2.  **Null `pathParameters` / `queryStringParameters`.** The REST event sends these as an
    explicit JSON `null` when empty (HTTP API v2 omitted them), so `event.get('pathParameters', {})`
    / `event.get('queryStringParameters', {})` returns `None` — the default applies only when
    the **key is absent**, not present-but-`null`. A handler that then does `params['id']`,
    `'id' in params`, or `int(params['maxItems'])` crashes with `TypeError: 'NoneType' object
is not subscriptable/iterable` → **500**. `normalize_event` coerces a present-but-`null`
    value of either key to `{}`.

-   **`request_to_claims(event)` calls `normalize_event(event)` internally** (first line),
    so the Gold Standard order above — `request_to_claims(event)` as the handler's first
    event access, _then_ read `path`/`method`/params — is already covered for both
    normalizations and needs **no** import or explicit call.
-   **Only when a handler must read `requestContext['http']`, `pathParameters`, or
    `queryStringParameters` _before_ `request_to_claims`** does it
    `from common.auth.apiEvent import normalize_event` and call `normalize_event(event)` as the
    first statement of `lambda_handler`. Reading those before normalization raises
    `KeyError`/`TypeError` → 500 on a real REST request — a failure invisible to CDK synth and
    to unit tests that hand-build a v2-shaped event, so cover the REST-shaped event (including
    `null` params) in tests.
-   **`claims_and_roles["roles"]` comes from the `vams:roles` authorizer context value**, which
    the authorizer (`common/auth/authorizerCore.py`) resolves from the user roles table with a
    60-second per-user cache. Resolving it there — rather than in the Cognito
    pre-token-generation trigger, which only runs for Cognito — is what makes roles available
    for every auth mode (Cognito, external OAuth IDP, API key) and lets a role change take
    effect without re-issuing a token. The value is informational for handlers and audit logs:
    `CasbinEnforcer` re-reads a user's roles from DynamoDB when it builds policy, so
    authorization does not depend on it. Do not reintroduce a role lookup in `preTokenGen`.
-   **A raising `customAuthClaimsCheckOverride` denies the request.** `request_to_claims` marks
    the claims `CLAIMS_CHECK_FAILED` (`claimsCheckFailed: True`) and empties `roles`;
    `CasbinEnforcer` built from marked claims decides on a deny-all service
    (`POLICY_TEXT_DENY_ALL`, never put in the per-user caches) and `enforceAPI` refuses when the
    event's own claims carry the mark, so every route answers 403. `POST /auth/routes`, which
    has no Tier 1 check, refuses it with the no-identity 403.
-   **The authorizer owns the `vams:` context namespace**: `authenticate_request` copies a
    verified token's claims into the context except every key under the reserved `vams:` prefix
    (`RESERVED_CONTEXT_KEY_PREFIX`, matched without regard to case), then sets `vams:tokens` to
    `[username]` (the one id `resolve_user_id` returns: the first of `cognito:username`, `username`, `sub`
    that is a non-empty string, or in external mode the configured `JWT_USER_ID_CLAIM` -- the value roles, MFA and audit use), `vams:roles`, `vams:mfaEnabled` and `vams:externalAttributes` (`[]`). A
    verified token with no username is unauthenticated (401). A new value the authorizer passes
    to handlers takes the `vams:` prefix and is written after the claim copy; never treat a token
    claim as identity, role, MFA or credential-type input.
-   **Accepted token audiences (#1337)**: the authorizer accepts a Cognito token issued to
    `APP_CLIENT_ID` or to one of `ADDITIONAL_APP_CLIENT_IDS`, and an external IdP token whose
    audience (read through `JWT_AUDIENCE_CLAIMS`: `aud` and/or `client_id`, default `aud`, the first listed
    claim present decides) is `JWT_AUDIENCE` or one of `JWT_ADDITIONAL_AUDIENCES` (JSON arrays CDK sets only when
    `app.authProvider.<provider>.additionalTokenAudiences` is non-empty; parsed fail-closed,
    matched exactly). Signature, issuer, expiry and `token_use` checks never depend on the
    audience, and the user's roles still decide. A token that names no user (a Cognito access
    token without `username`, or an external token accepted only through an additional audience
    whose identity is missing or equals its client id, or that carries a machine-token marker:
    `gty` = `client-credentials`, `idtyp` = `app`, `preferred_username` starting `service-account-`)
    is rejected. Primary-audience tokens are not checked, and the markers do not cover every IdP,
    so only user sign-in clients may be listed. The accepted audience reaches the authorization
    audit record as `tokenAudience`; it is not put in the authorizer context.
-   **`claims_and_roles["authMethod"]`** is `"apiKey"` when the authorizer context carries
    `vams:authMethod = apiKey` and `"jwt"` otherwise (JWT callers and Lambda cross-calls alike).
    Handlers that mint or seed a credential refuse `"apiKey"` with 403 so one key cannot be chained
    into another; compare against `handlers.auth.AUTH_METHOD_API_KEY`, never a bare string.
    `claims_and_roles["apiKeyId"]` is the id of the key an API-key caller authenticated with (the
    authorizer's `vams:apiKeyId`), for a handler that decides by the key itself, and `None` for every
    other caller.
-   **An API key cannot create a key or change an expiration.** A caller whose `authMethod` (from
    `request_to_claims`, set by the authorizer's `vams:authMethod`) is `apiKey` is answered `403` on
    API-key create (`POST`) and on any update that carries `expiresAt` (checked before the key is
    read), in every scope, so a key cannot mint its successor or extend itself; the refusal runs in
    addition to Tier 1, after `enforceAPI` has allowed the route. Reads, deletes and updates of only
    `description` or `isActive` follow Tier 1, and JWT callers (Amazon Cognito or the external IdP)
    and Lambda cross-calls are unaffected (issue #433,
    `tests/handlers/auth/test_apiKeyService_api_key_callers.py`).
-   **A temporary session key cannot mint or extend a key.** A temporary session key is an API key
    named with `TEMPORARY_SESSION_KEY_NAME_PREFIX` (`temporary-session-`, `common/constants.py`) that
    a backend component mints for one session through a Lambda cross-call. API-key create and update
    read the caller's key record through `apiKeyId` and answer `403` in every scope to a caller
    authenticated with one; the refusal runs in addition to Tier 1, after `enforceAPI` has allowed
    the route, and a caller whose own key record cannot be read is answered the generic `500`, not
    that refusal. The prefix is reserved: an API-key create that names a key under it is answered
    `400` unless it arrives as a Lambda cross-call
    (`tests/handlers/auth/test_apiKeyService_temporary_session_key_callers.py`).

### **Rule 2: Pydantic Models MUST Follow assetsV3.py Patterns**

**`Field()` silently swallows unknown kwargs.** Pydantic v1 collects any keyword it does not
recognize into `FieldInfo.extra` instead of raising, so a v2 spelling like `pattern=` becomes
an inert annotation that validates **nothing** — the model imports cleanly, tests pass, and
the field is unconstrained. `regex=` is the v1 spelling. `strip_whitespace=` is likewise inert
on `Field()` (it is a `class Config` / `constr` option, not a field constraint), so a padded
value reaches the length and regex checks — and storage — exactly as submitted. A name or id
field trims through `common.validators.trim_name` wired as a `pre=True` validator, which removes
the surrounding whitespace run and preserves interior whitespace. A `description` or `comment` on
a REQUEST model trims through the same validator, declared separately as `_trim_text` so the source
keeps signalling which fields are ids and which are prose; a response or record model does not,
because trimming there rewrites a stored row on the way out. Do not reach for
`anystr_strip_whitespace = True` on the model's `class Config` instead: it strips every string on
the model, including S3 keys and asset-relative paths, where a trailing space is a legitimate part
of the key. `backend/tests/models/test_no_dead_field_kwargs.py` enforces all of this across every
model — including the free-text partition as a rule, so a new `description` must either trim or be
named in its `NO_TRIM_FREE_TEXT` map with a reason — so scaffolding the v2 spelling breaks the suite
rather than shipping an unconstrained field.

**Every post root validator is `@root_validator(skip_on_failure=True)`** (a `pre=True` one stays as
it is). Pydantic v1 drops a field that failed its own validation from the values a post root
validator receives, so without the flag that validator finds the field absent and adds a second,
misleading error to the 400 ("`<field>` is a required field.", "metadata must contain at least 1
item"). `backend/tests/models/test_post_root_validators_skip_on_failure.py` scans `backend/backend/`
and fails on a post root validator without it.

A recursive model dispatches on its tag in a validator (`kind` selects the class and `parse_obj` builds it), because Pydantic 1.10.13 cannot evaluate a string forward reference on Python 3.13 and a `discriminator=` union adds the member class name to the error location.

```python
# ✅ CORRECT - Follow assetsV3.py patterns
from typing import Dict, List, Optional, Literal
from pydantic import Field
from aws_lambda_powertools.utilities.parser import BaseModel, root_validator, validator
from common.validators import validate, trim_name, id_pattern, object_name_pattern

class [Domain]RequestModel(BaseModel, extra='ignore'):
    """Request model for [operation] [domain]"""
    requiredField: str = Field(min_length=3, max_length=63, regex=id_pattern)
    optionalField: Optional[str] = Field(None, min_length=1, max_length=256)

    _trim_names = validator('requiredField', pre=True, allow_reuse=True)(trim_name)

    @root_validator(skip_on_failure=True)
    def validate_fields(cls, values):
        # Custom validation logic
        (valid, message) = validate({
            'optionalField': {
                'value': values.get('optionalField'),
                'validator': 'STRING_256',
                'optional': True
            }
        })
        if not valid:
            logger.error(message)
            raise ValueError(message)
        return values

class [Domain]ResponseModel(BaseModel, extra='ignore'):
    """Response model for [domain] data"""
    id: str
    name: str
    status: Optional[str] = "active"
    timestamp: str
```

### **Rule 3: CDK Lambda Functions MUST Follow assetFunctions.ts Patterns**

```typescript
// ✅ CORRECT - Follow assetFunctions.ts patterns
export function build[Domain]Service(
    scope: Construct,
    lambdaCommonBaseLayer: LayerVersion,
    storageResources: storageResources,
    config: Config.Config,
    vpc: ec2.IVpc,
    subnets: ec2.ISubnet[]
): lambda.Function {
    const name = "[domainService]";
    const fun = new lambda.Function(scope, name, {
        code: lambda.Code.fromAsset(path.join(__dirname, `../../../backend/backend`)),
        handler: `handlers.[domain].${name}.lambda_handler`,
        runtime: LAMBDA_PYTHON_RUNTIME,
        layers: [lambdaCommonBaseLayer],
        timeout: Duration.minutes(15),
        memorySize: Config.LAMBDA_MEMORY_SIZE,
        vpc: config.app.useGlobalVpc.enabled && config.app.useGlobalVpc.useForAllLambdas ? vpc : undefined,
        vpcSubnets: config.app.useGlobalVpc.enabled && config.app.useGlobalVpc.useForAllLambdas ? { subnets: subnets } : undefined,
        environment: {
            // Handler-specific env vars only (resource names resolved from SSM)
            REQUIRED_SETTING: config.app.requiredSetting,
        },
    });

    // Grant permissions
    storageResources.dynamo.requiredTable.grantReadWriteData(fun);
    storageResources.s3.requiredBucket.grantReadWrite(fun);
    storageResources.dynamo.authEntitiesStorageTable.grantReadData(fun);
    storageResources.dynamo.constraintsStorageTable.grantReadData(fun);
    storageResources.dynamo.userRolesStorageTable.grantReadData(fun);
    storageResources.dynamo.rolesStorageTable.grantReadData(fun);

    // Apply security helpers
    kmsKeyLambdaPermissionAddToResourcePolicy(fun, storageResources.encryption.kmsKey);
    globalLambdaEnvironmentsAndPermissions(fun, config);  // Injects VAMS_RESOURCE_PARAM_PREFIX + SSM grant
    suppressCdkNagErrorsByGrantReadWrite(scope);

    return fun;
}
```

### **Rule 4: Authorization MUST Include Casbin Enforcement**

Both tiers must deny when `claims_and_roles["tokens"]` is empty. An empty token list is not
"an anonymous user" — it means no identity could be established, so there is nothing to
evaluate policy against. There are exactly three permitted shapes, and each makes the empty
case deny structurally rather than by remembering to check:

```python
# ── Tier 1: API-level (in lambda_handler) ─────────────────────────────────────
# The flag is pre-set False and only flipped INSIDE the token check, so the empty-token
# case cannot reach the dispatch below.
method_allowed_on_api = False
if len(claims_and_roles["tokens"]) > 0:
    if CasbinEnforcer(claims_and_roles).enforceAPI(event):
        method_allowed_on_api = True
if not method_allowed_on_api:
    return authorization_error()

# ── Tier 2: single resource ───────────────────────────────────────────────────
# The token guard is a SEPARATE statement before enforce(), never a wrapper around it.
resource.update({"object__type": "[objectType]"})
if len(claims_and_roles["tokens"]) == 0:
    return authorization_error()
if not CasbinEnforcer(claims_and_roles).enforce(resource, "GET"):
    return authorization_error()

# ── Tier 2: list filtering ────────────────────────────────────────────────────
# The one shape that may test tokens as a condition: it APPENDS on success, so empty
# tokens yield an empty result rather than an unfiltered one.
allowed = []
for item in items:
    item.update({"object__type": "[objectType]"})
    if len(claims_and_roles["tokens"]) > 0 and casbin_enforcer.enforce(item, "GET"):
        allowed.append(item)
```

```python
# ❌ VIOLATION - single-resource enforce() gated on tokens with no else that denies.
# When tokens is empty the whole block is skipped and execution falls through to the
# mutation below, so the request succeeds unauthorized. This reads as a guard and is the
# opposite of one.
if len(claims_and_roles["tokens"]) > 0:
    if not casbin_enforcer.enforce(resource, "PUT"):
        return authorization_error()

table.put_item(Item=resource)          # reached with NO authorization when tokens == []
return success(body=resource)
```

```python
# ✅ CORRECT - Include proper authorization checks
def handle_get_request(event):
    """Handle GET requests with proper authorization"""
    path_parameters = event.get('pathParameters', {})

    try:
        # Validate parameters
        (valid, message) = validate({
            'databaseId': {
                'value': path_parameters['databaseId'],
                'validator': 'ID'
            },
            'assetId': {
                'value': path_parameters['assetId'],
                'validator': 'ASSET_ID'
            },
        })
        if not valid:
            logger.error(message)
            return validation_error(body={'message': message}, event=event)

        # Get the resource
        resource = get_resource_details(path_parameters['databaseId'], path_parameters['assetId'])

        # Check authorization
        if resource:
            resource.update({"object__type": "[objectType]"})
            # Fail closed: an empty token list means no authenticated identity, so deny
            # rather than fall through to returning the resource. Never gate the enforce
            # inside `if len(tokens) > 0` without an else that denies.
            if len(claims_and_roles["tokens"]) == 0:
                return authorization_error()
            casbin_enforcer = CasbinEnforcer(claims_and_roles)
            if not casbin_enforcer.enforce(resource, "GET"):
                return authorization_error()

            # Convert to response model
            try:
                response_model = [Domain]ResponseModel(**resource)
                return success(body=response_model.dict())
            except ValidationError as v:
                logger.exception(f"Error converting to response model: {v}")
                return success(body={"message": resource})
        else:
            return general_error(body={"message": "Resource not found"}, status_code=404, event=event)

    except VAMSGeneralErrorResponse as e:
        return general_error(body={"message": str(e)}, event=event)
    except Exception as e:
        logger.exception(f"Error handling GET request: {e}")
        return internal_error(event=event)
```

**A check walks only the policy lines that can match its object type.**
`ObjectTypeRoutingEnforcer` (`handlers/authz/__init__.py`, the enforcer
`_create_casbin_enforcer_helper` builds) reads each line's compiled matcher expression when the
policy loads and lists the line under the one object type its
`regexMatch(r.obj.object__type, '^<type>\\Z')` gate names. A line that is not provably gated on one
literal type (regex syntax in the type name, a gate that is not the first conjunct, a top-level
`||`, an unparsable rule, a wrong field count, the deny-all line) is shared by every type in its
original position. A request of type T walks T's lines plus the shared ones in policy order; a type
no line names is denied without a walk. A skipped line would have evaluated `g()` and a false gate
and added only `INDETERMINATE`, so no decision changes.
`tests/handlers/authz/test_casbin_object_type_routing.py` compares it with the all-lines
`ExpressionCachingEnforcer` over every shipped permission template, the seeded roles and synthetic
and hand-written policy sets, and fails when a deny line is dropped or a type misrouted. Keep the
object-type gate as the first criterion of every generated line; a line built otherwise is still
correct but is walked for every type.

**An archived record must pass on its stored id and on its database id.** Archiving an asset and deleting a
database rewrite the record under the partition key `<databaseId>#deleted`; `CasbinEnforcerService.enforce`
allows such a record only when both the stored `databaseId` and the id with the suffix removed pass. A deny on
the database therefore covers its archived records, and an allow written only as `databaseId equals <id>` does
not reach them; to grant archived records, a rule must also name `<databaseId>#deleted` (for example
`criteriaOr`: `equals <id>` OR `equals <id>#deleted`). Pass the stored record to `enforce()` unchanged; do not
strip or add the suffix in a handler for authorization.

**An asset's SNS topic is created on its first subscription, nowhere else (#1557).** `createAsset.create_asset` (the API, the web app and bucket sync) writes no `snsTopic` and holds no `sns:CreateTopic` grant, so creating assets does not count against the account's SNS topic quota. `subscriptionService.create_sns_subscriptions` creates the topic (`asset_sns_topic_name`), tags it `VAMS:createdBy` and `VAMS:stack` with a separate best-effort `TagResource` (`tag_sns_topic`; a refused tag is logged and never fails the subscription, #3100), records it with a write conditional on the asset still existing (`add_sns_topic_in_asset` answers whether it was recorded; when the asset is gone the new topic is deleted and the request fails, #2203), and subscribes the emails; the subscription row is written after the email subscriptions (#2205). Every reader of `snsTopic` (send email, compliance notifications, permanent delete, unsubscribe) treats a missing attribute as "no subscribers", so keep it that way in a new reader. `get_userProfile_Email` falls back to the email of the subscriber's Amazon Cognito user (`get_cognito_email`, `cognito-idp:AdminGetUser` on the pool, only when `USER_POOL_ID` is set: Cognito and the function outside the VPC; #1354).
**A stored location is checked by path segment, and an invalid one is an error.** `AssetLocationModel` and `AssetPreviewLocationModel` (`models/assetsV3.py`) validate keys VAMS wrote, so `validate_stored_location_key` refuses only a `..` path segment (`../x`, `a/../b`, `a/..`): `..x/` and `db/..x/`, the location of an asset an earlier release created with an ID such as `..x`, are valid. Request validators (download keys, preview paths, `bucketExistingKey`, pipeline paths, relative file paths) keep their stricter `..` rules. In `assetService`, `stored_location_model` turns a stored location the models refuse, or one that is not a location, into a `400` (`INVALID_ASSET_LOCATION_MESSAGE`, which names no key), and a location that is absent or null, or whose `Key` is absent, null or empty (earlier releases stored `{"Key": ""}` for an asset without a preview), is no location: `None`, nothing to do. The archive and the unarchive with `unarchiveFiles` check the asset and preview locations, and the permanent delete checks the asset location (its preview prefix is deleted as stored), before any Amazon S3 or DynamoDB change, so an invalid one changes nothing and none of them answers success with the files left as they were.

**An asset is found by its database and asset ids, never by its id alone.** The same asset id can exist in more than one database, so a handler that answers for one asset reads it by key: `common.dynamodb.get_asset_object_from_id(databaseId, assetId, include_archived=False)` requires both ids and reads through `get_asset_record`; `assetIdGSI` serves only cross-database lookups that decide by registration and location (bucket sync, file attribution). Comments and subscriptions are keyed the same way (`common/commentSubscriptionKeys.py`): `CommentStorageTableV2` has partition `databaseId:assetId`, sort key `commentId` (generated by the create) and LSI `AssetVersionIdLSI` (sort key `assetVersionId`), and a soft delete moves the row to `databaseId:assetId#deleted`; `SubscriptionsStorageTableV2` has partition `eventName` and sort key `entityName:databaseId:entityId`. Handlers read only the V2 tables; the v2.6 tables' names are published under `dynamoTables/legacy/` for the `commentSubscriptionKeys` migration step only and are not in `ResourceKeys`. That step keeps one copy record per copied v2.6 comment and subscriber in `CommentStorageTableV2` under partitions starting with `#commentSubscriptionKeys:` (a database id never contains `#`); no handler reads them, and code that ever scans the comment table must skip them. Every comment and subscription handler decides Tier 2 with `asset_authorization_object(record, databaseId, assetId, include_archived)` before it answers 404. Within a database an id stays unique across live and archived rows: `createAsset` refuses an id the `databaseId` or `databaseId#deleted` partition holds, and unarchive refuses while a live row with the id exists (a consistent read, then a conditional put). Tests: `tests/handlers/comments/test_comment_database_keys.py`, `tests/handlers/subscription/test_subscription_database_keys.py`.

**Compiled matcher expressions are cached per user enforcer, never decisions.**
`ExpressionCachingEnforcer` (`handlers/authz/__init__.py`, the parent of
`ObjectTypeRoutingEnforcer`) keeps an **instance-level** dict of compiled `SimpleEval` expressions
keyed on the full inlined rule string, so each distinct policy line is parsed once per enforcer
while every `enforce()` still evaluates every line it walks. The enforcer is owned by one
`CasbinEnforcerService`, so the cache and the routes are per user and are discarded with the
service on the 60-second TTL / MFA invalidation. Never move the cache to class or module level: the
compiled expression holds the enforcer's function map whose `g` is bound to that user's role
manager, so a shared cache would evaluate one user's role links for another.
`tests/handlers/authz/test_casbin_expression_cache.py` pins the instance-level shape, decision
parity against a plain `casbin.Enforcer`, cross-user isolation and TTL/MFA freshness.

#### **Authorizer 401 versus 403**

Mirrors `backend/CLAUDE.md` "Key Concepts", "Authorizer 401 versus 403".

`authenticate_request` (`common/auth/authorizerCore.py`) tags every unauthorized result with a `failure` kind:

-   **`FAILURE_UNAUTHENTICATED` answers 401.** A missing or malformed header; a JWT that is malformed, expired, badly signed, or has the wrong aud/iss/token_use or an unknown kid; an API key that is unknown, disabled, expired, has an unreadable expiry or no userId. `apiGatewayAuthorizerRest.lambda_handler` writes the audit record and then raises `Exception("Unauthorized")` outside its catch-all, which API Gateway answers with 401.
-   **Everything else stays a Deny policy (403)**, `FAILURE_FORBIDDEN` or no kind at all: IP not allowed, an API key whose user has no roles, a misconfigured `AUTH_MODE` or verifier, a JWKS/discovery outage (`TokenVerificationUnavailableError`), an API key table outage (`ApiKeyLookupUnavailableError`), any unexpected error.

Keep three rules:

1. Every API-key "not usable" case gets the same kind as an unknown key (no existence leak).
2. An outage or configuration fault is never `FAILURE_UNAUTHENTICATED`; it must not tell clients to sign in again.
3. The raised message is exactly `Unauthorized` (anything else is a 500), and the internal reason never reaches the client.

Tests: `tests/common/auth/test_authorizerCore_failure_kinds.py`, `tests/handlers/auth/test_apiGatewayAuthorizerRest_unauthorized.py`.

#### **Policy Lines as Data (Search Authorization Filters)**

Mirrors `backend/CLAUDE.md` "Key Concepts", "Policy lines as data".

-   `CasbinEnforcer.effective_object_policies(object_type, action)` returns the caller's applicable lines (`effect`, usable `criteriaAnd`/`criteriaOr`), built by the same `_usable_criteria` filter as the policy text, or `None` when the enforcer was not built from them (shared-cache hit, failed build, unloadable text).
-   Search turns them into OpenSearch filters with `common/searchAuthzFilter.py`: an `upper` bound that fetches every readable document, and a `lower` bound for totals and aggregations that cannot be exact, so counts never include a record the caller cannot open. The per-hit `enforce()` stays authoritative.
-   **A new operator, constraint field, or change to a rule's regex shape must be mirrored in `searchAuthzFilter.py`.** `tests/handlers/authz/test_search_authz_filter.py` compares both bounds with `enforce()` over every field, operator and value shape and fails otherwise.
-   A future search mode (for example vector search) reuses `build_search_authz_filters` / `apply_search_authz_filter` in `handlers/osSemanticSearch/search.py`; never compute counts from unfiltered results.
-   **Database classification.** `CasbinEnforcer.classify(object_type, act, database_ids)` returns FULL, NONE or PARTIAL per database (`classify_database_lines` in `common/searchAuthzFilter.py`); FULL means every asset including archived ones (the live id and `<id>#deleted` both fully allowed); only the `asset` type is classified and ids are evaluated verbatim (pass stored ids); uncertainty is PARTIAL, and a PARTIAL caller keeps the per-object `enforce`. `classify_database_asset_access` (`common/assetScopeClassification.py`) wraps it for assets and logs counts only. Mirrors `backend/CLAUDE.md` "Database classification".

#### **Search Fills the Page**

Mirrors `backend/CLAUDE.md` "Key Concepts", "Search fills the page".

-   `_search_until_page_full` in `handlers/osSemanticSearch/search.py` wraps every dual-index search (POST and simple search). While fewer than `from + size` hits pass the per-hit check and OpenSearch holds more candidates, it fetches a window up to `SEARCH_FILL_GROWTH_FACTOR` times larger, bounded by `OPENSEARCH_MAX_RESULT_WINDOW` per index and by `SEARCH_FILL_MAX_SECONDS`. The window count is not a bound (each window is at least twice the last).
-   The time bound covers the fetches and every per-hit check: `DualIndexResponseProcessor.decide_in_order` stops at the deadline, and `_affordable_window` sizes the next window from the measured fetch and check time per hit. A search stopped by a bound answers with the hits checked so far and reports `relation: gte`.
-   Over both indexes only the merged prefix in true order is answered (`_ordered_prefix_length`), so pages neither skip nor repeat records. Larger windows drop `aggs` and keep the first window's aggregations; per-hit decisions are cached per request in `DualIndexResponseProcessor._decide`.
-   Both keyword search handlers and natural-language search (`vectorSearchService.handle_nlp_search`) run inside `deferred_authorization_audit()`, so refused-hit audit entries are written in batches when the search ends.
-   A hit decided in an earlier window is counted from its remembered decision without a deadline check, so a larger window whose fetch ends past the bound still answers, in order, the hits the earlier windows checked, and stops at its first hit not yet decided (#1773). Never count a hit as checked without a decision of this request.
-   The deadlines are `_check_deadlines`. The fill deadline, `SEARCH_FILL_MAX_SECONDS` from the start, bounds every larger window and the first window's checks past the requested page. The first window's checks until the requested page is full (`decide_in_order`'s `page_deadline` / `page_readable`) may run to the page deadline, the later of the fill deadline and `SEARCH_FIRST_WINDOW_CHECK_SHARE` of the bound (5 s) after the first fetch answers, so a slow first fetch still has its page checked (#1590). It is not the whole API budget, by design: the refused-hit audit writes after the checks grow with their number and must fit the reserve.
-   Neither passes the API deadline, `_api_check_deadline` (#1763): `API_GATEWAY_TIMEOUT_FLOOR_SECONDS` (29 s, the floor `getConfig()` enforces for `apiGatewayTimeoutTime`) after API Gateway received the request (`requestContext.requestTimeEpoch`, so a cold start and the authorizer count), less `SEARCH_RESPONSE_RESERVE_SECONDS` (2.5 s) for the work after the checks. `lambda_handler` takes it first and passes it to both handlers. Without a usable receipt time (none, not a finite number, an integer too large for a float, more than `REQUEST_TIME_SKEW_TOLERANCE_SECONDS` ahead, or older than the floor) it is `SEARCH_REQUEST_MAX_SECONDS` (20 s) from the handler's start. Never measure it with `context.get_remaining_time_in_millis()`: the Lambda timeout is not the API's.
-   When a bound leaves fewer than `from + size` hits passed (`checks_cut_short`), `process_dual_search_response` reports `gte` whatever the filters and adds the `truncated:time` warning (`SEARCH_TIME_BOUND_WARNING_CODE`, `models.search.SearchWarningModel`); the web Search notice (`KEYWORD_WARNING_CODES`), the CLI table output and the MCP keyword search results show it.
-   A new search mode that post-filters hits routes through `_search_until_page_full`; never slice one window.

#### **System Workflow Runs in the Execution Lists**

Mirrors `backend/CLAUDE.md` "System Workflow Runs in the Execution Lists".

`executeWorkflow._persist_execution_records` copies the workflow row's stored `isSystem` onto the execution main row (`build_workflow_execution_record(is_system=)`; only a boolean `True` marks a run). Both list routes in `executionService` hide those rows unless `includeSystem` applies (`INCLUDE_SYSTEM_PARAM`; `vamscli.constants.EXECUTION_LIST_INCLUDE_SYSTEM_PARAM` mirrors the name and a CLI contract test pins it).

-   **Default.** `_resolve_include_system`: an explicit `true`/`false` wins (anything else is `400`); otherwise system runs are hidden, except in a listing scoped to ONE workflow (both halves of its key) that is a system workflow the caller may GET. The applied value is echoed as `includeSystem`.
-   **Fail-visible.** `er.execution_row_is_system` is the one reader: a missing attribute (older rows, no migration) or any non-boolean reads as a user run. The global list's `FilterExpression` term is `attribute_not_exists(isSystem) OR isSystem <> true` for the same reason, and `_global_list_matches_filters` (`excludeSystem`) is the safety net.
-   **Paging.** A hidden row is a fully evaluated row: on the global list it advances the cursor like any filtered row; on the asset list it is a post-filter after `build_execution_items`, so short or empty pages with a `NextToken` are possible. The token format is unchanged.
-   **Not authorization.** It only chooses which rows a page includes; every row still passes `_execution_access_check`. Details, logs, abort, group abort and re-run do not read it.

#### **Workflow Execution Input Metadata: Opt-in Sections**

Mirrors `backend/CLAUDE.md` "Workflow Execution Input Metadata: Opt-in Sections".

`metadataInputs` carries the four metadata types (default ON) and two opt-in keys (default OFF): `assetFileMetadata` and `metadataSchema`. `METADATA_INPUT_DEFAULTS` and `METADATA_INPUT_OPT_IN_KEYS` in `common/workflows/executionRecords.py` define what an omitted key means; `models/pipelines._METADATA_INPUT_KEYS` and `executionValidation._METADATA_KEYS` list all six. A new key goes into all three in the same change.

-   **Off means unchanged.** With both keys absent or `false` the grouped envelope is byte-identical to the one built before they existed (`tests/handlers/workflows/golden/`). Never default an opt-in key ON.
-   **Gathered only when some step asks.** `executeWorkflow._intake_metadata_inputs` turns an opt-in key on at intake only when the workflow enables it AND a step's effective gate (systemConfig + chosen template overrides) does. `narrow_metadata_envelope` drops the section per step on the step's own gate.
-   **`assetFileMetadata`** (`_expand_asset_selections`): a `/` or folder selection is listed with `ListObjectsV2` (current objects only, so archived files never appear), skipping folder markers and `PREVIEW_FILE_PATTERN`; at most `MAX_ASSET_FILE_EXPANSION_PER_SELECTION` (500) per selection, explicit plus expanded file records within `MAX_INPUT_FILES_PER_EXECUTION`, and the listing stops counting at `MAX_ASSET_FILE_EXPANSION_SCAN_KEYS`. It also skips a file whose asset-relative path matches the workflow's own `systemConfig.inputFileFilters.exclude` (`exclude_patterns`, threaded through `_build_grouped_metadata`, `_expand_asset_selections` and `_list_selection_files`; an excluded key is neither returned nor counted against a budget or the scan cap, has its own bound `MAX_ASSET_FILE_EXPANSION_EXCLUDED_KEYS`, and a `/literal/prefix/*` exclude is skipped past with `StartAfter`). Each file's reads go through `_fetch_file_metadata` with the request's identity (`_metadata_service_payload`). Records carry `"expanded": true` and the group carries `fileExpansion`; the persisted input-metadata row stores `expanded: True` only on such a row (`build_input_metadata_record(expanded=)`).
-   **`metadataSchema`** (`_build_metadata_schemas`): Tier-1 on `GET /metadataschema` for the request's identity, Tier-2 on a provisional schema object (no name, no entity type) in the database and in `GLOBAL`, then the per-schema GET the list endpoint filters by. A database left out for any reason gets one generic warning whose text does not depend on whether a schema exists. The schema records come from `metadataSchemaValidation.load_enabled_schemas` (uncached, so a per-caller filtered aggregate is never cached) and `aggregate_schema_field_catalog`, which reports a conflict only for files that two differing schemas both reach. The execute role's reads sit in their own `MetadataSchemaReadPolicy`.
-   Every cut or omission is an execute warning; neither section ever fails a launch.

#### **Keyword search: sorts, index writes and query text** (`handlers/osSemanticSearch/`)

-   **Search sorts are total.** Every keyword search sort, each larger fill window included, ends
    with `SORT_TIEBREAKER_FIELDS` (database ID, asset ID and archive state, plus the file path on the
    file index), appended by `with_unique_tiebreaker`, so records equal on every key the caller gives
    keep one order from page to page. The merge of a search over both indexes applies the file
    query's sort and orders a missing value last and a list by its smallest (ascending) or largest
    (descending) value, as OpenSearch does. A new sort path appends the keys too. Do not sort on
    `_id`: it needs field data for the id field, which a domain can turn off.
-   **Indexers re-read the source after a write.** `process_asset_index_request`
    (`osAssetIndexer.py`) re-reads the asset row with a strongly consistent read after a successful
    write and deletes the document when the row is gone; `reconcile_written_file_document`
    (`osFileIndexer.py`) re-reads the S3 state and the asset row, then deletes the document or writes
    it once more from the current state. A failed re-read reports the record for redrive.
    Conditional or versioned writes are not used, because OpenSearch Serverless and provisioned
    domains do not offer the same document versioning. A test that stubs the file write also patches
    `reconcile_written_file_document`.
-   **A document id never goes into a request path.** Indexer writes and deletes go through
    `index_document` / `delete_document` (`common/indexing/openSearchDocumentWrites.py`), which send
    the id in a `_bulk` body; never `client.index(id=…)` or `client.delete(id=…)` (#2602).
-   **A query keeps each word in its field.** Never put a raw value with spaces into
    `query_string` text. The general keyword query uses `FieldClassifier.keyword_search_clause`
    over the terms `common.searchTerms.parse_search_terms` reads (a word, or a phrase in one pair of
    double quotes; any term, anywhere inside a value, ignoring case, #1302 and #1309; more than
    `MAX_SEARCH_TERMS` (40; about 24 clauses a term on the file index against the engine's 1,024) distinct terms is a 400 from the request model; the finished query of each index, keyword text, metadata values, tags, field filters and the permission filter together, is counted by `common.searchTerms.count_query_clauses` against `MAX_QUERY_CLAUSES` (1,000) in `enforce_clause_budget`, a 400 naming the fields sent, #2362; NL search checks its OpenSearch-only constraints the same way before the vector search, `_check_constraints_budget`). Analyzed text fields
    take one escaped `query_string`; each `.keyword` subfield takes a case-insensitive `wildcard`
    clause per term (`common.searchTerms.keyword_contains_clause`; `KEYWORD_CASE_FORM` switches it to
    `regexp`). A metadata or attribute value is NEVER matched with a case-insensitive `wildcard` or
    `regexp` on `MD_._value` / `AB_._value`: that matches nothing on OpenSearch 3.x (provisioned 3.5
    and Serverless NEXTGEN; measured in #2310). The indexers write each document's lower-cased leaf
    values into the plain keyword arrays `txt_md_values` (both indexes) and `txt_ab_values` (file
    index) (`common/indexing/valueCopies.py`, set in `add_metadata_fields` / `add_attribute_fields` of
    `models/indexing.py`; mapping in `deployschema.ts` `getValueCopyProperties`, added to an existing
    index by put-mapping on every deploy), and `FieldClassifier.flat_value_contains_clauses` matches
    the lower-cased term there plus the old case-sensitive `_value` query_string beside it, so a
    partly re-indexed index loses no match until the `searchValueCopies` migration step has run. A field filter with wildcards on an analyzed text
    field uses `every_word_in_field_query`; a wildcard pattern on a keyword-typed field
    `whole_value_pattern`; a contains search of metadata values `every_word_anywhere_in_values_clause`
    (every word, ignoring case; an exact `=`, quoted or wildcard value stays case-sensitive). A value the caller
    wrapped in one pair of double quotes is that exact value: `FieldClassifier.quoted_exact_value`,
    `exact_phrase` and `split_metadata_query`; never escape the caller's quotes into the searched value.
-   **Without OpenSearch a natural-language hit's location is read from the metadata table
    (#1738).** `vectorSearchService._metadata_location_step` runs after `_authorize`, only when
    `OPENSEARCH_DISABLED` and `enrich`: one paged Query of the metadata table's
    `DatabaseIdAssetIdFilePathIndex` per hit of the answer page (at most `MAX_SIZE`, on
    `SEARCH_WORKERS` threads, within `LOCATION_STEP_SECONDS`), through
    `common/indexing/metadataRecords.py` (the indexers' record rules; the drift test
    `tests/common/test_metadataRecords_drift.py` pins its `normalize_metadata_value` to both
    indexers' copies) and `common/indexing/geoLocation.py`. Only the location keys reach the
    answer, and a failed read adds the `location:unavailable` warning. The Lambda has
    `dynamodb:Query` on that one index, only without OpenSearch (`buildVectorSearchFunction`).
-   **Flat-object value fields depend on the query, not the engine.** For an exact or prefix term
    name only the root (`MD_`, `AB_`) or a key (`MD_.<key>`). Neither engine rewrites any other
    wildcard pattern, so it names `<root>._value` (a value) or `<root>._valueAndPath` (one key's
    value): use `FieldClassifier.flat_object_value_fields` and `flat_object_key_pattern_query`,
    and do not branch on `OPENSEARCH_TYPE` (confirmed on OpenSearch Serverless and provisioned
    OpenSearch 3.5). Never hardcode `MD_._value`.
-   **Natural-language window signals never depend on records the caller cannot open**
    (`handlers/osVectorSearch/vectorSearchService.py`). `_databases_read_in_full` decides which
    searched databases the caller may open in full (every asset GET policy line constrains
    `databaseId` alone and the user's enforcer allows an asset object of the database, asked
    directly so no denial audit entry is written). Every other target is searched with `MAX_TOP_K`
    whatever `size` and always reported as possibly incomplete (`nlp.truncated`, `gte`,
    `truncated:window`); only targets open in full are checked for a filled window.

#### **System User (`SYSTEM_USER`)**

`SYSTEM_USER` is the **only** valid user ID for system-process actions — never use `SYSTEM`, `system`, or any other variant. It is seeded into the user and user-roles tables during CDK deployment and assigned to the `admin` role, so actions attributed to it pass Casbin authorization. Use it consistently for:

-   **Lambda cross-calls**: `{'lambdaCrossCall': {'userName': 'SYSTEM_USER'}}` — and it is the default in `request_to_claims()` when a cross-call omits `userName`
-   **Username fallbacks**: `claims_and_roles.get("tokens", ["SYSTEM_USER"])[0]` when no user context exists
-   **Provenance / audit values**: `createdBy`, `modifiedBy`, `changeUserId` fallbacks (`user_id or "SYSTEM_USER"`)
-   **Identity comparisons**: e.g. `skip_schema_validation = (username == "SYSTEM_USER")` in `metadataService.py`, and the pipeline-execution bypass in `processWorkflowExecutionOutput.py`

Because handlers compare against this exact string, a mismatched variant silently fails the comparison (or attributes records to a user ID that has no admin role). IAM permissions on direct Lambda invocation are the security boundary for who can inject a `lambdaCrossCall` event.

**Reserved identity.** The id is the constant `SYSTEM_USER_ID` in `common/constants.py` (mirrored by `SYSTEM_USER_ID` in `infra/common/systemIdentity.ts`, checked by `infra/test/platform/systemIdentity.test.ts`); import it, never repeat the literal (`tests/handlers/auth/test_systemIdentity_reserved.py` fails on a code string literal). Only an internal `lambdaCrossCall` may act as it. `authorizerCore.authenticate_request` refuses a token or API key whose user id is the identity, or reads as it (`common.validators.is_reserved_system_identity`: NFKC, whitespace and format characters removed, Cyrillic/Greek lookalikes folded, case ignored), with the answer a token that names no user gets (`401`, reason `Token names no user`, audited by `log_authorization_gateway`); `request_to_claims` marks an API request that carries it like a failed claims check (`CLAIMS_CHECK_FAILED`, every check denies). Creating a Cognito user, an API key or a user-role assignment under it is a `400` through the `IDENTITY_USERID` validator; `USERID` is unchanged because `changeUserId` and `executingUserName` legitimately carry the identity. The seeded user-role row needs no migration.

#### **Constraint Fields (`PERMISSION_CONSTRAINT_FIELDS`)**

Mirrors `backend/CLAUDE.md` "Constraint Fields (`PERMISSION_CONSTRAINT_FIELDS`)". The core list is `CORE_PERMISSION_CONSTRAINT_FIELDS` in `common/constants.py`, merged with the add-on and custom constants lanes into `PERMISSION_CONSTRAINT_FIELDS`.

Fields that can be referenced in ABAC policy rules: `databaseId`, `assetName`, `assetType`, `tags`, `tagName`, `tagTypeName`, `roleName`, `userId`, `pipelineId`, `pipelineExecutionType`, `workflowId`, `category`, `name`, `metadataSchemaName`, `metadataSchemaEntityType`, `complianceSchemaName`, `complianceState`, `cascadeId`, `auditLogGroup`, `bucketId`, `bucketName`, `bucketRegion`, `source`, `object__type`, `route__path`, plus any field the add-on or fork constants lane registers.

-   **Compliance objects.** The compliance handlers annotate `complianceSchema` objects with `complianceSchemaName`, `complianceEvaluation` objects with `databaseId` + `complianceState`, `complianceCascade` objects with `cascadeId`, and `complianceBinding` objects with `databaseId`.
-   **`complianceState` is real on a few routes only.** It carries the asset's state only on the quarantine list, release and exception routes and on the single-asset state GET. Every other evaluation route passes `""`, and the docs say so, so a constraint on `complianceState` decides only those routes.
-   **Binding checks.** A schema bind or unbind checks `complianceBinding` `PUT`/`DELETE` on the database (an asset binding uses the asset's database), the schema, and a `GET` of the target `database`/`asset` row. It never checks a write on the target, because the bind itself writes compliance records only. With automatic evaluation on, a database bind queues an evaluation of each asset it reaches and an asset binding change one of that asset, and those evaluations run the schema's pipeline rules as the system user.

#### **Quarantine-Blocks-Download Guard Callers (`common/compliance/quarantineGuard.py`)**

Mirrors the `compliance/quarantineGuard.py` entry in `backend/CLAUDE.md`'s file structure.

-   **Callers.** `check_quarantine_block` is shared by the five asset download Lambdas (`downloadAsset`, `streamAsset`, `assetExportService`, `streamAuxiliaryPreviewAsset` and `zipDownloadService`), by `assetFiles` for a copy to another asset or database, and by `executeWorkflow` for the input files of a run a caller starts or re-runs. A copy or move within the asset is not checked. A `SYSTEM_USER` cross-call to `executeWorkflow` (a file-upload trigger, a compliance pipeline rule, a system pipeline) is not checked either, so a pipeline rule still runs on a quarantined asset and can re-evaluate it.
-   **Switch and grants.** The guard is a no-op unless `COMPLIANCE_QUARANTINE_BLOCKS_DOWNLOAD=true`, which the CDK sets from `app.compliance.quarantineBlocksDownload` only on these Lambdas. The asset-state table is resolved only when the switch is on, and each caller's role gets a read-only grant on `complianceAssetStateStorageTable` only then (`assetFunctions.ts`; the `zipDownloadService`, `assetFiles` and `executeWorkflow` roles get `dynamodb:GetItem` alone, the last in `workflowFunctions.ts`). `infra/test/security/quarantineBlocksDownloadGrants.test.ts` holds the wiring with the switch on and off.
-   **Order.** It runs after Tier-1 and Tier-2 authorization (for a copy, of both assets; for a run, of every input asset), so a caller who is refused never learns whether an asset is quarantined.
-   **Refusal.** `QuarantineBlockedResponse` answers `400` with exactly its message and no "VAMS General Error: " prefix (D169): `QUARANTINE_BLOCK_MESSAGE` on the download routes, `QUARANTINE_COPY_BLOCK_MESSAGE` for a copy, `QUARANTINE_WORKFLOW_INPUT_BLOCK_MESSAGE` for a run. Each handler catches it ahead of `VAMSGeneralErrorResponse` and answers with `quarantine_refusal()`: one INFO line (database, asset, route), no traceback (D174).
-   **Preview images.** The single-object routes pass the resolved key, and `is_preview_object()` still serves the asset preview image and a file's current `{file}.previewFile.{ext}` (#1495); a copy or move to a name carrying the preview marker is refused (`assetFiles.refuse_preview_name_destination`).
-   Tests: `tests/handlers/assets/test_assetFiles_copy_quarantine_guard.py`, `tests/handlers/workflows/test_execute_quarantine_block.py`.

#### **Authorization Decisions and Permission-Check Endpoints**

Every allow-or-deny decision is made in the API, by the authorizer and `CasbinEnforcer`. The web app may only show or hide a control based on a decision the API returned, such as the route listing from `GET /auth/routes/api/allowed`. The API still enforces each call. Never derive a permission in the client: no capability flag computed from roles, no constraint matching in the browser, and no trust in a role, database or attribute the client sends.

An endpoint that answers "may this user do X" (a permission check, as opposed to the operation itself) follows these practices, from the [OWASP Authorization Cheat Sheet](https://cheatsheetseries.owasp.org/cheatsheets/Authorization_Cheat_Sheet.html) plus the VAMS rules:

-   **Deny by default.** An unknown object type, an unknown route or a failed lookup returns "not allowed", never an error that hints why.
-   **No existence leaks.** "Doesn't exist" and "not allowed" give the same answer, so the endpoint can't be used to enumerate assets or databases.
-   **Generic reasons only.** The UI may get a reason code for its tooltip ("not permitted"). The response never includes policy details or the constraint that matched.
-   **The result is advisory.** The real call is still enforced on the server, so a stale answer can't grant anything. Cache the answer only briefly in the page, never across users.
-   **Bounded cost.** Use a single-item read per object (no scan or query fan-out; the paging rules, `backend/CLAUDE.md` Rules 14-15), validate the ids with the existing validators, and rely on API Gateway throttling.
-   **Audit.** Record denials through the existing batched probe audit (`DenialAuditBatch` in `common/denialAuditBatch.py`, with its probe marker). This also holds for advisory decisions an answer carries beside its data, such as the `permissions` of a bucket answer (`common/bucketRegistrations.advisory_permission_batch`) and the audit search's hidden log groups: the caller did not attempt them, so they are never ordinary denials. An answer with per-row advisory decisions asks Tier 1 once per answer for each route they stand for (refused: false on every row, no Tier 2 decision) and writes at most one probe-marked summary record (`AdvisoryDecisions`: action `advisorySummary`, obj `{object__type: bucketAnswer, routesRefused, refused: {"<type> <ACTION>": {count, ids <= 10}}}`). A caller imports the batch from `common/denialAuditBatch.py` and names its own endpoint constant; `tests/conftest.py` loads the real module, and a test that needs a double patches the importing module.
-   **Reachability.** Put the endpoint under `/auth/routes/...` (for example `POST /auth/routes/api/evaluate`), behind the custom authorizer. Every shipped template, `database-readonly` included, already grants `POST` on `/auth/routes`, so no template changes are needed.

The check identifies the user from the token, loads the object itself from the identifiers it is given, and evaluates the same Tier 1 and Tier 2 checks as the endpoint it answers for.

**The scoped route listing.** `GET /auth/routes/api/allowed?databaseId=<id>[&assetId=<id>]` (`handlers/auth/routes.py`, `_ScopedRouteDecider`) decides each route with a `{databaseId}` segment for those ids and reads no record: Tier 1 on the path with `{databaseId}` / `{assetId}` filled in (the asset id as the web sends it on that route: `encodeURIComponent` form on the routes in `_URI_COMPONENT_ASSET_ROUTES`, browser path encoding elsewhere), then each Tier 2 check the route's handler runs on that database or asset, built from the ids alone, as declared in `common/auth/scopedListingChecks.py` (`SCOPED_TIER_TWO_CHECKS`: object type, the handler's action, archived record form, GLOBAL-only and asset-rule conditions). A check is decided only when every policy line that can decide it reads no field but `databaseId` (and a field the handler fixes); otherwise, and for a check on an object a stored record names (`RECORD_UNKNOWN`), the route keeps its unscoped answer unless the scoped Tier 1 path check refuses it. A check on another object the request body names is not part of the answer. **An add-on route's entry goes in the add-on's own lane, `common/addonScopedListingChecks.py` (`ADDON_SCOPED_TIER_TWO_CHECKS`), which the core table merges and which names no add-on in the core file.** The lane takes `(object type, action)` pairs only, each on the live record and always applied: it cannot express an archived-record form, a GLOBAL-only or asset-rule condition, a fixed field or `RECORD_UNKNOWN`. A route that needs one of those goes in the core table or extends the lane first. A route whose path names no database but whose request body does is decided for the scope's database only when `SCOPED_BODY_DATABASE_CHECKS` lists it (`POST /assets`: the create's asset `PUT` check): Tier 1 on the route as it is, then the entry's checks on an object built from the scope's database, and never for a database id the handler's request model refuses (`GLOBAL`, an id shorter than `min_database_id_length`); every other such route keeps its unscoped answer. **Adding or changing a route with a `{databaseId}` segment means adding or changing its entry**, and so does changing the checks or the database rules of a handler the body-database table lists; `tests/handlers/auth/test_routes_allowed_scope.py` fails on a route without one, and pins "a scope never lists a method the API refuses" for every shipped template; the `test_scoped_listing_checks_*.py` modules drive every entry's route through its handler and require the handler's whole sequence of Tier 2 checks to be the entry's, in order, with each check's object type, action, database id form and fixed field, and nothing missing at the end; a case names the checks it may skip (on a body-named object, or per item of the answer; refusing a per-item check, or a Tier 1 decision on another route, must still answer a 2xx), and adds an archived-record or GLOBAL pass where its entry needs one. With every check allowed the request must answer 200 with no real AWS call, or the stop `ALLOW_ALL_STOPS` declares for the case with its cause (a refused real call, the exception behind a 500, or the answer's message; the stand-in tables accept writes in that pass), and with every check refused it must answer 403 or the route's status in `REFUSAL_STATUS`. A route whose entry is empty must answer a 2xx with every check refused (one case per entry of the core and body-database tables (an add-on route is driven by its add-on's own test module) in `tests/handlers/auth/scopedChecksHarness.py`; a route added to a table without a case fails `test_routes_allowed_scope.py`). `{workflowDatabaseId}` and `{pipelineDatabaseId}` stay `vams:any`.

**A stored reference that the system later acts on is authorized when it is saved.** A compliance pipeline rule names a workflow that every evaluation launches as the system user, so `complianceSchemaService.pipeline_rules_refused` decides each new or changed `pipelineRef` on schema create and update the way the execute route decides a run (`may_run_workflow`: Tier 1 `POST` on `/workflows/{databaseId}/{workflowId}/execute` through `enforcer.enforce` on an `api` object, Tier 2 `GET` on the workflow, its pipelines and the rule's own pipeline, each row read with one `GetItem`). It is deny by default: a missing workflow or pipeline answers the same `403` (`Not authorized to run the workflow of pipeline rule rules[<n>]`, `rulePosition`: the rule's position in the body's `rules`, never its caller-chosen name) as a refused one and is logged through `log_authorization`. Unchanged rules are not re-checked and `SYSTEM_USER` is not checked. Follow the same shape for any new field that makes the system act later on an object the saver names.

#### **Single-asset routes: Tier 2 before existence**

The asset history route (`assetHistory.py`) and the asset execution list and detail routes (`executionService.get_executions`) decide Tier 2 on `asset_authorization_object(..., include_archived=True)` before they answer 404, so a refused caller gets the same 403 for a missing asset as for an existing one. Only a caller who may read the archived record (for example an admin or a database-admin role) gets 404 for a missing id; a database-scoped caller gets 403 for a missing id in its own database.

`models/common.py` defines two `VAMSGeneralErrorResponse` subclasses for single-asset routes that decide Tier 2 before existence (the assetFiles, assetVersions and assetExportService `get_asset_with_permissions` helpers): `VAMSAuthorizationDeniedResponse` (refused) and `VAMSAssetNotFoundResponse` (authorized, asset missing). A read route answers them with `authorization_error()` (403) and `general_error(status_code=404, body={'message': 'Asset not found'})`, as the asset GET does, by catching them ahead of `VAMSGeneralErrorResponse`. Every assetFiles and assetVersions route answers `VAMSAuthorizationDeniedResponse` with 403; the write routes catch only it and keep their 400 for a missing asset. A route that does not catch them keeps its 400 with the same message. The assetFiles and assetVersions helpers take `include_archived` (set only by read routes called with `showArchived`): the record comes from `common.dynamodb.get_asset_record` and the Tier 2 object from `asset_authorization_object`, whose stand-in for a missing id carries the archived `<databaseId>#deleted` id, so a caller refused that database's archived records gets the same 403 for an archived asset as for a missing one. Write routes never pass it.

Every metadata route (`metadataService`) decides Tier 2 before it reports whether the asset or database exists. `authorize_asset` (one asset) and `authorize_assets` (both ends of an asset link) read each record with `find_asset`, decide the route's action, or the REPLACE_ALL list `PUT`, `POST` and `DELETE`, on `asset_authorization_object` (the stand-in for a missing id), and only when every asset is allowed raise 400 `Asset not found`. `authorize_database` does the same for the database routes, on `common.dynamodb.database_authorization_object` (the record, or a `{databaseId, object__type: 'database'}` stand-in for a missing id), before 400 `Database not found`. A refused caller gets the route's 403 whether or not the record exists. The asset link itself is read first (`validate_asset_link_exists`, 400 `Asset link not found`), because it names no asset until it is read. The file metadata writes (`create_file_metadata`, `update_file_metadata` and `delete_file_metadata`) authorize the asset this way before they check the file: they then key the path (`file_record_path`) and check the file in S3 (`validate_file_exists`, create and update only).

The database update and delete (`databaseService.update_database`, `delete_database`) decide Tier 2 `PUT` / `DELETE` on `database_authorization_object` before they report a missing database (update: 400 `Database not found`; delete: 404 `Record not found`), and the delete runs its content checks only after both. The single asset link GET and the asset link update (`assetLinksService.get_single_asset_link`, `update_asset_link`) decide `GET` / `PUT` on both ends through `authorize_link_ends` (`asset_authorization_object` per end, the link's stored ids standing in for a missing asset) before they answer 400 `One or both linked assets no longer exist`; a link id that names no link still answers `Asset link not found` first. The per-asset link list (`get_asset_links_for_asset`) decides `GET` on the queried asset's `asset_authorization_object` (with `showArchived`, the archived stand-in) before it answers 400 `Asset not found in database`; links whose other end the caller may not view or that no longer exists are left out and counted in `unauthorizedCounts`, as before. Creating a link (`createAssetLink.create_asset_link`) decides `POST` on both ends through `check_asset_permissions` (the record, or `asset_authorization_object` from the requested ids) before `validate_assets_exist` answers 400 `One or both assets do not exist`.

### **Rule 5: Storage Resources MUST Be Added to storageBuilder-nestedStack.ts**

```typescript
// ✅ CORRECT - Add new storage resources
export interface storageResources {
    // ... existing resources
    dynamo: {
        // ... existing tables
        [newDomain]StorageTable: dynamodb.Table;
    };
    s3: {
        // ... existing buckets
        [newDomain]Bucket?: s3.Bucket;
    };
}

// In storageResourcesBuilder function:
const [newDomain]StorageTable = new dynamodb.Table(scope, "[NewDomain]StorageTable", {
    ...dynamodbDefaultProps,
    partitionKey: {
        name: "primaryKey",
        type: dynamodb.AttributeType.STRING,
    },
    sortKey: {
        name: "sortKey",
        type: dynamodb.AttributeType.STRING,
    },
});

// Add GSI if needed
[newDomain]StorageTable.addGlobalSecondaryIndex({
    indexName: "RequiredGSI",
    partitionKey: {
        name: "gsiPartitionKey",
        type: dynamodb.AttributeType.STRING,
    },
});

// Return in storageResources
return {
    // ... existing resources
    dynamo: {
        // ... existing tables
        [newDomain]StorageTable: [newDomain]StorageTable,
    },
};
```

### **Rule 6: API Routes MUST Be Registered in an apiBuilder Nested Stack**

Prefer `apiBuilder2-nestedStack.ts` for new endpoints. Place a function in `apiBuilder` only when it must share a directly-referenced function instance defined there. `attachFunctionToApi` records a descriptor in the cross-stack `RouteRegistry` (passed as `registry`) and creates no API resource itself; the API implementation, built last, renders the whole registry into one OpenAPI document. Registering the same method + path twice throws at synth. This rule governs core endpoints. `apiBuilder-nestedStack.ts` and `apiBuilder2-nestedStack.ts` hold most routes (`apiBuilder3-nestedStack.ts` holds the audit log search routes and, with `app.assetBuckets.runtimeRegistration.enabled`, the run-time bucket registration routes), but a feature stack registers the routes of the Lambdas it builds into the same registry: `searchBuilder-nestedStack.ts` registers `/search` and `/search/simple`, plus `POST /search/nlp` only when `app.vectorSearch.enabled` is on, and add-on stacks such as `physnaSyncBuilder-nestedStack.ts` register theirs only when the add-on is enabled. A fork registers its routes from `infra/lib/nestedStacks/custom/customResources.ts`, built inside the `CustomBuilder` nested stack, which the REST API stack depends on. `rest-api-gateway-construct.ts` registers the anonymous `/api/amplify-config` and `/api/version` with `registry.register(` directly. `infra/test/api/apiRouteBackendCdkParity.test.ts` checks the synthesized routes against `apiRoutes.py` and the route lists it splices in (`addonApiRoutes.py`, `custom/customApiRoutes.py`).

**Do not consolidate the API stacks.** They stay split so each carries its own budget against the two per-template CloudFormation ceilings — 500 resources and a 1,000,000-byte template body, neither adjustable. In the worst-case commercial cell (customer managed key, every Lambda in the VPC, Deadline Cloud, Download as Zip) `apiBuilder` emits 151 resources in a ~0.47 MB template and `apiBuilder2` emits 250 in ~0.81 MB, so body size fills well ahead of resource count and is what the split buys headroom against. `apiBuilder3` holds the audit log search and its five `/audit` routes (3 resources, ~0.02 MB, with run-time bucket registration off) and, with it on, the bucket registration Lambda and its routes (that cell is held by `infra/test/api/apiStackCeilings.test.ts` and the size guard too), and `infra/test/api/nestedTemplateSizeGuard.test.ts` fails when a shipped or standard worst-case template (commercial, GovCloud, EU Sovereign) exceeds 940,000 bytes (960,000 with a long base stack name, and in the NVIDIA GPU cell (every Cosmos and Cosmos 3 model and NVIDIA FoundationFlow) at the longest deployable base name, #2229); put new functions in `apiBuilder3` when it does. Shared IAM suppressions go through `addIamNagSuppressions`, which writes them on the IAM resources alone; copied onto every resource, they put `apiBuilder2` over the body limit in that cell.

A third limit is not relieved by the split: **API Gateway resources per REST API** (300 by default, adjustable). Routes from all the API stacks land in one `RouteRegistry` and are materialized on one `SpecRestApi`, so the path tree — 188 nodes from 145 OpenAPI paths — is a whole-deployment figure. It counts nodes, not routes: `/database/{databaseId}/assets` is three nodes, and a sibling path sharing that prefix adds only its own leaf. `infra/test/api/apiStackCeilings.test.ts` asserts every figure here against the synthesized templates.

**Where new storage resources go:** new DynamoDB tables go in `StorageResourcesBuilder2` (`storageBuilder2-nestedStack.ts`, defaults from `dynamodbTableDefaultProps()`), merged into `storageResources.dynamo` by `core-stack.ts`; never move an existing resource (stateful, replaced on move; `storageStackSplit.test.ts` pins released logical ids). Storage2 depends on Storage, never the reverse.

A fourth ceiling governs the storage stack: **200 Outputs per template**, not adjustable. `StorageResourcesBuilder` emits 161 of them (commercial template), because every table a sibling nested stack references contributes a `tableName` Output for its SSM parameter, plus a `tableArn` where a cross-stack grant needs one. Exceeding 200 is rejected at ValidateTemplate, so roughly 39 more cross-stack-referenced storage resources would hit it. `apiStackCeilings.test.ts` fails above 170 Outputs and `storageStackSplit.test.ts` above 170 Parameters per template, which leaves room to design a split rather than meet the limit at the deploy that crosses it. The split exists (#3122): `StorageResourcesBuilder2` is the home of every new storage resource, and no resource of `StorageResourcesBuilder` moves (see "Where new storage resources go" in `infra/CLAUDE.md`).

```typescript
// ✅ CORRECT - Register API routes
const [domain]Service = build[Domain]Service(
    scope,
    lambdaCommonBaseLayer,
    storageResources,
    config,
    vpc,
    subnets
);

// Attach routes following existing patterns
attachFunctionToApi(this, [domain]Service, {
    routePath: "/[domain]",
    method: apigateway.HttpMethod.GET,
    registry: registry,
});

attachFunctionToApi(this, [domain]Service, {
    routePath: "/[domain]/{[domain]Id}",
    method: apigateway.HttpMethod.GET,
    registry: registry,
});

attachFunctionToApi(this, [domain]Service, {
    routePath: "/[domain]",
    method: apigateway.HttpMethod.POST,
    registry: registry,
});
```

### **Rule 7: Frontend Integration MUST Follow APIService.ts Patterns**

```javascript
// ✅ CORRECT - Add to web/src/services/APIService.ts
/**
 * [Operation description]
 * @param {Object} params - Parameters object
 * @param {string} params.requiredParam - Required parameter description
 * @param {boolean} params.optionalParam - Optional parameter description
 * @returns {Promise<boolean|{message}|any>}
 */
export const [operationName] = async (
    { requiredParam, optionalParam = false },
    api = API
) => {
    try {
        if (!requiredParam) {
            return [false, "Required parameter is missing"];
        }

        const response = await api.[method]("api", `[endpoint]`, {
            body: {
                requiredParam,
                optionalParam,
            },
        });

        if (response?.success === false) {
            return [false, response?.message ?? response];
        }
        return [true, response?.message ?? response];
    } catch (error) {
        console.log("Error in [operationName]:", error);
        return [false, error?.message || "Failed to [operation]"];
    }
};
```

### **Rule 8: CLI Integration MUST Follow api_client.py Patterns**

```python
# ✅ CORRECT - Add to tools/VamsCLI/vamscli/utils/api_client.py

# First add constants to constants.py
API_[DOMAIN] = "/[domain]"
API_[DOMAIN]_BY_ID = "/[domain]/{[domain]Id}"

# Then add exceptions to exceptions.py
class [Domain]NotFoundError(VamsCLIError):
    """Raised when [domain] is not found."""
    pass

class [Domain]AlreadyExistsError(VamsCLIError):
    """Raised when [domain] already exists."""
    pass

# Then add API methods to api_client.py
def [operation_name](self, [params]) -> Dict[str, Any]:
    """
    [Operation description] using the [endpoint] [method] endpoint.

    Args:
        [param]: [Description]

    Returns:
        API response data with [description]

    Raises:
        [Domain]NotFoundError: When [domain] is not found
        Invalid[Domain]DataError: When [domain] data is invalid
        APIError: When API call fails
    """
    try:
        endpoint = route_path(API_[DOMAIN], [param]=[param])
        response = self.[method](endpoint, data=[data], include_auth=True)
        return response.json()

    except requests.exceptions.HTTPError as e:
        if e.response.status_code == 400:
            error_data = e.response.json() if e.response.content else {}
            error_message = error_data.get('message', str(e))
            raise Invalid[Domain]DataError(f"Invalid [domain] data: {error_message}")

        elif e.response.status_code == 404:
            raise [Domain]NotFoundError(f"[Domain] not found")
        elif e.response.status_code == 401:
            # _make_request raises a 403 itself as RequestBlockedError, PermissionDeniedError,
            # TokenExpiredError or, for an unrouted path, APIError, so only a 401 reaches this
            # handler as an HTTPError
            raise AuthenticationError(f"Authentication failed: {e}")
        else:
            raise APIError(f"[Operation] failed: {e}")

    except GlobalInfrastructureError:
        raise

    except Exception as e:
        raise APIError(f"Failed to [operation]: {e}")
```

### **Rule 9: Documentation MUST Be Updated Across All Files**

When making API changes, update the appropriate documentation files:

#### **Documentation File Mapping:**

-   **API changes** → Update `VAMS_API.yaml` with new endpoints, schemas, responses
-   **Authorization changes** → Update Docusaurus permissions docs with new permission mappings
-   **Architecture changes** → Update Docusaurus developer docs with component information
-   **Major features** → Update main `README.md`

#### **Comment & Documentation Style (Match Surrounding Code):**

Comments and documentation must be commensurate with the surrounding material — match the level of detail, density, and tone of the file you are editing.

-   **Code comments**: Match the comment density and style already present in the file (the CDK stacks use brief single-line `//` notes and short `/** ... */` section headers). Describe **what** a piece of code is, not the history of why it was added.
-   **No changelog/process narration in code**: Never write comments that reference "upgrades", "new in vX", "added for", migrations, or the change request that prompted the edit. Changelog narration belongs in `CHANGELOG.md` and the docs revision history, not in source comments.

#### **VAMS_API.yaml Update Pattern:**

```yaml
# ✅ CORRECT - Add comprehensive API documentation
/[domain]/{[domain]Id}:
    get:
        summary: "Get a [domain]."
        responses:
            "200":
                description: OK
                content:
                    application/json:
                        schema:
                            $ref: "#/components/schemas/[domain]Response"
            "400":
                description: Invalid parameters.
                content:
                    application/json:
                        schema:
                            $ref: '#/components/schemas/error'
            "403":
                description: Not authorized to access [domain].
                content:
                    application/json:
                        schema:
                            $ref: '#/components/schemas/error'
            "404":
                description: [Domain] not found.
                content:
                    application/json:
                        schema:
                            $ref: '#/components/schemas/error'
            "500":
                description: Error processing request.
                content:
                    application/json:
                        schema:
                            $ref: '#/components/schemas/error'
        parameters:
            - name: "[domain]Id"
              in: "path"
              description: "Unique identifier for [domain]."
              required: true
              schema:
                  $ref: '#/components/schemas/id_regex'
        security:
            - DefaultCognitoAuthorizer: []

components:
    schemas:
        [domain]Request:
            type: object
            properties:
                requiredField:
                    $ref: '#/components/schemas/id_regex'
                optionalField:
                    $ref: '#/components/schemas/string256Param'
            required:
                - requiredField

        [domain]Response:
            type: object
            properties:
                id:
                    $ref: '#/components/schemas/id_regex'
                name:
                    type: string
                status:
                    type: string
                timestamp:
                    type: string
                    format: date-time
            required:
                - id
                - name
                - timestamp
```

#### **Permissions Documentation Update Pattern (`documentation/docusaurus-site/docs/concepts/permissions-model.md`):**

```markdown
# ✅ CORRECT - Add authorization mapping

-   `/[domain]` - GET/POST
    -   `[Domain]` ([domainId], [field1], [field2]) - GET (api: GET)
    -   `[Domain]` ([domainId], [field1], [field2]) - POST (api: POST)
-   `/[domain]/{[domain]Id}` - GET/PUT/DELETE
    -   `[Domain]` ([domainId], [field1], [field2]) - GET (api: GET)
    -   `[Domain]` ([domainId], [field1], [field2]) - PUT (api: PUT)
    -   `[Domain]` ([domainId], [field1], [field2]) - DELETE (api: DELETE)
```

#### **Docusaurus Documentation Updates:**

When making backend or CDK changes, update the corresponding Docusaurus documentation pages at `documentation/docusaurus-site/docs/`:

-   **New or changed API endpoint (incl. path renames)** → Update **both** the OpenAPI spec `VAMS_API.yaml` **and** the matching Docusaurus reference page under `api/` (e.g. `api/auth.md`) — two separate sources of truth that must stay in sync — plus the CLI command reference if applicable
-   **New config option** → Update `deployment/configuration-reference.md`
-   **New config option** → Also mirror it into the interactive **ConfigBuilder** component (`documentation/docusaurus-site/src/components/ConfigBuilder/`) so the config generator stays in sync — see the component `README.md` for which files to touch (`schema.ts`, `defaults.ts`, `validation.ts`, `derived.ts`), then confirm the `infra/test/config/configBuilderSync.test.ts` drift check passes. An add-on field in the add-on config lane (`infra/config/addon/`) goes in its ConfigBuilder module `ConfigBuilder/addon/<addon>.ts` instead (fields, presets, rules, VPC-requiring features and normalizations, joined by `ConfigBuilder/addon/index.ts`), which the drift check covers with the files it splices into. The drift check only verifies `schema.ts` fields and `defaults.ts` presets — it covers **neither** `validation.ts` nor `derived.ts`, so both are kept in sync by review, not by the test. New/changed `getConfig()` validation logic must be hand-ported into `validation.ts` (an add-on module's rule into its ConfigBuilder module): a missing rule leaves the ConfigBuilder approving a config that then fails `cdk synth`, which is worse than no validation because the operator was told it was valid. `getConfig()` auto-mutations — assignments that rewrite the operator's config — must be mirrored into `derived.ts` when added or changed, and **deleted** from it when removed from `getConfig()`; a leftover mutation makes the builder keep rewriting the downloaded `config.json` in a way the deployment does not. Any `getConfig()` normalization is mirrored in `derived.ts`, or in the add-on's ConfigBuilder module for an add-on field (`applyDerived()` runs each one through `applyAddonDerived()`); nothing else may be. The core part of `applyDerived()` performs one auto-mutation today: the absent-key default of `useSystemGenAiMetadata.bedrockModels.inference.temperature`, which `getConfig()` resolves to `null` for a model that refuses a temperature (`BEDROCK_MODELS_WITHOUT_TEMPERATURE`), written when such a model is chosen and the field still holds the preset's `0.2` or is cleared; an add-on's steering names any normalization its module mirrors. Where `getConfig()` rejects a feature combination instead of assigning, the mirror is an error rule in `validation.ts` — a feature added to a constraint list such as the VPC-requiring set goes into that file's `VPC_REQUIRING_FEATURES` table (or the add-on module's list that `ADDON_VPC_REQUIRING_FEATURES` joins in), not into `derived.ts`. Two exclusions: rules reading a value the browser cannot see are out of scope — notably the `app.iamRoleConfig` checks, which validate the contents of `infra/config/policy/iamRoleConfig.json`. When checking the port, compare the config FIELD PATHS each rule references; the two files word the same rule differently, so matching on message text under-reports drift.
-   **New pipeline** → Create page in `pipelines/`, update `pipelines/overview.md`, update `overview/features.md`, update `sidebars.ts`
-   **New DynamoDB table** → Update `architecture/aws-resources.md`, `architecture/data-model.md`
-   **Permission changes** → Update `concepts/permissions-model.md`, `user-guide/permissions.md`

#### **Cross-Steering File Updates:**

When making changes that affect development standards, architecture patterns, or quality requirements:

1. Update **all** affected CLAUDE.md files (root, web/, backend/, infra/, tools/VamsCLI/, documentation/)
2. Update the `.kiro/steering/` version of this file
3. If the change affects frontend patterns, also update `WEB_DEVELOPMENT_WORKFLOW.md` and `WEB_FRONTEND.md`
4. If the change affects documentation standards, also update `DOCUMENTATION_WORKFLOW.md`
5. Update any Claude Code skills in `.claude/commands/` that scaffold or reference the changed rule, pattern, checklist, or file path (see root `CLAUDE.md` Rule 12 for the skill-to-steering mapping) — a stale skill actively scaffolds outdated code

### **Rule 10: Tests MUST Follow Comprehensive Patterns**

```python
# ✅ CORRECT - Comprehensive test coverage
import pytest
import json
from unittest.mock import Mock, patch, MagicMock
from moto import mock_dynamodb, mock_s3
from handlers.[domain].[handler] import lambda_handler
from models.[domain] import [RequestModel], [ResponseModel]

@pytest.fixture
def mock_environment():
    """Mock environment variables"""
    with patch.dict('os.environ', {
        'VAMS_RESOURCE_PARAM_PREFIX': '/test/resourceNames',
        'REQUIRED_STORAGE_TABLE_NAME': 'test-table',  # Env var override for testing
        'REQUIRED_BUCKET_NAME': 'test-bucket',
    }):
        yield

@pytest.fixture
def mock_claims_and_roles():
    """Mock claims and roles for authorization"""
    return {
        "tokens": ["test-user@example.com"],
        "roles": ["test-role"],
        "username": "test-user@example.com"
    }

class Test[Domain]Handler:
    """Test [domain] handler functionality."""

    @mock_dynamodb
    @mock_s3
    def test_[operation]_success(self, mock_environment, mock_claims_and_roles):
        """Test successful [operation] execution."""
        # Setup mocks
        with patch('handlers.[domain].[handler].request_to_claims') as mock_claims:
            mock_claims.return_value = mock_claims_and_roles

            with patch('handlers.[domain].[handler].CasbinEnforcer') as mock_enforcer:
                mock_enforcer_instance = Mock()
                mock_enforcer_instance.enforceAPI.return_value = True
                mock_enforcer_instance.enforce.return_value = True
                mock_enforcer.return_value = mock_enforcer_instance

                # Create test event
                event = {
                    'requestContext': {
                        'http': {
                            'path': '/[domain]/test-id',
                            'method': 'GET'
                        }
                    },
                    'pathParameters': {
                        '[domain]Id': 'test-id'
                    }
                }

                # Execute handler
                response = lambda_handler(event, {})

                # Verify response
                assert response['statusCode'] == 200
                body = json.loads(response['body'])
                assert 'message' in body or '[expectedField]' in body

    def test_[operation]_validation_error(self, mock_environment, mock_claims_and_roles, event=event):
        """Test [operation] with validation error."""
        with patch('handlers.[domain].[handler].request_to_claims') as mock_claims:
            mock_claims.return_value = mock_claims_and_roles

            # Create invalid event
            event = {
                'requestContext': {
                    'http': {
                        'path': '/[domain]/invalid-id',
                        'method': 'GET'
                    }
                },
                'pathParameters': {
                    '[domain]Id': 'invalid'  # Too short for ID validation
                }
            }

            response = lambda_handler(event, {})

            assert response['statusCode'] == 400
            body = json.loads(response['body'])
            assert 'message' in body

    def test_[operation]_authorization_error(self, mock_environment, mock_claims_and_roles):
        """Test [operation] with authorization error."""
        with patch('handlers.[domain].[handler].request_to_claims') as mock_claims:
            mock_claims.return_value = mock_claims_and_roles

            with patch('handlers.[domain].[handler].CasbinEnforcer') as mock_enforcer:
                mock_enforcer_instance = Mock()
                mock_enforcer_instance.enforceAPI.return_value = False
                mock_enforcer.return_value = mock_enforcer_instance

                event = {
                    'requestContext': {
                        'http': {
                            'path': '/[domain]/test-id',
                            'method': 'GET'
                        }
                    },
                    'pathParameters': {
                        '[domain]Id': 'test-id'
                    }
                }

                response = lambda_handler(event, {})

                assert response['statusCode'] == 403
```

`hypothesis` is a dev dependency for property tests, which are durable. A property that builds a Casbin enforcer per example sets `deadline=None`.

A `hypothesis` property test runs with `derandomize=True` and `deadline=None`, takes no pytest fixture inside `@given` (`HealthCheck.function_scoped_fixture`), and keeps its strategies and golden cases in a non-test module beside the tests.

**Vector-search test doubles** (mirrors `backend/tests/CLAUDE.md`, "Use the shared Stubber helper in `tests/vectorStub.py`"):

-   Vector-search code talks to two APIs that `moto` cannot serve: DynamoDB `SearchVectors` and Amazon Bedrock Runtime. `tests/vectorStub.py` wraps `botocore.stub.Stubber` for both — `stubbed_dynamodb(expected_calls)` and `stubbed_bedrock_runtime(expected_calls)` are context managers that yield a real botocore client with the scripted responses queued, so a test exercises request serialization against the live service model rather than a `MagicMock` that accepts anything. Write one Stubber contract test per vector operation the code performs; the helper's own checks are mutation-verified in `tests/test_vectorStub.py`.
-   **Never `create_table(VectorIndexes=…)` under moto.** moto's DynamoDB does not implement vector indexes; the call either raises on the unknown parameter or silently creates a table without the index. Use moto for plain DynamoDB, S3, SQS, SNS, SSM, and Step Functions plumbing and the Stubber helper for the vector and Bedrock calls.
-   **Bedrock is fakes only.** No test invokes a model; `stubbed_bedrock_runtime` and the house `_boto_client` fake are the only two doubles, and a handler's Bedrock error path is exercised by scripting the `ClientError` code (`AccessDeniedException`, `ThrottlingException`, `ValidationException`) into the stub.
-   The service-model floor that makes `SearchVectors` stubbable is pinned by `tests/common/test_vector_api_floor.py`, which fails loudly (never skips) when the installed botocore lacks the operation, so a dependency downgrade shows up as one clear failure rather than as a hundred `ParamValidationError`s.

**Bucket registration tests share one world and their contract fixtures.** `tests/handlers/buckets/_world.py` builds the bucket routes over moto tables from the CDK storage stack's definitions; its `RuleEnforcer` decides by per-test rules and answers a Tier 1 `api` probe with `api` unless a rule names it, `call(event, allow_5xx=False)` fails a test on an unrequested 5xx, and `probe_record` / `probe_summary` read the probe-marked records. `tests/fixtures/bucketHistoryLines.json` (history lines and steps, asserted against `transition_steps`) and `tests/fixtures/bucketAccessPolicySteps.json` (the access policy steps and the commands the web page marks) are shared with the web and CLI suites; `tests/handlers/buckets/test_cli_refusal_fragments.py` ties the CLI's `BUCKET_*_FRAGMENT` constants and `tools/VamsCLI/tests/bucket_refusals.py` to the backend messages; `tests/models/test_openapi_bucket_registration_contract.py` ties `VAMS_API.yaml`'s bucket enums and fields to the code.

### **Rule 11: uv-Managed Requirements Files Are Generated — Never Edit Directly**

Wherever a `pyproject.toml` sits next to a `requirements*.txt`, the requirements file is a **generated artifact** exported from the project's lock — never edit it by hand. The projects locked with [uv](https://docs.astral.sh/uv/) (`uv.lock`) are `backend/`, `backend/lambdaLayers/base/`, `backend/lambdaLayers/authorizer/`, `backendPipelines/multi/rapidPipelineEKS/lambdaLayer/`, `backendPipelines/conversion/3dBasic/lambdaContainer/`, `backendPipelines/ci/`, `backendPipelines/multi/rapidPipelineEKS/lambda/` and every CPU pipeline container (`backendPipelines/*/*/container/`, `lambdaImage/` of the 3D thumbnail, `containers/blender` and `containers/media` of the GenAI metadata pipeline), plus two GPU images' own requirements: the Cosmos Transfer NCCL wheel (`backendPipelines/genAi/nvidia/cosmos/transfer/container/`) and the Isaac Lab training image (`backendPipelines/simulation/isaacLabTraining/container/`). Six containers install the hashed export under the name `requirements.lock` (zip archive, video SOP BOM, CAD STEP agent, coordinate transform, Potree, Isaac Lab training), and Cosmos Transfer installs it as `requirements-nccl.lock`; the audit treats a top-level `requirements*.lock` beside a `uv.lock` like a `requirements*.txt`. The 3D Basic conversion image's export keeps the hashes (`pip install --require-hashes`) and its optional STEP input is the `step` dependency group, exported to `requirements-step.txt`; the developer guide's "Add or change a dependency" section (`documentation/docusaurus-site/docs/developer/setup.md`) has the commands. Do not start a new project on any other tool.

uv is a developer and CI tool only. Deploys never run it: layer bundling installs the committed `requirements.txt` with pip. Every `pyproject.toml` pins the uv version it was locked with (`required-version`), so run that version (`uvx --from uv==<version> uv ...`); another version stops with an error instead of rewriting the lock. Each pyproject also sets `exclude-newer = "7 days"`, so a re-lock only picks releases older than seven days (the seven Image to 3D locks under `backendPipelines/genAi/imageTo3d/container/locks/` set an absolute date instead, which `locks/tools/relock.md` step 5 there keeps); a security fix younger than that is taken with a per-package override in `pyproject.toml` (see the CI audit paragraph below).

To change a dependency version:

1. Edit the constraint in `pyproject.toml` only if the current constraint excludes the target version (exact pins like `"urllib3==2.8.0"` must be edited; ranges like `>=2.12.1,<3.0.0` that already admit the target need no edit).
2. Re-resolve the lock: `uv lock --upgrade-package <package>` (add one `--upgrade-package` per package; edit the constraint first when it pins another version).
3. Re-export the requirements file(s) from the project directory:

    ```bash
    # Lambda layers (single requirements.txt):
    uv export --frozen --no-hashes --no-emit-project --no-dev --no-annotate -o requirements.txt

    # backend/ (main and dev):
    uv export --frozen --no-hashes --no-emit-project --no-dev --no-annotate -o requirements.txt
    uv export --frozen --no-hashes --no-emit-project --group dev --no-annotate -o requirements-dev.txt
    ```

4. Commit `pyproject.toml`, `uv.lock` and the exported requirements file(s) together; `uv lock --check` must pass in the project directory, and `backend/tests/test_base_layer_dependency_parity.py` checks that each committed export matches its lock. The layer bundling build never resolves anything: `layerBundlingCommand()` (`infra/lib/helper/lambda.ts`) installs a pinned pip, fails with a message when the layer directory has no `requirements.txt`, and runs `pip install -r requirements.txt`, so a layer ships exactly what its committed export names. `infra/test/security/layerBundlingToolPins.test.ts` asserts pip is pinned and that no resolver runs in the command.

Requirements files without a side-by-side `pyproject.toml` (for example, `backendPipelines/3dRecon/splatToolbox/container/requirements.txt`, which is upstream's) are hand-maintained pip files and are edited directly. Each one is listed in `.github/python-lock-exemptions.json` until it gets a lock.

**CI audit of every lock.** The `python-dependency-audit` job (`.github/workflows/ci.yml`, script `.github/scripts/python_dependency_audit.py`) finds every tracked `uv.lock` with `git ls-files` and, per project, runs `uv lock --check`, regenerates each committed export from the command in its header and fails on a difference, and runs pip-audit on the exports. Any advisory not on `.github/python-audit-allowlist.json` fails the job; an allowlist entry needs `id`, `package`, `projects` (the project directories it applies to, each with a tracked `uv.lock`), a `reason` and a `reviewBy` date; it silences its advisory only in those projects, and the job fails an entry whose date has passed, and fails it for each of its projects where it matches no current finding. Before the audit, the job runs `.github/scripts/grype_ignore_check.py`: every `.grype.yaml` rule must cite an allowlist entry for its package and project, so remove a rule in the same change as its entry. Every top-level `requirements*.txt` beside a `uv.lock` must be a uv export (the job fails a file without the header). Fix an advisory by moving the package; a security fix does not wait for the seven-day rule. When the fixed release is younger than seven days, add `exclude-newer-package = { <package> = "<upload time>" }` under `[tool.uv]` in the project's `pyproject.toml`, with a comment naming the advisory and the date to remove it (also list any package the fix needs newer, such as `botocore` for `boto3`), run `uv lock --upgrade-package <package>`, re-export, and confirm `uv lock --check` passes. Never pass `--exclude-newer-package` to `uv lock` on the command line: it is recorded in `uv.lock` only and the next `uv lock --check` fails. Allowlist (with `projects`, `reason` and `reviewBy`) only when no fixed release exists, the fix breaks the pinned runtime, or a vendor base image ships the package and the image's lock keeps the base image's version. Allowlist package names compare PEP 503-normalised. The audit removes each pin's environment marker (`; python_full_version < '3.13'`, `; sys_platform == 'win32'`) from the copy it reads, because pip-audit drops a line whose marker is false for the job's Python without a finding or a warning, and it fails, naming the file, line and package, when a pin of an export is missing from pip-audit's report. The audit does not cover exempt files, Dockerfile-inline `pip install`s, upstream requirements inside GPU images, or base-image packages no lock lists (setup guide, "The CI dependency audit"). Run it locally from the repository root with the pinned uv on `PATH`: `PIP_AUDIT_VERSION=<version in ci.yml> python3 .github/scripts/python_dependency_audit.py`.

**A new layer, Lambda, pipeline container or package gets a uv project.** Add `pyproject.toml` (`requires-python` at the runtime's Python, `[tool.uv]` with `package = false` for a dependency set, the repository's `required-version`, `exclude-newer = "7 days"`, and `environments = ["sys_platform == 'linux'"]` on the deploy path), run `uv lock`, export `requirements.txt` (`requirements.lock` where the Dockerfile installs that name), and commit all three; the audit picks the project up with no workflow edit. `infra/test/ci/pythonDependencyLocks.test.ts` fails any Python dependency file the audit does not cover (a dependency-declaring `pyproject.toml` or top-level `requirements*.txt` or `requirements*.lock` with no `uv.lock` beside it, and anywhere a `Pipfile`, a `setup.py`/`setup.cfg` with `install_requires`, `*.in`, a pip-compile `requirements*.lock` with no `uv.lock` beside it, `constraints*.txt` or a `requirements/` folder) unless `.github/python-lock-exemptions.json` lists it with a `reason` and `plannedIn`, and a `requirements*.txt` or `requirements*.lock` beside a `uv.lock` without the uv export header; it also fails an exemption whose file is gone or already locked, a locked project whose `required-version` differs from the uv version CI installs, and a locked project whose `exclude-newer` is missing or shorter than seven days (an absolute date passes only in the Image to 3D lock folders, with the scan suppression on the line above it).

`backend/` and `backend/lambdaLayers/base/` lock every package they share at the same version: handler Lambdas load their third-party packages from the base layer, while the backend suite installs `backend/requirements-dev.txt`. Change a shared package in both trees in the same change. To match a transitive package to a version other than its newest release, add a temporary exact `constraint-dependencies` entry under `[tool.uv]` in `pyproject.toml`, run `uv lock`, remove the entry, and run `uv lock` again — uv keeps the locked version. `backend/tests/test_base_layer_dependency_parity.py` fails on any difference. The authorizer layer (`backend/lambdaLayers/authorizer/`) is a separate dependency set and is not compared; it loads in the API Gateway authorizer, so a version change there is its own change.

The RapidPipeline EKS Kubernetes layer (`backendPipelines/multi/rapidPipelineEKS/lambdaLayer/`) is attached to the pipeline Lambda together with the base layer, and both extract into `/opt/python`, so a package both layers carry at different versions ends up mixed from two releases. That layer therefore declares no AWS SDK package (`boto3`, `botocore` and `s3transfer` come from the base layer) and locks every other package it shares with the base layer at the base layer's version; re-lock it in the same change that moves a shared package in the base layer. `infra/test/pipelines/eksKubernetesLayerPackages.test.ts` fails on either, and on a function that attaches the Kubernetes layer without the base layer.

### **Rule 12: Asynchronous Work Runs on the Workflow Engine or a Job Kind**

New asynchronous or long-running processing runs through the core workflow engine, or registers a kind with the core Jobs framework (`backend/backend/common/jobs`; lanes `common/jobKinds.py`, `common/addonJobKinds.py` and `custom/customJobKinds.py`, with their deploy side in `infra/common/jobKinds.ts`, `addonJobKinds.ts` and `customJobKinds.ts`; routes `/jobs`). A feature does not add its own job table, status vocabulary, cancel route or polling route. A feature tracks its run by storing the run or backend id on its job and reading it at read time (`reconcile`); it does not register a callback in core. A feature-specific job API needs a maintainer exception recorded on the issue. A job kind's params model is Pydantic v1, it passes its authorization hooks explicitly (`NO_EXTRA_CHECKS` says on purpose that it adds none), its Tier 2 checks map onto existing permission objects, and the framework checks GET on the asset of a scoped job itself. Core job code names no add-on and no pipeline (`backend/tests/common/jobs/test_core_names_nothing.py`). See `documentation/docusaurus-site/docs/api/jobs.md`.

Layout: `common/jobs/states.py` (the six states and the legal moves; `EXPIRED` is reserved, nothing sets it yet), `kinds.py` (the `JobKind` contract, `JobContext`, `JobLaunchRejected`, the `NO_EXTRA_CHECKS` and `PARAMS_NOT_SENSITIVE` markers), `createRoutes.py` (a lane may give a kind its own create route, `JobCreateRoute`: an `ApiRoute`, the kind id and a params builder from the path and the body; the jobs service serves it exactly like `POST /jobs` (Tier 1 on its own path, `create_job`, `jobCreate`); the deploy side is `JobKindDeployment.createRoutes` in `infra/common/jobKinds.ts`; today the Asset Data Catalog query kind's two query routes, so its literals stay under the add-on's WAF-exempt path), `registry.py` (core, add-on and custom lanes merged, fail closed; an add-on kind only while its switch is listed in `ADDON_FEATURES_ENABLED`, and an absent variable means none), `store.py` (the record, `JobsStorageTable` access, conditional writes on the exact state and a `version`, monotonic ids, the sparse open index) , `service.py` (create, read, list, shared view, cancel and reconcile, free of Lambda types) and `handlers/jobs/jobsService.py` (Tier 1, paging tokens, audit actions, the asset loader). Rules the tests pin: an own job is decided by the route and the owner binding (another user's job is the same `404` as an unknown one); a kind passes `authorize`, `authorize_read` and `redact_params` explicitly (no permissive default); a job has one of three scopes from `kind.scope(params)`: asset `(db, asset)` (the framework checks GET on the live asset), database `(db, None)` (GET on the live database; `scopeKey` `db#`, listed by `GET /jobs?databaseId=`) or none `(None, None)` (deployment level: only the owner binding and the kind's `authorize`; never shared); `(None, asset)` and malformed ids are `400`; the framework's check runs on create, once for the whole shared view and on an output link, before any kind hook, and hands the record to the hooks as `ctx.asset` or `ctx.database`; the shared view then needs the `job` object type per job plus the kind's `authorize_read`, one asset at a time, and shows another user's job as state only (no params or progress; outputs only through the kind's `outputs` hook, and none for a kind with `shared_view=False`, whose jobs are never shared); a response never carries the backend reference. Create order: cap check, write the QUEUED row, cap check again (the row counts itself), launch with the job id as the backend's idempotency token (`job["idempotencyToken"]`), record the backend reference; a refused or failed launch ends the row FAILED with a one-day retention and a refused one is hidden: its row also leaves the listing indexes in that write (`end_refused` removes `ownerUserId`, `scopeKey` and `ownerOpenKey` and keeps the owner as `refusedOwnerUserId`), and a list read skips refused rows and rows the caller's own test drops (`keep`), reading on, at least 50 index rows a read and at most five reads, until the page is full or the index is exhausted, so a burst of refused creates leaves no empty pages. A `400` for params names declared fields only and never a key or value the caller sent: a missing field by its path (`steps[0].column: required`, also inside a model a root validator parses), a root validator's own text that says a declared field is needed as `<field path>: required`, an unknown key as `unknown field`. `JobLaunchRejected(message, status, code=None, retry_after_seconds=None, details=None)` may answer 400, 404, 409, 429 or 503 (any other status is a 500), and a valid `code` is returned beside the message, with `details` when the kind gives them: a flat object of at most 8 keys named `^[a-z][A-Za-z0-9]{0,47}$`, string (at most 256 characters), number or boolean values, at most 2 KB (`kinds.bounded_details`); a bad shape drops the details with a log line naming no value, never the message, and a 500 never carries them. Details are shown to the caller: generic values only. `JobContext.asset` is the asset record the framework loaded for a scoped job, handed to `authorize` and `authorize_read`. The open-job cap is a soft cap: it counts the sparse `ByOwnerOpenIndex`, reconciling the counted rows first so finished jobs do not lock a user out, and the recheck after the write counts the new row itself, but the index is eventually consistent, so parallel creates can pass it by at most their number (a kind that needs a hard limit enforces it in `launch`). Reconcile runs only for open rows idle 30 s, at most 3 per list and 1 per get, inside a 2 s budget and each kind call inside `reconcile_timeout_seconds`; an answer outside the contract is ignored and a failing kind is noted, not retried on every read; every state write is conditional and a finished job never changes. `outputs` and `output_url` are a pair on a kind (both or neither): `outputs(job)` lists the references every allowed reader sees, and `output_url(ctx, job, outputId)` answers `POST /jobs/{jobId}/outputs/{outputId}/url` with an https link of at most 3600 s after the framework re-ran its checks (owner or the shared-view `job` grant, GET on the asset, the kind's `authorize_read`); `None` is 404. `launch(job, caller)` takes the create call's `LaunchContext` as its second argument: a read-only copy of the normalized claims as the authorizer passed them (every key: `tokens`, `roles`, `mfaEnabled`, `apiKeyId`, `authMethod`, `externalAttributes` and a fork's custom claim keys), the caller's Casbin enforcer and the scope records (`asset`, `database`), so a kind that decides the run's reach from the caller keeps an MFA-less or API-key session's narrowed roles instead of rebuilding claims from `ownerUserId`. It is transient: never on the job row, never logged (its `repr` names nothing, it refuses pickling), never passed to `reconcile`, `cancel`, `outputs` or `output_url`, and a kind must not persist it. `validate_kind` refuses a `launch` that does not take two arguments. `max_params_bytes` (default 8 KB, at most 64 KB, checked at import) caps a create's params as JSON text before the params model and any authorization hook run; the `400` names the limit, and the API Gateway and Lambda body limits stay the outer bound. `JobLaunchRejected` and `JobActionRejected` take `retry_after_seconds`: on a 429 or 503 the handler answers it as `retryAfterSeconds` and a `Retry-After` header, rounded up and cut to 1-900 s (`kinds.bounded_retry_after`); on another status, or below 1 s, it is dropped, and the framework's own cap 429 has none. `audit_detail(job, params)` (optional) returns fields for the `details` of the core `jobCreate` and `jobCancel` records, from the stored row and the stored (redacted) params, so a kind keeps what its old audit records held; the framework takes at most 16 keys named `^[a-z][A-Za-z0-9]{0,47}$` and 64 KB of JSON, writes `kindDetailOmitted` (`invalid`, `tooLarge`, `failed`) instead of a result outside that or a hook that raises, never fails the create or cancel over it and never logs the result; the audit writer then redacts each value by key and cuts each one over 2 KB to a hash and a preview. A kind never puts a secret or the caller's claims in it. The create record's detail reads the full redacted params; the stored copy is cut to a `{"truncated": true}` marker above 4 KB, and the cancel record reads that copy. A kind that replaces a feature with routes of its own also checks those routes: `api_route_check(method, concrete_path)` in `authorize` or `authorize_read`, `require_api_route(ctx, method, concrete_path)` in `output_url` (raises `JobAccessDenied`), so a role an administrator denied the old route cannot reach the same work through `/jobs` (a generic `403` on create, left out of the shared view, `404` on another user's link and `403` on the owner's). The shipped templates grant `POST /jobs` to read-only roles, so a kind whose `authorize` is `NO_EXTRA_CHECKS` is open to them; a kind that writes must check a write action. `shared_view=False` keeps a kind's jobs creator-bound: never in `GET /jobs/all-users`, no link for another user. Another user never gets a link to a deployment-level job. A row without `backendRef` (a launch cut short after the backend started, or a reference write that failed) is left alone for `LAUNCH_SETTLE_SECONDS` (60 s, longer than any API request) and then reconciled by the kind with the job id only: the kind finds its run by `jobId` and may answer a `backendRef` to adopt (a recorded one never changes); `cancel` can also be called for such a row. The shared view reconciles other users' rows within the same per-request budget (3 rows, 2 s) through the kind's hook, and writes only the conditional state moves and `reconciledAt`. Reads are eventual (a miss is read again consistently, so a job just created is found); cancel and the reads after a write are consistent. `touch_reconciled` rewrites the two ALL-projection indexes with `reconciledAt` (about 3 write units per polled open job per 30 s); the projection is kept, because both lists need the whole item. The `jobOutputUrl` record names the job's database, asset and owner. A create must be idempotent on the job id: a second `launch` with the same `jobId` returns the first run's reference and starts nothing. Tests register a kind of their own (`tests/common/jobs`, which loads the package by path because the root harness mocks `common`); core ships no kind. The guard `tests/common/jobs/test_core_names_nothing.py` fails when core job code names an add-on or a pipeline. The deploy side of a kind (IAM grants, environment) is declared in `infra/common/jobKinds.ts` (core), `addonJobKinds.ts` and `customJobKinds.ts` and applied by `core-stack.ts` (`applyJobKindDeployments`) after every stack is built; a kind reads the resources other stacks publish into `JobKindResources` by key (`resources.function(key)` throws when none is published, `optionalFunction` does not), and the jobs stack gets an explicit dependency on each stack it read from.

## 📝 **Development Templates**

### **New Backend Handler Template**

```python
"""[Domain] service handler for VAMS API."""

import os
import boto3
import json
from datetime import datetime
from boto3.dynamodb.conditions import Key
from botocore.exceptions import ClientError
from botocore.config import Config
from aws_lambda_powertools.utilities.typing import LambdaContext
from aws_lambda_powertools.utilities.parser import parse, ValidationError
from common.constants import STANDARD_JSON_RESPONSE
from common.validators import validate
from handlers.authz import CasbinEnforcer
from handlers.auth import request_to_claims
from customLogging.logger import safeLogger
from common.dynamodb import validate_pagination_info
from models.common import APIGatewayProxyResponseV2, internal_error, success, validation_error, general_error, authorization_error, VAMSGeneralErrorResponse
from models.[domain] import (
    [RequestModel], [ResponseModel], [OperationResponseModel]
)

# Configure AWS clients with retry configuration
retry_config = Config(
    retries={
        'max_attempts': 5,
        'mode': 'adaptive'
    }
)

dynamodb = boto3.resource('dynamodb', config=retry_config)
s3 = boto3.client('s3', config=retry_config)
logger = safeLogger(service_name="[ServiceName]")

# Global variables for claims and roles
claims_and_roles = {}

# Load resource names and environment variables
try:
    # Resolve DynamoDB table names from SSM Parameter Store
    required_table_name = get_table_name(ResourceKeys.REQUIRED_STORAGE_TABLE)
    required_bucket_name = get_bucket_name(ResourceKeys.REQUIRED_BUCKET)
except Exception as e:
    logger.exception("Failed loading environment variables and resource names")
    raise e

# Initialize resources
required_table = dynamodb.Table(required_table_name)

#######################
# Business Logic Functions
#######################

def get_[domain]_details([domain]_id):
    """Get [domain] details from DynamoDB

    Args:
        [domain]_id: The [domain] ID

    Returns:
        The [domain] details or None if not found
    """
    try:
        response = required_table.get_item(Key={'[domain]Id': [domain]_id})
        return response.get('Item')
    except Exception as e:
        logger.exception(f"Error getting [domain] details: {e}")
        raise VAMSGeneralErrorResponse("Error retrieving resource")

def create_[domain]([domain]_data, claims_and_roles):
    """Create a new [domain]

    Args:
        [domain]_data: Dictionary with [domain] creation data
        claims_and_roles: User claims and roles for authorization

    Returns:
        Created [domain] data
    """
    try:
        # Check authorization
        [domain]_data.update({"object__type": "[domain]"})
        # Fail closed: an empty token list means no authenticated identity, so deny
        # rather than fall through to the mutation. Never gate the enforce inside
        # `if len(tokens) > 0` without an else that denies.
        if len(claims_and_roles["tokens"]) == 0:
            return authorization_error()
        casbin_enforcer = CasbinEnforcer(claims_and_roles)
        if not casbin_enforcer.enforce([domain]_data, "POST"):
            return authorization_error()

        # Create the [domain]
        logger.info(f"Creating [domain] {[domain]_data['[domain]Id']}")

        # Add metadata
        now = utc_now().isoformat()  # from common.timestamps import utc_now
        username = claims_and_roles.get("tokens", ["SYSTEM_USER"])[0]
        [domain]_data['dateCreated'] = now
        [domain]_data['createdBy'] = username

        # Save to database
        required_table.put_item(Item=[domain]_data)

        # Return success response
        return [Domain]OperationResponseModel(
            success=True,
            message=f"[Domain] {[domain]_data['[domain]Id']} created successfully",
            [domain]Id=[domain]_data['[domain]Id'],
            operation="create",
            timestamp=now
        )
    except Exception as e:
        logger.exception(f"Error creating [domain]: {e}")
        raise VAMSGeneralErrorResponse("Error creating resource")

#######################
# Request Handlers
#######################

def handle_get_request(event):
    """Handle GET requests for [domain]

    Args:
        event: API Gateway event

    Returns:
        APIGatewayProxyResponseV2 response
    """
    path_parameters = event.get('pathParameters', {})
    query_parameters = event.get('queryStringParameters', {}) or {}

    try:
        # Get body from event with default empty dict (Pattern 2: Optional Body)
        body = event.get('body', {})

        # If body exists, parse it safely
        if body:
            # Parse JSON body safely
            if isinstance(body, str):
                try:
                    body = json.loads(body)
                except json.JSONDecodeError as e:
                    logger.exception(f"Invalid JSON in request body: {e}")
                    return validation_error(body={'message': "Invalid JSON in request body"}, event=event)
            elif isinstance(body, dict):
                body = body
            else:
                logger.error("Request body is not a string or dict")
                return validation_error(body={'message': "Request body cannot be parsed"}, event=event)

        # Case 1: Get a specific [domain]
        if '[domain]Id' in path_parameters:
            logger.info(f"Getting [domain] {path_parameters['[domain]Id']}")

            # Validate parameters
            (valid, message) = validate({
                '[domain]Id': {
                    'value': path_parameters['[domain]Id'],
                    'validator': 'ID'
                },
            })
            if not valid:
                logger.error(message)
                return validation_error(body={'message': message}, event=event)

            # Parse query parameters if needed
            try:
                request_model = parse(query_parameters, model=[Domain]RequestModel)
            except ValidationError as v:
                logger.exception(f"Validation error in query parameters: {v}")
                return validation_error(body={'message': str(v)}, event=event)

            # Get the [domain]
            [domain] = get_[domain]_details(path_parameters['[domain]Id'])

            # Check if [domain] exists and user has permission
            if [domain]:
                [domain].update({"object__type": "[domain]"})
                # Fail closed: an empty token list means no authenticated identity, so
                # deny rather than fall through to returning the resource. Never gate the
                # enforce inside `if len(tokens) > 0` without an else that denies.
                if len(claims_and_roles["tokens"]) == 0:
                    return authorization_error()
                casbin_enforcer = CasbinEnforcer(claims_and_roles)
                if not casbin_enforcer.enforce([domain], "GET"):
                    return authorization_error()

                # Convert to response model
                try:
                    response_model = [Domain]ResponseModel(**[domain])
                    return success(body=response_model.dict())
                except ValidationError as v:
                    logger.exception(f"Error converting [domain] to response model: {v}")
                    return success(body={"message": [domain]})
            else:
                return general_error(body={"message": "[Domain] not found"}, status_code=404, event=event)

        # Case 2: List all [domain]s
        else:
            logger.info("Listing all [domain]s")

            # Parse and validate query parameters
            try:
                request_model = parse(query_parameters, model=[Domain]ListRequestModel)
                query_params = {
                    'maxItems': request_model.maxItems,
                    'pageSize': request_model.pageSize,
                    'startingToken': request_model.startingToken
                }
            except ValidationError as v:
                logger.exception(f"Validation error in query parameters: {v}")
                validate_pagination_info(query_parameters)
                query_params = query_parameters

            # Get all [domain]s with authorization filtering
            [domain]s_result = get_all_[domain]s(query_params)

            # Convert to response models
            formatted_items = []
            for item in [domain]s_result.get('Items', []):
                try:
                    [domain]_model = [Domain]ResponseModel(**item)
                    formatted_items.append([domain]_model.dict())
                except ValidationError:
                    formatted_items.append(item)

            response = {"Items": formatted_items}
            if 'NextToken' in [domain]s_result:
                response['NextToken'] = [domain]s_result['NextToken']

            return success(body=response)

    except VAMSGeneralErrorResponse as e:
        return general_error(body={"message": str(e)}, event=event)
    except Exception as e:
        logger.exception(f"Error handling GET request: {e}")
        return internal_error(event=event)

def handle_post_request(event):
    """Handle POST requests to create [domain]

    Args:
        event: API Gateway event

    Returns:
        APIGatewayProxyResponseV2 response
    """
    try:
        # Parse request body with enhanced error handling (Pattern 1: Required Body)
        body = event.get('body')
        if not body:
            return validation_error(body={'message': "Request body is required"}, event=event)

        # Parse JSON body safely
        if isinstance(body, str):
            try:
                body = json.loads(body)
            except json.JSONDecodeError as e:
                logger.exception(f"Invalid JSON in request body: {e}")
                return validation_error(body={'message': "Invalid JSON in request body"}, event=event)
        elif isinstance(body, dict):
            body = body
        else:
            logger.error("Request body is not a string")
            return validation_error(body={'message': "Request body cannot be parsed"}, event=event)

        # Parse and validate the request model
        request_model = parse(body, model=[Domain]CreateRequestModel)

        # Create the [domain]
        result = create_[domain](
            request_model.dict(exclude_unset=True),
            claims_and_roles
        )

        # Return success response
        return success(body=result.dict())

    except ValidationError as v:
        logger.exception(f"Validation error: {v}")
        return validation_error(body={'message': str(v)}, event=event)
    except VAMSGeneralErrorResponse as v:
        logger.exception(f"VAMS error: {v}")
        return general_error(body={'message': str(v)}, event=event)
    except Exception as e:
        logger.exception(f"Error handling POST request: {e}")
        return internal_error(event=event)

def lambda_handler(event, context: LambdaContext) -> APIGatewayProxyResponseV2:
    """Lambda handler for [domain] service APIs"""
    global claims_and_roles
    claims_and_roles = request_to_claims(event)

    try:
        # Parse request
        path = event['requestContext']['http']['path']
        method = event['requestContext']['http']['method']

        # Check API authorization
        method_allowed_on_api = False
        if len(claims_and_roles["tokens"]) > 0:
            casbin_enforcer = CasbinEnforcer(claims_and_roles)
            if casbin_enforcer.enforceAPI(event):
                method_allowed_on_api = True

        if not method_allowed_on_api:
            return authorization_error()

        # Route to appropriate handler
        if method == 'GET':
            return handle_get_request(event)
        elif method == 'POST':
            return handle_post_request(event)
        elif method == 'PUT':
            return handle_put_request(event)
        elif method == 'DELETE':
            return handle_delete_request(event)
        else:
            return validation_error(body={'message': "Method not allowed"}, event=event)

    except ValidationError as v:
        logger.exception(f"Validation error: {v}")
        return validation_error(body={'message': str(v)}, event=event)
    except VAMSGeneralErrorResponse as v:
        logger.exception(f"VAMS error: {v}")
        return general_error(body={'message': str(v)}, event=event)
    except Exception as e:
        logger.exception(f"Internal error: {e}")
        return internal_error(event=event)
```

### **New Pydantic Models Template**

```python
"""[Domain] API models for VAMS."""

from typing import Dict, List, Optional, Literal
from pydantic import Field
from aws_lambda_powertools.utilities.parser import BaseModel, root_validator, validator
from common.validators import validate, id_pattern, object_name_pattern
from customLogging.logger import safeLogger

logger = safeLogger()  # shared module: logs under the calling handler's service name

######################## [Domain] API Models ##########################

class [Domain]RequestModel(BaseModel, extra='ignore'):
    """Request model for getting a [domain]"""
    includeDeleted: Optional[bool] = False

class [Domain]ListRequestModel(BaseModel, extra='ignore'):
    """Request model for listing [domain]s"""
    maxItems: Optional[int] = Field(default=30000, ge=1)
    pageSize: Optional[int] = Field(default=3000, ge=1)
    startingToken: Optional[str] = None
    includeDeleted: Optional[bool] = False

class [Domain]CreateRequestModel(BaseModel, extra='ignore'):
    """Request model for creating a [domain]"""
    [domain]Id: str = Field(min_length=4, max_length=63, regex=id_pattern)
    [domain]Name: str = Field(min_length=1, max_length=256, regex=object_name_pattern)
    description: str = Field(min_length=4, max_length=256)
    tags: Optional[List[str]] = []

    @root_validator(skip_on_failure=True)
    def validate_fields(cls, values):
        # Validate tags if provided
        if values.get('tags'):
            logger.info("Validating tags")
            (valid, message) = validate({
                'tags': {
                    'value': values.get('tags'),
                    'validator': 'STRING_256_ARRAY',
                    'optional': True
                }
            })
            if not valid:
                logger.error(message)
                raise ValueError(message)
        return values

class [Domain]UpdateRequestModel(BaseModel, extra='ignore'):
    """Request model for updating a [domain]"""
    [domain]Name: Optional[str] = Field(None, min_length=1, max_length=256, regex=object_name_pattern)
    description: Optional[str] = Field(None, min_length=4, max_length=256)
    tags: Optional[List[str]] = None

    @root_validator(skip_on_failure=True)
    def validate_fields(cls, values):
        # Validate tags if provided
        if values.get('tags') is not None:
            logger.info("Validating tags")
            (valid, message) = validate({
                'tags': {
                    'value': values.get('tags'),
                    'validator': 'STRING_256_ARRAY',
                    'optional': True
                }
            })
            if not valid:
                logger.error(message)
                raise ValueError(message)

        # Ensure at least one field is provided for update
        if not any(values.get(field) is not None for field in ['[domain]Name', 'description', 'tags']):
            raise ValueError("At least one field must be provided for update")

        return values

class [Domain]DeleteRequestModel(BaseModel, extra='ignore'):
    """Request model for deleting a [domain]"""
    confirmDelete: bool = Field(default=False)
    reason: Optional[str] = Field(None, max_length=256)

    @validator('confirmDelete')
    def validate_confirmation(cls, v):
        """Ensure confirmation is provided for deletion"""
        if not v:
            raise ValueError("confirmDelete must be true for deletion")
        return v

class [Domain]ResponseModel(BaseModel, extra='ignore'):
    """Response model for [domain] data"""
    [domain]Id: str
    [domain]Name: str
    description: str
    tags: Optional[List[str]] = []
    status: Optional[str] = "active"
    dateCreated: Optional[str] = None
    createdBy: Optional[str] = None

class [Domain]OperationResponseModel(BaseModel, extra='ignore'):
    """Response model for [domain] operations (create, update, delete)"""
    success: bool
    message: str
    [domain]Id: str
    operation: Literal["create", "update", "delete"]
    timestamp: str
```

### **New CDK Lambda Builder Template**

```typescript
/*
 * [Domain] Lambda functions for VAMS CDK infrastructure.
 */

import * as lambda from "aws-cdk-lib/aws-lambda";
import * as path from "path";
import * as iam from "aws-cdk-lib/aws-iam";
import * as cdk from "aws-cdk-lib";
import { Construct } from "constructs";
import { Duration } from "aws-cdk-lib";
import {
    suppressCdkNagErrorsByGrantReadWrite,
    kmsKeyLambdaPermissionAddToResourcePolicy,
    globalLambdaEnvironmentsAndPermissions,
} from "../helper/security";
import { LayerVersion } from "aws-cdk-lib/aws-lambda";
import { LAMBDA_PYTHON_RUNTIME } from "../../config/config";
import * as Config from "../../config/config";
import * as ec2 from "aws-cdk-lib/aws-ec2";
import { storageResources } from "../nestedStacks/storage/storageBuilder-nestedStack";

export function build[Domain]Service(
    scope: Construct,
    lambdaCommonBaseLayer: LayerVersion,
    storageResources: storageResources,
    config: Config.Config,
    vpc: ec2.IVpc,
    subnets: ec2.ISubnet[]
): lambda.Function {
    const name = "[domain]Service";
    const fun = new lambda.Function(scope, name, {
        code: lambda.Code.fromAsset(path.join(__dirname, `../../../backend/backend`)),
        handler: `handlers.[domain].${name}.lambda_handler`,
        runtime: LAMBDA_PYTHON_RUNTIME,
        layers: [lambdaCommonBaseLayer],
        timeout: Duration.minutes(15),
        memorySize: Config.LAMBDA_MEMORY_SIZE,
        vpc:
            config.app.useGlobalVpc.enabled && config.app.useGlobalVpc.useForAllLambdas
                ? vpc
                : undefined,
        vpcSubnets:
            config.app.useGlobalVpc.enabled && config.app.useGlobalVpc.useForAllLambdas
                ? { subnets: subnets }
                : undefined,

        environment: {
            // Handler-specific env vars only (resource names resolved from SSM)
            PRESIGNED_URL_TIMEOUT_SECONDS: config.app.authProvider.presignedUrlTimeoutSeconds.toString(),
        },
    });

    // Grant permissions
    storageResources.dynamo.[domain]StorageTable.grantReadWriteData(fun);
    // SSM resource name parameters grant via globalLambdaEnvironmentsAndPermissions

    // Apply security helpers
    kmsKeyLambdaPermissionAddToResourcePolicy(fun, storageResources.encryption.kmsKey);
    globalLambdaEnvironmentsAndPermissions(fun, config);  // Injects VAMS_RESOURCE_PARAM_PREFIX + SSM grant
    suppressCdkNagErrorsByGrantReadWrite(scope);

    return fun;
}

export function buildCreate[Domain]Function(
    scope: Construct,
    lambdaCommonBaseLayer: LayerVersion,
    storageResources: storageResources,
    config: Config.Config,
    vpc: ec2.IVpc,
    subnets: ec2.ISubnet[]
): lambda.Function {
    const name = "create[Domain]";
    const fun = new lambda.Function(scope, name, {
        code: lambda.Code.fromAsset(path.join(__dirname, `../../../backend/backend`)),
        handler: `handlers.[domain].${name}.lambda_handler`,
        runtime: LAMBDA_PYTHON_RUNTIME,
        layers: [lambdaCommonBaseLayer],
        timeout: Duration.minutes(15),
        memorySize: Config.LAMBDA_MEMORY_SIZE,
        vpc:
            config.app.useGlobalVpc.enabled && config.app.useGlobalVpc.useForAllLambdas
                ? vpc
                : undefined,
        vpcSubnets:
            config.app.useGlobalVpc.enabled && config.app.useGlobalVpc.useForAllLambdas
                ? { subnets: subnets }
                : undefined,

        environment: {
            // Handler-specific env vars only (resource names resolved from SSM)
            PRESIGNED_URL_TIMEOUT_SECONDS: config.app.authProvider.presignedUrlTimeoutSeconds.toString(),
        },
    });

    // Grant permissions
    storageResources.dynamo.[domain]StorageTable.grantReadWriteData(fun);
    // SSM resource name parameters grant via globalLambdaEnvironmentsAndPermissions

    // Apply security helpers
    kmsKeyLambdaPermissionAddToResourcePolicy(fun, storageResources.encryption.kmsKey);
    globalLambdaEnvironmentsAndPermissions(fun, config);  // Injects VAMS_RESOURCE_PARAM_PREFIX + SSM grant
    suppressCdkNagErrorsByGrantReadWrite(scope);

    return fun;
}
```

### **New Test Template**

```python
"""Test [domain] functionality."""

import json
import pytest
from unittest.mock import Mock, patch
from moto import mock_dynamodb, mock_s3

from handlers.[domain].[handler] import lambda_handler
from models.[domain] import [RequestModel], [ResponseModel]

@pytest.fixture
def mock_environment():
    """Mock environment variables"""
    with patch.dict('os.environ', {
        'VAMS_RESOURCE_PARAM_PREFIX': '/test/resourceNames',
        '[DOMAIN]_STORAGE_TABLE_NAME': 'test-[domain]-table',  # Env var override for testing
    }):
        yield

@pytest.fixture
def mock_claims_and_roles():
    """Mock claims and roles for authorization"""
    return {
        "tokens": ["test-user@example.com"],
        "roles": ["test-role"],
        "username": "test-user@example.com"
    }

@pytest.fixture
def sample_[domain]_data():
    """Sample [domain] data for testing"""
    return {
        '[domain]Id': 'test-[domain]-id',
        '[domain]Name': 'Test [Domain]',
        'description': 'Test [domain] description',
        'tags': ['test-tag'],
        'dateCreated': '2024-01-01T00:00:00Z',
        'createdBy': 'test-user@example.com'
    }

class Test[Domain]Handler:
    """Test [domain] handler functionality."""

    @mock_dynamodb
    @mock_s3
    def test_get_[domain]_success(self, mock_environment, mock_claims_and_roles, sample_[domain]_data):
        """Test successful [domain] retrieval."""
        with patch('handlers.[domain].[handler].request_to_claims') as mock_claims:
            mock_claims.return_value = mock_claims_and_roles

            with patch('handlers.[domain].[handler].CasbinEnforcer') as mock_enforcer:
                mock_enforcer_instance = Mock()
                mock_enforcer_instance.enforceAPI.return_value = True
                mock_enforcer_instance.enforce.return_value = True
                mock_enforcer.return_value = mock_enforcer_instance

                with patch('handlers.[domain].[handler].get_[domain]_details') as mock_get:
                    mock_get.return_value = sample_[domain]_data

                    event = {
                        'requestContext': {
                            'http': {
                                'path': '/[domain]/test-[domain]-id',
                                'method': 'GET'
                            }
                        },
                        'pathParameters': {
                            '[domain]Id': 'test-[domain]-id'
                        },
                        'queryStringParameters': {}
                    }

                    response = lambda_handler(event, {})

                    assert response['statusCode'] == 200
                    body = json.loads(response['body'])
                    assert '[domain]Id' in body or 'message' in body

    def test_get_[domain]_not_found(self, mock_environment, mock_claims_and_roles):
        """Test [domain] not found scenario."""
        with patch('handlers.[domain].[handler].request_to_claims') as mock_claims:
            mock_claims.return_value = mock_claims_and_roles

            with patch('handlers.[domain].[handler].CasbinEnforcer') as mock_enforcer:
                mock_enforcer_instance = Mock()
                mock_enforcer_instance.enforceAPI.return_value = True
                mock_enforcer.return_value = mock_enforcer_instance

                with patch('handlers.[domain].[handler].get_[domain]_details') as mock_get:
                    mock_get.return_value = None

                    event = {
                        'requestContext': {
                            'http': {
                                'path': '/[domain]/nonexistent-id',
                                'method': 'GET'
                            }
                        },
                        'pathParameters': {
                            '[domain]Id': 'nonexistent-id'
                        },
                        'queryStringParameters': {}
                    }

                    response = lambda_handler(event, {})

                    assert response['statusCode'] == 404
                    body = json.loads(response['body'])
                    assert 'message' in body

    def test_create_[domain]_success(self, mock_environment, mock_claims_and_roles):
        """Test successful [domain] creation."""
        with patch('handlers.[domain].[handler].request_to_claims') as mock_claims:
            mock_claims.return_value = mock_claims_and_roles

            with patch('handlers.[domain].[handler].CasbinEnforcer') as mock_enforcer:
                mock_enforcer_instance = Mock()
                mock_enforcer_instance.enforceAPI.return_value = True
                mock_enforcer_instance.enforce.return_value = True
                mock_enforcer.return_value = mock_enforcer_instance

                with patch('handlers.[domain].[handler].create_[domain]') as mock_create:
                    mock_create.return_value = Mock(
                        dict=lambda: {
                            'success': True,
                            'message': '[Domain] created successfully',
                            '[domain]Id': 'test-[domain]-id',
                            'operation': 'create',
                            'timestamp': '2024-01-01T00:00:00Z'
                        }
                    )

                    event = {
                        'requestContext': {
                            'http': {
                                'path': '/[domain]',
                                'method': 'POST'
                            }
                        },
                        'body': json.dumps({
                            '[domain]Id': 'test-[domain]-id',
                            '[domain]Name': 'Test [Domain]',
                            'description': 'Test [domain] description',
                            'tags': ['test-tag']
                        })
                    }

                    response = lambda_handler(event, {})

                    assert response['statusCode'] == 200
                    body = json.loads(response['body'])
                    assert body['success'] == True

    def test_authorization_failure(self, mock_environment, mock_claims_and_roles):
        """Test authorization failure."""
        with patch('handlers.[domain].[handler].request_to_claims') as mock_claims:
            mock_claims.return_value = mock_claims_and_roles

            with patch('handlers.[domain].[handler].CasbinEnforcer') as mock_enforcer:
                mock_enforcer_instance = Mock()
                mock_enforcer_instance.enforceAPI.return_value = False
                mock_enforcer.return_value = mock_enforcer_instance

                event = {
                    'requestContext': {
                        'http': {
                            'path': '/[domain]/test-id',
                            'method': 'GET'
                        }
                    },
                    'pathParameters': {
                        '[domain]Id': 'test-id'
                    }
                }

                response = lambda_handler(event, {})

                assert response['statusCode'] == 403

    def test_validation_error(self, mock_environment, mock_claims_and_roles, event=event):
        """Test validation error handling."""
        with patch('handlers.[domain].[handler].request_to_claims') as mock_claims:
            mock_claims.return_value = mock_claims_and_roles

            with patch('handlers.[domain].[handler].CasbinEnforcer') as mock_enforcer:
                mock_enforcer_instance = Mock()
                mock_enforcer_instance.enforceAPI.return_value = True
                mock_enforcer.return_value = mock_enforcer_instance

                event = {
                    'requestContext': {
                        'http': {
                            'path': '/[domain]/invalid',
                            'method': 'GET'
                        }
                    },
                    'pathParameters': {
                        '[domain]Id': 'invalid'  # Too short for ID validation
                    },
                    'queryStringParameters': {}
                }

                response = lambda_handler(event, {})

                assert response['statusCode'] == 400
                body = json.loads(response['body'])
                assert 'message' in body

if __name__ == '__main__':
    pytest.main([__file__])
```

## ✅ **Quality Assurance Checklist**

### **Before Implementation**

-   [ ] Requirements clearly understood
-   [ ] Gold standard patterns reviewed (`assetService.py`, `assetsV3.py`)
-   [ ] API endpoints and methods planned
-   [ ] Authorization requirements identified
-   [ ] Storage resources requirements identified
-   [ ] Frontend integration points identified
-   [ ] CLI integration points identified
-   [ ] Documentation updates planned

### **During Implementation**

-   [ ] Pydantic models created with proper validation
-   [ ] Backend handlers follow gold standard patterns
-   [ ] AWS clients configured with retry configuration
-   [ ] Environment variables loaded with error handling
-   [ ] Authorization checks implemented with Casbin
-   [ ] Error handling comprehensive with proper exceptions
-   [ ] CDK lambda builders created with proper permissions
-   [ ] Storage resources added to interface and builder
-   [ ] API routes registered in apiBuilder2-nestedStack.ts (or apiBuilder for a shared function instance)
-   [ ] Frontend service methods added with proper patterns
-   [ ] CLI API client methods added with proper exceptions

### **After Implementation**

-   [ ] All tests written and passing
-   [ ] Authorization tests included
-   [ ] Validation tests included
-   [ ] Error scenario tests included
-   [ ] Code formatted with Black
-   [ ] Code linted with Flake8
-   [ ] Type checking passes with MyPy
-   [ ] CDK code linted
-   [ ] VAMS_API.yaml updated with new endpoints and schemas
-   [ ] Docusaurus permissions docs updated with authorization mappings
-   [ ] Docusaurus developer docs updated if architecture changes
-   [ ] Frontend integration tested
-   [ ] CLI integration tested
-   [ ] End-to-end testing completed

## 🎯 **Common Implementation Patterns**

### **Event Body Validation Patterns**

All backend handlers MUST follow standardized event body validation patterns based on whether the request body is required or optional:

#### **Pattern 1: Required Event Body (POST/PUT/DELETE operations)**

```python
# ✅ CORRECT - Required body validation pattern (from createAsset.py)
def handle_post_request(event):
    """Handle POST requests with required body"""
    try:
        # Parse request body with enhanced error handling
        body = event.get('body')
        if not body:
            return validation_error(body={'message': "Request body is required"}, event=event)

        # Parse JSON body safely
        if isinstance(body, str):
            try:
                body = json.loads(body)
            except json.JSONDecodeError as e:
                logger.exception(f"Invalid JSON in request body: {e}")
                return validation_error(body={'message': "Invalid JSON in request body"}, event=event)
        elif isinstance(body, dict):
            body = body
        else:
            logger.error("Request body is not a string")
            return validation_error(body={'message': "Request body cannot be parsed"}, event=event)

        # Optional: Validate required fields in the request body
        required_fields = ['databaseId', 'assetName', 'description', 'isDistributable']
        for field in required_fields:
            if field not in body:
                return validation_error(body={'message': f"Missing required field: {field}"}, event=event)

        # Parse and validate the request model
        request_model = parse(body, model=CreateAssetRequestModel)

        # Process the request...

    except ValidationError as v:
        logger.exception(f"Validation error: {v}")
        return validation_error(body={'message': str(v)}, event=event)
    except Exception as e:
        logger.exception(f"Error handling POST request: {e}")
        return internal_error(event=event)
```

#### **Pattern 2: Optional Event Body (GET operations or optional body)**

```python
# ✅ CORRECT - Optional body validation pattern
def handle_get_request(event):
    """Handle GET requests with optional body"""
    try:
        # Get body from event with default empty dict
        body = event.get('body', {})

        # If body exists, parse it safely
        if body:
            # Parse JSON body safely
            if isinstance(body, str):
                try:
                    body = json.loads(body)
                except json.JSONDecodeError as e:
                    logger.exception(f"Invalid JSON in request body: {e}")
                    return validation_error(body={'message': "Invalid JSON in request body"}, event=event)
            elif isinstance(body, dict):
                body = body
            else:
                logger.error("Request body is not a string or dict")
                return validation_error(body={'message': "Request body cannot be parsed"}, event=event)

        # Now body is always a dict (either parsed or empty)
        # Parse request model (works with both empty and populated body)
        request_model = parse(body, model=RequestModel)

        # Process the request...

    except ValidationError as v:
        logger.exception(f"Validation error: {v}")
        return validation_error(body={'message': str(v)}, event=event)
    except Exception as e:
        logger.exception(f"Error handling GET request: {e}")
        return internal_error(event=event)
```

#### **Key Validation Rules:**

1. **Always check for body existence** when required using `event.get('body')`
2. **Use consistent error messages** for missing body, invalid JSON, and parsing errors
3. **Handle both string and dict body types** safely
4. **Always use try/catch blocks** around JSON parsing
5. **Log exceptions** with appropriate detail level
6. **Return proper HTTP status codes** (`ERROR_CODE_*` constants in `models/common.py` are machine-readable codes, UPPER_SNAKE values carried as `code` beside `message`; the message text stays as it was; `too_many_requests()` → 429 with `Retry-After`, recorded by the audit decorator) (400 for validation errors; `service_unavailable()` → 503 when a dependency cannot answer right now, such as throttling, a timeout or an OpenSearch domain that cannot be reached, with a generic try-again message and the cause in the log)
7. **Use Pydantic parse()** for model validation after body parsing
8. **Validate required fields** explicitly when needed before Pydantic parsing
9. **Ensure body is always a dict** before passing to Pydantic models
10. **Follow the same error handling pattern** across all handlers

#### **Common Error Messages:**

```python
# Standard error messages to use consistently
"Request body is required"
"Invalid JSON in request body"
"Request body cannot be parsed"
"Missing required field: {field_name}"
```

### **Resource Name and Environment Variable Loading Pattern**

```python
# Standard resource name resolution with environment variable loading
from backend.common.resourceNames import get_table_name, get_bucket_name, ResourceKeys

try:
    # Resolve DynamoDB table names from SSM Parameter Store (with env var overrides)
    required_table_name = get_table_name(ResourceKeys.REQUIRED_STORAGE_TABLE)
    auxiliary_bucket = get_bucket_name(ResourceKeys.ASSET_AUXILIARY_BUCKET)

    # Optional resource names -- catch KeyError if not registered
    try:
        optional_table_name = get_table_name(ResourceKeys.OPTIONAL_TABLE)
    except KeyError:
        optional_table_name = None

    # Handler-specific env vars (direct from os.environ)
    optional_setting = os.environ.get("OPTIONAL_SETTING", "default_value")
except Exception as e:
    logger.exception("Failed loading environment variables and resource names")
    raise e

# Initialize resources using resolved names
required_table = dynamodb.Table(required_table_name)
optional_table = dynamodb.Table(optional_table_name) if optional_table_name else None
```

**Resolution order:** `get_table_name(ResourceKeys.*)` first checks for legacy environment variable overrides (e.g., `REQUIRED_STORAGE_TABLE_NAME`), then consults a 60-minute in-module cache, then a short-lived negative record of keys a completed sweep did not carry — so an unpublished parameter costs one sweep per window rather than one per call — then reads every registered name from the resource-name chunk parameters (`<prefix>Chunks/<i>`) with one GetParameters call per 10 chunks, falling back to one paginated GetParametersByPath sweep of the prefix when the chunks cannot be used; a key the chunks do not carry costs one GetParameter. A later sweep that does carry the key clears its negative record. This allows pytest tests and local utilities to inject names directly as environment variables while deployed handlers use SSM.

**Refreshes are bounded and back off after a failure.** One refresh runs at a time per container; its chunk read and a fallback sweep share one `SWEEP_BUDGET_SECONDS` (4 s) budget and retry throttling, 5xx and the transport failures botocore's standard retry mode treats as transient (its `ConnectionError` and `HTTPClientError`: timeouts, a closed or unreachable connection, TLS and proxy failures) with jittered sleeps, a sweep page from its own NextToken; any other error ends the sweep at once, and makes a chunk read fall back to the sweep. A chunk read still throttled when the budget runs out fails the refresh without falling back. A single-key GetParameter that follows a refresh runs on what remains of the refresh's budget, so one lookup spends one budget; when the refresh's last call ended past the budget, it still gets one call, bounded by the client's timeouts and not retried; on a current chunk-loaded cache it has a budget of its own. A refresh that failed on those retryable errors opens a back-off window (about 2 s, doubling up to 30 s) in which no sweep starts: a lookup is answered from the cache, stale or not, or refused with `ResourceNameUnavailableError`, which is not a `KeyError`. A refresh that any other error ended (`AccessDeniedException` on the sweep, for one) opens no window and, for a name the cache does not hold, raises `ResourceNameAccessError`, which no workflow state waits out. Its message carries the error code; for an `AccessDenied*` code it also names the missing `ssm:GetParametersByPath` permission, and for any other (`ValidationException`, `UnrecognizedClientException`, missing credentials) it makes no IAM claim. A failed single-key `GetParameter` is split the same way: a retryable failure opens the window and raises `ResourceNameUnavailableError`, and any other opens none and raises `ResourceNameAccessError`, whose message for an `AccessDenied*` code names `ssm:GetParameter` on `<prefix>/<key>`. A successful one resets the failure count. An unset `VAMS_RESOURCE_PARAM_PREFIX` still raises `KeyError`. The sweep's SSM client (`sweep_client_config`: 1 s connect, 2 s read, no botocore retries) is a recorded departure from the retry-config rule, listed with its reason in `DELIBERATE_DEPARTURES` in `tests/common/test_shared_client_retry_config.py` and beside the client.

**The deploy-time values go through `common/deployTimeValues.py`.** The OpenSearch endpoint and index names, the web URL and the Location key ARN are published under the prefix and in the chunks by the stacks that create them, each only when its feature is deployed (`DeployTimeKeys`, mirroring the `openSearch`, `web` and `location` categories of `infra/common/resourceParamKeys.ts`, with no environment override). `resolve()` and `resolve_together()` answer from `get_resource_name()` and read the parameters that held the values before (`aos/*`, the web URL and Location key parameters) only on a `KeyError`; every other error propagates. Search, both indexers and `configService.py` use them; `configService.py` skips the web URL when `WEB_DEPLOYED_URL_SSM_PARAM` is unset (no web distribution, so the builder does not set it) and the map key when `LOCATION_SERVICE_URL_FORMAT` is empty, with no Parameter Store call. Mirrors `backend/CLAUDE.md` "The deploy-time values".

**Other Parameter Store values go through `common/ssmParameters.py`.** A resource name VAMS creates at deploy time is resolved with `get_resource_name()`: the chunks carry the registry names, the copy engine's name and the deploy-time values above, and a late-bound key they do not carry (`LATE_BOUND_KEYS` in `infra/test/storage/resourceNameChunks.test.ts`, tooling-only names such as `lambdaFunctions/crOsReindexer`) is read with one `GetParameter` through the same resolver. A parameter read by its full name (names from environment variables the builder sets, such as the legacy search, web URL and Location key parameters above) is read with `get_parameter_value(name, ttl_seconds=...)`, never with a handler's own SSM client: String parameters only, never decrypted (secrets come from AWS Secrets Manager), each read bounded by `PARAMETER_READ_BUDGET_SECONDS` (4 s) and `READ_MAX_CALLS` (5 calls, so a read that stays throttled spends few of the account's Parameter Store calls) with the resolver's error classification and back-off window (a transient failure serves a cached value or refuses with `ParameterUnavailableError`; another refusal raises `ParameterReadError`; a missing parameter raises `ParameterNotFoundError`, a `KeyError`, remembered for 300 s), cached per container for its TTL (default 3600 s). `read_parameter_value(name)` reads without the cache. Read these on first use, not at import (search's `opensearch_settings()`, the indexers' `load_opensearch_settings()`). A handler in any lane builds no SSM client and calls no Parameter Store operation on any client; `tests/common/test_shared_client_retry_config.py` enforces it over `backend/backend`, `backendPipelines/` and `backendAddons/` and names each exception with its reason (`PARAMETER_STORE_DEPLOY_TIME_MODULES`: the two deploy-time custom resources and their operations; `SYSTEMS_MANAGER_CLIENT_MODULES`: Run Command users such as the EDH root key sync); tests give the helper a fake client with `tests/ssmParametersStub.py` (`load_ssm_parameters`, `ParameterStoreStub`, `FakeClock`). Its client (`parameter_client_config`) is the second recorded departure. Mirrors `backend/CLAUDE.md` "Other Parameter Store values".

**Pipeline handlers** in `backendPipelines/` continue to use legacy environment variables and do not call `get_table_name()`.

**`PRESIGNED_URL_TIMEOUT_SECONDS` is not global.** Only `infra/lib/lambdaBuilder/assetFunctions.ts` sets it, for the five asset handlers that mint presigned URLs (`downloadAsset`, `streamAsset`, `streamAuxiliaryPreviewAsset`, `uploadFile`, `assetExportService`), and all five index it (`os.environ["PRESIGNED_URL_TIMEOUT_SECONDS"]`) at module level. A handler built by any other lambda builder that copies that idiom raises `KeyError` during module import and returns `500` on every request from cold start — CDK synth, lint, and env-patching unit tests all pass. Add the variable to the handler's own builder before reading it.

**Vector-search handler variables** (`handlers/osVectorSearch/`, all indexed with `os.environ[...]` at module level, so each is set only by the builder named; copying the read into a handler built elsewhere raises `KeyError` at import): `VECTOR_INDEX_NAME`, `EMBEDDING_MODEL_ID` (`app.pipelines.useSystemGenAiMetadata.bedrockModels.embeddingModelId`) and `EMBEDDING_DIMENSIONS` (`app.pipelines.useSystemGenAiMetadata.bedrockModels.embeddingDimensions`, read with `int()`) come from `vectorIndexEnvironment()` in `infra/lib/lambdaBuilder/osVectorSearchFunctions.ts` on `vectorIndexer`, `vectorReindexer` and `vectorSearchService`; `VECTOR_INDEXER_QUEUE_URL` and `VECTOR_INDEXER_DLQ_URL` (`vectorIndexer`) are the indexer's own queue and its dead-letter queue, where a continuation past `MAX_CONTINUATION_HOPS` is parked. `GENAI_METADATA_WORKFLOW_ID` and `GENAI_METADATA_WORKFLOW_DATABASE_ID` (`vectorReindexer`, `systemWorkflowLauncher`) name the SYSTEM GenAI metadata workflow, `WORKFLOW_LAUNCH_QUEUE_URL` (`vectorReindexer`, `vectorIndexer`) is the paced launch queue, and `EXECUTE_WORKFLOW_V2_LAMBDA_FUNCTION_NAME` (`systemWorkflowLauncher`) the function its consumer cross-calls. The search Lambda also carries `OPENSEARCH_DISABLED`. Natural-language search (`vectorSearchService.handle_nlp_search`) runs inside `deferred_authorization_audit()`, as the keyword search handlers do, so its refused-hit audit entries are written in batches when the search ends (mirrors `backend/CLAUDE.md` "Common Environment Variables" and "Search fills the page").

**Every path that hands out asset file content applies three controls on top of Casbin.** A presigned GET URL or a streamed body — in `downloadAsset`, `streamAsset`, `streamAuxiliaryPreviewAsset`, and `assetExportService` — is refused (or, for the export's per-asset entries, withheld) when the asset's `isDistributable` is false; is refused (export: withheld, the file stays in the listing) when `validateUnallowedFileExtensionAndContentType` rejects the file's key or the `ContentType` a `head_object` of the version about to be served reports, or when that head fails; and every URL or body actually issued is written to the file-download audit log (`log_file_download` / `log_file_download_bulk` / `log_file_download_streamed` in `customLogging/auditLogging.py`). A new download surface gets all three; **Exemption by design (owner, 2026-12-05):** the Physna add-on's file sync (`physnaFileSync.py`, `physnaAssetSync.py`) and its viewer route (`physnaViewer.py`) send asset bytes to, and mint a viewer token for, the deployment's own Physna tenant and apply none of these controls (no `isDistributable` check, no blocklist check, no quarantine guard, no download audit entry; only its own sync action record); do not add them there, and keep the exclusion stated in `documentation/docusaurus-site/docs/developer/addon/physna-integration.md`. `downloadAsset.py`'s `lambda_handler` is the reference call shape, and `assetExportService.py` `file_type_allowed_for_download` is the withhold-not-refuse form. A surface that checks many files in one request runs the heads through a bounded pool (`downloadAsset.py`'s bulk branch, `assetExportService.py` `mark_files_allowed_for_download`): serial per-file heads over an asset of thousands of files exceed the API Gateway integration timeout.

**The refuse-before-sign checks are one shared module, `common/downloadEligibility.py`.** `downloadAsset.py` delegates to it, and a new surface that hands out whole files of an asset (presigned URLs, archives) calls it instead of copying the rules. `get_distributable_asset_context` handles the asset level: the asset must be live (an archived asset is "not found"), distributable, not quarantined (the caller passes compliance's `check_quarantine_block` as `check_quarantine`, a no-op while the block is off) and have a location. `check_file_eligibility` runs the per-file checks in order and returns the key and version to sign: key containment (`resolve_asset_file_key`: a bucket-root key must sit under `'<base>/'`; a single-file base resolves the keys it holds: its object, its previews and its companion folder `{key}/`) and the S3 key limit, then asset-version pin resolution (id or alias), then either every object under a prefix (one blocked object refuses the prefix) or one head of the requested version (404 refuses, a delete marker refuses with 410, then the blocklist). `is_file_archived(head)` reads `vams-status` archived/deleted or GLACIER/DEEP_ARCHIVE. The caller passes its S3 client, getters and version resolvers, and signs itself. `streamAsset.py` and `assetExportService.py` keep their own response contracts and checks; details are in `backend/CLAUDE.md`.

**An asset location is a folder or a single file (`common/assetLocations.py`).** An `assetLocation.Key` that ends in `/` is a folder and holds every key under it. Since v2.7 `createAsset` creates an asset on a folder only: a `bucketExistingKey` that names an object is refused with `400` (`FILE_EXISTING_KEY_MESSAGE`) before the ownership check, and a key without its trailing `/` names the folder `{key}/` when nothing is stored at the key itself. The single-file rules below stay as the fallback for assets created on a file before v2.7 until the v2.6 to v2.7 migration step `assetLocationFileToFolder` converts them, and are removed in the next feature release. Any other key is a single-file asset (created before v2.7 on a `bucketExistingKey` that named an object). It holds exactly its object (asset-relative path `/{file name}`), everything under `{file key}/`, its companion folder (`{file key}/sub/x.obj` is `/sub/x.obj`), and its own previews `{file key}.previewFile.{ext}` (`/{file name}.previewFile.{ext}`). A single-file asset behaves like a folder asset and hides nothing: the companion entry named exactly like the object, `{file key}/{file name}`, and its previews are listed one level down, at `/{file name}/{file name}` and `/{file name}/{file name}.previewFile.{ext}`, and the rule runs along the chain of keys named only after the file (`{file key}/{file name}/{file name}` is `/{file name}/{file name}/{file name}`), so every key has one path and every path one key. S3 `Prefix` matching is not path-aware: a single-file key used as a prefix also lists keys that only share its characters (`model.glb.bak`, `model.glbx/x`), none of which belong to the asset. Code that lists, reads, archives or deletes an asset's objects filters what it listed with `contains(location, key)`, selects a folder path with `folder_listing_prefix` and `in_folder`, derives relative paths with `relative_path_in`, resolves a file path from a request with `object_key_for_request` and a stored or listed path (a version record's `relativeKey`) with `object_key_for_path` (both `None` for `/`, the single-file asset as a whole); never append `/` to a location key to make it a prefix. A listing or sample of a location reads `listing_prefixes(location)` through `held_objects(location, list_objects)`, which yields each held key once and keeps the one-key read only when it returns the location key itself: a single-file location lists its object with a one-key read, then `{file key}.previewFile.` and `{file key}/`, so keys that only share its characters are never read and cannot fill a page or a sample. Every file's own viewer data, the object's included, is `{databaseId}/{file key}/preview/...` (`common/assetLocations.viewer_data_prefix`); the rest of `{databaseId}/{file key}/` belongs to the files of a folder named like the file (the companion entries, another file of a folder asset, or an asset nested there), and inside `preview/` a key whose path has a `preview` folder segment belongs to a file in `{file key}/preview/`. `viewer_data_scope` returns that prefix and the `keep` predicate; the single-file delete, revert, move, rename and copy and the auxiliary preview delete in `assetFiles`, the partial cleanup of a permanent delete, and the asset version revert in `assetVersions` act through it (archive and unarchive change no viewer data). A folder delete keeps `aux_scope` and `aux_owner_filter` (the companion folder named `preview` of a single-file asset) with the nested-asset `keep_aux`, and the auxiliary stream route (`streamAuxiliaryPreviewAsset.resolve_aux_preview_key`) reads the file part of `{file}/preview/...` by the rule `downloadEligibility.resolve_asset_file_key` uses: a path with a leading `/` is the file's path in the asset; without one, a path that starts with the location key is the file's full key (what the web viewers send, #1855) and `{databaseId}/{location}...` the auxiliary key. A path in the asset is joined under a folder or mapped through `object_key_for_path` in a single file (`/{file name}/preview/...` is the object's data), the path-only form of `object_key_for` that never takes a path as one of the location's keys and inverts `relative_path_in` for every key the location holds. The request rule (#1943) is one for every route that takes a file path from a request (upload, the file operations, stream, download, file metadata, workflow inputs, `names_own_object`): a value with a leading `/` is always the file's path in the asset, never a full key, so `/{location}x` is the file `{location}{location}x` of a subfolder named like the location, and exactly one leading `/` is the marker (`object_key_for_path` drops one), so `//x` names the key with an empty segment right after the location, `{location}/x`, the inverse of `relative_path_in` (the file list lists such a key at `//x` through `assetFiles.listed_relative_path`, the web tree shows an empty segment as a folder named `/`, and the auxiliary preview stream accepts exactly that one empty segment and checks the built key stays in the asset; #1977); a value without one is the full key when the location `contains` it, else the path in the asset; a `..` segment names nothing. The stream route and the file-metadata models keep the caller's form (they validate a copy with a leading `/`), and VAMS's own senders send a path with its leading `/` (the workflow output write-back and its metadata, the web version views); the output step reads an output's path from its key below the run's output folder with every segment kept, as `relative_path_in` reads an asset key (`files//x` and `metadata//x.metadata.json` are `//x`, `files/x` is `/x`; #2126), keys its outputs and output rows by `executionRecords.output_file_record_path` (the path without its `/`, except that `//x` is kept whole so `normalize_file_key` reads it back), and its copy jobs by the path without any leading `/`. A folder key stored without its trailing `/` is fixed by the v2.6 to v2.7 migration step `assetLocationFolderKeys`. Uploads and workflow outputs land in the companion folder or at an own preview key; a user upload at the asset's own file path writes a new version of the object, and a workflow output there is refused (`names_own_object`). A workflow input of a single-file asset resolves to its object. A prefix delete or archive names a folder (`sub` is `sub/`). The file routes, stream, download, asset archive and unarchive, permanent delete, asset version snapshots, asset export, compliance's asset listing, uploads, workflow outputs and inputs, the copy engine's asset type and the metadata file check follow it. File metadata and file attributes are keyed by the path the file is listed at, whichever form names the file: `metadataService.file_record_path` resolves the request path with `object_key_for_request` and keys it by `relative_path_in` (the web sends the file list's `key`, the CLI its `relativePath`); the delete, copy and move of a file key its records the same way, from the resolved key. Code that already holds that listed path adds a `/` only when it has none and never strips repeated ones: `//x` is the key `{location}/x`, not `/x` (#1977, #2127). The read and the writes record that keyed path as the action record's file path (`get_file_metadata` returns it with the page, so recording it adds no read); the readers and writers of those records that start from an S3 key derive the path with `relative_path_in`. Download as Zip refuses a single-file asset, because the archive job derives member paths from a folder location. Whether two locations overlap is `locations_share_key(a, b)`, decided over the keys each holds, never `contains` of one location key in the other: `a/x` and `a/x.previewFile` both hold `a/x.previewFile.previewFile.z` while neither holds the other's key. `createAsset.keys_conflict` uses it, so a new asset whose location shares a key with an existing asset's is refused. `createAsset` refuses a `bucketExistingKey` with a reserved system folder or `vams.preparedDownloads` as any path segment (`is_reserved_existing_key`, read under the base prefix only) before any S3 read, refuses a chosen `assetId` equal to one of those names (`is_reserved_asset_id`; its derived location would be that folder) before any table read, and bucket sync skips `vams.preparedDownloads/` keys with the reserved folders, so no asset is created over system data. Known follow-up, not on these rules yet: the search file indexer (`osFileIndexer`), the vector indexer (`vectorIndexer`), the Garnet connector (`garnetDataIndexFile`), the Physna connectors (`physnaFileSync`, `physnaAssetSync`) and `s3PathPatterns.join_asset_location_key` still treat a single-file key as a prefix. Tests: `tests/common/test_assetLocations.py` and the `test_*single_file*` suites under `tests/handlers/`.

**Read the location index (`AssetLocationGSI`) only once `index_ready(asset_table_name)` is True.** Asset rows carry `locationBucket` and `locationKey`, written at create through `location_attributes()`; every whole-row writer passes the row through `fill_location_attributes(row, bucket_name)`, which keeps them or gives them to a row that lacks them (`tests/handlers/assets/test_asset_row_location_attributes.py`). Existing rows get them from the v2.6 to v2.7 migration step `assetLocationIndex`, which writes the completion marker (`<VAMS_RESOURCE_PARAM_PREFIX>/dataMigrations/assetLocationIndex`, naming the asset table) last; the marker means every row whose location holds keys is indexed (a registration-root row included). `index_ready()` reads it with `common.ssmParameters.read_parameter_value()` (bounded, uncached) and caches its answer per table for 300 s. A throttled or timed-out read is not cached: the container keeps the last answer it read and reads again once the back-off window passes. Until the marker exists, keep the logic that does not use the index (the `BucketIdGSI` ownership walk in `createAsset.py` stays for that reason), and do the same for a key with more than `MAX_CANDIDATE_LOCATIONS` (64) candidates (a folder location more than 32 folder levels deep, or a file key of more than 32 path segments), which `resolve_owner` answers `TOO_DEEP` and `find_conflicts` refuses. An index hit counts at any time, an archived owner's included (bucket sync restores the asset and records the file before readiness as after); only a miss waits for readiness. Full rule: `backend/CLAUDE.md`.

**A bucket registration is identified by its `bucketId` (`common/bucketRegistrations.py`).** The bucket name is used only to hand the bucket to a pipeline, in registration checks, and for S3 object reads, writes, listings and owner lookups. The deploy-time custom resource never deletes a row and writes only the attributes it owns (merge, not replace), with `source` `static`, `defaultSyncDatabaseId` and `bucketKmsKeyArn`; it never touches a `source` `runtime` row, and it fails the deployment when a configured prefix overlaps a stored row of the same bucket that the configuration does not include. It matches a registration on its bucket name and its prefix with one trailing `/`, pages its scan, marks a registration that left the configuration `retired` (with `isDefault` false), and keeps both rows an earlier release wrote for one registration, the one assets reference answering lookups and the other naming it in `duplicateOfBucketId`. Lookups by bucket name leave retired rows out and treat a duplicate and its primary as one registration (`active_registrations`, `primary_registrations`, `same_registration`); `resolve_default_bucket` counts flagged registrations by `bucketId`. `registration_state` gives a row's state, `find_registration` the registration of an object (longest prefix), and bucket sync reads its fallback database from the row. The `bucket` permission object type (`bucketId`, `bucketName`, `bucketRegion`, `source`) is checked only on `GET /buckets` rows and on the bucket a database is put on or moved to. Forwarded bucket-sync messages carry `ASSET_BUCKET_ID`, which consumers pass to `attribute_object(registration_bucket_id=...)`; the large-file queue message carries `bucketId`/`sourceBucketId` and the consumer checks them. Full rule: `backend/CLAUDE.md`.

**A run-time registered bucket's file events reach every consumer in the configured path's envelope (#1735).** A run-time bucket's change reaches bucket sync as its EventBridge event; `common/s3EventBridge.normalize_sqs_event` rewrites the body into the configured path's SNS `Notification` (`sns_notification`, also used for the folder-import pages) before anything reads the batch, so the file indexer topic message is the same for both kinds of bucket and no consumer (search, vector, compliance, Garnet, Physna, the `asset.file.uploaded` dispatcher) needs to know how a bucket was registered. Consumers read only `Type` and `Message` of the envelope. A new consumer gets a parity test that feeds both paths' messages, built by running bucket sync (`tests/handlers/indexing/runtimeBucketMessages.py`), through its own handler; `test_runtime_bucket_indexer_messages.py` fails when a subscriber has none. A body a consumer cannot read is logged once with its shape (`indexerEvents.body_shape`, key names only) and counted (`indexerEvents.UnreadableMessages`, metric `UnreadableIndexerMessages`, namespace `VAMS/Indexing`, dimensions `Deployment` and `Consumer`), never dropped silently.

**Add-on lane of the run-time bucket access (#3315).** `common/addonBucketAccess.py` builds the statements an add-on contributes to the generated bucket and key policy from the `addonContributions` member of `RUNTIME_BUCKET_ACCESS_POLICY_CONTEXT` (built from `infra/common/addonRuntimeBucketAccess.ts`, empty on development). A contribution is data (id, a `vams:assetBuckets<Name>` tag key, object, bucket and key statements); the code applies core's principal conditions, an action allow list and the registration's prefix plus a literal-folder suffix, puts the `s3:x-amz-acl` condition only on `s3:PutObject` and `s3:PutObjectAcl` statements, and refuses any other value. Check 12 warns about a missing contributed statement only while the add-on is on. Pinned by `tests/common/test_addonBucketAccess.py`.

**Run-time registrations decide databases too (#1735).** Turning `autoCreateDatabases` on (register, revive, update to true) needs Tier 2 `database` `POST` on `{"databaseId": ""}` (any new database; `MSG_AUTO_CREATE_DATABASES_DENIED` otherwise). `defaultSyncDatabaseId` is (1) a readable database whose `defaultBucketId` is the registration (`GET` plus an asset `PUT` there), (2) a name of no readable database: the base of `generated_fallback_database_id(id, bucketName, prefix)` (`<id>-<8 hex>`, the one rule bucket sync shares), at most 54 characters, with the same `database` `POST`, or (3) a readable database on another bucket: 400 `MSG_FALLBACK_OTHER_BUCKET` naming the generated id. Missing and unreadable ids answer alike. Listings answer `defaultSyncDatabaseId` only to its readers (`database_reader`) and `bucketAccountId` null for run-time rows and the deployment account (`bucket_listing_fields`). `GET /buckets` scans on for a short page (`BUCKETS_FILL_MAX_SCANS` 10, `BUCKETS_FILL_MIN_REMAINING_MS` 10 s), each scan `max(pageSize, BUCKETS_FILL_SCAN_ROWS)` (100) rows; a page holds at most `pageSize` rows, with `NextToken` the key of the row that filled it (else the last scanned key). Bucket sync re-reads a cached active row older than `ACTIVE_ROW_CACHE_SECONDS` (5). Enabling while a run is going answers 409 `MSG_ENABLE_VALIDATION_RUNNING`. The validation run's states, check results (`pass`, `fail`, `warn`, `notRun`; only `fail` counts) and run-id pattern live once in `common/runtimeBucketEvents.py`. The rules reconcile rebuilds its rule names from `RUNTIME_BUCKET_RULES` (`ruleNameBase`, `pairs`, `regions`) with `rule_name`, the twin of the CDK's `runtimeBucketRuleNameFromBase`, and skips a request whose `requestedAt` is older than the last full rebuild's start. A registration `description` refuses control characters.

**Consumers of S3 records attribute a file with `common/fileAttribution.attribute_object`, never with the stamp alone.** A file belongs to the asset whose stored location contains it, in the same bucket. `attribute_object` answers in this order: the record's `vamsBinding` (only when its `bucketId` is a registration of the event's bucket, the row exists and its location `contains` the key); `resolve_owner`, always with `include_archived=True` so the deepest owner decides live or archived; and only while `index_ready()` is False, the stamp (`databaseid`/`assetid`, read lazily) and then the first folder under a registered prefix, with the same bucket and containment checks. A miss once the index is ready is final; `AMBIGUOUS` attributes nothing and logs at ERROR. A registration that cannot be read raises `RegistrationUnavailableError` so the caller retries the record. The file indexer, vector indexer, both reindex walks, the trigger dispatcher, the compliance trigger, Physna and Garnet attribute through it, and build keys from relative paths with `object_key_for`. `tests/common/test_stamp_metadata_readers.py` fails on a stamp read outside its reviewed list (mirrors `backend/CLAUDE.md`).

**Bucket sync never writes a directly written object; it tags the synced version.** The created-events handler makes no `CopyObject` or `PutObject` on the object an event names, so it keeps its version, ETag, LastModified, headers, storage class, tags and owner. Once a version is attributed, `common/vamsObjectTags.tag_synced_version` reads its tags (`GetObjectTagging` with the event's `VersionId`) and writes the merged set (`PutObjectTagging`) only when `VAMS:databaseId` or `VAMS:assetId` is missing or names another asset; customer tags are kept. A value S3 does not accept is written as `b64:` plus base64url, a value over 256 characters is left off, more than 10 tags or `AccessDenied` skips, and each skip emits `VamsTagsSkipped` (namespace `VAMS/BucketSync`, dimensions `Deployment` and `Reason`). A registration whose `tagSyncedObjects` is false gets no tag call; one without the field is tagged. The tags are for customers' tools: attribution, triggers, indexing and authorization never read them. The echo check (`is_vams_metadata_stamp_echo`) stays for copies still queued at upgrade.

**A folder's existing files are imported by bucket sync, from its own queue.** Files already in a folder when it becomes an asset's location raise no S3 event. An `init` marker in a first-level folder calls `import_folder`, and `createAsset` for a `bucketExistingKey` sends a `vamsImportRequest` with `start: true` to the registration's `syncCreatedQueueUrl` (`request_existing_files_import`), which `continue_import` handles. Both list the location's current versions and send them to the function's own created-events queue as `ObjectCreated:Put` records marked `vamsImport`. `process_imported_record` attributes such a record to that asset only when the registration, the row (read ConsistentRead) and its stored location agree and no deeper location of another asset holds the key. There is no auto-create, and imported files start no `fileUpload` workflow. `continue_import` trusts nothing in a request (`validate_import_request`), and a failed `init` import raises `RecordRedrive` so the marker's record is received again. The send grants are pinned by `infra/test/storage/bucketSyncFolderImport.test.ts`.

**A nested asset's files are not the containing asset's.** A key belongs to the deepest stored location that contains it, whatever the nested asset's database, and so does its viewer data. Viewer data is the data of the file it was written for (`{databaseId}/{file key}/preview/...`, `assetLocations.viewer_data_file_key`), so a file of the containing asset keeps its own data when an asset is stored in a folder named like it. An asset's file operations, listings, downloads, asset type, viewer data and workflow folder inputs leave out the keys of other assets' locations nested in its own: read them with `fileAttribution.nested_locations_of_asset(...)` (`destructive=True` for asset archive, unarchive and permanent delete, and file or folder delete, archive and move) or, for the asset type, `nested_locations_for_asset_type(...)`, and apply `NestedLocations` (`holder`, `holds`, `keep`, `keep_aux`). A destructive lookup also counts another live asset at exactly the same location like a nested one, so its keys and every version of them are left alone (`SHARED_PATH_REFUSAL` for a file operation), and a write into such a location (upload, workflow output, folder, copy, revert, unarchive, primary file) is refused before anything is written (`SHARED_LOCATION_WRITE_REFUSAL`, through `include_shared=True`). An archived asset is not unarchived (API or bucket-sync restore) while another live asset is stored at exactly its location (`unarchive_conflicts`); a nested pair is unarchived as usual. A function whose code reads `AssetLocationGSI` needs `dynamodb:Query` on `<asset table>/index/AssetLocationGSI`; `infra/test/storage/assetLocationIndexReaderGrants.test.ts` finds the readers from the backend source and fails on a role without it. Bucket sync files a key under the deepest stored location that contains it: its first-folder fast path counts only when no nested location (live or archived) and no other live asset at the same location holds the key (`held_by_another_location`), and the location index otherwise names the owner, archived rows included. A key no location holds whose first folder is the id of an asset of the target database stored elsewhere (live or archived) is rejected (`assetIdInUse`), never auto-created as a second asset with that id in that database; `create_new_asset` refuses such an id too, and an asset with the id in another database or bucket does not stop the create. A pipeline that lists a folder input skips the keys under the entry's `excludeLocations`, which every step's manifest carries (the interim step recomputes it from the input rows with `folder_input_exclude_locations`); code that rebuilds manifest entries between steps keeps it. Every step's manifest also carries `assetNestedLocations` (`fileAttribution.manifest_asset_nested_locations`: the nested locations of each input asset root, `locations` None when the index is not ready, cannot be read or would pass `MAX_MANIFEST_NESTED_LOCATIONS` (that root and every later one; the roots are read `LOOKUP_POOL_SIZE` at a time and no later batch is read once the bound is passed), which the Cosmos 3 and Cosmos Transfer control-path checks apply and refuse on None); a pipeline that reads a file of the run's asset named by a run setting (the Cosmos control paths) refuses a key they hold and refuses on None. Every step's manifest also carries `inputAssets` (`executionRecords.manifest_input_assets`: each input asset's name, `isDistributable` and `quarantineBlocked`, None for a value that could not be read), so a pipeline reads no VAMS table; the interim step reads each input asset's record by key for it. A new module that reads `assetLocation` and lists or resolves keys either does the same or is reviewed in `tests/common/test_nested_location_sites.py`. Responses never name the other asset. The asset export and the compliance evaluation apply the same rule, and `createAsset` refuses a `bucketExistingKey` that shares a key with an asset of the same database in another bucket (the auxiliary key has no bucket in it). Full rule: `backend/CLAUDE.md`.

**A new or unarchived location is checked against the database's other buckets for an overlapping auxiliary base (#2355).** The auxiliary bucket keeps the preview and viewer data of every asset bucket under `{databaseId}/{file key}/`, with no bucket in the key, so assets of one database in different buckets whose locations overlap would read and delete each other's auxiliary data (a database moved to another registration, then an asset created on a key the old bucket's asset still holds). `assetLocations.aux_bases_overlap(a, b)` is the predicate (the base of a location is `normalize(location).strip('/') + '/'`; two overlap when one starts with the other: equal, nested, a folder over a single file, a single file against a folder of its own name; `x/` and `x.bak/` do not). `common/auxBaseCollisions.assert_no_cross_bucket_aux_overlap(asset_table, buckets_table, asset_table_name, database_id, bucket_name, location, include_archived=True)` reads the location index of every OTHER registered bucket name with `assetLocations.first_aux_overlap(table, bucket, location, accept)`: one exact lookup per candidate location (the location and the folders and single files above it, each read to the end), then every row under the location's base `B/` in key order, `AUX_OVERLAP_PAGE_SIZE` (1000) rows a page and at most `AUX_OVERLAP_MAX_PAGES` (5) pages, until a row of the same database turns up. So a row of another database, or an archived row an unarchive does not count, never hides one behind it; `find_conflicts` reads only the first row under a location, which is enough within one bucket, where every asset there conflicts, and not here. `#deleted` rows count for a create (an archived asset keeps its auxiliary data and can be unarchived) and not for an unarchive or bucket sync's restore: two overlapping archived assets come only from data older than the check, which the report below lists, and once one is live an unarchive of the other is refused. The asset being unarchived is never its own holder, since its own bucket is not read. A match raises `AssetLocationInUseError` (400, `reason=sharedAuxiliaryData`; the message never names the holder or its bucket, `owner` goes to the log). Cost per other bucket name: one exact query per candidate (about two per folder level), plus one walk query when its first page settles it and five at most (pages of up to 1,000 rows, fewer when keys are long). The check is skipped before `index_ready()`. A bucket it cannot settle (five walk pages with no holder and more to follow, or a location with more than `MAX_CANDIDATE_LOCATIONS` candidates) refuses a create with `AUX_OVERLAP_UNCHECKED_MESSAGE` ("This storage location cannot be checked against the other storage buckets. Choose a narrower or shallower location.", the same `AssetLocationInUseError` and `reason`), and an unarchive or restore skips that bucket with a warning and checks the others. Every path that creates a location or makes one live again calls it before any write: both branches of `createAsset` (the `bucketExistingKey` text and the derived-folder text; bucket sync's auto-create goes through `create_asset` and counts the refusal as `AutoCreateRefused` with `Reason=sharedAuxiliaryData`), the API unarchive (`assetService.unarchive_asset`) and bucket sync's restore of an archived asset (rejected-record queue, `archivedOwnerLocationInUse`). `tests/common/test_aux_key_writers.py` fails when a new function that writes an `assetLocation` or restores an archived asset does not call it. Pairs that already exist are listed by the read-only migration step `auxBaseCollisionsReport` (`infra/deploymentDataMigration/v2.6_to_v2.7/upgrade/aux_base_collisions_report.py`, which carries its own copy of the predicate; `tests/common/test_aux_base_collisions.py` compares it with the backend's). The auxiliary key shape is unchanged; a new writer of a location in a later release must call the check. Accepted residuals: the auxiliary key exists per file key, so two assets in different buckets that each hold a file at the same preview-shaped key (`*.previewFile.*`) could share that one key's auxiliary data, and only when a pipeline is run on that file by an explicit input pick (folder enumeration skips `*.previewFile.*` in `executeWorkflow.py`). Locations are compared as the literal key, as the auxiliary key builders keep slashes inside a key (`a//b/` and `a/b/` are different keys); repeated slashes are not collapsed.

**An auto-create refused for an overlapping location is not an error.** `createAsset` raises `models.common.AssetLocationInUseError` (a `VAMSGeneralErrorResponse` carrying `owner`, the asset that holds the location) from its ownership checks and logs the refusal once at WARNING. Bucket sync lets it through `create_new_asset`, logs it at INFO, counts it in `AutoCreateRefused` (namespace `VAMS/BucketSync`, dimensions `Deployment` and `Reason`) and forwards the record. ERROR stays for the rejected-record queue cases (an ambiguous location, an archived owner's location in use, an asset id in use, a send that fails). An auto-create never reuses an id its target database holds, live or archived (`create_new_asset` reads that database's two partitions); bucket sync rejects that record (`assetIdInUse`). An asset with the id in another database does not stop the create. Tests: `tests/handlers/indexing/test_sqsBucketSync_asset_id_in_use.py`.

**An auto-created asset's ID is its folder name; its name is derived to the name rule.** The asset ID rule (`filename_pattern`) admits commas, apostrophes and non-ASCII letters that the name rule (`object_name_pattern`) refuses, so bucket sync never uses the folder name as the name unchecked: `auto_created_asset_name` replaces each character `object_name_regex` refuses with `_`, one for one (`site,a` is named `site_a`), and `auto_created_asset_description` cuts `Auto-created asset for {id}` to the 256-character description limit. The bucket-sync cache entry carries the same name. A folder whose name breaks the ID rule gets no asset (`Asset ID ... is not valid`, logged at INFO). Tests: `tests/handlers/indexing/test_sqsBucketSync_auto_created_asset_name.py`.

**A registration that left the configuration is `disconnected`, and an asset on it answers 409 (#1769, #1907).** `bucketRegistrations.registration_state` reports a row stored `retired: true` as `disconnected` (`STATE_DISCONNECTED`; `STATE_RETIRED` stays as an alias); the stored attribute is unchanged and a 2.6.x row with neither field is active. `require_connected(row)` raises `BucketNotConnectedError` (`models.common`, a `VAMSGeneralErrorResponse` with `status_code` 409 and the fixed message `BUCKET_NOT_CONNECTED_MESSAGE`) for a row that is not active, a run-time row that is pending or disabled included; a missing row is left to the caller's own not-found answer. **Every handler that resolves an asset's bucket for S3 work calls it after authorization** (the bucket lookup copies in `assetService`, `assetFiles`, `assetVersions`, `uploadFile`, `downloadAsset`, `streamAsset`, `assetExportService`, `createAsset`, `zipDownloadService`, `metadataService` and the workflow execute and output step), never before it, so a caller who may not use the asset gets the usual 403 or 404. A lookup copy re-raises `BucketNotConnectedError` ahead of its catch-all, a request handler answers it with `bucket_not_connected_error(error, event)` (one 409, the message only) ahead of its `VAMSGeneralErrorResponse` branch, and a caller that turns a lookup failure into a fallback (a workflow input check that reports "missing", a listing that blanks the bucket name) re-raises it first. The record-only answers do not call it: the asset get and list (`get_default_bucket_details(..., allow_disconnected=True)`) report `bucketStatus` (`active` or `disconnected`, `bucket_status(row)`) from the row they already read, and so do the database get and list, which also answer `bucketLayout` (`layout_of` on the same row: the registration's folder layout, `{assetId}` for a row that stores none, `null` when no row answers; `tests/handlers/databases/test_databaseService_bucket_layout.py`). `GET /buckets` lists active rows; `showDisconnected=true` adds the disconnected ones, still under the per-row `bucket` GET check. A new handler that reads an asset's bucket row calls `require_connected` and maps the error; the web only hides controls from the `bucketStatus` the API returned. Reconnect is a configuration edit (the same bucket and prefix, which keeps the `bucketId`); `bucketsAndAssetLifecycleReport` of the v2.6 to v2.7 migration lists the disconnected registrations.

**Per-registration asset layouts (`assetLayout`, #1979).** A registration row's `assetLayout` is `{assetId}` or `{databaseId}/{assetId}`; `common/assetLocations.layout_of(row)` reads it, and a row without it (every registration from before 2.7.0) is `{assetId}`. The custom resource writes it only on a row it creates (`if_not_exists`, stored wins) with `layoutExplicit`, keeps a stored one, stamps `{assetId}` on a row without one, and reports a configured layout that differs from the stored one in `LayoutWarnings` (stack output `AssetBucketLayoutWarnings`); `autoCreateAssets` (missing means true) and `autoCreateDatabases` (missing means false) follow the configuration on each deploy. The layout only derives the location of a new asset and attributes a key no stored location holds: the location index stays the only authority on which asset owns a key. One place composes asset keys from ids: `derive_location(registration, database_id, asset_id)` (`{prefix}{databaseId}/{assetId}/` on the database layout, which refuses an empty database id) and `derive_asset_preview_prefix` (`{prefix}previews/{databaseId}/{assetId}/` there); `parse_layout(registration, key)` reads the ids a key names. The bucket details a handler builds from a row carry the layout (`layout_fields(row)`). `tests/common/test_asset_key_composition.py` fails on any handler that joins a prefix and an asset id itself. On a `{databaseId}/{assetId}` registration two databases may each hold an asset with one id, so no reader goes from an asset id alone to the first matching row there: bucket sync's fast path (`lookup_asset_in_database`, by key, this registration, containment), `fileAttribution`'s step before the index is ready (`_from_layout_key`), the reindex walks (`fileEnumeration._ref_by_layout`, `crReindexer._process_bucket(asset_layout=...)`) and the file indexer's permanent-delete fallback (`permanent_delete_by_layout`) read the asset by the key's first two folders. For a key no stored location holds, bucket sync applies the database rules (`folder_database`): a database assigned to the registration gets the asset at the folder the key names; one assigned to another registration, an archived one, an invalid id or a reserved name in a letter case other than lowercase go to the rejected-record queue (`databaseOnOtherBucket`, `archivedDatabase`, `invalidDatabaseId`, `reservedDatabaseId`; a lowercase reserved name is VAMS system data, skipped by `_is_system_key` before attribution); a missing one is created on the registration with `autoCreateDatabases` (`databaseSync` system audit action) or the asset goes in the registration's fallback database (`get_or_create_fallback_database`, never the `{assetId}` rule's one assigned database) with `bucketExistingKey` at the real folder. A registration row that cannot be read redrives the record (`registration_row` raises `RecordRedrive`). With `autoCreateAssets: false` nothing is created for a key no asset holds (`Unattributed` metric). Database update refuses a database whose id is a reserved folder name moving onto a `{databaseId}/{assetId}` registration (`database_id_reserved_on`, `RESERVED_DATABASE_ID_MESSAGE`, 400 after authorization). Tests: `tests/common/test_asset_layouts.py`, `tests/common/test_layout_lookups.py`, `tests/handlers/indexing/test_sqsBucketSync_layouts.py`, `tests/handlers/databases/test_database_reserved_name_layout.py`, `infra/test/storage/populateS3AssetBucketsTableLayout.test.ts`.

**One base-prefix normalizer.** A registration's `baseAssetsPrefix` (`assets`, `assets/`, `/assets/`, or `/` and `''` for the root) is normalized only by `common.assetLocations.normalize_base_prefix` (trailing `/`, no leading `/`, `''` for the root); `derive_location` (per the registration's layout) and `legacy_location_in_key` use it, and module helpers that keep their own name delegate to it. `tests/common/test_base_prefix_normalizer_guard.py` fails on any read of `baseAssetsPrefix` that is neither passed to the normalizer nor assigned to a name the same function normalizes, unless it is in its reviewed list with the reason. The v2.6 to v2.7 migration scripts import no backend code and carry copies of the location helpers (`normalize_location`, `normalize_base_prefix`, `contains`, `relative_path_in`, `object_key_for_path`, `locations_share_key`, `candidate_locations`, `vector_key_path`); `tests/common/test_migration_helper_parity.py` compares each copy with the backend function over a fixed and a seeded corpus, so a change here that does not reach a copy fails there.

**Presigned GETs pass through `presigned_get_object_params()`.** Every presigned `get_object` URL those four surfaces mint passes its `Params` through `common.s3` `presigned_get_object_params()`. For a key ending in `.svg` (any case) it signs `ResponseContentType=image/svg+xml` and `ResponseContentDisposition=attachment`. An SVG is stored as `application/octet-stream`, a browser `<img>` renders it only as `image/svg+xml`, and the attachment disposition keeps a directly opened link a download so no SVG script runs at the bucket origin (#1201). Never sign an SVG inline. The download URLs (`downloadAsset`'s single-file, bulk and prefix URLs, and the export's file URLs) also pass `attachment=True`, which signs an attachment disposition for every key, so a browser saves the file whatever type or disposition the object was stored with (#2026). It names the key's final segment (RFC 6266 `filename` fallback plus RFC 8187 `filename*`), except for a folder key or a name whose value, as signed into the URL query, would pass `ATTACHMENT_DISPOSITION_MAX_LENGTH` (640), which get a bare `attachment`. The bound caps what the disposition adds to each URL (at most about 670 bytes, about 0.9 MB over a full 1,500-URL bulk response); it does not bound the response, and the bulk route has no response-size guard. The stream routes and the asset preview URL never pass it, because the viewers render from them; every other key on those URLs is signed unchanged. `tests/handlers/assets/test_presigned_svg_response_overrides.py` and `tests/handlers/assets/test_presigned_download_attachment.py` pin each path.

**Every path that writes an object under a new name checks that name first.** Upload initialize and completion (`uploadFile.py`) and the move, rename and copy destination (`assetFiles.py` `move_file` / `copy_file`) call `validateUnallowedFileExtensionAndContentType` on the key before any S3 write. A new write path gets the same check.

**A multipart file completed with no parts is cancelled.** `complete_upload` (`uploadFile.py`) aborts that file's multipart upload, stores nothing and reports the file with `success=False`; `sqsUploadFileLarge.py` `complete_multipart_upload_for_large_file` does the same and returns `False`. Only a file initialized as `zero-byte` completes with an empty `parts` list.

**S3 object metadata values are encoded on write and decoded on read (#2578).** S3 user metadata must be ASCII, and botocore refuses a non-ASCII `Metadata` value before sending the request, while an asset ID, a user ID, a file path and a primary type can hold other characters. Every writer passes its metadata through `common/s3MetadataKeys.encode_metadata` (`replace_metadata_copy_args`, `folder_marker_metadata` and `largeObjectCopy.build_job` do it for theirs): a non-ASCII value is sent as one RFC 2047 encoded word, `=?UTF-8?B?<base64>?=`, an ASCII value as it is. Amazon S3 decodes the word, stores the text and returns it in its own form: one `Q` word for a short value, several space-separated `B` words for a long one. So every reader of such a value reads it through `decode_metadata` / `decode_metadata_value`, which decode any run of well-formed `B` or `Q` words whose bytes are valid non-ASCII text, and a value already encoded in either form is sent again as one `B` word of its text. `user_metadata_size` measures the size as sent; a metadata refusal (`is_metadata_refusal`) answers 400 with `METADATA_REFUSED_MESSAGE`. Test a writer through a real botocore client with a local transport (`backend/tests/common/s3RealClient.py`), never a metadata stub, and feed a reader the form Amazon S3 returns (`s3_returned`), not the form VAMS sends. The v2.6 to v2.7 upgrade step `assetLocationFileToFolder` imports no backend code, so it carries its own copy of the two value functions for its move copies (the history backfill reads through it); `backend/tests/handlers/assets/test_asset_location_file_to_folder_non_ascii.py` checks the copy against these.

**Upload records expire on `expiresAt`.** `AssetUploadsStorageTable` has a DynamoDB TTL on `expiresAt` (epoch seconds, set by every writer: 7 days from upload initialize, 1 day for workflow-output records). TTL removes an expired record only some time after it expires, so `complete_upload` still refuses a record whose `expiresAt` has passed. A new writer to the table sets `expiresAt` as a Number.

### **Compliance Handler Environment Variables and Resource Keys**

Mirrors `backend/CLAUDE.md` "Common Environment Variables" (the compliance paragraph). Each variable is set only on the Lambdas named:

-   `EXECUTE_WORKFLOW_FUNCTION_NAME`: the evaluate-service, cascade-service and trigger Lambdas. `complianceEvaluationStore` reads it to launch a pipeline rule's workflow execution through a `lambdaCrossCall`.
-   `COMPLIANCE_TRIGGER_QUEUE_URL`: the trigger's own queue. On it the trigger holds an upload completion's record back with ChangeMessageVisibility until the completion is `UPLOAD_COMPLETION_SETTLE_SECONDS` old, so the requests of one multi-request upload are evaluated once; unset, completions are evaluated at once. It is also set on `complianceSchemaBindingService`, which queues an asset override's `{databaseId, assetId}` evaluation under `complianceAutoEval`, and on `complianceJobs`, which queues a database binding change's evaluations there, paced by the apply record's own counts of evaluations sent and taken, never by the queue's approximate message count; unset, nothing is queued.
-   `COMPLIANCE_JOB_QUEUE_URL`: the compliance job queue. `databaseService` queues a delete's `moveDeletedDatabaseCompliance` message, `complianceSchemaBindingService` a binding change's first `applyDatabaseBinding` message, and `complianceJobs` each continuation. `complianceTrigger` does not have it: a job message found on its own queue is logged with one WARNING and dropped (`drop_job_message`).
-   `COMPLIANCE_JOB_DLQ_URL`: the job queue's dead-letter queue, from which a redrive resumes a move. `complianceJobs` puts a move stopped at its run limit there, and `databaseService` a delete's move message the job queue did not take.
-   `COMPLIANCE_QUARANTINE_BLOCKS_DOWNLOAD`: seven Lambdas, set from `app.compliance.quarantineBlocksDownload`. They are the five asset download Lambdas (`downloadAsset`, `streamAsset`, `assetExportService`, `streamAuxiliaryPreviewAsset`, `zipDownloadService`), `assetFiles`, which checks a file copy to another asset or database, and `executeWorkflow`, which checks the input files of a run a caller starts or re-runs (a `SYSTEM_USER` cross-call is not checked). The shared `common/compliance/quarantineGuard.py` reads it, resolves the compliance asset-state table only when it is `true`, and the handlers call its `check_quarantine_block()` only after Tier-1 and Tier-2 authorization.
-   `ORCHESTRATION_BUS_ARN` and `ORCHESTRATION_EVENT_SOURCE_PREFIX`: set on the workflow Lambdas by `workflowFunctions.ts`. `sfn/processWorkflowExecutionOutput`, `sfn/handleExecutionError` and `executionService` publish the `workflow.execution.completed` event only when both are set.
-   No table-name variables: every compliance table resolves through SSM (`ResourceKeys.COMPLIANCE_*_STORAGE_TABLE`; legacy override `COMPLIANCE_*_STORAGE_TABLE_NAME`), and the workflow callback resolves its output locations from the V2 execution records rather than a bucket variable.

A compliance pipeline rule that names a system record is refused after the run-rights check ("A stored reference that the system later acts on is authorized when it is saved"): `system_pipeline_rule_refused` answers `400` with `systemRecords.SYSTEM_RECORD_PIPELINE_RULE_MESSAGE` and `ruleName` for a new or changed rule whose workflow, own pipeline or a pipeline its workflow runs is a system record (`systemRecords.names_system_record`), for every caller including `SYSTEM_USER`. `complianceEvaluationStore` never launches such a rule from a schema stored before the check: the result is an error with the same message, and a waiting one is closed.

### **AWS Client Configuration Pattern**

```python
# Standard AWS client configuration with retry
retry_config = Config(
    retries={
        'max_attempts': 5,
        'mode': 'adaptive'
    }
)

dynamodb = boto3.resource('dynamodb', config=retry_config)
s3 = boto3.client('s3', config=retry_config)
sns = boto3.client('sns', config=retry_config)
```

A client that is bounded instead (shorter timeouts, fewer attempts, or none) is a recorded departure, listed with its reason in `DELIBERATE_DEPARTURES` in `tests/common/test_shared_client_retry_config.py` and beside the client: for example `common/resourceNames.py`'s `sweep_client_config`, whose sweep runs during Lambda init and retries under its own budget.

### **Authorization Check Pattern**

```python
# Standard authorization check pattern (single resource)
if resource:
    resource.update({"object__type": "[objectType]"})
    # Fail closed: an empty token list means no authenticated identity, so deny rather
    # than fall through. Never gate the enforce inside `if len(tokens) > 0` without an
    # else that denies — that silently skips authorization when tokens are empty.
    # (List-filtering handlers are the exception: they append only when enforce passes,
    # so an empty token list yields an empty result set, which is already fail-closed.)
    if len(claims_and_roles["tokens"]) == 0:
        return authorization_error()
    casbin_enforcer = CasbinEnforcer(claims_and_roles)
    if not casbin_enforcer.enforce(resource, "[ACTION]"):
        return authorization_error()
```

### **Audit Logging Pattern**

Write audit records only through the `log_*` functions in `customLogging/auditLogging.py`; never build a record string in a handler. A record is one line: the bracketed prefix (`[ACTIONS][type: <secondary type>] [user: <id>] [roles: [...]] [mfaEnabled: <bool>]`), the JSON payload, then the ` --- [event: <masked request echo>]` suffix.

-   **Prefix values are encoded.** Every value placed inside a `[...]` segment passes through `_encode_prefix_value` (the roles list through `_encode_roles`, the leading segments through `_event_type`): `[`, `]`, `\`, CR, LF, every other C0/C1 control and the bidirectional and zero-width characters are written as `\uXXXX`. A value made of the characters `userid_pattern` admits is written unchanged. A record that needs an extra segment (the permission-check probe marker) gets a formatter in `auditLogging.py` (`format_authorization_denial_record`) rather than an f-string at the call site.
-   **Payload and echo are single-line ASCII JSON** (`json.dumps(..., ensure_ascii=True, default=str)`), so a value JSON cannot encode is written as its string form instead of dropping the record.
-   **The echo is masked by key name.** `mask_sensitive_data` redacts `CORE_LOG_SENSITIVE_KEYS` (`common/constants.py`) plus the add-on and fork lanes, whole-name and case-insensitive, in `headers` and `multiValueHeaders` alike: `authorization`, `cookie`, `set-cookie`, `x-api-key`, `proxy-authorization`, `x-amz-security-token`, `x-vams-origin-verify`, `vams:originVerifyDigest`, the token/credential fields and the credential field names `password`, `secret`, `clientSecret`, `client_secret`, `accessToken`, `access_token`, `refreshToken`, `refresh_token`, `privateKey`, `private_key` (`passwordPolicy`, `secretArn` and other names that merely contain the word stay readable). A new header or field that carries a credential is added there in the same change.
-   **An entry is never silently dropped.** A write path that cannot deliver an entry calls `report_undelivered_audit_records(log_type, reason, records)`, which writes each entry to the function's own log as an `auditFallback` JSON line and emits the `VAMS/Audit` `AuditWriteFailures` embedded metric (dimension `AuditLogType`). A write still running at its deadline is counted in `AuditWriteUnconfirmed` instead, since it may still land; when it ends, a failed write reports itself as a failure and a landed one adds an `auditLateDelivery` line and `AuditWriteLateDeliveries`. It never raises, adds nothing to the success path and needs no new IAM.
-   **Audit log groups are one registry.** `common/auditLogGroups.py` holds an `AuditLogGroup` descriptor per audit log group (core, `ADDON_AUDIT_LOG_GROUPS`, optional fork `CUSTOM_AUDIT_LOG_GROUPS`); a repeated key or prefix, or a `resource_key_name` on none of `ResourceKeys`, `AddonResourceKeys` and `CustomResourceKeys`, raises `AuditLogGroupConfigurationError` at import (fail closed: a skipped group would be unaudited). The writer's group constants (`_AUDIT_LOG_GROUP_KEYS`, `_GROUP_LABELS`, `AUDIT_GROUPS`) derive from it, and the audit search library (`common/auditSearch/`) reads it: `queryBuilder` validates a request into enumerated filters and builds the Logs Insights query (no query text from the caller; only escaped safe literals reach it), `containsFilter` validates the `contains` terms (matched by case-folded `str.find`, never as a pattern), `parsers/` read a record by `auditVersion` without raising, `recordMatcher` rechecks every filter on the parsed, redacted row and returns the matching rows only (never a count of dropped rows, which would let a caller probe hidden fields; do not derive one into a response, header or metric), and `redaction` and `exportEncoding` redact, bound, encode and CSV-escape what is returned. The library calls no AWS service. Free text a handler records in `request_parameters` or `details` beyond the `searchText` key is hidden on read by the key lists in `redaction.py` (`SEARCH_TEXT_KEYS`, `READ_TEXT_KEYS`). Adding a group is a descriptor, its `ResourceKeys` entry and the CDK log group ("Add an Audit Group" in `docs/developer/audit-logging.md`); `tests/common/auditSearch/test_audit_search_registry_contract.py` fails for a group without a parser, label, valid key or log group. Claude Code counterpart: `backend/CLAUDE.md` "Audit log groups and the audit search library".
-   **Audit log search has a switch (default on).** `app.auditLogging.search.enabled` deploys or omits the `/audit` routes, `auditLogService` and its table (off in the EU Sovereign template: no CloudWatch Logs Insights there). The routes carry `ApiRoute.addon_feature=CORE_FEATURE_AUDIT_LOG_SEARCH` (`"AUDITLOGSEARCH"`) and the core stack adds it to `ADDON_FEATURES_ENABLED` when on, so `get_public_api_routes()` (the route listing, the allowed-route check and its denial audit) leaves them out when off. Recording, the `auditLog` object type and the admin's seeded constraint do not depend on it.
-   **Natural-language search has a switch too.** `POST /search/nlp` is registered only with `app.vectorSearch.enabled` (a capability of the system GenAI metadata pipeline), so `API_SEARCH_NLP` carries `ApiRoute.addon_feature=CORE_FEATURE_VECTOR_SEARCH` (`"VECTORSEARCH"`) and the core stack adds it to `ADDON_FEATURES_ENABLED` when on; the listings leave the route out when off. Keyword search carries no switch.
-   **Every route-method is in the audit action registry.** `common/auditActions.py` (core; add-on lane `common/addonAuditActions.py`, fork lane `custom/customAuditActions.py`, merged core, add-on, custom) maps each route-method of `ALL_API_ROUTES` to an `AuditSpec` (action, group, entity type, kind, legacy type) or names why it records none in `AUDIT_EXEMPT`. A new route gets its entry in the same change; `tests/common/test_audit_registry.py` fails on a route-method that has neither, on a literal type a handler passes to `log_actions`/`log_auth_changes`/`log_auth_other`/`log_action` that the registry does not know, and on a registered action that no handler records.
-   **Record an action with `log_action` after the write succeeds** (`workflowService.py` is the reference placement): `log_action(event, "assetUpdate", database_id=..., asset_id=..., changes={field: new value}, previous={field: prior value})`. A write records what it wrote or changed (`changes`, plus `previous` only when the handler already loaded the record: never read a record only to fill it); a read, search or download records what was asked (`request_parameters`: ids, filters, page size), never what was returned, and the text a caller typed into a search or text filter goes under the redacted `searchText` key through `search_text_parameters` (`common/auditSearchText.py`); `log_action` enforces this from the registry kind by dropping `changes` and `previous` for those kinds. A read or search may pass `item_count` (the number returned, never the items), which the single switch `AUDIT_READ_ITEM_COUNT` controls. A deployment turns successful read and search records off with `app.auditLogging.recordReads: false` (env `AUDIT_RECORD_READS`, absent = on); `log_action` applies it, so call sites never check it. Sizes and counts (`bytes`, `file_count`, `item_count`) come only from data the handler already holds. `outcome="failed"` with a generic `reason` (`notFound`, `validation`, `conflict`, `internal`) records an authorized attempt that failed; `outcome="denied"` goes to the authorization group. Never pass file content. Redaction (`SENSITIVE_KEYS`, `CONTENT_KEYS`) applies to every value section; a value over 2 KB is cut to its SHA-256 and a preview, and a whole record (prefix, payload and echo) is bounded to 32 KB, the echo cut first.
-   **The compliance handlers record every call.** The six compliance API handlers open the request audit context in `lambda_handler` and record their route's action in each dispatch branch once the service function answered: `log_action(event, "complianceSchemaCreate", **audit_outcome(response), ...)` from `common/compliance/routeAudit.py` (a 2xx is a success, a 403 a denial written to the authorization group, anything else a failure with a generic reason). A call the API-level check refuses, or that raises, records the route's own action (`log_action(event, **failure_outcome(status))`). A compliance write never records a schema body, and a write that creates something names it from the service's answer (`created_value`). A compliance request that works across databases records a denial for each database the caller may not act on, as the core listings do. The four compliance Lambdas that serve no API route (trigger, workflow callback, cascade executor, jobs) carry `@audited_handler` and record their system actions (`CORE_AUDIT_SYSTEM_ACTIONS` in `common/auditActions.py`) through a module `_record(action, ...)` helper. The default-schema seed (a CloudFormation custom resource) lives with them in `handlers/compliance/` and records `complianceSchemaSeed`. Claude Code counterpart: `backend/CLAUDE.md` "Action records and the registry".
-   **Enter the request audit context in every entrypoint**: decorate it with `@audited_handler` (or `with audit_request(event, context):`); `tests/common/test_audit_registry.py` fails on an entrypoint that does neither and is not in `AUDIT_ENTRYPOINT_EXEMPT`. The decorator records the route's action as failed (generic reason from the status code) for an error response the handler did not record, and nothing for a 401 or 403, so a handler records only its successes. An error answer that only asks the caller to try again, and that the caller always retries (executeWorkflow's 429 to a reindex launch waiting for a slot), is no outcome: the handler calls `skip_route_outcome(event)` before returning it and builds the answer without `general_error(..., event=event)`, so no audit group gets a record for it. Pass `log_action` the entrypoint's own event object and the action as a string literal (or through a helper that forwards it), and capture `previous` before setting the new values on the record you read. It resolves the actor (auth method, API key id, cross-call, on-behalf-of) and the request facts once, buffers successful action, auth change and auth other records and allowed authorization records (the route check from `enforceAPI`; inside a context authorization and auth records gain the request's contract keys, and authorization, error and auth records echo the short request) and writes them when the handler returns, one parallel write per group under a 1.5 s deadline with a pre-timeout flush; denials (authorization denials included), failures and errors are written at once. Outside a context every `log_*` function writes exactly as before. A record written from a worker thread is written at once, since the context belongs to the thread that opened it.

### **Response Model Conversion Pattern**

```python
# Standard response model conversion with fallback
try:
    response_model = [Domain]ResponseModel(**resource)
    return success(body=response_model.dict())
except ValidationError as v:
    logger.exception(f"Error converting to response model: {v}")
    return success(body={"message": resource})
```

### **Pagination Handling Pattern**

```python
# Standard pagination handling
try:
    request_model = parse(query_parameters, model=[Domain]ListRequestModel)
    query_params = {
        'maxItems': request_model.maxItems,
        'pageSize': request_model.pageSize,
        'startingToken': request_model.startingToken
    }
except ValidationError as v:
    logger.exception(f"Validation error in query parameters: {v}")
    validate_pagination_info(query_parameters)
    query_params = query_parameters
```

### **DynamoDB Query Pattern (for API responses)**

```python
# Standard DynamoDB query with proper pagination using LastEvaluatedKey
# NOTE: This pattern is for main API query results. For internal data fetching to construct
# larger query sets, use the regular paginator as larger datasets are required.

# Build query parameters
query_params_dict = {
    'TableName': table_name,
    'KeyConditionExpression': 'partitionKey = :pkValue',
    'ExpressionAttributeValues': {
        ':pkValue': {'S': partition_value}
    },
    'ScanIndexForward': False,
    'Limit': int(query_params['pageSize'])
}

# Add ExclusiveStartKey if startingToken provided (common.pagingToken; any other token is a 400)
if query_params.get('startingToken'):
    query_params_dict['ExclusiveStartKey'] = read_token(query_params['startingToken'])

# Single query call with pagination
response = dynamodb_client.query(**query_params_dict)

# Process items with authorization filtering
authorized_items = []
deserializer = TypeDeserializer()
for item in response.get('Items', []):
    # Deserialize the item
    deserialized_item = {k: deserializer.deserialize(v) for k, v in item.items()}

    # Add object type for Casbin enforcement
    deserialized_item.update({"object__type": "[objectType]"})

    if len(claims_and_roles["tokens"]) > 0:
        casbin_enforcer = CasbinEnforcer(claims_and_roles)
        if casbin_enforcer.enforce(deserialized_item, "GET"):
            authorized_items.append(deserialized_item)

# Build response with nextToken
result = {"Items": authorized_items}

# Return LastEvaluatedKey as nextToken if present (common.pagingToken)
if 'LastEvaluatedKey' in response:
    result["NextToken"] = issue_token(response['LastEvaluatedKey'])
```

### **DynamoDB Scan Pattern (for API responses)**

```python
# Standard DynamoDB scan with proper pagination using LastEvaluatedKey
# NOTE: This pattern is for main API scan results. For internal data fetching to construct
# larger query sets, use the regular paginator as larger datasets are required.

# Build scan parameters
scan_params = {
    'TableName': table_name,
    'Limit': int(query_params['pageSize'])
}

# Add filter if needed
if filter_expression:
    scan_params['ScanFilter'] = filter_expression

# Add ExclusiveStartKey if startingToken provided (common.pagingToken; any other token is a 400)
if query_params.get('startingToken'):
    scan_params['ExclusiveStartKey'] = read_token(query_params['startingToken'])

# Single scan call with pagination
response = dynamodb_client.scan(**scan_params)

# Process items with authorization filtering
authorized_items = []
deserializer = TypeDeserializer()
for item in response.get('Items', []):
    # Deserialize the item
    deserialized_item = {k: deserializer.deserialize(v) for k, v in item.items()}

    # Add object type for Casbin enforcement
    deserialized_item.update({"object__type": "[objectType]"})

    if len(claims_and_roles["tokens"]) > 0:
        casbin_enforcer = CasbinEnforcer(claims_and_roles)
        if casbin_enforcer.enforce(deserialized_item, "GET"):
            authorized_items.append(deserialized_item)

# Build response with nextToken
result = {"Items": authorized_items}

# Return LastEvaluatedKey as nextToken if present (common.pagingToken)
if 'LastEvaluatedKey' in response:
    result["NextToken"] = issue_token(response['LastEvaluatedKey'])
```

### **Internal Data Fetching Pattern (for constructing larger datasets)**

```python
# Pattern for internal data fetching where complete datasets are needed
# Use this when you need to fetch ALL items to construct response data, not for API pagination
# Examples: Getting bucket details for each database, fetching related metadata, etc.

# For Query operations - fetch all items
paginator = dynamodb.meta.client.get_paginator('query')
page_iterator = paginator.paginate(
    TableName=table_name,
    KeyConditionExpression=Key('partitionKey').eq(partition_value),
    ScanIndexForward=False
).build_full_result()

all_items = []
for item in page_iterator.get('Items', []):
    all_items.append(item)

# For Scan operations - fetch all items
paginator = dynamodb_client.get_paginator('scan')
page_iterator = paginator.paginate(
    TableName=table_name,
    ScanFilter=filter_expression
).build_full_result()

all_items = []
for item in page_iterator.get('Items', []):
    deserialized_item = {k: deserializer.deserialize(v) for k, v in item.items()}
    all_items.append(deserialized_item)

# For S3 operations - fetch all objects under prefix
paginator = s3_client.get_paginator('list_objects_v2')
all_objects = []
for page in paginator.paginate(Bucket=bucket, Prefix=prefix):
    if 'Contents' in page:
        for obj in page['Contents']:
            all_objects.append(obj)

# IMPORTANT: Only use this pattern when you genuinely need ALL items for internal processing.
# For API responses that return lists to users, always use the LastEvaluatedKey pattern above.
```

### **File Security**

Uploads must be validated against **both** `UNALLOWED_FILE_EXTENSION_LIST` (`.jar`, `.java`, `.com`, `.php`, `.reg`, `.pif`, `.bak`, `.dll`, `.exe`, `.nat`, `.cmd`, `.lnk`, `.docm`, `.dotm`, `.xlsm`, `.xltm`, `.xlam`, `.pptm`, `.potm`, `.ppsm`, `.ppam`, `.sldm`, `.vbs`, `.bat`) and `UNALLOWED_MIME_LIST` (Java archives, MS-executable, shell/PowerShell/VBScript, the macro-enabled Office types, etc.; the Word document type and `application/javascript` are not core entries, and a deployment that wants either refused adds it in a lane). Both lists are built in `common/constants.py` from the core lists plus the add-on (`common/addonConstants.py`) and fork (`custom/customConstants.py`) lanes, append-only; extend the core list there or a lane list, never bypass or remove an entry. Upload completion also calls `uploadHeaderIsExecutable(bucket, key)` (`common/s3.py`; `uploadFile.py` user and external paths, `sqsUploadFileLarge.py`), which reads the first 64 bytes of the staged object and refuses a DOS stub (`MZ`, e_lfanew in bytes 60-63) whose offset points inside the object to a `PE\0\0`, `NE`, `LE` or `LX` signature (an offset under 64 is checked in the bytes already read; a larger one with a second 4-byte ranged read), an ELF, Mach-O or Java class header with the reason `File content is an executable` (`UPLOAD_EXECUTABLE_REFUSAL`; scripts with `#!` are accepted; a read error is not an executable verdict: the user and external paths fail the file with `The uploaded file could not be read to check its content.` (`UPLOAD_HEADER_UNREADABLE_REFUSAL`) and keep the staged object (a completed multipart upload answers `NoSuchUpload`, so the file is uploaded again), and the >1 GiB queue consumer raises so SQS redelivers; the refusal reason reaches the upload result and a denied audit record on all three paths), because VAMS stores uploads as `application/octet-stream` and the MIME list never matches them; tests: `tests/common/test_s3_upload_executable_signature.py`, `tests/handlers/assets/test_upload_executable_header_paths.py`.

-   **One helper, case-insensitive.** `common/s3.py` `validateUnallowedFileExtensionAndContentType` applies both lists. The file extension and the media-type part of the content type (parameters such as `; charset=binary` stripped) are lower-cased before the membership test, so `.EXE` and `Application/X-Msdownload` are rejected like their lower-case forms.
-   **A refused upload is named by position, not by name.** Upload initialization (`uploadFile.py` `initialize_upload`, mirrored by `ingestAsset.py` `verify_files_can_initialize`) checks every file with `common/s3.py` `unallowedFileExtension`, which returns the blocklist entry a key matches (the list's own value, never text from the key) and which the validator uses for its extension half. `common/assetUploads.py` `unsupported_file_extension_refusal` builds the one refusal: a message naming the matched entries and the refused count, never a file name (Critical Rule 11), and the refused files' positions, which `POST /uploads` returns as `refusedFileIndexes` beside `message` in the `400` body (`models/common.py` `UnsupportedFileExtensionError`); `tests/handlers/assets/test_uploadFile_refused_extension_names.py` pins both.
-   **What the extension is.** Everything from the last dot of the key's final non-empty segment, read after every trailing dot and whitespace character is removed (`str.isspace`, so a non-ASCII space counts): `payload.exe.`, `payload.exe `, `.exe`, `..exe` and `payload.exe/` are all checked as `.exe`, while `.gitignore` is checked as `.gitignore` and stays allowed. Because the trailing `/` is ignored, a folder whose own name ends in a blocked extension (`builds.exe/`) is refused for prefix download.
-   **Every colon-separated piece is checked.** The segment is split on `:` and every piece of the name is checked against the list, each read after its own trailing dots and whitespace are removed and lower-cased. On NTFS a `:` opens a stream name, so `payload.exe::$DATA` and `payload.exe:evil` write `payload.exe`; a browser that cannot write `:` substitutes it and keeps the whole name, so `a:b.exe` lands as `a_b.exe`. Both shapes, and `x:payload.exe:evil`, are checked as `.exe`, while a `:` in an ordinary name (`notes:v2.txt`) is still accepted by the helper for an object already in a bucket.
-   **The request models refuse such names on the paths that CREATE a key.** `models/assetsV3.py` `validate_asset_file_path(..., new_object=True)` refuses a final path segment ending in a dot or whitespace for upload initialize/completion `relativeKey` and move/copy `destinationPath` (Windows drops that character on download, so `payload.exe.` would land as `payload.exe`). `new_object=True` also refuses a `:` anywhere in the value, on every created-key path including `CreateFolderRequestModel` (Windows forbids it in any path segment, so no legitimate name is lost). `file_only=True` additionally refuses a `relativeKey` ending in `/` on the three upload paths (a file key is never a folder; `CreateFolderRequestModel` keeps its own trailing-slash rule). The read paths (download `key`, file info, archive, move/copy `sourcePath`) set neither flag, so an object already stored under such a key stays reachable and a `:` stays accepted.
-   **Tests.** Keep every list entry lower-case and listed once: `tests/common/test_s3_blocklist_case_insensitive.py` fails on an entry of the merged lists that is not (a lane entry that is not is refused at import first). `tests/common/test_s3_blocklist_trailing_dot.py` and `tests/models/test_assetsV3_trailing_dot_write_paths.py` pin the basename rule and the write-path refusal, `tests/common/test_s3_blocklist_ads_suffix.py` and `tests/models/test_assetsV3_ads_suffix_write_paths.py` pin the per-piece `:` check and the created-key `:` refusal, and `tests/models/test_validate_asset_file_path_call_sites.py` fails on a `validate_asset_file_path` call whose field neither passes `new_object=True` nor is declared a read path.
-   **Move, rename and copy** (`handlers/assets/assetFiles.py` `move_file` / `copy_file`) run the same helper on the resolved destination key, with an empty content type, right after the key-length check and before any S3 call, and refuse a blocked name with a `400`; `tests/handlers/assets/test_assetFiles_destination_extension_check.py` pins it.

**Upload completion** (`handlers/assets/uploadFile.py` `complete_upload` / `complete_external_upload`) runs the name-level blocklist (and the preview-extension rule) on every object it creates, zero-byte and regular multipart alike, before anything is written, and accepts only the `relativeKey`s the initialize step recorded on the upload record (`AssetUploadTableModel.files`). A record without that attribute predates the binding and is completed with the blocklist checks but without the membership check, logged as a warning, until it expires. `complete_upload` also refuses an external (`isExternalUpload`) record outright, the mirror of the check `complete_external_upload` makes, so the one record class designed without the list cannot be completed by the route that skips membership. The cancelled no-parts multipart file and the `expiresAt` refusal are stated under "Resource Name and Environment Variable Loading Pattern" above.

**The external (workflow-output) completion runs once per upload id.** `claim_external_completion` moves the record from `initialized` to `processing` under a condition; the call that loses it runs nothing, and `answer_repeated_external_completion` answers with the first call's stored result (`completionStatusCode` + zlib-compressed `completionResult`, at most 200 KB), polling while the first still runs and answering 409 when it does not finish within the invocation or stored no result. The record is therefore KEPT once completed (`completed` / `completed_with_errors` / `processing_async`, or `failed` when the completion raised) until the TTL removes it; `complete_upload` still deletes its own records. The caller, `processWorkflowExecutionOutput.py`, sends at most `MAX_FILES_PER_UPLOAD_REQUEST` (1,000) files per call (`_completion_chunks`, a `.previewFile.` in the same call as its base file, one upload record per call) and invokes the completion and the metadata service through `invoke_client`: no botocore retry and a 910 s read timeout, above the invoked functions' 900 s timeout; only a `TooManyRequestsException` and a connection failure (`executeWorkflowInvoke.CONNECTION_ERRORS`: closed before any response, endpoint unreachable, connect timeout; #2949) are sent again, at most `CROSS_CALL_ATTEMPTS` attempts with a jittered backoff (`_cross_call_delay`, at most 1, 2 and 4 s) that never runs into the invocation's last `INVOCATION_SAFETY_MARGIN_MS`. Repeating a call a closed connection may have delivered is safe because the metadata service's write is idempotent (puts, and for `replace_all` deletes of unlisted keys) and the completion runs once per upload id. A `ConnectionClosedError` is sent again only when its attempt failed within `CROSS_CALL_CONNECT_TIMEOUT_SECONDS` (the fast drop of #2949), because a repeat of a long delivered completion waits for the first call's result and could run past the step's time; the last connection failure fails the write-back as before. One still throttled raises `CrossCallThrottled` (a subclass of `ResourceNameUnavailableError`, so every "callee did not start" arm releases its ledger claims and ends the attempt), which `THROTTLE_RETRIER` retries by its class name; the write-back is never recorded as failed for a throttle (#1857). A read timeout (it cannot come before this function's own 15-minute timeout) or a function error is still never repeated. The completion answers each written file's `versionId` (`FileCompletionResult.versionId`, from `copy_s3_object` via `landed_copy_version()`), which the step records as `assetFileVersionId` on the output row and the ledger row (a copy job's `destVersionId` at finalize); the read path (`_enrich_output_files_with_asset_versions`) joins version history only for a row that has none. `s3VersionId` stays the staging copy's, which the ledger and the attribution baseline compare (#1929). Do not route a RequestResponse cross-call through the retrying `client` (Event invokes only).

**The asynchronous >1GB completion** (`sqsUploadFileLarge.py`, on `LargeFileProcessingQueue`: batchSize 1, maxReceiveCount 3, a dead-letter queue) splits failures in two:

-   **A rejection no retry can change** (blocked type or preview extension, cancelled or S3-rejected multipart upload, upload ID mismatch, oversized preview) returns `False`: `process_large_file` aborts the multipart upload, deletes the staged object from its source bucket (`sourceBucketName`, else `bucketName`), writes a denied `log_file_upload` entry, and the message is consumed.
-   **Any other failure** (S3 5xx, throttling, a failed copy or read) is raised, `lambda_handler` re-raises after its loop, and SQS redelivers and finally dead-letters the message. The multipart upload and staged object are kept so a later receive can finish the file (a `NoSuchUpload` with the staged object present means an earlier receive completed it), and only the final receive (`ApproximateReceiveCount >= LARGE_FILE_MAX_RECEIVE_COUNT`) aborts the multipart upload. Keep `LARGE_FILE_MAX_RECEIVE_COUNT` equal to the queue's maxReceiveCount in `apiBuilder-nestedStack.ts`. Helpers on this path must raise rather than return `False` for a transient error.
-   **A duplicate delivery** (SQS is at-least-once) of a file an earlier receive stored finds the staged object gone. `is_large_file_already_stored` then checks the final object (`finalS3Key`) for this file's asset, database and change provenance and a `LastModified` no earlier than the message's `SentTimestamp`; on a match `LargeFileAlreadyProcessed` is raised and `lambda_handler` consumes the message with no cleanup and no audit entry. An older version at the same key, other provenance, or a missing `SentTimestamp` is not a match, so a vanished upload is still rejected and audited as denied.
-   **What a dead-letter redrive can recover:** a file whose multipart upload completed before the last receive (for example after a failed copy), from the kept staged object. It cannot finish a file whose multipart upload never completed, because the final receive aborted it, and that redrive is rejected (the file must be uploaded again).

Source: `backend/CLAUDE.md`, "File Security".

### **Choosing a File's `.previewFile.<ext>`**

A file can hold several `<file>.previewFile.<ext>` objects (a pipeline re-run in another format writes a `.png` beside an existing `.gif`; nothing deletes the other). Every path that attaches a file's preview goes through `select_newest_preview_file((key, lastModified, isArchived) …)` (`backend/backend/common/s3PathPatterns.py`): in `handlers/assets/assetFiles.py` the current listing, the version-snapshot listing in basic and detailed mode, and the single-file info that set `previewFile`, in `handlers/assets/assetExportService.py` the export's per-file preview path, and in `handlers/osVectorSearch/vectorIndexer.py` `find_preview_file_key`, the preview key a vector item carries. Natural-language search's OpenSearch step keeps the file index's preview key over the vector item's. A live preview beats an archived one, then the latest `lastModified` wins, ties keep key order. Do not pick "the first in key order" in a new path. Tests: `tests/handlers/assets/test_assetFiles_newest_preview.py`, `tests/handlers/assets/test_assetExportService_newest_preview.py`, `tests/handlers/osVectorSearch/test_vectorIndexer_embedding_ready.py`, and `TestPreviewKey` in `tests/handlers/osVectorSearch/test_vectorSearchService_final_review.py`.

## 🔍 **Code Review Checklist**

`PREVIEW_FILE_SIZE_LIMIT_BYTES` (5 MiB) and `is_self_previewable(name, size)` in `s3PathPatterns.py` are the one backend definition of "the web shows this file as its own preview": an allowed preview extension (`.webp` and `.bmp` included, `.tga`/`.tif`/`.tiff` never) and a size STRICTLY under the limit. The upload handlers' `MAX_PREVIEW_FILE_SIZE` takes the same value and still rejects a preview LARGER than it (a preview of exactly 5 MiB can be uploaded). The web (`fileFormats.ts`) and the 3D thumbnail container (`image_utils.MAX_FILE_SIZE_BYTES`) mirror both; drift tests read those files.

### **Backend Handler Compliance**

-   [ ] Follows `assetService.py` gold standard patterns
-   [ ] Uses AWS Lambda Powertools for logging and parsing
-   [ ] Includes comprehensive error handling with proper exceptions
-   [ ] Implements Casbin authorization enforcement
-   [ ] Uses Pydantic models for request/response validation
-   [ ] Configures AWS clients with retry configuration
-   [ ] Resolves resource names via `get_table_name(ResourceKeys.*)` in module-level `try/except`
-   [ ] Separates business logic from request handling
-   [ ] Includes proper logging with structured messages

### **CDK Infrastructure Compliance**

-   [ ] Follows `assetFunctions.ts` patterns for lambda builders
-   [ ] Updates `storageBuilder-nestedStack.ts` for new resources
-   [ ] Registers routes in `apiBuilder2-nestedStack.ts` (or `apiBuilder` for a shared function instance)
-   [ ] Configures proper IAM permissions
-   [ ] Includes KMS key permissions
-   [ ] Configures VPC/subnet based on config flags
-   [ ] Uses consistent naming conventions
-   [ ] Applies CDK Nag suppressions appropriately

### **Integration Compliance**

-   [ ] Frontend service methods follow `APIService.ts` patterns
-   [ ] CLI API client methods follow `api_client.py` patterns
-   [ ] Constants added to appropriate files
-   [ ] Exceptions added to exception hierarchy
-   [ ] Error handling consistent across all layers

### **Documentation Compliance**

-   [ ] `documentation/VAMS_API.yaml` updated with comprehensive schemas
-   [ ] `documentation/docusaurus-site/docs/concepts/permissions-model.md` updated with authorization mappings
-   [ ] `documentation/docusaurus-site/docs/developer/` updated with architecture information
-   [ ] `documentation/docusaurus-site/docs/api/` updated with API reference pages
-   [ ] `documentation/docusaurus-site/sidebars.ts` updated if new pages added
-   [ ] Code examples included in documentation
-   [ ] Error responses documented properly

## 🚀 **Development Commands**

### **Backend Development**

```bash
# Setup backend development environment
cd backend
python -m venv venv
# Windows PowerShell:
venv\Scripts\Activate.ps1
# Linux/Mac:
source venv/bin/activate

pip install -r requirements-dev.txt

# Code quality checks
black backend/                    # Format code
flake8 backend/                   # Lint code
mypy backend/                     # Type checking
pytest                            # Run tests
pytest -n auto --dist loadfile    # Run tests in parallel, one test file per worker (what CI runs)
pytest --cov=backend             # Run tests with coverage

# Run specific test files
pytest tests/handlers/[domain]/   # Test specific domain
pytest -v tests/handlers/[domain]/test_[handler].py  # Test specific handler

# List tests that pin one past change rather than a durable rule (root CLAUDE.md Rule 13)
pytest -m temporary --collect-only
```

**Parallel runs (`pytest-xdist`).** CI runs the backend suite with `-n auto --dist loadfile`: each test file
runs whole, in order, in one worker, and only the order of files changes. A backend test must pass whichever
files ran before it in the same process: set env vars with `monkeypatch.setenv`, patch globals and
`sys.modules` entries so they are restored, reset module-level caches in the fixture that fills them, and
write files only under `tmp_path`. The `common.fileAttribution` and `common.assetLocations` caches are cleared
around every test by an autouse fixture in `tests/conftest.py`; a new cache there gets its clearer added to
it. Fix an order-dependent test rather than skipping it. Details:
`backend/tests/CLAUDE.md`, "Running in parallel".

#### **No Test Sends a Real AWS Request**

`tests/awsRequestGuard.py`, installed by the root `backend/conftest.py`, refuses every botocore request, to any
service, that neither moto nor a `Stubber` answered, at `botocore.endpoint.Endpoint._send`. An autouse fixture
fails the test that sent it, naming the service and operation; a request no test claimed (collection, a module
or session fixture, a thread that outlived its test) fails the run at session end, under `pytest-xdist` too.
Loopback requests pass. Stub the client the code path uses. `tests/moduleClientStubs.py` lists the module-level
clients that handler tests reach on non-critical paths: unless a test stubs them, each listed operation answers
as for a missing resource, after botocore's parameter validation and never while moto serves. The guard has
no off switch: only its own tests delete the entries they add. The early `common.tagScope` load binds
`models.common.log_errors` to the mock audit module. Details: `backend/tests/CLAUDE.md`, "Root `conftest.py`".

#### **Mark a Temporary Test with `@pytest.mark.temporary`**

A test written to prove one specific change landed — a deleted file, a removed test seam, a dead branch —
carries `@pytest.mark.temporary` (registered in `backend/pytest.ini`) plus a line naming what it pins.
`backend`, `tools/VamsCLI`, and `tools/ExternalIntegrations/isaacsim_vams_integration` run
`--strict-markers`, so the marker must stay registered there or every test using it fails;
`backendPipelines` has no pytest configuration file, so it only warns.

The marker is required because **a temporary test and a durable guardrail are indistinguishable by reading
them afterwards** — both scan source, both assert an absence, both explain themselves. Applying it up front
is the only way release cleanup can separate them.

Do **not** mark, and do not remove, a test whose forbidden construct is still writable: a broader IAM
wildcard, a `cdk-nag` suppression, a mutating call from a read-only path, a validator regex hardcoding
`arn:aws:`. Nor a positive/negative **control** whose subject is deliberately a string that does not exist.

The shortcut "the forbidden literal appears nowhere in the source, so the test is spent" is **wrong** — a
forbid-forever guardrail also has zero occurrences, and that absence is the guard working. Full criterion:
root `CLAUDE.md` Rule 13; Claude Code counterpart: `backend/tests/CLAUDE.md`.

#### **Parameter Store Reads: `tests/ssmParametersStub.py`**

`common/ssmParameters.py` (the bounded, cached single-parameter lookup) is a real module in tests: `tests/conftest.py` registers it at collection and the root `conftest.py` loads a fresh copy for every test, as it does `common/resourceNames.py`. A handler binds `get_parameter_value` when it is imported, so the helper state it reads (cache, back-off window, lazily built client) belongs to the copy that was registered then. A handler a test loads by path inside the test gets that test's fresh copy; a handler imported at collection shares one copy with every test in the process. So:

-   Give a by-path handler its own copy with `serve_parameters_from(module, client)`, or patch a collection-time handler's `get_parameter_value` with `load_ssm_parameters(client).get_parameter_value` through `patch.object`/`monkeypatch`. `client` is anything with `get_parameter(Name=...)`: a `MagicMock` or `ParameterStoreStub` (named values, scripted errors, a `fault` hook, the names of every call).
-   Drive the budget, cache and window with `FakeClock` and `install_clock(helper, clock, monkeypatch)`; a helper whose real clock meets a throttling stub sleeps up to `PARAMETER_READ_BUDGET_SECONDS`.
-   The EDH add-on's modules are imported at collection, and may each have bound a different copy: `tests/handlers/addon/edh/edhParameterStoreTestSupport.py` fakes Parameter Store behind every copy the loaded EDH modules read through (found from the functions they bound), and the EDH conftest resets each copy's state for every test. Use its `serve_parameters`, never a per-module SSM fake, and patch a copy's state with its `patch_globals` (`monkeypatch.setitem` on the globals dict), never `monkeypatch.setattr` on a wrapper object, whose undo can delete the module's names.
-   The OpenSearch indexers read their settings on first use: an indexer harness that calls the indexing functions directly calls `module.load_opensearch_settings()` after serving the stub.

Source: `backend/tests/CLAUDE.md`, "Parameter Store reads: `tests/ssmParametersStub.py`".

#### **`xfail` Is the Ratchet for a Test Written Before Its Fix**

`xfail_strict = true` is set in `pytest.ini`, so a test marked `@pytest.mark.xfail(reason="FIX-### …")` stays green while the defect exists and turns **red the moment the fix lands**: an XPASS is a failure under strict mode, which forces whoever fixed it to delete the marker. That is how a test can be written against a known defect without leaving the suite red, and without the marker rotting into a test that no longer asserts anything. The same setting is configured for `tools/VamsCLI` (`pyproject.toml`) and the IsaacSim connector (`tools/ExternalIntegrations/isaacsim_vams_integration/pytest.ini`). The Jest equivalent is `it.failing`, which is strict by construction.

Source: `backend/tests/CLAUDE.md`, "`xfail` is the ratchet for a test written before its fix".

#### **Use the Shared Paging Stubs in `tests/pagingStub.py`**

Do not copy a private pager out of another test file: the shared helper is the one that carries these guarantees, and a copy drifts from them silently. Import it as `from backend.tests.pagingStub import BareMockReader, Pager, RoutedPager`.

-   `Pager(*pages, name=..., max_reads=None)`: a `query`/`scan` side effect serving scripted pages. Pages are keyed on `ExclusiveStartKey`, never on call index, so an extra, retried, or reordered read still resolves to the right page. It rejects the one sequence DynamoDB cannot produce: a page a LATER page continues from with no `LastEvaluatedKey` (the key is omitted only when the result set is exhausted, and pages are keyed on that cursor, so such a page leaves the next unreachable). The LAST scripted page MAY carry a key: a filtered page returns zero Items and still pages on, and a loop with a bound of its own stops with a cursor outstanding. It raises if a loop resumes from a cursor it was never handed, and separately if it continues past the last scripted page.
-   `Pager.assert_paged_to_exhaustion()`: the completeness assertion. Every cursor a later page answers was resumed from, stated over the SET of cursors, so it cannot pin a read count or a read order. It fails if nothing read the pager, so a single-page script cannot make it vacuous.
-   `Pager.resumed_from`: every `ExclusiveStartKey` actually sent, so a test can assert "no continuation was needed" without counting calls.
-   `RoutedPager(on="IndexName", **pagers)`: independent page sequences on one table stub. Two GSIs paged off the same table each get their own sequence, routed by a read kwarg instead of by call order.
-   `BareMockReader(name=..., max_reads=None)`: a reader whose every page is a bare `MagicMock`, the shape that HANGS a value-form loop. A presence-form loop reads once and stops; the value form reads to the cap and raises with an explanation.
-   `PagingLoopDidNotTerminate`: the failure both readers raise. It derives from `BaseException` deliberately, because several of these loops sit in best-effort helpers that catch `Exception` and degrade quietly; an `Exception` would be swallowed and the hang would read as an ordinary degraded result.

`max_reads` defaults to 12, which is BELOW the page caps some loops carry of their own (`MAX_ID_LOOKUP_PAGES`, `MAX_REFERENCING_WORKFLOW_PAGES`). A test that bounds the read count against such a cap ("it stopped on the absent key, not by exhausting its pages") must raise `max_reads` above that cap, or the stub trips first and the bound can never fail.

The stubs' own contract (which sequences they accept, which they reject, and that each rejection can actually fire) is covered by `tests/test_pagingStub.py`. Change a check in `pagingStub.py` and run that file first: a stub that rejects legitimate behaviour makes correct code look broken, which is how a real paging fix gets reverted.

Source: `backend/tests/CLAUDE.md`, "Use the shared stubs in `tests/pagingStub.py`".

#### **Per-Handler `conftest.py`**

Create handler-specific `conftest.py` files for environment variables and mocks unique to that handler:

```python
# tests/your_domain/conftest.py
import os

os.environ['YOUR_SPECIFIC_TABLE'] = 'test-table'
os.environ['YOUR_SPECIFIC_BUCKET'] = 'test-bucket'
```

Handler-specific mocks (custom `patch` targets, fixtures for common event shapes) belong here as well, so each domain's tests remain self-contained.

Source: `backend/tests/CLAUDE.md`, "Per-Handler `conftest.py`".

### **CDK Development**

```bash
# Setup CDK development environment
cd infra
npm install

# CDK commands
npx cdk diff                         # Show changes
npx cdk synth                        # Synthesize CloudFormation
npx cdk deploy --all                 # Deploy all stacks
npx cdk destroy --all                # Destroy all stacks

# Code quality checks
npm run lint                     # Lint TypeScript code
npm run test                     # Run CDK tests
```

### **Integration Testing**

```bash
# Test backend with local development
cd backend
USE_LOCAL_MOCKS=true python3 backend/localDev_api_server.py

# Test frontend integration
cd web
npm run start

# Test CLI integration
cd tools/VamsCLI
pip install -e ".[dev]"
vamscli --help
```

## 📚 **Detailed Implementation Guide**

### **Adding New API Domain**

#### **Step 1: Create Pydantic Models**

```python
# models/[domain].py
"""[Domain] API models for VAMS."""

from typing import Dict, List, Optional, Literal
from pydantic import Field
from aws_lambda_powertools.utilities.parser import BaseModel, root_validator, validator
from common.validators import validate, id_pattern, object_name_pattern
from customLogging.logger import safeLogger

logger = safeLogger()  # shared module: logs under the calling handler's service name

# Add all request/response models following assetsV3.py patterns
```

#### **Step 2: Create Backend Handler**

```python
# handlers/[domain]/[handler].py
"""[Domain] service handler for VAMS API."""

import os
import boto3
import json
from datetime import datetime
from boto3.dynamodb.conditions import Key
from botocore.exceptions import ClientError
from botocore.config import Config
from aws_lambda_powertools.utilities.typing import LambdaContext
from aws_lambda_powertools.utilities.parser import parse, ValidationError
from backend.common.resourceNames import get_table_name, get_bucket_name, ResourceKeys
from common.constants import STANDARD_JSON_RESPONSE
from common.validators import validate
from handlers.authz import CasbinEnforcer
from handlers.auth import request_to_claims
from customLogging.logger import safeLogger
from models.common import APIGatewayProxyResponseV2, internal_error, success, validation_error, general_error, authorization_error, VAMSGeneralErrorResponse
from models.[domain] import [RequestModel], [ResponseModel]

# Configure AWS clients with retry configuration
retry_config = Config(
    retries={
        'max_attempts': 5,
        'mode': 'adaptive'
    }
)

dynamodb = boto3.resource('dynamodb', config=retry_config)
s3 = boto3.client('s3', config=retry_config)
logger = safeLogger(service_name="[ServiceName]")

# Global variables for claims and roles
claims_and_roles = {}

# Load resource names and environment variables
try:
    # Resolve DynamoDB table names from SSM Parameter Store
    required_table_name = get_table_name(ResourceKeys.REQUIRED_STORAGE_TABLE)
    required_bucket = get_bucket_name(ResourceKeys.REQUIRED_BUCKET)
    # Handler-specific env vars (direct from os.environ)
    presigned_url_timeout = os.environ["PRESIGNED_URL_TIMEOUT_SECONDS"]
except Exception as e:
    logger.exception("Failed loading environment variables and resource names")
    raise e

# Initialize resources
required_table = dynamodb.Table(required_table_name)

# Follow complete assetService.py patterns
```

#### **Step 3: Add Storage Resources**

```typescript
// infra/lib/nestedStacks/storage/storageBuilder-nestedStack.ts
// Add new table to interface and builder function
```

#### **Step 4: Create Lambda Builder**

```typescript
// infra/lib/lambdaBuilder/[domain]Functions.ts
// Follow assetFunctions.ts patterns
```

#### **Step 5: Register API Routes**

```typescript
// infra/lib/nestedStacks/apiLambda/apiBuilder2-nestedStack.ts
// Add route registrations using attachFunctionToApi (pass the cross-stack `registry`)
```

#### **Step 6: Add Frontend Integration**

```javascript
// web/src/services/APIService.ts
// Add service methods following existing patterns. Check for other files that may already implement the API route but aren't in APIService.
```

#### **Step 7: Add CLI Integration**

```python
# tools/VamsCLI/vamscli/constants.py - Add API endpoints
# tools/VamsCLI/vamscli/utils/exceptions.py - Add exceptions
# tools/VamsCLI/vamscli/utils/api_client.py - Add API methods
# tools/VamsCLI/vamscli/commands/[domain].py - Add commands if needed
```

#### **Step 8: Update Documentation**

```yaml
# documentation/VAMS_API.yaml - Add comprehensive API documentation
```

```markdown
# documentation/docusaurus-site/docs/concepts/permissions-model.md - Add authorization mappings

# documentation/docusaurus-site/docs/api/ - Add/update API reference page

# documentation/docusaurus-site/docs/deployment/configuration-reference.md - Add new config options
```

### **Modifying Existing API**

#### **Step 1: Update Models**

-   Add new fields to existing Pydantic models
-   Update validation logic if needed
-   Maintain backward compatibility

#### **Step 2: Update Handler**

-   Add new business logic functions
-   Update request handlers for new functionality
-   Maintain existing error handling patterns

#### **Step 3: Update CDK**

-   Add new environment variables if needed
-   Update permissions if accessing new resources
-   Add new storage resources if required

#### **Step 4: Update Integration**

-   Update frontend service methods
-   Update CLI API client methods
-   Update constants and exceptions

#### **Step 5: Update Documentation**

-   Update API schemas in `documentation/VAMS_API.yaml`
-   Update permission mappings in `documentation/docusaurus-site/docs/concepts/permissions-model.md`
-   Update API reference pages in `documentation/docusaurus-site/docs/api/`
-   Update examples and usage information

## 🛠️ **Best Practices Summary**

### **Backend Development**

1. **Always** follow `assetService.py` gold standard patterns
2. **Always** use AWS Lambda Powertools for logging and parsing
3. **Always** implement comprehensive error handling
4. **Always** include Casbin authorization enforcement
5. **Always** use Pydantic models for validation
6. **Always** configure AWS clients with retry configuration
7. **Always** load environment variables with error handling
8. **Always** separate business logic from request handling
9. **Always** include proper structured logging
10. **Always** write comprehensive tests

### **CDK Development**

1. **Always** follow `assetFunctions.ts` patterns for lambda builders
2. **Always** update `storageBuilder-nestedStack.ts` for new resources
3. **Always** register routes in `apiBuilder2-nestedStack.ts` (or `apiBuilder` for a shared function instance)
4. **Always** configure proper IAM permissions
5. **Always** include KMS key permissions
6. **Always** configure VPC/subnet based on config flags
7. **Always** use consistent naming conventions
8. **Always** apply CDK Nag suppressions appropriately
9. **Always** include proper resource dependencies
10. **Always** test CDK synthesis and deployment

### **Integration Development**

1. **Always** update frontend service methods (check for where backend end-points are used)
2. **Always** update CLI API client methods
3. **Always** add constants to appropriate files
4. **Always** add exceptions to exception hierarchy
5. **Always** maintain consistent error handling
6. **Always** test integration points
7. **Always** update documentation
8. **Always** verify end-to-end functionality
9. **Always** maintain backward compatibility
10. **Always** follow existing patterns

### **Documentation Development**

1. **Always** update `VAMS_API.yaml` with comprehensive schemas
2. **Always** update Docusaurus permissions docs (`documentation/docusaurus-site/docs/concepts/permissions-model.md`) with authorization mappings
3. **Always** update Docusaurus developer docs (`documentation/docusaurus-site/docs/developer/`) with architecture changes
4. **Always** include code examples and usage information
5. **Always** document error responses properly
6. **Always** maintain consistency with existing documentation
7. **Always** verify all links and references work
8. **Always** include security requirements
9. **Always** document breaking changes clearly
10. **Always** update version information appropriately

## 🔧 **Troubleshooting Guide**

### **Common Backend Issues**

-   **Import Errors**: Ensure all imports follow the project structure
-   **Environment Variable Errors**: Check CDK environment variable configuration
-   **Authorization Failures**: Verify Casbin object-type and action mappings
-   **Validation Errors**: Check Pydantic model field definitions and validators
-   **AWS Client Errors**: Verify IAM permissions and retry configuration

### **Common CDK Issues**

-   **Permission Errors**: Check IAM role permissions and resource grants
-   **Environment Variable Issues**: Verify storage resources are passed correctly
-   **Route Registration Issues**: Check API Gateway route path and method configuration
-   **Resource Dependency Issues**: Verify resource dependencies and initialization order

### **Common Integration Issues**

-   **Frontend API Errors**: Check response format handling and error extraction
-   **CLI API Errors**: Check endpoint constants and exception handling
-   **Documentation Sync Issues**: Verify all documentation files are updated consistently

This workflow ensures that all VAMS backend API and CDK development follows established patterns and maintains consistency across the entire system ecosystem.

### Asset capabilities (generic registry)

`common/assetCapabilities.py` is the one registry of the optional capabilities an asset can carry, and it names none: entries come from the core lane (shipped empty), `common/addonAssetCapabilities.py` and `custom/customAssetCapabilities.py`, merged at import and mirrored in `infra/common/*AssetCapabilities.ts`. What an asset may carry is the intersection of what the deployment offers (`VAMS_AVAILABLE_ASSET_CAPABILITIES`, set by CDK from configuration: the entry's required feature switch is enabled, via the lane's feature resolver, and its optional hook allows it; an entry with no switch declares `coreAvailability`; also `available` in `/secure-config`) and what the asset's database allows (`allowedAssetCapabilities`, none when missing; with `defaultAssetCapabilities`, the ones a new asset gets when its create request names none, left off and never rejected when ineligible; a new database stores the entries whose `allowedOnNewDatabases` key is true when its request names no list, validated by `validate_database_capabilities` with `CAPABILITY_NOT_AVAILABLE_FOR_DATABASE` and `CAPABILITY_DEFAULT_NOT_ALLOWED`, under the database create and update authorization; adding an id to the default list also needs the capability's governing route, probed with `denied_governing_route_for_database` and the `API_ROUTE_PROBE_SEGMENT` placeholder), plus the entry's eligibility rules (`sameRegionBucketOnly`, `versionedBucketOnly`, `derivedRootOnly`, one table) and an optional add-on location check. `validate_added_capabilities` checks only the ids a request adds, so stored ids survive. An unknown, retired or switched-off id all get one generic message that names no id. The governing-route probe runs AFTER the list is validated and before any write (asset create: `create_asset(authorize_capabilities=...)`; asset update: after `validate_added_capabilities`; ingest: createAsset's forwarded probe writes the one denial record, flagged crossCall, and ingest answers 403 without probing again; database create: `create_database(authorize_lists=...)`; database update: after `validate_capability_update`), so a caller without the route gets the 400 for a refused id and a 403 only for an id that would otherwise be accepted. Pick a governing route outside broad role prefixes such as `/database` (`tests/common/test_assetCapabilities_governing_route_prefixes.py`). Refusals are 400 with `code` `CAPABILITY_NOT_AVAILABLE`, `CAPABILITY_NOT_ALLOWED_IN_DATABASE` or `CAPABILITY_NOT_AVAILABLE_FOR_ASSET` (`CapabilityNotAvailableError`, caught before `ValueError`); a `governingRoute` is probed with `CasbinEnforcer.enforceAPIPath` on add and remove. The API decides every outcome; the web only shows what it returns. Tests use synthetic probe capabilities (`tests/assetCapabilityProbes.py`). Claude Code counterpart: `backend/CLAUDE.md` "Asset capabilities (generic registry)".
