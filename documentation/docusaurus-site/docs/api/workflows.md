# Workflows API

The Workflows API allows you to create, retrieve, and delete workflows that orchestrate one or more [pipelines](pipelines.md) as AWS Step Functions state machines. A workflow executes against a set of input files (which may span assets) and tracks execution history.

:::info[Authorization]
All endpoints require a valid JWT token in the `Authorization` header. Workflows are subject to two-tier Casbin authorization.
:::

:::note[System workflows]
A workflow registered from a `vamsSchema` bundle that declares `isSystem: true` is a **system workflow**, owned by the deployment. Every workflow response carries `isSystem` — `false` for a workflow created through this API, because the create and update bodies ignore the key. A system workflow accepts only `enabled` on [Update a workflow](#update-a-workflow); refuses [Delete a workflow](#delete-a-workflow) and the `archived` restore; and holds its triggers to their shipped filters and default templates — [Set a trigger](#set-a-trigger) may switch a stored trigger on or off, while adding a trigger under a new key or [deleting one](#delete-a-trigger) is refused. Each refusal is a `400` whose `message` names the rule. The switches are pauses: the deployment re-asserts the shipped values — the workflow enabled, the trigger's `enabled` set from `autoRegisterAutoTriggerOnFileUpload` — when it next registers the bundle. See [System pipelines](../concepts/pipelines-and-workflows.md#system-pipelines).
:::

---

## List all workflows

Retrieves all workflows across all databases.

```
GET /workflows
```

### Query parameters

| Parameter         | Type   | Required | Default | Description                                                                                                                                                      |
| ----------------- | ------ | -------- | ------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `maxItems`        | number | No       | `100`   | Maximum number of items to return. Clamped to 500 — a larger request is served a 500-row page; the remainder is reached through `NextToken`.                     |
| `pageSize`        | number | No       | `100`   | Number of items per page, clamped to `maxItems`.                                                                                                                 |
| `startingToken`   | string | No       | `null`  | Continuation token from a previous response's `NextToken`.                                                                                                       |
| `includeArchived` | string | No       | `false` | Include archived workflows (`true`/`false`)                                                                                                                      |
| `hasTriggers`     | string | No       | --      | `true` returns only workflows with at least one **enabled** trigger; `false` only those with none. Any other value is rejected with a `400` rather than ignored. |

Each returned workflow carries `triggerCount` and `triggersEnabledCount`. Both are reported because they
differ when a trigger exists but is switched off — the state behind a workflow that looks configured yet
never fires. They are best-effort: a workflow whose triggers could not be read returns `null` for both
and is never dropped from a filtered result.

:::note[A page may hold fewer items than requested]
Three things shorten a page, so page until `NextToken` is absent rather than until a page looks short:

-   **The authorization filter.** Workflows the caller cannot read are dropped after the page is read.
-   **The trigger filter.** Triggers live in their own table, so "has an enabled trigger" is not expressible as a condition on the workflow record and `hasTriggers` is applied after the page is read.
-   **A 4 MB page budget**, measured over the serialized items. A page that reaches it stops accumulating and its `NextToken` resumes at the last item it kept, so the remaining rows are deferred rather than lost.
    :::

### Response

```json
{
    "message": {
        "Items": [
            {
                "databaseId": "my-database",
                "workflowId": "convert-and-preview",
                "workflowName": "Convert and preview",
                "category": "conversion",
                "description": "Convert 3D files and generate preview thumbnails",
                "specifiedPipelines": [
                    {
                        "pipelineDatabaseId": "GLOBAL",
                        "pipelineId": "3d-conversion-pipeline",
                        "pipelineDatabaseId:pipelineId": "GLOBAL:3d-conversion-pipeline",
                        "jobName": "",
                        "defaultTemplateId": ""
                    },
                    {
                        "pipelineDatabaseId": "GLOBAL",
                        "pipelineId": "3d-thumbnail-preview",
                        "pipelineDatabaseId:pipelineId": "GLOBAL:3d-thumbnail-preview",
                        "jobName": "",
                        "defaultTemplateId": ""
                    }
                ],
                "systemConfig": {
                    "inputFileArity": "one",
                    "outputTarget": { "locationType": "asset", "allowOverride": false }
                },
                "subDashboardUrl": "",
                "enabled": true,
                "archived": false,
                "isSystem": false,
                "workflow_arn": "arn:aws:states:us-east-1:123456789012:stateMachine:vams-convert-and-preview",
                "dateCreated": "2026-03-15T10:30:00Z",
                "dateModified": "2026-03-16T14:20:00Z",
                "executionCount": 42,
                "triggerCount": 1,
                "triggersEnabledCount": 1
            }
        ],
        "NextToken": null
    }
}
```

Each item in a list response includes an `executionCount` — the total number of executions recorded for that workflow. It is computed per page from the workflow-executions index, so it reflects the full execution history, not just the current page of executions. The value is omitted (or `null`) when the count could not be computed.

### Error responses

| Status | Description                    |
| ------ | ------------------------------ |
| `400`  | An invalid `hasTriggers` value |
| `403`  | Not authorized                 |
| `500`  | Internal server error          |

---

## List workflows for a database

Retrieves all workflows for a specific database.

```
GET /database/{databaseId}/workflows
```

### Path parameters

| Parameter    | Type   | Required | Description         |
| ------------ | ------ | -------- | ------------------- |
| `databaseId` | string | Yes      | Database identifier |

### Query parameters

Same as [List all workflows](#list-all-workflows), plus:

| Parameter         | Type   | Required | Default | Description                                                      |
| ----------------- | ------ | -------- | ------- | ---------------------------------------------------------------- |
| `includeArchived` | string | No       | `false` | Include archived workflows                                       |
| `hasTriggers`     | string | No       | --      | Filter on enabled triggers (`true`/`false`), as described above. |

:::note[Archived workflows]
Archived workflows are hidden by default. Set `includeArchived=true` to include workflows whose `archived` flag is set.
:::

### Response

Same structure as [List all workflows](#list-all-workflows).

### Error responses

| Status | Description                                                                                           |
| ------ | ----------------------------------------------------------------------------------------------------- |
| `400`  | Invalid `databaseId` format, or an invalid `hasTriggers`                                              |
| `403`  | Not authorized, or the caller may not read the database (the same answer for an unknown `databaseId`) |
| `500`  | Internal server error                                                                                 |

---

## Get a workflow

Retrieves a single workflow by its identifier. The response includes the workflow's `category`, `specifiedPipelines`, `systemConfig`, `subDashboardUrl`, and `archived` fields, along with a `triggers` array describing the workflow's configured triggers.

```
GET /database/{databaseId}/workflows/{workflowId}
```

### Path parameters

| Parameter    | Type   | Required | Description         |
| ------------ | ------ | -------- | ------------------- |
| `databaseId` | string | Yes      | Database identifier |
| `workflowId` | string | Yes      | Workflow identifier |

### Query parameters

| Parameter         | Type   | Required | Default | Description                                                    |
| ----------------- | ------ | -------- | ------- | -------------------------------------------------------------- |
| `includeArchived` | string | No       | `false` | Return the workflow even when it is archived (`true`/`false`). |

:::note[Archived workflows]
Archived workflows are hidden by default. Set `includeArchived=true` to retrieve a workflow whose `archived` flag is set.
:::

### Response

Returns a single workflow object, in the same shape as an item of [List all workflows](#list-all-workflows) plus a `triggers` array describing the workflow's configured triggers (each entry carrying `triggerType`, `triggerConfig`, and `enabled`). `executionCount`, `triggerCount`, and `triggersEnabledCount` are computed for list responses and are `null` here. See [System configuration](#system-configuration) for the shape of `systemConfig`. `isSystem` is `true` only for a workflow the deployment registered from a bundle that declares it.

A workflow's AWS Step Functions definition is regenerated whenever a referenced pipeline's execution settings change. When that redeploy fails, the workflow carries `deploymentStale: true` and a `deploymentStaleReason`; both are `null` otherwise. A stale workflow is redeployed on its next save or launch, and a launch never runs the stale definition (see [Execute a workflow](#execute-a-workflow)).

### Error responses

| Status | Description             |
| ------ | ----------------------- |
| `400`  | Invalid path parameters |
| `403`  | Not authorized          |
| `404`  | Workflow not found      |
| `500`  | Internal server error   |

---

## Create a workflow

Creates a workflow in the specified database. The workflow is identified by the `databaseId` path parameter and the `workflowId` supplied in the body (or a generated one when omitted). A workflow references an ordered list of pipelines and carries optional triggers and input-handling defaults.

```
POST /database/{databaseId}/workflows
```

### Path parameters

| Parameter    | Type   | Required | Description         |
| ------------ | ------ | -------- | ------------------- |
| `databaseId` | string | Yes      | Database identifier |

### Request body

| Field                | Type    | Required | Description                                                                                                                                                           |
| -------------------- | ------- | -------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `databaseId`         | string  | Yes      | Database identifier. Send the same value as the `databaseId` path parameter, which is the database the workflow is written under. Use `GLOBAL` for a global workflow. |
| `workflowId`         | string  | No       | Workflow identifier. Send `null` or omit to have one generated. Must be unique across all databases.                                                                  |
| `workflowName`       | string  | Yes      | Human-readable workflow name, at most 256 characters.                                                                                                                 |
| `category`           | string  | No       | Optional grouping label, at most 256 characters.                                                                                                                      |
| `description`        | string  | No       | Workflow description, at most 1,024 characters.                                                                                                                       |
| `specifiedPipelines` | array   | Yes      | Ordered list of 1 to 100 pipeline references. See [Specified pipelines](#specified-pipelines).                                                                        |
| `systemConfig`       | object  | No       | Input handling, asset-scope gating, and output defaults. See [System configuration](#system-configuration).                                                           |
| `subDashboardUrl`    | string  | No       | Absolute `http://` or `https://` URL of an external dashboard associated with the workflow, at most 2,048 characters. Any other scheme is rejected.                   |
| `enabled`            | boolean | No       | Whether the workflow is enabled (default `true`).                                                                                                                     |

:::note[Pipeline reference rules]

-   **Global workflows** (`databaseId: "GLOBAL"`) may reference only global pipelines.
-   **Database workflows** may reference global pipelines or pipelines from the same database.
    :::

### Request body example

```json
{
    "databaseId": "my-database",
    "workflowName": "Convert and preview",
    "category": "conversion",
    "description": "Convert 3D files and generate preview thumbnails",
    "specifiedPipelines": [
        {
            "pipelineId": "3d-conversion-pipeline",
            "pipelineDatabaseId": "GLOBAL",
            "jobName": "convert",
            "defaultTemplateId": "high-quality"
        },
        {
            "pipelineId": "preview-pipeline",
            "jobName": "preview"
        }
    ],
    "systemConfig": {
        "inputFileArity": "one",
        "assetScope": {
            "crossAssetAllowed": false,
            "singleAssetOnly": true,
            "wholeAssetAllowed": false,
            "folderAllowed": false
        },
        "metadataInputs": {
            "assetMetadata": true,
            "fileMetadata": false,
            "fileAttributes": false,
            "databaseMetadata": true
        },
        "inputFileFilters": {
            "allow": ["*.fbx"],
            "exclude": []
        },
        "concurrencyRestriction": "perInputFile",
        "outputTarget": {
            "locationType": "asset",
            "allowOverride": false
        }
    },
    "enabled": true
}
```

:::note[Results-only workflows]
Set `outputTarget.locationType` to `none` for a results-only workflow that records only results text and logs and writes no asset output. A results-only workflow may still take input files (`inputFileArity` `none`, `one`, or `multi`) — for example, reading files to emit a metadata report. See [Output target](#output-target).
:::

### Response

Returns the created workflow, in the same shape as [Get a workflow](#get-a-workflow), plus a `warnings` array. See [Consistency warnings](#consistency-warnings).

### Error responses

| Status | Description                                                                                                                                                                        |
| ------ | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `400`  | Validation error, a workflow ID already in use, a referenced pipeline out of the workflow's database scope or archived, or a save-consistency error (`saveErrors` under `message`) |
| `403`  | Not authorized (API, workflow, or one of the referenced pipelines)                                                                                                                 |
| `404`  | A referenced pipeline was not found                                                                                                                                                |
| `500`  | Internal server error                                                                                                                                                              |

:::note[A workflow is created without reading the database record]
Create writes the workflow row under the `databaseId` in the path without looking that database up, so a mistyped identifier returns `200` and a workflow nobody finds in a database listing. Confirm the database exists with [Get a database](databases.md#get-a-database) before creating a workflow under it.
:::

---

## Update a workflow

Updates a workflow. Supply any subset of the mutable fields; omitted fields are left unchanged.

```
PUT /database/{databaseId}/workflows/{workflowId}
```

### Path parameters

| Parameter    | Type   | Required | Description         |
| ------------ | ------ | -------- | ------------------- |
| `databaseId` | string | Yes      | Database identifier |
| `workflowId` | string | Yes      | Workflow identifier |

### Request body

At least one field must be supplied.

| Field                | Type    | Required | Description                                                                                                                                                                               |
| -------------------- | ------- | -------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `workflowName`       | string  | No       | Human-readable workflow name, at most 256 characters.                                                                                                                                     |
| `category`           | string  | No       | Grouping label, at most 256 characters.                                                                                                                                                   |
| `description`        | string  | No       | Workflow description, at most 1,024 characters.                                                                                                                                           |
| `specifiedPipelines` | array   | No       | Ordered list of up to 100 pipeline references, replaced wholesale. See [Specified pipelines](#specified-pipelines).                                                                       |
| `systemConfig`       | object  | No       | Input handling, asset-scope gating, and output defaults, replaced wholesale. See [System configuration](#system-configuration).                                                           |
| `subDashboardUrl`    | string  | No       | Absolute `http://` or `https://` URL of an external dashboard associated with the workflow, at most 2,048 characters.                                                                     |
| `enabled`            | boolean | No       | Whether the workflow is enabled.                                                                                                                                                          |
| `archived`           | boolean | No       | The soft-delete flag. Send `false` to restore a workflow archived by [Delete a workflow](#delete-a-workflow); `true` archives it and deletes its trigger rows, as Delete a workflow does. |

:::tip[Enable or disable a workflow]
Set `enabled` to `true` or `false` to enable or disable a workflow without changing any other field.
:::

:::tip[Restore an archived workflow]
`PUT` with `{"archived": false}` returns an archived workflow to the active listings under its original identifier, together with every execution record that names it. Set `enabled` back to `true` in the same request — the archive also disables the workflow.
:::

:::warning[A system workflow accepts only `enabled`]
When the stored workflow carries `isSystem: true`, the body may contain no field other than `enabled`. The rule is by key: any other field is refused with `400` even when its value equals the stored one, and the message names the first such field in name order: `System workflows are read-only except "enabled"; "<field>" cannot be changed.` A body that sets `archived` is the restore and is refused with `System workflows cannot be archived or restored through the API; the deployment owns them.` A request that pairs `enabled` with a refused field is refused as a whole, so `enabled` does not change either. Keys the request model does not define, `isSystem` and keys that differ only in letter case among them, are ignored and never stored, as on every workflow. Disabling is a pause: the deployment re-enables the workflow when it next registers the bundle.
:::

:::warning[`specifiedPipelines` and `systemConfig` replace the stored value]
Both are stored whole. A request that supplies either one persists exactly what it sends, and anything it omits is gone rather than retained — send the complete list or block, not the part being changed. Supplying `specifiedPipelines` regenerates the workflow's AWS Step Functions definition. An update without it regenerates the definition too when a referenced pipeline's execution settings have changed since the workflow was last deployed; if that redeploy fails, the edit is still saved and the response carries the reason in `warnings` and `deploymentStaleReason`.
:::

### Request body example

```json
{
    "description": "Convert 3D files and generate preview thumbnails (updated)",
    "enabled": false
}
```

### Response

Returns the updated workflow, in the same shape as [Get a workflow](#get-a-workflow), plus a `warnings` array. See [Consistency warnings](#consistency-warnings).

### Error responses

| Status | Description                                                                                                                                                                                                                                                                                                                                                        |
| ------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `400`  | Validation error, no field supplied, a referenced pipeline out of the workflow's database scope or archived, a save-consistency error (`saveErrors` under `message`), or a field other than `enabled` on a system workflow (`System workflows are read-only except "enabled"; "<field>" cannot be changed.`, or the archive refusal when the body sets `archived`) |
| `403`  | Not authorized (API, the workflow as read, the workflow as changed, or one of the referenced pipelines)                                                                                                                                                                                                                                                            |
| `404`  | Workflow not found, or a referenced pipeline was not found                                                                                                                                                                                                                                                                                                         |
| `500`  | Internal server error                                                                                                                                                                                                                                                                                                                                              |

:::note[A save-consistency problem blocks or warns depending on the request]
When the request supplies `specifiedPipelines`, a step whose `defaultTemplateId` names a template its pipeline does not have is refused with a `400` (`The default template '<id>' was not found for pipeline '<db>:<id>'.`) when the reference is new or changed. A reference the stored workflow already held, whose template was deleted since, saves with that notice in `warnings`, so a rename still works. A consistency problem in that set is a `400` carrying a `saveErrors` list. An edit that leaves the stored pipeline set untouched — a rename, a description change, enable or disable — reports the same conditions as `warnings` on a successful save instead, so a workflow whose pipeline was archived after it was added stays editable without replacing the pipeline list.
:::

---

## Delete a workflow

Archives a workflow. The delete is a soft-delete that sets the workflow's `archived` flag to `true` and its `enabled` flag to `false`; the record is retained but hidden from listings and lookups unless `includeArchived=true` is supplied. The archive is reversible — see [Update a workflow](#update-a-workflow) for the restore.

The workflow's trigger rows are deleted with the archive, so an upload matching a former trigger no longer launches an execution the workflow would refuse. The trigger deletion is not reversed by a restore: re-create any triggers a restored workflow needs with [Set a trigger](#set-a-trigger). A trigger cannot be set while the workflow is archived: [Set a trigger](#set-a-trigger) answers `400`, and [Delete a trigger](#delete-a-trigger) is still accepted. The upload trigger dispatcher also skips a trigger whose workflow is archived or disabled, so a disabled workflow keeps its trigger rows and resumes firing when re-enabled.

```
DELETE /database/{databaseId}/workflows/{workflowId}
```

### Path parameters

| Parameter    | Type   | Required | Description         |
| ------------ | ------ | -------- | ------------------- |
| `databaseId` | string | Yes      | Database identifier |
| `workflowId` | string | Yes      | Workflow identifier |

### Response

```json
{
    "message": "Workflow archived"
}
```

### Error responses

| Status | Description                                                                                                                                                  |
| ------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `400`  | Invalid path parameters, or the workflow is a system workflow (`System workflows cannot be archived or restored through the API; the deployment owns them.`) |
| `403`  | Not authorized                                                                                                                                               |
| `404`  | Workflow not found                                                                                                                                           |
| `500`  | Internal server error                                                                                                                                        |

---

## Triggers

Triggers auto-launch a workflow in response to an event. The `fileUpload` trigger runs the workflow when files matching its filters are uploaded. The `uploadSession` trigger runs the workflow once when a [resumable upload session](upload-sessions.md) ends, with the files that landed (see [Upload session triggers](#upload-session-triggers)). A trigger's `defaultTemplateIds` map supplies the template each included pipeline uses when the trigger launches the workflow, keyed by the composite `<pipelineDatabaseId>:<pipelineId>`.

A workflow may carry **several triggers of one type**, each with its own input-file filters and its own default templates, so one workflow can respond differently to different uploads. An upload launches the workflow once for every trigger whose filters match it.

Each trigger is addressed by its key, which is the `triggerType` path parameter and the `triggerType` field in a response:

| Key form             | Addresses                                                   |
| -------------------- | ----------------------------------------------------------- |
| `fileUpload`         | The workflow's first trigger of that type                   |
| `fileUpload#nightly` | An additional trigger of that type, identified by `nightly` |

:::warning[Percent-encode the `#` in a suffixed key]
A raw `#` in a URL is the fragment delimiter, so a request path carrying one never reaches the trigger it names — it addresses the workflow's first trigger of that type instead, silently returning, replacing, or deleting the wrong trigger. Encode the separator as `%23`: `.../triggers/fileUpload%23nightly`.
:::

A response also reports `triggerBaseType` (the plain type, for grouping and display) and `triggerId` (empty for the first trigger of a type), so a client never has to parse the key.

Two conditions on an additional trigger of a type are rejected with `400`; the headless-template rejections are described under [Set a trigger](#set-a-trigger):

-   **A workflow that serializes runs per asset supports only one trigger of a type.** When `concurrencyRestriction` is `perAsset`, several triggers firing the same workflow would contend on that asset. `perInputFile` and `perInputFileVersion` are not restricted this way — overlapping filters there are caught by the execution's own lock, which refuses that trigger's launch rather than the save.
-   **Two triggers of one type may not name the same default templates.** The templates are what distinguish them, so the same set twice is the same trigger declared twice. This includes two triggers that both name no templates: naming none is a valid choice when no pipeline requires one, which makes it a comparable value.

Trigger endpoints are authorized on the parent workflow: API-level access is checked first, followed by object-level Casbin policy enforcement on the owning workflow.

An execution the system launches runs as the reserved system identity rather than as a user, and its execution record reflects this: `triggerType` is `File-Upload` when a file upload trigger fired it, `Upload-Session` when an upload session trigger fired it, and a system trigger value such as `System-Reindex` (the vector-search reindexer's runs) when VAMS launched it for a system feature, and `triggeredByUserId` is the system identity. This is intentional: the user who uploaded a file may not hold permission to run the workflow, but the trigger must still process the upload reliably, so the execution is decoupled from the acting user's permissions. Executions started directly through the [execute endpoint](#execute-a-workflow) run as the calling user.

A trigger may carry `excludeAssetCapabilities`, a list of asset capability ids: an upload to an asset that holds any of them does not fire the trigger. The check uses the capability list on the asset record the dispatcher already reads, so it adds no lookup; an asset record whose list cannot be read does not exclude. A manual run on an excluded asset still launches.

On a **system workflow** (`isSystem: true`) the triggers are part of the shipped bundle. [Set a trigger](#set-a-trigger) may switch a stored trigger on or off: `enabled` is free, and `inputFileFilters`, `defaultTemplateIds` and `excludeAssetCapabilities`, when sent, must equal the stored trigger — the comparison is made after the same normalisation the store applies, so re-sending the stored trigger with `enabled` flipped is accepted, and a body carrying only `enabled` keeps the stored filters and templates. A key with no stored trigger, a locked field that differs, and [Delete a trigger](#delete-a-trigger) are refused with `400` (`Triggers of system workflows cannot be added or deleted.`, or a message naming the field). A request that pairs `enabled` with a changed filter or template set is refused as a whole, so `enabled` is not changed either.

### List triggers

Retrieves one page of the triggers configured on a workflow. A workflow may carry several triggers of one base type, so the listing is paged: when more triggers remain the response carries `NextToken`, which is passed back as `startingToken` to continue.

```
GET /database/{databaseId}/workflows/{workflowId}/triggers
```

#### Path parameters

| Parameter    | Type   | Required | Description         |
| ------------ | ------ | -------- | ------------------- |
| `databaseId` | string | Yes      | Database identifier |
| `workflowId` | string | Yes      | Workflow identifier |

#### Query parameters

| Parameter       | Type   | Required | Default | Description                                                                                                                    |
| --------------- | ------ | -------- | ------- | ------------------------------------------------------------------------------------------------------------------------------ |
| `maxItems`      | number | No       | `100`   | Maximum number of triggers to return. Clamped to 500 — a larger request is served a 500-row page and the remainder as a token. |
| `pageSize`      | number | No       | `100`   | Number of triggers per page, clamped to `maxItems`.                                                                            |
| `startingToken` | string | No       | `null`  | The previous response's `NextToken`, unmodified, to get the triggers after it.                                                 |

`NextToken` is present only while more triggers remain; page until it is absent. A page bounded by `pageSize` can hold no triggers and still carry a token, so an empty page is not the end of the listing. The token is opaque, works only for the user it was issued to on the same workflow's listing, and expires 24 hours after it was issued.

The single-workflow response ([Get a workflow](#get-a-workflow)) embeds the same triggers as an unpaged `triggers` array, which is the shape to read for a workflow whose trigger set is small.

#### Response

```json
{
    "message": {
        "Items": [
            {
                "workflowDatabaseId": "GLOBAL",
                "workflowId": "convert-and-preview",
                "triggerType": "fileUpload",
                "triggerBaseType": "fileUpload",
                "triggerId": "",
                "triggerConfig": {
                    "inputFileFilters": {
                        "allow": ["*.fbx", "*.obj"],
                        "exclude": []
                    },
                    "defaultTemplateIds": {
                        "GLOBAL:3d-conversion-pipeline": "high-quality"
                    }
                },
                "enabled": true,
                "dateCreated": "2026-03-15T10:30:00Z",
                "dateModified": "2026-03-15T10:30:00Z"
            }
        ],
        "NextToken": "v1.8KqzN0pW..."
    }
}
```

#### Error responses

| Status | Description                                                                                                                                                              |
| ------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `400`  | Invalid path parameters, or `Invalid pagination token`: a token from before the upgrade, from another user or another workflow's listing, edited, or older than 24 hours |
| `403`  | Not authorized                                                                                                                                                           |
| `404`  | Workflow not found                                                                                                                                                       |
| `500`  | Internal server error                                                                                                                                                    |

### Get a trigger

Retrieves a single trigger by its type.

```
GET /database/{databaseId}/workflows/{workflowId}/triggers/{triggerType}
```

#### Path parameters

| Parameter     | Type   | Required | Description                                                                                                                                                               |
| ------------- | ------ | -------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `databaseId`  | string | Yes      | Database identifier                                                                                                                                                       |
| `workflowId`  | string | Yes      | Workflow identifier                                                                                                                                                       |
| `triggerType` | string | Yes      | The trigger's key: the bare type (`fileUpload`) for the workflow's first trigger of that type, or `<type>%23<triggerId>` for an additional one (the `#` percent-encoded). |

#### Response

```json
{
    "message": {
        "workflowDatabaseId": "GLOBAL",
        "workflowId": "convert-and-preview",
        "triggerType": "fileUpload",
        "triggerBaseType": "fileUpload",
        "triggerId": "",
        "triggerConfig": {
            "inputFileFilters": {
                "allow": ["*.fbx", "*.obj"],
                "exclude": []
            },
            "defaultTemplateIds": {
                "GLOBAL:3d-conversion-pipeline": "high-quality"
            }
        },
        "enabled": true,
        "dateCreated": "2026-03-15T10:30:00Z",
        "dateModified": "2026-03-15T10:30:00Z"
    }
}
```

#### Error responses

| Status | Description                   |
| ------ | ----------------------------- |
| `403`  | Not authorized                |
| `404`  | Workflow or trigger not found |
| `500`  | Internal server error         |

### Set a trigger

Sets or replaces a trigger of the given type on a workflow.

```
PUT /database/{databaseId}/workflows/{workflowId}/triggers/{triggerType}
```

#### Path parameters

| Parameter     | Type   | Required | Description                                                                                                                                                               |
| ------------- | ------ | -------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `databaseId`  | string | Yes      | Database identifier                                                                                                                                                       |
| `workflowId`  | string | Yes      | Workflow identifier                                                                                                                                                       |
| `triggerType` | string | Yes      | The trigger's key: the bare type (`fileUpload`) for the workflow's first trigger of that type, or `<type>%23<triggerId>` for an additional one (the `#` percent-encoded). |

#### Request body

| Field                            | Type    | Required | Description                                                                                                                                                                                                                                                                                                                                                                                                                                         |
| -------------------------------- | ------- | -------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `inputFileFilters`               | object  | No       | `allow` and `exclude` arrays matching by extension (`*.glb`), path, name, or wildcard (`*.previewFile.*`); case-insensitive. Omitted means the trigger fires on any uploaded file. Follows the same rules as [Input-file filters](#input-file-filters), including the rejection of a match-everything `exclude`.                                                                                                                                    |
| `defaultTemplateIds`             | object  | No       | Template used for each included pipeline when the trigger launches, keyed by `<pipelineDatabaseId>:<pipelineId>`.                                                                                                                                                                                                                                                                                                                                   |
| `excludeAssetCapabilities`       | array   | No       | Capability ids (at most 16, no repeats, each 3 to 64 letters and digits starting with a lower-case letter). An upload to an asset that holds any listed capability does not fire this trigger, launches nothing and writes no skipped-execution record; the dispatcher counts it (`LaunchesExcludedByCapability`). Omitted keeps the stored list, an empty array clears it. A manual run is never affected. Refused on a system workflow's trigger. |
| `enabled`                        | boolean | No       | Whether the trigger is enabled (default `true`).                                                                                                                                                                                                                                                                                                                                                                                                    |
| `fileMatchMode`                  | string  | No       | `uploadSession` only. `any` (default): the trigger fires when at least one landed file passes `inputFileFilters` and launches with the files that pass. `all`: it fires only when every landed file passes, and launches with all of them.                                                                                                                                                                                                          |
| `outcome`                        | string  | No       | `uploadSession` only. `any` (default), `completed` (no file was skipped) or `completedWithSkips` (at least one file was skipped). A session that ends with errors never fires.                                                                                                                                                                                                                                                                      |
| `assetNamePattern`               | string  | No       | `uploadSession` only. Name of the asset the session uploaded to, with `*` and `?` wildcards, case-insensitive; letters, digits, spaces, `_`, `.` and `-` otherwise. Omitted: every asset.                                                                                                                                                                                                                                                           |
| `minFiles`, `maxFiles`           | integer | No       | `uploadSession` only. Bounds on the number of files that landed in the session. Omitted: no bound.                                                                                                                                                                                                                                                                                                                                                  |
| `minTotalBytes`, `maxTotalBytes` | integer | No       | `uploadSession` only. Bounds on the total size of the files that landed. Omitted: no bound.                                                                                                                                                                                                                                                                                                                                                         |

#### Request body example

```json
{
    "inputFileFilters": {
        "allow": ["*.fbx", "*.obj"],
        "exclude": ["*_draft.*"]
    },
    "defaultTemplateIds": {
        "GLOBAL:3d-conversion-pipeline": "high-quality",
        "my-database:preview-pipeline": "default-preview"
    },
    "enabled": true
}
```

#### Response

Returns the stored trigger, in the same shape as [Get a trigger](#get-a-trigger).

:::note[A trigger's templates must be headless-runnable]
A trigger fires headless executions, which cannot supply template tags interactively. A `defaultTemplateIds` entry that names a template its pipeline does not have is refused with `400` (`The default template '<id>' was not found for pipeline '<db>:<id>'.`) when the entry is new or changed; an entry the stored trigger already holds, whose template was deleted since, saves with that notice in `warnings`. The check runs after the pipeline access check, so a caller without access to the pipeline gets the same answer whether or not the template exists. When the template's body is stored in Amazon S3 and the deployment's default bucket cannot be resolved, the check cannot run: the trigger is saved and the response carries a `warnings` array under `message` naming each template that was not checked. The same array carries one notice for each default template the stored trigger already named that no longer exists for its pipeline. When a template named in `defaultTemplateIds` has a required tag with no default value, the request is rejected with `400` and a `triggerTemplateErrors` list under `message`, identifying each offending template, its pipeline, and the tag keys at fault. Give each such tag a default value or make it optional, or choose a different default template. `defaultTemplateIds` may be omitted, and a trigger need not name a default template for every pipeline. The one exception is described below: a pipeline that requires a template and receives none from any other source.

```json
{
    "message": {
        "triggerTemplateErrors": [
            "template 'high-quality' (pipeline '3d-conversion-pipeline') is chosen as a trigger default but has required tag(s) with no default value: scale. A triggered (headless) execution cannot supply these, so give each a default value or make it optional."
        ]
    }
}
```

The same headless constraint applies to the template **choice**. `requireTemplate` is a **pipeline** `systemConfig` field (see [System configuration](pipelines.md#system-configuration) in the Pipelines API) rather than one of the workflow keys listed under [System configuration](#system-configuration) on this page. A pipeline of the parent workflow that sets it runs only with a template named for it, and a triggered execution has nobody to choose one. When such a pipeline has no template from any of the three sources — this trigger's `defaultTemplateIds`, the workflow reference's `defaultTemplateId`, or the pipeline's own default template (see [Default templates](#default-templates)) — the request is rejected with `400` and the same `triggerTemplateErrors` list, naming the pipeline. Any one of the three sources satisfies the requirement, and a pipeline that requires no template needs none of them.

```json
{
    "message": {
        "triggerTemplateErrors": [
            "pipeline '3d-conversion-pipeline' requires a template but no default template is set for it. A triggered (headless) execution cannot choose one, so pick a default template for this pipeline in the trigger."
        ]
    }
}
```

This second check is best-effort: a step whose pipeline record cannot be read, or whose default template cannot be queried, is skipped rather than rejected, so the trigger saves with the missing template undetected. A trigger saved that way leaves nothing to inspect afterwards. Template resolution runs **before** the execution record is written, so each triggered launch is rejected with a `400` carrying `templateResolutionErrors` and no execution is created — no entry appears in the workflow's execution list for the attempt. The only trace is in Amazon CloudWatch Logs: the trigger dispatcher logs a warning naming the workflow and the status it received, and the rejected launch logs its `templateResolutionErrors` list naming the pipeline that requires a template (that entry also reaches the audit errors log group). Setting a default template for that pipeline is what makes the trigger run.
:::

#### Error responses

| Status | Description                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                 |
| ------ | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `400`  | Validation error; a chosen default template does not exist for its pipeline; a chosen default template has a required tag with no default value; a pipeline of the workflow requires a template and no default template is set for it (both report `triggerTemplateErrors`); or, on a system workflow, a trigger key with no stored trigger (`Triggers of system workflows cannot be added or deleted.`) or a changed `inputFileFilters`/`defaultTemplateIds` (a message naming the field); or the workflow is archived (`Workflow is archived and cannot have a trigger set. Restore the workflow first.`) |
| `403`  | Not authorized                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                              |
| `404`  | Workflow not found                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                          |
| `500`  | Internal server error                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                       |

### Upload session triggers

An `uploadSession` trigger starts the workflow **once per session** when an [upload session](upload-sessions.md) ends as `COMPLETED`, instead of once per file as each file lands. A session that ended `COMPLETED_WITH_ERRORS` or `FAILED` never fires it, and a cancelled or expired session publishes no completion event. The trigger reads the `uploadSession.completed` event on the orchestration bus; it exists only while `app.uploadSessions.enabled` is `true`.

What the trigger checks, in order:

1. The trigger is enabled, and its database scope covers the session's database (a `GLOBAL` trigger covers every database).
2. At least one file landed, the session's outcome matches `outcome`, and the number of landed files is within `minFiles` and `maxFiles`.
3. The workflow is not archived or disabled, the asset does not hold a capability named in `excludeAssetCapabilities`, and the asset's name matches `assetNamePattern`.
4. The total size of the landed files is within `minTotalBytes` and `maxTotalBytes`, and the files pass `inputFileFilters` as `fileMatchMode` says.

**What the run receives.** The files that landed, each with the version it landed as, so a run reads exactly what the session delivered. Each file is named by its path in the asset with a leading `/`, whichever spelling the session registered it with. A file the session skipped or failed is not passed. The launch is split by the workflow's input arity: `multi` takes up to 1,000 files per run, so a larger session starts several runs; `one` takes one file per run; `none` takes no file and starts one run. Each run has an execution group of its own, `us-<session id>-<launch key>`, which the dispatcher uses to find out whether a launch started. One trigger starts at most 100 runs for one session. The files beyond that are not launched. They are counted in the `UploadSessionFilesNotLaunched` metric, which the alarm `<core stack name>-workflowUploadSessionFilesNotLaunched` watches, logged, and shown on the session's `GET /uploads/sessions/{uploadId}` view as `filesNotLaunchedByTriggers` (which names the workflow to a reader who may read it; see [Upload sessions](upload-sessions.md)). Use a workflow with `multi` input to cover larger sessions.

**Who started it.** The run is attributed to the system user and its trigger type is `Upload-Session`, as a `fileUpload` run is attributed to the system user with the trigger type `File-Upload`. This version has **no filter on who ran the upload**: a session fires every matching trigger whoever created it, and whether that user could run the workflow is not checked. Anyone who may upload to an asset can therefore start the runs of the workflow's triggers that match the session. Restrict who may create sessions, or narrow the trigger with the filters above, where that matters.

**Launch path.** A launch goes through the path a `fileUpload` launch takes: the workflow's `launchRate` first, then the execute handler, so the workflow execution queue's run cap and fair order apply when `app.workflows.executionQueue` is on. A launch over its rate, or one the full queue refuses, waits and is retried like a `fileUpload` launch. A launch the workflow's `concurrencyRestriction` refuses is retried too (up to 10 delayed attempts, then the dispatch dead-letter queue with the reason `lockConflictDeferLimit`), because no later upload would fire the trigger again. Each launch is claimed on the session before it starts, so a repeated completion event does not start a second run. A launch whose call to the execute handler ends without an answer (a timeout, a connection error, a `5xx`) may still have started its run, so its claim is kept: the dispatcher looks the execution up by its group, confirms the launch when it exists, and otherwise retries the message; a claim older than 20 minutes is looked up again before the launch is repeated. A launch the handler answers with a refusal that no retry changes (a `4xx` other than `429` that is not a concurrency conflict or a full queue, for example a disabled workflow or a permission refusal) moves to the dispatch dead-letter queue.

**Where to find a refused launch.** Open the dispatch dead-letter queue (`WorkflowTriggerDispatchDLQ`, see [File-upload trigger dispatch](../architecture/workflow-trigger-dispatch.md)). A refused upload session launch carries the message attribute `reason` with the value `launchRefused`, and its body holds the launch (`vamsDeferredLaunch`) with `refusalStatus`, `refusalMessage` (the handler's message, at most 256 characters), the workflow and the session. The metric `LaunchesRefusedDeadLettered` counts them, and the existing dead-letter alarm fires. Fix the cause (enable the workflow, grant the permission) and redrive the message: it starts again with a full retry budget.

**Launches held by a lock.** A session launch that a `perAsset` or `perInputFile` concurrency lock defers is retried when the lock holder ends. Until then the session shows `COMPLETED` and the execution list shows nothing for it; the trigger dispatcher's log records `LaunchesLockDeferred`. A workflow whose lock holder runs for a long time delays its session run for that long.

**Needs upload sessions.** An `uploadSession` trigger can be saved only on a deployment where `app.uploadSessions.enabled` is on (the default). With it off the save answers `400` and names the setting, because the session completion event the trigger fires on cannot exist. A trigger saved earlier stays readable, listable and deletable, and does nothing while the feature is off.

**Overlap with a `fileUpload` trigger.** A session's files each fire a `fileUpload` trigger as they land, so a workflow that has both an enabled `fileUpload` trigger and an enabled `uploadSession` trigger runs on the same files twice. Saving either of them returns a `warnings` entry saying so; the save goes through. This is by design: the two triggers answer different questions ("run on each file" and "run once on the whole upload"), and whether a workflow wants both is the author's call. The consequence is one run for each file that matches the `fileUpload` trigger plus one session run for the whole upload. The warning reads: "This workflow also has an enabled file upload trigger. Files uploaded in a session fire the file upload trigger as each file lands and this trigger once when the session ends, so the workflow can run on the same files twice. Disable one of the triggers if that is not what you want." (the text names the other trigger type when the saved trigger is the file upload one). Disable one of the two triggers to avoid the second run.

```json
{
    "inputFileFilters": { "allow": ["*.glb", "*.usd"], "exclude": [] },
    "fileMatchMode": "any",
    "outcome": "any",
    "assetNamePattern": "Chair*",
    "minFiles": 1,
    "maxTotalBytes": 53687091200,
    "defaultTemplateIds": { "GLOBAL:3d-conversion-pipeline": "high-quality" },
    "enabled": true
}
```

Send it with `PUT /database/{databaseId}/workflows/{workflowId}/triggers/uploadSession`. A save replaces the session fields as a whole: a field left out is unset.

:::info[Partition validation needed]
The standing EventBridge rule and the queue policy statement that deliver the completion event are standard resources, and the same shapes the `fileUpload` trigger uses. They have not been run in AWS GovCloud (US) or the EU Sovereign Cloud; validate them there before relying on the trigger.
:::

### Delete a trigger

Deletes a trigger of the given type.

```
DELETE /database/{databaseId}/workflows/{workflowId}/triggers/{triggerType}
```

#### Path parameters

| Parameter     | Type   | Required | Description                                                                                                                                                               |
| ------------- | ------ | -------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `databaseId`  | string | Yes      | Database identifier                                                                                                                                                       |
| `workflowId`  | string | Yes      | Workflow identifier                                                                                                                                                       |
| `triggerType` | string | Yes      | The trigger's key: the bare type (`fileUpload`) for the workflow's first trigger of that type, or `<type>%23<triggerId>` for an additional one (the `#` percent-encoded). |

#### Response

```json
{
    "message": "Trigger deleted"
}
```

#### Error responses

| Status | Description                                                                                                                |
| ------ | -------------------------------------------------------------------------------------------------------------------------- |
| `400`  | Invalid path parameters, or the workflow is a system workflow (`Triggers of system workflows cannot be added or deleted.`) |
| `403`  | Not authorized                                                                                                             |
| `404`  | Workflow or trigger not found                                                                                              |
| `500`  | Internal server error                                                                                                      |

---

## Specified pipelines

The `specifiedPipelines` array lists, in order, the pipelines a workflow runs. Each entry references one pipeline:

| Field                | Type   | Required | Description                                                                                             |
| -------------------- | ------ | -------- | ------------------------------------------------------------------------------------------------------- |
| `pipelineId`         | string | Yes      | Identifier of the referenced pipeline.                                                                  |
| `pipelineDatabaseId` | string | No       | Database that owns the referenced pipeline. Defaults to the workflow's database.                        |
| `jobName`            | string | No       | Label for this pipeline step within the workflow. See below.                                            |
| `defaultTemplateId`  | string | No       | Template this step resolves against when an execute request supplies no `templateId` for it. See below. |

A workflow may reference each pipeline at most once. Everything resolved per step — the execution parameters, the template configuration, and the filtered input files — is keyed by the pipeline, so a second reference to the same pipeline resolves to the first reference's settings. When one container or model needs to run twice in a workflow with different settings, define two pipelines that share the image and list one of each.

#### Job names

A `jobName` names the step in the workflow's AWS Step Functions state machine, and — for the workflow's **first** step — names the folder that holds the whole execution's output:

```
{baseAssetsPrefix}pipelines/{firstStepName}/{generatedJobName}/output/{executionId}/files/
```

`firstStepName` is the first step's `jobName`, or its `pipelineId` when the `jobName` is empty. `generatedJobName` is that same name carrying a short generated prefix, assigned when the workflow's state machine is built and kept when it is rebuilt with the same steps. `baseAssetsPrefix` is the prefix the deployment's default asset bucket is registered under, and is empty for the bucket VAMS creates. Every step of a run writes beneath these prefixes; the steps do not each get a folder of their own. Omitting `jobName` is the normal choice — the pipeline id already labels the step.

The value is 3–63 characters of letters, numbers, hyphens, and underscores, and each step in a workflow needs its own: two steps sharing a job name collapse into one state-machine state, leaving one of the two pipelines unrun. It is a fixed label rather than a template — `{{tag}}` placeholders are not substituted in a `jobName` and are rejected, because the name is written into the state machine when the workflow is deployed rather than resolved per execution.

:::warning[Separate a run's output with the output path prefix, not the job name]
Only the first step's name reaches the output path, and the generated portion of the folder name is reassigned whenever the workflow's pipeline list changes — so an S3 prefix built from a job name is neither per-step nor stable across edits. To give runs their own predictable folders, set the workflow's `defaultOutputFileBaseExecutionPathExtension` or an execution's own `outputFileBaseExecutionPathExtension`, both of which resolve `{{tag}}` placeholders at launch. See [Output path prefix](#output-path-prefix).
:::

#### Default templates

`defaultTemplateId` pins one template per step, so a workflow whose pipelines require a template runs without the caller naming one on every request. A step resolves its template in this order:

1. The `templateId` in the execute request's `pipelineExecutionParameters` for that pipeline. A trigger-launched run supplies this from the trigger's own `defaultTemplateIds`, so a trigger's choice reaches the step this way.
2. This reference's `defaultTemplateId`.
3. The pipeline's own default template (the one whose `isDefault` is `true`) — applied only when the pipeline's `systemConfig.requireTemplate` is `true`. A pipeline that does not require a template stays template-less unless a template is named, so its default is a form pre-selection rather than an automatic fallback.

The value is an identifier: 3–63 characters of letters, numbers, hyphens, and underscores.

## System configuration

The `systemConfig` object describes how a workflow consumes input, which asset selections it accepts, and where it writes output.

| Field                                         | Type    | Description                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                              |
| --------------------------------------------- | ------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `inputFileArity`                              | string  | Number of input files the workflow consumes: `none` (no input file), `one` (exactly one), or `multi` (one or more).                                                                                                                                                                                                                                                                                                                                                                                                                                                                                      |
| `assetScope`                                  | object  | Booleans `crossAssetAllowed`, `singleAssetOnly`, `wholeAssetAllowed`, and `folderAllowed` controlling accepted asset selections. See [Asset scope](#asset-scope).                                                                                                                                                                                                                                                                                                                                                                                                                                        |
| `metadataInputs`                              | object  | Booleans `assetMetadata`, `fileMetadata`, `fileAttributes`, and `databaseMetadata`, and the opt-in `assetFileMetadata` and `metadataSchema` — which metadata is gathered and passed to the pipelines. See [Metadata inputs](#metadata-inputs).                                                                                                                                                                                                                                                                                                                                                           |
| `inputFileFilters`                            | object  | `allow` and `exclude` arrays. Each entry matches by extension (`*.glb`, with `.glb` also accepted as shorthand), exact path (`/models/x.glb`), file name, or wildcard (`*.previewFile.*`, `/models/*`). Matching is case-insensitive. See [Input-file filters](#input-file-filters).                                                                                                                                                                                                                                                                                                                     |
| `concurrencyRestriction`                      | string  | How concurrent executions are limited: `none`, `perAsset`, `perInputFile`, or `perInputFileVersion`. See [Concurrency restriction](#concurrency-restriction).                                                                                                                                                                                                                                                                                                                                                                                                                                            |
| `outputTarget`                                | object  | Where the workflow writes its output. See [Output target](#output-target).                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                               |
| `launchRate`                                  | object  | Caps on how many runs a `fileUpload` trigger starts for this workflow each UTC minute: `perAssetPerMinute` (one asset) and `perWorkflowPerMinute` (the whole workflow), each a whole number up to 6000; absent, `null` or `0` is unlimited, and no `launchRate` is today's behaviour. A launch over a cap waits and is retried with a growing, jittered delay (15 s, doubling to 900 s) up to 10 times, then goes to the dispatch dead-letter queue with the reason `launchRateDeferLimit`; a redrive launches it. A manual execute is not limited. See [Trigger launch limits](#trigger-launch-limits). |
| `allowWorkflowTriggerChaining`                | boolean | Whether a file written by **another** workflow's execution may fire this workflow's triggers -- for example generating a preview or metadata from a conversion pipeline's output. A file whose recorded provenance names this workflow never re-triggers it, whatever this is set to; that check is narrower than it reads, and nothing bounds a chain of workflows firing one another. A chained file must still match the trigger's `inputFileFilters`. Defaults to `false`. See [Trigger chaining](#trigger-chaining).                                                                                |
| `defaultOutputFileBaseExecutionPathExtension` | string  | The output path prefix an execution uses when its request supplies none. Stored **unresolved**, so `{{tag}}` placeholders resolve per run — one stored `/{{jobName}}/` gives every execution its own output folder. Empty means no default. See [Output path prefix](#output-path-prefix).                                                                                                                                                                                                                                                                                                               |

### Input-file filters

Both lists in an `inputFileFilters` block are optional, and an absent list is not the same as an empty match:

| List      | Meaning                                                                                                                                            |
| --------- | -------------------------------------------------------------------------------------------------------------------------------------------------- |
| `allow`   | Eligible file types. Omitted, empty, or a match-everything pattern (`*`, `**`, `*.*`, `/*`, `/**`) means every file is eligible **at that level**. |
| `exclude` | Files removed from that set, applied after `allow` so an exclusion always wins. Omitted or empty excludes nothing.                                 |

A filter therefore only ever narrows eligibility, never grants it.

A match-everything pattern in an `exclude` list is **rejected** when the pipeline, template, workflow, or trigger is saved: because `exclude` is applied last, it would remove every file and leave the pipeline or workflow permanently unable to run. Leave the list empty to exclude nothing.

Extension patterns do not apply to a whole-asset (`/`) or folder (`/folder/`) selection. Such a selection names a container rather than a file, so the `*.ext` and `.ext` forms are dropped from both lists for it, while path and name globs and exact keys still apply. An `allow` list made up only of extension patterns therefore admits a container selection, and the `assetScope` booleans `wholeAssetAllowed` and `folderAllowed` decide whether it is accepted.

Filters resolve down a three-level chain, and an open list defers to the next level:

1. **Workflow** — when its `allow` list names specific types, that list bounds the whole execution and no pipeline can widen it. When it is open, eligibility comes from the pipelines instead, where a file is eligible if **any** step accepts it.
2. **Pipeline** — what that individual step accepts.
3. **Template `overrides.inputFileFilters`** — replaces its pipeline's list entirely for executions using that template.

`exclude` lists accumulate down a step's chain: the workflow's exclusions apply to the whole selection, and a pipeline's or template's to that step.

At execute time the selected files are narrowed by the workflow's filters first, and the **first** step is then checked against that narrowed set. If the first step is left without the input it requires, or the file count does not satisfy its `inputFileArity`, the request is rejected rather than launching a step that cannot run.

Each later step is checked when the run reaches it. It receives the selected files together with every file the earlier steps wrote, narrowed by its own effective filters, so a step can accept only the type an earlier step produces — `*.glb` after a step that converts `*.obj` to glTF binary. A later step left without a file, or handed more files than its `inputFileArity` allows, fails the execution at that step with a reason naming the pipeline. One such failure is known before the run starts: when two or more selected files pass the filters of a later step whose `inputFileArity` is `one`, the selection alone already gives it more files than it takes (an earlier step's output only adds files or replaces one at the same path), so the request is rejected at launch. A later step's `assetScope` is also checked at launch, against the selected files that reach it.

A workflow response also reports `aggregateWorkflowPipelineInputFileFilters`, the restriction the workflow effectively imposes, with `source` naming whether it came from the workflow or its pipelines.

:::note[The aggregate excludes template overrides]
`includesTemplateOverrides` is always `false` — a template is chosen per execution, so its overrides cannot be known in advance. Use the aggregate to describe a workflow, and resolve the full chain including the chosen template when validating a specific file selection.
:::

### Asset scope

`assetScope` constrains which input-file selections an execution may make; each rule is enforced at execute time:

-   **`crossAssetAllowed`** — permit input files spanning more than one asset. When `false`, all input files must belong to a single asset.
-   **`singleAssetOnly`** — reject an execution whose input files reference more than one asset. This is the inverse of `crossAssetAllowed`; set exactly one of the two intents (see [Field rules](#field-rules-and-restrictions)).
-   **`wholeAssetAllowed`** — permit a `/` selection meaning every file in the asset.
-   **`folderAllowed`** — permit a `/folder/` selection meaning every file under a folder.

The two span keys — `crossAssetAllowed` and `singleAssetOnly` — bound the **metadata-source assets** as well as the input files. A workflow declaring `singleAssetOnly` accepts at most one asset in `metadataSourceAssets`, and one declaring `crossAssetAllowed` `false` likewise; an execution naming several is rejected with `400`. The span is evaluated by the same rule the input files pass through, so both selections read one interpretation of `assetScope`: a scope that sets both keys resolves to the stricter one, admitting a single source asset. `wholeAssetAllowed` and `folderAllowed` do not apply — a metadata source is an entity with no file key, so there is no selection shape for them to describe.

### Metadata inputs

`metadataInputs` is four independent booleans naming the metadata an execution gathers and hands to its pipelines, plus two opt-in booleans that add a section to the metadata file:

| Key                 | Metadata gathered                                                                                                                                        | Default |
| ------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------- | ------- |
| `assetMetadata`     | Each involved asset's own metadata.                                                                                                                      | `true`  |
| `fileMetadata`      | Each input file's metadata.                                                                                                                              | `true`  |
| `fileAttributes`    | Each input file's attributes.                                                                                                                            | `true`  |
| `databaseMetadata`  | Each involved database's own metadata.                                                                                                                   | `true`  |
| `assetFileMetadata` | For a whole-asset (`/`) or folder selection, one record per current file under it (at most 500 per selection).                                           | `false` |
| `metadataSchema`    | Each involved database's aggregated metadata schema (its own and `GLOBAL`) and its `restrictMetadataOutsideSchemas` flag, read after a permission check. | `false` |

The four metadata types default to `true`, so for them the map is a list of opt-outs rather than opt-ins: a key the map omits is gathered. The two opt-in keys default to `false`, and the run gathers an opt-in section only when the workflow turns it on and at least one step's pipeline (or chosen template's `overrides`) asks for it. Create and update store `systemConfig` as sent, so a request naming only some keys persists exactly those and the rest keep their default — sending `{"fileMetadata": false}` suppresses file metadata and leaves the other three types on. A key a block does not carry therefore reads as its default rather than as an opt-out. See [Metadata inputs](pipelines.md#metadata-inputs) in the Pipelines API for the opt-in sections' limits, their warnings, and how the schema read is authorized.

The workflow's booleans are the outer gate; each pipeline's own `metadataInputs` decides what that step receives. A type reaches a pipeline only when both have it on, so a workflow that gates a type off suppresses it for every step. A workflow response reports the resolved combination as `aggregateWorkflowPipelineMetadataInputs`, with `gatedOffByWorkflow` naming the types a pipeline asked for but the workflow suppresses. Like the filter aggregate, it leaves template overrides out (`includesTemplateOverrides: false`): a chosen template's `metadataInputs` replaces the pipeline's whole map for that step, which the aggregate does not show.

`databaseMetadata` is read-only. Database metadata is supplied to a pipeline as input; an execution never writes metadata back to a database. Pipeline metadata write-back targets assets and files only.

#### Which entities an execution captures

The entities a run gathers metadata from follow from the run's own selection:

-   **Assets** — every asset an input file belongs to, plus every asset named in `metadataSourceAssets`, de-duplicated.
-   **Files** — every selected input file, for `fileMetadata` and `fileAttributes`.
-   **Databases** — when the run has input files, every distinct database of those files' assets together with the databases of any assets named as metadata sources. When the run has no input files, the single database named in `metadataSourceDatabaseId`.

`metadataSourceDatabaseId` applies only to a run with no input files. A run that selects input files derives its databases from those files, so naming one has no effect.

A run over three databases holding five assets and ten files therefore captures metadata for three databases, five assets, and ten files.

#### Naming metadata sources is optional

`metadataSourceDatabaseId` and `metadataSourceAssets` are always optional, at every arity. Nothing requires an execution to name a metadata source, and no configuration can make one mandatory — a pipeline that needs particular metadata to run checks for it itself and fails its own step when it is absent.

A metadata source is an entity, never a file. Sources carry no file key, are exempt from input-file arity, asset scope, and input-file filters, and take no part in resolving the output target. This is what lets a workflow with `inputFileArity: none` name the assets and database whose metadata its pipelines read.

Executing with metadata sources requires `GET` permission on every named source asset and on every database whose metadata the run captures. A named database the caller cannot read fails the request; a database derived from the input files that the caller cannot read is skipped, and the execution proceeds without that database's metadata.

#### Metadata limits

The metadata captured for one entity is bounded, so a run that spans many entities leaves each entity its own budget:

| Bound                       | Limit                                                                                                         |
| --------------------------- | ------------------------------------------------------------------------------------------------------------- |
| Metadata entries per entity | 1,000 — applied independently to each database, each asset, each file's metadata, and each file's attributes. |
| Metadata size per entity    | 300 KB, measured over the retained entries.                                                                   |
| Metadata size per execution | 128 MB across every entity together, plus the involved assets' own asset data.                                |
| Input files per execution   | 1,000 individually specified entries in `inputFiles`.                                                         |
| Metadata-source assets      | 1,000 in `metadataSourceAssets`.                                                                              |

A run over three databases, five assets, and ten files therefore captures up to 1,000 metadata entries for each of the three databases, up to 1,000 for each of the five assets, and up to 1,000 for each of the ten files — each entity is measured on its own, not against a shared per-entity total.

The input-file bound counts the **entries in the request**, not the files a run ultimately reads. A whole-asset selection (`relativeFileKey` of `/`) and a folder selection (a key ending in `/`) are one entry each and are expanded when the execution launches, so an asset holding tens of thousands of files is a single entry. Files a pipeline reads for itself from the asset directory once it is running are outside the request entirely and are not counted. Reach this bound only by enumerating more than 1,000 individual files in one request; select the folder or the whole asset instead.

Both entity bounds apply together: entries are retained in key order until either the entry count or the byte budget is reached, so the same entity yields the same subset on every run and on a re-run. A single entry too large for the whole byte budget is skipped rather than ending the walk, so one oversized value costs only itself.

##### The total bound

The per-entity bounds limit each row but not how many rows a run has, so a 128 MB bound covers one execution's metadata as a whole. It engages only on a genuinely pathological run: a production asset carries thousands of files with hundreds of metadata entries each, and the bound is sized to clear a run selecting the full 1,000-file input allowance at several hundred entries per file, so ordinary work — however heavily tagged — is captured whole.

When a run does exceed it, entity rows are emptied narrowest-first: each file's attributes, then each file's metadata, then the assets' own `/` rows, then the databases'. A row that does not fit is emptied rather than partially kept — a half-populated metadata map reads as complete to a pipeline, whereas an empty one carries the same meaning as an entity that simply holds no metadata. An emptied row writes no metadata row and is read as an entity with no metadata, so pipelines need no special handling. The walk continues past a row that does not fit, so one oversized entity does not discard the smaller rows after it.

An execution never truncates silently. When an entity is bounded, the execute response returns a warning naming the entity, and a run that bounds many entities returns one warning naming the first few with a count of the rest. Rows emptied by the total bound are reported the same way, as one warning naming up to five entities and counting the remainder. A metadata-source database whose metadata cannot be read is reported the same way too, and contributes no metadata rather than failing the launch.

### Output target

`outputTarget` is an object of `locationType` and `allowOverride` that controls where an execution writes its output.

-   **`locationType`** — `asset` (default) writes the workflow's asset files and metadata to a VAMS asset. `none` is results-only: the workflow writes no asset files or metadata and records only results text and logs against the execution transaction — for example, analyzing input files and emitting a metadata report. A results-only (`none`) workflow **may still take input files** (its `inputFileArity` can be `none`, `one`, or `multi`); its executions write no asset output and supply no `outputAssetId`/`outputDatabaseId`. When `locationType` is `asset` and `inputFileArity` is `none` (no input file to lock the output to), `allowOverride` must be `true` so an output asset can be chosen at execution time.
-   **`allowOverride`** — gates redirecting the output when an execution's input files resolve to exactly one input asset. With a single input asset the output is locked to that asset; `allowOverride` `true` lets the execute request redirect it via `outputAssetId`/`outputDatabaseId` (an omitted `outputDatabaseId` falls back to the input asset's database). With `allowOverride` `false`, an execute request that names a **different** output target is rejected rather than relocked to the input asset, so the caller is never told a run launched to a destination it did not ask for; naming the input asset itself is accepted as a no-op, which is what lets a re-run replay its recorded target. When the input files resolve to zero or multiple input assets there is no asset to lock to, so an explicit output target — both `outputAssetId` and `outputDatabaseId` — is honored regardless of `allowOverride`; supply both, or configure the workflow as results-only.

### Concurrency restriction

`concurrencyRestriction` limits how many executions of one workflow run at the same time. `none` applies no limit. The other three are locks at three granularities:

| Value                 | One lock per                | A launch is refused while another execution of the workflow holds |
| --------------------- | --------------------------- | ----------------------------------------------------------------- |
| `perAsset`            | selected input asset        | the asset                                                         |
| `perInputFile`        | selected input file         | the file                                                          |
| `perInputFileVersion` | selected input file version | that version of the file                                          |

![Workflow execution locks: acquire at launch, SKIPPED records, release points](/img/workflowExecutionLocks.png)

Before the state machine starts, the launch writes one lock row per distinct asset, file, or file version among its selected inputs, each a conditional write that succeeds only when no unexpired row exists for it. A launch takes all of its locks or none: it takes them in a fixed order, and on a conflict it releases the ones it took, starts nothing, and answers `400` with a message naming the granularity: `A conflicting execution of this workflow is already running for this asset.`, `… for this file.`, or `… for this file version.` The response names no execution, asset, or file; the contested lock and its holder are recorded in the service log. Of two launches racing for one scope, exactly one starts, and an asset's execution history, however long, plays no part in the decision.

A file is identified by its full key in its asset bucket, so a file moved or renamed while a run holds it is a different file to the lock. Whole-asset and folder selections, and files in an unversioned bucket, have no version id, so under `perInputFileVersion` they lock as they do under `perInputFile`. A whole-asset or folder selection takes one lock of its own, on the asset root or the folder key, and does not cover the files inside it: under `perInputFile` and `perInputFileVersion` a run on the whole asset or a folder and a run on one of its files can go at the same time. Under `perAsset` both lock the asset.

The locks are released when the execution ends: by the end-state step, by the error handler, by an [abort](#abort-a-workflow-execution), and by a launch that fails after taking them. An abort, or a launch that fails after its state machine started, releases them only once the state machine runs no further: the stop succeeded, or Step Functions reports the execution ended. When the stop fails and the execution may still be running, the locks stay for its end-state step, its error handler or the expiry, and the abort says so in its `warnings`. An execution stopped outside VAMS (a direct AWS Step Functions stop) reaches none of those; its locks are released by the first Step Functions check the asset's executions list or the execution details view makes after the stop. Each view checks an execution at most once every 30 seconds, so the locks are released within about 30 seconds of a read, and a launch in that window is still refused. A lock whose release never ran expires after the sum of the `taskTimeout` values of the workflow's pipelines (a pipeline that declares none counts one day), at least one day, plus 30 minutes.

A launch that stops between taking its locks and recording its execution (its function timed out, say) leaves locks that no release finds. The next launch on that scope takes such a lock over once the lock is older than the launch function's timeout (15 minutes) plus 5 minutes and its holder has no execution record. If a lock is ever left in place with no execution behind it, an operator can delete its row by `lockKey` from the deployment's lock table, the DynamoDB table whose name contains `WorkflowExecutionLocksStorageTable`. A refused launch's service log names the contested `lockKey` and its holder, and the key format is in the [data model](../architecture/data-model.md#workflow-execution-locks-storage-table). The condition below deletes the row only while that holder still has it:

```bash
aws dynamodb delete-item --table-name <lock-table-name> \
    --key '{"lockKey": {"S": "<lockKey>"}}' \
    --condition-expression "workflowExecutionId = :e" \
    --expression-attribute-values '{":e": {"S": "<holder-workflowExecutionId>"}}'
```

A `fileUpload` trigger that fires twice for the same file version therefore launches once under `perInputFileVersion`. Unlike `perAsset`, that restriction places no limit on how many triggers of a type the workflow may carry.

#### Skipped trigger launches

A `fileUpload` trigger launch refused by a lock, or refused with `409` because the workflow's state machine could not be brought up to date, is recorded as an execution with status `SKIPPED`, so the refusal shows in the asset's and the global executions lists. A manual or API launch is not recorded: its caller gets the `400` or `409` itself. The trigger dispatcher still receives the same `400` or `409`.

-   **One record per blocking execution and lock.** Every launch one running execution refuses on one lock key lands on the same `SKIPPED` record, which counts them. For example, 50 uploads into a `perAsset` workflow's asset give one `RUNNING` execution and one `SKIPPED` record with `skippedLaunchCount: 49`.
-   **One record per asset and reason for a failed redeploy.** A launch refused because the workflow's redeploy failed has no blocking execution. Every such launch of one workflow into one asset with the same reason lands on one record (`skipScope: deployment`); an upload into another asset, or a different reason, starts its own. The refusal is recorded only after the launch's input checks pass: a launch whose input asset is gone or not readable, or that breaks the workflow's file-count rule, gets that check's `400`, `403` or `404` and is not recorded. The next upload retries the redeploy.
-   **List fields.** A `SKIPPED` row adds `skippedLaunchCount`, `skipScope` (`asset`, `assetFile`, `assetFileVersion` or `deployment`) and `skipReason` (the message of the refused launch: the fixed lock message, or the `409` message with the redeploy's reason). Its start and stop date are the first refused launch. Other rows are unchanged.
-   **Details.** `GET /workflows/executions/{executionId}/details` adds a `skip` block: `reason`, `scope`, `count`, `firstSkippedDate`, `lastSkippedDate`, the first 20 `files` and `filesTruncated`. `inputFiles` and the details files route (`collection=input`) list every file recorded; files are recorded for the first 100 refused launches, and later ones are only counted. `blockingExecutionId` is present only when you may read the blocking execution; it is omitted alike when you may not and when that execution no longer exists.
-   **Access.** A `SKIPPED` record is read under the same rule as any trigger-launched execution: `GET` on its workflow and on the assets of its files.
-   **Actions.** A `SKIPPED` record has no logs (the logs route says so), no pipelines and nothing to stop. **Re-run** launches its recorded files as one new execution, as you, through the normal checks, with the trigger's templates and output target. A record that holds more than one file (repeated uploads into one asset land on one `asset` or `deployment` record) cannot be re-run on a workflow that takes one input file per execution (`inputFileArity` `one`, the default): the re-run answers `400` naming the number of files and launches nothing, so run the workflow on the files one at a time. **Permanent delete** removes it. **Abort** answers `400` (`This execution was skipped and has nothing to abort.`) and writes nothing; a group abort leaves it alone and reports it as `skipped-terminal`.
-   **Filtering.** Lists include `SKIPPED` records by default; `status=SKIPPED` lists only them, and `excludeStatus=SKIPPED` leaves them out. `excludeStatus` takes one status or a comma-separated list and is applied before the page is cut, so pages stay full; an unknown status, or excluding the status `status` selects, answers `400`. On an asset's list an execution is left out only once it has passed the same read check as the listing, so an execution you may not read is treated exactly as without the parameter; at most 200 executions are left out per page; a page that reaches that limit stops with a `NextToken` and a warning. The web app's **All except skipped** sends `excludeStatus=SKIPPED`.
-   **Retention.** Records are kept like other executions, with no expiry. Their number is bounded by the number of blocking executions, plus one per asset and reason for each failed redeploy.

:::note[Executions running during the update hold no lock]
Locks are taken by the launch. An execution that started before the update that introduced them holds none, so a launch on the same scope is not refused until that execution ends.
:::

### Field rules and restrictions

These constraints govern valid `systemConfig` combinations. Some are enforced at create/update time (the request is rejected); others are enforced per execution.

-   **Asset span is one intent.** `crossAssetAllowed` and `singleAssetOnly` express opposite intents. Setting both `crossAssetAllowed: true` and `singleAssetOnly: true` is contradictory — `singleAssetOnly` wins and cross-asset inputs are rejected. Set `singleAssetOnly: true` (with `crossAssetAllowed: false`) for single-asset workflows, or `crossAssetAllowed: true` (with `singleAssetOnly: false`) to allow multiple assets.
-   **Whole-asset / folder selections** require `wholeAssetAllowed` / `folderAllowed` respectively; otherwise a `/` or `/folder/` selection is rejected at execute time.
-   **Results-only may take input files.** `outputTarget.locationType: none` writes no asset output but places no restriction on `inputFileArity` — it may be `none`, `one`, or `multi` (e.g. a workflow that reads files and emits only a metadata report). A results-only execution supplies no `outputAssetId`/`outputDatabaseId`.
-   **Asset output with no input files needs override.** When `outputTarget.locationType: asset` and `inputFileArity: none`, there is no input asset to lock the output to, so `outputTarget.allowOverride` must be `true` (an output asset is then chosen at execute time). Create/update rejects `asset` + `none` + `allowOverride: false`.
-   **`inputFileArity` at execute time** — `none` rejects any supplied input file; `one` requires exactly one; `multi` requires at least one.
-   **Input-file filters** — a non-empty `allow` list means only matching files are eligible; `exclude` is applied after `allow`. A first step whose filters exclude every selected input rejects the execution at launch; a later step whose filters leave it nothing of the selection and the earlier steps' output fails the execution when the run reaches it. A later step of `inputFileArity` `one` whose filters two or more selected files pass rejects the execution at launch.
-   **Pipeline references** — a `GLOBAL` workflow may reference only `GLOBAL` pipelines; a database workflow may reference `GLOBAL` or its own database's pipelines.

### Trigger launch limits

`systemConfig.launchRate` limits how fast file-upload triggers start runs of one workflow, so a burst of uploads into one asset (or steady writes into many) cannot exhaust container capacity or a downstream service quota. Without it nothing is limited and the dispatcher does what it always did.

```json
{ "systemConfig": { "launchRate": { "perAssetPerMinute": 10, "perWorkflowPerMinute": 120 } } }
```

-   A counter per workflow and per asset is kept for each UTC minute. A launch that would pass a cap is not started: it is sent back to the dispatch queue with a delay of 15 seconds doubling up to 900 seconds, each cut by up to half at random, so deferred launches do not return together.
-   After 10 deferrals (about an hour of waiting) the launch moves to the dispatch dead-letter queue with the reason `launchRateDeferLimit` and is counted in `LaunchesRateDeadLettered`. A redrive of that queue gives each held launch a fresh budget of 10 deferrals, so one redrive launches the backlog subject only to the caps. A backlog larger than the caps allow over that budget (about an hour of waiting) goes back to the dead-letter queue, and a further redrive continues it. Nothing is dropped to enforce a cap.
-   If the counters cannot be read or a deferral cannot be sent, the launch goes ahead, so a limit never loses a launch.
-   A cap counts launches per calendar minute: the counter is exact within a minute, and around a minute boundary a rolling 60 seconds can see up to twice the cap.
-   A launch that passes the counter and is then refused downstream (a concurrency lock, an archived or disabled workflow, an error from the execute handler) keeps its slot for that minute; the counter counts admissions, not runs started.
-   The per-workflow counter is one DynamoDB item per minute, written once per launch and once per deferred retry. A single item takes about 1,000 writes per second, and each dispatcher invocation makes its calls one after another, so the cap is limited to 6,000 launches per minute (100 per second), which leaves ten times that headroom for retries. A deployment that needs more than this per workflow splits the work across workflows.
-   A shipped (system) workflow is read-only through the API, so its limits come from the deployment configuration (`launchRate` in the pipeline's `app.pipelines` block; see the [configuration reference](../deployment/configuration-reference.md)) and are written on every deploy.
-   Manual executes and the system pipelines' own launchers are not limited. A deferred launch re-checks that the workflow still has an enabled trigger and is not archived or disabled.
-   `LaunchesRateDeferred` and `LaunchesRateDeadLettered` in the `VAMS/WorkflowTriggerDispatch` metrics show it at work ([file-upload trigger dispatch](../architecture/workflow-trigger-dispatch.md)).

### Trigger chaining

By default a workflow does not fire on files produced by workflow executions -- only on user uploads
and other direct writes. This keeps automated output from re-entering the trigger system.

`allowWorkflowTriggerChaining` opts a workflow in to running on **another** workflow's output, which is
what lets a preview or metadata workflow act on a conversion pipeline's result:

| `allowWorkflowTriggerChaining` | File recorded as written by _this_ workflow | File written by _another_ workflow |
| ------------------------------ | ------------------------------------------- | ---------------------------------- |
| `false` (default)              | does not fire                               | does not fire                      |
| `true`                         | does not fire                               | fires when the filters match       |

A file whose recorded provenance names this workflow never re-triggers it in either case, so a workflow
does not loop directly on output attributed to itself.

:::warning[Chained workflows can trigger one another indefinitely]
That self-output rule compares a file only against the workflow recorded as writing it, never against
the chain of runs that led to it, and VAMS applies no depth limit and performs no cycle detection. Two
workflows that each enable `allowWorkflowTriggerChaining` and each write a file the other accepts
therefore trigger one another indefinitely.

The rule also depends on what the file records. A workflow-written file whose provenance does not name
the workflow that produced it counts as another workflow's output, because it cannot be shown to be
self-output, so a workflow with chaining enabled can fire on a file it wrote itself. Review the
`inputFileFilters` and the output file types of every workflow in a chain before enabling it, so that no
group of them accepts one another's output in a cycle.
:::

The built-in Potree point-cloud preview, 3D preview thumbnail, and
[SYSTEM GenAI metadata](../pipelines/system-genai-metadata.md) workflows ship with chaining enabled, so a
converted mesh or point cloud still receives a preview and metadata.

### Output path prefix

`outputFileBaseExecutionPathExtension` is the sub-path an execution's output files are written under,
relative to the output asset. It is inserted immediately **before each output file's own name**, so the
folder structure a pipeline creates is preserved and the prefix names the file's parent folder:

| Output file's relative path | Prefix    | Written to                   |
| --------------------------- | --------- | ---------------------------- |
| `/path1/path2/file.txt`     | `/YOLO/`  | `/path1/path2/YOLO/file.txt` |
| `/path1/path2/file.txt`     | `YOLO`    | `/path1/path2/YOLOfile.txt`  |
| `/a/b/c/d.glb`              | `/j-123/` | `/a/b/c/j-123/d.glb`         |

The trailing `/` is significant: with one the prefix is a folder, without one it is joined onto the
file name.

A workflow may declare a default in `systemConfig.defaultOutputFileBaseExecutionPathExtension`. The
default is stored **unresolved**, so its template tags are substituted per execution — a single stored
`/{{jobName}}/` gives every run its own output folder. `{{jobName}}` resolves to the first step's
generated job name joined to that step's `pipelineExecutionId` (for example
`fb522-convert-3f2a9c4e1b7d40a6a8c95e0f1d2b3c4a`), at most 80 characters, so its value differs on
every run. A re-run reuses the prefix its original execution resolved, so it writes into that
execution's folder. Resolution follows the request:

| `outputFileBaseExecutionPathExtension` on the request | Prefix used                  |
| ----------------------------------------------------- | ---------------------------- |
| omitted (or `null`)                                   | the workflow's default       |
| `""` or `/`                                           | none — outputs at asset root |
| a value                                               | that value                   |

Sending an empty string is therefore how a caller opts out of a workflow's default. The recorded
output provenance uses the same placement as the write, so an output's `relativeFilePath` always
matches where the file actually landed.

## Consistency warnings

Create and update return a `warnings` array of non-fatal workflow-to-pipeline consistency notices. Warnings do not block the operation; they surface mismatches to review, such as a referenced pipeline that needs a metadata source the workflow gate has disabled, or a multi-file workflow that references a single-file pipeline.

```json
{
    "message": {
        "databaseId": "my-database",
        "workflowId": "convert-and-preview",
        "workflowName": "Convert and preview",
        "specifiedPipelines": [
            {
                "pipelineId": "3d-conversion-pipeline",
                "pipelineDatabaseId": "GLOBAL",
                "jobName": "convert"
            }
        ],
        "enabled": true,
        "archived": false,
        "warnings": [
            "Pipeline 'preview-pipeline' requests fileMetadata, but the workflow metadata gate has fileMetadata disabled."
        ]
    }
}
```

---

## Execute a workflow

Executes a workflow over a selected set of input files. The request is asset-less: input files are supplied in the body and may span assets (subject to the workflow's configuration). This starts a new Step Functions execution.

```
POST /workflows/{workflowDatabaseId}/{workflowId}/execute
```

Executing requires access to this route plus `GET` permission on the workflow, `GET` on every referenced pipeline, `GET` on every input-file asset, and `GET` on every asset and database named as a metadata source. The output asset is the only object the execution writes, so it requires `POST`. Because the execution does not change the workflow or pipeline definitions, no `POST` or `PUT` permission on those objects is needed — on a workflow or pipeline, `POST` grants creation.

### Path parameters

| Parameter            | Type   | Required | Description                                           |
| -------------------- | ------ | -------- | ----------------------------------------------------- |
| `workflowDatabaseId` | string | Yes      | Database ID of the workflow (use `GLOBAL` for global) |
| `workflowId`         | string | Yes      | Workflow identifier                                   |

### Request body

| Field                                  | Type   | Required | Description                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                           |
| -------------------------------------- | ------ | -------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `inputFiles`                           | array  | No       | Selected input files (`0..N`; arity is enforced against the workflow/pipeline configuration). Each item has `databaseId`, `assetId`, `relativeFileKey`, and optional `versionId`. `versionId` is the **S3 object version of that file** (as returned by `GET /database/{databaseId}/assets/{assetId}/fileInfo?includeVersions=true`), not an asset version number; omit it to read whatever version is current when the execution launches. A `versionId` that names no readable version of the key — including a value from the asset-version list — is reported as a missing input. |
| `metadataSourceDatabaseId`             | string | No       | A database whose own metadata is captured as an execution input. Applies only to a run with **no** input files: a run that selects input files derives its databases from those files instead. `GLOBAL` is rejected — it is the unscoped keyword rather than a database whose metadata can be read. See [Metadata inputs](#metadata-inputs).                                                                                                                                                                                                                                          |
| `metadataSourceAssets`                 | array  | No       | Assets whose own metadata is captured as an execution input (`0..1000`). Each item has `databaseId` and `assetId` and carries no file key. A source is an entity, not an input file: it is exempt from arity, asset scope, and input-file filters, and takes no part in resolving the output target. See [Metadata inputs](#metadata-inputs).                                                                                                                                                                                                                                         |
| `outputAssetId`                        | string | No       | Output asset. Honored whenever the input files do not resolve to a single input asset (regardless of override); for a single input asset only when the workflow's `outputTarget` allows override, otherwise the output is locked to the input asset. Omit for a results-only workflow. See [Output target](#output-target).                                                                                                                                                                                                                                                           |
| `outputDatabaseId`                     | string | No       | Output database. When the input files resolve to zero or multiple assets, supply it together with `outputAssetId`. For a single-input-asset override it falls back to the input asset's database when omitted.                                                                                                                                                                                                                                                                                                                                                                        |
| `outputFileBaseExecutionPathExtension` | string | No       | Base path (under the output asset) that output files are written beneath, inserted immediately before each output file's own name. May contain dynamic tag placeholders (e.g. `{{firstAssetFileFileNameNoExt}}`) resolved at launch. **Omit** to inherit the workflow's `defaultOutputFileBaseExecutionPathExtension`; send `""` or `/` to write at the asset root regardless. Must not contain a `..` path segment, as written or percent-encoded (`%2e%2e`), or backslashes. See [Output path prefix](#output-path-prefix).                                                         |
| `pipelineExecutionParameters`          | object | No       | Per-pipeline execution parameters, keyed by `pipelineId`. Each value may set `templateId`, `templateTags`, or a `customTemplateOverride`.                                                                                                                                                                                                                                                                                                                                                                                                                                             |
| `executionGroupId`                     | string | No       | Group id for bulk grouping / abort-by-group: 3-63 characters of letters, numbers, `-` and `_`.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                        |
| `triggerType`                          | string | No       | `manual` (default), `fileUpload` or `uploadSession`. The last two are set only by the trigger dispatcher. A system trigger value (`System-<Identifier>`) returns `400`: system pipeline runs are started by VAMS itself, never through this request.                                                                                                                                                                                                                                                                                                                                  |

`relativeFileKey` is asset-relative (leading `/`); `/` selects the whole asset and `/folder/` a folder. It is always read as the file's path in the asset, so `/a1/cloud.laz` in an asset stored at `a1/` is the file `a1/a1/cloud.laz` of a subfolder named like the asset ([file path](files.md#concepts)).

### Request body example

```json
{
    "inputFiles": [
        {
            "databaseId": "engineering",
            "assetId": "building-01",
            "relativeFileKey": "/models/building.fbx"
        }
    ],
    "metadataSourceAssets": [{ "databaseId": "reference", "assetId": "site-survey" }],
    "pipelineExecutionParameters": {
        "convert-to-glb": {
            "templateId": "fbx-to-glb",
            "templateTags": [{ "key": "scale", "value": "1.0" }]
        }
    },
    "executionGroupId": "nightly-batch-2026-07"
}
```

:::note[Execution constraints]

-   Input files must exist; each is read from its own asset bucket.
-   Metadata sources are optional and take no part in arity or input-file filters. The `assetScope` **span** keys do bound them: a workflow declaring `singleAssetOnly` (or `crossAssetAllowed` `false`) rejects an execution naming more than one asset in `metadataSourceAssets`. See [Metadata inputs](#metadata-inputs) for which entities a run captures and the limits it applies, and [Asset scope](#asset-scope) for the span rule.
-   Per-pipeline template resolution and tag validation run before launch, followed by cross-entity validation: the workflow's input-file arity, asset scope, and file filters, the first step's file filters and arity, every step's asset scope, and, for each later step of `inputFileArity` `one`, whether two or more selected files already pass its filters. Everything else about a later step's file filters and arity is checked when the run reaches it (see [Input-file filters](#input-file-filters)).
-   Every referenced pipeline must be enabled and not archived, and the workflow must be enabled and not archived.
-   The workflow's `concurrencyRestriction` may block a launch that conflicts with an already-running execution. The selected assets, files, or file versions (by restriction) are locked before the state machine starts, and a scope another execution holds is refused with a fixed `400` message naming that granularity. See [Concurrency restriction](#concurrency-restriction).
-   When the input files resolve to zero or multiple input assets, supply an explicit output target — both `outputAssetId` and `outputDatabaseId` — or configure the workflow as results-only (`outputTarget.locationType` `none`); otherwise the request is rejected. A results-only workflow rejects a supplied `outputAssetId`/`outputDatabaseId` as a contradiction. See [Output target](#output-target).
    :::

### Response

```json
{
    "message": {
        "executionId": "a1b2c3d4e5f60718293a4b5c6d7e8f90",
        "executionGroupId": "nightly-batch-2026-07",
        "warnings": []
    }
}
```

`warnings` carries the non-fatal observations about the launch:

-   a pipeline that declares a metadata type the run named no source for;
-   an entity whose metadata was bounded by the [per-entity limits](#metadata-limits), and an entity whose metadata was emptied by the [total bound](#the-total-bound);
-   a metadata-source database whose metadata could not be read;
-   a `pipelineExecutionParameters` key that names no pipeline of the workflow, such as a mistyped pipeline ID or the workflow ID (`pipelineExecutionParameters names '<key>', which is not a pipeline of this workflow; its parameters were not used.`);
-   a pipeline the run sent `templateTags` for that ran with no template and no custom override (`pipeline '<db>:<id>': templateTags were ignored because no template was selected.`);
-   a `metadataSourceDatabaseId` the run did not use. Sending it together with `inputFiles` succeeds — a run with input files derives its metadata-source databases from those files' assets — and the warning names the database that was ignored, so the setting is not silently dropped.

The execution starts in every case.

:::note[An execution always runs its pipelines' current settings]
A workflow's AWS Step Functions definition encodes each referenced pipeline's execution type, target, callback mode, timeouts, and AWS Deadline Cloud job settings. Before starting, the launch checks that the workflow's deployed definition was built from those pipelines' current settings, and redeploys the workflow first when it was not — a pipeline changed and its background redeploy has not reached this workflow yet, or the workflow was deployed by an older VAMS deployment. The execution then starts on the published state machine version built from those settings. When the workflow cannot be brought up to date, nothing is started and the request returns `409`.
:::

### Error responses

| Status | Description                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                    |
| ------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `400`  | Validation, template-resolution, or cross-entity validation error, the default bucket cannot be resolved (`The workflow run bucket could not be resolved.`), including `metadataSourceAssets` spanning more assets than `assetScope` allows; or a conflicting execution already running under the workflow's `concurrencyRestriction` (a lock another execution holds on one of the selected assets, files, or file versions); or an input file's asset is quarantined without an exception and the deployment sets `app.compliance.quarantineBlocksDownload` (`message` "Asset is quarantined and its files cannot be used as workflow input"; a re-run is decided the same way, and a run VAMS starts itself is not refused) |
| `403`  | Not authorized (API, input asset, metadata-source asset or database, output asset, workflow, or pipeline level)                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                |
| `409`  | The workflow's state machine could not be brought up to date with its pipelines' current settings, so no execution was started. Retryable; the message carries any reason.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                     |
| `429`  | Throttling -- too many requests                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                |
| `500`  | Internal server error or execution limit exceeded                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                              |

---

## List workflow executions for an asset

Retrieves execution history for workflows on a specific asset, in both directions: executions that read the asset as an **input** and executions whose **output target** was the asset. A conversion that wrote a file into this asset without reading anything from it therefore appears here alongside the runs that consumed it.

Both directions are merged into one listing ordered newest-first by `executionStartDate`, so a run that wrote into the asset appears in date order among the runs that read from it. An execution that both read from and wrote to the asset is returned once.

```
GET /database/{databaseId}/assets/{assetId}/workflows/executions
```

To filter by a specific workflow, either name it in the path or pass it as a query parameter:

```
GET /database/{databaseId}/assets/{assetId}/workflows/executions/{workflowId}
GET /database/{databaseId}/assets/{assetId}/workflows/executions?workflowId={workflowId}&workflowDatabaseId={databaseId}
```

The two forms differ in how the workflow is matched. The path form takes its companion `workflowDatabaseId` from the request body and compares the two as a joined key, so it identifies exactly one workflow but requires both halves. The query form matches each parameter independently, so `workflowId` on its own lists that workflow's executions across every database. Prefer the query form from a browser: a `GET` request cannot carry a body.

A workflow ID is unique across every database including `GLOBAL`, so `workflowId` on its own names the workflow. `workflowDatabaseId` narrows the list further rather than disambiguating it, and a value that is not the workflow's own database returns an empty list rather than an error.

### Path parameters

| Parameter    | Type   | Required | Description           |
| ------------ | ------ | -------- | --------------------- |
| `databaseId` | string | Yes      | Database identifier   |
| `assetId`    | string | Yes      | Asset identifier      |
| `workflowId` | string | No       | Filter by workflow ID |

### Query parameters

Each filter is optional and all supplied filters are AND-ed.

| Parameter            | Type   | Required | Default            | Description                                                                                                                                                                                 |
| -------------------- | ------ | -------- | ------------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `filterStartDate`    | string | No       | 90 days before now | UTC lower bound on execution start date, of the form `YYYY-MM-DDTHH:MM:SSZ`; only executions started on or after this date are listed. Any other form returns 400. Defaults to 90 days ago. |
| `workflowId`         | string | No       | --                 | List only executions of this workflow. An ID that does not match the ID pattern returns 400 rather than an empty list, so a typo is distinguishable from no matching history.               |
| `workflowDatabaseId` | string | No       | --                 | List only executions of workflows in this database. Accepts `GLOBAL` for the shared workflow catalog.                                                                                       |
| `status`             | string | No       | --                 | List only executions with this `executionStatus` (for example `RUNNING`, `SUCCEEDED`, `FAILED`).                                                                                            |
| `excludeStatus`      | string | No       | --                 | Leave out executions of these statuses (one, or comma-separated), before the page is cut. See [Skipped trigger launches](#skipped-trigger-launches).                                        |
| `triggerType`        | string | No       | --                 | List only executions with this trigger type (`Manual`, `File-Upload`, `Upload-Session`, or a system trigger value such as `System-MyFeature`).                                              |
| `groupId`            | string | No       | --                 | List only executions in this execution group.                                                                                                                                               |
| `includeSystem`      | string | No       | see below          | `true` to include runs of system workflows, `false` to leave them out. Any other value returns 400.                                                                                         |
| `startingToken`      | string | No       | --                 | Continuation token from a previous response's `NextToken`. A token that cannot be decoded returns 400 rather than serving the first page again.                                             |

Runs of [system workflows](#system-workflow-runs) are not returned unless `includeSystem=true`. When the list is filtered to one workflow (`workflowId` with `workflowDatabaseId`, or the path form) and that workflow is a system workflow you can read, its runs are returned unless `includeSystem=false`. They are removed after the asset's candidate executions are read, so a page can come back short or empty with a `NextToken`, the same as with the other filters.

### Response

The applied lower bound is echoed back as `filterStartDate`.

```json
{
    "message": {
        "Items": [
            {
                "workflowDatabaseId": "GLOBAL",
                "workflowId": "convert-and-preview",
                "workflowExecutionId": "a1b2c3d4e5f60718293a4b5c6d7e8f90",
                "executionStatus": "SUCCEEDED",
                "startDate": "2026-03-15T10:30:00Z",
                "stopDate": "2026-03-15T10:32:15Z",
                "executionStartDate": "2026-03-15T10:30:00Z",
                "executionStopDate": "2026-03-15T10:32:15Z",
                "triggerType": "Manual",
                "triggeredByUserId": "user@example.com",
                "executionGroupId": "",
                "inputAssetFileKey": "/models/building.fbx",
                "databaseId": "my-database",
                "assetId": "building-01",
                "executionError": "",
                "executionLog": "",
                "isSystem": false,
                "outputTypes": ["File"]
            }
        ],
        "filterStartDate": "2025-12-15T10:30:00Z",
        "includeSystem": false
    }
}
```

`includeSystem` in the response says whether the page includes system workflow runs, and each row's `isSystem` marks one.

Each row carries `outputTypes`, the subset of `["File", "Metadata", "Result"]` the run produced — the
same field the global list reports, read from the execution's configuration record. It is `[]` for a
run that produced none and for a run recorded before the field existed.

Each row's `executionLog` is a shortened copy of the stored log: at most the newest 16 KB, led by a
line giving the number of earlier events left out when the stored log is longer. The whole stored log
(up to 256 KB) is returned by [Get execution logs](#get-execution-logs).

One request lists the asset's most recent executions across both directions. `pageSize` is honoured and is capped at 200, because each listed execution costs a record read and a permission check — ask for fewer and you get fewer; ask for more and you get 200. `NextToken` is present when that cap was reached with older executions still available — page with `startingToken` until the token is absent. A run that only wrote into the asset carries no input file, so its `inputAssetFileKey` is empty.

:::note

### The `QUEUED` status

With `app.workflows.executionQueue.enabled` on, a launch over the run limit is accepted (`200`) and the execution is recorded with `executionStatus` `QUEUED`. A queued execution has an empty `workflow_execution_arn`, a `queuedAt` time and no pipeline running; `executionStartDate` is the time it was queued, and `runStartDate` is set when it starts and the status becomes `RUNNING`. `QUEUED` is not a final status: do not stop polling on it. A queued execution still holds the concurrency lock its launch took, so a conflicting launch is refused as before. Abort removes a queued execution from the queue and ends it `ABORTED`; it never starts. A queued execution older than `maxQueueWaitHours` ends `TIMED_OUT`. When a lane's queue is full, a launch answers `429` with the body `{"message": "The workflow execution queue is full. Try again later.", "code": "WORKFLOW_EXECUTION_QUEUE_FULL"}`, and nothing is recorded. The error code is stable: a client tells a full queue from throttling by it and should not retry at once. When many launches race for the same queue and none gets through within about 12 seconds, a launch answers `503` with `{"message": "The workflow execution queue is busy. Try again.", "code": "WORKFLOW_EXECUTION_QUEUE_BUSY"}` and nothing is recorded; the queue has room, so retry the launch. While an execution is `QUEUED`, the details view shows every pipeline execution `NEW` with no start date (also for a run queued by an earlier release, which stored its first step `RUNNING`); the first one becomes `RUNNING` when the run starts. With the queue off, a launch is never queued, but an execution queued before the queue was turned off stays `QUEUED` (nothing starts it) until it is aborted, or until the queue is turned on again. A `QUEUED` execution cannot be permanently deleted: abort it first (`400`).

All executions are returned, both completed and running. Completed executions use the stored `startDate`, `stopDate`, and `executionStatus`; executions without a stored stop date are refreshed from AWS Step Functions, and once found to have stopped their status and dates are persisted.
:::

### Error responses

| Status | Description                                                                                                             |
| ------ | ----------------------------------------------------------------------------------------------------------------------- |
| `400`  | Invalid path or filter parameter, or an invalid `startingToken`                                                         |
| `403`  | Not authorized. A caller without read access also gets this for a missing asset.                                        |
| `404`  | Asset not found, for a caller who may read the asset's archived record (for example an admin or a database-admin role). |
| `500`  | Internal server error                                                                                                   |

---

## List all executions (global)

Lists executions across all assets, not scoped to one asset. Results are permission-filtered: an execution is visible when the caller has `GET` on its workflow, `GET` on **every** asset the run read — each input file's asset plus each asset named as a metadata source — since the list and the details endpoint return the metadata of all of them, **and** `GET` on the asset the run wrote to whenever the run wrote to one. The output asset carries the check on the same footing as the assets the run read, and independently of them: the list and the details endpoint return that asset's identity, the inventory of files written into it, the metadata produced against it, and the pipelines' results text. A results-only run writes to no asset and reads none, so workflow `GET` is its whole gate.

An asset that has been permanently deleted is authorized on the database it lived in, under the same action. Deleting an asset does not delete the executions that ran against it, and a database is never removed — deleting one archives the record — so the history of a deleted asset stays reachable by whoever can read that database. An **archived** asset is not affected: its record is retained, so it is still authorized on its own attributes and any asset-level constraint on it still applies.

The list shows recent executions by default — those started within the last 90 days. Supply `filterStartDate` (and optionally `filterEndDate`) to query an explicit date range. The applied window is echoed back as `filterStartDate` (and `filterEndDate` when supplied).

```
GET /workflows/executions
```

### Query parameters

| Parameter                     | Type    | Required | Description                                                                                                                                                                        |
| ----------------------------- | ------- | -------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `maxItems` / `pageSize`       | integer | No       | Rows per page, default 50. Clamped to a maximum of 100 — a larger request is served a 100-row page rather than rejected; the remainder is reached through `NextToken`.             |
| `startingToken` / `NextToken` | string  | No       | Continuation token from a previous response. Either name is accepted. A token that cannot be decoded returns 400 rather than serving the first page again.                         |
| `filterStartDate`             | string  | No       | UTC lower bound on execution start date, as `YYYY-MM-DDTHH:MM:SSZ`; only executions started on or after this date are listed. Any other form returns 400. Defaults to 90 days ago. |
| `filterEndDate`               | string  | No       | UTC upper bound on execution start date, as `YYYY-MM-DDTHH:MM:SSZ`; only executions started on or before this date are listed. Any other form returns 400.                         |
| `workflowId`                  | string  | No       | Filter by workflow id.                                                                                                                                                             |
| `workflowDatabaseId`          | string  | No       | Filter by workflow database id.                                                                                                                                                    |
| `status`                      | string  | No       | Filter by execution status.                                                                                                                                                        |
| `excludeStatus`               | string  | No       | Leave out executions of these statuses (one, or comma-separated), before the page is cut. See [Skipped trigger launches](#skipped-trigger-launches).                               |
| `triggerType`                 | string  | No       | Filter by trigger type (`Manual`, `File-Upload`, `Upload-Session`, or a system trigger value such as `System-MyFeature`).                                                          |
| `groupId`                     | string  | No       | Filter by execution group id.                                                                                                                                                      |
| `triggeredByUserId`           | string  | No       | Filter by the user who triggered the execution.                                                                                                                                    |
| `includeSystem`               | string  | No       | `true` to include runs of system workflows, `false` to leave them out. Any other value returns 400. See [System workflow runs](#system-workflow-runs).                             |

### Response

```json
{
    "message": {
        "Items": [
            {
                "workflowExecutionId": "a1b2c3d4e5f60718293a4b5c6d7e8f90",
                "workflowId": "convert-and-preview",
                "workflowDatabaseId": "GLOBAL",
                "executionStatus": "SUCCEEDED",
                "executionStartDate": "2026-03-15T10:30:00Z",
                "executionStopDate": "2026-03-15T10:32:15Z",
                "triggerType": "Manual",
                "triggeredByUserId": "user@example.com",
                "executionGroupId": "",
                "isSystem": false,
                "outputLocationType": "asset",
                "outputAssetId": "x1a2b3c4-d5e6-7890",
                "outputDatabaseId": "my-database",
                "outputTypes": ["File", "Metadata"]
            }
        ],
        "filterStartDate": "2025-12-15T10:30:00Z",
        "includeSystem": false,
        "NextToken": "…"
    }
}
```

### System workflow runs

A run launched from a system workflow (one registered with `isSystem: true`, see [System pipelines](../concepts/pipelines-and-workflows.md#system-pipelines)) is recorded with `isSystem: true`. Both execution lists leave these runs out by default, so the lists show the runs users start:

-   `includeSystem=true` returns them, each row marked `isSystem: true`.
-   When the list is filtered to one workflow (`workflowId` with `workflowDatabaseId`) and that workflow is a system workflow you can read, its runs are returned by default; `includeSystem=false` still leaves them out.
-   The response's `includeSystem` reports which applied.

A run recorded before this field existed reads `isSystem: false` and is always listed. The setting only chooses which rows a page includes: every listed row still passes the same permission check, and the details, logs and abort routes are unchanged. Hidden rows count toward the page's work like rows other filters remove, and a continuation token resumes after the last row read either way.

Each row reports the run's output target: `outputLocationType` (`asset`, or `none` for a results-only
execution that writes no files), and `outputAssetId` / `outputDatabaseId` naming the destination. These
are empty strings for a results-only run. They are read from the execution's configuration record,
which the endpoint loads at most once per listed row and shares with the output-asset visibility check,
so reporting them costs no extra lookup.

Each row also carries `outputTypes`, the subset of `["File", "Metadata", "Result"]` the run produced
(in File → Metadata → Result order), read from that same configuration record. It is `[]` for a run
that produced none and for a legacy run whose configuration record predates the attribute (there is no
migration). No output content appears on the list — read a run's files with
[Page execution detail files](#page-execution-detail-files), its result text with
[Get execution results](#get-execution-results), and its metadata with
[Read a metadata collection by page](#read-a-metadata-collection-by-page).

:::note[A short page is a stated bound, not an absence of matches]
Both the equality filters and the per-execution visibility check drop rows after a query's limit is spent, so the endpoint walks its query — repeating from its own continuation — until the page is full or the index is exhausted. A walk spanning several queries can return slightly more rows than `pageSize`.

Two bounds can stop the walk before the page fills, and each names itself in the `warnings` array:

-   **Distinct assets resolved for permission checks (at most 500 per page).** Deciding whether a row is visible means resolving every asset the run read and the asset it wrote to. A page that reaches the bound withholds the executions it did not evaluate rather than listing them unchecked.
-   **The per-request work budget.** A narrow filter, or a narrowly scoped caller, can leave the walk reading many rows for few visible ones. The budget ends the request with what it has rather than letting it run into the API Gateway integration timeout, which would discard the whole response.

A listing scoped to one workflow (`workflowId` with `workflowDatabaseId`) or to one execution group (`groupId`) reads that scope's own index, so only the wanted executions are examined and the work budget is not expected to fire; the by-date walk serves every other combination, and each of its queries evaluates up to 500 rows before the filters and the visibility check are applied rather than one page's worth, so a filter, or a role, that admits few executions still fills a page in a handful of queries. Withheld rows are deferred, not lost: a `NextToken` accompanies the warning whenever the walk can continue, and the next request starts with a fresh budget and resolves its own entities. Narrow the filters to reach them in fewer pages. When both bounds fire, the distinct-asset entry is reported first.
:::

### Error responses

| Status | Description                                                            |
| ------ | ---------------------------------------------------------------------- |
| `400`  | A filter or pagination parameter is invalid, including `startingToken` |
| `403`  | Not authorized                                                         |
| `500`  | Internal server error                                                  |

---

## Workflow execution queue status

`GET /workflows/executions/queue`

The aggregate figures of the workflow execution queue (`app.workflows.executionQueue`), one entry per lane (`user` and `system`). No execution, workflow or asset is named, so the answer reveals nothing about runs the caller cannot read. The figures are advisory: the queue decides every launch.

```json
{
    "message": {
        "enabled": true,
        "fairness": "perAsset",
        "maxQueueWaitHours": 24,
        "lanes": [
            {
                "lane": "user",
                "inFlight": 5,
                "queued": 7,
                "oldestQueuedAgeSeconds": 42,
                "maxInFlight": 5,
                "maxQueued": 5000
            },
            {
                "lane": "system",
                "inFlight": 0,
                "queued": 0,
                "oldestQueuedAgeSeconds": 0,
                "maxInFlight": 25,
                "maxQueued": 5000
            }
        ]
    }
}
```

With the queue off the answer is `{"enabled": false, "lanes": []}`. `maxInFlight` 0 is unlimited. A caller the route is not granted to gets `403`; a queue read that fails gets `503` with a generic message. The shipped global roles (administrator and global read-only) can read it. The database-scoped permission templates (database admin, database user, database read-only) deny it, because the figures cover every database; grant it to such a role with an API route constraint on `/workflows/executions/queue`.

## Execution identifiers

Every route that takes an `executionId` path parameter accepts the identifier in either shape an execution can carry:

| Shape             | Example                                | Notes                                                                                       |
| ----------------- | -------------------------------------- | ------------------------------------------------------------------------------------------- |
| Undashed 32-hex   | `b9a3aba3c092475f978ad39e5d5a2657`     | The identifier VAMS generates. Lowercase only.                                              |
| Dashed 8-4-4-4-12 | `b9a3aba3-c092-475f-978a-d39e5d5a2657` | The name AWS Step Functions assigns when an execution is started unnamed. Case-insensitive. |

The undashed form is lowercase-only because it is compared as an exact Amazon DynamoDB key, so an uppercase variant matches no record. Anything else is rejected with `400`. The same rule applies to a pipeline-execution identifier and to the `groupId` used for a group abort.

## Abort a workflow execution

Aborts a running workflow execution. Any still-running inner pipeline executions are stopped first, then the outer Step Functions execution is stopped. The execution's individual pipeline records that had not yet finished are marked `ABORTED`, and the overall execution status is set to `ABORTED`.

```
DELETE /workflows/executions/{executionId}
```

The route is keyed on the execution identifier because an execution may span input files across multiple assets.

An execution that is already stopped can be aborted too. An execution stopped outside VAMS (a direct AWS Step Functions stop) ends only the outer state machine: the first executions list or details read after the stop marks its unfinished pipeline records with the observed status (`ABORTED`, or `TIMED_OUT` for a timed-out run) but stops none of the sub-processes those pipelines registered, such as AWS Batch or AWS Deadline Cloud jobs. Aborting the execution stops them, along with those of pipelines an earlier abort marked `ABORTED`; pipelines that finished on their own (`SUCCEEDED` or `FAILED`) are left alone. The web execution detail page shows a note with an **Abort** button while a stopped run still has a sub-process running.

### Path parameters

| Parameter     | Type   | Required | Description                          |
| ------------- | ------ | -------- | ------------------------------------ |
| `executionId` | string | Yes      | Identifier of the execution to abort |

### Query parameters

| Parameter | Type   | Required | Description                                                                                                                                                                          |
| --------- | ------ | -------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `groupId` | string | No       | When set, abort every active execution in this group (the path `executionId` is ignored). Group members the caller is not authorized on are skipped and counted, not reported by id. |

### Response

Aborting a single execution returns:

```json
{
    "message": "Execution aborted"
}
```

Aborting a `QUEUED` execution removes it from the queue, so it never starts, and answers `Execution aborted`. When the abort arrives while the queue is starting that execution, the abort is recorded and the execution is stopped as soon as it has started, and the call still answers `Execution aborted`.

The message is `Execution aborted` when the call stopped a running execution, also when another writer, such as the AWS Step Functions status change for the call's own stop, recorded `ABORTED` first. An execution that was not running keeps its status, and the call still returns `200` with a message that names that status. This covers an execution that had already finished (`SUCCEEDED`, `FAILED`, `ABORTED`, or `TIMED_OUT`) and one that finished on its own (`SUCCEEDED`, `FAILED`, or `TIMED_OUT`) while the abort ran. The status is `unknown` when the execution's record is gone:

```json
{
    "message": "Execution was not running (status SUCCEEDED), so it was not aborted."
}
```

When the abort of an execution that was not running still sent a stop request to a sub-process of a pipeline that did not finish on its own, as described above, the message adds `The sub-processes of its pipelines that did not finish on their own were sent a stop request.` The sentence is absent when no stop request went out, for example when those pipelines registered no sub-process or only ones VAMS cannot stop.

A single-execution abort may include a `warnings` array when a best-effort inner sub-process abort failed, and a `notAbortable` array when a registered sub-process is of a type VAMS cannot stop (an externally owned pipeline's own compute, say). Each `notAbortable` entry is \{`resourceType`, `label`, `stageName`, `locator`\}, listed once per registered locator; `locator` is the registered id, or the final segment of a registered ARN (never the ARN itself). The sub-process is left running and its `warnings` sentence says so as well. Every sub-process `warnings` sentence names a sub-process the same way, by its registered id or the final segment of its registered ARN. `warnings` also carries a sentence when the outer Step Functions execution could not be confirmed stopped (the stop failed and Step Functions still reports it running, or could not be asked): the execution keeps its [concurrency locks](#concurrency-restriction) until it ends, and repeating the abort retries the stop. Both arrays are absent from a clean abort.

```json
{
    "message": "Execution aborted",
    "warnings": [
        "Sub-process of type 'slurmJob' (slurm-00001) could not be aborted: VAMS cannot stop this resource type; it may still be running."
    ],
    "notAbortable": [
        {
            "resourceType": "slurmJob",
            "label": "Mock Slurm job",
            "stageName": "MockTrain",
            "locator": "slurm-00001"
        }
    ]
}
```

When `groupId` is supplied, every active execution in the group is aborted and the response reports each member's outcome. If a member's sub-process abort is incomplete, the group abort response also includes a top-level `warnings` array; each warning is prefixed with that member's execution id (issue #445). When a member registered a sub-process of a type VAMS cannot stop, the response also includes a top-level `notAbortable` array: that member's own `notAbortable` entries, each with an added `executionId` naming the member. Both arrays are absent when every member stopped cleanly:

```json
{
    "message": {
        "groupId": "nightly-batch-2026-07",
        "results": [
            { "executionId": "a1b2c3d4e5f60718293a4b5c6d7e8f90", "status": "aborted" },
            { "executionId": "b2c3d4e5f6a789011a2b3c4d5e6f7081", "status": "skipped-terminal" }
        ],
        "skippedInaccessibleCount": 1,
        "moreRemaining": true
    },
    "warnings": [
        "a1b2c3d4e5f60718293a4b5c6d7e8f90: Sub-process of type 'slurmJob' (slurm-00042) could not be aborted: VAMS cannot stop this resource type; it may still be running."
    ],
    "notAbortable": [
        {
            "executionId": "a1b2c3d4e5f60718293a4b5c6d7e8f90",
            "resourceType": "slurmJob",
            "label": "Cluster training job",
            "stageName": "Train",
            "locator": "slurm-00042"
        }
    ]
}
```

`skippedInaccessibleCount` (members the caller is not authorized on, counted but not identified) and `moreRemaining` (more active authorized members remain beyond this request's cap of 200 runs or about 18 seconds, whichever comes first — re-invoke to continue) are present only when non-zero/applicable.

:::note[Authorization]
Aborting an execution requires `GET` permission on the execution's workflow, `POST` permission on every asset the run read **and** on the asset it wrote to whenever the run wrote to one, and `GET` on every database whose metadata the run captured. Because the abort does not modify the workflow definition, only read access to the workflow is required; because it changes the run's effect on the processed assets, write (`POST`) access to those assets is required — the output asset included, since aborting the run changes what ends up written into it.
:::

### Error responses

| Status | Description                                                                                             |
| ------ | ------------------------------------------------------------------------------------------------------- |
| `400`  | Invalid or missing `executionId`, or the execution is `SKIPPED` (nothing to abort; after authorization) |
| `403`  | Not authorized (API, workflow, an asset the run touched, or a captured metadata-source database)        |
| `404`  | Execution not found, or no executions found for the supplied `groupId`                                  |
| `429`  | Throttling -- too many requests                                                                         |
| `500`  | Internal server error                                                                                   |

---

## Re-run an execution

Reconstructs the execute request from an execution's stored records and launches a new execution (new `executionId`). The caller must be able to view the original execution; the re-launch re-validates permissions against every referenced asset, workflow, and pipeline.

A re-run reproduces the original request exactly, with input file versions resolved as described below. When a configuration value was too large to record in full on the original run — a pipeline step's template tag values, the custom configuration body of a template-less step, or the execution's metadata source asset list — the reconstruction returns `400` rather than launching a run that differs from the original. Start a new execution supplying those values.

A `SKIPPED` record that holds more than one input file cannot be re-run on a workflow that takes one input file per execution (`inputFileArity` `one`, the default): the request returns `400` naming the number of files and launches nothing. Run the workflow on the files one at a time (see [Skipped trigger launches](#skipped-trigger-launches)).

Input file versions: for each input file, a re-run reuses the version recorded as pinned at launch; otherwise it reads the file's current version. A version is pinned only when the caller chose it: a `versionId` named in an execute request through the API or the CLI, or a version picked in the web: an older version chosen in the execute wizard, or a file run from the file manager while an asset version is browsed, even when that version is still the current one. A web launch from the current asset view and a launch by a `fileUpload` trigger are not pinned (the trigger's run still reads the uploaded version), so their re-runs read the current version. Executions recorded before version 2.7.0 carry no pinned record, so their re-runs read the current version. A pinned version that has since been deleted is refused the same way as an execute request naming that version.

A system pipeline run (a `triggerType` that starts with `System-`, started by VAMS for a system feature) cannot be re-run: the request returns `400` and launches nothing. Start the operation again from the feature that created it.

```
POST /workflows/executions/{executionId}/rerun
```

### Path parameters

| Parameter     | Type   | Required | Description                           |
| ------------- | ------ | -------- | ------------------------------------- |
| `executionId` | string | Yes      | Identifier of the execution to re-run |

### Request body

| Field              | Type   | Required | Description                                                                                                        |
| ------------------ | ------ | -------- | ------------------------------------------------------------------------------------------------------------------ |
| `executionGroupId` | string | No       | Group id to assign to the new execution, 3-63 characters of letters, numbers, `-` and `_`. Omit to leave it unset. |

### Response

The response of the launch itself, in the same shape as [Execute a workflow](#execute-a-workflow) — the new `executionId`, the `executionGroupId` when one is set, and any launch `warnings`.

:::note[Authorization]
A re-run requires that the caller can view the original execution (`GET` on its workflow, on every asset it read, and on the asset it wrote to) **and** hold API access to the workflow's execute route. The launch then runs the full execute authorization again as the calling user, so a re-run never exceeds what a direct execute would grant — including the caller's real MFA state.
:::

### Error responses

| Status | Description                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                   |
| ------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `400`  | Invalid `executionId` or `executionGroupId`, a system pipeline run, a stored configuration value too large to reproduce exactly, a `SKIPPED` record holding more input files than its single-file workflow takes, or the reconstructed execution failed validation; or an input file's asset is quarantined without an exception and the deployment sets `app.compliance.quarantineBlocksDownload` (`message` "Asset is quarantined and its files cannot be used as workflow input", as on the execute route) |
| `403`  | Not authorized (API, the execute route, workflow, an asset, or a referenced pipeline)                                                                                                                                                                                                                                                                                                                                                                                                                         |
| `404`  | Execution not found, or the workflow or an asset the reconstruction references is gone                                                                                                                                                                                                                                                                                                                                                                                                                        |
| `429`  | Throttling -- too many requests                                                                                                                                                                                                                                                                                                                                                                                                                                                                               |
| `500`  | Internal server error, or re-run is unavailable in this deployment                                                                                                                                                                                                                                                                                                                                                                                                                                            |

---

## Permanently delete an execution

Removes only the DynamoDB records for an execution across all sub-tables. It does not touch the Step Functions execution history. The execution must not be in progress (abort it first). This is an admin-only action.

```
DELETE /workflows/executions/{executionId}/permanent
```

### Path parameters

| Parameter     | Type   | Required | Description                                       |
| ------------- | ------ | -------- | ------------------------------------------------- |
| `executionId` | string | Yes      | Identifier of the execution to permanently delete |

### Request body

| Field           | Type    | Required | Description                                       |
| --------------- | ------- | -------- | ------------------------------------------------- |
| `confirmDelete` | boolean | Yes      | Must be `true` to permanently delete the records. |

### Response

```json
{
    "message": "Execution records permanently deleted"
}
```

:::note[Authorization]
A permanent delete is authorized like an abort: `GET` on the execution's workflow, `POST` on every asset the run read and on the asset it wrote to, and `GET` on every database whose metadata it captured. It is irreversible — after it, the execution's own records no longer evidence what the run did.
:::

### Error responses

| Status | Description                                                                                      |
| ------ | ------------------------------------------------------------------------------------------------ |
| `400`  | Invalid `executionId`, missing `confirmDelete`, or the execution is in progress                  |
| `403`  | Not authorized (API, workflow, an asset the run touched, or a captured metadata-source database) |
| `404`  | Execution not found                                                                              |
| `500`  | Internal server error                                                                            |

---

## Get execution details

Returns the full detail and input/output traceability for a single execution, including the underlying pipelines (with status, timing, and each pipeline's resolved configuration), input files, input metadata, input configurations, the execution's output target, and a listing of all outputs (files, metadata, and results). Input metadata arrives in two collections: asset and file metadata under `inputMetadata`, and database metadata under `inputDatabaseMetadata`, which belongs to no asset. Every input-metadata row carries the `pipelineId` of the pipeline that read the entity, and every output file/metadata entry the `pipelineId` of the pipeline that produced it. Pipeline names and descriptions are resolved from the pipeline definitions, and the workflow description from the workflow definition. Every pipeline entry lists the log sources known for that step in `availableLogs`, and with `includeSubExecutions=true` also its registered sub-processes with per-stage status in `subExecutions`. Large collections are bounded and any partial section is named in `truncatedCollections`.

```
GET /workflows/executions/{executionId}/details
```

The route is keyed on the execution identifier because an execution may span input files across multiple assets.

While output files over 1 GiB are still being copied into the asset, the execution stays `RUNNING` and the response adds `executionPhase: "INGESTING_OUTPUTS"` and `outputIngestion`. Both fields are absent for every other execution.

| `outputIngestion` field | Type    | Description                                                          |
| ----------------------- | ------- | -------------------------------------------------------------------- |
| `filesTotal`            | number  | Output files over 1 GiB the execution is copying.                    |
| `filesDone`             | number  | Of those, the files whose copy has ended (landed or failed).         |
| `bytesTotal`            | number  | Total size of those files.                                           |
| `bytesDone`             | number  | Size of the files that have landed.                                  |
| `files`                 | array   | One entry per copy, sorted by `relativeKey`, at most 100. See below. |
| `filesTruncated`        | boolean | `true` when the execution has more copies than `files` lists.        |

Each `files` entry has `relativeKey`, `status` (`QUEUED`, `RUNNING`, `SUCCEEDED`, `FAILED` or `CANCELLED`), `bytesTotal`, `partsTotal`, `partsDone` and `error`. `error` is a generic reason, set only for a `FAILED` or `CANCELLED` copy, and empty otherwise. The entries are display progress read from an eventually consistent index, so a copy can show its previous status for a moment.

Once such a file has landed, its `outputs.files` row carries `ingestionStatus: "SUCCEEDED"`. A file whose copy failed is left out of `outputs.files`, and `executionError` names it.

### Path parameters

| Parameter     | Type   | Required | Description          |
| ------------- | ------ | -------- | -------------------- |
| `executionId` | string | Yes      | Execution identifier |

### Query parameters

| Parameter              | Type   | Required | Default | Description                                                                                                                                                                                                                                                               |
| ---------------------- | ------ | -------- | ------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `includeSubExecutions` | string | No       | `false` | `true` adds `subExecutions`, `subExecutionsTruncated`, and `subExecutionWarnings` to every pipeline entry — each registered sub-process with its stage status derived from the sub-state-machine definition and execution history. Any other value is rejected with `400` |

### Response

```json
{
    "message": {
        "workflowExecutionId": "a1b2c3d4e5f60718293a4b5c6d7e8f90",
        "workflowId": "convert-and-preview",
        "workflowDatabaseId": "GLOBAL",
        "workflowName": "Convert and preview",
        "workflowDescription": "Convert 3D files and generate preview thumbnails",
        "workflowVersion": 3,
        "workflowVersionCurrent": true,
        "workflowSystemConfig": {
            "inputFileArity": "one",
            "outputTarget": { "locationType": "asset", "allowOverride": false }
        },
        "executionStatus": "SUCCEEDED",
        "executionStartDate": "2026-06-16T00:00:00Z",
        "executionStopDate": "2026-06-16T00:05:00Z",
        "triggerType": "Manual",
        "triggeredByUserId": "user@example.com",
        "executionError": "",
        "outputLocationType": "asset",
        "outputDatabaseId": "my-database",
        "outputAssetId": "a1b2c3",
        "outputFileBaseExecutionPathExtension": "/",
        "metadataSourceDatabaseId": "",
        "metadataSourceDatabases": ["my-database", "reference"],
        "metadataSourceAssets": [{ "databaseId": "reference", "assetId": "site-survey" }],
        "pipelines": [
            {
                "pipelineId": "3d-conversion-pipeline",
                "pipelineDatabaseId": "GLOBAL",
                "pipelineExecutionId": "b7c1d2e3f405162738495a6b7c8d9e0f",
                "name": "Convert to glTF",
                "description": "Converts 3D files to glTF",
                "pipelineType": "conversion",
                "pipelineExecutionType": "Lambda",
                "endStatePipeline": true,
                "executionStatus": "SUCCEEDED",
                "executionStartDate": "2026-06-16T00:00:05Z",
                "executionStopDate": "2026-06-16T00:04:50Z",
                "renderedConfig": "{\"outputFormat\": \"gltf\", \"assetId\": \"{{firstAssetFileAssetId}}\"}",
                "renderedConfigTruncated": false,
                "renderedConfigLocation": {
                    "bucket": "vams-execution-run-bucket",
                    "key": "executions/a1b2c3d4e5f60718293a4b5c6d7e8f90/input/1/config.json",
                    "bucketId": "5f0c7e9a-2b1d-4c3e-8f6a-9d0b1c2e3f4a",
                    "relativeKey": "executions/a1b2c3d4e5f60718293a4b5c6d7e8f90/input/1/config.json"
                },
                "templateId": "high-quality",
                "templateTags": [{ "key": "scale", "value": "1.0" }],
                "customTemplateOverrideUsed": false,
                "configFormat": "json",
                "effectiveSystemConfig": {
                    "inputFileArity": "one",
                    "inputFileFilters": { "allow": ["*.fbx"], "exclude": [] }
                },
                "templateOverrides": {},
                "availableLogs": [
                    {
                        "logId": "3f9a0c1d2e4b5a67",
                        "kind": "invocation",
                        "label": "vams-open-pipeline",
                        "sourceType": "lambda",
                        "stageName": "",
                        "logGroupName": "/aws/lambda/vams-open-pipeline",
                        "logStreamName": "",
                        "logStreamPrefix": ""
                    },
                    {
                        "logId": "9b8c7d6e5f4a3b21",
                        "kind": "registered",
                        "label": "Preview3dThumbnailBatchJob container",
                        "sourceType": "batch",
                        "stageName": "Preview3dThumbnailBatchJob",
                        "logGroupName": "/aws/batch/job",
                        "logStreamName": "",
                        "logStreamPrefix": "vams-thumbnail-a1b2c3d4e5/default/"
                    }
                ]
            }
        ],
        "inputFiles": [
            {
                "databaseId": "my-database",
                "assetId": "a1b2c3",
                "inputAssetFileKey": "/models/building.fbx",
                "versionId": "PvT3.K9mZ0xq1aBcd2EfGhI"
            }
        ],
        "inputMetadata": [
            {
                "pipelineId": "convert-to-glb",
                "databaseId": "my-database",
                "assetId": "a1b2c3",
                "filePath": "/",
                "scope": "asset",
                "metadata": { "site": "north" },
                "attributes": {},
                "expanded": false
            },
            {
                "pipelineId": "convert-to-glb",
                "databaseId": "my-database",
                "assetId": "a1b2c3",
                "filePath": "/scans/pump.e57",
                "scope": "asset",
                "metadata": { "captured": "2026-05-01" },
                "attributes": { "sensor": "faro" },
                "expanded": false
            }
        ],
        "inputDatabaseMetadata": [
            {
                "pipelineId": "convert-to-glb",
                "databaseId": "my-database",
                "assetId": "",
                "filePath": "/",
                "scope": "database",
                "metadata": { "program": "apollo" },
                "attributes": {},
                "expanded": false
            },
            {
                "pipelineId": "generate-preview",
                "databaseId": "my-database",
                "assetId": "",
                "filePath": "/",
                "scope": "database",
                "metadata": { "program": "apollo" }
            },
            {
                "pipelineId": "convert-to-glb",
                "databaseId": "reference",
                "assetId": "",
                "filePath": "/",
                "scope": "database",
                "metadata": { "classification": "internal" }
            },
            {
                "pipelineId": "generate-preview",
                "databaseId": "reference",
                "assetId": "",
                "filePath": "/",
                "scope": "database",
                "metadata": { "classification": "internal" }
            }
        ],
        "inputConfigurations": [
            {
                "pipelineId": "3d-conversion-pipeline",
                "inputConfigurationTruncated": false
            }
        ],
        "outputs": {
            "files": [
                {
                    "relativeFilePath": "models/building.gltf",
                    "fileType": "file",
                    "fileSize": 20480,
                    "contentType": "model/gltf-binary",
                    "assetId": "a1b2c3",
                    "databaseId": "my-database",
                    "assetFileVersionId": "PvT3.K9mZ0xq1aBcd2EfGhI"
                }
            ],
            "metadata": [],
            "results": [
                {
                    "relativeFilePath": "/models/building.report.json",
                    "resultsContent": "{\"triangles\": 18204, \"status\": \"ok\"}",
                    "resultsContentTruncated": false
                }
            ]
        },
        "truncatedCollections": []
    }
}
```

:::note[Running executions and per-pipeline status]
The details endpoint works for both running and completed executions. The top-level `executionStatus` reflects the live state: `RUNNING` while the workflow is in progress, then a terminal status (`SUCCEEDED`, `FAILED`, `ABORTED`, `TIMED_OUT`) when it finishes; a non-terminal record is reconciled against AWS Step Functions on read so a stopped run never remains `RUNNING`.

Each entry in `pipelines[]` carries its own `executionStatus` that advances through the workflow: a pipeline is `NEW` (queued) until it starts, `RUNNING` while it executes, and `SUCCEEDED`/`FAILED` when it finishes. This lets a client show which pipeline of the workflow is currently running. Outputs appear as each pipeline completes.

Each entry also carries `pipelineType`, which reports the referenced pipeline's free-text `category` label (empty when the pipeline sets no category, or when its definition no longer exists). It is a display label, not an enumerated value. `pipelineExecutionType` carries the pipeline's execution type (`Lambda`, `SQS`, `EventBridge`, or `DeadlineCloud`).
:::

:::note[Settings as-run versus settings as they stand]
Two settings blocks in the response describe different points in time, so a view showing both must label them apart.

`pipelines[].effectiveSystemConfig` is the resolved `systemConfig` **that step ran under** — the pipeline's own block with the chosen template's `overrides` applied — captured when the execution launched. `pipelines[].templateOverrides` reports those overrides alone, so a reader can see what the template changed. Both are empty objects when a step's settings were not captured.

`workflowSystemConfig` is the workflow's `systemConfig` **as it stands now**, read from the workflow definition rather than snapshotted, so it reflects any edit made since the run. It is the outer gate of the workflow → pipeline → template chain.

`workflowVersion` is the published workflow state machine version the execution started on, and `workflowVersionCurrent` is `true` while the workflow still runs that version and `false` once its state machine has been redeployed since the run. A save from the workflow builder always redeploys it, as does an API or CLI update that supplies the step list (`specifiedPipelines`); a change to a setting one of its pipelines contributes to the state machine (execution type, target, callback mode, timeouts, Deadline Cloud job settings) redeploys it too. Running the workflow again then runs the newer definition. The flag does not track `workflowSystemConfig` or the pipeline names and descriptions: they are read live and can change without a redeploy, so they may differ from what the run used whatever the flag says. Each step's `effectiveSystemConfig` is the snapshot it ran under. Both fields are `null` for an execution started before versions were recorded, and `workflowVersionCurrent` is also `null` when the workflow no longer records a current version (for example, the workflow was deleted).
:::

:::note[Traceability, not internals]
The response is scoped to input/output traceability. Internal details — Step Functions and resource ARNs, temporary and auxiliary S3 input/output locations, and credential-vending fields — are intentionally omitted. `availableLogs` names log groups and log-stream prefixes, which embed function and job-definition names, but never ARNs. Output file size and content type are included when still available; a lifecycle policy may expire temporary output files, in which case only the relative path and type are returned.

The `outputs` collections list what the execution wrote to its output **asset**. Files a pipeline writes to the **auxiliary** location are not recorded and are absent from the response, including special preview-file locations — they are working and viewer-support files rather than tracked asset outputs.

Each input file carries the concrete S3 `versionId` the run read, resolved when the execution launched — the exact version processed. It is empty for folder or whole-asset selections, which have no single version.

Input metadata is attributed **per pipeline**. A workflow's pipelines do not read the same entities — each receives the subset of input files passing its own `inputFileFilters`, and an `inputFileArity` `none` pipeline receives no files at all — so each row records the entity together with the `pipelineId` that read it. The same entity therefore appears once per pipeline that read it, and those rows are distinct facts rather than one row repeated: they answer which metadata went into which step.

Which pipeline a row belongs to follows from what that pipeline reads:

-   A **file's** metadata belongs only to the pipeline that received that file.
-   An **asset's** own metadata (the `/` row) belongs to a pipeline that received at least one file from that asset, or to every pipeline when the asset is a named metadata source. A file-less pipeline reads the first asset group of the run's metadata, so that group's asset row is recorded for it.
-   A **database's** metadata belongs to every pipeline of the run. Database metadata describes an entity rather than a file selection, and every step is handed the run's whole set of databases, so a three-pipeline run returns each database row three times — identical but for the `pipelineId`.

The metadata sources of the run are reported alongside its inputs. `metadataSourceDatabases` lists every database whose metadata the run captured, matching the rows in `inputDatabaseMetadata`, and `metadataSourceAssets` lists the assets named purely as metadata sources. `metadataSourceDatabaseId` is the single database a run with no input files named; it is empty for a run whose databases came from its input files. Viewing an execution requires `GET` permission on every database in `metadataSourceDatabases`, so the databases reported are exactly those access to this view required. See [Metadata inputs](#metadata-inputs).

For executions whose output target is an asset, each output file carries the target asset identity — `assetId` and `databaseId` — derived from the execution's output target. `assetFileVersionId` is also added, identifying the specific S3 file version the execution wrote in the output asset. `s3VersionId` is the version of the object as the execution staged it, not the version the asset holds. `assetFileVersionId` is recorded on the output row when the write-back lands the file; for a row without it (recorded before the field was written, an unversioned bucket, an output a retried attempt took over, a preview) it is read from version history when a matching record exists, and is otherwise absent.

An output file's `relativeFilePath` is relative to the output asset with no leading slash, and it reflects where the file landed — the run's output path prefix is already applied, so it always matches the write location. A file whose key has an empty segment right after the asset's folder keeps its slashes: an output written to `//x.glb` is recorded as `//x.glb`, and one written to `/x.glb` as `x.glb`. Add a leading slash to a value that has none to get the file's path in the asset.

`results` lists structured result files a pipeline emits to the execution's `results/` output folder (as opposed to asset files). Each entry carries the file's path relative to that folder (`relativeFilePath`), the file content (`resultsContent`), and `resultsContentTruncated`, which is `true` when the stored content was truncated to fit the field limit.
:::

:::note[Collection limits and truncation]
Every collection in the response is bounded so a run with a very large number of inputs or outputs still fits the AWS Lambda synchronous-response limit. Each collection is read to at most 2,000 rows and is then trimmed to at most 1,000 returned rows — `outputs.files` is the exception, bounded by the read cap and the byte budget alone.

A file counts once against those bounds whatever it carries. Its metadata and its attributes ride on one row rather than two, so granting a pipeline `fileAttributes` adds keys to existing rows instead of adding rows — the bounds are spent per entity, not per key. A file carrying attributes and no metadata still occupies one row, so a run whose pipelines read attributes alone reaches the same bound as one reading metadata alone.

`truncatedCollections` names every collection that came back partial, and is an empty array when the view is complete. The names it can contain are `inputFiles`, `inputMetadata`, `inputDatabaseMetadata`, `outputs.files`, `outputs.metadata`, `outputs.results`, and — when the step section's configuration bodies were bounded — `pipelines` and `inputConfigurations`. A collection named there holds fewer rows than the execution produced. The three metadata collections — `inputMetadata`, `inputDatabaseMetadata`, and `outputs.metadata` — are retrievable in full from [Read a metadata collection by page](#read-a-metadata-collection-by-page), one page at a time. `inputFiles` and `outputs.files` are retrievable in full from [Page execution detail files](#page-execution-detail-files). The result text of `outputs.results` pages through [Get execution results](#get-execution-results), concatenated, one page at a time.

A collection is bounded two ways, and either bound names it here: a row count, and a size budget measured over the serialized rows. The size budget is what keeps the response inside the AWS Lambda synchronous-response limit, because a metadata row carries a whole entity's captured map and a row count alone says nothing about how large each row is. An execution over many files that each carry hundreds of metadata entries therefore returns a bounded, flagged view rather than failing. When a collection reports the metadata each pipeline read, the budget is spent evenly across the pipelines, so every pipeline stays represented and no step's absence is mistaken for a step that read nothing.

Each row reports two content maps. `metadata` holds the entity's metadata, and `attributes` holds that file's attributes — kept apart because a pipeline's `metadataInputs` grants `fileMetadata` and `fileAttributes` independently, so a merged map would lose which grant delivered a value. A row whose file carries attributes but no metadata still appears, with an empty `metadata` map; asset-level and database-scope rows always report an empty `attributes` map. `expanded` is `true` for a file record that `metadataInputs.assetFileMetadata` added by expanding a whole-asset or folder selection, which the step was handed as context rather than as one of its input files, and `false` on every other row, including rows recorded before the flag existed. Comparing the two maps across a run's steps is how you confirm what each step received, since the grants are resolved per step.

`inputMetadata` and `inputDatabaseMetadata` are read together and separated afterwards by each row's `scope`. Because a row dropped at the read cap has no known scope, reaching that cap names both collections; a return trim, which runs after the split, names only the collection that was trimmed.

Both metadata collections are per pipeline, so their bounds are spent evenly across the run's pipelines rather than in collection order: each pipeline reads its own share of the 2,000-row read budget, and a return trim takes a share from each pipeline instead of a prefix. A trimmed collection therefore still holds rows for every pipeline, rather than the first pipelines' rows and none of the later ones' — which would read as those steps having taken no metadata.
:::

:::note[Sub-processes and available logs]
`pipelines[].availableLogs` lists every log source known for a step, each with a stable `logId`, so a client can offer them by name and read one at a time through [Get execution logs](#get-execution-logs) (`logId`). `kind` is `invocation` (the step's own invocation log, derived from its execution type), `registered` (a location the pipeline reported for itself while running), `subStateMachine` (the logging destination of a registered Step Functions sub-execution), or `deadlineCloudJob` (the session logs of a registered AWS Deadline Cloud job: the queue's `/aws/deadline/{farmId}/{queueId}` log group under the `session-` stream prefix, read by the exact streams of the job's sessions); `sourceType` is one of `stateMachine`, `lambda`, `batch`, `ecs`, `container`, `custom`, `deadlineCloud`; `stageName` is the sub-state-machine state the source belongs to, when the pipeline registered one (empty for a Deadline Cloud job).

With `includeSubExecutions=true`, each entry also carries `subExecutions` — one per registered sub-process — and the flags `subExecutionsTruncated` and `subExecutionWarnings`:

```json
{
    "subExecutions": [
        {
            "resourceType": "stepFunctionsExecution",
            "label": "3D thumbnail processing",
            "stageName": "",
            "abortable": true,
            "resourceName": "Preview3dThumbnailStateMachine",
            "status": "FAILED",
            "startDate": "2026-09-11T10:00:00Z",
            "stopDate": "2026-09-11T10:02:10Z",
            "error": "States.TaskFailed",
            "cause": "",
            "stageSource": "definition",
            "stagesTruncated": false,
            "historyTruncated": false,
            "stages": [
                {
                    "stageName": "ConstructPipelineTask",
                    "stateType": "Task",
                    "status": "SUCCEEDED",
                    "startDate": "2026-09-11T10:00:00Z",
                    "stopDate": "2026-09-11T10:00:04Z",
                    "error": "",
                    "cause": "",
                    "attempts": 1
                },
                {
                    "stageName": "Preview3dThumbnailBatchJob",
                    "stateType": "Task",
                    "status": "FAILED",
                    "caught": true,
                    "startDate": "2026-09-11T10:00:04Z",
                    "stopDate": "2026-09-11T10:02:05Z",
                    "error": "States.TaskFailed",
                    "cause": "Essential container in task exited",
                    "attempts": 1,
                    "batch": {
                        "jobId": "1a2b3c4d-…",
                        "logStreamName": "vams-thumbnail-a1b2c3d4e5/default/7e8f…"
                    }
                },
                {
                    "stageName": "PipelineEndTask",
                    "stateType": "Task",
                    "status": "SUCCEEDED",
                    "startDate": "2026-09-11T10:02:05Z",
                    "stopDate": "2026-09-11T10:02:09Z",
                    "error": "",
                    "cause": "",
                    "attempts": 1
                }
            ]
        }
    ],
    "subExecutionsTruncated": false,
    "subExecutionWarnings": []
}
```

Nothing about stages is stored. The stage frame is derived when the request is served: the sub-state-machine's definition gives the ordered list of states (`stageSource: "definition"`), and its execution history gives each stage's status, timing, retries (`attempts`), and error. When the definition cannot be read the first-entered order seen in the history is used (`"history"`), and when neither is readable the sub-process is reported with its summary only (`"none"`). A stage's `status` is `RUNNING`, `SUCCEEDED`, `FAILED`, `ABORTED`, `TIMED_OUT`, `NOT_STARTED` (never entered), or `UNKNOWN`; `caught: true` marks a failure the sub-process handled and continued past, which is how a failed container job usually appears — the Batch task fails, the state machine catches it and runs its end-state reporting, and the sub-execution finishes `FAILED`. A Map state reports `iterations` (\{`started`, `succeeded`, `failed`, `aborted`\}) or `distributed: true` when its children are separate executions. A Batch task whose stream could be resolved (through `batch:DescribeJobs` on the job id it submitted) carries `batch` (\{`jobId`, `logStreamName`\}), which is the exact container stream the logs route reads.

A registered AWS Deadline Cloud job (`resourceType: "deadlineCloudJob"`) has no state machine and is reported with its summary only (`stageSource: "none"`), resolved live from the farm: `resourceName` is the job's name, `status` is the job's task-run status folded onto the same vocabulary — `RUNNING` while the job is pending, scheduled, running, suspended, or being interrupted; `SUCCEEDED`; `FAILED` for a failed or not-compatible job and for a job whose creation, update, or upload failed; `ABORTED` for a cancelled job; otherwise `UNKNOWN` — `startDate` and `stopDate` are the job's start and end, `cause` is its lifecycle status message, and `deadline` (\{`farmId`, `queueId`, `jobId`\}) names the job by id alone. The job's parameters are never returned.

A registered Amazon SageMaker training job (`resourceType: "sageMakerTrainingJob"`) or pipeline execution (`resourceType: "sageMakerPipelineExecution"`) is likewise reported with its summary only, resolved live from SageMaker in the deployment's account: `status` folds `InProgress` / `Executing` and `Stopping` onto `RUNNING`, `Completed` / `Succeeded` onto `SUCCEEDED`, `Failed` onto `FAILED` and `Stopped` onto `ABORTED` (otherwise `UNKNOWN`); `resourceName` is the training job name or the pipeline execution's display name; `cause` is the failure reason; and `sageMaker` names the job (\{`trainingJobName`\}) or the execution (\{`pipelineName`, `pipelineExecutionId`\}) by name and id tail only. ARNs, hyperparameters and pipeline parameters are never returned.

Every sub-execution carries `abortable`: `true` for the types VAMS stops on abort (Step Functions executions, AWS Batch jobs, Deadline Cloud jobs, and the two SageMaker types), `false` for any other registered type, which is reported with its `label`, `stageName`, and raw `resourceType`, `status: "UNKNOWN"`, and `stageSource: "none"`. Aborting the execution leaves such a sub-process running, and the abort response lists it under `notAbortable`.

Every read behind this flag is best-effort and bounded: a sub-state-machine definition above 256 KiB is not parsed, at most 50 stages are reported to a depth of 3, and at most 5 history pages per sub-process (20 per request, terminal sub-processes first) are read — `stagesTruncated` and `historyTruncated` say when a bound was hit, and a Step Functions, Batch, Deadline Cloud, or SageMaker error yields `status: "UNKNOWN"` plus an entry in `subExecutionWarnings` rather than a failed request (a Deadline Cloud job or SageMaker job in a partition without the service is reported the same way, with the warning `Deadline Cloud client unavailable` or `SageMaker client unavailable`). All dates are ISO-8601 UTC strings. The flag is off by default because the derivation reads each sub-process's history; a client polling a running execution should request it only where it renders stages.

Under the response byte ceiling, `stages` are dropped from every sub-execution (the summaries stay) and `truncatedCollections` names `pipelines.subExecutions`, before any inline configuration body is shortened.
:::

:::note[Truncated configuration bodies]
A pipeline entry's `renderedConfig` is the configuration body after the execution's own template-tag values were substituted, and before the system tags were. Template substitution runs in two stages: the values a caller supplies for a template's `tagSchema` are filled in when the execution is validated, while the system tags — `{{assetMetadataObject}}`, `{{jobName}}`, the output paths, and the rest of the reserved set — resolve per step at launch, once the step's manifest and execution context exist. `renderedConfig` therefore still shows the system tags as literal `{{tag}}` placeholders, which is expected rather than a sign that substitution failed.

A third case also stays literal, at both stages: a `{{tag}}` that is neither a system tag nor declared in the template's `tagSchema` has no value to substitute, so its placeholder text is what the pipeline receives. A placeholder still present in the S3 object below is that case, and it names the tag whose declaration is missing.

The body the pipeline actually read is written to Amazon S3 per step, and `renderedConfigLocation` points at it. The two fields describe different stages of the same body: `renderedConfig` is pre-system-tag, `renderedConfigLocation` is post. Read the object when you need the exact values a step ran with.

The inline copy is bounded by the record's field limit, and again by the response's own share for the step section: a run whose steps together carry more configuration than that share has each step's inline copy shortened, or removed when what would remain is too short to read as configuration. `renderedConfigLocation` survives either bound, so the fully substituted body stays reachable.

`renderedConfigTruncated` reports whether the inline copy was shortened. The entry carries `renderedConfigLocation` — the Amazon S3 object that holds the fully substituted body — whenever that object exists, not only on truncation:

| Field         | Description                                                                                                                                                       |
| ------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `bucket`      | The name of the run bucket, the VAMS default asset bucket the step ran in.                                                                                        |
| `key`         | The object's full key in that bucket.                                                                                                                             |
| `bucketId`    | The run bucket's registration, its identity inside VAMS (the `bucketId` of `GET /buckets`). Absent for an execution started before the registration was recorded. |
| `relativeKey` | The key relative to the registration's `baseAssetsPrefix`; the same as `key` for a bucket registered at its root. Present with `bucketId`.                        |

```json
{
    "pipelineId": "3d-conversion-pipeline",
    "renderedConfig": "{\"outputFormat\": \"gltf\", \"materials\": [",
    "renderedConfigTruncated": true,
    "renderedConfigLocation": {
        "bucket": "customer-asset-bucket",
        "key": "vams/executions/a1b2c3d4e5f60718293a4b5c6d7e8f90/input/1/config.json",
        "bucketId": "5f0c7e9a-2b1d-4c3e-8f6a-9d0b1c2e3f4a",
        "relativeKey": "executions/a1b2c3d4e5f60718293a4b5c6d7e8f90/input/1/config.json"
    }
}
```

`renderedConfigTruncated` is the truncation signal on its own, and it is reported on every pipeline entry. Reading the object requires Amazon S3 access to that bucket — the response carries the location, not a presigned URL.

The `pipelines` array and `inputConfigurations` are charged against the response byte ceiling before the collections divide what is left, and are held to their own share of it. Every step of the run is always reported — a step's identity is what the view exists to report — so what yields to that share is the inline configuration body. When it does, the affected steps report `renderedConfigTruncated` as `true` and `truncatedCollections` names `pipelines` and `inputConfigurations` alongside any bounded collection.

`inputConfigurations` indexes the steps that recorded a configuration and reports each one's `pipelineId` and `inputConfigurationTruncated`. The body itself is reported once, on the pipeline entry's `renderedConfig`.
:::

### Error responses

| Status | Description                                                                                                                                         |
| ------ | --------------------------------------------------------------------------------------------------------------------------------------------------- |
| `400`  | Invalid or missing `executionId`, or an `includeSubExecutions` value other than `true` / `false` (`includeSubExecutions must be 'true' or 'false'`) |
| `403`  | Not authorized (API, workflow, an input-file asset, a metadata-source asset, the output asset, or a captured metadata-source database)              |
| `404`  | Execution not found                                                                                                                                 |
| `500`  | Internal server error                                                                                                                               |

---

## Read a metadata collection by page

Returns one page of a single metadata collection of an execution, with a continuation token, so a collection [Get execution details](#get-execution-details) reported in `truncatedCollections` can be walked in full. Rows carry the same scrubbed shape the detail view returns, plus the `pipelineId` of the step that read or wrote the entity, so a client renders a page with the columns it already has.

```
GET /workflows/executions/{executionId}/details/metadata
```

Three collections are addressable, matching the detail view's three metadata sections:

| `collection`    | Detail-view section     | Rows                                          |
| --------------- | ----------------------- | --------------------------------------------- |
| `input`         | `inputMetadata`         | The asset and file metadata each step read.   |
| `inputDatabase` | `inputDatabaseMetadata` | Each metadata-source database's own metadata. |
| `output`        | `outputs.metadata`      | The metadata each step wrote.                 |

The detail view's `inputFiles` and `outputs.files` collections are paged by
[Page execution detail files](#page-execution-detail-files). The result text of `outputs.results` pages
through [Get execution results](#get-execution-results), concatenated, one page at a time.

### Path parameters

| Parameter     | Type   | Required | Description          |
| ------------- | ------ | -------- | -------------------- |
| `executionId` | string | Yes      | Execution identifier |

### Query parameters

| Parameter       | Type   | Required | Default | Description                                                                                                                                        |
| --------------- | ------ | -------- | ------- | -------------------------------------------------------------------------------------------------------------------------------------------------- |
| `collection`    | string | No       | `input` | `input`, `inputDatabase`, or `output`. An omitted or empty value reads `input`; any other value returns `400`.                                     |
| `pageSize`      | number | No       | `100`   | Rows requested per page. Clamped to a maximum of 500 — a larger request is served a 500-row page rather than rejected. Below 1 returns `400`.      |
| `startingToken` | string | No       | --      | Continuation token from a previous page's `NextToken`.                                                                                             |
| `NextToken`     | string | No       | --      | Accepted as a synonym for `startingToken`, so a response's token can be sent back under the name it was returned as. `startingToken` wins on both. |
| `pipelineId`    | string | No       | --      | Narrow the page to the rows of the steps running this pipeline. A value outside the identifier pattern returns `400` rather than an empty page.    |

### Response

```json
{
    "message": {
        "collection": "input",
        "Items": [
            {
                "pipelineId": "3d-conversion-pipeline",
                "databaseId": "my-database",
                "assetId": "a1b2c3",
                "filePath": "/models/building.fbx",
                "scope": "asset",
                "metadata": { "captured": "2026-05-01" },
                "attributes": { "sensor": "faro" },
                "expanded": false
            }
        ],
        "NextToken": "eyJzdGVwSW5kZXgiOiAwLCAi…"
    }
}
```

An `output` row carries `targetFilePath`, `metadataKey`, `metadataValue`, `metadataType`, and `pipelineId`. `metadataType` is `metadata` or `attribute`: a step that writes one key to a file as both file metadata (`<file>.metadata.json`) and a file attribute (`<file>.attribute.json`) records two rows, told apart by this field. Rows recorded by an earlier release report the type of the file they were written from.

`NextToken` is absent on the last page, so its presence is the only signal that more rows remain — page until it is gone. A page carries at most the requested row count and at most 4 MB of serialized rows, whichever comes first, and nothing is dropped by either bound: a page ends at the first row it could not carry, and the token resumes there.

Every metadata collection is keyed per pipeline execution, so the walk visits the execution's steps in a stable order and the token names a position within it — which step to continue in, and where inside that step. A token whose step order has changed underneath it returns `400` rather than resuming in the wrong step.

:::warning[Send a token back with the request that produced it]
A token names a position in one collection's walk under one `pipelineId` filter. Repeat the `collection` and `pipelineId` of the request the token came from on every follow-up request. A token replayed against a different `collection` or filter describes a position that does not exist in the walk being made, and the rows it returns — or the error it raises — say nothing useful about either collection.
:::

`input` and `inputDatabase` are the two `scope` halves of one stored collection, so a request for either reads past the other's rows. A single request scans at most 20,000 rows and then ends the page with a token at the last row scanned, so a sparse collection on a large execution is walked across several requests rather than in one.

:::note[Same authorization as the detail view]
This route enforces the rule [Get execution details](#get-execution-details) enforces, evaluated for `GET`: `GET` on the execution's workflow, `GET` on every input-file asset tied to the execution, `GET` on every asset named as a metadata source, `GET` on the asset the run wrote to whenever it wrote to one, and `GET` on every database in the execution's `metadataSourceDatabases`. Exactly the callers who can open an execution's detail view can page its metadata, and no others.
:::

### Error responses

| Status | Description                                                                                                                            |
| ------ | -------------------------------------------------------------------------------------------------------------------------------------- |
| `400`  | Invalid or missing `executionId`, an unknown `collection`, an invalid `pipelineId` or `pageSize`, or an unusable token                 |
| `403`  | Not authorized (API, workflow, an input-file asset, a metadata-source asset, the output asset, or a captured metadata-source database) |
| `404`  | Execution not found                                                                                                                    |
| `500`  | Internal server error                                                                                                                  |

---

## Page execution detail files

Reads one of an execution's **file** collections a page at a time, so a file collection the detail
view reported truncated (`inputFiles` or `outputs.files`) can be walked in full. Rows carry the same
scrubbed shape the detail view returns; output rows also carry the producing `pipelineId`. No S3
bucket or key is returned.

```
GET /workflows/executions/{executionId}/details/files
```

Two collections are addressable (there is no `inputDatabase` — that split is metadata-only):

| `collection` | Detail-view section | Rows                                                 |
| ------------ | ------------------- | ---------------------------------------------------- |
| `input`      | `inputFiles`        | The workflow-level input files (a single partition). |
| `output`     | `outputs.files`     | The per-pipeline output files (walked across steps). |

### Path parameters

| Parameter     | Type   | Required | Description          |
| ------------- | ------ | -------- | -------------------- |
| `executionId` | string | Yes      | Execution identifier |

### Query parameters

| Parameter       | Type   | Required | Default | Description                                                                                                                 |
| --------------- | ------ | -------- | ------- | --------------------------------------------------------------------------------------------------------------------------- |
| `collection`    | string | No       | `input` | `input` or `output`. An omitted or empty value reads `input`; any other value (including `inputDatabase`) returns `400`.    |
| `pageSize`      | number | No       | `100`   | Rows requested per page. Clamped to a maximum of 500. Below 1 returns `400`.                                                |
| `startingToken` | string | No       | --      | Continuation token from a previous page's `NextToken`.                                                                      |
| `NextToken`     | string | No       | --      | Accepted as a synonym for `startingToken`. `startingToken` wins on both.                                                    |
| `pipelineId`    | string | No       | --      | Narrow the `output` collection to the steps running this pipeline. Does not apply to input files (they are workflow-level). |

### Response

```json
{
    "message": {
        "collection": "output",
        "Items": [
            {
                "relativeFilePath": "/converted/building.glb",
                "fileType": "file",
                "fileSize": 184320,
                "contentType": "model/gltf-binary",
                "s3VersionId": "AbC123…",
                "assetFileVersionId": "XyZ789…",
                "pipelineId": "3d-conversion-pipeline"
            }
        ],
        "NextToken": "eyJzdGVwSW5kZXgiOiAwLCAi…"
    }
}
```

An `input` row instead carries `databaseId`, `assetId`, `inputAssetFileKey`, and `versionId` (the
concrete S3 version read at launch). `NextToken` is absent on the last page. A page carries at most the
requested row count and at most 4 MB of serialized rows, whichever comes first, and nothing is dropped
by either bound — a page ends at the first row it could not carry and the token resumes there.

:::warning[Send a token back with the request that produced it]
A token names a position in one collection's walk under one `pipelineId` filter. Repeat the
`collection` and `pipelineId` of the request the token came from on every follow-up request; a token
replayed against a different `collection` or filter returns `400`.
:::

:::note[Same authorization as the detail view]
This route enforces the rule [Get execution details](#get-execution-details) enforces, evaluated for
`GET`.
:::

### Error responses

| Status | Description                                                                                                            |
| ------ | ---------------------------------------------------------------------------------------------------------------------- |
| `400`  | Invalid or missing `executionId`, an unknown `collection`, an invalid `pipelineId` or `pageSize`, or an unusable token |
| `403`  | Not authorized                                                                                                         |
| `404`  | Execution not found                                                                                                    |
| `500`  | Internal server error                                                                                                  |

---

## Get execution results

Returns an execution's **concatenated result text**, a page at a time — output-only, no collection —
for a pipeline that produces a textual result (an LLM-style response) rather than asset files.

```
GET /workflows/executions/{executionId}/details/results
```

### Path parameters

| Parameter     | Type   | Required | Description          |
| ------------- | ------ | -------- | -------------------- |
| `executionId` | string | Yes      | Execution identifier |

### Query parameters

| Parameter       | Type   | Required | Description                                                  |
| --------------- | ------ | -------- | ------------------------------------------------------------ |
| `startingToken` | string | No       | `NextToken` from the previous page (`NextToken` is an alias) |

### Response

```json
{
    "message": {
        "resultContent": "The result text of the rows on this page…",
        "resultContentTruncated": false,
        "resultRowCount": 2,
        "resultContentBytes": 1480,
        "NextToken": "eyJzdGVwSW5kZXgiOiAx…"
    }
}
```

Result rows are walked across the run's steps in a stable order and their text concatenated. A page
carries as many rows as fit a 5 MiB budget measured on the response as sent — after JSON escaping, so
a CJK character or a quote costs several bytes — under the AWS Lambda synchronous-response limit.
`NextToken` is present while rows remain; pass it back as `startingToken`, and concatenate
`resultContent` across every page for the whole result. `resultContentTruncated` is `true` when a row
on the page was stored truncated or a single row larger than the budget was cut; that text is not
retrievable. An empty or legacy run (one whose configuration record predates result capture) returns
the empty shape (`resultContent` `""`, counts `0`, no `NextToken`), never an error. Internal S3 keys
are never surfaced. A run's `outputTypes` includes `"Result"` exactly when there is result content to
read here.

:::note[Same authorization as the detail view]
This route enforces the rule [Get execution details](#get-execution-details) enforces, evaluated for
`GET`.
:::

### Error responses

| Status | Description                                            |
| ------ | ------------------------------------------------------ |
| `400`  | Invalid or missing `executionId`, or an unusable token |
| `403`  | Not authorized                                         |
| `404`  | Execution not found                                    |
| `500`  | Internal server error                                  |

---

## Get execution logs

Returns logs for an execution in one of two modes. Logs are always scoped to the requested execution; supplying a `pipelineExecutionId` narrows the result to that single pipeline execution.

Returned log text is redacted: credential-bearing values — authorization headers, bearer tokens, AWS access-key IDs, JSON web tokens, and labelled secret fields such as `SecretAccessKey` and `SessionToken` — are replaced with `<redacted>` before the logs are stored or returned. So are the client details of the request that launched the execution: its source IP address, user agent, API key ID, IAM or Amazon Cognito caller identity, and the AWS account ID and API Gateway API ID it called.

```
GET /workflows/executions/{executionId}/logs
```

### Path parameters

| Parameter     | Type   | Required | Description          |
| ------------- | ------ | -------- | -------------------- |
| `executionId` | string | Yes      | Execution identifier |

### Query parameters

| Parameter             | Type   | Required | Default     | Description                                                                                                                                                                                                                                                                                                                                                                                                                                           |
| --------------------- | ------ | -------- | ----------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `mode`                | string | No       | `truncated` | `truncated` returns the stored log text, falling back to a live search when it is empty; `full` always runs a live Amazon CloudWatch Logs search                                                                                                                                                                                                                                                                                                      |
| `pipelineExecutionId` | string | No       | —           | Narrow the logs to a single pipeline execution of this execution                                                                                                                                                                                                                                                                                                                                                                                      |
| `filterPattern`       | string | No       | —           | (`full` mode) Additional CloudWatch Logs filter pattern, AND-ed with the execution/pipeline scope                                                                                                                                                                                                                                                                                                                                                     |
| `startTime`           | number | No       | —           | (`full` mode) Start of the time range, epoch milliseconds                                                                                                                                                                                                                                                                                                                                                                                             |
| `endTime`             | number | No       | —           | (`full` mode) End of the time range, epoch milliseconds                                                                                                                                                                                                                                                                                                                                                                                               |
| `limit`               | number | No       | `100`       | (`full` mode) Maximum number of events to return                                                                                                                                                                                                                                                                                                                                                                                                      |
| `nextToken`           | string | No       | —           | (`full` mode) Pagination token from a previous response                                                                                                                                                                                                                                                                                                                                                                                               |
| `logId`               | string | No       | —           | (`full` mode, with `pipelineExecutionId`) Read one log source by the `logId` the details route lists in `availableLogs`; `events`, `nextToken`, and — when the source is the log group a registered sub-state-machine writes to (kind `subStateMachine`, or `registered` when the pipeline reported that group itself) — `sfnHistoryEvents` then describe that source alone. `400` without full mode and a pipeline scope; `404` for an unknown value |
| `stageName`           | string | No       | —           | (`full` mode, with `pipelineExecutionId`) Keep only the sources registered for this sub-state-machine stage and the sub-execution history between that state's entry and exit. `400` without full mode and a pipeline scope                                                                                                                                                                                                                           |

### Response (truncated mode)

```json
{
    "message": {
        "mode": "truncated",
        "executionLog": "...execution log text...",
        "executionError": "",
        "logsSource": "stored"
    }
}
```

The stored execution log is captured as the run ends, while Amazon CloudWatch Logs is still ingesting the run's events, and is refreshed once they are in; it never holds events logged after it was taken, and when the refresh could not confirm that every event was in, its last line says the log may be incomplete. For the whole execution, truncated mode therefore also runs a live CloudWatch Logs search for the execution and returns whichever of the two holds more of the log's lines (the live search also when it holds as many lines as a stored copy marked as possibly incomplete), so the stored copy is returned only when the live search is empty, unavailable, or shorter (for example after the log group's retention has removed the events). When both are empty it falls back to the Step Functions execution history — the authoritative record of the run's state transitions, available immediately with no ingestion lag. `logsSource` reports the origin of the returned text: `"stored"`, `"live"` (CloudWatch), or `"sfnHistory"` (Step Functions execution history).

State machine log events show each state transition (event type, state name, timestamps and ids) without the state input and output, so a state machine's own log lines carry no payloads. The error and cause of a failed run come from the Step Functions execution, and the container and Lambda log lines are unchanged.

When `pipelineExecutionId` is supplied in truncated mode, the stored per-pipeline log is returned instead, falling back to a live CloudWatch Logs search for that pipeline execution when the stored log is empty (`logsSource` as above):

```json
{
    "message": {
        "mode": "truncated",
        "pipelineExecutionId": "b7c1d2e3f405162738495a6b7c8d9e0f",
        "resultLog": "...",
        "errorLog": "",
        "logsSource": "stored"
    }
}
```

### Response (full mode)

```json
{
    "message": {
        "mode": "full",
        "pipelineExecutionId": "b7c1d2e3f405162738495a6b7c8d9e0f",
        "events": [{ "timestamp": 1718496000000, "message": "..." }],
        "logSources": [
            {
                "logId": "3f9a0c1d2e4b5a67",
                "kind": "invocation",
                "label": "vams-open-pipeline",
                "sourceType": "lambda",
                "stageName": "",
                "logGroupName": "/aws/lambda/vams-open-pipeline",
                "logStreamName": "",
                "logStreamPrefix": "",
                "status": "read",
                "eventCount": 41
            },
            {
                "logId": "9b8c7d6e5f4a3b21",
                "kind": "registered",
                "label": "Preview3dThumbnailBatchJob container",
                "sourceType": "batch",
                "stageName": "Preview3dThumbnailBatchJob",
                "logGroupName": "/aws/batch/job",
                "logStreamName": "",
                "logStreamPrefix": "vams-thumbnail-a1b2c3d4e5/default/",
                "status": "read",
                "eventCount": 212
            },
            {
                "logId": "c4d5e6f7a8b90123",
                "kind": "registered",
                "label": "3D thumbnail state machine",
                "sourceType": "stateMachine",
                "stageName": "",
                "logGroupName": "/aws/vendedlogs/states/vams-preview3dthumbnail",
                "logStreamName": "",
                "logStreamPrefix": "",
                "status": "read",
                "eventCount": 9
            }
        ],
        "subProcessEvents": [
            {
                "timestamp": 1718496000000,
                "message": "...",
                "logGroupName": "/aws/lambda/vams-vamsExecutePreview3dThumbnail",
                "logId": "3f9a0c1d2e4b5a67"
            },
            {
                "timestamp": 1718496000000,
                "message": "TaskStateEntered: Preview3dThumbnailBatchJob",
                "logId": "c4d5e6f7a8b90123"
            }
        ],
        "warnings": [],
        "nextToken": null
    }
}
```

Every live read follows the Amazon CloudWatch Logs `nextToken` past pages that hold no events, because a `FilterLogEvents` page can be empty while a later page holds the run's events. The read stops at the first page that holds events or when no token remains, and is bounded to 10 pages per log source and to about six seconds for the follow-up reads of one request together. When the bound stops a read on an empty page, `nextToken` is returned so the caller can continue from there: an empty `events` list with a `nextToken` is an incomplete read, not an empty log.

For the whole execution (no `pipelineExecutionId`), a full-mode response also includes `sfnHistoryEvents` — the Step Functions execution history rendered as a state-transition timeline. When `pipelineExecutionId` is supplied, `subProcessEvents` carries four kinds of log, merged and sorted by timestamp, and each event names its source by `logId` — a CloudWatch event carries the `logId` of the source it was read from, and a registered sub-state-machine's history line carries the `logId` of the log group that machine writes to (an empty string when it has no logging destination):

| Source                         | What it is                                                                                                                                                                                                                                    |
| ------------------------------ | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Step invocation log            | The log of the resource the workflow's state machine invoked for this step — for a `Lambda` step, that function's own CloudWatch log group. Derived from the step's recorded execution type and resource, so a pipeline does not register it. |
| Registered logs                | Any log location the pipeline reported for itself while running (`registeredLogs`).                                                                                                                                                           |
| Registered sub-executions      | For a step that runs its own Step Functions sub-execution: that sub-execution's history, plus the resolved log group of its state machine.                                                                                                    |
| Registered Deadline Cloud jobs | For a step that registered an AWS Deadline Cloud job: the CloudWatch log streams of the job's sessions, in the queue's `/aws/deadline/{farmId}/{queueId}` log group.                                                                          |

The step invocation log is what holds the reason a launch failed before the pipeline's own logging started. It is read scoped to the execution id alone: the invoked resource logs the invoke body, which carries the workflow execution id but not the pipeline execution id that scopes every other shared read. Only execution types with a log group that can be derived have one:

| Execution type  | Step invocation log                                                                                           |
| --------------- | ------------------------------------------------------------------------------------------------------------- |
| `Lambda`        | Yes — the invoked function's log group                                                                        |
| `SQS`           | No — a queue has no invocation log; the consumer's log is a separate resource VAMS does not own               |
| `EventBridge`   | No — a bus does not log deliveries by default                                                                 |
| `DeadlineCloud` | No — a registered job's session logs are a `deadlineCloudJob` source instead, read through the job's sessions |

A step-scoped full-mode response also carries `logSources`: every log source known for the step — the same entries [Get execution details](#get-execution-details) lists in `availableLogs` — each with what the read of it produced:

| `status`   | Meaning                                                                                                                                                                                                                       |
| ---------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `read`     | The source was read; `eventCount` is the number of events it contributed to this page (`0` with a `nextToken` still means read — the page was empty, not the log)                                                             |
| `denied`   | The log group exists but the service role may not read it                                                                                                                                                                     |
| `notFound` | The log group or stream does not exist (yet)                                                                                                                                                                                  |
| `error`    | The read failed for a reason other than a missing log group or a denied permission — throttling, an invalid CloudWatch token, or a registered location that could not be parsed; the entry in `warnings` names the cause      |
| `empty`    | The read returned no events and no continuation token                                                                                                                                                                         |
| `skipped`  | Beyond the per-request cap on registered logs (20); the source is listed so it can be read alone with `logId`                                                                                                                 |
| `unscoped` | A container log-stream prefix searched with the execution-scope terms because no exact stream could be resolved. Container output does not carry the execution id, so an empty `unscoped` source means unresolved, not silent |

A registered log entry with an exact `logStreamName` is read without the execution-scope terms only when the stream starts with a `logStreamPrefix` registered on the same pipeline execution, or was itself registered with that exact stream; a `batch` entry with only a prefix uses the exact stream resolved for its stage — `batch:DescribeJobs` on the job id the sub-state-machine history recorded at submission (a machine that keeps the SubmitJob result, or fails with its DescribeJobs object as the cause, yields the stream from the history directly; the built-in machines do not), or the stream of a registered Batch job — and otherwise the prefix with the scope terms (`unscoped`). A job Batch no longer lists (its retention is about seven days) leaves the source `unscoped` silently; a failed `DescribeJobs` call also leaves it `unscoped` and is named in that pipeline's `subExecutionWarnings` on [Get execution details](#get-execution-details) with `includeSubExecutions=true`. A `deadlineCloudJob` entry is read by exact stream as well: the job's sessions are listed (`deadline:ListSessions`), the 10 most recent by start time are taken, and their session ids — each the name of one stream in the queue's log group — are read directly, without the execution-scope terms, since the streams are the job's own. A job with no session yet is `notFound` and costs no CloudWatch read, a refused session listing or log read is `denied`, and any other failure is `error`; the entry is never `unscoped`. Every other entry keeps the execution-scoped search.

Each `logSources` entry reports the location as registered, so a prefix-only `batch` entry keeps an empty `logStreamName` even when its read used a resolved stream; the exact stream a stage was read from is the stage's `batch.logStreamName` in the details response.

`logId` reads one source: `events` holds that source's events, `nextToken` is that source's CloudWatch token, and when the source is the log group a registered sub-state-machine writes to (kind `subStateMachine`, or `registered` when the pipeline reported that group itself — every built-in pipeline does) the response also carries that sub-execution's `sfnHistoryEvents` (first page — the CloudWatch token is never handed to Step Functions). Without `logId`, a step-scoped response never carries `sfnHistoryEvents`: the sub-state-machine's history lines are merged into `subProcessEvents`, as in the example above. `stageName` restricts `logSources` to the entries registered for that sub-state-machine stage, and the sub-execution history to the events between that state's entry and exit. Both apply only in full mode with `pipelineExecutionId`.

`warnings` is present only when a log could not be read — a missing permission on one group, or a registration list longer than the per-request cap. Each entry names the log in question. A warning never fails the request: the logs that could be read are still returned.

:::note[Redaction]
Every log string in the response passes through credential redaction first, so an inline token, AWS key, or JWT in a log message is masked before it reaches the caller, as are the source IP address, user agent, API key ID, AWS account ID, and API Gateway API ID of the request that launched the execution.
:::

:::note[Scope]
A full-mode CloudWatch search is always restricted to the requested execution within the shared workflow log group. When `pipelineExecutionId` is supplied, the search is further restricted to that single pipeline execution — logs from other pipelines or executions are never returned.
:::

### Error responses

| Status | Description                                                                                                                                                                                                     |
| ------ | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `400`  | Invalid or missing `executionId`, an invalid `mode`, a non-integer `limit`, `startTime`, or `endTime`, or `logId` / `stageName` outside full mode or without `pipelineExecutionId` (the message names the rule) |
| `403`  | Not authorized (API, workflow, an input-file asset, a metadata-source asset, the output asset, or a captured metadata-source database)                                                                          |
| `404`  | Execution (or specified pipeline execution) not found, or `logId` names no log source of that pipeline execution (`Log source not found for this pipeline execution`)                                           |
| `500`  | Internal server error                                                                                                                                                                                           |

---

## Related resources

-   [Pipelines API](pipelines.md) -- Define the individual pipeline steps used in workflows
-   [Assets API](assets.md) -- Manage the assets that workflows process
-   [Asset Versions API](asset-versions.md) -- Manage version snapshots of processed assets
-   [Subscriptions API](subscriptions.md) -- Subscribe to asset version change notifications
