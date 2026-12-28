/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The one list of functions that may send to the usage metrics queue (#3103). Every guard that says
 * "no other function can send to the queue" reads this module, so a new producer is added here once
 * and every test, including the ones of slices not yet merged together, stays in step.
 */

/** Download side: the file download, the stream, the zip download and the asset export functions. */
export const DOWNLOAD_PRODUCERS = [
    "handlers.assets.downloadAsset.lambda_handler",
    "handlers.assets.streamAsset.lambda_handler",
    "handlers.assets.zipDownloadService.lambda_handler",
    "handlers.assets.assetExportService.lambda_handler",
];

/** The asset files function queues the rest of a folder-wide archive or delete of file rows. */
export const FILE_ROW_PRODUCERS = ["handlers.assets.assetFiles.lambda_handler"];

/** Upload and workflow-run side: the functions that count an upload or a workflow run. */
export const UPLOAD_WORKFLOW_PRODUCERS = [
    "handlers.assets.uploadFile.lambda_handler",
    "handlers.assets.sqsUploadFileLarge.lambda_handler",
    "handlers.assets.largeObjectCopy.lambda_handler",
    "handlers.indexing.sqsBucketSync.lambda_handler_created",
    "handlers.workflows.executeWorkflow.lambda_handler",
];

/** The favorites service and cleanup consumer send the database roll-up event only. */
export const FAVORITES_PRODUCERS = [
    "handlers.usageMetrics.favoritesService.lambda_handler",
    "handlers.usageMetrics.favoritesCleanup.lambda_handler",
];

/** The aggregator queues the next page of a folder-wide file operation (it also consumes the queue). */
export const AGGREGATOR_SENDER = ["handlers.usageMetrics.usageMetricsAggregator.lambda_handler"];

/** Every function allowed to hold `sqs:SendMessage` on the usage metrics queue. */
export const ALL_QUEUE_SENDERS = [
    ...DOWNLOAD_PRODUCERS,
    ...FILE_ROW_PRODUCERS,
    ...UPLOAD_WORKFLOW_PRODUCERS,
    ...FAVORITES_PRODUCERS,
    ...AGGREGATOR_SENDER,
];
