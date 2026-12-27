---
sidebar_label: Workflows
title: Workflow Commands
---

# Workflow Commands

Manage workflows, their file-upload and upload-session triggers, and workflow execution. A workflow references one or
more pipelines and, when executed, runs them in order through an AWS Step Functions state machine.
Workflows are database-scoped (a workflow lives in a database, and `GLOBAL` workflows are shared).

For pipeline definitions and templates, see [Pipelines](pipelines.md). For execution operations
(details, logs, abort, re-run, delete) across all assets, see [Executions](executions.md).

:::info[System workflows]
A workflow that the deployment registered from a `vamsSchema` bundle marked `isSystem` is a system workflow: `workflow get` and `workflow list` show `System: True` for it, and `--json-output` carries `"isSystem": true`. The API holds a system workflow read-only, and each command reports the API's `400` message when it refuses one:

-   `workflow update` accepts only `--enable` / `--disable`. Any other option is refused, naming the field, even when the value equals the stored one.
-   `workflow delete` and `workflow unarchive` are refused.
-   `workflow trigger set --disable` (and `--enable`) switches a stored trigger off or on. A trigger key the workflow does not have, or filters or default templates that differ from the stored trigger, are refused. `workflow trigger delete` is refused.

Disabling is a pause: when the deployment next registers the bundle it re-enables the workflow and writes each trigger's shipped `enabled` value back. See [System pipelines](../../concepts/pipelines-and-workflows.md#system-pipelines).
:::

---

## workflow list

List workflows in a database, or all workflows you can access.

```bash
vamscli workflow list
vamscli workflow list -d my-database
vamscli workflow list -d my-database --include-archived --auto-paginate
vamscli workflow list --has-triggers true
vamscli workflow list --json-output
```

Each workflow reports its trigger count. When some of its triggers are switched off the enabled count is
shown alongside — `Triggers: 2 (1 enabled)` is a workflow that only partly fires, which reads very
differently from `Triggers: 2`. A workflow with no triggers shows `Triggers: 0` and runs only when
started manually.

| Option               | Description                                                                       |
| -------------------- | --------------------------------------------------------------------------------- |
| `-d, --database-id`  | Database ID to list from (omit to list all accessible workflows)                  |
| `--include-archived` | Include archived workflows                                                        |
| `--has-triggers`     | `true` lists only workflows with an enabled trigger; `false` only those with none |
| `--page-size`        | Items per page                                                                    |
| `--auto-paginate`    | Fetch all pages automatically (up to `--max-items`, default 10000)                |
| `--starting-token`   | Continuation token for manual pagination                                          |
| `--json-output`      | Emit the raw JSON response                                                        |

---

## workflow get

Get a workflow and its triggers.

```bash
vamscli workflow get -d my-db -w my-workflow
```

---

## workflow create

Create a workflow referencing one or more pipelines. Each `--pipeline` ref is
`databaseId:pipelineId[:defaultTemplateId[:jobName]]` and may be repeated; alternatively supply the
full `specifiedPipelines` list as JSON.

```bash
# Reference two pipelines, one with a default template
vamscli workflow create -d my-db -n "Convert + Label" \
    --pipeline global:conversion-3d-basic:convert-to-glb \
    --pipeline my-db:my-labeler

# Supply the pipeline list and system config from files
vamscli workflow create -d my-db -n "My Workflow" \
    --specified-pipelines-file pipelines.json \
    --system-config-file system.json
```

| Option                         | Description                                                                                                                                                                                                                                                                                                                                                                                                       |
| ------------------------------ | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `-d, --database-id`            | Database to create the workflow in (`GLOBAL` allowed)                                                                                                                                                                                                                                                                                                                                                             |
| `-n, --name`                   | Human-readable workflow name                                                                                                                                                                                                                                                                                                                                                                                      |
| `-w, --workflow-id`            | Explicit workflow ID (a GUID is generated when omitted)                                                                                                                                                                                                                                                                                                                                                           |
| `--pipeline`                   | Referenced pipeline `databaseId:pipelineId[:defaultTemplateId[:jobName]]` (repeatable)                                                                                                                                                                                                                                                                                                                            |
| `--specified-pipelines[-file]` | Full `specifiedPipelines` list as inline JSON or a file                                                                                                                                                                                                                                                                                                                                                           |
| `--category`                   | Workflow category                                                                                                                                                                                                                                                                                                                                                                                                 |
| `--description`                | Workflow description                                                                                                                                                                                                                                                                                                                                                                                              |
| `--system-config[-file]`       | `systemConfig` (input-file arity, asset scope, metadata inputs, concurrency, output target, trigger chaining). `concurrencyRestriction` is `none`, `perAsset`, `perInputFile`, or `perInputFileVersion`; the last three refuse a second execution on a locked asset, file, or file version until the first ends, and `workflow execute` then exits with a `Conflicting Execution Running` error naming the scope. |
| `--sub-dashboard-url`          | Optional sub-dashboard URL                                                                                                                                                                                                                                                                                                                                                                                        |
| `--disabled`                   | Create the workflow disabled                                                                                                                                                                                                                                                                                                                                                                                      |

:::note[Setting a step's job name]
The fourth segment of a `--pipeline` ref is the step's optional `jobName`. Because the segments are
positional, use an empty third segment to set a job name without a default template:

```bash
# With a default template
vamscli workflow create -d my-db -n "Convert then label" \
    --pipeline global:conversion-3d-basic:convert-to-glb:convert-to-glb \
    --pipeline my-db:my-labeler::label-converted-files
```

A `jobName` becomes a folder in the step's output path, so it is worth setting when the pipeline id
alone would not identify the step. Omit it to use the pipeline id. See
[Job names](../../concepts/pipelines-and-workflows.md) for the full rules.

Supply the list as JSON when a reference needs anything the shorthand cannot express — the JSON is
passed through as given:

```bash
vamscli workflow create -d my-db -n "Convert then label" --specified-pipelines '[
  {"pipelineDatabaseId":"global","pipelineId":"conversion-3d-basic",
   "defaultTemplateId":"convert-to-glb","jobName":"convert-to-glb"}
]'
```

:::

:::note
A `GLOBAL` workflow may only reference `GLOBAL` pipelines; a database workflow may reference `GLOBAL`
or same-database pipelines. Creating or updating a workflow deploys (or redeploys) its Step Functions
state machine.
:::

---

## workflow update

Update a workflow. Only supplied fields change; at least one is required. Changing the pipeline set
(`--pipeline` / `--specified-pipelines`) redeploys the state machine. An update without them also
redeploys it when a referenced pipeline's execution settings changed since the last deploy.

```bash
vamscli workflow update -d my-db -w my-workflow --description "Updated"
vamscli workflow update -d my-db -w my-workflow --pipeline my-db:new-pipeline
vamscli workflow update -d my-db -w my-workflow --disable
```

`--pipeline` takes the same `databaseId:pipelineId[:defaultTemplateId[:jobName]]` shape as `create`,
and the refs supplied **replace** the workflow's pipeline list rather than adding to it — include every
step the workflow should keep.

:::warning[Changing a step's job name moves its output]
A `jobName` is part of the step's output path. Changing one on an existing workflow means subsequent
output is written under the new folder while output already written stays under the old one.
:::

---

## workflow delete

Archive (soft-delete) a workflow. Archiving marks the workflow archived **and disables it**, so it is
hidden from `list` (unless `--include-archived` is passed) and cannot be executed. The workflow keeps its
ID: because workflow IDs are unique across every database, no other workflow can take that ID while the
archived record holds it. Use `workflow unarchive` to bring it back.

```bash
vamscli workflow delete -d my-db -w my-workflow
```

---

## workflow unarchive

Unarchive an archived workflow, returning it to the default listing and making it executable again.

```bash
vamscli workflow unarchive -d my-db -w my-workflow
vamscli workflow unarchive -d my-db -w my-workflow --keep-disabled
```

| Option              | Description                                                  |
| ------------------- | ------------------------------------------------------------ |
| `-d, --database-id` | Database containing the workflow                             |
| `-w, --workflow-id` | Archived workflow ID to unarchive                            |
| `--keep-disabled`   | Unarchive without re-enabling (leaves the workflow disabled) |
| `--json-output`     | Output the raw JSON response                                 |

List archived workflows with `workflow list -d my-db --include-archived` to find the ID to unarchive.

:::note[Unarchiving re-enables the workflow]
Because archiving also disables the workflow, unarchiving re-enables it — otherwise `workflow execute`
would reject the restored workflow as disabled. Pass `--keep-disabled` to clear only the archived flag
and leave the workflow disabled. Every other field is left as stored, so the workflow returns with its
original name, category, specified pipelines, and triggers intact.
:::

---

## workflow trigger

Manage a workflow's triggers. A `fileUpload` trigger fires the workflow automatically when a matching
file is uploaded. An `uploadSession` trigger fires it once when an [upload session](upload-sessions.md)
completes, with the files that landed. The `uploadSession` trigger exists only on a deployment with
upload sessions enabled: with `app.uploadSessions.enabled` off, `trigger set -t uploadSession` is refused with a
message that names the setting. A trigger stored earlier can still be listed, shown and deleted.

```bash
# List / get
vamscli workflow trigger list -d my-db -w my-workflow
vamscli workflow trigger list -d my-db -w my-workflow --auto-paginate
vamscli workflow trigger get -d my-db -w my-workflow -t fileUpload

# Set (create or replace): fire on *.glb uploads
vamscli workflow trigger set -d my-db -w my-workflow \
    --input-file-filters '{"allow": ["*.glb"], "exclude": []}' --enable

# Set with per-pipeline default templates
vamscli workflow trigger set -d my-db -w my-workflow \
    --default-template-ids '{"global:conversion-3d-basic": "convert-to-glb"}' --enable

# Set an upload-session trigger: fire once when a session completes with 2 or more files
vamscli workflow trigger set -d my-db -w my-workflow -t uploadSession \
    --input-file-filters '{"allow": ["*.glb"], "exclude": []}' \
    --file-match-mode all --outcome completed --min-files 2 --max-total-bytes 53687091200

# Delete
vamscli workflow trigger delete -d my-db -w my-workflow -t fileUpload
```

| Option (set)                  | Description                                                                                                         |
| ----------------------------- | ------------------------------------------------------------------------------------------------------------------- |
| `-t, --trigger-type`          | Trigger key: `fileUpload` (default) or `uploadSession`, optionally `type#id` for an additional trigger of that type |
| `--input-file-filters`        | `{allow: [...], exclude: [...]}` glob/ext/path filters as inline JSON                                               |
| `--input-file-filters-file`   | The same filters read from a JSON file                                                                              |
| `--default-template-ids`      | Map of `pipelineDatabaseId:pipelineId → templateId` as inline JSON                                                  |
| `--default-template-ids-file` | The same map read from a JSON file                                                                                  |
| `--enable / --disable`        | Whether the trigger auto-fires (default enabled)                                                                    |

The next options apply only to an `uploadSession` trigger; the command refuses them on any other
type. A save replaces the session options as a whole, so an option you leave out is unset (any
outcome, any file, no limit). Re-send every option you want to keep.

| Option (set, `uploadSession`)            | Description                                                                                                                  |
| ---------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------- |
| `--file-match-mode`                      | `any` (default) launches with the landed files that pass the filters; `all` fires only when every landed file passes them    |
| `--outcome`                              | `any` (default), `completed` (no file skipped) or `completedWithSkips`. A session that ends with errors or fails never fires |
| `--asset-name-pattern`                   | Asset name pattern with the wildcards `*` and `?` over letters, digits, space, `_`, `.` and `-`                              |
| `--min-files`, `--max-files`             | Fire only when the number of landed files is within the bounds (0 to 9007199254740991; min must not exceed max)              |
| `--min-total-bytes`, `--max-total-bytes` | Fire only when the landed files total a size within the bounds (same range; min must not exceed max)                         |

When the workflow also has an enabled `fileUpload` trigger, the API answers the save with a warning,
because the workflow would run on the same files twice. The command prints each warning, and
`--json-output` carries them in `warnings` inside the response. See
[Upload session triggers](../../api/workflows.md#upload-session-triggers) for what the run receives.

| Option (list)      | Description                                                                   |
| ------------------ | ----------------------------------------------------------------------------- |
| `--page-size`      | Triggers per page (default 100, clamped to 500)                               |
| `--max-items`      | Maximum total triggers to fetch; applies only with `--auto-paginate`          |
| `--starting-token` | Continuation token from a previous response's `NextToken` (manual pagination) |
| `--auto-paginate`  | Follow `NextToken` until every trigger has been fetched                       |

A workflow may carry several triggers of one base type, so the listing serves one bounded page and
reports a `NextToken` while more remain. Without `--auto-paginate` the human output prints that token
so it can be followed with `--starting-token`; the two flags cannot be combined.

`workflow trigger set` is refused on an archived workflow; run `workflow unarchive` first.
`workflow trigger delete` still works on an archived workflow.

---

## workflow execute

Execute a workflow on a set of input files. Input files may span multiple assets. Execution is
asset-less: files are supplied explicitly, not by running "on an asset". A `relativeFileKey` of `/`
selects the whole asset; `/folder/` selects a folder.

```bash
# One input file
vamscli workflow execute --workflow-database-id global -w my-workflow \
    --input-file my-db:asset1:/model.glb

# Multiple input files (may span assets) + per-pipeline template selection
vamscli workflow execute --workflow-database-id global -w my-workflow \
    --input-file my-db:asset1:/a.glb --input-file my-db:asset2:/b.glb \
    --pipeline-parameters '{"conversion-3d-basic": {"templateId": "convert-to-obj"}}'

# From files + output-target override + execution group
vamscli workflow execute --workflow-database-id global -w my-workflow \
    --input-files-file inputs.json --pipeline-parameters-file params.json \
    --output-asset-id out-asset --output-database-id my-db \
    --execution-group-id batch-2026-01
```

| Option                                                       | Description                                                                                                                                                                                                                                                                                                        |
| ------------------------------------------------------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `--workflow-database-id`                                     | The workflow's database (`GLOBAL` allowed)                                                                                                                                                                                                                                                                         |
| `-w, --workflow-id`                                          | Workflow to execute                                                                                                                                                                                                                                                                                                |
| `--input-file`                                               | `databaseId:assetId:relativeFileKey[:versionId]` (repeatable). `versionId` is the file's S3 object version (see `vamscli file info … --include-versions`), not an asset version number; omit it to read the current version at launch                                                                              |
| `--input-files[-file]`                                       | Full `inputFiles` list as inline JSON or a file                                                                                                                                                                                                                                                                    |
| `--pipeline-parameters[-file]`                               | Per-pipeline `{templateId, templateTags, customTemplateOverride}` keyed by pipelineId                                                                                                                                                                                                                              |
| `--output-asset-id` / `--output-database-id`                 | Override the output target (when the workflow allows it)                                                                                                                                                                                                                                                           |
| `--output-path-prefix`                                       | Base path under the output asset for output files, inserted just above each file's own name; supports dynamic tags (e.g. `{{firstAssetFileFileNameNoExt}}`). Omit to inherit the workflow's default prefix; pass `""` to force the asset root. No `..` path segment (as written or percent-encoded) or backslashes |
| `--metadata-source-asset`                                    | `databaseId:assetId` (repeatable) — an asset whose stored metadata the run reads. Two segments, not three: a metadata source is an entity, never a file                                                                                                                                                            |
| `--metadata-source-assets` / `--metadata-source-assets-file` | Full `metadataSourceAssets` list as inline JSON or from a JSON file                                                                                                                                                                                                                                                |
| `--metadata-source-database`                                 | One database whose own metadata the run reads. Applies to a run with no input files; a run with input files reads the databases of its input files' assets instead. `GLOBAL` is not a database here                                                                                                                |
| `--execution-group-id`                                       | Group this execution under an executionGroupId                                                                                                                                                                                                                                                                     |

Naming a metadata source is optional and never required: a run launches whether or not any source is
named, and a pipeline that requires metadata validates that for itself. Both options are omitted from
the request when unset. Metadata is captured up to a fixed number of entries and bytes per entity, and
a run that hit that limit — or that could not read a database's metadata — reports it in the execute
response warnings.

A workflow may define a default output path prefix, which is used when `--output-path-prefix` is
omitted. Because the stored default keeps its template tags unresolved, one setting such as
`/{{jobName}}/` gives every run its own output folder: `{{jobName}}` resolves to the first step's
generated job name joined to that step's pipeline execution id. Pass an empty prefix to write at the
asset root instead:

```bash
vamscli workflow execute --workflow-database-id global -w my-workflow     --input-file my-db:asset1:/model.glb --output-path-prefix ""
```

The command prints the new `executionId`. Track it with the [Executions](executions.md) commands.

When the deployment's workflow execution queue is full, the API refuses the launch with `429` and the error code `WORKFLOW_EXECUTION_QUEUE_FULL`. The command does not retry it and reports **Workflow Queue Full**: nothing was recorded, and `vamscli execution queue-status` shows how many runs are waiting. Try again later. A `429` that is throttling keeps the usual retries with backoff.

---

## workflow list-executions

List a single asset's workflow executions (per-asset history). For the global, cross-asset execution
list with rich filters, use [`execution list`](executions.md#execution-list).

```bash
vamscli workflow list-executions -d my-db -a my-asset
vamscli workflow list-executions -d my-db -a my-asset -w my-workflow --auto-paginate
```

The `Input File` line shows the file's path in the asset, read against the asset's stored location. When the asset cannot be read, it shows `(stored key: <key>)`. `--json-output` returns the API response unchanged.

| Option                                     | Description                                                                                          |
| ------------------------------------------ | ---------------------------------------------------------------------------------------------------- |
| `-d, --database-id`                        | Database containing the asset (required)                                                             |
| `-a, --asset-id`                           | Asset to list executions for (required)                                                              |
| `-w, --workflow-id`                        | Filter to one workflow; works on its own                                                             |
| `--workflow-database-id`                   | Filter to workflows in one database; accepts `GLOBAL`. Works on its own too                          |
| `--filter-start-date`                      | Only executions started on or after this UTC time, `YYYY-MM-DDTHH:MM:SSZ` (default: 90 days ago)     |
| `--filter-end-date`                        | Only executions started on or before this UTC time, `YYYY-MM-DDTHH:MM:SSZ`                           |
| `--exclude-status`                         | Leave out these statuses, one or comma-separated (e.g. `SKIPPED`)                                    |
| `--include-system` / `--no-include-system` | Include runs of system workflows (hidden by default), or leave them out even for one system workflow |
| `--auto-paginate`                          | Fetch every page rather than the first                                                               |
| `--page-size`                              | Items per page (max 50)                                                                              |
| `--max-items`                              | Cap on total items fetched; only meaningful with `--auto-paginate`                                   |
| `--starting-token`                         | Resume from a previous response's token (manual pagination)                                          |

The listing covers executions in both directions: those that read the asset as an input **and** those
that wrote to it as their output target, merged newest-first.

Each item carries `outputTypes` under `--json-output`, the kinds of output the run produced (`File`,
`Metadata`, `Result`); it is `[]` for a run that produced none or was recorded before the field
existed.

Runs of system workflows are hidden unless you pass `--include-system`. Filtering to one system
workflow (`-w` with `--workflow-database-id`) shows its runs unless you pass `--no-include-system`;
`-w` on its own is not that filter, so a system workflow's runs stay hidden and the text output names
`--workflow-database-id`. Under `--json-output` each item carries `isSystem`, and `includeSystem`
reports which applied.

The two workflow filters are matched independently and AND-ed, so either narrows the list on its own.
A workflow ID is unique across every database, so the workflow ID alone names the workflow; the
workflow-database filter narrows the list further. A value that is not the workflow's own database
returns an empty list rather than an error. An ID that does not match the ID pattern returns a
validation error rather than an empty list,
so a typo is distinguishable from an asset that never ran that workflow.

A run is listed only when you can read every asset it read and the asset it wrote to, so a run that
touched this asset can still be withheld on account of another asset it touched.

:::note
Per-asset execution listing is limited to a page size of 50 due to Step Functions API throttling.
Use `--auto-paginate` to fetch more across pages.

A page is also bounded by the distinct assets it resolves for permission checks. When it reaches that
bound it withholds the executions it could not evaluate and names the bound in a `Warnings` block (a
`warnings` array under `--json-output`), so a short page is a stated bound rather than the end of the
asset's history.
:::

---

## Related pages

-   [Pipelines](pipelines.md) — pipeline and template definitions
-   [Executions](executions.md) — execution details, logs, abort, re-run, delete
