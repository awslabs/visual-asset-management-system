# VAMS Pipeline Development Guide

This is the Claude Code steering document for the `backendPipelines/` tree. It covers the pipeline architecture, S3 output-path conventions, `assetId` threading, and the end-to-end checklist for adding a new processing pipeline. For project-wide context, see the root `CLAUDE.md`.

## Pipeline Architecture

VAMS supports four pipeline execution types (`PIPELINE_EXECUTION_TYPES` in `backend/backend/models/pipelines.py`): **Lambda** (sync or async invocation of a Lambda function), **SQS** (async message to an SQS queue), **EventBridge** (async event to an EventBridge bus), and **DeadlineCloud** (an AWS Deadline Cloud job). SQS and EventBridge pipelines are async-only and support optional callback via Step Functions Task Tokens.

DeadlineCloud is async-only and its callback is **mandatory** — `createJob` only queues the job, so `waitForCallback` must be `Enabled` or pipeline create is rejected with a `400`. It is built by `DeadlineCloudTaskBuilder` (`backend/backend/common/workflows/stepfunctions_builder.py`) plus the `deadlineCloudJobCallback` handler, and is gated by `app.pipelines.deadlineCloudExecutionTypeEnabled`: accepted only in the commercial `aws` partition, and rejected at pipeline create when the deployment has not enabled it. Because the type has no non-callback route, treat `SendTaskFailure` as required for it — see [Reporting Failure on a Task-Token Pipeline](#reporting-failure-on-a-task-token-pipeline).

```
S3 event / API trigger → Lambda → Step Functions → Lambda / SQS / EventBridge / DeadlineCloud → AWS Batch containers (optional)
  backendPipelines/{useCase}/lambda/    -- orchestration
  backendPipelines/{useCase}/container/ -- processing
```

## Pipeline S3 Output Paths

Each pipeline step reads several S3 paths from its manifest (`manifestHelper.resolve_pipeline_inputs`), not from the Step Functions body. Pipelines must use the correct path for each output type:

| Path Variable                          | Bucket                    | Purpose                                                                                                                                                                                                  | Versioned |
| -------------------------------------- | ------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | --------- |
| `outputS3AssetFilesPath`               | Asset bucket              | File-level outputs: new files, file previews (`.previewFile.X`)                                                                                                                                          | Yes       |
| `outputS3AssetPreviewPath`             | Asset bucket              | Asset-level previews only (whole-asset representative image)                                                                                                                                             | Yes       |
| `outputS3AssetMetadataPath`            | Asset bucket              | Metadata files produced by the pipeline                                                                                                                                                                  | Yes       |
| `outputS3AssetResultsPath`             | Asset bucket (run prefix) | Small text reports and result files read onto the EXECUTION (one row each, truncated past `MAX_TEXT_FIELD_BYTES`), not into the asset; `execution.status.json` and `execution.outputs.json` are reserved | n/a       |
| `inputOutputS3AssetAuxiliaryFilesPath` | Auxiliary bucket          | Temporary working files or special non-versioned viewer data                                                                                                                                             | No        |

**Key distinction:** `outputS3AssetFilesPath` is for file-level outputs including `.previewFile.gif/.jpg/.png` thumbnails tied to specific files. `outputS3AssetPreviewPath` is only for asset-level preview images that represent the asset as a whole. Most pipelines producing file previews should write to `outputS3AssetFilesPath`.

**Compliance output:** a pipeline that backs a compliance pipeline rule reports its measurements as one `compliance-output.json` under the execution's `outputs.results` prefix (`outputS3AssetResultsPath`). `backendPipelines/common/compliance_output.py` (`write_compliance_output`, `build_compliance_output`) writes the document — `{"complianceOutput": true, "status": "success"|"error", "measurements": {...}, "errors": [], "pipelineMetadata": {}}` — whose `measurements` keys match the `outputField` of the rule's checks. It is the canonical copy and is vendored like `manifestHelper.py`: a pipeline copies it into its own `lambda/` or `container/` directory and imports `compliance_output`, because the Lambda code asset and the container build context hold only that directory. Every copy stays byte-identical to the canonical one, and `backendPipelines/tests/test_compliance_output_helper.py` checks that, plus the file name and the `complianceOutput: true` flag the backend's `evaluationEngine` matches on. The pipeline needs no evaluation id or compliance table access; the compliance workflow callback reads the file from the execution's `PipelineExecutionOutputResults` rows. A written file replaces the derived `execution_success` / `processing_duration_seconds` measurements rather than adding to them. The walkthrough for authors is the user guide's "Building a pipeline for compliance checks" (`documentation/docusaurus-site/docs/user-guide/compliance.md`).

**Rules for output path usage:**

-   **Always pass through** all output paths resolved from the manifest in `vamsExecute` lambdas. Never hardcode empty strings for output paths — the workflow's process-output step relies on finding files at these locations.
-   **Use `outputS3AssetFilesPath`** for file-level outputs, including `.previewFile.X` thumbnail files generated by preview pipelines.
-   **Use `outputS3AssetPreviewPath`** only for asset-level preview images (not file-level previews).
-   **Use `inputOutputS3AssetAuxiliaryFilesPath`** only for temporary files during processing or for special non-versioned preview data (e.g., Potree octree viewer files) that the frontend reads directly from the auxiliary bucket. A stage intermediate that a later stage of the same run reads goes in a working folder of that run's own (named as both stages' `temporaryFiles`, removed by the stage that consumes it), never in the viewer folder: that folder is fixed per input file, so runs on one file would share the intermediate, and a stage that replaces the viewer folder removes what it did not write. Only the final stage writes the viewer folder. Worked example: `preview/pcPotreeViewer/lambda/constructPipeline.py` (`PotreeViewerRuns/<jobName>/`).
-   **Use `outputS3AssetResultsPath`** for anything that describes the RUN rather than the asset -- a gate report, a benchmark, an error detail, a structured result (JSON, Markdown, text), the reserved `execution.status.json` and `execution.outputs.json`. The workflow's output processing lists that prefix, reads each object's content **as UTF-8 text** and records it against the execution as one output-result row of at most `MAX_TEXT_FIELD_BYTES` (`backend/backend/common/workflows/executionRecords.py`), truncating anything longer and flagging the row `resultsContentTruncated`, and writes nothing to the asset. So what lands there is readable on the run that produced it and is kept per run. The prefix is the execution's `results` folder, present in every manifest; it is empty only for a payload without a manifest. **Small text only:** a binary object there (a PNG render) fails the decode, which marks the whole execution FAILED after the pipeline has succeeded -- the first two finished Blender-agent runs were reported failed by a results-folder object, with passing models in the asset. Renders, transcripts and anything over a few tens of KB go to the auxiliary prefix, with a small index of their keys beside the report. The one exception is the reserved `execution.outputs.json`: process-output reads it as JSON up to 8 MiB and still records it as a results row truncated past `MAX_TEXT_FIELD_BYTES`. A JSON report that can outgrow `MAX_TEXT_FIELD_BYTES` puts its counts before its arrays, so the stored start keeps them. Asset metadata is the wrong home for a run report: asset-level metadata is SINGULAR, so an asset carrying output from several pipelines or several models keeps only the last run's and silently replaces every earlier one. Per-FILE metadata is a different thing and stays -- that is what identifies which model produced a given file. See "Reporting a Post-Write-Back Failure" below.
-   The `constructPipeline` lambda should prefer the appropriate output path when provided, falling back to the auxiliary path only for direct/local invocations where workflow context is unavailable.

## Metadata and Attribute Output Formats (`outputS3AssetMetadataPath`)

The process-output step (`handlers/workflows/sfn/processWorkflowExecutionOutput.py`) decides what a
JSON file under `outputS3AssetMetadataPath` means **from its file name**, matched on suffix anywhere
under the path (subdirectories included). There are exactly three shapes:

| File name written by the pipeline   | Written to                       | Store           |
| ----------------------------------- | -------------------------------- | --------------- |
| `asset.metadata.json`               | The asset (recorded against `/`) | Asset metadata  |
| `<relativeFilePath>.metadata.json`  | That file                        | File metadata   |
| `<relativeFilePath>.attribute.json` | That file                        | File attributes |

`asset.metadata.json` is a **reserved basename**: any other `*.metadata.json` is treated as
file-level and its target path is derived from the file name, so a pipeline that names its
asset-level file anything else silently writes file metadata against a path that does not exist.

All three use the same body. `updateType` is `update` (upsert, the default) or `replace_all`:

```json
{
    "type": "metadata",
    "updateType": "update",
    "metadata": [{ "metadataKey": "AB_geometric_metadata", "metadataValue": "{\"volume\": 12.4}" }]
}
```

`type` is `metadata` or `attribute` and is auto-corrected to match the file name, so the file name is
what actually decides. A missing or non-list `metadata` array fails the write-back.

**A pipeline may annotate a file it produces in the same run.** The process-output step ingests
`outputS3AssetFilesPath` **before** it lists `outputS3AssetMetadataPath` — the file write is
synchronous and its per-file outcome is read first — so by the time metadata is written the new file
exists on the asset. Write the new file to `outputS3AssetFilesPath` and its metadata to
`outputS3AssetMetadataPath` in the same execution; no second run or ordering flag is needed.

Two consequences of that ordering worth designing to:

-   The metadata target path must match the file's **final asset-relative path**, which includes the
    workflow's `defaultOutputFileBaseExecutionPathExtension`. The step applies that extension when
    deriving the target, so name the metadata file after the relative path the pipeline wrote, not
    after the absolute S3 key.
-   Metadata for a file whose ingestion FAILED is rejected by the metadata service's own
    file-existence check, and the execution is recorded FAILED. That is intended: it prevents metadata
    rows accumulating against files that never landed.

Ordering and all three write kinds are pinned by
`backend/tests/handlers/workflows/test_processOutput_write_order.py`.

## Reporting a Post-Write-Back Failure (`results/execution.status.json`)

A pipeline whose outputs have already landed can still fail afterwards -- it writes a file's
`.attribute.json` first and only then calls a model or a service that refuses, and that refusal must not
discard the attributes. Raising at that point routes the sub-state-machine to `SendTaskFailure`, the
workflow to `HandleExecutionError`, and the staged outputs are never ingested. The results channel
carries the alternative:

1. Write `execution.status.json` directly under `outputS3AssetResultsPath` with the body
   `{"status": "FAILED", "error": "<code, up to 256 characters>", "cause": "<text, up to 1,024 characters>"}`,
   then **return normally** -- no raise, no `SendTaskFailure`, no `$.error`. `PipelineEndTask` reports
   `SendTaskSuccess` as on any successful run and the workflow reaches its process-output step.
2. Process-output ingests `files/`, `previews/`, `metadata/` and `results/` exactly as for a succeeded
   run, then reads the status object on **both** terminal paths (results-only and asset write-back).
   `status: FAILED` records the execution and its end-state pipeline row `FAILED` with
   `executionError = "<error>: <cause>"` (the error alone when the cause is empty, and
   `PipelineReportedFailure` when the error is); `status: SUCCEEDED`, or no object, leaves the outcome to
   the write-back result. The reported error heads `executionError`; write-back failure summaries, if
   any, follow it, and the whole summary is bounded to 16 KiB.
3. The object is recorded as an ordinary `PipelineExecutionOutputResults` row, so the report is also
   readable from the execution record.

`execution.status.json` is therefore a **reserved results object name**: a document of that name under
the results prefix is read as a status report whatever the pipeline meant by it. An object the step
cannot use is itself recorded as a failure, because the pipeline signalled an outcome the step cannot
read: empty, malformed JSON, not UTF-8, or larger than `MAX_TEXT_FIELD_BYTES` (`The pipeline execution
status file could not be read.`, and the object is not read past that size), or valid JSON that is not
an object whose `status` is exactly `SUCCEEDED` or `FAILED` (`... could not be read: it must be a JSON
object whose status is SUCCEEDED or FAILED.`). A leading UTF-8 byte order mark is accepted; a non-string
`error` or `cause` is recorded as its JSON text. The name is
`common.s3PathPatterns.EXECUTION_STATUS_RESULTS_FILENAME`; both terminal paths and every malformed shape
are pinned by `backend/tests/handlers/workflows/test_processOutput_execution_status_file.py`.

Use the status object for a failure the pipeline **chooses to record** after its outputs exist. A crash
(function timeout, out-of-memory, import error) keeps the existing contract -- it routes through `$.error`
to `PipelineEndTask` and `SendTaskFailure`, and staged outputs may be lost.

A refused metadata or attribute write-back is recorded the same way from the other side: the metadata
service's message (for example a value that does not match its declared type) follows the
generic write-back failure, bounded to 1,024 characters
(`backend/tests/handlers/workflows/test_processOutput_metadata_write_back_message.py`).

## Listing Direct Writes (`results/execution.outputs.json`)

A pipeline that writes files into the output asset itself (rather than staging them under `outputS3AssetFilesPath` for the write-back) lists those writes in `execution.outputs.json` directly under `outputS3AssetResultsPath`, so the execution's output files name them. Schema v1:

```json
{
    "schemaVersion": 1,
    "directWrites": [
        {
            "relativeFileKey": "/.vams-catalog/schema.json",
            "versionId": "<S3 VersionId>",
            "bytes": 120
        },
        {
            "relativeFileKey": "/catalog/parts/p-0.parquet",
            "versionId": "<S3 VersionId>",
            "unchangedCopy": true
        }
    ],
    "directWritesOmitted": 0
}
```

-   `relativeFileKey` (asset-relative, with or without the leading `/`) and `versionId` are non-empty strings; `unchangedCopy` is an optional boolean and `bytes` an optional non-negative integer; `directWritesOmitted` is an optional non-negative integer (entries the pipeline did not list). A boolean is never read as an integer, and fields outside v1 are ignored.
-   The process-output step reads the file on the asset write-back path with one ranged GET of at most 8 MiB (`EXECUTION_OUTPUTS_MANIFEST_MAX_BYTES`). A larger, malformed or unreadable file fails the execution (`EXECUTION_OUTPUTS_MANIFEST_FAILURE`). The results-only path (`outputLocationType: none`) does not read it. Like `execution.status.json`, the file is also recorded as an ordinary results row (truncated past `MAX_TEXT_FIELD_BYTES`).
-   Each entry becomes an output-file row of type `directWrite` (`directWriteCopy` for `unchangedCopy`), listed after the staged rows. `s3Key`, `s3VersionId` and `assetFileVersionId` name the asset file itself (the entry's `versionId`); `fileSize` is set only from `bytes`.
-   An entry is not recorded, and is counted in the result log (`DIRECT_WRITES_DROPPED_NOTE`), when its path is not a file of the output asset: a URL or `s3:` path, `/` or a folder path, a `..` segment, a first segment named like the asset or run bucket, a key outside the asset's location, a path with an empty segment (`//`, logged as `emptySegment`; it is never folded onto the path without it), a key another asset's nested location holds, and any entry for an asset whose location is a single file. Drops are logged per reason with counts, never a path.
-   Direct-write rows share the 10,000-row output-file cap (`MAX_RECORDED_OUTPUT_FILE_ROWS`) with the staged rows, which come first. A run that reaches the cap, or whose manifest has `directWritesOmitted` above 0, carries `OUTPUT_ROWS_TRUNCATED_NOTE` on its result log.
-   A run that waits for large-output copies saves the result-log notes and the omitted count with its ingestion state (`resultLogNotes`, `directWritesOmitted`), and its finalize step records them.

## Publishing an Embedding for Vector Search (`vector.embedding.ready`)

Any pipeline may contribute a per-file-version embedding to the vector index. The pipeline never writes
the vector table: it writes one embedding document and publishes one event on the orchestration bus, and
the vector indexer in the search stack (present only when `app.vectorSearch.enabled`) owns every table
write, including the latest/archived lifecycle of the item.

-   **Document** — `{auxTempPrefix}embedding/{sha256(fileVersionKey)}.json` in the auxiliary bucket
    (`inputOutputS3AssetAuxiliaryFilesPath` is `auxBucket` + `auxTempPrefix`), body
    `{schemaVersion: 1, databaseId, assetId, filePath, versionId, contentEtag, bucketId, fileClass, fileExt, fileSize, contentType, embeddingModelId, embeddingDimensions, analysisModelId, embedding: [...], sourceText, sourceModalities, pipelineExecutionId, workflowExecutionId, generatedAt, segmentKey, segmentKind, segmentLabel, segmentStartMs, segmentEndMs, segmentCount}`.
    `fileVersionKey` is `build_vector_file_version_key(filePath, versionId)` from
    `backend/backend/common/indexing/documentIds.py`; the object name is independent of the table key
    and consumers follow `documentS3Location`.
-   **Event** — `EventBusName` the deployment's orchestration bus, `Source` the manifest's
    `systemConfig.orchestrationEventPrefix` (`resolve_inputs()["orchestrationEventPrefix"]`),
    `DetailType` `vector.embedding.ready`, `Detail` the document's fields **without** `embedding` and
    `sourceText` plus `documentS3Location` (the `s3://` URI of the document). The publishing Lambda needs
    `events:PutEvents` on the bus and write access to the auxiliary bucket; the indexer deletes the
    document once the item is written.
-   **Segments** — one file version may carry several vectors: the whole-file document (`segmentKey ""`,
    `segmentKind "none"`, `segmentLabel ""`, `segmentStartMs`/`segmentEndMs` null) plus one document and
    one event per segment, each with a distinct `segmentKey` (≤ `SEGMENT_KEY_MAX_BYTES = 32`, built with
    `build_video_segment_key(start_ms)` / `build_text_chunk_key(index)` from
    `backend/backend/common/indexing/documentIds.py`), a `segmentKind` from `SEGMENT_KINDS`
    (`videoTime`, `textChunk`; `animationTime` reserved), and the run's total in `segmentCount`. The aux
    object name of a segment document is `{auxTempPrefix}embedding/{sha256(fileVersionKey + "#" + segmentKey)}.json`.
    Give every document of one run the same `pipelineExecutionId`: the indexer, on the whole-file document,
    deletes the version's segment items whose `pipelineExecutionId` differs, and the current run's own
    segments may arrive before or after it. A `Detail` without the six fields is indexed as a whole-file
    vector with the defaults above; an over-long key or an unknown kind is logged and dropped. Reference
    producers: `containers/media/segment_handler.py` (windows) and the chunk loop of `generateEmbedding.py`.
-   **Model discipline** — `embeddingModelId` / `embeddingDimensions` must equal the deployment's
    configured `app.pipelines.useSystemGenAiMetadata.bedrockModels.embeddingModelId` / `embeddingDimensions`; the indexer logs and drops a
    document produced with any other model. Embed through the canonical adapter
    `backend/backend/common/vectorsearch/embeddings.py`, vendored byte-identical into the pipeline the
    way `manifestHelper.py` is, rather than calling Amazon Bedrock directly.
-   **Reference producer** — `backendPipelines/system/genAiMetadata/lambda/generateEmbedding.py`; its
    bundle and tests are the worked example of the document, the event, and the failure path
    (`execution.status.json` above). The user-facing statement of this contract is
    `documentation/docusaurus-site/docs/pipelines/custom-pipelines.md`.
-   **Environment variables** (pipeline handlers read `os.environ` directly; none of these resolves
    through SSM). `EMBEDDING_MODEL_ID` and `EMBEDDING_DIMENSIONS` (`bedrockModels.embeddingModelId` /
    `embeddingDimensions`, the same values the search stack's `vectorIndexEnvironment()` gives the
    indexer) are set by `systemGenAiMetadataFunctions.ts` on `generateEmbedding` and `segmentAnalyze` and
    read at import by `containers/media/segment_handler.py` — the model-discipline rule above is what
    makes them mandatory on every producer. `BEDROCK_GUARDRAIL_IDENTIFIER` and `BEDROCK_GUARDRAIL_VERSION`
    (the created guardrail's `GuardrailId` and published `Version` attributes when
    `app.pipelines.useSystemGenAiMetadata.bedrockGuardrail.create.enabled`, else the operator's
    `bedrockGuardrail.{guardrailIdentifier,guardrailVersion}` pair, set both or neither — `config.ts` refuses
    one without the other and refuses the pair together with `create.enabled`, and refuses a configuration in which the pipeline calls Amazon Bedrock, with `useGenAiAnalysis` or `app.vectorSearch.enabled` on, and names no guardrail; every partition, no opt-out) are set on `generateMetadata`,
    `segmentAnalyze` and `generateEmbedding` and read through `bedrockGuardrail.py` (byte-identical copy in the
    media image): when unset, the process logs `GUARDRAIL_UNCONFIGURED_WARNING` once at cold start, every
    Converse call runs without prompt-attack filters, and the embedded text is embedded and stored as composed.
    An embeddings `InvokeModel` carries no guardrail of its own, so a producer that embeds file-derived text
    screens it first with `bedrockGuardrail.apply_guardrail_to_texts` (`ApplyGuardrail`, source `INPUT`, texts
    batched ten blocks / 20,000 characters per call) and embeds and stores the returned `GuardedText.text` — the
    masked output — never the composed text; a `blocked` verdict is not embedded and is reported skipped
    (`skipped: content filter`, a results record `analysis-skipped.json` or `embedding-skipped.json` with code
    `BedrockGuardrailIntervened`, never `execution.status.json`), the way the analysis side reports one. The builder grants
    `bedrock:ApplyGuardrail` on the guardrail ARN to every function that names it (`grantApplyGuardrail`), and
    `infra/test/pipelines/systemGenAiMetadataGuardrail.test.ts` pins the three grantees and no others; the asset
    summary's `summarizeAsset` (built beside it, `systemGenAiAssetSummaryFunctions.ts`) is granted the same
    guardrail for its one prompt and for screening a structured-output tool answer as OUTPUT.
    `BEDROCK_MAX_TOKENS` and `BEDROCK_TEMPERATURE` (`bedrockModels.inference`; temperature absent when it is
    `null`, and absent or blank means the request carries none) are set on `generateMetadata` and
    `segmentAnalyze` and read through `analysisCommon.max_tokens_from_env` / `temperature_from_env`;
    `segment_handler.py` cannot import `analysisCommon`, so it restates the two readers and its suite pins them
    equal. `BEDROCK_TEXT_MODEL_ID` (requests without an image) is on `generateMetadata` and `summarizeAsset`
    (the asset summary's one text request; empty means the analysis model): every window request carries
    frames, so `segmentAnalyze` never reads it. `ANALYSIS_MODEL_SUPPORTS_IMAGES` is on `constructPipeline` and `generateMetadata`;
    false makes `constructPipeline` set the state's `renderImages` false and `analysisModelSupportsImages`
    false, and the media branch then writes no video window plan (`VideoSegmentChoice` routes past the Map)
    and records `sys_media.videoSegments` with the reason instead.
    `VIDEO_SEGMENT_SECONDS` and `CONTENT_CHUNKING` are **not**
    environment variables: they are `{{tag}}` keys of the default template
    (`vamsSchema/templates/system-genai-metadata-default.json`) that `constructPipeline.py` resolves into
    the state's `videoSegmentSeconds` (0 = whole-file analysis only) / `contentChunking` (default `true`),
    which the media container reads from its payload with the same defaults.

## Direct Stamped Writes

A pipeline that writes into an asset itself, rather than staging outputs for the workflow's write-back, stamps each object with `build_workflow_provenance_metadata(database_id, asset_id, change_user_id, workflow_id, workflow_execution_id)` (`backend/backend/common/workflows/workflowProvenance.py`) using the asset row's `databaseId` and `assetId` exactly, and sets `ACL: bucket-owner-full-control`. The helper returns the six keys `databaseid`, `assetid`, `vams-changesource` (`workflowExecution`), `vams-changeuserid` (`SYSTEM_USER` when none is given), `vams-changeworkflowid` and `vams-changeworkflowexecutionid`, and raises `ValueError` for an empty id. The pipeline vendors a byte-identical copy of the module (standard library only), guarded by an md5-parity test after `backendPipelines/system/genAiMetadata/lambda/tests/test_sysgenai_vendored_copies.py`.

The SYSTEM Asset Data Catalog pipeline (`system/assetDataCatalog/lambda/`) infers a catalog schema from the files of an asset with `catalogInference.py`. It reads only through the `read_range` and `read_object` callables its caller passes, makes no AWS call, never decodes message bytes and never evaluates file content, and every size, row, column, file, nesting and time bound is a named constant with a boundary test. `catalogResolve.py` applies the resolution order, `folderExclusivity.py` decides `inPlace` against `extract`, and `schemaEvolution.py` classifies column changes. The pre-flight `dataCatalogPreflight.py` (standard library only) is canonical in `backend/backend/handlers/addon/assetDataCatalog/` and vendored byte for byte, with an md5-parity test. ROS 2 `.db3` bags are read by `catalogSqlite.py` (a bounded SQLite file reader that never imports `sqlite3`; the stdlib module is a test-only oracle) and `catalogRosDb3.py` (topics, definitions, messages, per-message zstd); definitions resolve in-file, then `ros2Definitions/<distro>.json` (generated by `tools/generateRos2Definitions.py` from pinned public repositories, drift-checked), with a producer sidecar `ros2-message-definitions.txt` between the first two (untrusted, 8 MiB, `parse_sidecar`; one built definition at most 1 MiB and 256 sections, all builds of a sidecar at most 8 MiB, a refused type is envelope-only, the run guard runs inside `Sidecar.get` and between topics; inference pins its SHA-256 as `definitionsSha256` on each db3 table and the extractor skips with `sidecarChanged` when it differs) and `.db3.zstd` streamed to disk by `zstd_to_file` (work directories are `<prefix><pid>-...`; `remove_stale_directories` clears those of dead processes before a new one is made) (header size and window checked first, output cut while writing), then envelope-only. The image's dependencies (pyarrow, mcap, protobuf, zstandard, lz4) are locked in `uv.lock` and exported to the hashed `requirements.txt`; it installs no ROS package, and `rosbags` is a test-only requirement in `ci/suite-settings.json` (the bag fixture writer). A parse error of a file is `unreadableFile` for that file, but an error raised by the caller's readers is `InferenceReadError` and fails the run. The document stops growing at `DOCUMENT_BYTES_BUDGET` (the files of the tables left out are `documentTooLarge`), a table the schema would refuse is dropped with its files reported, the skipped list is capped (`MAX_SKIPPED_ENTRIES`, the rest counted as `moreSkipped`), and the writer must write `validated_schema_bytes(document)`. Its commit (`commitCatalog.py`) is the only step that calls AWS Glue and the only one that changes what Athena reads: a test that changes the commit's order of the S3 swap, the Glue swaps, the guarded ASSET update and the row writes must keep `test_sysdata_catalog_guarded_commit.py`'s crash and compensation cases passing (every Location names a folder that holds data after any step); the end-to-end driver `tests/sysdata_catalog_pipeline_driver.py` runs the handlers gate to report on moto. **Entry script:** `catalogEntrypoint.sh` starts the ROS 2 job with `python -c "import sys, ros2Job; sys.exit(ros2Job.main())"`, never `python -m ros2Job`: a module started with `-m` is `__main__`, a second copy beside the `ros2Job` that the handler modules import, and their handlers register into the copy `main` does not read (every job then ended `handlerNotAvailable`). `ros2Job.py` also hands over to the imported copy when it is run as `__main__`. `tests/test_sysdata_catalog_entrypoint.py` runs the real script in a subprocess (`tests/sysdata_catalog_entrypoint_world.py`: the script's own `exec` line, its working directory, moto started by a `sitecustomize` in the child) and fails on the old line; a branch that adds a handler module adds a tiny bag of its kind to that test, and no module started with `python -m` may be imported by another.

The pipeline's camera extractor (`catalogCamera*.py`, `catalogContainerMessages.py`) turns ROS 2 camera topics of a bag into an image set; it is off and runs only as the `camera` kind of the ROS 2 batch job (`ros2Camera.py` registers it in `ros2Job.py`). It parses hostile bags and media, so keep its bounds: every message length checked before use, the pixel cap before any array, the compressed size from the header before `load`, caps for frames, bytes and time, topic names sanitised with a hash suffix before they become keys, and reason codes and counts only in reports and logs. Tests: `tests/test_sysdata_catalog_camera_*.py` (CDR, images, extraction, the entry, and a memory-limited child process). Pillow and numpy are image dependencies; nothing else of the catalog imports them.

**Ranged reads of bags above the whole-file bound (`catalogRangeReader.py`, `ros2.rangeReads`).** The Fargate extractor (`fargate_limits()` in `catalogExtract.py`) skips a file above `FARGATE_MAX_FILE_BYTES` (64 GiB) as `fileTooLargeForExtractor` unless the deployment sets `DATA_CATALOG_ROS2_RANGE_READS_MAX_BAG_BYTES` (64 to 512 GiB) and `DATA_CATALOG_ROS2_RANGE_READS_MAX_SECONDS` (60 to 6,000, the item deadline); a missing or out-of-range value leaves ranged reads off. Then an `extract`-mode MCAP or plain `.db3` of at most that size is read where it is: `VersionedRangeSource` (a `catalogSqlite.PageSource`) issues `GetObject` with `Range` and the pinned `VersionId` only (no new permission), keeps an LRU window of 64 MiB (16 MiB pages for MCAP, 1 MiB for `.db3`), checks every answer's version id, ETag and `Content-Range` total against the head (`ObjectChanged` -> reason `objectChanged`, a skip like `sourceVersionMissing`), retries throttling, 5xx, dropped connections and short bodies up to six times with 0.5 s doubling waits capped at 8 s and jitter (then `ExtractReadError`, never a verdict on the file), and stops at three times the object size in fetched bytes (`extractLimitExceeded`). `RangeFile` gives the MCAP record reader its `read`/`seek`/`tell`; `_read_db3` takes the source directly. No `sha256` is computed (the identity is the object's own checksum or null); the Parquet parts wait in the work directory under a 150 GiB budget. `.db3.zstd`, ROS 1 bags, `inPlaceCheck` items and the Lambda extractor never read by range. The failed-file fingerprint includes the two variables only when set. The ROS 2 batch job kinds (camera, point cloud, conversion) still download their source (up to 100 GiB). Tests: `tests/test_sysdata_catalog_range_reader.py`, `_range_extract.py`, `_range_memory.py` (fixtures `sysdata_catalog_range_fixtures.py`: a fake S3 with `Range` and `VersionId` over a lazily generated sparse object).

A ROS transform topic (`/tf`, `/tf_static`) gets one more inferred table with one row per transform (`catalogTransforms.py`, `"derive": "tfTransforms"`), appended after every other table; the topic's own table is unchanged (#3190).

Bucket sync never rewrites such an object: it attributes the version by the asset location that holds its key, tags it and writes one history row, whose change source and workflow columns come from the stamp (`workflowExecution`; an unstamped write reads `direct`). The stamp is also what trigger chaining reads, so `chaining_allows_trigger` refuses the writing workflow. The pipeline also lists each write in `execution.outputs.json` ("Listing Direct Writes"), so the execution's output files name it. S3 user metadata takes ASCII only: botocore refuses a stamp whose `assetid` holds non-ASCII characters (`ParamValidationError`), so a direct write for such an asset must not be attempted with the stamp as built.

## Preserving Relative Paths for Asset-Adjacent Outputs

When a pipeline writes output files that correspond to a specific input file (e.g., `.previewFile.X` thumbnails), the output **must preserve the input file's relative path within the asset**. The process-output step expects outputs at the same relative location as the input so it can move them to the correct final location in the asset bucket.

-   An asset file's key is the asset's root key followed by the file's relative path: `{assetRoot}{relative_path}/{filename}`, where the relative path has zero or more subdirectories. The root is usually `{baseAssetsPrefix}{assetId}/`, but an asset created on an existing bucket folder (`bucketExistingKey`) keeps that folder as its root, so its keys need not contain the asset ID.
-   The output paths (`outputS3AssetFilesPath`, etc.) point to the run's output folders, not to the asset. The process-output step writes each file it finds there to the same relative path within the asset: the key below the folder is the path in the asset without its leading `/`, every segment kept, so `{files}/x.glb` (the folder, then `/x.glb`) is written to `//x.glb`, the file whose key has an empty segment right after the asset's folder, and `{files}x.glb` to `/x.glb`; `.metadata.json` and `.attribute.json` files under the metadata folder follow the same rule (#2126).
-   Containers must include the input file's relative subdirectory in the output S3 key: `{outputDir}{relative_subdir}{filename}.previewFile.X`, where `relative_subdir` is `""` or ends in `/`. The subdirectory is the folder of the input's manifest `relativePath` with only its first `/` removed, threaded as `inputRelativePath` (see [`assetId` Threading](#assetid-threading)); the key is searched for the asset ID only when a launch carries no `relativePath`.
-   Keep every empty segment. `//pump.e57` (an empty segment right after the asset's folder) is its own file in the empty-named folder `/`, so its outputs are staged at `{outputDir}/pump.e57...` and the process-output step writes them to `//pump.e57...`; removing every leading `/` stages them at `{outputDir}pump.e57...`, beside the other file `/pump.e57`, and overwrites its preview, metadata or versions. `/a//pump.e57` keeps `a//` the same way. A key joiner that strips each segment (`"/".join(s.strip("/") for s in ...)`) drops them too, so append `relative_subdir` to the output folder as it is. `backendPipelines/tests/test_pipeline_input_asset_location.py` (Cosmos) and each built-in pipeline's suite check `/x`, `//x`, `///x`, `/a//b` and `/sub/y`.

```
Input key:  xd130a6d6.../test/pump.e57
Output dir: {outputS3AssetFilesPath}

✅ Correct output: {outputS3AssetFilesPath}test/pump.e57.previewFile.gif
❌ Wrong output:   {outputS3AssetFilesPath}pump.e57.previewFile.gif  (relative path lost)
```

## Fetching Files an Input References

A container job role usually reads every asset bucket, so a path written inside an uploaded file (a glTF URI, a USD sublayer/reference/payload or texture path, an OBJ `mtllib`, an FBX texture name) is untrusted input that could pull another asset's content into this one's output. `preview/3dThumbnail/container/preview_pipeline/dependencies.py` is the worked example (allowlist validation):

-   Accept only relative paths that, normalised against the referring file's directory, stay inside the input's asset prefix: `dependencies.confinement_root` takes the manifest's `assetRootS3Key` when it is in the input's own bucket and a proper prefix of the key, then the key up to the `assetId` segment, then the key with its `relativePath` removed from the end (an asset on a `bucketExistingKey` folder, or a file an earlier step wrote, which sits in the run's output files folder at that path), else the input's own directory. An `assetRootS3Key` without a trailing `/` is a single-file asset (`common/assetLocations.py`): its object is confined to its companion folder `{key}/` and sits at its file name there (`dependencies.relative_to_root`), never to the object's parent directory, which holds keys the asset does not hold; 3D Basic's `referenced_files.confinement_root` takes the same root as its `asset_root`. Reject absolute paths, `..` escapes, any URI scheme, control characters and values over 1,024 characters. Percent-decode only formats whose references are URIs (glTF), and check the decoded value.
-   Bound the fetch: a file count, a byte total from HeadObject before each download, a free-disk check, and a recursion depth for formats whose fetched files reference more files (USD layers).
-   Mirror the input and each fetched file at its asset-relative path under one local root, confirm with `realpath` that the local path stays under it, and skip — never fail on — a rejected or missing reference. Report what was skipped: one WARNING summary listing each skipped file with its reason (quoted with `repr`), grouped by what the loss costs (geometry layers from a USD layer's composition arcs to USD layer files, never from layer or prim metadata such as an `assetInfo` `identifier` or `customLayerData`, which stay unreported; data files, value clips included; textures and other files; read only `asset`-typed attributes to classify, never geometry samples), and a completion message that says the output is incomplete (`dependencies.IncompletePreview`). When the run has a results folder, also write one small, bounded result document there (`preview-incomplete.json`: the message, the counts by kind, at most 100 entries with a `truncated` flag, asset-relative paths, and for a reference refused as outside the asset only its reason and at most a sanitized base file name, never a bucket, host or folder), so the run's Output Results show it; a prim type the loader does not draw (points, curves, patches, planes, tetrahedral meshes) is named in the log and added to the same document as `counts.skippedPrimTypes` and `skippedPrims` only when present (the final document is held to the size cap by shortening the file list; a document without them is unchanged), so the document of every other run is unchanged; a complete run writes none, and a failed write is a WARNING, never a failed run.
-   When a third-party tool opens the referenced files itself (splat-transform reads an `.lcc2` scene's chunk files by the names its description lists), check every name the description lists before the tool starts, and refuse the conversion when one would leave the work directory or a needed file is missing. Do not rely on the fetch having skipped it: the tool would still open the path. `format_handlers/splat_handler.prepare_lcc2` is the worked example.
-   To render a whole scene, use `resolve()` in the same module rather than the thumbnail's one-pass `fetch_referenced_files`: discovery downloads only the documents that name further files and sizes the rest with HeadObject, pinning each version it returned; the fetch then downloads at those versions, so a file replaced mid-run never mixes two versions into one scene. Between the phases a caller can compare the predicted bytes with its budget and re-route the run (the SYSTEM GenAI Blender branch hands an over-budget scene to its Fargate job). Every bound stops the walk instead of failing it, and the run receives a `DependencyReport` (fetched, missing, refused, cycles, the bound that stopped it, the graph) for its manifest. The SYSTEM GenAI Blender image carries a byte-identical copy as `containers/blender/scene_dependencies.py`, pinned by `system/genAiMetadata/lambda/tests/test_sysgenai_vendored_copies.py`: edit the thumbnail module, then `cp` it over the copy.
-   Ask only for the files the loader or tool reads, and report only what it uses: an `.lcc` scene's `shcoef.bin` only when splat-transform reads it (`format_handlers/lcc_meta.lcc_data_files`, the same test as its reader) and never its `environment.bin`; an FBX's texture names are fetched but never reported in the thumbnail's incomplete preview, since its FBX loader samples no textures (`dependencies.KIND_UNSAMPLED_TEXTURE`); the scene report `resolve()` returns still lists a missing one, because Blender's FBX importer loads them. Each collector entry is `(name, percent_encoded, required, kind)`: a three-element entry reads its third element as `required`. Load the fetched files through a resolver confined to the same local root (`format_handlers/mesh_handler.asset_resolver` for glTF and OBJ), not one rooted at the input's folder: otherwise a `../` reference the fetch accepted is refused by the loader, while one outside the asset must still be refused.
-   Files an operator names in the run configuration, rather than files an input references, are validated where the run starts and again in the container, and a bad path, a missing file or a selection over the limits fails the run instead of being skipped, because the task asked for those files. `simulation/isaacLabTraining` (`trainingConfig.stageAssetPaths`) is the worked example: `lambda/openPipeline.py` resolves the paths against the manifest's asset root and counts files and bytes before the Batch job is submitted; `container/utils/aws/staging.py` lists them again, checks free disk and `realpath`, and exports the staging folder to the task as `VAMS_ASSET_FILES_DIR`. Both leave out every key that a location of another asset stored inside the asset holds, from the manifest's `assetNestedLocations`, so those files neither match a path nor count toward the limits, and both refuse the run when the manifest does not list them; the container reads the list from the step's manifest (`inputManifestS3Location`), never from the job configuration. Both repeat the core `normalize_location`, `_is_preview_of`, `contains`, `candidate_locations` and `deeper_holder`; `backendPipelines/tests/test_isaaclab_stage_location_rule_matches_core.py` holds them to `backend/backend/common/assetLocations.py`. The evaluation checkpoint and the environment package follow the same rule however the run names them: checkpoint discovery passes over a nested asset's files, a `checkpointPath`, `customEnvironmentPath`, `policyS3Uri` or `customEnvironmentS3Uri` that a nested location holds is refused, and an unknown list refuses all five routes. An explicit `s3://` address must be in `bucketAsset` under `inputAssetLocationKey` and name a key below it (`run_asset_file_uri`). The relative paths, and the part of an address below the asset root, must also be a plain path to one file (no URI scheme, `?`, `#`, backslash, control character, encoded `%2e`, `%2f` or `%5c`, `.`, `..` or empty segment; `run_asset_file_path_problem`, the same in both copies), discovery passes over a file that rule refuses, and the container applies it again; `openPipeline` lists the job configuration fields it resolved in `runAssetFiles` (an evaluation always names `policyS3Uri`, and a run with a package names `customEnvironmentS3Uri`), and the container's `require_run_asset_files` checks them against the manifest before anything is downloaded. A custom environment package comes only from the saved template: `openPipeline` refuses a `customEnvironmentPath` or `customEnvironmentS3Uri` that a JSON input file's `trainingConfig` sets, and one set on a run whose step manifest has `customTemplateOverrideUsed` true or does not carry it (`require_saved_template_environment`); `executeWorkflow` writes that field for the first step and `interimPipelineTracking` for a later step, from the step's configuration record. Cosmos Transfer's control input (`controlPath`) follows the same rule for one file: `vamsExecute` accepts only a file path relative to the asset root (no URI scheme, backslash, control character, `.`, `..` or empty segment, at most 1,024 characters) and the container checks it again and joins it to the manifest's `assetRootS3Key` in `assetRootBucket` before anything is fetched. A run whose manifest entry names no asset root has no control path: the run fails, and the container does not guess a root from the input key. Cosmos 3's `COSMOS3_CONTROL_PATH` keeps its `s3://` form and is held to the same root: `vamsExecute` and the container accept only the root's bucket and a key under it (no `.`, `..`, empty segment, backslash or encoded `%2e`, `%2f`, `%5c`; exact case). Both pipelines also refuse a control key that a location of another asset stored inside the root holds, from the manifest's `assetNestedLocations` (written by `executeWorkflow` and `interimPipelineTracking` with `fileAttribution.manifest_asset_nested_locations`), and refuse every control path when the manifest does not list them (no field, no readable record, `locations` null); the container reads it from the step's manifest (`inputManifestS3Location`), never from the definition. The launch functions and containers repeat the core `normalize_location`, `_is_preview_of` and `contains`; `backendPipelines/tests/test_cosmos_control_location_rule_matches_core.py` holds them to `backend/backend/common/assetLocations.py`. A pipeline that downloads the run's whole input prefix leaves out the same files: GR00T (`genAi/nvidia/gr00t`) passes `inputAssetRootBucket`, `inputAssetRootS3Key` and `inputManifestS3Location` through `vamsExecute`, `openPipeline` and `constructPipeline`; its container reads the list from that manifest, leaves the locations out of the `aws s3 sync` (`--exclude` patterns that keep a folder location's trailing `/`, escape glob characters and, for a single-file location, also cover the keys below it and its previews), then walks the downloaded tree with the core rule and stops the run if it finds a held file (`remove_nested_files`). It refuses a `datasetPath` or `checkpointFolder` that a nested location holds, passes over a held `gr00tOutput_*` folder when it looks for the newest checkpoint, checks `checkpointFolder` as a plain folder path, and refuses the run when the manifest does not list the locations (before the model restore). `backendPipelines/tests/test_gr00t_location_rule_matches_core.py` holds its copies of the rule to the core, and `test_nested_location_sites.py` also fails for a module that syncs `inputS3AssetPath` without the nested locations.
-   Configuration values a pipeline hands to a third-party script, as command-line arguments or environment values, are held to their accepted form (input validation by allowlist) where the run starts and again in the container: a name from the tool's own list at the pinned commit, a whole number or a number parsed within bounds, `true` or `false`, or a short list of plain names that cannot start with `-`. A value without its form fails the run with a message that names the field, never the value, and the command is built from the checked values only. GR00T N1.7 (`genAi/nvidia/gr00t`) is the worked example: `containerN1.7/n1_7_config.py` and `n1_7_profile.py`, with byte-identical copies in `lambda/` (`backendPipelines/tests/test_gr00t_n1_7_profile_twins.py`). `vamsExecuteGr00tFinetunePipeline` checks the merged template and metadata values with `n1_7_config.check_values` (each value present, no defaults and no two-field rule) and `n1_7_profile` before the job is queued; the container's `normalize` applies every rule after the asset's `gr00t_config.json` is merged, and the fine-tune and evaluation commands are built from the normalized values. `evalModalityKeys` is also held to the action keys of the dataset's `meta/modality.json`.

In code comments and docs, name the security guidance a check follows in plain words (input validation, secure XML parsing, least privilege); do not cite internal control or record ids.

## Parsing XML From Uploaded Files

An uploaded XML file (COLLADA, 3MF, any XML sidecar) can carry a DTD that expands entities without bound or an external entity that reads local files or URLs. Parse it as `preview/3dThumbnail/container/preview_pipeline/format_handlers/xml_mesh_handler.py` does (secure XML parsing): an `xml.parsers.expat` parser whose `StartDoctypeDeclHandler`, `EntityDeclHandler`, `UnparsedEntityDeclHandler` and `ExternalEntityRefHandler` raise, with `SetParamEntityParsing(XML_PARAM_ENTITY_PARSING_NEVER)`, feeding an `ElementTree.TreeBuilder`. Never call `ElementTree.parse`/`fromstring` or `lxml` on input. The C-accelerated `ElementTree.XMLParser` does not expose its expat parser, so the handlers cannot be set on it. Check a zip-based input's central directory (total uncompressed size against free disk, compression ratio per member) before decompressing it (`utils/archive.py`). A format whose elements reference one another (3MF components, COLLADA `instance_node`) also bounds its expansion; see [Sizing a Container's Work to Its Task](#sizing-a-containers-work-to-its-task). The SYSTEM GenAI media image, which has no `xml_mesh_handler`, parses the XML parts of Office files and of the generic zip probe with `defusedxml` and reads every zip member through `media_extractors/common.read_zip_member`, which refuses, without decompressing it, a member whose central-directory size is above `ZIP_MEMBER_READ_MAX_BYTES` (4 MiB).

## Reading a File's Header, Not the File

A pipeline whose facts all live in a file's header (a TIFF's directories) reads that header by ranged GETs of the S3 object at the run's version, never the whole file and never a pixel. `media_extractors/raster.py` is the worked example, over `media_extractors/s3_ranged.RangedS3Reader` (a seekable file object that serves a read from the bytes a previous GET returned and refuses a read past its byte or request bound):

-   Walk the structure with `struct` under limits before a library decodes anything: a directory count, the entries in one directory, the bytes of any single array the library loads whole (tifffile loads the strip and tile offset arrays, strings and `SubIFDs` eagerly), and a total for all of them. Compare every declared count and offset with the object's size before reading or allocating, so a tag that claims gigabytes is refused by arithmetic and not by running out of memory.
-   A header past a limit, or bytes that are not the format, end the header read without failing the run. For a TIFF neither result is georeferenced, so the handler gives the `.tif` or `.tiff` the `image` path and keeps no `sys_raster` (`handler.py`: only a result `raster.is_georeferenced` accepts keeps the `raster` class); `offsetsTruncated` stays internal to `extract_raster`.
-   Decode the first image with the library only when the walk passed, and hand the library the reader positioned at 0 (tifffile takes a file object's current position as the start of the file). A library's convenience default can invent a value (tifffile reports `nodata` 0 for a file with no `GDAL_NODATA` tag): read the tag itself.
-   A footprint comes from one shared helper (`media_extractors/geo_reproject.py`): longitude-first axis order, edges densified, an antimeridian crossing cut into a `MultiPolygon`, no footprint for an extent containing a pole, and no footprint (never an assumed WGS84) for a CRS that does not resolve.

## Sizing a Container's Work to Its Task

A Batch/Fargate container sizes its work to the limits of the task it runs in rather than to a tier name or a constant, so it stays inside whichever job size started it. `preview/3dThumbnail/container/preview_pipeline/resources.py` is the worked example:

-   Memory is the smallest of three bounds, each read when it can be: the cgroup limit (`/sys/fs/cgroup/memory.max`, v1 `memory/memory.limit_in_bytes`; "max" or a near-2^63 value means unlimited), the task memory the orchestration passes, and physical memory. The cgroup alone is not enough: on AWS Fargate the container's cgroup sets no limit and physical memory is the micro-VM's, larger than the task (31 GiB read on a 16 GiB task), so every memory-derived budget comes out too large. The thumbnail state machine therefore passes each tier's memory override as `VAMS_TASK_MEMORY_MIB` beside `VAMS_COMPUTE_TIER` (`resources.task_memory_bytes`). CPUs come from the scheduler affinity capped by `cpu.max` (v1 `cpu.cfs_quota_us`/`cpu.cfs_period_us`). `os.cpu_count()` alone reports the host's CPUs inside a quota.
-   Derive work budgets (points, triangles) from both, and set `LP_NUM_THREADS` (Mesa llvmpipe) to the CPU count before the first GL context exists.
-   Bound what a library allocates for the work, not only what it returns. VTK's `vtkQuadricClustering` allocates its grid densely (88 bytes per bin, occupied or not) and counts the bins in a C `int`, so a grid sized from the triangle budget alone overflows at the shipping budgets and aborts the process with an uncaught `std::bad_alloc` that no `except MemoryError` sees. `geometry_budget.py` also bounds the grid by the task's memory (`cluster_bin_limit`) and keeps the grid arithmetic in pure functions a test checks at each tier's budget without allocating.
-   Charge a path's own copies to that path. The renderer draws a mesh coloured per face from a copy with three corners per triangle, which measured up to 475 bytes per triangle at render against the 200 `BYTES_PER_TRIANGLE` charges. Measure such a cost on every task shape the configuration allows, not only the default: it was highest on 2 vCPU. `geometry_budget.apply_budgets` therefore holds such a mesh to `resources.cell_colour_triangle_limit` (the triangles that keep the measured peak within 60% of memory). Raising the shared constant instead would cut the budget of every mesh. The same holds for a cache a loader keeps for the whole load: the USD loader decodes each texture at most `MAX_TEXTURE_SIDE` pixels on its long side and holds the decoded textures to `usd_handler.texture_cache_limit` (a share of task memory), past which a texture is not read.
-   Bound how far an instancing format expands before any budget applies. A 3MF component, a COLLADA `instance_node`, a STEP assembly component or an FBX model connected to several parents may place the same child several times per level, so a few-KB file describes 2^depth placements and a depth limit alone allows billions. Each walk counts its nodes and placed geometry against one `format_handlers/scene_limits.SceneLimit` (the triangle budget, three vertices per triangle of it, 1,000,000 nodes) and parses each object or geometry once (input validation). Where a library expands the scene itself (OCCT's STEP transfer visits every placement; Assimp builds every FBX model placement and copies instanced geometry), count the placements from the file before handing it over (`cad_handler.assembly_occurrences`, `format_handlers/fbx_scene.scene_size`) and refuse a file over the bound. A recursive native parser can also be exhausted by nesting depth alone, independent of placement count: in the same pass `fbx_scene.scene_size` refuses an FBX whose scopes (ASCII) or node records (binary) nest past a fixed depth (`MAX_FBX_NESTING_DEPTH`), since the reader descends into each level as it opens. A library call that follows input-authored links recursively has the same exposure: `UsdShadeInput.GetValueProducingAttributes` overflows the C stack on a chain of tens of thousands of connections, so `usd_handler._input_value` follows them one at a time (`GetConnectedSources`) with a visited set and at most `MAX_CONNECTION_HOPS`. When a stage still expands past the point budget, read a deterministic sample of its gprims and instances (the USD handler counts the stage first, from the real tessellated vertex counts, without tessellating it): the items holding the outermost bounds, the items cheaper than a quarter of the average (at most a quarter of the budget and 500,000 items; thinned by the same spread past that), and an evenly spread share of the rest that takes what is left of 90% of the budget, so the sample never reaches the cap, so the preview covers the whole scene instead of the first prims read; below the budget nothing is sampled. A USD stage's rig root is left out only when it is 50 times the default prim and holds a camera and a light; a prop uploaded without its shared rig folder renders correctly but is still listed as an incomplete preview naming the missing rig layer, which is harmless because the rig is never drawn.
-   Check the input size plus output headroom against `shutil.disk_usage` before downloading, and fail with a message naming both sizes; do not keep a fixed maximum-size constant.
-   Download with a `TransferConfig` (parallel ranged GETs) on a client whose `max_pool_connections` is at least its `max_concurrency` (`utils/s3_utils.py`): botocore pools 10 connections, and urllib3 discards the connection of each concurrent request beyond the pool and reconnects. Stream line-oriented inputs from S3 (`get_object` + `iter_chunks`, resuming with a `Range` header after a dropped stream) and sample as they are read (`format_handlers/point_streams.py`).
-   Log a compute-tier environment variable when the orchestration sets one, but never branch on it; log each phase's duration (`utils/timing.py`).

## Pinning a Container's Dependencies

Install a container's dependencies so that two builds of one commit ship the same code. `preview/3dThumbnail/container/Dockerfile` is the worked example:

-   Python packages come from the hashed `uv export` of the directory's `uv.lock` (direct dependencies are in `pyproject.toml`; the export's header carries the command that regenerates it), installed with `pip install --require-hashes --only-binary :all:`. The export is `requirements.txt`, or `requirements.lock` where the Dockerfile installs that name (CAD STEP agent, video SOP BOM, zip archive, coordinate transform, Potree and Isaac Lab training): the CI audit regenerates it from the lock and fails on a difference, so no second, hand-made source of versions exists.
    -   A Lambda container image follows the same rule: the SYSTEM GenAI Blender image (`system/genAiMetadata/containers/blender/Dockerfile`) and media image (`system/genAiMetadata/containers/media/Dockerfile`) install their hashed `requirements.txt`, and the 3D render Lambda image (`preview/3dThumbnail/container/Dockerfile.lambda`) the hashed `lambdaImage/requirements.txt` (its own uv project, because it needs other versions than the Fargate image), with `--require-hashes --only-binary=:all:`. The Potree PDAL image installs `requirements.lock` into the interpreter its entrypoint runs; its conda build environment comes from `pdal-build.explicit.txt` and is outside the lock.
    -   An image whose Python set is decided by an upstream repository's own requirements installs from one hashed lock per image, of the image's WHOLE installed set (the Image to 3D images, `genAi/imageTo3d/container/locks/<model>/`: `pyproject.toml`, `uv.lock`, the hashed exports `requirements.lock`, `requirements-build.lock` and `requirements-gpl.lock`, `frozen-set.txt`, `out-of-lock.json` and `upstream/*.recorded`). The set comes from a build of the image before the lock existed (`pip freeze --all`, kept as `frozen-set.txt`; for SAM 3D, whose development image no longer built, from uv's resolution at the `exclude-newer` cutoff in its `pyproject.toml`) and is written into `pyproject.toml` as `constraint-dependencies` by `locks/tools/sync_constraints.py`, so the lock reproduces the shipped versions and nothing moves unless `relock.md`'s "Move something on purpose" moves it. A dependency the image never runs is left out with an `override-dependencies` entry `"<name> ; sys_platform == 'never'"` (no platform matches it, so uv drops the package and everything only it needs) and a comment naming why it is unused, and the Dockerfile imports the modules a job runs at build time so leaving out a package the job needs fails the build: Stable3DGen leaves out gradio, which only the upstream demo `app.py` imports, and so installs pillow 13. One shared lock cannot do this: a shared file installed after upstream's own requirements moved numpy, pillow and scipy under images that compile extensions against them. The Dockerfile installs the build lock, then the main lock (`--require-hashes --no-deps`, torch from the explicit PyTorch index with `--extra-index-url`), then the GPL pair only when `ENABLE_GPL_MESH_REPAIR` is `true`; packages built from a pinned clone (torchmcubes, nvdiffrast, utils3d) are listed in `out-of-lock.json` and installed with `--no-deps --no-build-isolation`; a clone whose files carry no hash of their own (utils3d) also records `treeSha256` there, which the Dockerfile compares with the SHA-256 over the clone's tracked files; a prebuilt wheel (the TRELLIS.2 flash-attn wheel) is a `name @ <wheel URL>` line of the lock under the audit's allowed prefix, and the CUDA index of torch is per image (cu128, cu124 for TRELLIS.2, cu121 for SAM 3D). SAM 3D also locks its conda environment: `conda-explicit.txt` is upstream's `environments/default.yml` with `#sha256:<hex>` on every package line (micromamba 1.5.8 verifies it and refuses a mismatch; a line without one would install unchecked, so the Dockerfile fails on it), and kaolin, which PyPI does not carry, is NVIDIA's wheel checked by its SHA-256 (`wheelSha256` in `out-of-lock.json` instead of a commit). The shared `container/requirements.txt` and `vams_utils/requirements.txt` are gone; the container and benchmark test suites install the shared pipeline dependencies from the `imageto3d` group of `backendPipelines/ci/uv.lock` (`requirements-imageto3d.txt`, named in `ci/suite-settings.json`). Right after the upstream clone `locks/tools/check_upstream_requirements.py` compares the clone's requirements files (and SAM 3D's environment file) with the recorded copies, and after the last install `locks/tools/check_installed_set.py` plus `pip check` fail the build on any package that is missing, extra or at another version. Before any image is built, `locks/tools/check_resolvable.py` resolves each image's three exports together with the packages' real metadata (a hash-checked dry-run install, `uv pip install --dry-run --require-hashes` with the build lock as `--build-constraints`, for the image's Python, `x86_64-manylinux_2_35` and its PyTorch index; `uv pip compile` ignores `--hash` pins, so a source distribution the resolution builds, and the backend it is built with, would otherwise run unchecked), so an `override-dependencies` pin that a locked package's own requirements forbid, which `uv lock` accepts but `pip check` refuses, fails in CI (`container/tests/test_lock_exports_resolve.py`, marked `network`: an index that cannot be reached is retried once and then skips the image with uv's message, so only a conflict or another uv error fails). A package with a local version label (`torch==2.10.0+cu128`) is audited as its public release. `infra/test/pipelines/imageTo3dLocks.test.ts` holds each converted image to this; re-lock steps are in `genAi/imageTo3d/container/locks/tools/relock.md`.
    -   A container built on a vendor base image that ships its own Python packages (the Isaac Lab image, `simulation/isaacLabTraining/container/`) is a uv project whose `pyproject.toml` holds the base image's frozen package set (`base-constraints.txt`, the `pip freeze` of the digest-pinned base image) as `constraint-dependencies`, so the hashed `requirements.lock` export never changes a package the base ships. Regenerate `base-constraints.txt`, then the `pyproject.toml` constraints, then `uv lock` and the export, whenever the base image digest moves. MoviePy 1.0.3 publishes no wheel, so the Dockerfile builds it from its hashed source archive (`--no-binary moviepy`) with `--no-build-isolation`: the build uses the setuptools the base image ships, which `base-constraints.txt` pins, instead of a build environment fetched from PyPI without hashes.
-   npm tools come from a committed `package-lock.json`, installed with `npm ci`.
-   A release tarball (Node.js) is downloaded at a fixed version and its SHA-256 is checked in the same `RUN`.
-   Compilers and build tools stay in a builder stage; the runtime stage copies only the installed results, from the same digest-pinned base image.
-   Each stage's package-install `RUN` runs `apt-get update && apt-get upgrade -y` before `apt-get install -y --no-install-recommends` and removes the package lists in the same layer. The digest pin fixes the Debian packages at the day the digest was built, so the upgrade is what brings in the security updates published since; AWS Batch on AWS Fargate patches the host, not the image. `preview/3dThumbnail/container/tests/test_thumbnail_dockerfile_security_updates.py` holds both stages to it.
    -   Debian packages are the exception to "the same code": the upgrade layer takes what Debian has published on the build day, so two builds of one commit can differ in Debian patch level, and the build log's `apt-get upgrade` lines list what moved.
    -   A deployed image takes later Debian updates only when the container directory changes and the build runs on a cold cache: `ecs.AssetImage.fromAsset` skips the build when the directory's asset hash is already in the CDK bootstrap ECR repository, and Docker reuses the cached upgrade layer, whose instruction and digest-pinned parent do not change and which comes before every `COPY`. To take new updates deliberately, move the digest, or rebuild with `--no-cache` after a change to the container directory.
-   The Amazon Linux 2023 Lambda images (`public.ecr.aws/lambda/python:3.12`: 3D Basic Conversion, the 3D thumbnail `Dockerfile.lambda`, the SYSTEM GenAI metadata Blender and media images) do not run a blanket upgrade. Their `dnf` is locked to the Amazon Linux release the digest was built from, so the security updates come from moving the digest. A package whose update is in a later release only is upgraded by name from one named release (`dnf upgrade -y --releasever=<2023.x.yyyymmdd> <packages>`), which keeps two builds of one commit on the same packages; drop those names once the digest carries the versions. `tests/test_lambda_image_named_release_upgrades.py` holds each `dnf`, `microdnf` or `yum` command of a `RUN` in every Lambda-base Dockerfile to it, in shell or exec form and also behind `env`, `sh -c` or `bash -c`: each upgrade names one dated release (no `latest`) and exact package names (no blanket upgrade, no `distro-sync`), any other command that sets `--releasever` (an `install`, say) names a dated one, and an option the test does not know, written before the command word, fails it rather than being read as the command. It reads simple commands only: not a `RUN` heredoc, a subshell, an `if` or `{ }` block, a shell option before `-c` (`sh -o pipefail -c`), or other wrappers such as `nice`, `timeout` or `xargs`.
-   The Ubuntu images on NVIDIA bases (Isaac Lab training, `simulation/isaacLabTraining/container/`, and the Cosmos images, `genAi/nvidia/cosmos/{3/container,predict/containerv2.5,reason/container,transfer/container}/`, the runtime stage of FoundationFlow, `genAi/nvidia/foundationflow/container/`, and GR00T, `genAi/nvidia/gr00t/containerN1.7/`, all on Ubuntu 24.04) take their security updates (glibc and shadow) as one `RUN` that pins them; in the Cosmos images it follows the system-dependency install. The step writes a sources file holding one `https://snapshot.ubuntu.com/ubuntu/<YYYYMMDDTHHMMSSZ> <codename>-security main` entry per dated snapshot and points both `apt-get` commands at that file alone (`-o Dir::Etc::SourceList=<file> -o Dir::Etc::SourceParts=-`), so the step reads no other apt host; for each pinned source package it upgrades every installed package built from it (read with `dpkg-query`, selected on the installed status whatever the want flag, so a held package stops the build: apt changes no held package under `-y`) to the exact fixed version with `--only-upgrade`, removes the package lists, fails the build when the installed package names differ from those before the step (it adds and removes nothing), and then fails it with `dpkg --compare-versions <installed> ge <fixed>` when a package is below its fix. A dated snapshot is a fixed package set, like a named Amazon Linux release; the live archive lists only its newest version, so an exact pin against it would fail once Ubuntu publishes a later one. Move the version and the snapshot timestamp together, to a snapshot that lists the version. A moved version or snapshot meets the repository's 7-day release-age rule (`min-release-age = 7` in `.npmrc`, `exclude-newer = "7 days"` in the uv projects): the version was published to the `-security` pocket at least 7 days before the timestamp of a snapshot that lists it. The step reads a second snapshot only when no single one lists every pinned version at that age (Isaac Lab: glibc 2.39-0ubuntu8.13 is listed up to 2026-12-23 only, shadow 1:4.13+dfsg1-4ubuntu3.4 reached 7 days after that); apt takes a version from the first entry that lists it, so the newer snapshot comes first and each package is fetched from a snapshot that meets the age rule for it. Go back to one snapshot when one lists every pinned version. Drop a package's pin once the base digest carries its fix: with such a digest the pin no longer upgrades anything, and against a newer version it is a downgrade, which apt refuses under `-y`, so the build fails. `tests/test_ubuntu_image_snapshot_upgrades.py` holds both images to it, the snapshots, the exact text of the sources entries, the selections, the empty-selection guards, the package-name check and the floors' failing branches included.
-   A package manager used only to install a tool is removed in the builder stage, in the `RUN` that used it, so the runtime image does not ship it: npm, npx and corepack arrive with the Node.js tarball and are deleted after `npm ci` installs `splat-transform`, because the pipeline runs only `node`. The same test file holds the Dockerfile to it.
-   A conda environment comes from conda's explicit format (one package build per line with its SHA-256, `conda list --explicit --sha256`), created with `conda create --file`, which installs without a solve: `preview/pcPotreeViewer/container/pdal-build.explicit.txt`, whose header holds the command that regenerates it. `infra/test/pipelines/pipelineImageLocks.test.ts` holds the pip-locked and conda-locked images to their locks.
-   Every base image is pinned by digest, whatever its registry (Docker Hub, `public.ecr.aws`, `nvcr.io`), and every `git clone` checks out a 40-hex `ARG` with `git checkout --detach`, verifies it with `test "$(git rev-parse HEAD)" = "${ARG}"` and records `VAMS_UPSTREAM_COMMIT`, in one instruction. `infra/test/pipelines/containerBuildSources.test.ts` (the build-pin guard) asserts the digest for every Dockerfile under `backendPipelines/` (each `FROM`, `COPY --from=<image>` and `ARG`-supplied base) save the exemptions it names with their reasons, the clone pin for the images it names, and that every download in the Image to 3D images is checked with `sha256sum -c` in the same instruction.
-   HuggingFace repositories (Image to 3D) are pinned too: `genAi/imageTo3d/container/hfguard/hf_pins.py` maps every repository a model, a background-removal backend or an upstream library loads to a commit, and its guard holds `huggingface_hub`'s `hf_hub_download` and `snapshot_download` to those commits in the container process and, through the `sitecustomize` beside it that `run_upstream` puts first on `PYTHONPATH`, in every upstream process. A call with no revision or `main` gets the pin; a repository with no pin, or a request for another revision, is refused. The guard is what covers the loads VAMS does not write, such as a library fetching an encoder's configuration. A new model or backend adds its repositories, and the ones its library loads on its own, to that table; `tests/test_hf_pins.py` fails for a declared repository with no pin, and a run fails naming any other. `trust_remote_code` runs the pinned commit's code, so read a new commit's code files before moving its pin.

## Files a Model Input References

A model format can keep part of the model in other files: glTF/GLB buffers and images, an OBJ's
`mtllib` and the `map_Kd` textures the MTL names, a PLY `TextureFile`. A pipeline that loads such a
model downloads the input at its asset-relative path and fetches those files from the **input's own
asset** beside it before loading; downloading the selected file alone loses them, and renaming it breaks
`../` references.

Every reference is untrusted input, because the pipeline role reads every asset bucket (input
validation by allowlist). Accept a reference only when it is a relative path that, normalised against
the referring file's directory, stays inside the input's asset prefix; reject absolute paths, `..`
escapes, URI schemes and control characters before any Amazon S3 call, and bound the file count, byte
total and depth. Collect each name exactly as the loader will ask for it, so the fetch requests, and its
warnings name, only files the loader reads: trimesh's OBJ loader asks for one material library, the
rest of the line after the first `mtllib` anywhere in the text (spaces included), and its MTL parser
asks only for each `map_Kd` value, the rest of its line. Hand the loader a resolver that serves **only**
the fetched files and refuses every other name, so a reference outside the asset is refused or skipped,
never read.

The 3D Basic Conversion applies these rules in `conversion/3dBasic/lambdaContainer/referenced_files.py`
(`resolve_reference` for the path rules, one collector per format, `ConfinedResolver`). It FAILS on a
glTF/GLB buffer (the geometry) and skips a material library or texture image with a warning naming it
(`Reference.required`).
A skipped name is never in the resolver's set, and every name looked up counts toward the file limit,
found or not. Real-trimesh coverage runs in a child interpreter (`tests/test_3dbasic_real_conversions.py`)
since sibling modules stub `trimesh`.

trimesh decodes model text (OBJ, MTL, ASCII STL, XYZ, glTF, a GLB's JSON chunk) through
`util.decode_text`, which falls back to `charset_normalizer` when the text is not UTF-8. In an image that
does not install it, as the 3D Basic Conversion's does not, such an input ends the run with `No module
named 'charset_normalizer'`. The 3D Basic Conversion therefore reads that text as UTF-8 first, in
`check_input_text` (`lambda.py`) before the reference fetch, and fails with a message saying the file could
not be read rather than guessing another encoding (#910). The SYSTEM GenAI metadata pipeline's Blender
image does not install it either, but there trimesh only adds the `sys_*` attributes it can measure
(`meshAttributes.compute_trimesh_attributes`): a load that fails, non-UTF-8 text included, is a warning on
the run and the attributes come from Blender's own import. A new pipeline that loads model text through
trimesh and fails the run when the load fails does what the 3D Basic Conversion does. Read an image's lock
file before assuming either behaviour for another pipeline.

The 3dBasic Lambda-container pipeline logs through `lambdaContainer/common/logger.py`, which is **not**
in the `customLogging/logger.py` byte-identity set and redacts only `authorization`. Its handler
therefore checks `TaskToken` before it logs anything and never logs the event
(`tests/test_3dbasic_task_token_logging.py`). The 3dBasic
`.dockerignore` keeps `tests/`, the lock and project files and caches out of its `COPY . .`.

**3D Basic Conversion image: how a model is read and written.** `lambdaContainer/lambda.py` is the handler
and does all Amazon S3 traffic; the parsing runs elsewhere:

-   `requirements.txt` is the export of the image's lock **with hashes**, and the Dockerfile installs it with
    `pip install --require-hashes`. The image is a uv project (`pyproject.toml`, `uv.lock`; the optional STEP
    input is the `step` group, exported to `requirements-step.txt`): re-lock and re-export it as the developer
    guide's "Add or change a dependency" section says (Managing Python Dependencies in `developer/setup.md`),
    and bump the base image digest as the Dockerfile comment says. The lock covers Linux and macOS and CPython
    3.12 to 3.14, so the hashed export installs on a developer machine too.
    `tests/test_3dbasic_image_build_inputs.py` holds the two files, the hashes and the install flag together.
-   `size_check.py` refuses an input before it is downloaded. The handler reads the size with `HeadObject` at
    the launch version and compares it with a limit derived from `AWS_LAMBDA_FUNCTION_MEMORY_SIZE` and the
    free space of `/tmp`, using a per-format expansion factor (`MEMORY_EXPANSION_FACTORS`). The factors are the
    peak resident memory of a load and export divided by the input size, measured with the installed
    trimesh and numpy; re-measure them when either moves a major version (the module docstring lists the
    method and the figures). The same limit, less the input, bounds the files that carry geometry (buffers,
    material libraries). Texture images are budgeted apart, by decoded pixels (`texture_budget_bytes`,
    `TEXTURE_MEMORY_FACTOR`; `referenced_files.decoded_image_bytes` reads the header only), because an image's
    memory follows its pixels and not its file size. A reference left out for size is collected in
    `FetchReport.skipped_for_size`, and `lambda.incomplete_message` puts it in the run's completion message
    (the handler's `body`), so a run never reports plain success with fewer textures.
-   `conversion_worker.py` loads and exports the model in a child process started by `run_worker`: scrubbed
    environment (`worker_environment`: no `AWS_*`, `HOME=/tmp`), `RLIMIT_AS` set to the function memory plus
    `ADDRESS_SPACE_OVERHEAD_BYTES` (OpenBLAS reserves about 1.5 GB of address space at start, so a limit at the
    function memory alone refuses inputs the size check allows), and a wall-clock limit from
    `context.get_remaining_time_in_millis()` less `WORKER_RESERVE_SECONDS`. The worker imports neither boto3 nor
    trimesh at module level and creates no AWS client. A format added to the handler is parsed in
    `convert_model`, never in `lambda.py`. An OBJ output gets its materials renamed `material_<n>` first
    (`rename_materials`), because trimesh 5 writes a texture file and the `newmtl` line from the material's own
    name, which a glTF leaves free text (`/`, `:`, `..` broke the export); GLB and glTF outputs keep the names.
    A non-user worker failure logs the child's traceback from `worker.stderr` and the run's error is a generic
    message (the detail stays in the log); the work folder's path is stripped from every reported message. The
    worker is a fresh interpreter per run (about 0.4 s of start and imports); do not fork it from the handler,
    which would hand it the function's credentials in memory.
    Hardening the parent keeps (each has a test in `tests/test_3dbasic_worker_hardening.py`): `lambda.py` calls
    `prctl(PR_SET_DUMPABLE, 0)` at import so the child cannot read `/proc/<ppid>/environ` or attach to it;
    `exported_files` uploads only regular files with one name (`os.lstat`, `S_ISREG`, `st_nlink == 1`) and fails
    the run on anything else; `reap_stray_processes` (Lambda only) kills every other process of the user that
    started after the function process, so nothing outlives the worker; `conversion_worker.apply_limits` fails
    the job when `RLIMIT_AS`, `RLIMIT_FSIZE` (`size_check.file_size_limit_bytes`) or `RLIMIT_CORE` cannot be
    set; the input is read with `IfMatch` (the ETag the size check read) or its pinned version, and its size is
    compared with that check; `remove_work_dir` removes the work folder or fails the run.
    Residual exposure: the child shares the user and the network namespace of the function, so it can reach
    any network the function reaches, including the Lambda runtime API (a fixed loopback address, which does
    not return credentials). Process isolation here cannot close that without extra capabilities.
-   `scene_limits.py`, `archive_guard.py` and `xml_guard.py` are vendored from the 3D thumbnail container
    (`preview/3dThumbnail/container/preview_pipeline/`), because a build context holds only its own directory.
    `tests/test_3dbasic_vendored_guards.py` compares each with its canonical file apart from the import lines; a
    fix goes into both.
-   Handler-flow tests replace `run_worker` with `tests/inprocess_worker.py`, which runs `convert_model` with a
    stubbed trimesh. The real worker is covered by `tests/test_3dbasic_worker_process.py` and the real
    conversions; the built image by the golden suite below.
-   `tests/test_3dbasic_golden_round_trip.py` converts a generated fixture of every accepted input format to every
    written output format with the built image under the Lambda runtime interface emulator, against moto for
    Amazon S3. `tests/golden/run_golden.sh` builds the image and runs it (the `conversion-3dbasic-golden` job in
    `ci.yml` does the same); `GOLDEN_DUMP_DIR` writes the outputs, so two images compare byte for byte. A format
    added to `SUPPORTED_INPUT_FORMATS` or `SUPPORTED_OUTPUT_FORMATS` needs its fixture or column there.
-   Formats beyond what trimesh reads and writes by itself are in `model_formats.py` (load and export, called by
    `convert_model`) and `usd_io.py` (OpenUSD on `usd-core`, imported only when a USD file is read or written, so the
    worker's other runs do not pay for it). Every XML document (a DAE file, the parts of a 3MF) goes through
    `xml_guard`'s hardened parser (`model_formats.check_xml_safe`, a streaming parse that builds no tree) and a 3MF
    package through `archive_guard.check_archive` before a loader reads them. A USD file's layer references are walked
    by `usd_io.confine_dependencies` before the stage opens (relative, inside the input's directory, among the fetched
    files, at most `MAX_LAYERS` layers and `MAX_DEPTH` deep); a layer that fails the walk fails the run, a texture
    that fails it is left out and logged. A scene read from USD is bounded with `SceneLimit` and fails, rather than
    truncates, when it expands past it. The OpenUSD validators (`UsdValidation`, since `ComplianceChecker` is not in
    the `usd-core` wheel) run over every written USD file in `tests/test_3dbasic_usd_and_guards.py`; a new USD
    attribute type that the validators reject is a test failure, as `varname` as `token` was.
-   Units and up axis are `units_axes.py` (pure functions, no model library): `Options.from_config` reads the four
    optional input-configuration keys (`sourceUnits`, `targetUnits`, `sourceUpAxis`, `targetUpAxis`; a missing or
    empty value is the default), `validate_request` refuses an illegal combination before the download, and `plan`
    returns the scale, rotation and what the output declares (`worker` applies it with `apply_transform` and writes
    it into the USD stage, the DAE `<unit>` and `<up_axis>`, or the 3MF `unit` attribute). glTF is metres and Y up and
    3MF is Z up whatever is asked. The values and defaults are the template enums; `tests/test_vams_schema_bundle.py`
    reads them out of `units_axes.py` and compares. The default options must not change an existing conversion.
-   The references of USD layers and packages, COLLADA documents and FBX files are read by
    `reference_collectors.py`, vendored definition by definition from the thumbnail's `dependencies.py`
    (`tests/test_3dbasic_reference_collectors.py` compares each with its canonical source; a fix goes into both).
    They run in the worker child as a `mode: scan` job: `referenced_files.fetch_referenced_files` takes a `scan`
    callable, and `lambda.py` passes one that batches every queued file of a scanned format into one child run, so
    no USD or XML parse happens in the process that holds the credentials. For those formats nothing is required:
    a reference that cannot be used is recorded in `FetchReport.skipped_entries` with its kind, and the worker
    (`usd_io.confine_dependencies`) removes every asset path of a loose layer that is not a fetched local file
    with `UsdUtils.ModifyAssetPaths` before the stage opens, which is what makes skipping safe. A `.usdz` cannot
    be edited, so an unsafe layer path in one still fails. REFERENCE_HANDLING and MISSING_REFERENCES are parsed
    by `units_axes.Options` with the unit options; `validate_request` refuses package without `.usdz`,
    convert-linked without a USD layer input and `.usdc`/`.usda` output, and either with a unit or axis
    change. `incomplete_result.py` writes `conversion-incomplete.json` (the shape and caps of
    `preview-incomplete.json`) to the manifest's `outputs.results` prefix and builds the completion message
    and the MISSING_REFERENCES fail refusal.
-   FBX is read by the Assimp command-line tool (`/opt/assimp/bin/assimp`), which the Dockerfile's
    `assimp-builder` stage compiles on the same base image digest from a shallow clone of the release tag,
    failing unless `git rev-parse HEAD` is the pinned `ASSIMP_COMMIT` (Assimp publishes no prebuilt Linux tool
    and no source archive of its own; GitHub's generated tag archives are not byte-stable, so pin a commit,
    never an archive hash; `ASSIMP_REPO` is the mirror override; the tool also needs the assbin and assxml
    exporters to link). Before it runs, `model_formats.check_fbx_scene` sizes the scene with `fbx_scene.py`
    (vendored byte for byte from the thumbnail's `format_handlers/fbx_scene.py`, drift-tested in
    `tests/test_3dbasic_vendored_guards.py`) against `SceneLimit` and `MAX_FBX_NESTING_DEPTH`.
    `model_formats._load_fbx` runs it from the worker child, so it inherits the child's limits and scrubbed
    environment, converts to GLB in a folder beside the input and loads that through the `ConfinedResolver`;
    the unit comes from the file's `UnitScaleFactor` (`fbx_meters_per_unit`), Assimp applies the up axis.
-   COLLADA and USD scenes are sized from the file before their loader expands them
    (`lambdaContainer/expansion_bounds.py`, container-only). `model_formats.check_collada_scene` counts the
    nodes, vertices and triangles `trimesh` places for `instance_node` and nested `node` elements (one node and
    one mesh for each primitive element of each geometry placed), from the
    hardened XML parse and a memoised count over the node graph, and refuses a scene over the bound or one
    that places a node inside itself. `usd_io.read_usd` counts the prims `Usd.Stage.Open` composes from the
    layers' prim specs and arcs (references, payloads, inherits, specializes, sublayers, variants; an
    instanceable prim counts once, its shared content once per prototype) before it opens the stage, and
    refuses a scene over the bound or one whose prim composes itself. Both use
    `expansion_bounds.max_scene_nodes(memory)` (1,000,000 on the 10,240 MB function, in proportion above
    that, from the same memory input as the input size limits), the value of `scene_limits.MAX_SCENE_NODES`;
    the job carries it as `max_scene_nodes` and the conversion passes it as `SceneLimit(max_nodes=...)`.
    `read_usd` also takes a `deadline` (a share, `model_formats.USD_READ_TIME_SHARE`, of the job's
    `tool_timeout_seconds`) checked for every prim of the walk. A refusal names nodes or prims, not memory. `model_formats.apply_plan` transforms a scene through
    `_apply_scene_transform` (trimesh's `Scene.apply_transform` rebuilds its graph cache per node).
-   STEP is opt-in: `ENABLE_STEP_INPUT` (build argument and environment variable, from
    `app.pipelines.useConversion3dBasic.enableStepInput`) installs `requirements-step.txt` (the export of the
    lock's `step` group). `lambda.py` refuses a STEP run before any S3 call when the variable is
    not `true`. `step_limits.py` is the thumbnail CAD handler's placement count, vendored with a drift test in
    `tests/test_3dbasic_step_input.py`. cascadio writes metres and keeps Z up. `run_golden.sh` with
    `GOLDEN_STEP=1` builds and tests the STEP image and asserts the default image holds no Open CASCADE files.
-   `model_formats.prune_for_output` removes curves (kept for glTF/GLB only) and points beside triangles (for
    the triangle-only outputs) before an export: a STEP file's edges and annotations load that way.
-   The image has no SciPy, and trimesh falls back to O(vertices x faces) loops for some work without it,
    above all `Trimesh.vertex_normals`. Outputs that always write normals (USD, COLLADA) take them from
    `vertex_normals.angle_weighted_vertex_normals` (NumPy, the same weighting); do not read
    `mesh.vertex_normals` on the conversion path, and do not fill the normal cache for OBJ/PLY/glTF, whose
    exporters write normals only when cached. `tests/test_3dbasic_no_scipy.py` converts a 163,842-vertex mesh
    to every output in a child with SciPy blocked, under a time bound; this suite's CI environment is built
    from `requirements.txt` and has no SciPy either.
-   A glTF, OBJ or MTL output names its companions with the placed names too (#1722): after the export and before the upload, `placed_references.place_companion_references` rewrites `.gltf` `buffers[].uri` / `images[].uri`, `.obj` `mtllib` and the `.mtl` `map_*`, `bump`, `disp`, `decal` and `refl` file arguments, for a reference that names a file of the export, using `usd_io.apply_output_path_extension`. Without an extension nothing is read; a folder-style extension changes no relative reference; `.glb` and the other embedded formats are not opened. `tests/test_3dbasic_placed_references.py` exports real models with trimesh, places the files as the write-back does and checks that every reference resolves.
-   A loose USD output's companions are written beside the layer, and every reference a loose layer holds is
    written with the path the file will have once the write-back inserts the run's output path extension
    (the manifest's `outputTarget.fileBaseExecutionPathExtension`) before each file's own name
    (`usd_io.placed_reference`, used by `write_usd` and `convert_linked` as they write). Never reopen a
    written layer to fix its paths afterwards: a large layer loaded a second time under the worker's
    address-space limit crashes the run (rule 7). `normalize_output_path_extension` and
    `apply_output_path_extension` in `usd_io.py` are vendored from
    `backend/backend/common/workflows/outputPathExtension.py` (drift test in
    `tests/test_3dbasic_output_prefix.py`). `usd_io.dependency_graph` (convert-linked) follows composition
    arcs, value clips and asset-typed attributes only, never layer or prim metadata such as a component's
    `assetInfo` identifier.
-   `size_check.OUTPUT_EXPANSION_FACTORS` (by output, then input) applies instead of `MEMORY_EXPANSION_FACTORS`
    where an output needs clearly more memory per input byte (USD and COLLADA). Each entry is the pair's
    measured peak per input byte times 1.26, the margin the input factors keep. Measure in the built image (no
    SciPy), and keep the peak at the limit under about 85 percent of the function memory: a 330 MB STL admitted
    for USDA peaked at 5,307 of 5,308 MB before the table existed. The function runs at 10,240 MB
    (`CONVERSION_MEMORY_SIZE_MB` in `conversion3dBasicFunctions.ts`, not the shared `LAMBDA_MEMORY_SIZE`); the
    factors are per input byte, so they hold at any memory, but check a changed memory size with the
    worker's own limits (`RLIMIT_AS` = memory + 2 GiB) and keep `CONVERSION_EPHEMERAL_STORAGE` above every
    memory limit (the disk check divides free `/tmp` by 4.5). The refusal names the output format. A format
    added to the handler needs its input factor and the pairs that need more.
-   Tests that convert real files (`test_3dbasic_new_formats.py`, `test_3dbasic_units_axes.py`,
    `test_3dbasic_usd_and_guards.py`) need real trimesh and usd-core, so `tests/conftest.py` imports them before the
    modules that stub `trimesh` in `sys.modules` are collected.

VAMS reads a Lambda step's log group only for lines that contain the workflow execution id, so a line
that names no run path (a referenced-file warning, for one) is missing from the run's log in VAMS. The
3dBasic handler therefore puts the body's `workflowExecutionId` on every line with
`logger.append_keys` after the task-token check, and remove it with `remove_keys` first thing in each
invocation, because a reused execution environment keeps the logger's keys
(`tests/test_3dbasic_execution_id_logging.py`). A module
that logs on the handler's behalf creates its logger as a Powertools child of the handler's service
(`safeLogger(service=<handler's service>, child=True)`), so its
lines go through the handler's formatter and carry the same keys; a logger with a service of its own
does not.

## Reporting Failure on a Task-Token Pipeline

A pipeline registered with `waitForCallback: "Enabled"` receives an AWS Step Functions task token, and the
workflow's task stays `RUNNING` until something reports against that token. The pipeline owns both outcomes:
`SendTaskSuccess` on completion and **`SendTaskFailure` on every failure route**. A route that returns or
raises without reporting leaves the workflow task pending for its full `taskTimeout` — hours on the GPU
pipelines — and the run reads as in-progress the whole time.

Both halves are required, and each is inert without the other:

-   **The handler** calls `SendTaskFailure` from every path that can fail — each `except` block _and_ every
    early `return` that emits a 4xx. A pre-invoke rejection (a manifest that resolves to the wrong file
    count, an unreadable input configuration) is the common case: the container never starts, so nothing
    else can report.
-   **The CDK lambda builder** grants `states:SendTaskFailure` on the `vamsExecute` function itself. Check
    the function, not the file — a builder file often grants it on `openPipeline`/`pipelineEnd` while the
    `vamsExecute` builder lacks it, which reads as present to a file-level grep:

    ```bash
    awk '/export function build.*VamsExecute/,/^}/' <builder>.ts | grep -c SendTaskFailure
    ```

    Without the grant the call raises `AccessDeniedException`, the handler logs it, and the task hangs
    exactly as before — the only difference is one log line.

A nested `RequestResponse` invoke needs its own result check on top of those two halves. A Lambda that
RAISED still returns `StatusCode` 200 — the failure is reported in `FunctionError` — so a
`StatusCode`-only check reads a failed launch as success, no route reports the token, and the callback
task blocks until `taskTimeout`. Copy the guard verbatim rather than re-wording it, so the copies stay
comparable (canonical copy: `multi/modelOps/lambda/vamsExecuteModelOps.py`):

```python
if lambda_response.get('FunctionError'):
    raise Exception(
        "Invoke Open Pipeline Lambda Failed: " + str(lambda_response.get('FunctionError')))
```

That propagation is also why, **in the nested-invoke pipelines**, `openPipeline`'s
`abort_external_workflow` deliberately does NOT wrap its own `send_task_failure` in try/except.
Swallowing it there returns a payload-level 400 under a clean invoke — a shape the caller does not
inspect — so the failed callback becomes invisible and the task hangs for its full `taskTimeout`. Letting
it propagate is what sets `FunctionError`, which makes the caller report the token under the
`vamsExecute` function's own role: a second attempt under a different identity. A duplicate
`SendTaskFailure` against an already-failed token raises `TaskDoesNotExist` inside that handler's own
wrapped abort, which only logs. Both directions are pinned by
`preview/pcPotreeViewer/lambda/tests/test_open_pipeline_function_error.py`.

The scope of that rule is the `FunctionError` channel, so it holds only where a **lambda** invokes
`openPipeline`. Where `openPipeline` is a state machine **state** instead — a `tasks.LambdaInvoke`, as in
`simulation/isaacLabTraining` — there is no calling lambda to inspect a result, and Step Functions fails
the state directly on a raise. Wrapping the callback is then correct, and `isaacLabTraining`'s
`lambda/tests/test_open_pipeline_task_failure.py` pins it: a failing callback must not mask the original
error. The discriminator is one grep, not a judgement:

```bash
grep -rn "InvocationType" <pipeline>/lambda/*.py    # hits -> nested invoke, do not wrap
```

Report the token before propagating, so the original error still reaches Amazon CloudWatch, and make the
call conditional on a token being present: a direct invoke carries none and must not fail inside the
callback helper. In the abort helpers the `cause` is truncated to 256 characters to match the peer
implementations — that is a pre-invoke rejection, whose whole message is one sentence. A handler that
reports a finished JOB's outcome carries the child's own output instead, so it bounds that text itself to
fit the 32768-character `cause` limit; `multi/rapidPipelineEKS`'s CHECK_JOB path is the example, and its
`POD_LOG_TAIL_MAX_CHARS` is deliberately far larger than 256.

A value over either `SendTaskFailure` limit (`error` 256 characters, `cause` 32768) is rejected by the
service — botocore checks only the minimum length — and the rejection lands in the callback's own
`except`, so the token goes unreported exactly as if no callback had been written. A route that forwards
an error it did not compose (a `PipelineEnd` handler passing on the state's `$.error`) cannot know its
size. `multi/rapidPipelineEKS/lambda/taskFailureBounds.py` is the pattern: every `send_task_failure` in
that pipeline's `consolidated_handler.py` and `openPipeline.py` takes its `error` and `cause` from
`bounded_task_failure`, which returns a value within its limit unchanged, keeps the head of a longer one
(a Lambda error body puts the message first) with a `... [truncated from N characters]` marker inside the
limit, and converts a non-string with `str()`. `tests/test_rapidpipeline_eks_task_failure_bounds.py`
holds every call to that form with a syntax-tree guard; it is durable, not temporary.

**3D Basic Conversion image: the `batch-cad` target (issue 2852).** A third Dockerfile target, `docker build --target batch-cad`, holds NVIDIA's `usd-convert-cad` wheel (`app.pipelines.useConversion3dBasic.nvidiaCadConverter.enabled`). It is a separate stage on a digest-pinned Debian 12 slim Python 3.12 base, NOT on the Amazon Linux base, because the wheel is `manylinux_2_35` and the Amazon Linux 2023 stages carry glibc 2.34. The stage has no dependency on the others and they have none on it, and the `lambda` and `batch` targets never import or start it, but the CAD files sit in the one build context: `COPY . .` of the shared stage puts four inert files (`cad_formats.py`, `native_cad.py`, `native_cad_entry.py`, `native_cad_deps/requirements.txt`) into `/var/task` of the Lambda and standard Batch images, so those two images are NOT unchanged: their ids differ from the images before the worker change (a Dockerfile edit alone already moves the CDK image tag). Their behaviour does not change, and `tests/test_3dbasic_cad_drift.py` holds the import graph (keep `lambda` the last stage). Rules: the package layer runs `apt-get update && apt-get upgrade -y` first (`tests/test_3dbasic_native_cad_image.py`); the wheel is installed with `--require-hashes --only-binary=:all: --no-deps` from the pinned `NATIVE_CAD_WHEEL_VERSION` and `NATIVE_CAD_WHEEL_SHA256` build arguments into `/opt/cad-venv` (never into the main interpreter: the wheel bundles an OpenUSD that conflicts with `usd-core`); the license, notices and `PACKAGE-LICENSES/` are copied to `/licenses/native-cad/` by a layer that fails when any is missing; the stage runs as uid 10001. Make files readable in the layer that creates them (the `chmod -R a+rX /opt/cad-venv` is part of the install `RUN`): a later layer that changes modes copies the whole 1.9 GB environment up again. The install `RUN` also deletes the wheel's three bundled, unused copies of the Python runtime (`omni/converter/hoops/libpython3.12.so`, `libpython3.12.so.1.0`, `libpython3.so`) in the same layer, so they never land in a layer: the converter runs under the image's own Python 3.12, which provides `libpython3.12.so.1.0` (an `LD_DEBUG=libs` conversion loads only that one), while the bundled copy is an older patch level (3.12.13) that image scans flag and VAMS cannot patch. `test -f` checks fail the build if a wheel upgrade moves the files, and `usd-convert-cad --help` plus an import of `omni.converter.hoops` after the deletion fail it if the converter starts needing them; after a wheel bump, re-run the image tests with `VAMS_BATCH_CAD_IMAGE=<image>` and re-scan. A version bump is a deliberate edit of both build arguments and the test's expected hash, after re-reading the third-party notices. The entrypoint is `native_cad_entry.py`: `batch_entry.main` (the Batch task hardening, stop signals, exit statuses) with the worker `native_cad.py` in place of the mesh conversion. The Debian base has no boto3 (the Amazon Linux Lambda base does), so the stage installs the AWS SDK from `lambdaContainer/native_cad_deps/`: its own project, `pyproject.toml`, `uv.lock` and hashed `requirements.txt` (`uv export --frozen --no-emit-project --no-dev --no-annotate -o requirements.txt`). It is a separate lock on purpose: botocore requires `python-dateutil<3`, and resolving it together with `../uv.lock` moves python-dateutil from 4.0.0 to 2.9.0.post0, adds six and drops tzdata in the Lambda and standard Batch images, which this change must not do. The `python-dependency-audit` job finds the new directory through `git ls-files` (it has a tracked `uv.lock`), so no workflow edit is needed. The stage installs `../requirements.txt` first and the SDK's after it (so python-dateutil is the SDK's version in the `batch-cad` image only); `.dockerignore` keeps `native_cad_deps/uv.lock` and `pyproject.toml` out of the build context. The CDK side (`conversion3dBasicBatchTier-construct.ts`, `conversion3dBasicNativeCadCodeBuild-construct.ts`) adds an X86_64 job definition and, with `nvidiaCadConverter.useCodeBuild`, a CodeBuild build of this target only.

**3D Basic Conversion native CAD template and filters (issue 2852).** The CAD formats are reachable only through the `convert-native-cad-to-usd` template. A template's `overrides.inputFileFilters` REPLACES the pipeline's list for a run that uses it (`executionValidation.resolve_effective_pipeline_config`, the wizard's `resolveRestrictions.ts` does the same), it is not merged. So `vamsSchema/pipeline.json` keeps the mesh and STEP list (no CAD extension, held by `tests/test_3dbasic_cad_templates.py`), the seven mesh templates carry no override, and the CAD template carries its own allow list (the native CAD set, `*.prt.[0-9]` to `*.prt.[0-9][0-9][0-9][0-9][0-9][0-9]` and the same for `.asm` for versioned Creo names (`CREO_VERSION_MAX_DIGITS` = 6 in `cadFormats.py` and `cad_formats.py`, held equal to the filter by the drift test), so `part.prt.stl` is not admitted, and STEP). The execute wizard's Inputs step comes before the template step, so `web/.../wizard/resolveRestrictions.ts` offers the union of every template's filters until a template is chosen (`resolveStepConfig`); this PR departs on purpose from the #517 rule that no template carries filters, because the CAD list cannot live in `pipeline.json` without every mesh template accepting CAD. A CAD file chosen with a mesh template is refused at execute time by the core filter, before a run exists (`backend/tests/common/workflows/test_3dBasic_native_cad_template.py` runs `validate_execution` for every template and every extension). The CAD template's `configBody` writes a literal `"cadTemplate":"native"`; `openPipeline` calls `cadFormats.check_template` for a CAD input and refuses it, naming the template (`cadFormats.TEMPLATE_NAMES`), when the run's configuration does not carry the marker (a custom template body, a direct invocation). The AutoCAD and Revit template (`convert-autocad-revit-to-usd`, marker `"autocad-revit"`, filter `*.dwg`, `*.dxf`, `*.rvt`, `*.rfa`, `CAD_CURVES` default `off`, `CAD_METADATA` default `on`, `CAD_REVIT_DETAIL` 0 to 3) is in the same table and is held to the worker by `tests/test_3dbasic_autocad_revit_template.py` and `backend/tests/common/workflows/test_3dBasic_autocad_revit_template.py`; it is registered only with both `nvidiaCadConverter.enabled` and `nvidiaCadConverter.enableAutoCadRevitInput`. The template's drop-downs are the worker's options (`cad_formats.OPTION_KEYS`, `OUTPUT_TYPES`), an option with no worker default has no template default (the empty value keeps the converter's own default), and `test_3dbasic_cad_templates.py` runs every value through `CadOptions.from_config`. **Registration:** `infra/.../conversion3dBasic-construct.ts` lists the gated templates in `CONVERSION_3D_BASIC_GATED_TEMPLATES` and passes the ones whose switch is off as `excludeTemplateFiles` to `VamsSchemaRegistration`, which leaves them out of the upload, the import request and the schema hash (an off deployment's registration is unchanged). The importer never deletes a template, so turning the switch off later leaves the registered row in place; the launcher refuses a run of it naming the switch. Do not add a CAD extension to `pipeline.json`, and do not give a mesh template an `overrides.inputFileFilters`.

**3D Basic Conversion native CAD worker (issue 2852).** A CAD input never runs on the Lambda function. `lambda/openPipeline.py` calls `cadFormats.route` (the launcher's copy of the extension sets, in the same code asset), refuses a CAD file the deployment does not accept naming `nvidiaCadConverter.enabled` or `nvidiaCadConverter.enableAutoCadRevitInput` (before the extension list, so the message names the key), reads the input's size with a `HeadObject` at its launch version (`input_size_bytes`, the bucket's Region client), picks the smallest permitted job size with `computeTier.choose_cad_job_size` and starts the state machine with `nativeCad: true`, `computeTier: batch` and `forcedJobSize`. The state machine's first choice routes `$.nativeCad` to its own construct task, size choice and three Batch states (`ConversionCadBatchJob`, `...8Vcpu`, `...16Vcpu`) on the CAD job definition and the standard tier's queue; `constructPipeline` registers that definition's log streams (`CAD_BATCH_JOB_DEFINITION_NAME`, `CAD_BATCH_STATE_NAMES`). The worker (`lambdaContainer/native_cad.py`):

-   Not called from `lambda.convert()`: `native_cad_entry.py` runs `batch_entry.main` with `native_cad.Implementation`, which reuses `lambda.py`'s helpers (manifest and configuration readers, the Region-aware S3 clients, `download`, `uploadV2`, `worker_environment`, `worker_timeout_seconds`, `write_run_document`) through `conversion_service.load_implementation()`.
-   **Extension sets live in three places held equal by `tests/test_3dbasic_cad_drift.py`:** `cad_formats.py` (container), `lambda/cadFormats.py` (launcher) and the two CDK strings in `conversion3dBasicLauncherFunctions.ts`; so do the memory factors, the refusal text and the job-size ladder. STEP and STP are in none of them. `.prt` and `.asm` are shared by Creo, NX and Solid Edge (the converter decides by content); a versioned Creo name (`part.prt.16`) reads as `.prt`.
-   **Staging beside the input:** no format-specific reference collector (native files store component names in binary), so the worker lists the input's own folder and the folders below it, never above (`stage_siblings`): at most 1,000 files and 8 GiB, never the files of assets nested in the asset's location (`assetNestedLocations` from the manifest, with the core `normalize_location`, `_is_preview_of` and `contains` repeated and held to `backend/backend/common/assetLocations.py`), no preview files, and nothing at all when the nested locations are not known. Do not read a folder listing without the nested-location rule: another asset's files must not enter a run.
-   **Run:** `run_converter` builds the argument list with `cad_formats.build_argv` (one word per element, no shell, a view-layer name attached with `=`), runs it in its own session with the scrubbed environment, `RLIMIT_AS` (task memory plus 8 GiB: the converter needs 4 to 6 GiB of address space for a 3 KB file), `RLIMIT_FSIZE`, no core dump and the attempt deadline less the 90-second reserve; output is read to 4 MiB and redacted (`redact`: working directory, S3 addresses, control characters, 4,000 characters) before a log or a message.
-   **Success is exit 0, a non-empty output and at least one mesh or curve** (`Total Meshes in USD`, `Total Curves in USD`): an assembly without its components exits 0 with an empty USD, and a DWG without `cadCurves` on holds no geometry. Reader failures map to plain messages by code name (`cad_formats.ERROR_MESSAGES`; only `A3D_LOAD_FILE_TOO_OLD`, -10013, has been observed on a real file).
-   **Size:** `(0.9 x task memory - 1.5 GiB) / factor`, factors 50 (native), 50 (AutoCAD) and 75 (Revit) are assumptions measured only on files up to 1.3 MB (flat 0.9 GB memory); re-measure on a large assembly and change the three named constants (`NATIVE_MEMORY_FACTOR`, `AUTOCAD_MEMORY_FACTOR`, `REVIT_MEMORY_FACTOR`) in both copies. A Revit file of 2 GiB or more is refused on every size before the download. A DWG or DXF file over `AUTOCAD_MAX_BYTES` (250 MB, fixed, not a setting) is refused on every size before the download: a dense DXF mesh converts in a time that grows about with the 1.8th power of its size and reaches the 15,300 s attempt timeout near 325 MB (extrapolated from four measured points), well under the memory limit. Both copies hold the cap and `ATTEMPT_TIMEOUT_SECONDS`. A size refusal prints exact byte counts, and `openPipeline` sends the full text as the failure `cause` with a short `error`, so the run does not show it twice.
-   **Output:** the whole export folder is uploaded (`Textures/` included), in a folder named after the model when it holds more than one file; with a file-name output path extension the USD layers' asset paths are rewritten to the placed names (`place_usd_references`). `native-cad-result.json` and `conversion-run.json` go to the results folder.
-   Real-converter tests (`tests/test_3dbasic_native_cad_real.py`) run only inside the `batch-cad` image (the converter is absent elsewhere) on the repository's STEP fixtures and generated files; never commit a CAD sample.

**3D Basic Conversion image: the AWS Batch tier (#1732).** One image source builds two targets
(`docker build --target lambda|batch`; no `--target` builds `lambda`, the last stage, which is the function image
unchanged). Everything up to the `base-with-code` stage is shared (glibc, Assimp binary, locked wheels, the
`ENABLE_STEP_INPUT` argument, the conversion code); the `batch` target adds `USER 10001:10001` and
`ENTRYPOINT ["python", "-u", "batch_entry.py"]`, because a Batch job definition overrides a command and not an
entrypoint. The conversion is one function, `convert(data)` in `lambda.py`, which `lambda_handler` calls after the
envelope checks and `batch_entry.py` calls through `conversion_service.load_implementation()` (`lambda` is a
keyword, so no module imports that file by name). Do not copy conversion logic into the entry points.

-   **Where the limits come from.** `size_check.memory_limit_bytes` reads `VAMS_TASK_MEMORY_MIB` on a Batch task and
    `AWS_LAMBDA_FUNCTION_MEMORY_SIZE` on Lambda; `size_check.compute_tier` names the tier. The Batch job sizes are
    `size_check.BATCH_TASK_SIZES` ((4 vCPU, 30 GiB), (8, 60), (16, 120)); the launcher's `computeTier.JOB_SIZES` and the
    CDK construct's ladder, both added with the infrastructure change, must equal it. The attempt's
    time comes from `VAMS_ATTEMPT_DEADLINE` (epoch seconds) or `VAMS_ATTEMPT_SECONDS`
    (`conversion_service.attempt_deadline_epoch`, four hours by default). The scene triangle budget
    (`size_check.triangle_budget`, passed to the worker as `job["max_triangles"]`) is the constant 30 million on Lambda
    and `(0.9 x task memory - 300 MiB) / 270 bytes` on a Batch task (measured 266 to 279 bytes per triangle, USD to GLB),
    divided by the output's factor in `size_check.SCENE_TRIANGLE_FACTOR_BY_OUTPUT` (STL 1.45), never below 30 million. The vendored `scene_limits.py` is unchanged: the callers pass the budget in.
-   **Named results instead of errors.** The state machine sends `allowEscalation: true` on the Lambda attempt of a
    deployment with the tier. Then `convert()` returns `{"escalate": true, "reason": "size" | "memory" | "time", ...}`
    (`conversion_service.escalation_result`) for an input over the function's limits, a worker ended by SIGKILL
    (`WorkerKilledForMemory`), a worker out of time (`WorkerOutOfTime`) and a referenced file over the limits; the
    result carries the input's size, the size check's limit for each Batch job size and the memory a retry must
    exceed, so the launcher's `computeTier.choose_job_size` picks a size without holding any factor. An OPTIONAL
    referenced file the function's limits leave out (a large texture) also escalates when the flag is set, so the
    Batch run can include it; the job is sized from the input plus the declared (`HeadObject`) sizes of every
    referenced file found, fetched or not (`FetchReport.declared_bytes`), so the larger run does not skip it again.
    Without the flag the run completes as an incomplete conversion, as before. A 3MF whose declared uncompressed size
    (`size_check.check_uncompressed_size`, after the download and before any parse) is over the function's limit
    escalates the same way, with `inputBytes` the declared uncompressed size and the per-uncompressed-byte limits
    of each job size (`size_check.uncompressed_limits_by_task_memory`), but only when the largest job size admits
    it; otherwise it stays the refusal. Scene-expansion refusals (the COLLADA placement pre-count, the USD arc
    count before `Stage.Open`, the USD walk's node bound and deadline, `expansion_bounds.py`) never escalate:
    they bound the scene's structure, not the memory a larger task adds. On a Batch task the node bound and the
    3MF limit follow `VAMS_TASK_MEMORY_MIB` through `size_check.memory_limit_bytes()`, the COLLADA pre-count and
    the USD walk take the task's triangle budget, and the USD walk's deadline is 75 percent of the attempt's
    worker time. Without the flag
    (a deployment without the tier, a direct invocation, the Batch task itself) the same conditions raise the errors
    they always raised, with the same text. A format limit no memory lifts (`conversion_service.check_format_limit`: a PLY over
    4 GiB, whose loader keeps a 32-bit size) is refused before any download on both tiers and never escalated.
-   **Writer and reader bounds, both tiers.** `usd_io.check_array_bounds` runs before `write_usd` creates a stage:
    a `.usda` array whose text reaches 2 GB is refused (usd-core's text writer drops, without an error, any one array
    whose text is 2^31 bytes or more; measured whole at 2,146,875,055 bytes and dropped at 2,175,000,055, so the limit
    is the text size and not an entry count: ints are counted by their digits, a vec3f at 40 bytes, a vec2f at 27), and
    a `.usdc` or `.usdz` array over 0x7E000000 bytes (the
    LZ4 block limit) is refused because the crate would write and then fail at read. convert-linked to `.usda` applies
    the same text bound to each layer it will export (`check_layer_array_text`: ints counted by digits, other types
    estimated per entry, the message says "estimated"; the first `LAYER_SAMPLES_CHECKED` time samples of each
    attribute are read; a layer that cannot be opened is refused by name), before any file is written. The worker turns a crate's
    decompression failure into a `ValueError` saying the file could not be read (`conversion_worker.translate_error`).
-   **Worker environment.** `conversion_service.is_scrubbed` lists what the child never receives (`AWS_*`, `ECS_*`,
    `VAMS_*`, including `AWS_CONTAINER_CREDENTIALS_RELATIVE_URI` and `ECS_CONTAINER_METADATA_URI*`, which on Fargate
    address the job role's credentials); `worker_environment` applies it on top of the passthrough list.
-   **Run document.** `conversion-run.json` (`vams.conversion3dBasic.run/v1`: tier, task memory and vCPU, seconds per
    phase, and for a continued run its reason) is written under the run's results folder only when the request carries
    `allowEscalation` (a deployment with the tier) or the run is on Batch, so a deployment without the tier writes
    nothing new. It also carries `peakWorkerMemoryMiB`, the largest peak resident memory a conversion worker reported (measured; `requiredMemoryMiB` is the size check's estimate). A failed Batch run also writes it, with `failed: true` and the error line (`pipelineEnd` reads that line to tell the workflow why a job failed, dropping the exception type of user-facing errors, and summarises the job's status reason and exit code when there is none), then fails as before; a
    failed Lambda run writes none (its error is in the workflow).
-   **Launcher.** `conversion/3dBasic/lambda/` holds the callback form's Lambdas, deployed only with
    `useConversion3dBasic.batchTier.enabled`: `vamsExecuteConversion3dBasicPipeline` (what the workflow calls, in
    place of the converter), `openPipeline` (starts the state machine, registers its log and the converter's, and passes the
    pipeline execution id to the converter, which logs it beside the workflow execution id), `selectJobSize`
    and `constructPipeline` (the tier selector, and the job's `VAMS_CONVERSION_EVENT` and the container log
    source, registered under the Batch state the run is routed to),
    `pipelineEnd` (the only function that answers the workflow's task token), the selector module `computeTier`, and the
    vendored `manifestHelper` and `customLogging`. The builders are in
    `infra/lib/nestedStacks/pipelines/conversion/3dBasic/lambdaBuilder/conversion3dBasicLauncherFunctions.ts`, each with
    its own `states:SendTaskFailure` grant (`infra/test/pipelines/taskTokenFailureGrants.test.ts`). The container's
    contract with them: the converter never receives the workflow's task token, the Batch task gets only locations in
    `VAMS_CONVERSION_EVENT`, and the job role has no `states:` permission. The job definition sets no ECS init
    process: `batch_entry.py` is the task's PID 1, so the descendants reparented to it are reaped (`reap_orphans`),
    and it makes itself non-dumpable before the worker starts (`harden_process`), so a worker child of the same user
    cannot read its environment -- the task's credential endpoint -- through `/proc/1/environ`. It sets
    `AWS_REGION` / `AWS_DEFAULT_REGION` explicitly (the S3 clients read the Region at import). The job
    ladder (4/30, 8/60, 16/120) is one list in `size_check.BATCH_TASK_SIZES`, `computeTier.JOB_SIZES` and
    `CONVERSION_3D_BASIC_BATCH_TIER_JOB_SIZES` in `infra/config/config.ts`; tests compare them.
-   **Tests.** `tests/test_3dbasic_batch_tier.py` (unit), and against the built image `tests/golden/run_golden.sh`
    (Lambda) and `GOLDEN_TARGET=batch tests/golden/run_golden.sh` (the same 176 cells, one container run each, plus
    `tests/test_3dbasic_hostile_inputs_golden.py` on both).

**On the SUCCESS path, report the outcome and not the job's output.** A `SendTaskSuccess` output and the
lambda's own return value both land in the execution record, which is durable and readable by anyone who
can read the execution — and on a run that worked, a third-party tool's stdout has no diagnostic value
there. Fetch the log and write it to the function's own log stream, which keeps the read permission
exercised and leaves an operator a tail to read, but keep it out of both payloads. A size bound is not
redaction: it makes the payload fit, it does not make the content appropriate to store. The pair of
properties is pinned by `multi/rapidPipelineEKS/lambda/tests/test_pod_log_bounding.py` — absent from the
success payloads, present in the log stream — because removing the FETCH would satisfy the first alone.

## Capturing a Child Process's Output for the Execution Record

A container that runs its real work in a child process must keep a bounded copy of that child's output,
because the message it raises on failure is what the workflow stores as the execution's error — and that
record is what an operator reads. `subprocess.run(check=True)` with no capture leaves the child writing
to the inherited stdout: the output reaches Amazon CloudWatch, but the container never sees it, so the
exception can only report an exit code and the cause has to be hunted for by log stream.

Use the `_run_streaming` helper the four deployable NVIDIA inference containers carry (identical in each;
the canonical copy is `genAi/nvidia/cosmos/3/container/inference.py`) and put its returned tail in the
raised message:

```python
returncode, output_tail = _run_streaming(cmd, env=env, cwd=REPO_DIR)
if returncode != 0:
    raise RuntimeError(f"Inference failed with exit code {returncode}. Last output:\n{output_tail}")
```

Three things about it are load-bearing:

-   **Read before you wait.** `Popen(stdout=PIPE)` followed by `wait()` with no reader is what deadlocks
    — the child blocks on `write()` once the pipe buffer fills and never exits. The helper's loop drains
    as the child writes, which is why it is safe.
-   **`capture_output=True` does NOT deadlock** — `run()` drains through `communicate()`, which reads both
    pipes concurrently (measured: 1.2 MB, no stall). It is still wrong here for a different reason: it
    yields nothing until the child exits, so a multi-hour GPU job would log nothing at all while running
    and a hang would be undiagnosable. Do not restate the deadlock claim; both measurements are pinned in
    `genAi/nvidia/tests/test_inference_output_capture.py`.
-   **The tail is bounded** (80 lines, 2000 chars each) so a job printing a progress line per step cannot
    grow the container's memory for the whole run. The failure message needs the end of the output, not
    all of it.

The helper is duplicated per container rather than shared: each container is its own Docker build context
whose Dockerfile `COPY`s an explicit file list, so no shared module is importable at container runtime.
Inline it into the existing entry point rather than adding a file — a new file also needs a Dockerfile
`COPY` edit, and a missed one fails at container **runtime**, not at build. The no-drift test compares the
four deployable copies structurally, so edit one and propagate in the same change. A fifth copy sits in
`genAi/nvidia/cosmos/predict/containerv1/`, which is retained as a reference implementation with no
configuration key that deploys it; it is outside the no-drift set and outside every other check in that
file, so a change made across the deployable four does not reach it. The Splat Toolbox entry point
(`3dRecon/splatToolbox/container/__main__.py`) carries the helper with one addition: it also returns
whether any output line reported a CUDA out-of-memory error, which names GPU memory in the failure cause.
That copy is outside the no-drift set too, so carry a change to the helper into it by hand.

## Asset Data Comes From the Manifest

A pipeline's functions and containers take what they need to know about the run's assets from the step's manifest and read no VAMS DynamoDB table or VAMS SSM parameter; only a system pipeline (a run with `systemExecutionContext`) may. VAMS computes the data when the step starts (`executeWorkflow` for step 1, `interimPipelineTracking` for the rest) and writes it into every step's manifest:

-   `inputAssets` (`executionRecords.manifest_input_assets`): one record per distinct input asset, `{"databaseId", "assetId", "assetName", "isDistributable", "quarantineBlocked"}`. `quarantineBlocked` is the quarantine block's answer (`common/compliance/quarantineGuard.quarantine_blocks_asset`), `false` while `app.compliance.quarantineBlocksDownload` is off. A value VAMS could not read is `null`; an asset no longer in the live table has no record. A pipeline that hands an asset's content out of VAMS refuses unless `isDistributable` is `true` and `quarantineBlocked` is `false`, and refuses when the field or the record is missing.
-   `assetNestedLocations` (`fileAttribution.manifest_asset_nested_locations`): the stored locations of other assets inside each input asset root (see [Fetching Files an Input References](#fetching-files-an-input-references)).

The Miris upload's `vamsExecuteMirisUpload.py` reads both (`addon/conversion/mirisUpload/lambda/tests/test_miris_upload_manifest_inputs.py` fails any DynamoDB use). A pipeline that needs another fact about an asset gets a manifest field written by VAMS, never a table grant.

## `assetId` Threading

**`assetId` is a workflow state variable — thread it, don't derive it.** The task body does not carry the `assetId`. The `vamsExecute` lambda resolves it from the manifest (`inputManifestS3Location`) with `manifestHelper.resolve_pipeline_inputs(data, s3_client)` (`resolved['assetId']`) and forwards it to `constructPipeline`, which includes it in the pipeline definition; the container uses it directly. Never attempt to reverse-engineer the asset ID, or the input's place in its asset, from S3 path segments.

**Where an input sits in its asset comes from the manifest, never from the key.** An input's S3 key does not always contain the asset ID: an asset created on an existing bucket folder (`bucketExistingKey`) keeps that folder as its root, a bucket's `baseAssetsPrefix` sits in front of the asset ID, and from the second step of a workflow on an input can be a file an earlier step wrote, keyed under the run's output folder in the run bucket. Each manifest input entry carries what a pipeline needs instead:

| Entry field       | What it is                                                                                      | Use it for                                                                                                                                                                                                                                                                                            |
| ----------------- | ----------------------------------------------------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `relativePath`    | the file's path within its asset, with a leading `/` (`/` for the whole asset)                  | the output subfolder: the folder of `relativePath` without its first `/` (`/scans/a/pump.e57` gives `scans/a/`, `//pump.e57` gives `/`)                                                                                                                                                               |
| `assetRootS3Key`  | the asset's root folder (its `assetLocation.Key` without a leading `/`, the form its keys take) | resolving a path the run names relative to the asset root, and confining what the input references                                                                                                                                                                                                    |
| `assetRootBucket` | the bucket `assetRootS3Key` is in                                                               | the bucket to join with `assetRootS3Key`. An entry an earlier step's output shadows is read from the run bucket (`bucket`) while its root stays in the asset bucket, so never join `bucket` with `assetRootS3Key`; an entry written before the field has none, and `bucket` is then the root's bucket |
| `key`             | the exact object                                                                                | the file a run reads when it is not asset-level                                                                                                                                                                                                                                                       |

Carry the first entry's values the way `inputVersionId` is carried, as `inputRelativePath`, `inputAssetRootS3Key` and `inputAssetRootBucket`:

```
manifest inputFiles[0].relativePath / assetRootS3Key / assetRootBucket
  → vamsExecute: copied from resolved['inputFiles'][0] into the openPipeline message ("" without a manifest entry)
    → openPipeline: event.get("inputRelativePath", "") (and the other two) on the state machine input
      → constructPipeline: on the container definition, or, for a strict-dataclass image, as
        "inputAsset": {"relativePath", "assetRootS3Key", "assetRootBucket"} in the second Batch command
        element (see "Input Version Threading"); a state machine whose task payload names its fields
        names them too, with a "" default (RapidPipeline EKS)
        → container: relative subfolder from relativePath; key derivation only when it is absent
```

**The asset-ID search is the fallback for a launch without them** (a payload without a manifest, or an event from an older Lambda during an upgrade):

```python
# relative_path is the definition's inputRelativePath ("" when the launch named none)
# Only the first "/" is dropped: "//pump.e57" is its own file in the empty-named folder "/", not "/pump.e57".
relative = relative_path or ""
relative = (relative[1:] if relative.startswith("/") else relative).rstrip("/")
if relative:
    relative_subdir = relative.rsplit("/", 1)[0] + "/" if "/" in relative else ""
else:
    input_parts = stage_input.objectKey.split("/")
    relative_subdir = ("".join(part + "/" for part in input_parts[input_parts.index(assetId) + 1:-1])
                       if assetId and assetId in input_parts else "")  # "" at the asset root or for a key without the asset ID
# relative_subdir is "" or ends in "/" ("scans/a/", "/" for "//pump.e57", "a//" for "/a//pump.e57");
# append it and the file name to the output folder as they are: f"{output_dir}{relative_subdir}{name}"
```

The fallback must allow for a key that does not contain the asset ID (`list.index` raises `ValueError`). A chained step's key follows `pipelines/{pipelineId}/{jobName}/output/{executionId}/files/{relative}/{filename}` and carries no `assetId`; a fallback may take the subdirectory from the segments between `output/{executionId}/files/` and the filename, and refuses a key that is neither shape rather than guessing (Image to 3D's `export.compute_relative_subdir`, CAD STEP's `cad_step_naming.relative_subdir_of`). `backendPipelines/tests/test_pipeline_input_asset_location.py` calls each hop of every pipeline listed there with stub events (every `boto3.client` it creates is a stub) and checks the Cosmos containers' subfolder; add a pipeline that keeps the input's subfolder to its `MANIFEST_PATH_PIPELINES`, and the suite that pins its container's use of the values to `PER_PIPELINE_SUITES`. Every `vamsExecute*.py` handler is found on disk and must be in `MANIFEST_PATH_PIPELINES` or in `NO_SUBFOLDER_PIPELINES` with a reason (the file's path as key), so a new pipeline fails `test_every_vams_execute_handler_is_covered_or_opted_out` until it takes a side. Read the manifest once, in `vamsExecute`, where a failure reaches the task token, and thread `inputRelativePath`; a state without a catch (`constructPipeline`) never re-reads it, and never swallows a failed read to fall back to a guess (RapidPipeline ECS did, #2359).

**`assetId` still travels** for asset identity (metadata lookups, output naming, the arity-`none` fallback):

```
Workflow manifest (inputManifestS3Location: assetId, inputFiles, paths, ...)
  → vamsExecute lambda: resolve assetId from the manifest, include in messagePayload
    → constructPipeline lambda: read assetId from event, include in definition dict
      → Container: read assetId from PipelineDefinition
```

## Input Version Threading

**A pipeline reads its input file at the S3 version the run recorded at launch, never at whatever is
current when its compute starts.** The workflow writes a `versionId` on every manifest input file: the
version selected at launch, or the one current when the run started. It is `""` for a folder selection or
an unversioned bucket and `"null"` for an object written while the bucket's versioning was off. A later
workflow step's input is the earlier step's output at the version that step wrote.
`manifestHelper.resolve_inputs` exposes the first input file's value as `inputVersionId` and maps `""`
and a missing value to `""`; `"null"` is a real version id that S3 accepts on a read and is passed
through. `manifestHelper.input_version_id(entry)` does the same for one entry of a multi-file pipeline.

Thread it the way `inputBucketRegion` is threaded:

```
manifest inputFiles[].versionId
  → vamsExecute: "inputVersionId": resolved['inputVersionId'] in the openPipeline message
    → openPipeline: "inputVersionId": event.get("inputVersionId", "") on the state machine input
      → constructPipeline: on the container definition (inputFile.versionId or inputVersionId),
        or, for a strict-dataclass image, in a second Batch command argument (see below)
        → container: VersionId on every read of the input file
```

The SYSTEM GenAI metadata pipeline carries the same value under the manifest entry's own name, `versionId`,
at every hop (`MANIFEST_NAMED_VERSION_PIPELINES` in `backendPipelines/tests/test_pipeline_input_versions.py`).

-   **Every read of the input file sends it**: the download (`ExtraArgs={"VersionId": v}` for
    `download_file`/`download_fileobj`), `head_object` and size checks, streamed `get_object` reads and
    their `Range` resumes, and existence checks. An AWS CLI container uses
    `aws s3api get-object --bucket B --key K --version-id V <dst>` (`aws s3 cp` cannot take a version),
    keeping its `--region` arguments.
-   **No version sends exactly the call made before**: no `VersionId` key at all, never an empty one. A
    state machine input or definition from before this field (an in-flight run during an upgrade, a
    legacy payload) reads `.get(..., "")` and behaves as it did.
-   **An image built before the field must still parse a new launch.** During an upgrade the new
    `constructPipeline` can run while the state machine still submits the old job definition, and every
    launch carries a version (the selected one or the one current at launch). An image that reads its
    definition with `.get` ignores an extra key, so the version may sit in the definition. An image that
    parses it into plain dataclasses (3dThumbnail, pcPotreeViewer PDAL/Potree, coordinateTransform:
    `StageInput(**inputFile)`, `PipelineDefinition(**params)`) rejects ANY unknown
    key at any level, so `constructPipeline` keeps the definition byte-identical to the one written
    before the field and returns the version as a second command element,
    `{"inputVersions": {"<first stage type>": "<version id>"}}` (`definition_command`). Those images
    read only `sys.argv[1]` outside `localTest`, so they ignore it; the new image's `__main__` calls
    `objects.apply_input_versions(json.loads(sys.argv[1]), sys.argv[2:])`, which puts it on that
    stage's `inputFile.versionId` and fails on an argument it cannot read. A later stage that reads an
    earlier stage's output (Potree after PDAL) is not named. Each lambda suite feeds its command to the
    development image's parsing (`backendPipelines/tests/fixtures/pre994/`, blob ids pinned in
    `test_pipeline_input_version_upgrade_window.py`, which also fails a new `StageInput.versionId`
    image that is not listed).
-   **Another launch value for a strict-dataclass image goes in that same second element**, never in
    the definition, and the element then always carries `inputVersions` (`{}` without a version): an
    image built since the field passes the element through `apply_input_versions`, which refuses a
    document without that key and ignores any other. 3dThumbnail carries its execution results folder
    this way, `{"inputVersions": {...}, "outputResults": {"bucketName", "objectDir"}}`, read by
    `objects.results_location`; an older image ignores it and an older Lambda's command names none.
    `preview/3dThumbnail/lambda/tests/test_thumbnail_results_location.py` feeds the new command to
    both older images (`fixtures/pre994/` and `fixtures/pre1415/`, the latter the image's `objects.py`
    at development 8cddbe3f6, blob id pinned there).
-   **A version deleted after launch fails the run** naming the file and the version (`NoSuchVersion`/`NoSuchKey`,
    or a bare 404 or 405 on a HEAD); any other error keeps its own message. Never fall back to the current object.
-   **Only the selected input.** Files the input references (glTF buffers, OBJ materials, splat chunks, USD
    layers), hierarchy siblings, user-supplied control-signal URIs, model downloads and the pipeline's own
    intermediates keep reading the current object.
-   **A third-party image that reads Amazon S3 itself and cannot take a version** (ModelOps) is pointed at a
    copy: when the launch version is no longer current, `constructPipeline` copies it to
    `pipelines/modelops.staged-inputs/<pipelineId>/<executionId>/<original key>` in the auxiliary
    bucket and names the copy in the handler's input and in `stagedInputS3Uri`. `pipelineEnd` deletes
    every version of the copy on success and on failure (the ECS task's `ResultPath` keeps that field
    in the state), and the bucket's lifecycle rule for the prefix (`Config.MODELOPS_STAGED_INPUT_PREFIX`)
    expires a copy a crashed run leaves. A current-version or no-version run reads the original object
    and makes no extra call, except a single-file asset's object (`inputAssetRootS3Key` without a trailing
    `/`, equal to the input key, in the input's bucket: `single_file_asset_object`), which is always read
    from that copy, so the folder the image is given holds that file only and not the other keys of the
    object's own folder. The image therefore reads none of the file's companion files from a copy
    (`documentation/docusaurus-site/docs/pipelines/model-ops.md` says so).
-   **IAM.** S3 authorizes a read that names a version as `s3:GetObjectVersion`. A container, job or pod
    role built from explicit statements over `getS3AssetBucketRecords()` grants it beside `s3:GetObject`
    (`infra/test/pipelines/pipelineInputVersionGrants.test.ts`); a Lambda granted through
    `grantReadPermissionsToAllAssetBuckets` already has it (`s3:GetObject*`). An external bucket's own
    bucket policy must allow it too
    (`documentation/docusaurus-site/docs/deployment/external-s3-setup.md`, Step 1).
-   **Exempt:** a pipeline that takes no input file (Cosmos Text2World), one that reads the whole asset as
    a prefix (GR00T), and a multi-file pipeline whose `constructPipeline` puts each entry's own `versionId`
    on its definition (Video SOP/BOM, the reference implementation). A multi-file pipeline keys its local
    paths by index, since one launch may select the same file at two versions.
-   **Several inputs travel as one list of objects**, each `{bucket, key, versionId}` built from one
    manifest entry, never as a path list beside a parallel version list: two lists fall out of step without
    an error, and a short version list reads the remaining inputs at the current object. Image to 3D sends
    `inputViews` (`genAi/imageTo3d/lambda/inputViews.py`), reads it as the only list when present, and fails
    the run on an entry without a bucket, a key or a `versionId` string. It still sends
    `inputS3AssetFilePaths`, derived from the views, for a development build before `inputViews`. While the
    three functions run different builds (a stack update or a rollback), views are read at the current
    object, and a file selected at two versions is read once; where the `constructPipeline` that runs reads
    `inputViews`, the primary input keeps its version.
    Each view also carries `bucketRegion`, the Region of its own bucket (from `manifestHelper.input_file_region`; an
    empty value is the deployment Region), and `constructPipeline.bucket_regions` addresses each bucket in its view's Region (#1154). A view
    without the key, from an earlier build, is read in the primary input's Region.

`backendPipelines/tests/test_pipeline_input_versions.py` checks every `vamsExecute*.py`,
`openPipeline.py` and `constructPipeline.py` in the tree (and the RapidPipeline EKS
`consolidated_handler.py`) against this rule, with the exemptions above listed in the test. Each pipeline's
own `test_*_input_version.py` asserts its chain and its container reads.

## vamsSchema Registration (how a built-in becomes usable)

A pipeline's CDK stack only creates AWS resources. What makes it appear in VAMS — as a pipeline, its
templates, and a runnable workflow — is a **`vamsSchema/` bundle** the CDK uploads to the artefacts
bucket and imports at deploy time through `SYSTEM_USER` cross-calls
(`backend/backend/common/workflows/vamsSchemaImport.py`). Registration is idempotent: a redeploy
overwrites and unarchives, so re-deploying never duplicates or strips a built-in.

```
backendPipelines/{useCase}/{name}/vamsSchema/
    pipeline.json                  # required
    workflow.json                  # optional (one built-in workflow per pipeline)
    templates/{templateId}.json    # optional, one file per template
```

The registration custom resource re-fires only when the bundle changes: `schemaHash` in
`vamsSchemaRegistration-construct.ts` covers `pipeline.json`, `workflow.json`, and the **top-level**
`templates/*.json` (a subdirectory is skipped, not read). Two rules follow:

-   **Never hash an unresolved CDK token.** Override values like `fn.functionName` stringify to
    `${Token[TOKEN.n]}`, where `n` shifts when any unrelated construct is added. Hashing that text
    re-fires every registration on an unrelated deploy, and each one overwrites operator edits to the
    built-in (rename, retuned `systemConfig`, deliberate archive) from the schema files. Substitute a
    placeholder for token values — the resolved value still reaches CloudFormation via the
    `resourceOverrides` / `idOverrides` properties, which detect a real retarget themselves. Test:
    `infra/test/pipelines/vamsSchemaRegistrationHash.test.ts`.
-   **`executionConfigOverrides` is optional and additive.** A deployment registers an existing bundle
    with a different `executionConfig` through `VamsSchemaRegistration`'s `executionConfigOverrides`
    (`waitForCallback`, `taskTimeout`, `taskHeartbeatTimeout`, `lambdaName`). It reaches the import
    lambda as one JSON property, and `vsi.apply_execution_config_overrides` applies it after the
    resource injection (`lambdaName` here wins over `resourceOverrides.lambdaName`). Absent emits no
    property and leaves `schemaHash` unchanged; set, it is mixed into the hash, so a change re-runs the
    registration. The import's update goes through `pipelineService.update_pipeline`, so a change to a
    state-machine-relevant value redeploys every referencing workflow (bundle and custom). Tests:
    `infra/test/pipelines/vamsSchemaRegistrationExecutionConfigOverrides.test.ts`,
    `backend/tests/handlers/workflows/test_importGlobalPipelineWorkflow_execution_config_overrides.py`.
-   **Bundles share the artefacts bucket with `infra/lib/artefacts/`.** The root `DeployArtefacts`
    deployment prunes (`s3 sync --delete`) over the bucket root, so it must keep excluding
    `vamsSchema/*` — otherwise refreshing an unrelated artefact deletes every bundle while the
    registration resources still expect to read them. It excludes `addon/*` for the same reason: the
    add-on stacks upload their own trees there. Test: `infra/test/storage/artefactsBucketPrune.test.ts`.

`pipeline.json` carries no ARNs — the execution target is injected at deploy time from
`resource_overrides` per `executionConfig.executionType` (`lambda.resourceId`, `sqs.queueUrl`,
`eventBridge.busArn`, `deadlineCloud.farmId`, …), so the same file works in every account and
partition. Author it with the block for your execution type present but empty:

```json
{
    "pipelineName": "3D Basic Conversion",
    "category": "Conversion",
    "description": "…",
    "executionConfig": {
        "executionType": "Lambda",
        "waitForCallback": "Disabled",
        "taskTimeout": "900",
        "lambda": {}
    },
    "systemConfig": {
        "inputFileArity": "one",
        "assetScope": { "wholeAsset": false },
        "metadataInputs": {
            "assetMetadata": false,
            "fileMetadata": false,
            "fileAttributes": false
        },
        "requireTemplate": true,
        "allowCustomTemplateOverride": true,
        "inputFileFilters": { "allow": ["*.glb", "*.stl"], "exclude": [] }
    }
}
```

**`metadataInputs`** names what the step's input metadata file carries: the four metadata types
`assetMetadata`, `fileMetadata`, `fileAttributes`, `databaseMetadata` (each `true` when omitted) and
two opt-in sections (each `false` when omitted). `assetFileMetadata: true` makes a whole-asset (`/`) or
folder selection carry one record per current file under it (`"expanded": true`, at most 500 per
selection, archived and `*.previewFile.*` files and files the workflow's `inputFileFilters.exclude` names left out) with a `fileExpansion` block on the asset
group saying how many were left out; read them with `file_metadata_for` / `file_attributes_for` like
any file record. `metadataSchema: true` adds a top-level `metadataSchemas` list, per involved
database, of the aggregated schema fields (its own and `GLOBAL`) for `assetMetadata`, `fileMetadata`
and `fileAttributes` plus `restrictMetadataOutsideSchemas`; a database whose schema the launching user
may not read is simply absent. A file field appears once per file-extension reach: for a file, use the
entry whose `fileKeyTypeRestriction` lists its extension, else the one with an empty list. A step receives a section only when the workflow and its own pipeline
(or template `overrides`) both turn it on. Shapes: the pipeline developer guide
(`documentation/docusaurus-site/docs/pipelines/custom-pipelines.md`, "Opt-in sections").

**Rules that bite if you get them wrong:**

1. **`inputFileFilters.allow` must match what the container actually accepts.** The filter is what
   the execute API and the file-upload trigger match against — a missing extension makes the pipeline
   silently unselectable for that file type.
   **An omitted, empty, or `*` allow list means "any file"** and defers the decision to the rest of the
   chain (workflow -> pipeline -> the chosen template's `overrides`); an omitted exclude list excludes
   nothing. A filter only ever NARROWS eligibility. A match-everything pattern in an `exclude` list
   (`*`, `**`, `*.*`, `/*`, `/**`) is REJECTED on save at every level including triggers, since exclude
   is applied last and would remove every file — leave the list empty to exclude nothing.
2. **A `requireTemplate: true` bundle either marks a default or is deliberately mutually exclusive.**
   Execute auto-selects the pipeline's default; with no default the caller _must_ name a `templateId`
   or the run is rejected. The importer promotes a **single** template to default automatically, so a
   one-template bundle needs nothing.

    With two or more templates there are two legitimate shapes, and which one applies is a product
    decision rather than an oversight:

    - **Mark one `"isDefault": true`** when one template is the ordinary choice and the others are
      variations of it. A caller then gets a working zero-argument run.
    - **Mark none**, when the templates are _mutually exclusive outputs_ and picking for the caller
      would silently produce the wrong artifact. Four bundles are this shape: `conversion-3d-basic`
      (convert-to-glb / -gltf / -obj / -ply / -stl), `rapid-pipeline` (to-glb / to-gltf), `vntana-model-ops`
      (to-glb / -gltf / -usdz) and `3dRecon-splat-toolbox` (splat-objects /
      splat-environments-360). There is no defensible default target format or capture geometry, so
      the API refusing a run that names no `templateId` is the correct behaviour.

    The consequence of the second shape is real and must be accepted knowingly: such a workflow is
    **not runnable through a zero-argument execute**, so anything that launches it — a trigger, a CLI
    script, the execute wizard — has to supply a `templateId`. Verified live: all three launch normally
    once the id is named. `infra/test/pipelines/vamsSchemaTemplateDefaults.test.ts` asserts each
    multi-template `requireTemplate` bundle is one shape or the other, so a bundle that drifts into
    "several templates, no default, no exemption recorded" fails rather than being discovered at runtime.

3. **`inputFileArity: "none"`** (a results-only or generate-from-nothing pipeline) means the manifest
   has no input files, so the asset identity comes from the execution's **output target**
   (`outputAssetId` / `outputDatabaseId`, resolved in `manifestHelper.resolve_inputs`). Do not read
   `assetId` from an input file in that case.
4. **`assetScope` accepts two vocabularies** — the CDK shorthand `{"wholeAsset": true|false}` and the
   canonical four `*Allowed` keys. Validation accepts both; a malformed value can fail the import
   while the deploy still exits 0, so confirm the row landed in `PipelineStorageTableV2` after
   deploying.
5. **A partial `systemConfig` is safe — the importer fills every field you omit with its default.**
   The stored record replaces `systemConfig` wholesale rather than merging it, so registration completes
   a bundle's block before writing: whatever the bundle declares wins, everything else becomes the
   documented default (nested maps like `assetScope` / `metadataInputs` are filled key-by-key, so
   naming one rule does not drop its siblings). Declare only what differs from the defaults. This is
   also what keeps a NEW `systemConfig` field from changing the meaning of bundles written before it
   existed.
6. **`allowWorkflowTriggerChaining` (default `false`) lets ANOTHER workflow's output fire this
   workflow's triggers** — how a preview or metadata built-in runs on a conversion pipeline's result. A
   workflow never fires on output it wrote itself whatever the value, so it cannot loop on its own
   files; a chained file must still match the trigger's `inputFileFilters`. The Potree preview, 3D
   preview thumbnail, and SYSTEM GenAI metadata bundles enable it.
7. **A workflow's `defaultOutputFileBaseExecutionPathExtension` supplies the output path prefix when
   an execution names none.** It is stored UNRESOLVED, so its `{{tag}}` placeholders resolve per run --
   one stored `/{{jobName}}/` gives every execution its own output folder, because the `{{jobName}}`
   tag renders a value unique to each run and step (rule 9). The prefix is inserted
   immediately before each output file's own name, so a container's own output folders are preserved.
   **A container must therefore not create its own per-job folder** -- the workflow prefix is what
   separates runs, and a container-side folder shows up as a stray level inside every asset. The
   Gaussian Splat and Isaac Lab bundles use it for exactly this.
8. **Let the TEMPLATE decide whether a step needs an input file.** When one pipeline supports several
   modes that differ in what they consume, set the pipeline's `inputFileArity` to the LOWEST value any
   of its templates needs (usually `none`) and let each template raise it via its `overrides`
   (`inputFileArity`, `assetScope`, `metadataInputs`, `inputFileFilters` — validated on save; unknown
   keys and bad arity values are rejected). A text-to-video template then needs no input file while an
   image-to-video template on the same pipeline overrides arity to `one`. This keeps one pipeline per
   MODEL rather than one per mode, and the execute form asks for a file only when the chosen template
   consumes one. The Cosmos 3 bundles are configured this way.
   **A workflow's `inputFileArity` is authored, not derived** — templates are chosen per execution, so
   set it to the MAXIMUM any pipeline/template combination in that workflow can require; a lower gate
   rejects a selection a template would have accepted.
   **A template's `tagSchema` is how a run gets OPERATOR-SUPPLIED options** — a prompt, a seed, an
   output format, a quality preset. Each entry declares one field the execute form renders and the API
   validates: `tagKey` (letters/digits/underscore only, so `{{tagKey}}` substitutes), `type`
   (`string` | `integer` | `number` | `boolean` | `string-list` | `enum`), `required`, `default`,
   `enumValues` (required for `enum`), and `label` / `description` for the form. Reference each one as
   `{{TAG}}` in the `configBody`; a declared tag the body never references is silently unused, so the
   operator fills in a field that reaches no pipeline.
   **In a `json` body, quoting is type-driven and checked on save:** an `integer`/`number`/`boolean`/
   `string-list` placeholder is a bare JSON value (`"seed": {{SEED}}`) while a `string`/`enum` one sits
   inside the string it fills (`"prompt": "{{PROMPT}}"`). The reverse is rejected with a 400, because
   quoting a typed tag would hand the container `"42"` where it expects `42`. Non-`json` formats
   (`yaml`, `xml`, `openjd`, `raw`) are stored verbatim and not shape-checked. A `tagKey` may not
   collide with a reserved system tag name or start with the reserved `metadata_` prefix.
   **Text the container renders itself — a GenAI prompt carried in a template body — places its
   inputs as `[[TOKEN]]`, never `{{TOKEN}}`:** VAMS substitutes every declared and catalog `{{tag}}`
   in the body before the pipeline sees it, so `{{…}}` stays the channel for operator values. **A
   template never names a model:** a GenAI pipeline's model is one deployment setting whose IAM grant
   is scoped to it at synth, so the pipeline refuses a body carrying a model key rather than widening
   the grant. The Video SOP/BOM workload-profile templates are the worked example; their rules live
   in `genAi/videoSopBom/lambda/profileRules.py`, a byte-identical copy of the container's, so
   `constructPipeline` refuses a bad profile before any AWS Batch job starts. A pipeline offering a
   provider that needs no IAM grant may let a template name that provider's model: the CAD STEP
   agent's `MODEL_ID` tag selects an OpenAI model, and its `constructPipeline` refuses a Bedrock model
   id other than the deployment's before the run starts.
9. **A workflow ref's `jobName` is an output-path segment, not a display label.** It becomes the
   `{jobName}` folder in `{baseAssetsPrefix}pipelines/{pipelineName}/{jobName}/output/{executionId}/files/`
   — relative to the area VAMS owns in the default asset bucket, which
   `executionRecords.run_bucket_key()` joins that bucket's `baseAssetsPrefix` onto; the state machine
   carries the relative form and the prefix as separate values. It is persisted
   on the workflow record as the derived `jobNames[]`, and is what `executeWorkflow` reads to
   reconstruct those prefixes at launch. Omit it in a bundle unless the pipeline id would not identify
   the step — blank already falls back to the pipeline id, keeping each step's output distinct. It
   takes the id charset only (3-63 chars), so **`{{tag}}` placeholders are rejected**: use the
   workflow's `defaultOutputFileBaseExecutionPathExtension` (rule 7) to vary the path per run. Do not
   confuse the FIELD with the `{{jobName}}` TAG, which renders `executionRecords.run_job_name()`: the
   step's stored `jobNames[]` entry joined to that step's `pipelineExecutionId`, at most 80 characters,
   so it differs on every run and for every step of one run. The run-bucket prefix above keeps the
   stored name, which the deployed state machine bakes in.
10. **A workflow may not list the same pipeline twice.** Per-step execute params, resolved template
    configs, and filtered inputs are all keyed by `pipelineDatabaseId:pipelineId`, so a repeated
    pipeline silently overwrites the earlier step's resolved config and both steps run identically —
    with no error. When one model needs two modes in one workflow (train then evaluate, say), ship two
    pipelines sharing a container image / ECR repo / compute environment rather than one pipeline
    listed twice with different templates. A later pipeline receives ONLY the prior step's outputs (the
    interim tracking lambda hands them on), not the workflow's original inputs -- so a first step whose
    successor also needs the input file copies that file into its own outputs. Image to 3D does this with
    the `PASS_THROUGH_INPUTS` template tag, and registers the Blender agent's refine mode as
    `genai-image-to-3d-refine` (a second `VamsSchemaRegistration` on the same Lambda, bundle
    `vamsSchema/refine/`) so "reconstruct, then refine" is one workflow.
11. **A sub-state-machine execution name must be unique at millisecond concurrency.** `openPipeline.py`
    derives the name a pipeline's own state machine runs under (`PipelineJob_<stamp>_<random>`), and
    Step Functions rejects a repeat with `ExecutionAlreadyExists`. A workflow may carry several triggers
    of one type, so one upload fans out to N simultaneous runs of the SAME pipeline — a timestamp alone
    (even to the millisecond) is not enough, so keep the random suffix. The name also namespaces
    per-execution S3 objects in some pipelines (`rp_config_{jobName}.json`), where a collision has
    concurrent runs overwrite each other's config instead of merely failing to start. Keep it within the
    80-character Step Functions limit and free of `:` and `/`. In `multi/rapidPipeline` the name is also
    the Fargate task's ECS task group, which is how the state machine finds a task still running at its
    task-level timeout to stop it (it matches the group of the cluster's running tasks to the execution
    name), so keep it unique per execution and within ECS's 255-character task group limit: pinned by
    `multi/rapidPipeline/lambda/tests/test_rapidpipeline_ecs_timeout_stop_route.py`.
12. **`isSystem: true` in `pipeline.json` / `workflow.json` makes the record deployment-owned — the
    importer is the ONLY writer of the flag.** The value must be a JSON boolean: any other value fails
    the registration (`vamsSchemaImport._is_system`), and an absent or `null` key reads `false`. The
    pipeline and workflow request models ignore the key, so an API caller who supplies it creates an
    ordinary record. The handlers (`handlers/pipelines/pipelineService.py`,
    `pipelineTemplateService.py`, `handlers/workflows/workflowService.py`,
    `workflowTriggerService.py`) refuse every mutation of a system record with a `400` carrying one of
    the messages in `backend/backend/common/workflows/systemRecords.py` — the only exceptions are the
    `enabled` switch on the pipeline, the workflow and its triggers, and a template's `configBody` /
    `tagSchema` / `webFormJson`. Archive, restore, template add/delete and trigger add/delete are
    refused outright. The importer's own cross-call is exempt because it identifies itself with the
    `vamsSchemaImport` source marker AND the `SYSTEM_USER` identity on its `lambdaCrossCall` envelope
    (an API Gateway request cannot carry that envelope), so any principal allowed to invoke the import
    function can register system records. `enabled` is therefore a **pause switch**, not a setting:
    each deployment that registers the bundle again writes the pipeline and workflow back as enabled
    and unarchived and sets the trigger from its shipped value (for a built-in,
    `autoRegisterAutoTriggerOnFileUpload`). The durable way to stop a system pipeline is the deployment
    configuration (`autoRegisterWithVAMS: false` archives it, `autoRegisterAutoTriggerOnFileUpload:
false` keeps its trigger off); for the zipArchive bundle (`utility/zipArchive/`, below) it is
    `app.pipelines.useZipDownloads.enabled`. Every shipped system bundle pairs the flag with a
    `SYSTEM - <Area>` category, so a role constraint on `category` selects the system records together
    and never matches a deployment's own pipelines: `system/genAiMetadata` and its second registration
    `system/genAiMetadata/vamsSchema/assetSummary` (both `SYSTEM - GenAI`), `preview/3dThumbnail` and
    its media registration `preview/3dThumbnail/vamsSchemaMedia` (both `SYSTEM - Preview`) and
    `utility/zipArchive` (`SYSTEM - Utility`). An add-on's system bundle is listed in that add-on's `CLAUDE.md`. The record names, ids and bundle folders stay as they are;
    the next deployment re-asserts a changed category, and the flag, on records it registered before
    (`backend/tests/handlers/zipDownloads/test_zip_bundle_category.py`,
    `backend/tests/handlers/workflows/test_media_preview_bundle_system_record.py`). A test that walks the
    shipped bundles matches every `vamsSchema*` folder, so a second bundle beside a pipeline's own
    (`vamsSchemaMedia`) is not skipped. List the pipeline in
    `documentation/docusaurus-site/docs/pipelines/system-pipelines.md`. Tests:
    `backend/tests/common/workflows/test_systemRecords.py`, `test_vamsSchemaImport_isSystem.py` and
    the `test_*_isSystem*.py` handler modules.

Verify registration after a deploy rather than assuming it:

```bash
vamscli pipeline get -d GLOBAL -p {pipelineId} --json-output
vamscli pipeline template list -d GLOBAL -p {pipelineId}
```

## System Pipelines (`isSystem` Bundles) and the Zip Archive Pipeline

A bundle whose `pipeline.json` and `workflow.json` carry `"isSystem": true` registers a deployment-owned
record the API holds read-only except for `enabled` and template content (`backend/backend/common/workflows/systemRecords.py`), and runs of its workflow are hidden from the execution lists by default. The Zip Archive one is `utility/zipArchive/` (`utility-zip-archive`, pipeline and workflow id fixed by the CDK's `idOverrides`, database `GLOBAL`, registered only when `app.pipelines.useZipDownloads.enabled`):

-   **Two modes, decided from the run manifest.** `vamsExecuteZipArchivePipeline.py` reads the manifest's server-only `systemExecutionContext` (written only for a run VAMS launched as a system run, under the zip's `System-ZipDownload` trigger). With it, the run is a **zip download**: the context names the job and its request manifest under `vams.preparedDownloads/` in the auxiliary bucket, which is the authority for what is archived; the archive goes to the job's key and the container writes the job row's status and progress (conditional on the row being non-terminal and on this run's execution id, parsed from the orchestration event prefix). A landed archive wins with one outcome (`runner.Job`): once the upload completed no path writes FAILED (a transient error or SIGTERM after it leaves the job to the API's read-time reconcile, which finds the archive); a SIGTERM never finalizes the job at all: `Job.stop()` aborts the upload and records only `stopReason` (`StatusWriter.stopped`), and every later failure of that run does the same, so the API's read-time reconcile decides from the run's own status (ABORTED from the executions views, TIMED_OUT, FAILED) (#1125 D24). When no VAMS stopper recorded the stop (`Job.stop_recorded_by_vams`, i.e. `StatusWriter.must_stop` is false; always in mode 2), the SIGTERM handler then answers the zipArchive state machine's own token with `STOPPED_ERROR` `ZipArchiveContainerStopped` (`runner.answer_stop`) so a Batch terminate outside VAMS ends the run instead of waiting 11 hours; `Heartbeat` beats both the VAMS workflow token and that own token every `HEARTBEAT_SECONDS` (120), and `ZipArchiveBatchJob` has `ZIP_ARCHIVE_BATCH_HEARTBEAT` (30 minutes), so a kill without a SIGTERM ends the wait within 30 minutes (Step Functions records the expiry as `States.Timeout`, the same error as the 11-hour bound; `lambda/pipelineEnd.py` looks the run's job up and reports `ZipArchiveHeartbeatLost`, `ZipArchiveJobQueued` or `ZipArchiveJobNotStarted`, or keeps `States.Timeout` at the bound, and ends a job still queued or running) (#1125 D26, `tests/test_stop_outside_vams.py`); a failure that cannot tell whether the upload completed HEADs the archive first and counts it only when the current object is this upload's own (its version id from CompleteMultipartUpload, else the `archiveUploadToken` it recorded on the row and stamped as `x-amz-meta-vams-copyuploadtoken`, the upload token key the large object copy engine also uses; `runner.ARCHIVE_UPLOAD_TOKEN_METADATA` mirrors `backend/backend/common/s3MetadataKeys.VAMS_COPY_UPLOAD_TOKEN_METADATA_KEY`, pinned by `tests/test_terminal_races.py`), never by presence or size; and an archive that lands after another writer finalized the job without it is deleted (this upload's version only; the job role's only `s3:Delete*`, on `vams.preparedDownloads/*`). A SIGTERM that arrives while the archive's CompleteMultipartUpload is in flight (`MultipartSink.completing`) neither aborts nor writes FAILED: S3 answers 204 to an abort sent then and lets the Complete land (#1123 D1), so `Job.stop()` returns False and `sigterm_handler` lets the Complete return and its own path decide (`tests/test_abort_204.py`). **No part is left behind after a stop (#1125 D16, the #1123 D5 rule):** S3 keeps a part whose UploadPart was in flight during an abort and the upload stays listed, so each part reads the job first (`MultipartSink(should_stop=...)`; mode 1 `StatusWriter.must_stop`: the row ended, belongs to another run, or carries the stopper's `stopRequestedAt`, which backend `common/zipDownloads.request_stop` writes before its abort) and uploads nothing further; a stop the job did not make itself (`StopRequested`) aborts and returns `stopped` without a status write, since the stopper decides; `MultipartSink.abort()` cancels the queued parts, aborts, waits at most `IN_FLIGHT_WAIT_SECONDS` for the parts in flight and aborts until ListParts answers NoSuchUpload (`ABORT_SWEEP_ATTEMPTS`); a part that ends after an abort aborts again itself (`tests/test_late_parts.py`, S3 double `LateS3`). Mode 1 also records the archive's upload id on the job row right after CreateMultipartUpload and before any part (`MultipartSink(on_created=StatusWriter.record_upload)`, `ADD archiveUploadIds`, written whatever the status, this run's row only; an upload that cannot be recorded is aborted at once), so the backend's delayed sweep (`common/zipDownloads.sweep_recorded_uploads`, about 5 and 15 minutes after a stop) aborts exactly that upload (#1125 D16 round 2; `tests/test_recorded_upload.py`). Without it, the run is an **zipArchive run**: the inputs are archived into the run's outputs files prefix and the output step ingests the archive as a new file version (outputs over 1 GiB go through the large object copy engine, so there is no size cap). Its configBody keys are `format`, `compression`, `outputFileName`, `includePatterns`, `excludePatterns`, `assetVersionId`; any other key is refused in `constructPipeline.py`. In both modes `vamsExecuteZipArchivePipeline.invoke_open_pipeline` sends the synchronous openPipeline invoke once (no botocore retry, 310 s read timeout above openPipeline's 300 s timeout; only a `TooManyRequestsException` is retried), because each call starts a new archive run on the same task token (the #1205 rule; `lambda/tests/test_zip_archive_lambdas.py`).
-   **The job command carries locations, not lists.** AWS Batch bounds the size of a job's command override, so `constructPipeline.py` passes the request manifest's or the run manifest's location and the container reads the selection itself. The cross-pipeline input-version guard lists this pipeline under `CONTAINER_MANIFEST_PIPELINES` and checks the container source for the per-entry version read.
-   **Refuse the whole archive.** Before writing a byte the container checks every entry name (`resolve.check_names` with `engine/zipstream.check_member_name`: a name the archive writers refuse, such as one with a `.` or `..` segment, two entries with the same name, or a file whose name is also a folder of another entry, such as `a.txt` with `a.txt/b.txt` or the empty folder `a.txt/` (`check_file_folder_names`; no file system extracts both, #2070), refuses the archive and names both paths; nothing is renamed) and head-checks every member on its pinned version (`zip_archive_pipeline/resolve.py`, `rules.py`): a delete marker, a missing version, `GLACIER` / `DEEP_ARCHIVE`, `vams-status` archived or deleted, or a blocked extension or media type refuses the archive with a user-safe reason (`ZIPDOWNLOAD:`-prefixed in the task failure cause). A zip download carries the deployment's merged blocklists in its request manifest; a zipArchive run uses the core lists in `rules.py`, which `container/tests/test_runner.py` pins to backend `CORE_UNALLOWED_*`.
-   **Preview companions (#1622).** `resolve.expand_selection` leaves `{file}.previewFile.{ext}` keys out of the members (explicit, pinned, folder and whole-asset) unless `includePreviewFiles` is true: a zipArchive run reads it from its configBody (`constructPipeline.archive_config` accepts only a JSON boolean; the shipped `zip-archive-store` template sets `false`), a zip download from its request manifest. A missing key is false and a non-boolean refuses the archive (`rules.include_preview_files`). `rules.PREVIEW_FILE_PATTERN` mirrors backend `common/s3PathPatterns.PREVIEW_FILE_PATTERN`; `tests/test_preview_companions.py` pins the mirror and the manifest key.
-   **A splat held in USD has no thumbnail (#1445).** The 3D Preview Thumbnail's `usd_handler.load` raises `GaussianSplatInUsd` for a stage whose only rendered content is Gaussian splat prims, and `core` completes the run through `_complete_without_preview` with reason `gaussianSplatInUsd` instead of failing. `_is_gaussian_splat` recognises both forms 3DGRUT writes: `ParticleField*` prims (its USD exporter) and an NVIDIA Omniverse NuRec volume, a `Volume` with `omni:nurec:isNuRecVolume` true whose `OmniNuRecFieldAsset` fields name a `.nurec` file (its NuRec exporter, which the Splat Toolbox runs for its `.usdz`, beside an invisible 8-point collision mesh). The check reads that schema marker, never a file name, and only as a `bool` attribute whose value is true on a `Volume`: a `Volume` without it, a marker of another type (string, token, int) or with no value, and a marked prim of another type keep the plain no-geometry error. `tests/fixtures/splat-toolbox-nurec.usda` is the Splat Toolbox `.usdz`'s prim structure with no splat data. Drawing the Gaussians (USD 26 ParticleField, half or full precision attributes, partitions in sublayers, spherical-harmonics colour) was judged not small; a stage with a mesh beside the splat still draws the mesh.
-   **A failed Batch job reports its own reason (#1155).** The Cosmos (3, Predict, Reason, Transfer), GR00T and Image to 3D `pipelineEnd` call `container_failure_cause(error, label)` for the cause they send on the workflow's task token. A Lambda error document and a plain cause go through `failure_cause` (the CAD STEP agent's helper); a Batch job failure, whose `States.TaskFailed` cause is the Batch job description (`Attempts`, container instance and task ARNs, command), becomes `The <label> job failed: <status reason> (exit code N). See the execution logs for job <id>.` with every `arn:` string removed, bounded to 256 characters. The container's own last error line is not in that document and these containers send nothing on the task token; the message is the status reason, the exit code and the job id (the logs are under the execution's log links). `genAi/nvidia/tests/test_pipeline_end_failure_cause.py` pins the six copies to the GR00T one.
-   **LAS colour width is decided over the whole file (#1406).** `coord_xform/readers.py` `_las_colour_is_eight_bit` reads colour as 8-bit (kept as it is) when no channel of any point is above 255, else as 16-bit (shifted right by 8). A per-chunk decision would read a dark chunk of 16-bit data as 8-bit; the shift of 8-bit values gave 0 for every colour. The writer keeps its `* 256`, which the next read takes as 16-bit. `colorDepth` (`auto` default, `8`, `16`; `coord_xform.config.ColorDepth`, validated at launch in `constructPipeline._color_depth` and set as the LAS reader's `colour_depth` attribute by `run_pipeline`) overrides it: `8` always keeps the values as 8-bit (clipped to 255), `16` never does, and either skips the detection pass. `auto` reads a very dark 16-bit file (all values at most 255) as 8-bit and writes it brighter; `16` fixes that. Any other value is refused before the container starts.
-   **Run inputs (#1854, #1850).** `runner.input_asset_root` reads a single-file asset's root (the object's own key, no trailing `/`) as the folder holding it, so the run archives that one file and never lists its siblings. A companion entry (a key under `{key}/`) has the companion folder as its base, so the asset's own file and its companions have two bases and one root: `_run_inputs` compares entries by `runner.input_asset_identity` (the entry's `assetRootS3Key`, else its base), keeps each input's `baseKey`, and `run_archive` expands the inputs of each base apart, so both are archived in one run under the names each has alone (#2291, `container/tests/test_single_file_with_companion_folders.py`). In a later workflow step `resolve_manifest_input_files` hands the container two entry shapes that point away from the asset: an input an earlier step's output shadows (asset root kept, bucket/key/version of the output) and a new output file (no asset identity). `runner.shadowed_original` maps the first to the asset's original (root + `relativePath`, current version, never the output's); the second is left out and logged; a run with nothing left is refused. Entries of another asset still fail the one-asset check. `container/tests/test_single_file_and_later_step_inputs.py` pins the entry fields to backend `build_manifest_entry`.
-   **Streaming engine, never on disk.** `zip_archive_pipeline/engine/`: `reader.py` (ordered, byte-bounded ranged GETs of pinned versions across members, retried, length-checked), `zipstream.py` (ZIP64 local headers and 8-byte data descriptors for members that can reach 4 GiB, ZIP64 central records for any overflowing size or offset, ZIP64 end records past 65,535 entries or 4 GiB of directory, UTF-8 names, directory entries for empty folders, STORE or DEFLATE), `tarstream.py` (pax tar and tar.gz in plain write mode over a forward-only sink; the `w|` stream mode is quadratic per write and is not used), `sink.py` (multipart upload, part size `max(16 MiB, ceil(estimate / 9500))` rounded to 1 MiB and capped at 5 GiB, at most four parts in flight, aborted on any error and on SIGTERM). `container/tests/test_zip64_streaming.py` streams a member over 4 GiB and 70,000 entries and validates both with Python `zipfile` and `unzip -t` (set `ARCHIVE_TEST_TMPDIR` to put the file on disk).
-   **The workflow declares its own `systemConfig`** (`vamsSchema/workflow.json`): many input files, one asset, folders and the whole asset allowed, no input filters (the archive checks refuse blocked types), `concurrencyRestriction` `none` on purpose (a `perAsset` lock would make every zip download of an asset wait for the others; the pipeline only reads), output into the input asset, no metadata inputs, no trigger chaining. A bundle workflow without `systemConfig` is stored with the defaults (one file, no folders, no whole asset), which refused every zip download but a single file (#1125 D9). `backend/tests/handlers/zipDownloads/test_zip_bundle_launch_matrix.py` registers this bundle with the real importer and launches each selection shape through the real execute handler; keep it passing when either JSON file changes.
-   **Progress inside a member.** `runner.ProgressReporter` reports `bytesDone` while a member streams, every `PROGRESS_EVERY_BYTES` (64 MiB) or `PROGRESS_EVERY_SECONDS` (30 s), and after every `PROGRESS_EVERY_FILES` members; `StatusWriter` throttles the row writes to one per 5 s (#1125 D11, `container/tests/test_progress_within_member.py`).
-   **Container environment:** `ZIP_DOWNLOAD_REQUESTS_STORAGE_TABLE_NAME`, `ASSET_FILE_VERSIONS_STORAGE_TABLE_NAME` (zipArchive-run asset-version pins), `TASK_TOKEN`; the VAMS task token is heartbeated every `HEARTBEAT_SECONDS` (120 s). `taskTimeout` is 12 hours.

## Caching Model Weights on a Shared Filesystem

Six GPU pipelines cache HuggingFace weights on an EFS filesystem with an Amazon S3 backup, each through
its own copy of `model_manager.py`. The copies diverged and repeated the same three mistakes, none of
which fails a run -- they only make it slower, and one of them silently downloads gigabytes during
inference. Audit a new copy against these.

1.  **Key the cache directory by whatever the cache is FOR, and keep it in step with the S3 prefix.**
    All four Cosmos pipelines mount one filesystem at one path and set the identical
    `HF_CACHE_BASE = "/mnt/efs/cosmos-models/hf_cache"`, while each backs up to and restores from a
    different S3 prefix. The check asks only "does this directory hold any weights at all", so the first
    pipeline to run populates the shared directory and every other one reads a cache hit, skips its own
    S3 restore, and downloads its own weights from HuggingFace during inference instead -- on billed GPU
    time, on every run. The backup then uploads the combined directory to each pipeline's own prefix, so
    every prefix accumulates every other pipeline's weights. The directory now ends in the pipeline
    segment of its own `S3_HF_CACHE_PREFIX`, so the two cannot drift apart. **This lay dormant while the
    mount was broken** -- an unmounted path is an empty local directory, so the check correctly reported
    a miss -- and fixing the mount is what activates it. Image to 3D keys its cache per model
    (`hf_cache/{model_key}`), which is the pattern to follow. Clearing a shared cache is a deployment
    decision, never a run setting: a run that cleared it would pull weights from under the runs reading
    it. Image to 3D's `modelCacheGeneration` moves every model to a new directory and prefix
    (`hf_cache/g{N}/{model_key}`) instead, so nothing is deleted under a running job.

    **Weights a library keeps outside the HuggingFace layout belong under the same directory.** rembg
    stores its session ONNX files under `U2NET_HOME` and downloads them on first use, so a run that
    selected the BiRefNet session fetched 973 MB from a GitHub release every time, inside preprocessing,
    where the S3 backup never saw it. Image to 3D points `U2NET_HOME` at `hf_cache/{model_key}/rembg`,
    fetches the selected session's file in the cache stage (`model_manager.fetch_rembg_session`, seeded
    from the image's baked copy for the default session and retried like `fetch_repo`), and passes the
    file to `ensure_models_cached(..., required_files=...)` so a cache holding the model's weights but
    not the session's reports a miss. Each backend names its session explicitly rather than taking the
    library default, so the file fetched is the file read.

    **The start-up sweep of a shared cache removes only files older than any live job (#1689).** Every
    NVIDIA `entrypoint.sh` (Cosmos 3, Predict v1 and v2.5, Reason, Transfer, GR00T, and Image to 3D, whose
    sweep it copies) deletes `*.incomplete`, `*.lock` and xet files only when they are older than
    `HF_CACHE_STALE_MINUTES`, which the job definition sets from the Batch attempt duration plus an hour
    (`infra/lib/nestedStacks/pipelines/genAi/nvidia/hfCacheStale.ts`); without a whole number of minutes it
    removes nothing. An unconditional delete made a job that started during another job's download delete
    that job's partial files. `nvidia/tests/test_entrypoint_cache_sweep.py` runs each entrypoint's sweep.

2.  **Ask whether THIS RUN's weights are cached, not whether ANY are, and stop at the first file.**
    `matches = list(hub_dir.rglob(f"*{ext}"))` walks the whole tree once per extension and builds a list
    of every match only to test it for emptiness -- over a network filesystem, before any GPU work.
    Measured on Image to 3D: **477 s of a 606-second run**, more than the model's own generation, against
    **0.0 s** for a check that looks only under the repositories the selected model declares and returns
    at the first file it finds. A snapshot directory exists as soon as a download starts, so its presence
    proves nothing; look for `.safetensors`, `.bin`, `.pth` or `.ckpt` inside it, and for `.pt` where the
    repository ships its checkpoints that way, as Cosmos Transfer's does.

    This is also what separates one model VARIANT from another, which rule 1's directory split does not: a
    pipeline serving 2B and 14B, or Nano and Super, keeps them in one directory, and the repository name is
    what distinguishes them (`models--nvidia--Cosmos-Reason2-2B` against `-8B`). So the caller passes the
    run's own repository -- `ensure_models_cached(..., repos=(...))` -- and only the PRIMARY repository need
    be named: the S3 backup is written after a successful run, so a prefix holding the primary repository
    for a variant holds everything else that variant needed. A name that is wrong or unknown degrades to a
    restore, never to a hit on the wrong weights.

    **The per-repository check is byte-identical across all copies**, like the vendored
    `manifestHelper.py`. Edit one, propagate to the rest in the same change;
    `backendPipelines/genAi/nvidia/tests/test_model_cache_check.py` runs every pipeline's copy through the
    same behaviour and asserts the shared text has not diverged.

3.  **Verify the cache path is a network filesystem, and say so in the log.** The cache is a host path
    bind-mounted into the container, so from inside a job an empty local directory is indistinguishable
    from a shared filesystem -- which is how a broken EFS mount stayed invisible through a day of jobs
    while every run paid a full restore. Discriminate by filesystem TYPE (`nfs`/`nfs4` vs `xfs`) read
    from `/proc/mounts`, not by the presence of a mount point: a bind mount appears there whatever backs
    it, so a first version of this check passed on every run. A check that cannot fail is worse than no
    check. See `infra/lib/nestedStacks/pipelines/CLAUDE.md` for the launch-template half of the same
    failure.

## Fitting a Diffusion Pipeline onto a Smaller Card

`diffusers` offers several memory controls and they are not equally safe. They divide into two kinds, and
the distinction decides whether a run produces the right answer or a confident wrong one:

-   **Controls that MOVE things.** `enable_model_cpu_offload` and `enable_sequential_cpu_offload` re-place
    modules between devices between steps. Slower, and behaviour-preserving for a stock pipeline -- but a
    custom processor holding learned weights that the pipeline placed on the device ITSELF is not known to
    the offload hooks, and the forward pass then raises inside it. Installing the hooks succeeds, so the
    failure lands later and reads as a model fault.
-   **Controls that REPLACE things.** `enable_attention_slicing` is the one to watch.
    `Attention.set_attention_slice` finishes with an unconditional `self.set_processor(...)` to a built-in
    `SlicedAttnProcessor`. It checks nothing about what is already installed and has no preservation path --
    `set_processor` logs that it is removing "possibly trained weights". `set_use_memory_efficient_attention_xformers`
    replaces the processor too, though it at least copies state across for Custom Diffusion processors.

**So attention slicing destroys a custom attention processor, and a model whose behaviour LIVES in one is
ruined silently.** Image to 3D measured this: Step1X-3D's texture stage installs
`DecoupledMVRowColSelfAttnProcessor2_0` and loads `step1x-3d-ig2v.safetensors` into it, and that processor
carries both the reference-image conditioning and the coupling between the six views it generates. Slicing
replaced it, so the stage sampled SD-XL with neither, and wrote a 2048x2048 atlas of content drawn from the
prior -- several unrelated pairs of jeans, a teal top, red hair -- on a subject wearing none of it. The
pipeline loaded without complaint, logged a clean success, and shipped a plausible-looking texture of the
wrong thing. Removing the one call restored a clean likeness and still fit the 22 GiB card on VAE slicing
alone, since the decode is where a 2048x2048 output puts its largest allocation.

Three practical rules follow:

1.  **Before applying a memory control, look for a custom processor or adapter.** An `init_custom_adapter`,
    a `load_custom_adapter`, an IP-Adapter, a LoRA-in-processor, or any `set_attn_processor` call in the
    pipeline's own construction means attention slicing is off the table AND component offload is suspect.
    VAE slicing is the one that touches neither: it splits the decode, which is where a large output puts
    its biggest allocation anyway. On Image to 3D it was enough on its own for a 22 GiB card.

    Note how the two faults hid each other. Offload was applied alongside slicing and appeared to work,
    because slicing had already swapped the adapter for a built-in processor that offload handles fine.
    Removing slicing fixed the texture and immediately exposed the offload incompatibility on the very next
    run. **When two optimisations are applied together, neither has been tested.**

2.  **A control that cannot fail is not evidence that it worked.** Each of these is normally wrapped in a
    `try` so a diffusers version lacking one does not end a run that has already produced its geometry.
    `enable_attention_slicing` does not raise when it destroys an adapter -- it succeeds. Guard the
    behaviour with a test that the call is absent, not with a runtime check that cannot see the damage.
3.  **A sweep that changes the symptom without fixing it is pointing above itself.** Six runs varied the
    memory mode, the segmentation backend and the reference image and every one produced a different wrong
    atlas, which read as "none of these is the cause". True, but the sweep could not have succeeded:
    slicing was applied in every mode that produced a texture at all, and the only mode that skipped it ran
    out of memory and wrote nothing. Reading the code the pipeline actually runs, at the revision the image
    pins, cost one afternoon less than the sweeps did.

## Carrying Colour Across a Mesh Transformation

A pipeline that changes a mesh's topology -- decimation, a repair ladder, a reconstruction -- gets geometry
back and nothing else, so any colour has to be carried over. Three mistakes here all produce the same
symptom, a model that looks wrong in the viewer, and none of them fails a run. All three were live in Image
to 3D at once.

1.  **Ask what the quantity IS before choosing how to transfer it.** Colour is a continuous field over the
    surface, so the value at the nearest sample is an estimate of the value here. A **uv coordinate is
    not**: it indexes a discontinuous chart layout, where two adjacent vertices legitimately sit in
    unrelated islands of the atlas. Copying each new vertex the uv of its nearest old vertex therefore
    builds triangles that sweep across the atlas as they interpolate, sampling other charts and the
    unwritten space between them -- measured at 51% of one model's faces carrying a uv edge spanning more
    than a tenth of the atlas, which rendered as speckle over the whole model with a black back and a black
    face. Against each model's own untransferred output, as mean colour error over four rendered views:
    re-baking the atlas 7.9, collapsing it to per-vertex colour 10.9, copying the uv values **43.4**.

2.  **Query the SURFACE, not the vertices.** "Which point on the original surface is this" is a question
    about triangles, so the snapshot has to carry the original **faces**, not just its vertices. The
    nearest surviving _vertex_ is a different question with a different answer: a decimation removes four
    vertices in five, so the nearest survivor can be far from the surface point a new vertex stands on, and
    in a contact region -- a hand against a thigh -- it is on the wrong body part. Locate the closest point
    on the surface, take its barycentric coordinates in that triangle, and read the field there. Then
    **inset the read toward the triangle's centre by a fraction of a texel**: a decimation preserves the
    silhouette, so its surviving vertices sit on the original creases and chart borders, where rounding to
    a texel reaches into whatever the packer put next door.

3.  **A colour palette is not a texture, and a renderer will prove it.** Converting per-vertex colour to an
    image indexed by uv is only meaningful if neighbouring texels are neighbouring points on the surface.
    `trimesh`'s `ColorVisuals.to_texture` does not do that -- it emits one texel per distinct colour in
    deduplication order, a lookup table -- and a renderer does not look colour up per vertex. It
    interpolates the uv across each triangle and samples per **fragment**, so the interior of a triangle
    whose corners point at three scattered palette texels reads a line of unrelated entries, and a default
    bilinear sampler blends four unrelated neighbours even at a vertex. Measured on a shipped mesh: 97.5%
    of triangles had their corners more than eight palette texels apart, a median of 68 of a 184-wide
    palette, and **43% of rendered pixels came out badly wrong** against the colour the mesh carried.
    A flat-shaded preview hides this completely, because it never samples between the corners.

    Prefer the carrier each format actually reads: glTF carries a per-vertex colour array natively and
    round-trips it bit-exactly, and Wavefront OBJ needs an image, so bake one -- rasterise the colour into
    the charts an unwrap lays out and flood the gaps between charts from their nearest written texel.

4.  **Unwrap at unit scale, and measure the layout you get back.** xatlas works in absolute units with
    fixed epsilons and reports a chart it cannot parameterise by leaving all of its vertices at (0, 0),
    silently. The Blender agent models at its 60 mm print size in metres, so its meshes reach the re-bake
    0.06 units tall: 99,980 of 100,028 atlas vertices came back at the origin, the 48 placed seam splits
    fanned huge triangles from the corner, the rasteriser reported 13% coverage, the export carried an
    image, and the model rendered one flat colour. The same geometry a thousand times larger charted
    fully, on Linux and Windows alike. A uv layout is scale-free, so `texturing._unwrap` normalises the
    geometry before calling xatlas, checks the fraction of vertices at the origin, retries with bounded
    charts, and the re-bake declines a layout that stays collapsed in favour of per-vertex colour. **A
    successful log line from a stage that cannot fail is the thing to distrust**; the number to log is the
    one that would have been wrong.

5.  **A model's OWN atlas can be wrong for a renderer, and the fix is per-model.** Not only a transferred
    atlas tears -- a model that bakes a densely chart-packed one (thousands of small auto-unwrap islands
    with unwritten background between them) ships an atlas that is complete yet tears when a renderer
    samples per fragment across an island edge, the same speckle the copied-uv path produced. So a
    PRESERVED atlas is not delivered one way: a contiguous atlas ships intact with its gaps flooded, while
    a chart-packed one is collapsed to per-vertex colour read from the mesh's OWN uv (distinct from the
    lossy nearest-vertex snapshot the topology-change fallback uses). That read is not the texel a vertex
    names: every exported vertex is split at a uv seam and sits on its island's border, where the texel is
    the next island's bake margin, so each corner is read a texel and a half inside its face and a vertex's
    corners are averaged. Nor is every texel a colour: a sample that reads exactly black is the cleared
    background between islands, which the bake never writes for an island narrower than a texel -- 40% of
    the agent's atlas -- and is left out, and a vertex with no written sample takes the reading of the
    copies that meet at its position, because a black dot on a brown coat is what a blind judge calls
    pitted. The decision is a property of the MODEL, declared as `ModelAdapter.ATLAS_IS_CHART_PACKED` and
    read off the selected adapter, so collapsing the one model that tears (the Blender agent) cannot
    regress a model whose atlas is contiguous (Step1X-3D's own 2048x2048 texture stage) -- scope the
    collapse to the model measured to need it, never to every preserved atlas. Collapsing leaves that mesh
    with no atlas, so the glTF export then welds the per-vertex splits the bake left behind (measured six
    to one on the agent's mesh), each merged vertex taking the mean colour of its copies, and recomputes
    smooth normals; a mesh that still carries an atlas keeps its uv seams split, since welding them would
    leave the uv array addressing positions that no longer exist.

6.  **Carry a per-face colour by its cell's index, not through VTK's own cell data.** `vtkPolyData` orders
    its cells, and their cell data, vertices, lines, polygons, then strips. `vtkTriangleFilter` gives each
    cell's triangles one after another in that order, but on a mesh whose polygons are all triangles and
    that also holds lines, vertices or strips it returns more cell-data rows than cells (1,601 rows for 801
    cells in VTK 9.6, some of them garbage), and it makes fewer than n - 2 triangles of a polygon with a
    repeated corner. pyvista's `is_all_triangles` ignores strips, so code that skips the filter on it drops
    the strips and every colour after them moves by a cell. The 3D Thumbnail decimation
    (`geometry_budget._triangles_with_face_colours`) reads the polygons' and the strips' colours at their
    own offsets, keeps polygons that are all triangles as they are, and triangulates the other polygons and
    the strips on their own with each cell's index as cell data, using it only when there is one index per
    triangle.

**Get ground truth by switching the transformation off.** None of the above was separable from "the model's
texture is bad" until a run with `MESH_CLEANUP=false` shipped each model's atlas untouched. That reference
settled it in one round: two models' own textures were clean likenesses, so everything wrong in a cleaned
result had been introduced by the pipeline, while a third produced unrelated content that no transfer could
have helped -- and that turned out to be a separate fault of this pipeline's own, in the memory controls it
applied to that model's texture stage. When a pipeline has a switch that bypasses its own processing, that switch
is a measurement instrument -- use it before changing the processing.

**Render per fragment when judging texture placement.** A GL-free orthographic rasteriser with a depth
buffer is enough, but it has to interpolate per pixel and sample the atlas there. A flat colour per face is
what makes a broken parameterisation and a packed palette both look fine.

## Running a Coding Agent as a Pipeline Stage

Image to 3D has one generation path that is not a model but an agent: OpenAI's Codex CLI, reasoning with a
vision model on Amazon Bedrock, driving a headless Blender until the model matches the photographs
(`backendPipelines/genAi/imageTo3d/container/models/blenderagent.py`). Four things about it generalise to
any stage that runs an agent, and each was found by measurement rather than reasoning.

1.  **The agent's confinement is configuration, and each key is load-bearing.** Codex's `workspace-write`
    sandbox carves `/tmp` and `$TMPDIR` out as writable BY DEFAULT, and the pipeline's own input, work and
    output directories live under `/tmp`. So the agent's workspace sits outside `/tmp`, and
    `exclude_slash_tmp` and `exclude_tmpdir_env_var` are set, so writable means the workspace and nothing
    else. Its commands get no network. Credentials are excluded from the environment its commands see; the
    model is reached by the agent process alone. Test the configuration keys, not the behaviour -- a
    misconfigured sandbox does not fail, it widens.
2.  **Completion is a set of files, never the final message.** The agent's instructions make the
    deliverable `output/model.glb` plus a `DONE.json`, and the adapter checks for the mesh and loads it. A
    message claiming completion is not evidence of anything. The same holds at the other end: **read the
    input the stage edits before the agent starts, and fail the run when it does not load.** Handed a
    modify input its STEP reader refused, the GenAI CAD STEP agent built a placeholder cube, and the run
    saved it as a new version of the input file under a success status;
    `genAi/cadStepAgent/container/cad_step_agent/run.py` (`read_input`, and the same rule in
    `derive_outcome`) now ends such a run before any model call.
3.  **The agent's wire protocol and Bedrock's do not meet, so bridge them locally on the task role.** Codex
    speaks only the OpenAI Responses API (its config reference: `responses` is the only `wire_api`);
    Bedrock exposes OpenAI-compatible Chat Completions and nothing else. A LiteLLM proxy on loopback
    inside the container bridges the two and calls Converse with boto3's default credential chain, so no
    API key is minted or stored. Prove the bridge with the real agent BEFORE the first live run: the
    OpenAI SDK's request shapes are not Codex's. The pre-flight caught that Codex's `--image` flag takes a
    comma-separated LIST and swallows a trailing positional prompt -- the agent then reads an empty stdin
    and exits having done nothing, with a zero-length run that a report would have shown as "no mesh".
    The prompt goes on stdin, named by `-`.

    The first LIVE run then found the shape the pre-flight could not: the agent looked at its own render
    with `view_image`, whose result carries the image, and Bedrock rejected it -- the OpenAI models there
    refuse an image INSIDE a Converse tool result while accepting one beside it in the same user turn.
    Probe every placement a mid-conversation image can take before concluding a model "does not do images";
    only one of six failed. The bridge hook that lifts images out of tool outputs
    (`blenderagent_tools/bridge_image_hook.py`) is the fix, verified against the model with the exact
    failing request. And make a failure carry its evidence: that run's cause was only readable because the
    adapter had by then learnt to collect the agent's event stream BEFORE raising and to put a digest of it
    in the exception -- the two runs before it died with a one-line stderr tail and nothing else.

4.  **The model id is deployment configuration, never a constant or a template field.** The intended model
    was not in the Bedrock catalogue when this was built, and which models an account may invoke differs by
    partition and entitlement. `models.blenderagent.bedrockModelId` carries it: the commercial template
    ships `global.openai.gpt-6-astra`, the GovCloud and EU Sovereign templates ship it empty, and
    `getConfig()` requires it whenever the agent is enabled and rejects a `global.`/`us.` prefix outside
    `aws`. The construct passes it to the job as `BLENDERAGENT_BEDROCK_MODEL_ID` and names it in the job
    role's `bedrock:InvokeModel` grant, so a per-run override would name a model the role cannot call.
    The sandbox mode is fixed in the adapter for the same reason: it is a security boundary, not a run
    option. Test: `infra/test/config/configPartitionValidation.test.ts`.
5.  **State the downstream acceptance criteria to the agent exactly, and give it a tool for any criterion
    it cannot cheaply meet.** The first finished model failed the print gate with 34 bodies where one is
    expected. The agent had done what it was told: its instructions said several closed objects were
    acceptable, so it built a figure from closed primitives and joined none, and the gate counts each as a
    detached piece. An agent optimises the contract it is given, so a criterion the gate applies that the
    instructions soften is a run wasted on a model that looks right. Fusing many parts into one manifold
    body is also not a one-liner in `bpy`, so it is a tool (`bl_solidify.py`) and a mandatory step, not a
    request. Read the agent's own known-deviations list too: the same run reported that the export checker
    was wrong about its file, and it was.

6.  **The agent's own checks must measure the criterion the gate measures, not a proxy for it.** The
    inspection tool reported "watertight" per shell, and the agent read ten closed parts floating apart as
    one finished model, wrote so in its record, and stopped. Closedness is not connectedness; the gate
    counts pieces. Once the tool counted bodies and the fuse step refused a multi-body result outright,
    the failure became impossible to declare complete. When an agent's self-report and the gate disagree,
    the tool the agent trusted is the first suspect. The same holds for what the agent says it SAW: one
    run described a blue cat as "ginger" for three iterations after a Blender hue node did the opposite of
    what it assumed, and across five judged builds the agent scored its own silhouette and proportions 7
    where a blind judge gave 3 and 2. So the render tool now prints each render's and each reference's mean
    colour as a hex value and a word, and the instructions require those words in the notes. Give the
    agent the measurement in a form it has to copy, and judge its output with something that is not it.

7.  **Give the agent the judge itself, and the parts of the answer the input already holds.** The pipeline
    applies a print gate, shape descriptors and a silhouette match after the agent hands over, and all of
    it is Python in the same image; `blenderagent_tools/agent_gate.py` imports those modules and runs them
    on the agent's export inside its sandbox, so the agent iterates against the numbers it will be judged
    by rather than its impression of a render. And where the photograph already answers a question
    exactly -- the front outline, the proportions, the colours -- a tool reads the answer off it
    (`bl_silhouette_base.py`) instead of asking the agent to reinvent it from primitives, which six runs
    did at 3 of 10 for silhouette. The agent's job becomes what the photograph cannot say: depth, the
    sides, what projects. Measured on the first run with both: the blind judge moved the agent from fifth
    of five to second, silhouette 4 to 8, face 2 to 7, colour 6 to 9, in fewer iterations and tokens than
    any primitive build. Then the model: with the same instructions, tools and budget, GPT-5.6 placed third
    and GPT-6 Astra placed first in both modes, at three to four times the tokens -- it used the gate tool
    to measure, reshaped what the measurement named, and re-measured. Give the agent the judge, and then
    give it a model that will listen to it.

8.  **A model id the bridge library does not know gets no tools, silently.** LiteLLM decides which request
    fields a Bedrock Converse model accepts by looking the id up in its own model map, and with
    `drop_params` on it removes anything it decides is unsupported without a word. GPT-6 Astra, released
    after the pinned LiteLLM, came back as "no tools, no reasoning effort": the agent answered the opening
    prompt in 13 seconds with "this session provides no filesystem, terminal, or Blender tools" and ran
    nothing, while GPT-5.6 through the same bridge ran the whole job. The bridge now registers the
    configured id with the capabilities of its nearest known sibling before the first request
    (`bridge_image_hook.ensure_model_known`), so a new model needs nothing but its id. The symptom to
    recognise: a run that ends in seconds, exit 0, zero commands, and a polite message about missing tools.
9.  **When the agent needs another model, broker it through files; do not open the sandbox.** The texture
    work wants an image model (Stability AI inpainting on Bedrock, which runs only through its `us.`
    inference profiles), and the agent's commands have no network and no credentials by design. So the
    agent writes a request file into its workspace, a thread in the pipeline process
    (`container/agent_broker.py`) serves it with the task role, confines every path to the workspace, allows
    only the listed operations, and writes the result back; the agent-side tool waits for the file. The
    confinement is unchanged, the capability is added, and every call is visible in the job log.
10. **Hand an image model a picture, not an atlas -- and return only what it was asked to change.** An
    inpainting model completes pictures; a packed uv atlas is islands with nothing around them, and the
    first live request on one came back a uniform grey-brown. Render the surface from a view, mask what
    needs filling in that picture, and bake the completed picture back with a depth test
    (`blenderagent_tools/bl_view_fill.py`, arithmetic in bpy-free `view_fill.py` so it is tested without
    Blender). And a model's whole output comes back through a resize, so a masked edit is composited under
    its mask in the broker: the agent's "distorted protected detail" was the round trip, not the model.
11. **A completed response that produced nothing is one the model never made; refuse it on the bridge.**
    Bedrock answers a small share of `ConverseStream` calls -- six of one session's 662 -- with HTTP 200 and
    a usage of zero input and zero output tokens. The bridge translates that into a `response.completed`
    event, and Codex reads a completed response as the end of its turn: the agent stops with the build
    where it stood, exit 0, and no error anywhere in its own log. Every completion the model actually made
    carries a function call or text and bills output tokens, so the bridge hook reads the response stream
    and raises on a completion whose output holds neither and whose usage bills no output tokens
    (`bridge_image_hook.empty_completion`). The input count is not read: the bridge fills a zero prompt
    count from its own token counter, so on the fault it can be non-zero. The proxy turns the raise into an
    error frame with no `[DONE]`, and Codex re-sends the request with its in-memory history, up to its
    `stream_max_retries`. The fault is measured in AWS CloudTrail, not in the agent's log, which shows only
    a turn that ended early: list the `ConverseStream` events
    (`aws cloudtrail lookup-events --lookup-attributes AttributeKey=EventName,AttributeValue=ConverseStream`),
    pair each `AwsApiCall` record's `requestID` with the `AwsServiceEvent` whose
    `serviceEventDetails.parentRequestId` matches, and read `inputTokens` and `outputTokens` from that
    event's `serviceEventDetails.AdditionalEventData.additionalEntries`; the task role's session name in
    `userIdentity.arn` is the Batch job id, which is how one run's calls are told from another's.

An agent's record of its own work -- notes, self-assessment, scripts -- belongs on the EXECUTION beside
the run report, through `GenerationResult.diagnostics`, and not in the asset; its renders and full
transcript go to the auxiliary prefix with an index beside the report, because the results prefix is read
as text (see Pipeline S3 Output Paths).

## Registering Sub-Processes and Logs (abort, stage status, log sources)

A pipeline reports the resources it starts by putting one event on the orchestration bus.
`backend/backend/handlers/workflows/sfn/registerPipelineExecution.py` appends them to the
pipeline-execution row, and three readers consume the record: abort (`registeredSubExecutions`), the
execution details API (`availableLogs` on every step; `subExecutions` with per-stage status behind
`includeSubExecutions=true`, derived at read time from the sub-state-machine definition and history —
nothing about stages is stored), and the full-mode logs API (`logSources`, one source at a time by `logId`).

Event contract:

-   `Source` = `<ORCHESTRATION_EVENT_SOURCE_PREFIX>.execution.<executionId>.pipeline.<pipelineExecutionId>`
    (the manifest/payload already carries it). The handler ignores an event whose `Source` does not end in
    `.pipeline.<pipelineExecutionId>` for the id the detail names.
-   `DetailType` = `pipeline.execution.register`.
-   `Detail.pipelineExecutionId` (required); `Detail.subExecution` =
    `{resourceType, <locator keys>, stageName?, label?}`; `Detail.logs[]` =
    `{logGroupArn, logGroupName, logStreamName, logStreamPrefix, stageName?, label?, sourceType?}` with
    `sourceType` one of `stateMachine | lambda | batch | ecs | container | custom` (anything else is stored
    as `custom`).
-   Validators: `CLOUDWATCH_LOG_GROUP_ARN`, `CLOUDWATCH_LOG_GROUP_NAME`, `LOG_STREAM_NAME` (also the prefix
    — no `:` or `*`), `SFN_STATE_NAME` (`^[^\x00-\x1f\x7f]{1,80}$`), `DISPLAY_LABEL` (same class, 1–128),
    `LOG_SOURCE_TYPE`. An invalid optional field is dropped with a warning; the entry survives.
-   Dedup is by location `(logGroupArn without ":*" | logGroupName, logStreamName, logStreamPrefix)`; a
    redelivered entry that carries `stageName` / `label` / `sourceType` the stored one lacks merges them in.
    At most 50 logs and 50 sub-executions are stored per pipeline execution. Registration stays best-effort:
    wrap `put_events` so a failure logs and returns.

What every built-in emits (the `register_sub_execution` helper in each `openPipeline.py`, or
`register_batch_job` in `executeBatchJob.py`):

-   The state-machine log entry with `sourceType: "stateMachine"`, `label: "<pipeline> state machine"`; the
    `subExecution` with `label: "<pipeline> processing"`.
-   One **container** entry per Batch state, only when the env vars are present:

    ```python
    {"logGroupArn": BATCH_JOB_LOG_GROUP_ARN, "logGroupName": BATCH_JOB_LOG_GROUP_NAME,
     "logStreamPrefix": f"{<job definition name>}/default/", "stageName": "<Batch state name>",
     "sourceType": "batch", "label": "<Batch state name> container"}
    ```

    Which group that is depends on the compute family. The ten **Fargate** job definitions (coordinate
    transform, COG conversion, the 3D Basic Conversion Batch tier, Blender renderer, 3D thumbnail, PDAL,
    Potree, video SOP/BOM extraction, zip archive, and the GenAI CAD STEP agent on its `fargate` runtime)
    write through the `awslogs` driver to a VAMS-owned,
    KMS-encrypted `/aws/vendedlogs/Pipelines/<Name><hash>` group, and
    register **that** group;
    the **GPU** Batch pipelines (NVIDIA Cosmos, FoundationFlow, GR00T, Isaac Lab, Splat Toolbox) set no log configuration,
    so theirs is AWS Batch's default `/aws/batch/job`. In both families the stream is
    `<jobDefinitionName>/default/<ecs-task-id>` — the Fargate construct sets `awslogs-stream-prefix` to the
    physical (hashed) job definition name, the same string the producer's derived `*_JOB_DEFINITION_NAME`
    resolves to. Container output does not print the VAMS execution ids, so a registered prefix that the
    real stream falls under is what lets the read skip the execution-scope terms; a prefix the stream does
    not start with reads as `scoped`, and the filter drops every container line.

-   **Batch states that submit the same job definition share one stream prefix**, so register only the
    state the run is routed to. The registration handler dedups log entries by location and keeps the
    first entry's `stageName`, so registering every such state attributes the run's container lines to
    whichever state was listed first. The 3D thumbnail pipeline's standard and large tiers are the case
    in the tree (`preview/3dThumbnail/lambda/openPipeline.py`).

-   **A state machine that runs Lambda tasks registers each task's `/aws/lambda/<function>` group** with
    `sourceType: "lambda"` and `stageName` = the state that runs it (the Map state for a function inside a
    Map), and those functions put BOTH the workflow and the pipeline execution id on every line they log.
    Every run shares the group, and a registered shared group is read with both ids as required terms, so
    a line without them is not shown and an unregistered group is not read at all. `system/genAiMetadata`
    is the example: `openPipeline` takes the function names from `ANALYSIS_FUNCTION_NAMES` and derives
    each ARN from the state machine group's, and every handler calls
    `executionLogKeys.bind_execution_ids` before it logs (the 3D render image uses a root-handler filter).

CDK rules for those env values (`infra/lib/nestedStacks/pipelines/**`):

-   The registering lambda's environment spreads one of the two helpers in
    `infra/lib/helper/batchJobLogGroup.ts`: `...vendedBatchJobLogGroupEnvironment(containerLogGroup)` for a
    Fargate pipeline (the group its `BatchFargatePipelineConstruct` was given as `logGroup`; the Potree
    builder sets `PDAL_` / `POTREE_JOB_LOG_GROUP_NAME` / `_ARN` inline because its two jobs write to two
    groups), or `...batchJobLogGroupEnvironment()` for a GPU pipeline — `BATCH_JOB_LOG_GROUP_NAME =
"/aws/batch/job"` and `BATCH_JOB_LOG_GROUP_ARN = IAMArn(BATCH_JOB_LOG_GROUP_NAME).loggroup`, the colon
    `log-group:` form. The helper is the one place the default group is named: never spell the literal or
    derive the ARN in a builder, and never `formatArn(..., ArnFormat.SLASH_RESOURCE_NAME)`, which renders
    `log-group//aws/batch/job`, fails `CLOUDWATCH_LOG_GROUP_ARN`, and degrades the entry to a name-only
    read. Beside those two, the builder sets
    the job-definition env its producer reads (`BATCH_JOB_DEFINITION_NAME` for an `openPipeline.py`, `PDAL_` /
    `POTREE_JOB_DEFINITION_NAME` for the two Potree states, the pre-existing `BATCH_JOB_DEFINITION` for an
    `executeBatchJob.py`) from the `{ jobDefinitionName }` the construct passes it — a per-builder
    `OpenPipelineBatchLogProps` interface in the `openPipeline` builders.
-   `jobDefinitionName` is the job definition **name**, never its ARN: Fargate `EcsJobDefinition` →
    `.jobDefinitionName` (a token that resolves to the hashed name); GPU `CfnJobDefinition` given a
    `jobDefinitionName` prop → that same string (never `.ref`, the ARN with revision); an unnamed
    `CfnJobDefinition` → `jobDefinitionNameFromRef(jobDef.ref)` from the same helper. An ARN in
    `logStreamPrefix` contains `:`, fails `LOG_STREAM_NAME`, and leaves the container source permanently
    `unscoped`.
-   `stageName` must equal the ASL state name, which is the CDK construct id because no construct sets
    `stateName`. `infra/test/pipelines/batchLogRegistrationEnvFargate.test.ts`,
    `batchLogRegistrationEnvGpu.test.ts` and `containerLogRegistrationEnvEcs.test.ts` synthesize each
    pipeline construct (`infra/test/support/pipelineConstructHarness.ts`), parse its ASL
    (`infra/test/support/asl.ts`) and assert that every module-level `*_STATE_NAME = "…"` literal the
    producer declares (`declaredStageNames`; for cosmos, the `COSMOS_BATCH_STATE_NAME` env value) is a
    key of `States`; renaming a Batch construct without changing the producer's `stageName` fails those
    tests instead of silently breaking the stage ⇄ history join. Declare a stage name as a module-level
    string literal, never built at runtime, or the test cannot see it.
-   A `lambda` entry uses `` `/aws/lambda/${fn.functionName}` `` with `IAMArn(name).loggroup`; never read
    `fn.logGroup` on a function without an explicit log group (it synthesizes a `Custom::LogRetention`
    resource). A producer registering many functions may take only their names in one JSON env value and
    derive each ARN from its state machine group's ARN, as `system/genAiMetadata` does, which keeps the
    function inside the 4 KB Lambda environment limit.

Producer tests (`lambda/tests/test_manifest_refactor.py`, `test_batch_job_registration.py`) assert the new
keys and that the emitted `logGroupArn` passes `CLOUDWATCH_LOG_GROUP_ARN` and `logStreamPrefix` passes
`LOG_STREAM_NAME`. Run each pipeline's `tests/` in its own pytest process (module-name collision across
pipelines).

**Work a stopped execution leaves running.** Abort and a failure elsewhere in the workflow stop a
registered `stepFunctionsExecution`, and a stopped execution runs no further states, so anything its
states started outside a Step Functions `.sync` integration keeps running unless the pipeline cleans it
up itself. `multi/rapidPipelineEKS` is the example for its Kubernetes job: CONSTRUCT_PIPELINE records each
job name under `$$.Execution.Name` in the auxiliary bucket, and an EventBridge rule on the state
machine's own `ABORTED` / `TIMED_OUT` / `FAILED` status changes invokes the handler's
`EXECUTION_END_CLEANUP`, which rejects any other state machine and deletes the recorded jobs. The rule's
`targets.LambdaFunction` permission carries `SourceArn` only, so the construct adds `SourceAccount`
(`infra/test/pipelines/eksExecutionEndCleanup.test.ts`). The target's `retryAttempts` covers only
EventBridge's delivery; a handler that returns an error body has succeeded as far as Lambda is concerned,
so `lambda_handler` raises for a 5xx `EXECUTION_END_CLEANUP` result (never for its 400/403 rejections)
and the construct pins Lambda's asynchronous retries with `configureAsyncInvoke` (no destination).

## Tagging the Jobs a Pipeline Submits

A Lambda that submits an AWS Batch job itself (`executeBatchJob.py` in coordinate transform, the CAD STEP agent's `fargate` runtime, Isaac Lab and zipArchive) reads the pipeline's job tags (`vams:stackname`, `vams:pipeline`) from `PIPELINE_JOB_TAGS`, a JSON object its construct sets with `configureLambdaBatchJobTagging` (which also grants the scoped `batch:TagResource` that tagging on submit needs), and passes them on every submit:

```python
PIPELINE_JOB_TAGS = json.loads(os.environ.get("PIPELINE_JOB_TAGS") or "{}")
...
if PIPELINE_JOB_TAGS:
    submit_params["tags"] = PIPELINE_JOB_TAGS
response = batch.submit_job(**submit_params)
```

The Lambda that builds a Kubernetes Job (RapidPipeline EKS `consolidated_handler.py`) spreads `PIPELINE_JOB_LABELS` (`vams/pipeline`) into the Job's and the pod template's `labels`, next to the labels it finds its own job by. A later release scopes each pipeline role's terminate and stop permissions to these tags, so a new submit site carries them too: `infra/test/pipelines/pipelineJobTags.test.ts` fails on a `submit_job(` without `PIPELINE_JOB_TAGS` and on a `create_namespaced_job(` without the label. The CDK side is `infra/lib/nestedStacks/pipelines/CLAUDE.md` "Every Job a Pipeline Starts Carries the Pipeline Job Tags".

## Every boto3 Client Carries the Adaptive Retry Configuration

Every `boto3.client(...)` and `boto3.resource(...)` in this tree takes the shared retry configuration:

```python
from botocore.config import Config

retry_config = Config(retries={'max_attempts': 5, 'mode': 'adaptive'})

s3 = boto3.client('s3', config=retry_config)
sfn_client = boto3.client('stepfunctions', config=retry_config)
```

This is the same rule as `backend/CLAUDE.md` Rule 6, and it applies here for a sharper reason: a
pipeline Lambda or container runs against Step Functions, Amazon S3, and EventBridge for the length of a
job — hours, on the GPU pipelines — so a bare client sits on botocore's default retry mode with no
client-side rate limiting, and a sustained burst surfaces as a throttling error on the caller instead of
being smoothed.

Declare the constant **above the first client**, not merely after the imports. A handful of modules here
interleave imports with executable code (`multi/rapidPipelineEKS/lambda/consolidated_handler.py` builds
a client and then keeps importing), and a constant placed after the last import lands below the client
that uses it — `NameError` at module import, which in a Lambda is a cold-start 500 on every request.

**A deliberate departure needs a comment saying why.** A call that must NOT retry — a non-idempotent
operation where a retry would duplicate work — is a legitimate exception, but it has to be
distinguishable from an oversight, because the ratchet cannot tell them apart.

`backend/tests/common/workflows/test_pipeline_boto_clients_configured.py` holds this at zero bare
clients. It is scoped to `backendPipelines/`; the separate ratchet for `backend/backend` does not cover
this tree, which is how 137 bare clients across 68 files sat invisible behind a green "59 → 0" for the
API handlers.

## Decoding Untrusted Images and Video

The 3D thumbnail container also writes previews for images, TGA/TIFF and video (`preview_pipeline/media_preview.py`, handlers `format_handlers/image_handler.py` and `video_handler.py`), registered as a second pipeline and workflow, **Media Preview Thumbnail**, from `preview/3dThumbnail/vamsSchemaMedia/` behind `app.pipelines.useMediaPreviews` (a missing block is off; the container deploys for it or for `usePreview3dThumbnail`). The rules a media decoder follows:

-   **Check the header before decoding.** The pixel count comes from the file header and is checked against `resources.image_pixel_budget` (derived from the task's memory) before any raster is allocated; Pillow's own bomb check is switched off only for `Image.open` (it raises before the size can be read) and back on at the budget for the decode. A JPEG decodes at reduced size (`draft`) when only a thumbnail is wanted. A refusal names the file type and the limit.
-   **One reader per risk.** Pillow reads what it can; a TIFF it cannot read (16-bit colour, float samples) falls back to `tifffile`, whose codecs come from `imagecodecs` (a hash-locked, wheel-only dependency: the Dockerfile's pip install carries `--only-binary=imagecodecs,av,tifffile`; its bundled libraries and licences are listed in `NOTICE.md`). The fallback decodes only `image_handler.ALLOWED_TIFF_COMPRESSIONS` (LZW, Deflate, PackBits, Zstandard, LZMA, JPEG, LERC): the compression is read from the header and refused before any decoder runs, because imagecodecs carries about 90 codecs an untrusted file must not be able to select. Pillow's TIFF reader applies the Orientation tag itself, every other format is turned upright from EXIF in `load_raster`, so never apply it twice. An associated-alpha gray image (Pillow mode `La`, a gray+alpha TIFF whose ExtraSamples says premultiplied) converts to RGBA only through `LA`; `to_rgb8` covers every Pillow mode and `tests/test_thumbnail_media_images.py::TestTiffColourModes` has a fixture for each. A TIFF compression outside that set fails with a message naming it, and the tifffile fallback counts a float or multi-sample image in bytes (not pixels) against the memory share before decoding.
-   **Video opens as a local file through an allowlist.** `av.open(..., format=<name from an allowlist>, options={"protocol_whitelist": "file"})`: no network, no probing for `concat`, `hls`, `image2` or devices. Frames come from seeks at evenly spaced timestamps within a time limit and a frame cap. The image installs no Debian `ffmpeg`: PyAV's wheels carry the (LGPL) FFmpeg libraries, so the licence notice and the lock cover them.
-   **The ffmpeg command line follows the same rule.** The Cosmos 3 container converts a `.mov` input to `.mp4` before the framework, which reads only `.mp4` video (`genAi/nvidia/cosmos/3/container/inference.py` `mp4_vision_path`, #3197): an argument list with no shell on absolute local paths, `-nostdin`, `-protocol_whitelist file` and `-f <demuxer>` from `CONVERTIBLE_VIDEO_DEMUXERS` before `-i`, a time limit per attempt, stream copy first and an H.264 re-encode second, the output in a work folder outside the output directory (every video there is uploaded as a run artifact), and a failure message that names the input's type, not its path. Generation and reasoning inputs both go through this one function; do not add a second ffmpeg conversion of an input file. `container/tests/test_cosmos3_mov_input.py` holds the extensions the bundles, the launch Lambda and the CDK construct accept to the types the framework reads or the container converts, so a video type added to a filter fails the test until the conversion covers it.
-   **A preview is strictly under the limit.** `image_utils.MAX_FILE_SIZE_BYTES` (5 MiB) is the same limit as `PREVIEW_FILE_SIZE_LIMIT_BYTES` in `backend/backend/common/s3PathPatterns.py` and `web/src/common/constants/fileFormats.ts`; every size check is `<`, and drift tests (`tests/test_thumbnail_media_drift.py`, `backend/tests/common/test_s3PathPatterns_preview_rule.py`, `infra/test/pipelines/useMediaPreviews.test.ts`) keep the lists and the limit equal. An image the web already shows as its own preview (extension in the shared list, size strictly under the limit) gets no preview: `openPipeline.py` ends such a run with `SendTaskSuccess` before the state machine starts, from the HEAD it already makes for the compute tier. `.tga`, `.tif` and `.tiff` are never in the preview lists.
-   **Fixtures are generated in the test** (`tests/media_samples.py`): Pillow, `tifffile` and PyAV write every image and video, so nothing binary is committed.
-   **One deployment, two workflows.** The Lambda environment and the Batch states always carry the media paths; `useMediaPreviews` and `usePreview3dThumbnail` only choose which workflow is registered. A run that writes no preview (an image shown as its own preview, a downscale that saves nothing, an animated image left alone, an audio-only file) completes successfully and writes `preview-not-generated.json` under the results folder (`media_preview.NO_PREVIEW_RESULT_FILENAME`; the Open Pipeline Lambda writes the same document for the runs it ends, with an inline `s3:PutObject` grant limited to that one document name in the results folders of the asset buckets, the bucket the results folder is in; a failed write is logged at ERROR and named in the task output and the run's message), so the execution says why. Tests assert the message and the document.

## Contract Differences Between Releases

The differences a pipeline, a fork or a script written for an earlier release can see (the input payload, `jobName`, retries, step validation, validation messages, execution statuses and fields, the Step Functions input) live in the porting guides, `documentation/docusaurus-site/docs/pipelines/migrating-pipelines-v25-to-v26.md` and `migrating-pipelines-v26-to-v27.md`, with a summary in `deployment/update-the-solution.md`. A change that alters any of them adds a line to the current porting guide and the update guide; this file describes the current contract only.

## Test Conventions

Pipeline tests run with pytest's defaults — there is no `pytest.ini` anywhere under `backendPipelines/`,
so no suite there runs `--strict-markers` and an unregistered marker only warns. Most test trees register
`unit` through a `pytest_configure` hook in their `conftest.py`; none registers `temporary`.

**A rule that must hold for EVERY pipeline goes in `backendPipelines/tests/`.**
`test_open_pipeline_extension_gates.py` is the worked example: it loads all nine `openPipeline.py`
handlers by path under per-pipeline module names and asserts each tests EXACT membership of its parsed
`ALLOWED_INPUT_FILEEXTENSIONS` list. `in` against the joined env string is substring containment, which
admits any prefix of a listed extension (`.us` passes for `.usd,.usda`), and the loose form spread by
copying an existing pipeline — which is precisely what a per-pipeline test cannot catch. When the test
was written it covered seven handlers: two had been fixed and five had not, and no per-pipeline suite
noticed. The handler count is the `PIPELINES` tuple in that file — recompute it with
`grep -c '^    ("[A-Za-z0-9]*", "backendPipelines/' backendPipelines/tests/test_open_pipeline_extension_gates.py`.

**Give every test module a suite-private basename.** Pipelines are near-copies of one another, so their
test files collide: `test_extension_gate.py`, `test_manifest_refactor.py`,
`test_construct_pipeline_failure_reporting.py`, `test_open_pipeline_function_error.py`,
`test_pipeline_end_token_routes.py`, `test_output_relative_subdir.py` and both `conftest.py` files under
`pcPotreeViewer` each exist in two or more pipelines. No tests directory carries an `__init__.py`, so a
single pytest process that collects two same-named modules ERRORS at collection with `import file
mismatch` — which is why `pytest backendPipelines/` cannot be run as one command today, and why the
suites have to be invoked one directory at a time. Worse than the inconvenience: with a different
invocation order a suite can import ANOTHER pipeline's same-named module and assert against the wrong
file while passing. Prefix a new file with its pipeline (`test_splat_extension_gate.py`).

**CI runs every tests directory, one process each.** The `pipelines-test` jobs in `.github/workflows/ci.yml`
run `backendPipelines/ci/pipeline_tests.py`, which finds every directory named `tests` holding a `test_*.py`
module and runs `python -m pytest tests -q` from its parent, on Python 3.12 (the Lambda runtime), in a
virtual environment built with uv (on `PATH`; CI installs the pinned version, and each suite's environment names it in `VAMS_PIPELINE_TESTS_UV`) from, in order: `ci/requirements-common.txt` (the export of `ci/uv.lock`: pytest plus the common base layer
packages the Lambdas import), the nearest `requirements.txt` above the tests directory (stopping below the
use-case directory, so `lambda/requirements.txt` or `container/requirements.txt`; where the directory has a `uv.lock` it is that lock's export, so the suite runs on the locked versions for the runner's Python 3.12; the coordinate transform lock forks by Python version, so its suites do not run on the 3.11 image's versions), and the directory's
`extraRequirements` in `ci/suite-settings.json` when it has any. Put a package only the tests import, or a
pipeline-specific Lambda layer (`-r backendPipelines/<use case>/<pipeline>/lambdaLayer/requirements.txt`,
repo-relative), there, with its reason. **Never put a CI-only file inside a pipeline folder**: CDK packages
`lambda/`, `container/` and the like as Lambda code and container build contexts, so any file there changes
the deployed asset (a new image tag or Lambda code key, rebuilt on upgrade with no code change); the
guard test fails on a `requirements-test.txt` or `ci-headless-display.txt` under `backendPipelines/`.
Directories with the same requirements share an environment; the directories are split into three groups, one job each.
`python backendPipelines/ci/pipeline_tests.py list` prints every directory with its group and files, and
`run --group N --work-dir <dir>` runs one group as CI does (CI adds `--low-disk`, which skips the pip
cache and removes each environment after its last suite, because the container environments together
pass a runner's free disk). A new tests directory therefore runs
without a workflow edit. One that cannot run on a CPU-only runner (it needs a GPU, a container runtime or a
model download) goes in `ci/excluded-test-dirs.json` with its reason; a test that needs an optional package
the default image does not install skips with `pytest.importorskip` rather than being excluded.
A suite that needs a built image (the 3D Basic Conversion golden round trip) skips without its environment
variables, so these jobs pass over it, and runs in a job of its own (`conversion-3dbasic-golden`).
A directory whose tests render (PyVista/VTK, pyrender, Open3D visualization) has a `headlessDisplay` entry
in `ci/suite-settings.json` stating why (`preview/3dThumbnail/container/tests` does). The runner runs it
under `xvfb-run -a` with the rendering environment of the thumbnail image (`HEADLESS_DISPLAY_ENV`:
`PYVISTA_OFF_SCREEN`, `MESA_GL_VERSION_OVERRIDE`, `VTK_DEFAULT_RENDER_WINDOW_OFFSCREEN`); without a display
VTK segfaults on the first render. `pipeline_tests.py system-packages --group N` prints the Ubuntu packages
that group needs (`DISPLAY_SYSTEM_PACKAGES`: Xvfb and Mesa's software OpenGL, only for a group holding a
rendering suite) and the job installs them before running it. Locally, install `xvfb-run` (or run the
group in an `ubuntu:24.04` container) before running that group.
`tests/test_ci_pipeline_suites.py` fails when a test module sits outside a `tests` directory, an exclusion
or a `suite-settings.json` entry names no test directory or gives no reason, a CI-only settings file sits
in a pipeline folder, the workflow's group matrix and `GROUP_COUNT` differ, a suite
whose pipeline code opens a render window does not declare a headless display, or `HEADLESS_DISPLAY_ENV`
drifts from the thumbnail Dockerfile.

**Container-level smoke scripts live in `ci/smoke/`, not in the pipeline folder.** They need Docker and
built images, so CI does not run them; they are run by hand when a converter or its base image changes.
`ci/smoke/pcPotreeViewer-formats.sh` fetches public E57/LAS/LAZ/PLY samples at pinned commits and runs
them through the Potree preview's PDAL and PotreeConverter images with the stages' own commands, one TSV
row per file (exit codes, input and output LAS format, point count, colour and intensity ranges, the
route PotreeConverter's input took, octree points, attributes and RGB range); run it on the old and new
PDAL image and diff the two (#1203). Its LAS/LAZ routing mirrors constructPipeline's header rule (point
formats 0-7 direct, 8-10 through PDAL, #1215; an Extra Bytes descriptor with an unterminated name or
description or a data type PotreeConverter has no reader for through PDAL, #783 and #1222), reading each header with the pipeline's own `lasHeader.py`;
`LAS_ROUTING=extension` reproduces the routing before both.

**Route on what the file is, not what it is named.** The Potree preview's `openPipeline` reads a LAS/LAZ
input's point data record format from a ranged GET of its header
(`preview/pcPotreeViewer/lambda/lasHeader.py`) and `constructPipeline` sends a format the pinned
PotreeConverter cannot read through the PDAL stage. For a format it reads, a second ranged GET walks the
VLR block (to the point data offset, capped at 64 KiB) and an Extra Bytes descriptor whose 32-byte name
or description has no NUL, which PotreeConverter reads past (#783), or whose data type byte is 0 or above 30, for which the chunker's attribute handler is an empty `std::function` (`std::bad_function_call`, #1222), is routed the same way (the state-machine field keeps its #783 name, `inputLasUnterminatedExtraBytes`). The read is
advisory: any failure leaves the field out and keeps the extension route, so an unreadable header or VLR
block never fails a launch and an execution started before the field behaves as before. A `.ply` input's header is read the same way (`preview/pcPotreeViewer/lambda/plyHeader.py`, one ranged GET of its first 64 KiB): `openPipeline` refuses a header that declares fewer than two vertices before the state machine starts, because PotreeConverter exits with code 123 on a point cloud with no extent (#2230); a header that cannot be read starts the run. Faces play no part: a mesh `.ply` with two or more vertices previews as the cloud of its vertices. Vertices that are all at one position pass the header check; the Potree stage's code-123 failure names no extent as the usual cause and points to the container logs, because PotreeConverter uses that code for other fatal input errors too.

**A suite that reads configuration from the process environment must restore it.**
`splatToolbox/lambda/tests/test_extension_gate.py` does `os.environ.setdefault` at import and then calls
its loader with no argument, so any other suite in the same process that sets
`ALLOWED_INPUT_FILEEXTENSIONS` without restoring it makes splat's tests fail on unrelated assertions.
Pass the value explicitly on every load, or restore what you changed.

**Mark a temporary test.** A test written to prove one specific change landed — a deleted container file, a
removed helper, a dead branch — carries `@pytest.mark.temporary` plus a line naming what it pins, so release
cleanup can find it with `pytest -m temporary --collect-only` (root `CLAUDE.md` Rule 13). It is required
because a temporary test and a durable guardrail are indistinguishable by reading them afterwards: both scan
source, both assert an absence, both explain themselves.

Do **not** mark a test whose subject stays writable. Several structural tests here are durable and must keep
holding:

-   the pinned-revision checks over each `Dockerfile` (a `--build-arg …_COMMIT=main` still builds green)
-   the `manifestHelper.py` byte-identity check across every vendored copy
    (`backendPipelines/tests/test_manifest_helper_byte_identity.py`), and the same check for
    `compliance_output.py` with its backend file-name and flag checks
    (`backendPipelines/tests/test_compliance_output_helper.py`)
-   the drift check between the 3D Basic Conversion's vendored guards and their canonical files in the 3D
    thumbnail container (`conversion/3dBasic/lambdaContainer/tests/test_3dbasic_vendored_guards.py`)
-   the `customLogging/logger.py` byte-identity check and the emitted-line token redaction checks
    (`backendPipelines/tests/test_pipeline_logger_identity.py`, `test_pipeline_logger_formatter.py`) — a
    handler can always be edited back to an f-string event log or a drifting logger copy
-   the `vectorsearch/embeddings.py` byte-identity check against its canonical
    `backend/backend/common/vectorsearch/embeddings.py`
    (`backendPipelines/system/genAiMetadata/lambda/tests/test_sysgenai_vendored_copies.py`)
-   the `containers/blender/scene_dependencies.py` byte-identity check against its canonical
    `preview/3dThumbnail/container/preview_pipeline/dependencies.py` (same test file)
-   the system GenAI metadata pipeline's whole-state log scan
    (`backendPipelines/system/genAiMetadata/lambda/tests/test_sysgenai_no_whole_state_logs.py`) — a
    handler can always be edited back to `logger.info(f"Event: {event}")`
-   the `_run_streaming` no-drift comparison across the four deployable NVIDIA containers
-   `test_container_file_inventory.py`'s `from .utils` scan — the package is `vams_utils`, so that import
    fails at container **runtime** on a GPU Batch job, invisible to the image build and to CDK synth

The shortcut "the forbidden literal appears nowhere in the source, so the test is spent" is **wrong** — a
forbid-forever guardrail also has zero occurrences, and that absence is the guard working.

## A Non-Root Container Normalizes Read Bits on the Source It COPYs

A pipeline container that drops to a non-root `USER` runs `RUN chmod -R a+rX <path>` on the line
immediately after every `COPY` of source it will read:

```dockerfile
COPY ./preview_pipeline /app/preview_pipeline
RUN chmod -R a+rX /app/preview_pipeline
...
USER appuser
```

`docker COPY` preserves the build host's umask and copies the files root-owned. A hardened build host —
umask `077` (the STIG default on RHEL and Amazon Linux) or `027` (locked-down CI) — therefore produces
root-owned `600`/`640` files the non-root user cannot read, and Python raises
`PermissionError: [Errno 13]` at import. It is NOT `ModuleNotFoundError`: the directory is recreated
`0755`, so the package is traversable and found, but its files are unreadable. This is invisible at build
time — the image builds green and fails only at container runtime, and only for images built on such a
host. The Batch job definition sets no user override, so the image's `USER` is what runs.

`a+rX` grants world-read on files and traverse on directories without adding an execute bit to plain
files. `COPY --chown=<user>` is NOT sufficient — it makes the file readable by that one owner while the
mode stays restrictive. Worked examples: `preview/3dThumbnail/container/Dockerfile` and
`conversion/coordinateTransform/container/Dockerfile`.

## A Non-Root Container Owns Every Folder It Writes, Including Its Subprocesses' Working Directory

The read bits above are half of the non-root rule. The other half: before `USER`, the Dockerfile
gives that user every folder the container writes at run time. That covers the entrypoint's own
output folders and the working directory of every subprocess it starts, because upstream tools write
relative to it, both into folders they create there and as plain files. Folders under `/tmp` and
`$HOME` are fine (Ubuntu's `/tmp` is `1777`; the image creates `$HOME` for the user). A folder the
base image copied root-owned is not. When that folder also holds upstream sources the user must not
change, do not `chown` it: give it the user's group and mode `1775` (`chgrp <group> <dir> && chmod
1775 <dir>`, the `/tmp` model), so the user can create entries in it while the sticky bit stops it
renaming or deleting the root-owned ones. A write the base image cannot hold fails only at run time:
the image builds green and the job starts before the `PermissionError: [Errno 13]`.

The Isaac Lab image is the example (#1312, #1669). `__main__.py` runs `./isaaclab.sh train` and `play`
with `cwd=/workspace/isaaclab`, which `nvcr.io/nvidia/isaac-lab:3.0.0` gives to its own user (uid 1000)
with mode `0755`. Hydra creates its run folder at `outputs/<date>/<time>` relative to that directory,
training writes its run under `logs/<library>/...`, and the AutoMate tasks download their asset JSON and
meshes into `./` while the environment is built. The Dockerfile runs its build steps as `USER root` (the
base image runs as `ubuntu`) and ends with `USER 10000:10000`. It creates `logs` and `outputs` for the
user and makes `/workspace/isaaclab` itself group `vams`, mode `1775`; `isaaclab.sh`, `scripts/` and
`source/` stay owned by the image's user. The user needs a passwd entry (`useradd`), because torch calls
`getpass.getuser()` and raises `KeyError` for a uid with none, and the Warp, CUDA and XDG caches point
under `/home/vams`. Python is `/opt/isaaclab-venv/bin/python` (not on the base `PATH`; the Dockerfile puts
it first), with a world-writable `site-packages` for custom environment installs and a group-writable,
sticky `bin`. Paths a tool derives from an input count too: `play` writes its video beside the
`--checkpoint` it is given (rl_games and skrl one folder above it), so the container downloads the
policy two folders below its owned log root (`EVALUATION_POLICY_PATH`) and creates that folder first.
`simulation/isaacLabTraining/container/tests/test_isaaclab_nonroot_write_paths.py` reads the working
directory from the pipeline's own `run_isaac_lab` call, parses the Dockerfile's `mkdir`, `chown`,
`chgrp` and `chmod` lines before the final `USER`, and fails when a write is not possible as the runtime
user, when the working directory is group-writable without the sticky bit, or when the Dockerfile's
`ISAAC_LAB_VERSION` differs from the Isaac Lab release the modelled write paths were read from. Copy
it for a new container that runs an upstream tool as a non-root user.

The Isaac Lab runs take a physics engine, `trainingConfig.physics` (`newton_mjwarp` by default,
`isaacsim_physx`), passed as the last argument `physics=<engine>`. The allowed list exists in four
places (the Lambda's `SUPPORTED_PHYSICS`, the container's `PHYSICS_ENGINES`, and the `PHYSICS` tag's
`enumValues` in the two templates) and `lambda/tests/test_isaaclab_physics.py` and
`test_vams_schema_bundles.py` assert they agree. The Lambda must copy `physics` into the
`trainingConfig` it emits, because it lists the keys it passes on and drops any other. A task that
rejects the engine fails with `Unknown preset(s)`, which `utils/training/task_physics.py` turns into a
message naming the options. A task that lists no physics presets (the Lambda's `TASKS_WITHOUT_PHYSICS_PRESETS`, read from `list_envs`; the container also reads the `Typed preset selector(s)` rejection and runs once more) gets no `physics=` argument and records `physics: task-default`, a value operators cannot set. The container's play process runs in its own session and a timeout kills the group. The image owns `/isaac-sim/kit/{cache,data,logs}` for the runtime user, because Kit's RTX renderer cannot start without them and the PhysX video comes out black. An rsl_rl checkpoint of Isaac Lab 2.x is named and refused before play (`old_rsl_rl_checkpoint_message`). `--headless` does not exist in Isaac Lab 3.0 (`--viz none` replaces it), and
the evaluation process runs under a wall-clock limit (`evaluation_time_limit`).
The time limit is per mode: 28800 s for training and 32400 s for evaluation, in each vamsSchema bundle's `taskTimeout`, in `TASK_TIMEOUT_SECONDS` in `lambda/openPipeline.py` (emitted as `taskTimeoutSeconds`, which the batch task reads as `TimeoutSecondsPath` and `executeBatchJob.py` passes as the Batch attempt duration), with the job definition at the larger value and the state machine at 10 hours. The playback watchdog cap is 27000 s, 1.5 hours under the evaluation limit. `infra/test/pipelines/isaacLabTimeoutChain.test.ts` asserts the chain.

What an upstream tool writes is a second thing to read from its source rather than from memory (#1315). Isaac Lab's three RL libraries lay a run out differently (`rsl_rl`: `model_<n>.pt` in the run folder; `rl_games`: `nn/last_*.pth`; `skrl`: `checkpoints/agent_<n>.pt`), and a pipeline that globbed one library's files finished green with an empty `checkpoints/` folder for the others. The layouts live in one table per side: `CHECKPOINT_PATTERNS` in `simulation/isaacLabTraining/container/utils/training/checkpoints.py` (what the container uploads) and `CHECKPOINT_RANKING` in `lambda/openPipeline.py` (which file an evaluation without a `checkpointPath` picks, per library). A lambda test asserts the two agree, and `container/tests/test_checkpoint_layouts.py` builds a log tree per library. An Isaac Lab release bump (the base image tag, `ISAAC_LAB_VERSION`) means re-reading the `isaaclab train` and `play` entry points and a short run of each library at that tag and editing those two tables, not the upload code. The EFS access point mounted at `/mnt/efs/checkpoints` is not written by training today (`train.py` takes no log-root argument and writes under `<cwd>/logs`); only the upload's search roots mention it.

## A Pipeline That Writes a Derived File Beside Its Input (TIF to COG Conversion)

`conversion/cogConvert/` is the worked example of a pipeline whose output is a second version of the same content, found again by name and by attribute:

-   **Name.** The output is `<input file name>.cog.tif` in the input's own folder of the same asset (`a.tif` becomes `a.tif.cog.tif`), so `a.tif` and `a.tiff` cannot collide and the source name is the output name minus the suffix. The pipeline's default template and workflow set no `defaultOutputFileBaseExecutionPathExtension`, so the file is not moved into a subfolder. `vamsSchema` excludes `*.cog.tif` in the upload trigger's `inputFileFilters` only (the pipeline's own filter stays open so a hand-started run on a user's own non-3857 `*.cog.tif` still works), and the container exits clean on a file that is already what it would write. Other workflows that opt in with `allowWorkflowTriggerChaining` DO fire on the output (a workflow never fires on its own output), so a chaining workflow that accepts `*.tif` excludes `*.cog.tif` itself.
-   **Link attributes.** The container writes `<name>.attribute.json` for the output and for the source under `outputS3AssetMetadataPath`, flat typed string keys `cog_link_cogOf`, `cog_link_cogOfVersionId`, `cog_link_cogCompression`, `cog_link_cogToolVersion`, `cog_link_sourceCrs`, `cog_link_outputCrs` on the output and `cog_link_cogFile` on the source. A failure to write them after the output is uploaded is reported through `results/execution.status.json` (`CogLinkAttributesNotWritten`), not raised, so the file is still ingested.
-   **Skip rule.** The container reads the TIFF header with `struct` only (`tiff_header.py`, the contract's one definition of "is a COG", shared in meaning with the SYSTEM metadata extractor and the web viewer through the fixtures under `container/tests/fixtures/raster/`). A file with no georeference, or a COG already in EPSG:3857, ends the run successfully with a note in the results folder (`cog-convert-skipped.json`); a COG in any other CRS is converted, because the map viewer draws only EPSG:3857.
-   **Output profile.** `convert.py` holds `OUTPUT_CRS` and `TILING_SCHEME` (`GoogleMapsCompatible`) in one block. The tiling scheme resamples the pixels into Web Mercator; keep any change to it in that block and in the skip rule.
-   **GDAL.** Conda packages come from `container/conda-explicit.txt` (every package by URL and SHA-256, no solver), Python from the hashed `requirements.txt` exported from `container/uv.lock` (`pyproject.toml` beside it); GDAL runs as an argument list on two absolute local paths, with an allow-listed environment (no credentials or task token), sidecar discovery and the PROJ network off. Disk is checked before the download (the object plus a GiB) and again once the output grid is estimated from a warped VRT (twice the uncompressed output, because a compressed input can become a far larger COG); GDAL's cache and threads come from the task's limits (`VAMS_TASK_MEMORY_MIB`, set by the job definition). A raster straddling longitude 180 is refused (`convert.check_antimeridian`), a source with nodata and no alpha goes through a mask-band VRT (`convert.prepare_source`) so GDAL does not rewrite valid pixels, and the entry point handles SIGTERM (kill GDAL, `SendTaskFailure`, exit 143). The job role reads asset buckets and writes only under `{prefix}pipelines/*/*/output/*` (the first two segments name the workflow's FIRST pipeline and job and the execution id is per run, so a per-run prefix is not possible for a Batch task role). A task failure keeps `error` a short name (`CogConvertRefused`, `CogConvertFailed`) and puts the text in `cause`: Step Functions rejects an `error` over 256 characters, which leaves the VAMS execution RUNNING (`utils/aws/sfn.py` bounds both and retries a rejected call with a minimal payload; `pipelineEnd` forwards the container's `Cause` to the external task). the runtime image is a slim Debian that receives only `/opt/cog`.

## Adding a New Processing Pipeline

**In a fork, or for an external solution.** Pipelines have no custom lane and are not add-ons. A system pipeline that only an add-on launches is built in that add-on's stack. A fork adds a pipeline without editing these core files by deploying it as its own stack and registering it through the API (`documentation/docusaurus-site/docs/pipelines/custom-pipelines.md`), or as an externally owned pipeline bridge (`app.pipelines.externalPipelineBridges`); the custom nested stack (`infra/lib/nestedStacks/custom/customResources.ts`) is not a pipeline seam. An upstream pipeline that calls a vendor's service is still a core pipeline behind its own `app.pipelines.*` switch. The `/add-pipeline` skill's fork mode and `documentation/docusaurus-site/docs/developer/customizing-vams.md` (Known Limits) say the same; the add-on definition is in `documentation/docusaurus-site/docs/developer/addons-overview.md`.

**A feature that runs a pipeline tracks the run itself.** A feature that runs a workflow tracks it by storing the `workflowExecutionId` on its own record and reading the run status from the existing execution tracking (execution rows, read-time reconcile, the status-change rule) when its own record is read; it does not register a callback with the workflow core. Core workflow code never names or calls a specific pipeline. Clean up a feature's leftover artefacts with S3 lifecycle rules (e.g. abort incomplete multipart uploads) rather than a terminal hook. A system run launched by VAMS itself passes its own `System-<Identifier>` trigger value (format: `backend/backend/common/workflows/systemPipelines.py` `is_system_trigger`; `backend/CLAUDE.md` "System Pipeline Runs"); never add a pipeline's name to a list in `common/workflows`, `handlers/workflows` or `infra/lib/lambdaBuilder/workflowFunctions.ts`, which `backend/tests/handlers/workflows/test_system_pipeline_hooks.py` scans.

1. Create directory under `backendPipelines/{useCase}/`.
2. Add Lambda handler in `lambda/` subdirectory. **Every pipeline `lambda/` directory MUST include:**

    - `__init__.py` (package marker)
    - `customLogging/__init__.py` (package marker)
    - `customLogging/logger.py` (copy from any existing pipeline, e.g., `backendPipelines/3dRecon/splatToolbox/lambda/customLogging/logger.py`)

    Without these files, Lambda will fail at import time with `No module named 'customLogging'`. The Lambda layer provides a fallback, but the local `customLogging/` package is required in each pipeline's code asset.

    **All `customLogging/logger.py` copies must stay byte-identical** — verify with
    `find backendPipelines -path '*/lambda/customLogging/logger.py' -exec md5sum {} \; | awk '{print $1}' | sort -u`,
    which must print exactly one hash. The logger is where task tokens are redacted from every log line,
    so a copy that drifts is a pipeline whose CloudWatch stream carries a bearer credential. Edit one
    copy, then propagate to the rest in the same change, and add the new pipeline's path to the
    `LOGGER_COPIES` tuple in `backendPipelines/tests/test_pipeline_logger_identity.py`, which pins the
    single digest, fails on an unlisted copy, and is the list `test_pipeline_logger_formatter.py` reads
    too. The system GenAI metadata pipeline's two container images carry the same file as well
    (`containers/media/customLogging/logger.py`, `containers/blender/containerLogger.py`), listed in
    the same tuple. Log an
    event as a structured field (`logger.info("Event", event=event)`), never as an f-string, and never
    log a task token on its own. `backendPipelines/system/genAiMetadata` goes further: no module there
    may log the whole `event`, `state`, `sfn_input` or token at all — log identifiers, keys and counts —
    and `lambda/tests/test_sysgenai_no_whole_state_logs.py` walks the AST to enforce it.

    A pipeline that reads the workflow manifest also vendors `manifestHelper.py`. **All copies must stay
    byte-identical** — `backendPipelines/tests/test_manifest_helper_byte_identity.py` holds every copy to
    the canonical `preview/3dThumbnail/lambda/manifestHelper.py`, and
    `find backendPipelines -name manifestHelper.py -exec md5sum {} \; | awk '{print $1}' | sort -u`
    must print exactly one hash. Edit the canonical copy, then `cp` it over the rest in the same change
    (`backendPipelines/tests/test_pipeline_cross_region_inputs.py` lists the copies and pins the digest too).
    A pipeline that embeds also vendors `vectorsearch/embeddings.py`; its canonical copy is
    `backend/backend/common/vectorsearch/embeddings.py` and the same edit-then-`cp` rule applies, pinned by
    `backendPipelines/system/genAiMetadata/lambda/tests/test_sysgenai_vendored_copies.py`.

    The manifest also names the owning account of a cross-account input bucket (`inputFiles[].bucketAccountId`,
    empty for the default bucket, an external bucket whose entry leaves it unset and a registration written before
    the field existed). `resolve_inputs` registers it (`register_bucket_owners`), and every request the helper's
    `s3_client_for_region()` clients send for that bucket carries `ExpectedBucketOwner` (and
    `ExpectedSourceBucketOwner` for a copy source) through a botocore `before-parameter-build.s3` hook, so a
    bucket name re-registered by another account answers `AccessDenied`. A bucket without an owner is called
    exactly as before and presigned URLs never carry it. **Coverage is narrow today**: only the five call sites
    that use `manifestHelper.s3_client_for_region()` (`common/compliance_output.py`, Video SOP/BOM input reads,
    3D thumbnail `computeTier.py`, Isaac Lab `openPipeline.py`, SYSTEM GenAI metadata `constructPipeline.py`) pass
    the owner. Most pipeline Lambdas keep their own `boto3.client('s3')` and send none, no container passes it,
    and the manifest carries no owner for the output bucket. Extending it is a follow-up (a `bucketOwners` map
    in each definition beside `bucketRegions`, plus each container's S3 helper). Edit the canonical copy and
    `cp` it to all 21 copies (see above); test:
    `backendPipelines/tests/test_manifest_helper_expected_bucket_owner.py`.

    An asset bucket may be in another Region than the deployment. The manifest names it on every input
    file (`inputFiles[].bucketRegion`, plus `bucketAccountId` for a cross-account bucket) and on the
    output bucket (`outputs.bucketRegion`); an empty value is the deployment Region. `resolve_inputs`
    exposes them as `inputBucketRegion` / `outputBucketRegion`, and `manifestHelper.s3_client_for_region()`
    builds the client that reads or writes there (adaptive retries, regional `us-east-1` endpoint, no
    `endpoint_url`). **A pipeline whose AWS Batch compute runs in the isolated subnets** (Potree viewer,
    3D thumbnail and media previews, SYSTEM GenAI metadata, coordinate transform, COG conversion, Video SOP/BOM) reaches Amazon S3 in the
    deployment
    Region through the S3 gateway endpoint and in each cross-Region asset bucket's Region through the
    cross-Region S3 interface endpoint the VPC builder creates in those subnets
    (`app.useGlobalVpc.addCrossRegionS3Endpoints`), so its `vamsExecute` handler calls
    `manifestHelper.enforce_inputs_in_region(resolved)` right after `enforce_single_input_file` (or, for
    the multi-file Video SOP/BOM pipeline, right after the manifest resolves and before its own count and
    HeadObject gates, so no head is sent to a Region the compute cannot reach), inside the `try` that
    reports `SendTaskFailure`. The gate admits the deployment Region and the Regions in
    `CROSS_REGION_S3_ENDPOINT_REGIONS`, which the pipeline's lambda builder sets on the `vamsExecute`
    function from `Config.crossRegionS3EndpointRegions(config)` -- the same helper the VPC builder
    iterates to create the endpoints, so the two cannot drift -- and rejects any other Region with a
    message naming both remedies (the flag with the bucket registered, or private subnets). The
    private-subnet pipelines and the Lambda-container pipelines do not call it, and the Lambda-container
    entry points (`lambdaContainer/lambda.py`) read the input and write the output with a client for the
    Region the manifest names. Moving a pipeline between placements means adding or removing that call
    and the env var. `infra/test/pipelines/isolatedPipelinesCrossRegionEndpointEnv.test.ts` holds the
    four functions' value to the VPC builder's endpoint list. The SYSTEM GenAI metadata pipeline's
    readers are Lambda functions that sit in the isolated subnets only with `useForAllLambdas`, so its
    `vamsExecute` calls the gate only when `PIPELINE_LAMBDAS_IN_VPC` (set by its lambda builder) is
    `true`; its Fargate renderer, always in the isolated subnets, is skipped for an input Region the VPC
    cannot reach (`constructPipeline.fargate_reads_region` for an over-limit file, which stays on NONE
    with a warning, and the Blender handler's `fargate_reads_region` for a dependency overflow, which
    renders in Lambda with what fits). `constructPipeline` and the Blender function carry
    `CROSS_REGION_S3_ENDPOINT_REGIONS` for that check.
    **Batch containers get the Regions through the job definition:** `vamsExecute` passes
    `inputBucketRegion` / `outputBucketRegion` to `openPipeline` (state-machine input), `constructPipeline`
    turns them into the definition's `bucketRegions` map (`bucket_regions(event)`: bucket name -> Region,
    deployment-Region buckets left out; the container `PipelineDefinition` dataclass has
    `bucketRegions: dict = None`), and the container's S3 helper (`register_bucket_regions`,
    `client_for_bucket`) signs each registered bucket's requests with a cached client for that Region --
    adaptive retries, regional `us-east-1` endpoint, no `endpoint_url` -- called from `core.run` before
    the first S3 call. Every bucket-addressed helper call routes through `client_for_bucket`; the
    auxiliary bucket is never registered and stays on the default client. **A client that presigns signs
    with Signature Version 4:** botocore presigns with Signature Version 2 in the Regions that still accept
    it unless the client's `Config` sets `signature_version="s3v4"`, and Amazon S3 refuses a Signature
    Version 2 URL for an object encrypted with an AWS KMS key. The SYSTEM GenAI metadata media and Blender
    images build every S3 client from a Signature Version 4, path-style, regional configuration
    (`media_extractors.s3_regions.S3_CLIENT_CONFIG`, the Blender handler's `s3_config`, as the backend's
    `common.s3.S3_ASSET_CLIENT_CONFIG`); `test_system_genai_media_presign_signing.py` pins the pipeline's
    presign sites. **A presigned URL is a credential in text:** any message that may quote one (ffmpeg's
    stderr, an imageio-ffmpeg or botocore error) goes through `media_extractors.common.scrub_urls` over its
    whole text before it is cut (`scrubbed_tail` for a stderr tail), and the scrub removes every URL and every
    run holding a signing parameter of either signature version in any case (`X-Amz-*`, `AWSAccessKeyId`,
    `Signature`, `Expires`); `test_system_genai_media_signed_url_scrub.py` covers it. Splat Toolbox hands the map to
    the upstream `main.py`'s process (`VAMS_BUCKET_REGIONS`), where the launcher replaces a bare
    `boto3.client('s3')` with `vams_utils.aws.s3.region_routing_client()`; Isaac Lab carries the map in
    its job config and `openPipeline` reads the asset bucket with `manifestHelper.s3_client_for_region`.
    The 3D thumbnail `openPipeline` does the same when it picks the compute tier: `computeTier.py` maps
    the event's input and output buckets to their Regions (`bucket_regions`) and sends the input's
    `HeadObject` and the input-configuration read through `s3_client_for`, which falls back to the
    default client for a bucket in the deployment Region.
    The GenAI CAD STEP agent's one image serves its AgentCore runtime (outside the VPC) and its Fargate
    runtime (private subnets): `cad_step_agent/run.py` reads the definition's map per run
    (`bucket_regions`, `bucket_client`, `regional_s3_client`) and sends the input read and every output
    write -- STEP file, report, metadata and attribute documents, results folder -- through the client
    for that bucket's Region; its `vamsExecute` is in the Region-consuming class.
    The five NVIDIA containers (Cosmos 3, Predict v2.5, Reason, Transfer, GR00T) run the AWS CLI rather
    than boto3: their `manifest_io.py` carries the registry (`register_bucket_regions`, `bucket_region`,
    `s3_region_args`), `__main__.py` registers the definition's map right after loading it, and every
    `aws s3` / `aws s3api` command that addresses an asset bucket spreads `*manifest_io.s3_region_args(uri)`
    into its argv; `model_manager.py` addresses the deployment-Region model-cache bucket and carries none.
    The helper is duplicated per container (each Dockerfile COPYs an explicit file list) and
    `genAi/nvidia/tests/test_container_s3_region_routing.py` compares the five copies structurally and
    scans every argv literal, so edit one and propagate. FoundationFlow's container carries the same
    registry in its own `manifest_io.py`, held to it by `foundationflow/container/tests/test_s3_region_routing.py`. A new Batch pipeline copies one of these chains;
    its lambda and container tests assert the map end to end (`test_*_bucket_regions.py`,
    `test_*_s3_region_client.py`).
    **A pipeline that hands `s3://` locations to a third-party container image** (ModelOps, RapidPipeline
    ECS and EKS) cannot route that image's S3 calls, and the image's cross-Region behaviour is
    unverified, so the pipeline is same-Region only: its `vamsExecute` calls
    `manifestHelper.enforce_same_region_io(resolved)` right after `enforce_single_input_file`, inside the
    `try` that reports `SendTaskFailure`, rejecting an input OR output bucket outside the deployment
    Region. Every S3 call VAMS itself makes in those pipelines (manifest, input configuration, the
    `rp_config` object) addresses the default run bucket or the auxiliary bucket, both in the deployment
    Region. `backendPipelines/tests/test_pipeline_cross_region_inputs.py` holds the repo-wide rule: every
    `vamsExecute*.py` is in exactly one of the three classes -- isolated-subnet gate, Region-consuming
    (forwards both resolved Regions), or same-Region-only -- so a new pipeline must be placed in one.
    `fetch_manifest` RAISES when a referenced manifest cannot be read (it returns `None` only when the
    payload references no manifest at all): the manifest is the sole carrier of asset identity and the
    output paths, so swallowing that error starts a job that fails only after its compute — a GPU
    instance for the NVIDIA pipelines — is provisioned. Keep the token capture ahead of
    `resolve_pipeline_inputs` in every `vamsExecute` handler so the raise reaches `SendTaskFailure`.

    **Carry the input version** from `resolved['inputVersionId']` through `openPipeline` and
    `constructPipeline` to every read of the input file in the container, and grant the container role
    `s3:GetObjectVersion` on the asset buckets. See [Input Version Threading](#input-version-threading);
    `backendPipelines/tests/test_pipeline_input_versions.py` fails on a new pipeline that drops it.

3. Add container if needed in `container/` subdirectory. **A container that drops to a non-root `USER`
   runs `RUN chmod -R a+rX <path>` on the line immediately after every `COPY` of source it reads** —
   `COPY` preserves the build host's umask, and a hardened host's root-owned `600`/`640` files raise
   `PermissionError` at import under the non-root user, invisible to the build. See
   [A Non-Root Container Normalizes Read Bits on the Source It COPYs](#a-non-root-container-normalizes-read-bits-on-the-source-it-copys).
   Before `USER` it also gives that user every folder it writes at run time, including the working
   directory of each subprocess it starts (a working directory that holds root-owned upstream
   sources becomes the user's group with mode `1775`, not `chown`ed). See
   [A Non-Root Container Owns Every Folder It Writes](#a-non-root-container-owns-every-folder-it-writes-including-its-subprocesses-working-directory).
4. **Register the pipeline's sub-process and log sources** from `openPipeline.py` (or from
   `executeBatchJob.py` when that lambda submits the job itself): the state-machine log entry with
   `sourceType`/`label`, the `subExecution` with `label`, and one container entry per Batch state (only the state the run is routed to when several states share one job definition) naming the
   group that job definition writes to — the pipeline's vended `/aws/vendedlogs/Pipelines/<Name><hash>` group
   for a Fargate job, `/aws/batch/job` for a GPU job with no log configuration — (`logStreamPrefix`
   `"<jobDefinitionName>/default/"`, `stageName` = the ASL state name, declared as a
   module-level `*_STATE_NAME` literal). The builder supplies `ORCHESTRATION_BUS_NAME` +
   `orchestrationBus.grantPutEventsTo(fun)`, `STATE_MACHINE_LOG_GROUP_NAME` / `_ARN`,
   `...vendedBatchJobLogGroupEnvironment(logGroup)` (Fargate) or `...batchJobLogGroupEnvironment()` (GPU)
   and the job-definition-name env the producer reads
   (`BATCH_JOB_DEFINITION_NAME`). Add the construct to
   `infra/test/pipelines/batchLogRegistrationEnv{Fargate,Gpu}.test.ts` (or
   `containerLogRegistrationEnvEcs.test.ts` for an ECS task) and assert the emitted entries in
   `lambda/tests/test_manifest_refactor.py`. Without it, abort leaves the compute running and the execution
   shows no stages or container logs. See
   [Registering Sub-Processes and Logs](#registering-sub-processes-and-logs-abort-stage-status-log-sources).
5. **Author the `vamsSchema/` bundle** (`pipeline.json`, plus `workflow.json` and `templates/` as
   needed) and register it with the `VamsSchemaRegistration` construct from the pipeline's nested
   stack. Without this the AWS resources deploy but nothing appears in VAMS. Each
   `templates/{templateId}.json` carries the `configBody` the container receives and the `tagSchema`
   declaring the per-run options an operator sets on the execute form — that is where a prompt, a seed,
   or a target format belongs, rather than hardcoded in the body. See
   [vamsSchema Registration](#vamsschema-registration-how-a-built-in-becomes-usable).
6. Create CDK nested stack in `infra/lib/nestedStacks/pipelines/`.
7. Add pipeline config to `config.ts` under `pipelines` section.
8. Register in pipeline builder nested stack.
9. Add feature switch if pipeline is optional.
10. **Add pipeline flag to VPC builder** (`infra/lib/nestedStacks/vpc/vpcBuilder-nestedStack.ts`). A pipeline using AWS Batch, ECS, or Fargate goes into some of the VPC builder's three condition blocks — **which ones depends on the subnets its compute runs in.** Decide that first from what `pipelineBuilder-nestedStack.ts` passes as its `pipelineSubnets`: `pipelineNetwork.isolatedSubnets.pipeline` or `pipelineNetwork.privateSubnets.pipeline`. Search for `useSplatToolbox` (private) and `usePreview3dThumbnail` (isolated) to see both treatments.

    - **Subnet creation condition** (~line 343) — the `if` block that pushes `subnetPublicConfig` and `subnetPrivateConfig` into `subnetConfigurations`. **Private-subnet pipelines only.** Omit it for one and its Batch compute environment fails with "Resource subnets are required"; add an isolated-subnet pipeline and CDK creates public subnets plus **one NAT gateway per Availability Zone** (~$66/month at two AZs, plus data processing) that the pipeline never routes through, because `subnetPrivateConfig` is `PRIVATE_WITH_EGRESS` and the `ec2.Vpc` sets no `natGateways`.
    - **Pipeline-only endpoint condition** (~line 651) — the `if` block that creates Batch, ECR API, and ECR Docker interface VPC endpoints in the isolated subnets. **Required for every pipeline, either placement.** Without it Batch jobs cannot pull container images.
    - **ECS endpoint condition** (~line 736) — the `needsEcsPrivate` variable. **Private-subnet pipelines only.** This is the ECS _control-plane_ endpoint that the ECS agent on an EC2-launch-type container instance needs; **Fargate tasks do not use it** (they need ECR, Amazon S3 and CloudWatch Logs, supplied by the block above). Each endpoint adds one ENI per AZ, ~$15/month.

    Isolated-subnet flags (block 2 only): `useConversion3dBasic.batchTier`, `useConversionCoordinateTransform`, `useCogConversion`, `useGenAiVideoSopBom`, `useMediaPreviews`, `usePreview3dThumbnail`, `usePreviewPcPotreeViewer`, `useSystemGenAiMetadata.useFargateRenderer`, `useZipDownloads`. Private-subnet flags (all three blocks): `useGenAiCadStepAgent.runtime`, `useImageTo3d`, `useModelOps`, `useNvidiaCosmos`, `useNvidiaCosmos3`, `useNvidiaFoundationFlow`, `useNvidiaGr00t`, `useRapidPipeline.useEcs`, `useRapidPipeline.useEks`, `useSplatToolbox`. The GenAI CAD STEP agent is keyed on `useGenAiCadStepAgent.runtime` because only its `fargate` runtime runs a Batch job; its `agentcore` runtime appears in no block. `useIsaacLabTraining` sits in blocks 1 and 2 and takes the ECS endpoint through `needsEcsIsolated`, so it is in neither list. The 3D Basic Conversion native CAD converter on its default GPU instances (`nvidiaCadConverter.enabled` without `cpuOnlyWithLicense`, EC2 launch type in the isolated subnets) takes the ECS endpoint through `needsEcsForCadGpu` and adds the ECS Agent and ECS Telemetry endpoints, so it is in neither list; `infra/test/vpc/nvidiaCadGpuEcsEndpoints.test.ts` covers both modes. Lambda-only pipelines (3D basic conversion, the SYSTEM GenAI metadata pipeline without its Fargate renderer) appear in no block; a container branch behind a sub-flag keys the block condition and the `vpcRequiringFeatures` entry on the sub-flag, never on the pipeline's `enabled`. A container that calls a service with no interface endpoint yet also gets a service-endpoint gate beside the Bedrock Runtime `if` (block 4): the Bedrock Runtime endpoint is created when `bedrockFromAllLambdas` (`useForAllLambdas` with the SYSTEM GenAI metadata pipeline or vector search), `bedrockFromSearch` (vector search with the search Lambdas in the VPC) or `bedrockRuntimeFromContainer` (`useGenAiVideoSopBom.enabled`) holds, and the Transcribe endpoint when `bedrockRuntimeFromContainer` holds. The authoritative lists live in `infra/lib/nestedStacks/pipelines/CLAUDE.md` and are asserted against the source by `infra/test/platform/steeringVectorSearchRelease.test.ts`. Regression coverage: `infra/test/pipelines/coordinateTransformVpcPlacement.test.ts` asserts both directions — no NAT for an isolated-subnet pipeline, NAT present for a private-subnet one — and `infra/test/pipelines/videoSopBomVpcPlacement.test.ts` asserts that block 4's container gate creates `.transcribe` and `.bedrock-runtime` without `useForAllLambdas`. `infra/test/security/vpcEndpointsAndAuthGrants.test.ts` asserts each flag's block membership from its `privateSubnetBatchFlags` / `isolatedSubnetBatchFlags` lists — add a new pipeline's flag to the matching list. The batchTier flag is keyed on the pipeline being enabled and batchTier.enabled together.

11. **Pass through all output paths at EVERY hop**, not just in `vamsExecute` — never hardcode empty strings for `outputS3AssetFilesPath`, `outputS3AssetPreviewPath`, `outputS3AssetMetadataPath`, or `outputS3AssetResultsPath`. A path crosses three lambdas before the container sees it — `vamsExecute` → `openPipeline` → `constructPipeline` — and **each one enumerates the paths explicitly**, so a path added at one hop is dropped silently at the next unless it is named there too. The results prefix was lost exactly that way twice over: first `manifestHelper.resolve_inputs` documented it in the manifest contract and dropped it, then with that fixed and both ends wired, `openPipeline` in the middle still did not forward it, so the container received an empty results target and wrote its report into asset metadata instead. Nothing failed either time. Assert the whole chain, not one hop: `backendPipelines/genAi/imageTo3d/lambda/tests/test_imageto3d_pipeline.py` covers all three. See [Pipeline S3 Output Paths](#pipeline-s3-output-paths) for conventions.
12. **Use the correct output path** in the `constructPipeline` lambda for the container's output target: `outputS3AssetFilesPath` for file-level outputs (including `.previewFile.X` thumbnails), `outputS3AssetPreviewPath` for asset-level previews only, `outputS3AssetMetadataPath` for metadata. Only use `inputOutputS3AssetAuxiliaryFilesPath` for temporary files or special non-versioned viewer data (e.g., Potree octree files).
13. **Preserve relative paths** in container output. When writing asset-adjacent files (e.g., `.previewFile.X`), the container must maintain the input file's relative subdirectory within the asset so process-output can locate outputs correctly. See [Pipeline S3 Output Paths](#pipeline-s3-output-paths) for the derivation pattern.
14. **Update `documentation/docusaurus-site/docs/deployment/configuration-reference.md`** with all new pipeline configuration options (`enabled`, `autoRegisterWithVAMS`, `autoRegisterAutoTriggerOnFileUpload`, and any pipeline-specific settings). Follow the existing format: `-   \`app.pipelines.{pipelineName}.{option}\` | default: {value} | #{description}`.
15. **Update licenses/attributions** when a pipeline adds, removes, or changes a third-party model, container base image, or dependency with its own license. Update **both** `NOTICE.md` (the per-pipeline dependency table + attribution note at the repo root) **and** `documentation/docusaurus-site/docs/additional/notices.md` (the per-pipeline license paragraph + the closing attribution/reference list). Record the exact license (e.g. NVIDIA Open Model License, OpenMDW-1.1, Apache-2.0) and any required attribution string. A model under a new license (as Cosmos 3 uses OpenMDW-1.1 rather than the NVIDIA Open Model License) must be reflected in both files, and the pipeline doc page's Prerequisites + Attribution sections.
16. **A pipeline with SELECTABLE models or stages carries an options page, kept current.** Where a
    pipeline offers a choice -- which model generates, which stages run, which produce colour -- a
    reference page maps the stages, every option each takes, the combinations that interact, the licence
    of each component, and what has been measured. `documentation/docusaurus-site/docs/pipelines/image-to-3d-options.md`
    is the worked example. Update it in the same change as a new or removed model, a new template tag or
    changed default, a new stage or a change to the stage order, a new dependency with its own licence,
    or a recorded benchmark round. A stale matrix is worse than none: it is read as the list of what is
    possible.

17. **Update the pipeline count** wherever the docs state one. `documentation/docusaurus-site/docs/overview/features.md` opens the "Built-In Pipelines" section with a spelled-out count ("VAMS includes _N_ built-in processing pipelines…") followed by a table — bump the number to match the new table row count when adding or removing a pipeline. Grep the docs for the current number word to catch any other count references.
18. **Update the root `CLAUDE.md`** — its Project Overview pipeline list and its directory tree both enumerate the pipeline set, and the tree's box-drawing glyphs assert which directory is a parent's last child, so a new sibling left out reads as an assertion that it does not exist. Required by root `CLAUDE.md` Rule 11 ("New pipeline"). Also add a row to `documentation/docusaurus-site/docs/pipelines/` and its `pipelines/overview.md` table per `documentation/CLAUDE.md`.
19. **A pipeline built by AWS CodeBuild pushes and consumes ONE content-addressed tag.** The construct
    supplies `IMAGE_TAG` to the project's `environmentVariables` from `sourceAsset.assetHash`, and the
    pull site names that same value — a shared compute construct takes it as one prop together with the
    repository (`ecrImage` on `batch-fargate-pipeline.ts`, `codeBuildImage` on `batch-gpu-pipeline.ts`)
    so the tag cannot be omitted while the repository is supplied. A construct that builds one source
    tree for more than one architecture (the CAD STEP agent: arm64 for the AgentCore Runtime, amd64 for
    Fargate) passes the build platform as `contentImageTag`'s second argument, so the tag carries the
    architecture (`<hash>-arm64`, `<hash>-amd64`) and a runtime switch cannot replace the digest behind
    a tag the previous consumer still names. The buildspec must NOT default
    `IMAGE_TAG`; it fails the build when the project supplied none, because a default pushes a tag the
    Batch job definition does not name and the deploy still reports success. `:latest` is pushed
    alongside solely as the `--cache-from` alias, since a content-addressed tag never pre-exists and a
    cold cache adds hours to a GPU image build. Copying an existing buildspec is how this regresses;
    `infra/test/pipelines/codeBuildImageTagCoordination.test.ts` and the immutable-tag block of
    `infra/test/pipelines/containerBuildSources.test.ts` assert both halves.

    A consumer that validates the image when it is CREATED needs the build to be synchronous from
    CloudFormation's point of view. A Batch job definition accepts a tag that does not exist yet (the
    job fails at start), which is why the Batch pipelines start the build from a fire-and-forget custom
    resource; an Amazon Bedrock AgentCore Runtime rejects `CreateAgentRuntime` for a missing tag, so a
    fresh deploy that creates it in parallel with the build always fails. The CAD STEP agent's
    `cadStepAgentCodeBuild-construct.ts` is the pattern: a `cr.Provider` whose `onEventHandler` is the
    shared build trigger (`code: codeBuildTriggerCode()`, which starts the build and returns
    `Data.BuildId`) and whose `isCompleteHandler` polls `codebuild:BatchGetBuilds` on the project until
    that build is terminal, raising on a failed, stopped or timed-out build. The waiter is
    `genAi/cadStepAgent/lambda/imageBuildCustomResource.py`, so the status mapping is unit-tested; it
    reads `Data.BuildId`, never the physical id, which the shared trigger leaves at an earlier
    deployment's value on an Update. Add `node.addDependency(<build custom resource>)` on every
    resource that names the tag (`cadStepAgentRuntimes.test.ts` asserts the `DependsOn`).

20. **A container that clones an upstream repository at build time clones a FIXED revision.** Declare
    the revision as an `ARG <NAME>_COMMIT=<40-hex>`, `git checkout --detach` it, and verify it landed
    with `test "$(git rev-parse HEAD)" = "${<NAME>_COMMIT}"` **in the same `RUN`** — a checkout in a
    later instruction is a different layer and pins nothing. Write the resolved id to a file in the
    image and echo it from the entrypoint, so a run's log names the code it ran. Without the
    verification the pin is decorative: `--build-arg <NAME>_COMMIT=main` checks out a moving ref and
    the build still succeeds. The same applies to a `COPY --from=<image>:<tag>` and to any installer
    URL that omits a version. Coverage: the `UPSTREAM_CLONE_DOCKERFILES` block of
    `infra/test/pipelines/containerBuildSources.test.ts`, which lists the Dockerfiles explicitly
    because a `**/Dockerfile` glob passes locally and fails in CI on the gitignored splat Dockerfile.

21. **A directory containing `.synced-commit` is overwritten from upstream on every `cdk synth` — and
    on every `cdk list`.** `SplatToolboxConstruct.syncContainerSources` clones the pinned commit and
    copies **every** upstream file over `backendPipelines/3dRecon/splatToolbox/container/`. Editing one
    of those files does not stick: the change survives until the next CDK invocation and is then gone,
    with `git status` clean afterwards because the restored copy matches `HEAD`.

    **`.gitignore` does not tell you which files are upstream's.** It lists only `Dockerfile`,
    `/src/*`, `LOCAL_DEBUG_README.md` and `.synced-commit`, so a tracked file like
    `build_models_tar.py` looks VAMS-owned and is not. What actually distinguishes them is whether the
    file exists upstream, and the observable proxy is the mtime: after a sync, upstream's files carry
    the marker's timestamp while VAMS additions (`__main__.py`, `vams_utils/`, `vams_bake_models.py`)
    keep their own.

    To change behaviour in an upstream-owned file, follow the pattern the sync already uses for the
    Dockerfile: a **programmatic injection** applied after the copy, anchored on a pattern, that
    throws when the anchor is missing rather than silently no-op'ing. Reserve that for something the
    deployed pipeline executes — a workstation-only helper is not worth a brittle anchor, and the
    honest alternative is to scope the rule that flags it (see
    `backend/tests/common/workflows/test_pipeline_boto_clients_configured.py`, whose exemption is a
    DENY list precisely so a future upstream file turns the rule red instead of vanishing from it).

22. **Python dependencies are uv projects, audited in CI.** Every directory the build pip-installs from (a pipeline container, a pipeline Lambda layer, a Lambda whose code ships its own requirements) has a `pyproject.toml` (`requires-python` at the image or runtime Python, `[tool.uv]` with `package = false`, the repository's `required-version`, `exclude-newer = "7 days"` (the per-image Image to 3D locks under `genAi/imageTo3d/container/locks/` use an absolute date instead, the baseline build date, because their constraints pin every package and a relative window rejects baseline versions younger than it; moving the date earlier or to "7 days" fails `uv lock --check`, and `locks/tools/relock.md` has the step to move it), `environments = ["sys_platform == 'linux'"]`), a `uv.lock`, and the committed `requirements.txt` export the Dockerfile or layer bundling installs with pip (see `backend/CLAUDE.md` "Updating Python Dependencies (uv-Managed)"). The `python-dependency-audit` CI job finds the new lock by itself and must stay green. A GPU image's project may narrow `environments` to the image's machine, as Cosmos Transfer's and Isaac Lab training's do with `platform_machine == 'x86_64'`, so its export carries only the wheels the image installs; the Isaac Lab training image's export is `requirements.lock`, the name its Dockerfile installs. `infra/test/ci/pythonDependencyLocks.test.ts` fails a pyproject or requirements file with no `uv.lock` beside it unless `.github/python-lock-exemptions.json` lists it with a `reason` and `plannedIn`. GPU images whose requirement sets are not yet locked (the shared Image to 3D `requirements.txt`, which one of its seven images (SAM 3D) still installs, and Splat Toolbox) are listed there with the change that will lock them; the Image to 3D Stable3DGen, TripoSR, Step1X-3D, Hunyuan3D-2, TRELLIS.2 and Blender agent images are locked per image (see "Pinning a Container's Dependencies"); Cosmos Transfer's NCCL wheel, the Isaac Lab training image's lock and the GR00T image's two locks are locked. The GR00T project (`genAi/nvidia/gr00t/containerN1.7`, GR00T N1.7, Python 3.12) is a uv project of the same shape: `pyproject.toml` copies Isaac-GR00T `main`'s `dependencies` at the Dockerfile's `STABLE_COMMIT` (N1.7 has no `base` extra), `upstream-requirements.json` records them with the x86_64 flash-attn wheel of its `[tool.uv.sources]`, and its `check_upstream_requirements.py` (tomllib, the image's system Python 3.12) compares both after the clone; `override-dependencies` move torch/torchvision to the 2.9 patch release, diffusers, msgpack and GitPython to fixed releases, and leave out TensorRT, DeepSpeed and `datasets` with the never-matching marker, each with its reason. Its Dockerfile installs `requirements-build.lock` with uv, then `requirements.lock` with the virtual environment's pip and `--extra-index-url` for the PyTorch CUDA 12.8 index, because that index also serves CUDA builds of other packages (`torchcodec 0.8.0+cu128`) which `==0.8.0` matches and only pip keeps to the files whose hash the lock holds; `pip check` runs before Isaac-GR00T itself is installed `--no-deps`. The build then imports `launch_finetune` and `open_loop_eval` and runs `n1_7_profile.check_against_clone`, so a lock that leaves out a needed package, or an embodiment tag or modality configuration file VAMS names that upstream moved, fails the build. Its `ownRequirements` suite setting keeps the GPU lock off the CPU runner. The audit pins the prebuilt flash-attn wheel URL as `name==version` for pip-audit (A requirement in an export that points at a URL (`name @ <URL>`) is accepted only as a wheel whose file name is the package's and whose URL starts with an allowed prefix in `pin_direct_urls` (today the flash-attn release assets used by the GR00T image); the audit then checks it as `name==<version>` with the version read from the file name, and any other direct URL (a git source, an archive, another host) fails the run. Only `ALLOWED_DIRECT_URL_PREFIXES` in `.github/scripts/python_dependency_audit.py` decides which URL is accepted, and after the prefix the URL must be one `v<tag>/<file>.whl` with no dot segment, percent-encoding, query or fragment.) A jest test (`pipelineImageLocks.test.ts`) holds the Dockerfile's `STABLE_COMMIT`, the record's commit and the commit line of `pyproject.toml` equal, and the record equal to the first lines of `pyproject.toml`. To move `STABLE_COMMIT`: copy the new commit's list into `upstream-requirements.json` and the first lines of `pyproject.toml`, update the commit (and the wheel, if upstream moved it) in both, run `uv lock`, and re-export both locks.

**ROS 2 batch job (`system/assetDataCatalog/lambda/ros2Job.py`).** `CATALOG_RUN_MODE=ros2` (`catalogEntrypoint.sh`) runs one job of one kind (`camera`, `pointCloud`, `conversion`, `rangeRead`) on one source file version; the module doc holds the request and result contract. It imports no tabular library, validates the request (the output prefix must end `.vams-catalog/ros2/<run>/`, the source must lie in the same asset folder, the version is required), reads the deployment caps from `CATALOG_ROS2_*` (`CAP_ENVIRONMENT`, held equal to `ROS2_JOB_ENVIRONMENT` in `infra/config/addon/assetDataCatalogRos2Config.ts` by a test), and gives a handler (`register(kind)`, listed in `HANDLER_MODULES`) a context with a ranged versioned reader, a bounded whole download, and a confined, byte-capped writer. Logs name the kind, the run and a reason code only. Tests: `tests/test_sysdata_catalog_ros2_job.py`, `_job_files.py`.

**`conversion` kind (`lambda/ros2Conversion.py`, `ros2BagIO.py`).** `params.operation` is `convert`, `split` or `merge`; the output is always MCAP, written with the `mcap` writer (`McapSink`: one schema and channel per distinct topic fact, a byte budget shared by every open file, no clock, so a rerun writes the same bytes). `ros2BagIO.iter_bag` reads an MCAP or `.db3` bag with the catalog's bounded readers and yields each message with its topic's type, schema bytes and message encoding; messages are copied as bytes and never parsed. `split` takes `topics`, `startNs`, `endNs` and `segmentSeconds` (at most 64 segment files); `merge` takes `mergeWith` (1 to 15 more bags of the same asset, each with a version) and refuses a topic the bags describe differently (`schemaConflict`, topic names in `detail`). A bag the readers cannot read ends the run with the catalog's reason code (`truncatedContainer`, `unreadableFile`, `unsupportedVariant`, `extractLimitExceeded`), never `handlerError`: `ros2BagIO.BagUnreadable` is a `ros2Job.JobRefused`, and a failure to read back our own output is `verificationFailed`; `tests/test_sysdata_catalog_ros2_conversion_reasons.py` pins the codes. A merge's conflicting topics are found in the first (scan) pass, before a sink is opened. Disk: the source download is at most 100 GiB (`SOURCE_DOWNLOAD_LIMIT`) and the output budget 80 GiB (`OUTPUT_DISK_LIMIT`), inside the 200 GiB task, and `maxBytesPerRun` stops at 100 GiB in the configuration. Every output is read back and compared with the selection by count and an order-independent hash (`MessageDigest`) before it is uploaded (`verificationFailed` uploads nothing). `.db3` output is not offered: writing SQLite needs the native engine. Tests: `tests/test_sysdata_catalog_ros2_conversion.py` (checked with the independent `mcap` reader) and `_conversion_hostile.py` (mutation sweep, chunk compression bomb, lying lengths).

**`pointCloud` kind (`lambda/ros2PointCloud.py`).** Reads an MCAP or `.db3` bag downloaded to the work directory with the catalog's bounded readers (`catalogExtract._McapFile`, `catalogRosDb3`), parses each `sensor_msgs/msg/PointCloud2` with its own bounded CDR reader (`parse_message`), checks the layout before any point is read (`check_layout`: `point_step` 1 to 4,096, field offsets inside the point, `row_step` and data length against `height` and `width`, `width * height` against `maxPointsPerCloud`), decodes the wanted fields with one `struct` format (`build_layout`; `x`, `y`, `z` float32 or float64, `intensity`, packed `rgb` or `rgba`, or `r`, `g`, `b` bytes), drops NaN and infinite points and counts them, and writes uncompressed LAS 1.2 (`write_las`: point format 0, or 2 with colour, deterministic bytes, no date) under `.vams-catalog/ros2/<run>/t<index>-<topic slug>/<ordinal>-<time ns>.las` plus `index.json`. A message above the point cap is skipped and counted, not decoded. A message is read whole (64 MiB reader bound). Memory is `maxPointsPerCloud` x 38 bytes (the open clouds of all topics together are held to one cloud's cap on every message; the config range stops at 100,000,000, 3.8 GB on the 16 GiB task). A non-finite or float32-overflowing intensity is adjusted and counted, a cloud with a non-finite span is skipped (`coordinateRangeInvalid`), `write_las` checks the deadline per block, and an early end writes a partial `index.json` (`complete: false`). No library is added: a pure-Python decoder never hands an untrusted byte to native code. Tests: `tests/test_sysdata_catalog_ros2_pointcloud.py`, `_pointcloud_memory.py` (child process under an address-space cap), `_ros2_job_files.py`.
