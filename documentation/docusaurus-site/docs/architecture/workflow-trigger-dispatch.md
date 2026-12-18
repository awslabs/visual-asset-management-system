# File-upload trigger dispatch: metrics, alarms and capacity

A workflow trigger of type `fileUpload` starts a workflow run when a file lands in an asset. This page describes how those launches are delivered, which Amazon CloudWatch metrics and alarms show whether they keep up, and how to measure how many launches per minute a deployment sustains.

## How launches are delivered

1. A file written to an asset publishes an `asset.file.uploaded` event to the VAMS orchestration bus.
2. A standing rule sends the event to the **WorkflowTriggerDispatchQueue** Amazon SQS queue.
3. The `workflowTriggerDispatch` Lambda function reads up to 10 messages at a time (waiting up to 3 seconds to fill a batch). For each file it finds the owning asset, matches the file against every enabled `fileUpload` trigger (file filters and database scope), skips a trigger whose workflow is archived, disabled or missing, and calls `executeWorkflowV2` once per remaining trigger.
4. A message that fails three times moves to **WorkflowTriggerDispatchDLQ**.

Each launch is a synchronous call, and the function handles the launches of one batch one after another. The launch rate of one dispatcher is therefore the number of launches per second of one `executeWorkflowV2` call, times the number of dispatcher invocations running at the same time. Launches the workflow's own concurrency restriction refuses (a run already holds the asset, file or file version) end that call quickly and are counted separately.

The dispatcher does not change when launches happen. The metrics and alarms below only report what it already decides.

## Metrics

The dispatcher writes one embedded-metric log line per invocation. The metrics are in the Amazon CloudWatch namespace `VAMS/WorkflowTriggerDispatch`, with the dimension `Deployment` (`<configuration name>-<app.baseStackName>-<Region>`, for example `vams-prod-us-east-1`; VAMS adds the deployment Region to the base stack name). Every metric is a count and every invocation reports all of them, so a quiet counter shows 0 rather than missing data. Read them with the **Sum** statistic over a period of 1 or 5 minutes.

| Metric                         | Counts                                                                                                                                                                                                                                                                                                                                                                                                                                      |
| ------------------------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `FilesSeen`                    | Uploaded objects found in the delivered events, including folder markers and reserved paths that are skipped.                                                                                                                                                                                                                                                                                                                               |
| `FilesResolved`                | Objects that belong to an asset. The difference to `FilesSeen` is files skipped by key (folder markers, VAMS-reserved folders and excluded patterns) and files in no asset's location, which the dispatcher logs at `INFO` as `... is not in any asset's location in bucket ...` with the attribution status. Neither kind has its own metric.                                                                                              |
| `LaunchesStarted`              | Workflow launches the execute handler accepted.                                                                                                                                                                                                                                                                                                                                                                                             |
| `LaunchesLockRefused`          | Launches the workflow's concurrency restriction refused. The restriction is working, so this is not an error. A high count for one workflow means uploads arrive faster than its runs finish.                                                                                                                                                                                                                                               |
| `LaunchesNotDispatchable`      | Fired triggers whose workflow is archived, disabled or has no record. No launch was attempted.                                                                                                                                                                                                                                                                                                                                              |
| `LaunchesExcludedByCapability` | Fired triggers dropped because the asset holds a capability the trigger excludes. It stays 0 until a trigger carries such an exclusion.                                                                                                                                                                                                                                                                                                     |
| `LaunchesRateDeferred`         | Launches held back by the workflow's `launchRate` and sent back to the queue with a delay. One count per deferral.                                                                                                                                                                                                                                                                                                                          |
| `LaunchesRateDeadLettered`     | Launches that stayed over a limit through every deferral and moved to the dead-letter queue with the reason `launchRateDeferLimit`. A redrive launches them.                                                                                                                                                                                                                                                                                |
| `LaunchesFailed`               | Launches that ended in an error status, returned no answer, or raised an error in the dispatcher. One count per launch attempted. The reason is in the function's log.                                                                                                                                                                                                                                                                      |
| `FilesDispatchFailed`          | Files whose dispatch raised an unexpected error outside a single launch. One count per file, whatever number of launches it lost, so do not add it to `LaunchesFailed`. The error is in the function's log.                                                                                                                                                                                                                                 |
| `MessagesRetried`              | Queue messages returned for another try because a bucket registration or an asset read could not be completed. Each receive counts the message's files in `FilesSeen` again, so `FilesSeen` overstates uploads by the files of retried messages; exact counting would need state per message id, which the dispatcher does not keep. Read `FilesSeen` as the work the dispatcher did, and `MessagesRetried` as the share that was repeated. |

The same counts are in the function's log summary line, `fileUpload dispatch: N file(s), M workflow(s) launched (...)`.

When several VAMS deployments share an account and Region, filter on the `Deployment` value.

## Alarms

The alarms are created with the core stack, in a fresh deployment and in an upgrade. They send no notification by themselves; attach your own alarm action (an Amazon SNS topic, for example) in the CloudWatch console or by composite alarm.

| Alarm                                               | Metric                                                                                                             | A breach means                                                                                                                                                                                                                                     |
| --------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------ | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `<core stack name>-workflowTriggerDispatchQueueAge` | `AWS/SQS` `ApproximateAgeOfOldestMessage` of the dispatch queue (Maximum, 5 minutes, above 900 seconds, 2 periods) | Launches are behind: the oldest upload event has waited more than 15 minutes. Find the cause with the metrics above: a high `LaunchesStarted` rate means the load is above capacity, a high `LaunchesFailed` means each launch is slow or failing. |
| `<core stack name>-workflowTriggerDispatchDlq`      | `AWS/SQS` `ApproximateNumberOfMessagesVisible` of the dead-letter queue (Maximum, 5 minutes, above 0)              | Upload events were not dispatched after three attempts, and the workflows they would start were not launched. Read the function's log for the error, fix the cause, then redrive the messages from the dead-letter queue.                          |

Both alarms treat missing data as healthy, because a queue with no activity reports no data.

## Capacity

### Measured on a test deployment, 2026-12-18

Three load phases ran against one deployment (upgraded from the previous release, customer-managed KMS key on, global VPC on, three system pipelines on with their auto triggers, the default five concurrent launch slots). Each phase wrote small CSV files into registered, bucket-synced assets.

| Phase | Shape                                    | Files | `FilesSeen` | `FilesResolved` | Dispatch queue messages | `LaunchesFailed` | `FilesDispatchFailed` | `MessagesRetried` |
| ----- | ---------------------------------------- | ----- | ----------- | --------------- | ----------------------- | ---------------- | --------------------- | ----------------- |
| 1     | 1 asset, 1 file every 4 s, 20 min        | 298   | 320         | 320             | 301                     | 0                | 0                     | 0                 |
| 2     | 1 asset, 2 files per second, 5 min       | 602   | 611         | 611             | 282                     | 0                | 0                     | 0                 |
| 3     | 50 assets, 1 file every 10 s each, 220 s | 1,096 | 1,287       | 1,287           | 322                     | 0                | 0                     | 0                 |

What healthy looked like under this load:

-   `FilesSeen` equals `FilesResolved` in every phase: every uploaded object belonged to an asset. `FilesSeen` is a little above the file count because the pipelines' own output files in the asset folders are also seen.
-   `LaunchesFailed`, `FilesDispatchFailed` and `MessagesRetried` stayed 0, `LaunchesRateDeferred` and `LaunchesRateDeadLettered` stayed 0, and no message reached **WorkflowTriggerDispatchDLQ**. Neither alarm changed state.
-   The dispatch queue carried 282 to 322 messages per phase, at most one per file, and fewer than one per file when uploads arrived in bursts (phase 2).

What these runs do not show: every trigger on these assets excluded them by capability, so `LaunchesExcludedByCapability` counted 299, 603 and 1,097 and `LaunchesStarted` stayed 0. The figures measure the dispatcher's read-and-match path at up to about 2 files per second on one asset and 5 files per second across 50 assets. They are not a launch rate. For the sustained launch rate of your workflows, measure it with the procedure below. Also not measured: AWS Glue requests, Amazon CloudWatch Logs ingestion, AWS Fargate and AWS KMS cost.

### Measuring your deployment

The deployment's sustained launch rate depends on the time one `executeWorkflowV2` call takes for your workflows, the Lambda concurrency the SQS event source reaches, and the concurrency restrictions of the workflows. Measure it on your deployment rather than relying on a general figure:

1. Pick a test database, an asset and a workflow with a `fileUpload` trigger whose runs are cheap (a workflow with a small pipeline). Note the account's Lambda concurrency limit.
2. Upload files to the asset at a steady rate, for example 1 file per second for 10 minutes. Raise the rate in steps (2, 5, 10 files per second) and keep each step long enough for the queue to settle.
3. For each step, read `LaunchesStarted` (Sum per minute) and the dispatch queue's `ApproximateAgeOfOldestMessage`. The sustained capacity is the highest `LaunchesStarted` per minute at which the oldest-message age stays flat. The rate above which the age climbs without bound is the ceiling.
4. Stop the upload and check that the age returns to 0, the dead-letter queue is empty and no lock row is left behind (`LaunchesLockRefused` falls to 0).

A trigger on a high-write source (an external bucket that receives many small files, for example) multiplies launches by the number of matching triggers. Narrow a trigger's file filters, or exclude paths, before raising capacity. A workflow with `perAsset` concurrency refuses a launch while a run holds the asset, so many files into one asset launch one run at a time and count as `LaunchesLockRefused`.

## Skipping assets by capability

A trigger's `excludeAssetCapabilities` lists capability ids. The dispatcher reads the capability list from the asset record it already reads to find the owning asset, so the check adds no read. When the asset holds any listed id, the trigger does not launch, no skipped-execution record is written (a record per file is the cost the setting removes), and `LaunchesExcludedByCapability` counts it. If the asset record cannot be read or its list is missing, the trigger fires as before. A manual run never passes through this check.

The exclusion applies from the moment the asset record holds the capability. Files uploaded before that still start their triggered workflows, and nothing stops a run that has already started.

Excluded assets get no automatic previews or metadata from that trigger, only manual runs. The triggers of the built-in system workflows are deployment-owned: an optional add-on can contribute exclusions for named system workflows while its feature is on (`infra/common/addonTriggerExclusions.ts`, merged with a core lane that ships empty and a custom lane for forks). The registration of each named workflow sends the list on every deploy, and sends an empty list when the feature is off, so the exclusion is removed on the next deploy. Deleting an entry has the same effect: the workflow is no longer named, the registration sends no list, and the import clears the list a previous deploy stored. The API refuses edits to the field on a system trigger.

## Launch rate limits

A workflow's `systemConfig.launchRate` (`perAssetPerMinute`, `perWorkflowPerMinute`) caps trigger launches per UTC minute; see [Trigger launch limits](../api/workflows.md#trigger-launch-limits). The counters are rows of the workflow execution lock table (a table with a time-to-live attribute and conditional writes that the concurrency locks and the vector reindex slots already use), so the setting adds no table. A launch over a cap re-enters the dispatch queue with a growing, jittered delay, at most 10 times, and then goes to the dead-letter queue with a reason. The `Dlq` alarm above fires for it. A held launch is checked against the trigger's capability exclusion again when it comes back, because the asset may have gained the capability meanwhile: an excluded launch is counted in `LaunchesExcludedByCapability` and does not start. A redrive gives each held launch a fresh budget of 10 deferrals, so one redrive launches the backlog subject only to the caps; a backlog larger than about an hour of the cap goes back to the dead-letter queue and a further redrive continues it. A launch that passes the counter and is then refused downstream keeps its slot for that minute. The per-workflow counter is a single DynamoDB item per minute (about 1,000 writes per second is the item limit), which is why a limit is capped at 6,000 launches per minute, 100 per second, with ten times that headroom for retries. A cap holds exactly within a minute; around a minute boundary a rolling 60 seconds can see twice the cap. A workflow with no `launchRate` reads and writes no counter.

### Measured behaviour, 2026-12-18

Measured on a test deployment (upgraded from the previous release, global VPC on, three system pipelines with auto triggers). A burst of 80 files was uploaded to one asset in about 20 seconds, once against a deploy-time limit and once against a user limit.

| Limit                                                        | Result                                                                                                                                                                                                                                                                                                      |
| ------------------------------------------------------------ | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Deploy-time `perWorkflowPerMinute 30` on a shipped workflow  | Starts per minute: 30, 30, 16, 4. All 80 runs succeeded, none dropped. `LaunchesRateDeferred` counted 233 deferrals (a held launch can be deferred more than once). The counter rows held `launchCount` 30 for the two full minutes. At one sample taken during the run the queue held 74 delayed messages. |
| User workflow, `perAssetPerMinute 10`, same burst, one asset | Starts per minute: 10 in each of the first five minutes, then 3, 9, 10 and a tail of 3, 2, 3 as the delays ran out. All 80 runs succeeded within about 14 minutes of the burst, none dropped.                                                                                                               |
| Held launch meets a capability exclusion                     | 80 files, 30 launched at once, 50 held. The asset gained a capability that a trigger excludes while they waited. All 50 were counted once in `LaunchesExcludedByCapability` when they came back and none started.                                                                                           |
| Dead-letter bound, `perAssetPerMinute 1`, 80 files           | 62 runs started, never more than 1 per minute, over about 64 minutes. The other 18 launches reached 10 deferrals and moved to the dispatch dead-letter queue (`LaunchesRateDeadLettered` 18), each with reason `launchRateDeferLimit`, 10 deferrals and the reason as a message attribute.                  |
| Re-send                                                      | The 18 messages were sent again to the dispatch queue. All 18 started with a fresh budget of 10 deferrals at no more than 1 per minute, over about 38 minutes, and none went back to the dead-letter queue.                                                                                                 |

Totals over the 2-hour run: `LaunchesStarted` 434, `LaunchesRateDeferred` 1,219, `LaunchesExcludedByCapability` 374, `LaunchesRateDeadLettered` 18. A workflow with no limit read and wrote no counter row.

The re-send used only the 18 messages of one workflow, because the dead-letter queue also held unrelated older messages that a whole-queue redrive would have replayed. Check what the queue holds before you redrive all of it. A limit that is low against the burst you expect takes long to drain: a cap of 1 per minute held 18 of 80 launches past the 10-deferral bound.

### Limiting the shipped workflows

The 3D Preview Thumbnail, Media Preview Thumbnail and system GenAI metadata workflows are read-only through the API, so their limits are set in the deployment configuration: `launchRate.perAssetPerMinute` and `launchRate.perWorkflowPerMinute` in `app.pipelines.usePreview3dThumbnail`, `app.pipelines.useMediaPreviews` and `app.pipelines.useSystemGenAiMetadata` (`0` is unlimited, the default; see the [configuration reference](../deployment/configuration-reference.md)). Each deploy writes the value into the workflow's `systemConfig.launchRate` and removes it when both fields are `0`. The system GenAI metadata limit protects Amazon Bedrock cost and throttling; the preview limits protect container capacity.
