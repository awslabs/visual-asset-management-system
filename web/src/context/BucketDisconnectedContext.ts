/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { createContext, useContext } from "react";
import Synonyms from "../synonyms";

/**
 * Whether the asset page is showing an asset whose storage bucket registration was removed from the
 * deployment's configuration (the API answers `bucketStatus: "disconnected"`). This is a data state the
 * API returned, not a permission: every action that needs the bucket answers 409 (the API enforces it),
 * so the page hides the file, upload, download, archive, delete and workflow actions instead of offering
 * them. Outside the asset page it is false.
 */
export const BucketDisconnectedContext = createContext<boolean>(false);

export const useBucketDisconnected = (): boolean => useContext(BucketDisconnectedContext);

/** The reason shown on the asset page and in the place of a disabled action. */
export const BUCKET_DISCONNECTED_REASON = `The storage bucket of this ${Synonyms.asset} is not connected to this deployment. Its files and workflows are unavailable until an administrator reconnects the bucket.`;

/** Whether a record the API returned (asset or database) names a disconnected bucket registration. */
export const isBucketDisconnected = (record?: { bucketStatus?: string | null } | null): boolean =>
    record?.bucketStatus === "disconnected";
