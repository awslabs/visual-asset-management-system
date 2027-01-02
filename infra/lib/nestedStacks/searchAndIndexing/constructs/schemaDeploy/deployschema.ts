/*
 * Copyright 2024 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */
import { Handler } from "aws-lambda";
import { Client } from "@opensearch-project/opensearch";
import { AwsSigv4Signer } from "@opensearch-project/opensearch/aws";
import { defaultProvider } from "@aws-sdk/credential-provider-node";

import {
    SSMClient,
    PutParameterCommand,
    GetParameterCommand,
    DeleteParameterCommand,
} from "@aws-sdk/client-ssm"; // ES Modules import

const setIndexNameSSM = async (paramName: string, indexName: string) => {
    const client = new SSMClient({});
    const command = new PutParameterCommand({
        // PutParameterRequest
        Name: paramName,
        Description: "The indexName in OpenSearch Service for " + paramName,
        Value: indexName, // required
        Type: "String",
        Overwrite: true,
    });
    const response = await client.send(command);
    console.log("indexName SSM response", response);
};

const setEndpointSSM = async (paramName: string, value: string | undefined) => {
    if (!value) {
        return;
    }
    const client = new SSMClient({});
    const command = new PutParameterCommand({
        // PutParameterRequest
        Name: paramName,
        Description: "The endpoint of the OpenSearch Service in " + paramName,
        Value: value, // required
        Type: "String",
        Overwrite: true,
    });
    const response = await client.send(command);
    console.log("endpoint SSM response", response);
};

/**
 * Get the OpenSearch index mapping schema for dual-index system with flat object fields
 * This schema uses flat_object type for metadata (MD_) and attributes (AB_) to prevent field explosion
 */
/**
 * Lower-cased copies of the metadata and attribute values (#1302). `MD_` / `AB_` are flat_object fields and
 * a case-insensitive wildcard on their `_value` matches nothing on OpenSearch 3.x, so the indexers also write
 * each value, lower-cased, into these plain keyword arrays (common/indexing/valueCopies.py); a search lower-cases
 * its term and sends a wildcard on them. The same on every engine, and no existing field changes type, so an
 * existing index only gains the fields (see `addValueCopyFields`) and the old clauses keep matching until the
 * documents are re-indexed. ignore_above keeps one very long value from failing its document.
 */
export const VALUE_COPY_IGNORE_ABOVE = 8191;
export const getValueCopyProperties = (indexType: "asset" | "file") => ({
    txt_md_values: { type: "keyword", ignore_above: VALUE_COPY_IGNORE_ABOVE },
    ...(indexType === "file"
        ? { txt_ab_values: { type: "keyword", ignore_above: VALUE_COPY_IGNORE_ABOVE } }
        : {}),
});

/**
 * Usage counter fields (#3103), the names backend `common/usageMetricsIndex.field_specs` derives from the
 * metric registry (`backend/tests/common/test_usageMetricsIndex.py` fails when the two drift). Counts are
 * long; last times are dates in the format the counter rows store (ISO 8601 with milliseconds and `Z`), which
 * the dynamic `date_*` template would refuse. The last actor is never indexed. Added to a new index with its
 * schema and to an existing one by putMapping on every deploy (new fields only, so no reindex is needed).
 */
const USAGE_DATE_FORMAT = "strict_date_optional_time||epoch_millis";
const USAGE_ASSET_COUNTS = [
    "num_um_dl_count",
    "num_um_dl_filecount",
    "num_um_dlviewer_count",
    "num_um_dlviewer_filecount",
    "num_um_ul_count",
    "num_um_wf_count",
    "num_um_fav_count",
];
const USAGE_ASSET_DATES = [
    "date_um_dl_last",
    "date_um_dlviewer_last",
    "date_um_ul_last",
    "date_um_wf_last",
];
const USAGE_FILE_COUNTS = ["num_um_dl_count", "num_um_dlviewer_count"];
const USAGE_FILE_DATES = ["date_um_dl_last", "date_um_dlviewer_last"];

export const getUsageMetricsProperties = (indexType: "asset" | "file") => {
    const counts = indexType === "asset" ? USAGE_ASSET_COUNTS : USAGE_FILE_COUNTS;
    const dates = indexType === "asset" ? USAGE_ASSET_DATES : USAGE_FILE_DATES;
    const properties: Record<string, { type: string; format?: string }> = {};
    for (const name of counts) properties[name] = { type: "long" };
    for (const name of dates) properties[name] = { type: "date", format: USAGE_DATE_FORMAT };
    return properties;
};

const getDualIndexMappingSchema = (
    indexType: "asset" | "file",
    numberOfReplicas: number,
    numberOfShards: number
) => {
    const baseMapping = {
        mappings: {
            dynamic_templates: [
                {
                    core_strings: {
                        match_mapping_type: "string",
                        match: "str_*",
                        mapping: {
                            type: "text",
                            fields: {
                                keyword: {
                                    type: "keyword",
                                },
                            },
                        },
                    },
                },
                {
                    core_numeric: {
                        match: "num_*",
                        mapping: {
                            type: "long",
                        },
                    },
                },
                {
                    core_boolean: {
                        match: "bool_*",
                        mapping: {
                            type: "boolean",
                        },
                    },
                },
                {
                    core_dates: {
                        match: "date_*",
                        mapping: {
                            type: "date",
                            format: "yyyy-MM-dd'T'HH:mm:ss||yyyy-MM-dd||epoch_millis",
                        },
                    },
                },
                {
                    core_lists: {
                        match: "list_*",
                        mapping: {
                            type: "text",
                            fields: {
                                keyword: {
                                    type: "keyword",
                                },
                            },
                        },
                    },
                },
            ],
            properties: {
                _rectype: {
                    type: "keyword",
                },
                // Flat object for all metadata fields - prevents field explosion
                MD_: {
                    type: "flat_object",
                },
                // Geo shape derived from metadata (location key, or lat/lon/altitude fields).
                // Populated by indexers; supports Point and Polygon/MultiPolygon GeoJSON.
                geo_MD_location: {
                    type: "geo_shape",
                },
                ...getValueCopyProperties(indexType),
                ...getUsageMetricsProperties(indexType),
            } as any,
        },
        settings: {
            number_of_shards: numberOfShards,
            number_of_replicas: numberOfReplicas,
            analysis: {
                analyzer: {
                    default: {
                        type: "standard",
                    },
                },
            },
        },
    };

    // Add index-specific properties - using multi-field mapping for maximum flexibility
    if (indexType === "asset") {
        (baseMapping.mappings.properties as any) = {
            ...baseMapping.mappings.properties,
            str_databaseid: { type: "text", fields: { keyword: { type: "keyword" } } },
            str_assetid: { type: "text", fields: { keyword: { type: "keyword" } } },
            str_assetname: { type: "text", fields: { keyword: { type: "keyword" } } },
            str_assettype: { type: "text", fields: { keyword: { type: "keyword" } } },
            str_description: { type: "text", fields: { keyword: { type: "keyword" } } },
            str_bucketid: { type: "text", fields: { keyword: { type: "keyword" } } },
            str_bucketname: { type: "text", fields: { keyword: { type: "keyword" } } },
            str_bucketprefix: { type: "text", fields: { keyword: { type: "keyword" } } },
            str_asset_version_id: { type: "text", fields: { keyword: { type: "keyword" } } },
            str_asset_version_comment: { type: "text", fields: { keyword: { type: "keyword" } } },
            bool_isdistributable: { type: "boolean" },
            list_tags: { type: "text", fields: { keyword: { type: "keyword" } } },
            date_asset_version_createdate: { type: "date" },
            bool_has_asset_children: { type: "boolean" },
            bool_has_asset_parents: { type: "boolean" },
            bool_has_assets_related: { type: "boolean" },
            bool_archived: { type: "boolean" },
        };
    } else if (indexType === "file") {
        (baseMapping.mappings.properties as any) = {
            ...baseMapping.mappings.properties,
            str_key: { type: "text", fields: { keyword: { type: "keyword" } } },
            str_databaseid: { type: "text", fields: { keyword: { type: "keyword" } } },
            str_assetid: { type: "text", fields: { keyword: { type: "keyword" } } },
            str_assetname: { type: "text", fields: { keyword: { type: "keyword" } } },
            str_bucketid: { type: "text", fields: { keyword: { type: "keyword" } } },
            str_bucketname: { type: "text", fields: { keyword: { type: "keyword" } } },
            str_bucketprefix: { type: "text", fields: { keyword: { type: "keyword" } } },
            str_fileext: { type: "text", fields: { keyword: { type: "keyword" } } },
            str_etag: { type: "text", fields: { keyword: { type: "keyword" } } },
            str_s3_version_id: { type: "text", fields: { keyword: { type: "keyword" } } },
            date_lastmodified: { type: "date" },
            num_filesize: { type: "long" },
            bool_archived: { type: "boolean" },
            list_tags: { type: "text", fields: { keyword: { type: "keyword" } } },
            // Flat object for all attribute fields (file index only) - prevents field explosion
            AB_: { type: "flat_object" },
        };
    }

    return baseMapping;
};

const sleep = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms));

/**
 * Poll the OpenSearch endpoint until it responds, to absorb the propagation/cold-start delay of a
 * freshly-created collection or VPC endpoint. Retries with linear backoff for up to ~11 minutes (well within
 * the function's timeout), then throws so the failure surfaces rather than hanging on the first index call.
 */
const waitForEndpointReady = async (client: Client): Promise<void> => {
    const maxAttempts = 60;
    const delayMs = 10000;
    let lastError: unknown;

    for (let attempt = 1; attempt <= maxAttempts; attempt++) {
        try {
            // A lightweight call that requires the data plane to be serving. indices.exists on a sentinel
            // index returns quickly (true/false) once the endpoint is reachable and warm.
            await client.indices.exists({ index: "vams-readiness-probe" });
            console.log(`OpenSearch endpoint reachable after ${attempt} attempt(s)`);
            return;
        } catch (error) {
            lastError = error;
            console.log(
                `OpenSearch endpoint not ready yet (attempt ${attempt}/${maxAttempts}): ${error}`
            );
            if (attempt < maxAttempts) {
                await sleep(delayMs);
            }
        }
    }

    throw new Error(
        `OpenSearch endpoint did not become reachable after ${maxAttempts} attempts: ${lastError}`
    );
};

/**
 * Delete the endpoint and index-name parameters this resource wrote, when OpenSearch is turned off (#1485).
 *
 * The parameters are deleted only while the endpoint parameter still holds THIS resource's endpoint. A
 * switch between serverless and provisioned search creates the new resource first, which writes its own
 * endpoint, and CloudFormation then deletes the old one: its endpoint no longer matches, so the new
 * deployment's parameters stay. A parameter that is already gone is not an error, and no failure here
 * fails the delete (a stack delete must not stop on a parameter).
 */
export const removeSsmParametersIfOwned = async (
    properties: any,
    client: Pick<SSMClient, "send"> = new SSMClient({})
): Promise<"deleted" | "kept" | "absent" | "skipped" | "error"> => {
    const endpointParam: string | undefined = properties?.endpointSSMParam;
    const ownEndpoint: string | undefined =
        properties?.collectionEndpoint ?? properties?.domainEndpoint;
    if (!endpointParam || !ownEndpoint) {
        return "skipped";
    }
    try {
        const current = await client.send(new GetParameterCommand({ Name: endpointParam }));
        if (current.Parameter?.Value !== ownEndpoint) {
            console.log("The endpoint parameter names another deployment's endpoint; keeping it");
            return "kept";
        }
    } catch (error: any) {
        if (error?.name === "ParameterNotFound") {
            return "absent";
        }
        console.warn(`Could not read ${endpointParam}; leaving the parameters in place: ${error}`);
        return "error";
    }
    let result: "deleted" | "error" = "deleted";
    const names = [
        endpointParam,
        properties?.assetIndexNameSSMParam,
        properties?.fileIndexNameSSMParam,
    ].filter((name): name is string => !!name);
    for (const name of names) {
        try {
            await client.send(new DeleteParameterCommand({ Name: name }));
        } catch (error: any) {
            if (error?.name !== "ParameterNotFound") {
                console.warn(`Could not delete ${name}: ${error}`);
                result = "error";
            }
        }
    }
    return result;
};

export const handler: Handler = async function (event: any) {
    console.log("the event ", event);

    if (event.RequestType === "Delete") {
        const outcome = await removeSsmParametersIfOwned(event?.ResourceProperties);
        console.log("SSM parameter cleanup:", outcome);
        return {
            StackId: event.StackId,
            RequestId: event.RequestId,
            LogicalResourceId: event.LogicalResourceId,
            PhysicalResourceId: event.PhysicalResourceId,
            Status: "SUCCESS",
            Reason: "Delete: the OpenSearch endpoint and index name parameters were removed when this deployment still owned them",
        };
    }

    // Extract properties for dual index deployment
    const assetIndexName = event?.ResourceProperties?.assetIndexName;
    const fileIndexName = event?.ResourceProperties?.fileIndexName;
    const endpointSSMParam = event?.ResourceProperties?.endpointSSMParam;
    const assetIndexNameSSMParam = event?.ResourceProperties?.assetIndexNameSSMParam;
    const fileIndexNameSSMParam = event?.ResourceProperties?.fileIndexNameSSMParam;
    // Index replica count. Defaults to 0 (single copy) when not provided (e.g. serverless). A 3-AZ
    // provisioned domain with Multi-AZ with Standby passes 2 (3 copies) to meet the multiple-of-3 rule.
    const numberOfReplicas = Number(event?.ResourceProperties?.numberOfReplicas ?? 0);
    // Primary shard count. Defaults to 1 when not provided (e.g. serverless).
    const numberOfShards = Number(event?.ResourceProperties?.numberOfShards ?? 1);

    // Determine deployment type and extract endpoint
    const isServerless = event?.ResourceProperties?.collectionEndpoint !== undefined;
    const isProvisioned = event?.ResourceProperties?.domainEndpoint !== undefined;

    let endpoint: string | undefined;
    let service: "aoss" | "es";

    if (isServerless) {
        endpoint = event?.ResourceProperties?.collectionEndpoint;
        service = "aoss";
        console.log("Detected serverless deployment");
        console.log("Collection Name", event?.ResourceProperties?.collectionName);
        console.log("Collection Endpoint", endpoint);
    } else if (isProvisioned) {
        endpoint = event?.ResourceProperties?.domainEndpoint;
        service = "es";
        console.log("Detected provisioned deployment");
        console.log("Domain Endpoint", endpoint);
    } else {
        throw new Error("Neither collectionEndpoint nor domainEndpoint provided");
    }

    console.log("Asset Index Name", assetIndexName);
    console.log("File Index Name", fileIndexName);
    console.log("EndpointSSMParam", endpointSSMParam);

    // Set SSM parameters (awaited so the parameters are written before the function returns)
    await setEndpointSSM(endpointSSMParam, endpoint);

    // Set index name parameters
    if (assetIndexNameSSMParam && assetIndexName) {
        await setIndexNameSSM(assetIndexNameSSMParam, assetIndexName);
    }
    if (fileIndexNameSSMParam && fileIndexName) {
        await setIndexNameSSM(fileIndexNameSSMParam, fileIndexName);
    }

    // In deferred mode the data-plane VPC endpoint and network access policy have not been created (private
    // NEXTGEN with addVpcEndpoints=false), so the collection is not reachable. The SSM parameters above are
    // written so the runtime Lambdas are configured, but index creation is skipped and the custom resource
    // succeeds. The operator creates the standard aoss-data endpoint and network policy, then reindexes.
    const deferIndexCreation = event?.ResourceProperties?.deferIndexCreation === "true";
    if (deferIndexCreation) {
        console.log(
            "deferIndexCreation=true: VPC endpoint/network policy not yet created. Wrote SSM parameters " +
                "and skipped index creation. Create the endpoint and network policy, then reindex."
        );
        return {
            StackId: event.StackId,
            RequestId: event.RequestId,
            LogicalResourceId: event.LogicalResourceId,
            PhysicalResourceId: event.PhysicalResourceId,
            Status: "SUCCESS",
            Reason: "Deferred: wrote SSM parameters, skipped index creation (VPC endpoint pending manual creation)",
        };
    }

    // Initialize OpenSearch client with appropriate service type. Use a short per-request timeout so a
    // not-yet-reachable endpoint fails fast and is retried by the readiness loop below, rather than hanging
    // for the client default (30s) on a single call.
    const client = new Client({
        ...AwsSigv4Signer({
            region: process.env["AWS_REGION"] ?? "us-east-1",
            service: service,
            getCredentials: () => {
                const credentialsProvider = defaultProvider();
                return credentialsProvider();
            },
        }),
        node: endpoint,
        requestTimeout: 10000,
        maxRetries: 1,
    });

    // A freshly created collection (and, for a private collection, its VPC endpoint and DNS) can take
    // several minutes to become reachable, and a NEXTGEN scale-to-zero collection adds a 10-30s cold start on
    // the first request. Poll with backoff until the cluster responds before attempting index operations.
    await waitForEndpointReady(client);

    console.log("established opensearch client connection");

    const results: any[] = [];

    // Create dual indexes
    const indexesToCreate = [];

    if (assetIndexName) {
        indexesToCreate.push({ name: assetIndexName, type: "asset" });
    }
    if (fileIndexName) {
        indexesToCreate.push({ name: fileIndexName, type: "file" });
    }

    for (const indexInfo of indexesToCreate) {
        try {
            // Check if index already exists
            const exists_resp = await client.indices.exists({
                index: indexInfo.name,
            });
            // Console logging only: a % specifier in the interpolated value can at most garble this
            // one log line; nothing is executed, stored or returned from it.
            // nosemgrep: javascript.lang.security.audit.unsafe-formatstring.unsafe-formatstring
            console.log(`${indexInfo.name} exists_resp`, exists_resp);

            if (exists_resp.body) {
                console.log(`Index ${indexInfo.name} already exists, skipping creation`);
                // Add the value-copy fields an index created by an earlier release lacks. Only new fields
                // are sent (idempotent, no existing field changes). A refusal is logged and not fatal: the
                // search still matches by the old clauses, and the v2.6 to v2.7 migration step retries it.
                let mappingNote = "";
                try {
                    await client.indices.putMapping({
                        index: indexInfo.name,
                        body: {
                            properties: {
                                ...getValueCopyProperties(indexInfo.type as "asset" | "file"),
                                ...getUsageMetricsProperties(indexInfo.type as "asset" | "file"),
                            },
                        } as any,
                    });
                    mappingNote = "; value-copy fields ensured";
                } catch (mappingError) {
                    // nosemgrep: javascript.lang.security.audit.unsafe-formatstring.unsafe-formatstring
                    console.warn(
                        `Could not add the value-copy fields to ${indexInfo.name}:`,
                        mappingError
                    );
                    mappingNote =
                        "; value-copy fields NOT added (run the v2.6 to v2.7 search index migration)";
                }
                results.push({
                    index: indexInfo.name,
                    type: indexInfo.type,
                    status: "EXISTS",
                    message: `Index already exists${mappingNote}`,
                });
                continue;
            }

            // Create index with appropriate schema
            const indexSchema = getDualIndexMappingSchema(
                indexInfo.type as "asset" | "file",
                numberOfReplicas,
                numberOfShards
            );

            console.log(
                // Console logging only: a % specifier in the interpolated value can at most garble
                // this one log line; nothing is executed, stored or returned from it.
                // nosemgrep: javascript.lang.security.audit.unsafe-formatstring.unsafe-formatstring
                `Creating ${indexInfo.type} index ${indexInfo.name} with schema:`,
                JSON.stringify(indexSchema, null, 2)
            );

            const index_resp = await client.indices.create({
                index: indexInfo.name,
                body: indexSchema as any,
            });

            // Console logging only: a % specifier in the interpolated value can at most garble this
            // one log line; nothing is executed, stored or returned from it.
            // nosemgrep: javascript.lang.security.audit.unsafe-formatstring.unsafe-formatstring
            console.log(`${indexInfo.name} index_resp`, index_resp);

            results.push({
                index: indexInfo.name,
                type: indexInfo.type,
                status: "CREATED",
                message: "Index created successfully",
            });
        } catch (error) {
            // Console logging only: a % specifier in the interpolated value can at most garble this
            // one log line; nothing is executed, stored or returned from it.
            // nosemgrep: javascript.lang.security.audit.unsafe-formatstring.unsafe-formatstring
            console.error(`Error creating index ${indexInfo.name}:`, error);
            results.push({
                index: indexInfo.name,
                type: indexInfo.type,
                status: "ERROR",
                message: `Error creating index: ${error}`,
            });
        }
    }

    // A failed index creation must fail the deployment. Reporting SUCCESS here left a green deploy on
    // a cluster with no usable index: search returns nothing for every query, which is
    // indistinguishable from a deployment that has no content yet, and recovery needs the indexes
    // deleted and recreated plus a full reindex.
    //
    // "EXISTS" is not an error — the resource is idempotent by design and a redeploy hits that path for
    // every index. The legitimate not-yet-reachable case is absorbed earlier by the readiness poll and
    // by the deferIndexCreation branch, which returns before this loop, so an ERROR remaining here is a
    // real fault.
    const failed = results.filter((r) => r.status === "ERROR");
    if (failed.length > 0) {
        const detail = failed.map((r) => `${r.index}: ${r.message}`).join("; ");
        console.error(`Index creation failed for ${failed.length} of ${results.length}: ${detail}`);
        return {
            StackId: event.StackId,
            RequestId: event.RequestId,
            LogicalResourceId: event.LogicalResourceId,
            PhysicalResourceId: event.PhysicalResourceId,
            Status: "FAILED",
            Reason: `Index creation failed for ${failed.length} of ${results.length} index(es): ${detail}`.slice(
                0,
                // CloudFormation truncates a custom-resource Reason past 1 KB, and a truncated
                // JSON-ish string is harder to read than a short one.
                1000
            ),
            Data: {
                Results: results,
            },
        };
    }

    return {
        StackId: event.StackId,
        RequestId: event.RequestId,
        LogicalResourceId: event.LogicalResourceId,
        PhysicalResourceId: event.PhysicalResourceId,
        Status: "SUCCESS",
        Reason: `Processed ${results.length} indexes`,
        Data: {
            Results: results,
        },
    };
};
