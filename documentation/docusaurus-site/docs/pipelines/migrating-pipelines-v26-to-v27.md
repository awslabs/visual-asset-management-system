---
sidebar_label: Migrating pipelines (v2.6 → v2.7)
title: Migrating custom pipelines from v2.6 to v2.7
---

# Migrating custom pipelines from v2.6 to v2.7

A custom or fork pipeline written for v2.6.7 keeps working on v2.7.0. This page lists the differences such a pipeline, a fork, or a script that drives executions can see, so you can check your code against each one. [Building custom pipelines](custom-pipelines.md) is the reference for the current contract; the deployment and data migration steps are in [Update the solution](../deployment/update-the-solution.md#v26-to-v27).

:::info[Who needs this]
Authors of custom pipelines, maintainers of a fork, and anyone whose scripts or connectors read execution records. If every pipeline in your deployment is a VAMS built-in and nothing reads the executions API, nothing here applies.
:::

## Differences from v2.6.7

-   **`jobName` differs on every run.** The input configuration's `jobName` and the `{{jobName}}` tag are `<stepJobName>-<pipelineExecutionId>` (at most 80 characters of letters, numbers, hyphens and underscores). In v2.6.7 they were the step's stored name, the same on every run. A pipeline that used `jobName` as a stable identifier for the step (an idempotency key, a cache folder or a job-definition lookup) now sees a new value for each run. The output location keeps the stored step name, so outputs did not move.
-   **A function error in a synchronous Lambda pipeline is not retried.** Pipeline task states retry only transient delivery errors. v2.6.7 retried every error of a fire-and-forget step up to the default attempts. Make the Lambda function retry its own transient calls. Callback pipelines are not affected. A workflow takes the new retry settings when VAMS redeploys it: at its first launch after the update, after a pipeline change, or after an edit.
-   **Steps 2 and later are checked when the run reaches them.** A chain that v2.6.7 refused at launch with `400` now starts and ends `FAILED` at the step transition, with a reason that names the step. A script that tested a chain by launching it must read the run's result instead. Passing two or more files to a later step that takes one file is refused at launch.
-   **Validation messages list allowed values with commas.** A message reads `must be one of: a, b` where v2.6.7 printed a Python tuple, `must be one of ('a', 'b')`. The status code is the same. VamsCLI and the MCP server show the API's text as it is, so match the new wording in a script.
-   **Executions have a new terminal status, `SKIPPED`.** VAMS records a `fileUpload` trigger launch that a concurrency restriction refused, or whose workflow could not be brought up to date, as a `SKIPPED` execution with a count (`skippedLaunchCount`), the cause (`skipScope`) and the reason (`skipReason`). Execution list and detail responses also carry `isSystem`, `skip` and `outputTypes`. A client that polls until it sees a known final status must treat `SKIPPED` as final.
-   **The execution input carries a smaller request context.** `executingRequestContext` in the AWS Step Functions input holds the launching request's `authorizer` and an `http` block with its method and path. In v2.6.7 it was the request's whole API Gateway request context, including the caller's source IP address and user agent. A fork that reads other fields of it from the raw state input must stop relying on them. The payload your Lambda function receives is unchanged.
-   **Runs that are active during the update take no lock.** A run started on v2.6.7 and still running when v2.7.0 is deployed holds no execution lock, so a workflow with `concurrencyRestriction` `perAsset`, `perInputFile` or `perInputFileVersion` accepts a launch beside it. Abort restricted runs, or wait for them to finish, before the update.
