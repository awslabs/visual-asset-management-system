---
sidebar_label: Compliance
title: Compliance Commands
---

# Compliance Commands

Manage compliance schemas, bind them to databases and assets, evaluate assets against them, and handle the quarantine, cascade and audit trail that result.

A compliance schema is a rule set. Each rule has a type — `pipeline` (run a VAMS workflow and compare the pipeline's measurements to tolerances), `metadata` (validate the asset's metadata against a metadata schema), `relationship` (check the asset's links), `fileStructure` (require or forbid file paths, bound the file count), `versionCoverage` (require every current file to be recorded in an asset version) or `assetAttributes` (check the asset's name, description or tags) — and an enforcement level: a failed `quarantine` rule quarantines the asset, a failed `warn` rule marks it non-compliant, and an `inform` rule only reports. A schema is bound to a database, so every asset in it inherits the binding, or to a single asset as an override. See the [Compliance user guide](../../user-guide/compliance.md) for the rule format in full.

Every command below takes `--json-output`; the JSON is the API response unchanged.

---

## Schema Commands

A schema is addressed by name. Registering a name that already exists writes a new version of the schema; `schema get` and `schema list` always return the latest version.

---

## compliance schema list

List compliance schemas (the latest version of each), in name order: one page per call, or every page with `--auto-paginate`.

```bash
vamscli compliance schema list [OPTIONS]
```

| Option                | Type    | Required | Description                                                                                                          |
| --------------------- | ------- | -------- | -------------------------------------------------------------------------------------------------------------------- |
| `-d`, `--database-id` | TEXT    | No       | Only schemas scoped to this database, plus `GLOBAL` schemas                                                          |
| `--max-items`         | INTEGER | No       | Schemas per page (the API applies 100 when omitted; at most 200); with `--auto-paginate`, the size of each page read |
| `--starting-token`    | TEXT    | No       | Token for pagination (the previous page's `NextToken`)                                                               |
| `--auto-paginate`     | FLAG    | No       | Follow `NextToken` until every schema has been read, and list them together                                          |
| `--json-output`       | FLAG    | No       | Output raw JSON response (`{"schemas": [...], "NextToken"?}`)                                                        |

```bash
vamscli compliance schema list
vamscli compliance schema list --auto-paginate
vamscli compliance schema list -d my-database
vamscli compliance schema list --max-items 50 --starting-token "token123"
vamscli compliance schema list --json-output
```

Without `--auto-paginate` the command reads one page. The response carries a `NextToken` while more schemas remain; the command prints it with `Use --starting-token to get the next page`. With `--auto-paginate` the command follows each `NextToken` and lists every schema together; `--json-output` then carries `schemas`, `totalItems`, `autoPaginated: true`, `pageCount` and the first page's `createScopes` (and keeps `NextToken` with `truncated: true` only if a page hands back the token it was sent, or after 1,000 pages). `--auto-paginate` cannot be combined with `--starting-token`. A page leaves out the schemas you may not read, so it can hold fewer schemas than `--max-items`, or none (`No compliance schemas on this page.`), while a `NextToken` is present: keep paging until no token is returned.

Each record carries `schemaFormat`, printed as `Format:` — `vams-rules-v1`, or `legacy` for a row whose body is not a `vams-rules-v1` document. A legacy schema cannot be bound (`compliance bind` is refused with `Schema body must be a vams-rules-v1 document`), updated or evaluated; it is listed so that it can be found and removed with `compliance schema delete`.

---

## compliance schema get

Get the latest version of a schema, including its body.

```bash
vamscli compliance schema get [OPTIONS]
```

| Option                | Type | Required | Description              |
| --------------------- | ---- | -------- | ------------------------ |
| `-n`, `--schema-name` | TEXT | Yes      | Schema name              |
| `--json-output`       | FLAG | No       | Output raw JSON response |

```bash
vamscli compliance schema get -n cad-quality
vamscli compliance schema get -n cad-quality --json-output
```

The output prints the record's `Format:` (`vams-rules-v1` or `legacy`, as on `schema list`) before the body.

---

## compliance schema create

Register a compliance schema.

```bash
vamscli compliance schema create [OPTIONS]
```

| Option                | Type | Required | Description                                                                               |
| --------------------- | ---- | -------- | ----------------------------------------------------------------------------------------- |
| `-n`, `--schema-name` | TEXT | Yes      | Schema name (3-63 characters; letters, digits, hyphens, underscores)                      |
| `--schema-file`       | TEXT | Yes      | Path to a JSON file holding the schema body, or the body as an inline JSON object         |
| `-d`, `--database-id` | TEXT | No       | Database the schema is scoped to; omit for a `GLOBAL` schema that every database can bind |
| `--description`       | TEXT | No       | Schema description                                                                        |
| `--json-output`       | FLAG | No       | Output raw JSON response                                                                  |

The schema body is a `vams-rules-v1` document. A pipeline rule names the workflow it executes and the pipeline whose measurements its checks read:

```json
{
    "schemaFormat": "vams-rules-v1",
    "rules": {
        "wall-thickness": {
            "ruleType": "pipeline",
            "enforcement": "quarantine",
            "pipelineRef": {
                "databaseId": "GLOBAL",
                "workflowId": "cad-inspection",
                "pipelineDatabaseId": "GLOBAL",
                "pipelineId": "wall-thickness-check",
                "templateId": "default"
            },
            "checks": [
                {
                    "name": "minimum-wall",
                    "outputField": "minWallThicknessMm",
                    "tolerance": { "operator": "gte", "value": 1.5 }
                }
            ]
        },
        "has-owner": {
            "ruleType": "metadata",
            "enforcement": "warn",
            "metadataSchemaRef": { "schemaName": "ownership" },
            "checks": [{ "name": "required-fields", "validateRequired": true }]
        },
        "model-file-metadata": {
            "ruleType": "metadata",
            "enforcement": "warn",
            "scope": "files",
            "metadataSchemaRef": { "schemaName": "modelFileMetadata" },
            "includePaths": ["\\.(glb|stl)$"],
            "checks": [{ "name": "file-fields", "validateRequired": true }]
        }
    }
}
```

A metadata rule's `scope` is `asset` (the default; the asset's own metadata), `files` or `fileAttributes` (each current file's metadata or attributes, narrowed by the schema's file type restriction and the rule's `includePaths` / `excludePaths`), or `links` (each asset link's metadata, narrowed by `linkDirection` and `relationshipType`). The referenced metadata schema must be of the scope's entity type (`assetMetadata`, `fileMetadata`, `fileAttribute`, `assetLinkMetadata`); a missing or mismatched schema records the rule as an error, not a pass. See [Metadata rules](../../concepts/compliance.md#metadata-rules).

`pipelineRef.databaseId` is the **workflow's** database and `pipelineDatabaseId` the pipeline's; both accept `GLOBAL`. `templateId` is optional. A pipeline rule's `inputFiles` selects the asset files the execution receives: `{"mode": "matching"}` (the default) lists the asset's files and applies the workflow's, the pipeline's and the rule's own `filter` globs — a single-input workflow must be left with exactly one file; `{"mode": "wholeAsset"}` sends the asset root where the workflow allows it; `{"mode": "explicit", "keys": ["/path/file.glb"]}` sends the listed asset-relative files. `compliance-output.json` is optional for the pipeline: without it the checks can read only `execution_success` and `processing_duration_seconds`. Only `vams-rules-v1` bodies are accepted; any other body is rejected with `schemaBody must be a vams-rules-v1 document`.

```bash
vamscli compliance schema create -n cad-quality --schema-file cad-quality.json
vamscli compliance schema create -n cad-quality --schema-file cad-quality.json -d my-database --description "CAD deliverable checks"
vamscli compliance schema create -n cad-quality --schema-file cad-quality.json --json-output
```

Registering an existing name under a database with `-d` is refused while that schema is bound (a database binding or an asset override) in any other database, as [`schema update`](#compliance-schema-update) refuses moving it there.

:::note[Registering a shipped template]
A file under `documentation/complianceSchemaTemplates/` is an envelope around the schema body, and `--schema-file` takes the body only, so the file as shipped is refused with `schemaBody must be a vams-rules-v1 document`. Extract the body first. Schema names are one name space across all databases, so give each copy a name unique to the deployment, for example prefixed with the database ID; a name another scope already uses writes the next version of that schema, or is refused when you may not change it. The shipped `schemaName` suits a single `GLOBAL` copy.

```bash
jq .schemaBody documentation/complianceSchemaTemplates/retention-policy.json > retention-policy-body.json
vamscli compliance schema create -n my-database-retention-policy --schema-file retention-policy-body.json -d my-database
```

See [Schema templates](../../concepts/compliance.md#schema-templates).
:::

:::note[Pipeline rules that share a workflow]
When two or more pipeline rules of the body name the same workflow, the schema still saves and the command prints a `Warning:` line naming those rules (`--json-output` keeps the answer's `warnings` list). When that workflow restricts concurrency (`perAsset`, `perInputFile` or `perInputFileVersion`), the rules run one after another on an asset, so its evaluation takes as long as their runs together. `schema update` prints the same warning. See [Rules that wait for a running execution](../../concepts/compliance.md#rules-that-wait-for-a-running-execution).

When the body's `extends` names a parent that was not found as a `vams-rules-v1` schema you may read, the schema still saves and both commands print `` Warning: The parent schema named in `extends` was not found as a vams-rules-v1 schema you may read. ... `` (code `extendsSchemaNotFound`). A parent you may not read gets the same line. See [Schema inheritance](../../concepts/compliance.md#schema-inheritance).
:::

:::note[Saving a pipeline rule needs the right to run its workflow]
Each evaluation launches a pipeline rule's workflow, so saving the rule needs the rights to run it: the workflow's execute route and a read of the workflow and its pipelines (the `compliance-admin.json` template from version 2.1 and the `compliance-global-admin.json` template from version 1.1 include them). Without them the command fails with `Access forbidden. Not authorized to run the workflow of pipeline rule rules[<n>]` (`<n>` is the rule's position in the body's `rules`, counting from 0), the same whether the workflow is missing or refused. `schema update` checks only the pipeline rules whose `pipelineRef` it changes. See [Authorization model](../../concepts/compliance.md#authorization-model).
:::

---

## compliance schema update

Write a new version of a schema. At least one of `--schema-file`, `--database-id` or `--description` is required.

```bash
vamscli compliance schema update [OPTIONS]
```

| Option                | Type | Required | Description                                                         |
| --------------------- | ---- | -------- | ------------------------------------------------------------------- |
| `-n`, `--schema-name` | TEXT | Yes      | Schema to update                                                    |
| `--schema-file`       | TEXT | No       | Path to a JSON file holding the new schema body, or the body inline |
| `-d`, `--database-id` | TEXT | No       | Re-scope the schema to this database, or `GLOBAL`                   |
| `--description`       | TEXT | No       | New description                                                     |
| `--json-output`       | FLAG | No       | Output raw JSON response                                            |

```bash
vamscli compliance schema update -n cad-quality --schema-file cad-quality-v2.json
vamscli compliance schema update -n cad-quality --description "Tightened tolerances"
```

:::note[The body is replaced, not merged]
`--schema-file` replaces the whole rule document. Assets bound to the schema keep their current state until their next evaluation; run `compliance sweep` to re-evaluate them against the new version.
:::

:::note[Moving a schema to a database scope]
`--database-id <database>` is refused while the schema is bound (a database binding or an asset override) in any other database, with `The schema is bound in a database the new scope does not include. Remove those bindings first, or make the schema available to every database (GLOBAL).` Run `compliance unbind` for those bindings first, or pass `--database-id GLOBAL`, which this check does not refuse.
:::

---

## compliance schema delete

Remove a schema that is not bound to any database or asset. Every version of the schema is removed. A deleted database's binding does not count.

```bash
vamscli compliance schema delete [OPTIONS]
```

| Option                | Type | Required | Description              |
| --------------------- | ---- | -------- | ------------------------ |
| `-n`, `--schema-name` | TEXT | Yes      | Schema to remove         |
| `--confirm`           | FLAG | Yes      | Confirm the removal      |
| `--json-output`       | FLAG | No       | Output raw JSON response |

```bash
vamscli compliance schema delete -n cad-quality --confirm
vamscli compliance schema delete -n cad-quality --confirm --json-output
```

:::warning[Bound schemas cannot be removed]
The API refuses to remove a schema that a database or asset is still bound to. Run `compliance unbind` for each binding first (`compliance bindings -d <database>` shows them). A deleted database needs no unbind: once its compliance data has moved, its binding no longer holds the schema. The removal is not reversible and is written to the audit trail as `schema_deleted`.
:::

---

## Binding Commands

---

## compliance bind

Bind a schema to a database, or to one asset as an override of the database binding.

```bash
vamscli compliance bind [OPTIONS]
```

| Option                           | Type | Required | Description                                                                                                                                                   |
| -------------------------------- | ---- | -------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `-n`, `--schema-name`            | TEXT | Yes      | Schema to bind                                                                                                                                                |
| `-d`, `--database-id`            | TEXT | Yes      | Database to bind, or the database of `--asset-id`                                                                                                             |
| `-a`, `--asset-id`               | TEXT | No       | Bind this asset instead, overriding the database binding                                                                                                      |
| `--auto-eval` / `--no-auto-eval` | FLAG | No       | Re-evaluate the database's assets automatically, or not (database binding only). Omitted: a new binding turns it on and an existing binding keeps its setting |
| `--wait`                         | FLAG | No       | Database binding: wait until the change is applied to every asset record                                                                                      |
| `--wait-timeout`                 | INT  | No       | Seconds `--wait` waits at most (default 900)                                                                                                                  |
| `--json-output`                  | FLAG | No       | Output raw JSON response                                                                                                                                      |

```bash
vamscli compliance bind -n cad-quality -d my-database
vamscli compliance bind -n cad-quality -d my-database --wait
vamscli compliance bind -n cad-quality -d my-database --no-auto-eval
vamscli compliance bind -n strict-cad -d my-database -a my-asset
```

A database binding is applied to the asset records in the background: the command returns once the binding is saved and prints the change (`Binding Change: bind, applying (0 of 2500 assets)`) and how to follow it, `compliance bindings`. `--wait` reads the binding until the change ends, backing off from 2 to 15 seconds between reads, and prints its counts; the command then exits `0` when the change was applied and `1` when it failed, stopped (`stalled`; run the same command again to resume it) or was still being applied when `--wait-timeout` ran out ("Stopped waiting after N s; the binding change is still being applied"). When a later bind or unbind replaced the change before it ended, `--wait` stops at once, prints "The binding change was replaced by a later binding change (<applyId>, <status>)" and exits `1`; `--json-output` carries that change as `replacedBy`. When the database is deleted while the change is applied, the change fails: `--wait` prints it as failed with the reason "The database was deleted while the binding was being applied" and exits `1`. Without `--wait` it exits `0` once the change is accepted. `--json-output` carries `applyStatus`, `applyId`, `assetCount` and `apply` (with `--wait`, as the change ended, and `waitTimedOut` when the wait ran out). While a change is being applied, another `bind` or `unbind` of the database, and `compliance sweep -d` of it, are refused. `--wait` is refused with `--asset-id`: an override is written at once. The binding marks every asset in the database that has no override `pending_evaluation` (`assetsPendingEvaluation` in the change's counts). A quarantined asset stays quarantined until an evaluation under the new schema decides it, counted as `assetsKeptQuarantined`; `compliance state` prints it with an `Awaiting Re-evaluation:` line. With automatic evaluation on, the binding queues an evaluation of each affected asset (`evaluationsQueued`); with it off, run `compliance evaluate -d <database>` or `compliance sweep`. Binding the schema the database already has, with the same automatic-evaluation setting, prints `✓ Nothing changed.` (`changed: false`); changing only `--auto-eval` / `--no-auto-eval` updates the setting without touching the asset records. Only a `GLOBAL` schema or one scoped to the database can be bound, and a `legacy` schema (see `schema list`) is refused with `Schema body must be a vams-rules-v1 document`. Changing the schema of a bound database without either flag keeps its automatic-evaluation setting. `--auto-eval` and `--no-auto-eval` are rejected together with `--asset-id`: the asset route does not read the flag.

---

## compliance unbind

Remove a database's schema binding, or one asset's override.

```bash
vamscli compliance unbind [OPTIONS]
```

| Option                | Type | Required | Description                                                                |
| --------------------- | ---- | -------- | -------------------------------------------------------------------------- |
| `-d`, `--database-id` | TEXT | Yes      | Database to unbind, or the database of `--asset-id`                        |
| `-a`, `--asset-id`    | TEXT | No       | Remove this asset's override instead, falling back to the database binding |
| `--wait`              | FLAG | No       | Database binding: wait until the removal is applied to every asset record  |
| `--wait-timeout`      | INT  | No       | Seconds `--wait` waits at most (default 900)                               |
| `--json-output`       | FLAG | No       | Output raw JSON response                                                   |

```bash
vamscli compliance unbind -d my-database
vamscli compliance unbind -d my-database --wait
vamscli compliance unbind -d my-database -a my-asset
```

A database removal is applied in the background as a bind is, and `--wait` follows it the same way.

:::warning[Unbinding a database removes compliance records]
Unbinding a database deletes the compliance record (state, last evaluation, quarantine and exception fields) of every asset that inherited the binding, and reports the count as `removedComplianceRecords`. A quarantined asset's record is kept instead, still quarantined, until it is released or a schema bound later evaluates it (`assetsKeptQuarantined`). Asset overrides are kept, and the evaluation history and audit trail are not removed. Removing an asset's override reverts it to the database binding and marks it `pending_evaluation` (a quarantined asset stays quarantined until re-evaluated). Both forms succeed when there was nothing to remove.
:::

---

## compliance bindings

Show a database's schema binding and one page of its asset-level overrides.

```bash
vamscli compliance bindings [OPTIONS]
```

| Option                | Type    | Required | Description                                                              |
| --------------------- | ------- | -------- | ------------------------------------------------------------------------ |
| `-d`, `--database-id` | TEXT    | Yes      | Database ID                                                              |
| `--max-items`         | INTEGER | No       | Asset overrides per page (the API applies 100 when omitted; at most 500) |
| `--starting-token`    | TEXT    | No       | Token for pagination (the previous page's `NextToken`)                   |
| `--json-output`       | FLAG    | No       | Output raw JSON response                                                 |

```bash
vamscli compliance bindings -d my-database
vamscli compliance bindings -d my-database --max-items 20 --starting-token "token123"
vamscli compliance bindings -d my-database --json-output
```

`assetOverrideCount` is the total number of asset-level overrides; `assetOverrides` is one page of them. The response carries a `NextToken` when more overrides exist; pass it back as `--starting-token`. The output ends with the database's last binding change (`Binding Change: schema change, applied (2500 of 2500 assets)` and its counts, or its `Reason` when it failed or stopped), and, with automatic evaluation on, its evaluations (`Evaluations: queueing (300 of 2500 queued)`); in JSON it is `apply`. `--wait` on `bind` waits for every record to carry the binding, not for the evaluations, which are queued afterwards and hold nothing.

---

## Evaluation and State Commands

---

## compliance evaluate

Evaluate an asset against its bound schema.

```bash
vamscli compliance evaluate [OPTIONS]
```

| Option                | Type | Required | Description                                                                                   |
| --------------------- | ---- | -------- | --------------------------------------------------------------------------------------------- |
| `-d`, `--database-id` | TEXT | Yes      | Database ID                                                                                   |
| `-a`, `--asset-id`    | TEXT | Yes      | Asset ID                                                                                      |
| `-n`, `--schema-name` | TEXT | No       | Schema to evaluate against (defaults to the asset's bound one); another schema runs a dry run |
| `--json-output`       | FLAG | No       | Output raw JSON response                                                                      |

```bash
vamscli compliance evaluate -d my-database -a my-asset
vamscli compliance evaluate -d my-database -a my-asset -n cad-quality --json-output
```

Metadata, relationship, file structure, version coverage and asset attributes rules are evaluated within the request and their results returned as `ruleResults`, with the `verdict`, `complianceState` and the `schemaVersion` evaluated. Pipeline rules start a workflow execution and complete asynchronously: `pipelineRulesPending` counts them, and `compliance state` shows the final verdict once the workflow finishes. A failed quarantine-level rule quarantines the asset at once. The response also carries `exceptionApplied` (an active exception held the asset released) and `hasRuleErrors`.

:::note[Naming another schema runs a dry run]
With `-n` naming a schema other than the asset's bound schema, the evaluation is a dry run: the rule results and the verdict are returned, and nothing is recorded. There is no evaluation record, no change to the asset's compliance state, no audit entry, no workflow launch and no cascade. Pipeline rules do not run in a dry run: each is listed as an error rule result (`Pipeline rules do not run in a dry run`) and counted on a `Pipeline Rules Not Run` line (`pipelineRulesNotRun`). After the API's message (`Dry run completed: the asset's compliance state was not changed`) the command prints `Dry Run: yes (nothing was recorded; the asset's compliance state was not changed)` and the asset's current state as `Compliance State: <state> (unchanged)`; it prints no evaluation ID, and `--json-output` carries `dryRun: true` and no `evaluationId`. The named schema must be one you may read (otherwise the command fails with `Access forbidden`), and it must be `GLOBAL` or available to the asset's database (otherwise `The schema is not available to the asset's database`). Without `-n`, or naming the bound schema, the evaluation is the normal one, with `dryRun: false`.
:::

When a pipeline rule's workflow restricts concurrency and another execution of it already holds the asset, file or file version (a user's run, the asset's earlier evaluation, or another rule of the schema on the same workflow), the rule waits instead of failing: `pipelineRulesWaiting` counts it (it is also in `pipelineRulesPending`), printed as `Pipeline Rules Waiting: N (waiting for a running execution of its workflow; they start when it ends)`, and the asset stays `pending_evaluation`. Evaluating again while a rule waits replaces the waiting evaluation, so only the newest one launches. A rule that waits longer than its workflow can run records the error `Waited too long for a running execution of the workflow`. See [Rules that wait for a running execution](../../concepts/compliance.md#rules-that-wait-for-a-running-execution).

A rule whose tooling failed — its input selection did not resolve to the files the workflow takes, or the execution could not start — is a rule result with `status` `error`, printed as `! rule-name [enforcement] (error): message` apart from a failed rule's `✗`. It is not a verdict: its enforcement does not apply, the verdict comes from the remaining rules (`Rule Errors: yes: <names>`), and when every rule errored the evaluation is an `error` that leaves the asset's compliance state unchanged (`lastEvaluationStatus` `error` on its record).

A pipeline rule whose workflow execution did not succeed prints `✗ rule-name [enforcement]: Pipeline execution FAILED` (`ABORTED` or `TIMED_OUT` in place of `FAILED` when the execution was aborted or timed out), followed by `Execution Failure: <reason>` when the API returns why the execution failed. `compliance state` and `compliance quarantine list` print a quarantined asset's reasons as `Execution Failure (rule-name, execution <id>): <reason>`. The reason is returned only to a caller allowed to read that execution (see [Execution failure reasons](../../api/compliance.md#execution-failure-reasons)); `--json-output` carries `executionId`, `executionFailureReason` and `quarantineExecutionFailures` as the API returns them.

---

## compliance sweep

Re-evaluate every asset bound to a schema (`-n`) — the usual follow-up to `compliance schema update` — or every tracked asset of one database (`-d`), each against the schema it is bound to, which is what **Evaluate All Assets** on the database compliance overview runs. Give exactly one of the two.

```bash
vamscli compliance sweep [OPTIONS]
```

| Option                | Type | Required          | Description                                                                                                             |
| --------------------- | ---- | ----------------- | ----------------------------------------------------------------------------------------------------------------------- |
| `-n`, `--schema-name` | TEXT | One of `-n`, `-d` | Schema whose assets to re-evaluate, in every database it is bound to                                                    |
| `-d`, `--database-id` | TEXT | One of `-n`, `-d` | Database whose tracked assets to re-evaluate (`POST /compliance/evaluate/{databaseId}`); no other database is evaluated |
| `--starting-token`    | TEXT | No                | Continue an earlier sweep from the `NextToken` it printed                                                               |
| `--no-follow`         | FLAG | No                | Make one call only and print the `NextToken` to continue with                                                           |
| `--json-output`       | FLAG | No                | Output raw JSON response                                                                                                |

```bash
vamscli compliance sweep -n cad-quality
vamscli compliance sweep -d my-database
vamscli compliance sweep -d my-database --no-follow
vamscli compliance sweep -d my-database --starting-token "token123"
vamscli compliance sweep -n cad-quality --json-output
```

:::note[A sweep runs one evaluation per bound asset]
A schema with pipeline rules starts one workflow execution per asset it is bound to. Check `compliance bindings` on the databases that use the schema before sweeping a large one.
:::

The response lists the assets triggered and counts the rest: `skipped` is the number of bound assets not evaluated, split into `skippedNotAuthorized` (assets the caller is not authorized to evaluate or may not read: counted, never listed) and `skippedArchived` (archived assets, whose records are left as they are; only those the caller may see are counted, so a role without access to the database's archive gets 0 and no `Skipped (archived, not evaluated)` line), and `assetsRemaining` the number of assets the last call read and did not reach. One API call reads the assets a page at a time under a time budget, so it can end before it has read them all: the response carries a `NextToken` while any asset remains, read or not, and `assetsRemaining` can be `0` while it does. The command continues with each response's `NextToken` while one is present, and reports the calls together, adding up their counts (`calls` in `--json-output`); a call that evaluated nothing but returned a new token is followed too. `--no-follow` makes one call and prints the token; `--starting-token <token>` continues from it. If a call hands back the token it was given (it made no progress), the command stops and prints the token to continue with. A compliance record whose asset no longer exists is removed rather than evaluated and counted on a `Records of deleted assets removed` line (`removedOrphans`). An asset whose evaluation found a newer evaluation of it already started is marked `(superseded)` in the list and counted on a `Superseded (a newer evaluation had started)` line: its evaluation did not run, and the asset's state is the newer evaluation's. A superseded asset is not an error. With `-d`, the response also counts `registered` (assets of a bound database registered under the binding because they had no compliance record) and `withoutSchema` (tracked assets whose record names no schema, not evaluated), and its `skipped` counts the archived assets (`skippedArchived`, printed on a `Skipped (archived, not evaluated)` line) and the assets you may not read (`skippedNotAuthorized`, printed on a `Skipped (not authorized to evaluate)` line).

---

## compliance state

Show compliance state: one asset's record, or a database's overview.

```bash
vamscli compliance state [OPTIONS]
```

| Option                                         | Type    | Required | Description                                                                                     |
| ---------------------------------------------- | ------- | -------- | ----------------------------------------------------------------------------------------------- |
| `-d`, `--database-id`                          | TEXT    | Yes      | Database ID                                                                                     |
| `-a`, `--asset-id`                             | TEXT    | No       | One asset's record; omit for the database overview                                              |
| `--max-items`                                  | INTEGER | No       | Asset records per page of the database overview (the API applies 100 when omitted; at most 200) |
| `--starting-token`                             | TEXT    | No       | Token for pagination of the database overview (the previous page's `NextToken`)                 |
| `--state`                                      | CHOICE  | No       | Overview: only assets in this state                                                             |
| `--schema-name`                                | TEXT    | No       | Overview: only assets bound to this schema                                                      |
| `--schema-source`                              | CHOICE  | No       | Overview: `database` (the database binding) or `asset` (an asset override)                      |
| `--evaluation-error` / `--no-evaluation-error` | FLAG    | No       | Overview: only assets whose last evaluation errored (or did not)                                |
| `--text`                                       | TEXT    | No       | Overview: case-insensitive contains on the asset name or ID                                     |
| `--sort`                                       | CHOICE  | No       | Overview: `assetId` (default) or `name`                                                         |
| `--json-output`                                | FLAG    | No       | Output raw JSON response                                                                        |

The overview's filters apply on the server and the summary still covers the whole database. A filtered page can hold fewer rows than `--max-items` while a `NextToken` is shown; keep paging until none is. With `-a` the filters are refused.

```bash
vamscli compliance state -d my-database
vamscli compliance state -d my-database --max-items 20 --starting-token "token123"
vamscli compliance state -d my-database --state quarantined --text turbine --sort name
vamscli compliance state -d my-database -a my-asset
vamscli compliance state -d my-database --json-output
```

`complianceState` is one of `compliant`, `non_compliant`, `pending_evaluation`, `quarantined`, `exception` or `unknown`, or `archived` for an archived asset: it is not evaluated while it is archived, and its stored state is printed on a `Recorded State` line (`recordedComplianceState` in `--json-output`), which applies again once the asset is unarchived. An asset with no binding is reported as `unknown` rather than as an error. A record also carries `lastEvaluationStatus` (`completed`, `pending_pipeline` or `error`); `error` means the last evaluation produced no verdict, so `complianceState` is the state the asset held before it, and the CLI says so on the `Last Evaluation Status` line. The database overview carries a per-state `summary` and `totalAssets` covering every tracked asset, and one page of their records as `assets`, each with its `assetName`; only assets with a compliance record are counted, and archived assets are left out. The summary's `error` count is the number of assets whose last evaluation errored — an overlay on the state buckets, not a state — and such a row is printed with `(evaluation error)` after its state. The response carries a `NextToken` when more records exist; pass it back as `--starting-token`. `--max-items` and `--starting-token` are rejected with `-a`, because the single-asset route is not paged.

A quarantined asset that a binding change reached prints `Awaiting Re-evaluation: under <schema>` (or, when the binding was removed, that the quarantine holds until a release or a new binding's evaluation): it stays quarantined until an evaluation under the binding now in force decides it. A quarantined asset whose evaluation is waiting for its pipeline rules stays quarantined too and prints `Awaiting Re-evaluation: an evaluation under <schema> is waiting for its pipeline rules (the quarantine holds until its verdict)` with `Last Evaluation Status: pending_pipeline`; `compliance quarantine list` keeps listing it, and `compliance evaluations` shows the pending evaluation.

:::note[A deleted database's history]
A deleted database's compliance data is read under `<databaseId>#deleted`. Pass it as typed, `-d '<databaseId>#deleted'` (quoted, so the shell does not read `#` as a comment), to `compliance state`, `compliance evaluations` and `compliance audit`, and to the `-d` filter of `compliance cascade list` and `compliance schema list`: every compliance command percent-encodes the ids it puts in a request, so type the `#` itself: `<databaseId>%23deleted` is read as the characters `%23`, not as `#`. A compliance command that changes something of a database id whose deleted data is still being moved fails with `The compliance data of a deleted database with this id is still being moved. Try again in a few minutes.` See [Deleted databases](../../concepts/compliance.md#deleted-databases).
:::

---

## compliance evaluations

List an asset's evaluation history, most recent first.

```bash
vamscli compliance evaluations [OPTIONS]
```

| Option                | Type    | Required | Description                                                         |
| --------------------- | ------- | -------- | ------------------------------------------------------------------- |
| `-d`, `--database-id` | TEXT    | Yes      | Database ID                                                         |
| `-a`, `--asset-id`    | TEXT    | Yes      | Asset ID                                                            |
| `--max-items`         | INTEGER | No       | Evaluations per page (the API applies 50 when omitted; at most 200) |
| `--starting-token`    | TEXT    | No       | Token for pagination (the previous page's `NextToken`)              |
| `--json-output`       | FLAG    | No       | Output raw JSON response                                            |

```bash
vamscli compliance evaluations -d my-database -a my-asset
vamscli compliance evaluations -d my-database -a my-asset --max-items 10
vamscli compliance evaluations -d my-database -a my-asset --starting-token "token123" --json-output
```

Each evaluation carries its `evaluationId`, `schemaName`, `evaluatedAt`, the `verdict` and `ruleResults` once complete, and — for an evaluation with pipeline rules — the `executionId` of the workflow execution behind it. A row with `hasRuleErrors` names in `errorRules` the rules whose tooling failed; they are printed as `! rule-name [enforcement] (error)` apart from the failed rules and are absent from `violations`, because they produced no verdict. A `pending_pipeline` evaluation lists its pipeline rules in `pipelineExecutions`; a rule whose entry is `waiting` (or `launching`) is printed as `Waiting: rule-name (waiting for a running execution of its workflow)`. No execution is named, because the running one may be another user's. The response carries a `NextToken` when more evaluations exist; pass it back as `--starting-token`. A row whose verdict was not applied (a release, an exception grant or a schema binding change made after it began, or an outcome that could not be written to the asset) prints its verdict and a line such as `Not applied: the asset was released after this evaluation began`; the asset's state is the one that decision left (`notApplied` and `notAppliedMessage` in `--json-output`).

---

## Quarantine Commands

---

## compliance quarantine list

List quarantined assets across every database the caller may read, one page per call.

```bash
vamscli compliance quarantine list [OPTIONS]
```

| Option                | Type    | Required | Description                                                                 |
| --------------------- | ------- | -------- | --------------------------------------------------------------------------- |
| `--max-items`         | INTEGER | No       | Quarantined assets per page (the API applies 100 when omitted; at most 200) |
| `--starting-token`    | TEXT    | No       | Token for pagination (the previous page's `NextToken`)                      |
| `-d`, `--database-id` | TEXT    | No       | Only the quarantined assets of this database                                |
| `--text`              | TEXT    | No       | Case-insensitive contains on the asset name or ID                           |
| `--json-output`       | FLAG    | No       | Output raw JSON response (`{"quarantinedAssets": [...], "NextToken": ...}`) |

```bash
vamscli compliance quarantine list
vamscli compliance quarantine list --max-items 20 --starting-token "token123"
vamscli compliance quarantine list -d my-database --text turbine
vamscli compliance quarantine list --json-output
```

Each asset prints `Quarantined At` (when its quarantine started; a binding change that keeps the quarantine does not move it) and `Updated` (the record's last change of any kind). `compliance state` prints them the same way.

The response carries a `NextToken` when more quarantined assets exist; pass it back as `--starting-token`. Each page is filtered to the caller's databases after it is read, so a page can be empty while a token is present — keep paging until no token is returned.

---

## compliance quarantine release

Release an asset from quarantine, returning it to the `compliant` state.

```bash
vamscli compliance quarantine release [OPTIONS]
```

| Option                | Type | Required | Description                        |
| --------------------- | ---- | -------- | ---------------------------------- |
| `-d`, `--database-id` | TEXT | Yes      | Database ID                        |
| `-a`, `--asset-id`    | TEXT | Yes      | Quarantined asset ID               |
| `--reason`            | TEXT | No       | Reason recorded in the audit trail |
| `--json-output`       | FLAG | No       | Output raw JSON response           |

```bash
vamscli compliance quarantine release -d my-database -a my-asset
vamscli compliance quarantine release -d my-database -a my-asset --reason "Source data corrected"
```

The next evaluation that begins after the release can quarantine the asset again; one already running when you release it records its verdict as not applied and leaves the asset released. Use `quarantine exception` to record a deliberate waiver. An asset that is not quarantined is refused, including one that left quarantine while the release was being made.

---

## compliance quarantine exception

Grant a quarantined asset an exception. The asset moves to the `exception` state with the justification, the granting user and the schema name and version the exception was granted against recorded on its compliance record and in the audit trail. The exception holds until it is revoked or superseded by an evaluation against another schema or version; meanwhile re-evaluations record their violations but never re-quarantine the asset.

```bash
vamscli compliance quarantine exception [OPTIONS]
```

| Option                | Type | Required | Description                         |
| --------------------- | ---- | -------- | ----------------------------------- |
| `-d`, `--database-id` | TEXT | Yes      | Database ID                         |
| `-a`, `--asset-id`    | TEXT | Yes      | Quarantined asset ID                |
| `--reason`            | TEXT | Yes      | Justification recorded on the asset |
| `--json-output`       | FLAG | No       | Output raw JSON response            |

```bash
vamscli compliance quarantine exception -d my-database -a my-asset --reason "Legacy part, waived by engineering"
```

---

## compliance quarantine revoke-exception

Revoke an asset's active exception. The asset returns to the state of its last evaluation — back into quarantine, with its quarantine reason restored and its subscribers notified, when that evaluation failed a `quarantine`-level rule; `pending_evaluation` when it has no recorded evaluation. The revocation is recorded as `exception_revoked`. An asset without an active exception is refused.

```bash
vamscli compliance quarantine revoke-exception [OPTIONS]
```

| Option                | Type | Required | Description              |
| --------------------- | ---- | -------- | ------------------------ |
| `-d`, `--database-id` | TEXT | Yes      | Database ID              |
| `-a`, `--asset-id`    | TEXT | Yes      | Asset ID                 |
| `--json-output`       | FLAG | No       | Output raw JSON response |

```bash
vamscli compliance quarantine revoke-exception -d my-database -a my-asset
```

---

## Cascade Commands

A cascade re-evaluates the dependents of a changed asset. By default it waits in `pending_approval` for `cascade approve` or `cascade reject`. At its approval timeout (`Approval Deadline`, 24 hours after creation) it is aborted with the reason `approval timed out`, and approving or rejecting it then fails with `Cascade approval timed out; the cascade was aborted`. The cascade an evaluation opens automatically for an asset with children is not duplicated: while one for that parent is pending approval and within its timeout, further evaluations of it open no new one. `cascade create` always opens a new cascade.

---

## compliance cascade list

List cascades, newest first, one page per call: those awaiting approval unless `--state` names another. Each row carries the `databaseId`, `assetId` and `assetName` of the asset that triggered it. Only cascades whose trigger asset's database the caller may read are listed.

```bash
vamscli compliance cascade list [OPTIONS]
```

| Option                | Type    | Required | Description                                                         |
| --------------------- | ------- | -------- | ------------------------------------------------------------------- |
| `--state`             | CHOICE  | No       | `pending_approval` (default), `executing`, `completed` or `aborted` |
| `-d`, `--database-id` | TEXT    | No       | Only cascades whose trigger asset is in this database               |
| `--text`              | TEXT    | No       | Case-insensitive contains on the trigger asset's name or ID         |
| `--max-items`         | INTEGER | No       | Cascades per page (at most 200)                                     |
| `--starting-token`    | TEXT    | No       | Token for pagination (the previous page's `NextToken`)              |
| `--json-output`       | FLAG    | No       | Output raw JSON response (`{"cascades": [...], "NextToken": ...}`)  |

```bash
vamscli compliance cascade list
vamscli compliance cascade list --state aborted -d my-database
vamscli compliance cascade list --json-output
```

The response carries a `NextToken` when more cascades exist; pass it back as `--starting-token`. Each page is filtered to the caller's databases after it is read, so a page can hold fewer cascades than `--max-items`, even none, while a token is printed: keep paging until no token is returned.

---

## compliance cascade get

Get a cascade's record and state (`pending_approval`, `executing`, `completed` or `aborted`), the trigger asset with its name, and one line per downstream node in evaluation order: the node asset's name, its `databaseId:assetId` and its status — a verdict, `skipped` (no bound schema, or the asset no longer exists), `skipped_not_authorized` (in a database the caller who started the cascade may not evaluate; not named), `skipped_archived` (archived when the cascade reached it; not evaluated; listed only for a caller who may see that archived asset), `superseded` (a newer evaluation of that asset had already started, so this one did not run; not an error) or `error`. A progress line above the nodes counts a node as evaluated only when its status is a verdict and gives the others apart, for example `Progress: 1 of 2 nodes evaluated; 1 skipped: not authorized` (skip reasons: `not authorized`, `archived`, `no bound schema or removed`, `superseded`; then the failed nodes and those remaining). A node in a database whose compliance you may not read, or an asset you may not read, is not listed; the progress line counts it last, for example `Progress: 1 of 1 nodes evaluated; 1 node you cannot access`, and a line under the nodes says it is not listed (the record's `unauthorizedNodes`). With `--json-output` the record carries `nodes`, `nodeNames` and `executionOrder` as JSON-encoded strings.

```bash
vamscli compliance cascade get [OPTIONS]
```

| Option               | Type | Required | Description              |
| -------------------- | ---- | -------- | ------------------------ |
| `-c`, `--cascade-id` | TEXT | Yes      | Cascade ID               |
| `--json-output`      | FLAG | No       | Output raw JSON response |

```bash
vamscli compliance cascade get -c 3f0c1b2e-7d4a-4f0e-9b1c-2a6d8e5f4c71
```

---

## compliance cascade create

Create a cascade for an asset's dependents.

```bash
vamscli compliance cascade create [OPTIONS]
```

| Option                | Type | Required | Description                                             |
| --------------------- | ---- | -------- | ------------------------------------------------------- |
| `-d`, `--database-id` | TEXT | Yes      | Database of the triggering asset                        |
| `-a`, `--asset-id`    | TEXT | Yes      | Asset whose dependents to re-evaluate                   |
| `--reason`            | TEXT | No       | Trigger reason recorded on the cascade                  |
| `--no-approval`       | FLAG | No       | Start executing at once instead of waiting for approval |
| `--json-output`       | FLAG | No       | Output raw JSON response                                |

```bash
vamscli compliance cascade create -d my-database -a my-asset
vamscli compliance cascade create -d my-database -a my-asset --reason "Geometry revised" --no-approval
```

:::note[--no-approval starts the cascade in the background]
With `--no-approval` the cascade is created in the `executing` state and the command returns its `cascadeId` and `state` at once; the evaluations run in the background and the response carries no result. Poll `compliance cascade get -c <id>` until the state is `completed` or `aborted` (an aborted cascade carries its `abortReason`). Each dependent is evaluated as by `compliance evaluate`, so a schema with pipeline rules starts one workflow execution per dependent.
:::

---

## compliance cascade approve

Approve a pending cascade and start its execution. The cascade moves to `executing` and the command returns its `cascadeId` and `state` at once; the evaluations run in the background, so poll `compliance cascade get -c <id>` until the state is `completed` or `aborted`.

```bash
vamscli compliance cascade approve [OPTIONS]
```

| Option               | Type | Required | Description                             |
| -------------------- | ---- | -------- | --------------------------------------- |
| `-c`, `--cascade-id` | TEXT | Yes      | Pending cascade ID                      |
| `--reason`           | TEXT | No       | Approval reason recorded on the cascade |
| `--json-output`      | FLAG | No       | Output raw JSON response                |

```bash
vamscli compliance cascade approve -c 3f0c1b2e-7d4a-4f0e-9b1c-2a6d8e5f4c71 --reason "Reviewed dependents"
```

---

## compliance cascade reject

Reject a pending cascade; it moves to `aborted` and nothing is executed.

```bash
vamscli compliance cascade reject [OPTIONS]
```

| Option               | Type | Required | Description                              |
| -------------------- | ---- | -------- | ---------------------------------------- |
| `-c`, `--cascade-id` | TEXT | Yes      | Pending cascade ID                       |
| `--reason`           | TEXT | No       | Rejection reason recorded on the cascade |
| `--json-output`      | FLAG | No       | Output raw JSON response                 |

```bash
vamscli compliance cascade reject -c 3f0c1b2e-7d4a-4f0e-9b1c-2a6d8e5f4c71 --reason "Dependents already re-evaluated"
```

Only a cascade in `pending_approval` can be approved or rejected; any other state is reported as not found.

---

## Audit Command

---

## compliance audit

Query the compliance audit trail: the global trail, optionally narrowed to one event type, or one asset's history. To search the VAMS audit logs (who did what to which entity), see [Audit Log Search](audit.md) and `vamscli audit search`.

```bash
vamscli compliance audit [OPTIONS]
```

| Option                | Type    | Required | Description                                                                |
| --------------------- | ------- | -------- | -------------------------------------------------------------------------- |
| `-d`, `--database-id` | TEXT    | No       | Only entries of this database (with `--asset-id`: one asset's history)     |
| `-a`, `--asset-id`    | TEXT    | No       | With `--database-id`: one asset's history                                  |
| `--event-type`        | TEXT    | No       | Only entries of this event type                                            |
| `--text`              | TEXT    | No       | Case-insensitive contains on the asset name at the time, asset ID or actor |
| `--start-date`        | TEXT    | No       | Earliest entry timestamp (ISO 8601)                                        |
| `--end-date`          | TEXT    | No       | Latest entry timestamp (ISO 8601)                                          |
| `--max-items`         | INTEGER | No       | Entries per page (the API applies 100 when omitted; at most 200)           |
| `--limit`             | INTEGER | No       | Alias of `--max-items`                                                     |
| `--starting-token`    | TEXT    | No       | Token for pagination (the previous page's `NextToken`)                     |
| `--json-output`       | FLAG    | No       | Output raw JSON response (`{"entries": [...], "NextToken": ...}`)          |

```bash
vamscli compliance audit
vamscli compliance audit --event-type quarantine_released --max-items 100
vamscli compliance audit -d my-database --text reviewer
vamscli compliance audit --start-date 2026-09-01T00:00:00Z --end-date 2026-09-30T23:59:59.999999Z
vamscli compliance audit --starting-token "token123"
vamscli compliance audit -d my-database -a my-asset
vamscli compliance audit -d my-database -a my-asset --json-output
```

Event types include `schema_bound_to_database`, `schema_bound_to_asset`, `schema_unbound_from_database`, `schema_unbound_from_asset`, `schema_deleted`, `compliance_check`, `evaluation_error` (a rule's tooling failed in an evaluation, or its schema could not be loaded; the details name the rules), `quarantine_released`, `exception_granted`, `cascade_triggered`, `cascade_approved`, `schema_binding_applied_to_asset` (one per asset a database binding change reached, with its previous and new state), `schema_binding_auto_eval_changed`, `schema_binding_apply_finished` (a database binding change finished applying in the background, with its outcome and totals), and for a deleted database `database_deleted`, `cascade_database_deleted` and `database_compliance_moved` (recorded under `<databaseId>#deleted`). `--database-id` and `--asset-id` are given together and read that asset's own history; with `--event-type` or `--text` as well, the command reads the global trail narrowed to that asset, because the per-asset route has no such filters.

:::note[The audit routes return one page per call]
Entries are returned most recent first, `--max-items` per page (`--limit` is the same option). The response carries a `NextToken` when more entries exist; pass it back as `--starting-token` with the same filters to read the next page. With `--database-id`, or when you may read only some databases, only those databases' entries are read, so other databases' entries never take a page's place. A page can still hold fewer entries than `--max-items`, even none, while a `NextToken` is printed, when `--text` or `--event-type` leave out most of the entries a call reads (each call reads a bounded part): keep paging until no token is printed. Without `--event-type` the global trail is one timestamp-ordered listing, so entries of different event types interleave by time; the token is opaque and belongs to the filters it was issued for.
:::

---

## Related Documentation

-   [Compliance user guide](../../user-guide/compliance.md) -- Schema format, enforcement levels, and the quarantine workflow
-   [Compliance concepts](../../concepts/compliance.md) -- How bindings, evaluation and cascades fit together
-   [Metadata Commands](metadata.md) -- The metadata schemas a metadata rule validates against
-   [Workflow Commands](workflows.md) -- The workflows a pipeline rule executes
