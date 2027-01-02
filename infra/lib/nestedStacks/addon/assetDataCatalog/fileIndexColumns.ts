/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Columns of the `file_index` Glue table, in order, without the partition keys. Mirrors the catalog
 * design's file index column list; a change here is a table schema change for every catalogued asset.
 * The partition index (`db_asset_idx_<hash>`) over the partition keys is named from a hash of the key list, so a
 * change of `FILE_INDEX_PARTITION_KEYS` creates a new index.
 */
export const FILE_INDEX_COLUMNS: { name: string; type: string }[] = [
    { name: "database_id", type: "string" },
    { name: "asset_id", type: "string" },
    { name: "relative_key", type: "string" },
    { name: "version_id", type: "string" },
    { name: "file_name", type: "string" },
    { name: "extension", type: "string" },
    { name: "format", type: "string" },
    { name: "size_bytes", type: "bigint" },
    { name: "last_modified", type: "timestamp" },
    { name: "content_identity", type: "string" },
    { name: "table_names", type: "array<string>" },
    { name: "record_count", type: "bigint" },
    { name: "start_time_ns", type: "bigint" },
    { name: "end_time_ns", type: "bigint" },
    { name: "topics", type: "array<string>" },
    { name: "message_count", type: "bigint" },
    { name: "schema_hash", type: "string" },
    { name: "cataloged_at", type: "timestamp" },
    { name: "topic_stats", type: "string" },
];

/** The partition keys of `file_index`: hashes of the database id and the asset id. */
export const FILE_INDEX_PARTITION_KEYS: { name: string; type: string }[] = [
    { name: "db_key", type: "string" },
    { name: "asset_key", type: "string" },
];
