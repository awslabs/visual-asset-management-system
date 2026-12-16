/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { fetchMetadata } from "../../../services/MetadataService";

/** Most database metadata reads on their way at once. */
export const MAX_DATABASE_METADATA_IN_FLIGHT = 4;

type MetadataAnswer = Awaited<ReturnType<typeof fetchMetadata>>;

let active = 0;
const waiting: Array<() => void> = [];
const answers = new Map<string, Promise<MetadataAnswer>>();

const release = () => {
    active -= 1;
    const next = waiting.shift();
    if (next) next();
};

const acquire = (): Promise<void> => {
    if (active < MAX_DATABASE_METADATA_IN_FLIGHT) {
        active += 1;
        return Promise.resolve();
    }
    return new Promise<void>((resolve) => {
        waiting.push(() => {
            active += 1;
            resolve();
        });
    });
};

/**
 * Reads one database's metadata for its map thumbnail. At most
 * {@link MAX_DATABASE_METADATA_IN_FLIGHT} reads run at once, a database already read (or being read)
 * is answered from the page's cache, and a failed read is dropped from the cache so the next row
 * mount asks again.
 */
export function fetchDatabaseMetadataOnce(databaseId: string): Promise<MetadataAnswer> {
    const known = answers.get(databaseId);
    if (known) return known;
    const request = acquire()
        .then(() => fetchMetadata("database", databaseId))
        .finally(release);
    answers.set(databaseId, request);
    request.catch(() => {
        if (answers.get(databaseId) === request) answers.delete(databaseId);
    });
    return request;
}

/** Forgets the cached answers, so the next page view reads current metadata. */
export function clearDatabaseMetadataCache(): void {
    answers.clear();
}
