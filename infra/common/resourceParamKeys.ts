/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Canonical SSM parameter key suffixes (relative to config.resourceNamesSSMParamPrefix)
 * for every fixed-name deployment resource distributed to backend Lambda functions.
 * The dynamoTables, s3Buckets, and cloudwatchLogGroups categories are mirrored by
 * backend/backend/common/resourceNames.py — keep those lists identical. The
 * dynamoTablesLegacy, lambdaFunctions and integration categories are consumed by
 * deployment tooling, data-migration tooling and externally owned pipeline bridge stacks
 * (mirrored by infra/deploymentDataMigration/tools/ssm_resource_lookup.py), not through
 * backend/common/resourceNames.py; lambdaFunctions.largeObjectCopyEngine is also resolved by the
 * workflow output step through backend/common/resourceNames.py (the key is
 * ENGINE_FUNCTION_RESOURCE_KEY in backend/common/largeObjectCopy.py).
 *
 * The openSearch, web and location categories are deploy-time values that stacks built after the
 * resource-name stack publish (publishLateCoreResourceName(), lateCoreResourceNames.ts), each only
 * when its feature is deployed. Their backend mirror is backend/backend/common/deployTimeValues.py,
 * not resourceNames.py. The parameters that held these values before (aos/*, web/deployedUrl and
 * location/apiKeyArn beside the prefix) stay published for the reindexer, the data-migration
 * tooling and add-ons.
 */
export const RESOURCE_PARAM_KEYS = {
    dynamoTables: {
        appFeatureEnabledStorage: "dynamoTables/appFeatureEnabledStorage",
        assetLinksStorageV2: "dynamoTables/assetLinksStorageV2",
        assetLinksMetadataStorage: "dynamoTables/assetLinksMetadataStorage",
        assetStorage: "dynamoTables/assetStorage",
        assetUploadsStorage: "dynamoTables/assetUploadsStorage",
        assetVersionsStorage: "dynamoTables/assetVersionsStorage",
        assetFileVersionsStorage: "dynamoTables/assetFileVersionsStorage",
        assetFileVersionHistoryStorage: "dynamoTables/assetFileVersionHistoryStorage",
        assetHistoryStorage: "dynamoTables/assetHistoryStorage",
        syncTrackingOutboundStorage: "dynamoTables/syncTrackingOutboundStorage",
        assetFileMetadataVersionsStorage: "dynamoTables/assetFileMetadataVersionsStorage",
        assetFileMetadataStorage: "dynamoTables/assetFileMetadataStorage",
        authEntitiesStorage: "dynamoTables/authEntitiesStorage",
        commentStorage: "dynamoTables/commentStorage",
        constraintsStorage: "dynamoTables/constraintsStorage",
        databaseStorage: "dynamoTables/databaseStorage",
        metadataSchemaStorageV2: "dynamoTables/metadataSchemaStorageV2",
        databaseMetadataStorage: "dynamoTables/databaseMetadataStorage",
        fileAttributeStorage: "dynamoTables/fileAttributeStorage",
        pipelineStorage: "dynamoTables/pipelineStorage",
        rolesStorage: "dynamoTables/rolesStorage",
        s3AssetBucketsStorage: "dynamoTables/s3AssetBucketsStorage",
        subscriptionsStorage: "dynamoTables/subscriptionsStorage",
        tagStorage: "dynamoTables/tagStorage",
        tagTypeStorage: "dynamoTables/tagTypeStorage",
        userRolesStorage: "dynamoTables/userRolesStorage",
        userStorage: "dynamoTables/userStorage",
        workflowExecutionsStorage: "dynamoTables/workflowExecutionsStorage",
        apiKeyStorage: "dynamoTables/apiKeyStorage", // pragma: allowlist secret
        workflowStorage: "dynamoTables/workflowStorage",
        // Workflow-execution V2 data model tables
        workflowExecutionsStorageV2: "dynamoTables/workflowExecutionsStorageV2",
        workflowExecutionInputsStorage: "dynamoTables/workflowExecutionInputsStorage",
        workflowExecutionConfigurationStorage: "dynamoTables/workflowExecutionConfigurationStorage",
        pipelineExecutionsStorage: "dynamoTables/pipelineExecutionsStorage",
        pipelineExecutionInputFilesStorage: "dynamoTables/pipelineExecutionInputFilesStorage",
        pipelineExecutionInputMetadataStorage: "dynamoTables/pipelineExecutionInputMetadataStorage",
        pipelineExecutionInputConfigurationStorage:
            "dynamoTables/pipelineExecutionInputConfigurationStorage",
        pipelineExecutionOutputFilesStorage: "dynamoTables/pipelineExecutionOutputFilesStorage",
        pipelineExecutionOutputMetadataStorage:
            "dynamoTables/pipelineExecutionOutputMetadataStorage",
        pipelineExecutionOutputResultsStorage: "dynamoTables/pipelineExecutionOutputResultsStorage",
        pipelineExecutionLogsStorage: "dynamoTables/pipelineExecutionLogsStorage",
        // Pipeline + workflow V2 data model tables
        pipelineStorageV2: "dynamoTables/pipelineStorageV2",
        pipelineTemplatesStorage: "dynamoTables/pipelineTemplatesStorage",
        pipelineTemplateTagSchemaStorage: "dynamoTables/pipelineTemplateTagSchemaStorage",
        workflowStorageV2: "dynamoTables/workflowStorageV2",
        workflowTriggersStorage: "dynamoTables/workflowTriggersStorage",
        workflowExecutionLocksStorage: "dynamoTables/workflowExecutionLocksStorage",
        // Vector search tables
        vectorEmbeddingsStorage: "dynamoTables/vectorEmbeddingsStorage",
        largeObjectCopyJobsStorage: "dynamoTables/largeObjectCopyJobsStorage",
        zipDownloadRequestsStorage: "dynamoTables/zipDownloadRequestsStorage",
        auditLogQueriesStorage: "dynamoTables/auditLogQueriesStorage",
        // Compliance tables
        complianceSchemaStorage: "dynamoTables/complianceSchemaStorage",
        complianceAssetStateStorage: "dynamoTables/complianceAssetStateStorage",
        complianceEvaluationStorage: "dynamoTables/complianceEvaluationStorage",
        complianceCascadeStorage: "dynamoTables/complianceCascadeStorage",
        complianceAuditStorage: "dynamoTables/complianceAuditStorage",
        // Usage metrics and favorites (#3103)
        usageMetricsStorage: "dynamoTables/usageMetricsStorage",
        userFavoritesStorage: "dynamoTables/userFavoritesStorage",
    },
    // Deprecated tables retained for data migration only (no handler reads them)
    dynamoTablesLegacy: {
        assetVersionsStorageV1: "dynamoTables/legacy/assetVersionsStorageV1",
        assetFileVersionsStorageV1: "dynamoTables/legacy/assetFileVersionsStorageV1",
        assetLinksStorage: "dynamoTables/legacy/assetLinksStorage",
        metadataStorage: "dynamoTables/legacy/metadataStorage",
        metadataSchemaStorage: "dynamoTables/legacy/metadataSchemaStorage",
        tagStorage: "dynamoTables/legacy/tagStorage",
        tagTypeStorage: "dynamoTables/legacy/tagTypeStorage",
        commentStorageV1: "dynamoTables/legacy/commentStorageV1",
        subscriptionsStorageV1: "dynamoTables/legacy/subscriptionsStorageV1",
    },
    // Lambda function names consumed by data-migration tooling and external bridge stacks
    lambdaFunctions: {
        crOsReindexer: "lambdaFunctions/crOsReindexer",
        vectorReindexer: "lambdaFunctions/vectorReindexer",
        importGlobalPipelineWorkflow: "lambdaFunctions/importGlobalPipelineWorkflow",
        // The large object copy engine, resolved by the workflow output step through the backend
        // resource-name resolver (it cannot take the name as an environment variable: the engine
        // references it).
        largeObjectCopyEngine: "lambdaFunctions/largeObjectCopyEngine",
        // The rules reconcile of the run-time bucket ingest (#1735), published by the storage stack
        // only when app.assetBuckets.runtimeRegistration.enabled is true; resolved by the bucket
        // routes through the backend resource-name resolver (backend common/runtimeBucketEvents.py
        // RULES_FUNCTION_RESOURCE_KEY), whose callers also get it as an environment variable.
        runtimeBucketRules: "lambdaFunctions/runtimeBucketRules",
        // The validation function of buckets registered at run time (#1735), published by ApiBuilder3
        // only when app.assetBuckets.runtimeRegistration.enabled is true; resolved by the bucket routes
        // through the backend resource-name resolver (backend common/runtimeBucketEvents.py
        // VALIDATION_FUNCTION_RESOURCE_KEY), which also get it as an environment variable.
        bucketValidation: "lambdaFunctions/bucketValidation",
    },
    // Integration surface an externally owned pipeline bridge stack resolves at deploy time
    integration: {
        orchestrationBusArn: "integration/orchestrationBusArn",
        orchestrationEventSourcePrefix: "integration/orchestrationEventSourcePrefix",
        workflowExecutionRoleArn: "integration/workflowExecutionRoleArn",
    },
    s3Buckets: {
        assetAuxiliary: "s3Buckets/assetAuxiliary",
        artefacts: "s3Buckets/artefacts",
    },
    // SQS queue URLs a handler sends to (a queue URL is not a secret: it carries no credential)
    sqsQueues: {
        usageMetricsQueue: "sqsQueues/usageMetricsQueue",
    },
    cloudwatchLogGroups: {
        auditAuthentication: "cloudwatchLogGroups/auditAuthentication",
        auditAuthorization: "cloudwatchLogGroups/auditAuthorization",
        auditFileUpload: "cloudwatchLogGroups/auditFileUpload",
        auditFileDownload: "cloudwatchLogGroups/auditFileDownload",
        auditFileDownloadStreamed: "cloudwatchLogGroups/auditFileDownloadStreamed",
        auditAuthOther: "cloudwatchLogGroups/auditAuthOther",
        auditAuthChanges: "cloudwatchLogGroups/auditAuthChanges",
        auditActions: "cloudwatchLogGroups/auditActions",
        auditErrors: "cloudwatchLogGroups/auditErrors",
    },
    // Deploy-time values of the search, web and map stacks (see the header comment)
    openSearch: {
        endpoint: "openSearch/endpoint",
        assetIndexName: "openSearch/assetIndexName",
        fileIndexName: "openSearch/fileIndexName",
    },
    web: {
        deployedUrl: "web/deployedUrl",
        // The web app's bucket and its access-log bucket, published by StaticWeb only when
        // app.assetBuckets.runtimeRegistration.enabled is true: the bucket routes and the validation
        // refuse to register them (backend common/runtimeBucketEvents.py vams_owned_bucket_names).
        bucketName: "web/bucketName",
        accessLogsBucketName: "web/accessLogsBucketName",
    },
    location: {
        apiKeyArn: "location/apiKeyArn", // pragma: allowlist secret - constant, a parameter name, not a value
    },
    // Values the CDK deployment itself reads at deploy time (no handler and no tooling reads them; they are in
    // neither resourceNames.py nor the chunk parameters). The stream ARN of the usage metrics table (#3103),
    // published by the storage stack and read by the search stack's usage metrics index sync through an
    // SSM-typed CloudFormation parameter, so the storage stack exports no stream ARN Output.
    deployOnly: {
        usageMetricsStreamArn: "deployOnly/usageMetricsStreamArn",
    },
} as const;
