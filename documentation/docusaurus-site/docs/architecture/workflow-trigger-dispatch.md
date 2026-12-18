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

The dispatcher writes one embedded-metric log line per invocation. The metrics are in the Amazon CloudWatch namespace `VAMS/WorkflowTriggerDispatch`, with the dimension `Deployment` (`<configuration name>-<app.baseStackName>`). Every metric is a count and every invocation reports all of them, so a quiet counter shows 0 rather than missing data. Read them with the **Sum** statistic over a period of 1 or 5 minutes.

| Metric                         | Counts                                                                                                                                                                                                                                                                                                                                                                                                                                      |
| ------------------------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `FilesSeen`                    | Uploaded objects found in the delivered events, including folder markers and reserved paths that are skipped.                                                                                                                                                                                                                                                                                                                               |
| `FilesResolved`                | Objects that belong to an asset. The difference to `FilesSeen` is files skipped by key (folder markers, VAMS-reserved folders and excluded patterns) and files in no asset's location, which the dispatcher logs at `INFO` as `... is not in any asset's location in bucket ...` with the attribution status. Neither kind has its own metric.                                                                                              |
| `LaunchesStarted`              | Workflow launches the execute handler accepted.                                                                                                                                                                                                                                                                                                                                                                                             |
| `LaunchesLockRefused`          | Launches the workflow's concurrency restriction refused. The restriction is working, so this is not an error. A high count for one workflow means uploads arrive faster than its runs finish.                                                                                                                                                                                                                                               |
| `LaunchesNotDispatchable`      | Fired triggers whose workflow is archived, disabled or has no record. No launch was attempted.                                                                                                                                                                                                                                                                                                                                              |
| `LaunchesExcludedByCapability` | Fired triggers dropped because the asset holds a capability the trigger excludes. It stays 0 until a trigger carries such an exclusion.                                                                                                                                                                                                                                                                                                     |
| `LaunchesRateDeferred`         | Launches held back by the workflow's `launchRate` and sent back to the queue with a delay. One count per deferral.                                                                            |
| `LaunchesRateDeadLettered`     | Launches that stayed over a limit through every deferral and moved to the dead-letter queue with the reason `launchRateDeferLimit`. A redrive launches them.                                  |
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

The deployment's sustained launch rate depends on the time one `executeWorkflowV2` call takes for your workflows, the Lambda concurrency the SQS event source reaches, and the concurrency restrictions of the workflows. Measure it on your deployment rather than relying on a general figure:

1. Pick a test database, an asset and a workflow with a `fileUpload` trigger whose runs are cheap (a workflow with a small pipeline). Note the account's Lambda concurrency limit.
2. Upload files to the asset at a steady rate, for example 1 file per second for 10 minutes. Raise the rate in steps (2, 5, 10 files per second) and keep each step long enough for the queue to settle.
3. For each step, read `LaunchesStarted` (Sum per minute) and the dispatch queue's `ApproximateAgeOfOldestMessage`. The sustained capacity is the highest `LaunchesStarted` per minute at which the oldest-message age stays flat. The rate above which the age climbs without bound is the ceiling.
4. Stop the upload and check that the age returns to 0, the dead-letter queue is empty and no lock row is left behind (`LaunchesLockRefused` falls to 0).

A trigger on a high-write source (an external bucket that receives many small files, for example) multiplies launches by the number of matching triggers. Narrow a trigger's file filters, or exclude paths, before raising capacity. A workflow with `perAsset` concurrency refuses a launch while a run holds the asset, so many files into one asset launch one run at a time and count as `LaunchesLockRefused`.

## Skipping assets by capability

A trigger's `excludeAssetCapabilities` lists capability ids. The dispatcher reads the capability list from the asset record it already reads to find the owning asset, so the check adds no read. When the asset holds any listed id, the trigger does not launch, no skipped-execution record is written (a record per file is the cost the setting removes), and `LaunchesExcludedByCapability` counts it. If the asset record cannot be read or its list is missing, the trigger fires as before. A manual run never passes through this check.

Excluded assets get no automatic previews or metadata from that trigger, only manual runs. The triggers of the built-in system workflows are deployment-owned: an optional add-on can contribute exclusions for named system workflows while its feature is on (`infra/common/addonTriggerExclusions.ts`, merged with a core lane that ships empty and a custom lane for forks). The registration of each named workflow sends the list on every deploy, and sends an empty list when the feature is off, so the exclusion is removed on the next deploy. Deleting an entry has the same effect: the workflow is no longer named, the registration sends no list, and the import clears the list a previous deploy stored. The API refuses edits to the field on a system trigger.

## Launch rate limits

A workflow's `systemConfig.launchRate` (`perAssetPerMinute`, `perWorkflowPerMinute`) caps trigger launches per UTC minute; see [Trigger launch limits](../api/workflows.md#trigger-launch-limits). The counters are rows of the workflow execution lock table (a table with a time-to-live attribute and conditional writes that the concurrency locks and the vector reindex slots already use), so the setting adds no table. A launch over a cap re-enters the dispatch queue with a growing, jittered delay, at most 10 times, and then goes to the dead-letter queue with a reason. The `Dlq` alarm above fires for it, and a redrive launches the held launches. A cap holds exactly within a minute; around a minute boundary a rolling 60 seconds can see twice the cap. A workflow with no `launchRate` reads and writes no counter.

### Limiting the shipped workflows

The 3D Preview Thumbnail, Media Preview Thumbnail and system GenAI metadata workflows are read-only through the API, so their limits are set in the deployment configuration: `launchRate.perAssetPerMinute` and `launchRate.perWorkflowPerMinute` in `app.pipelines.usePreview3dThumbnail`, `app.pipelines.useMediaPreviews` and `app.pipelines.useSystemGenAiMetadata` (`0` is unlimited, the default; see the [configuration reference](../deployment/configuration-reference.md)). Each deploy writes the value into the workflow's `systemConfig.launchRate` and removes it when both fields are `0`. The system GenAI metadata limit protects Amazon Bedrock cost and throttling; the preview limits protect container capacity.
