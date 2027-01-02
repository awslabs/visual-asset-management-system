/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import JobsTable from "../../jobs/JobsTable";

interface JobsTabProps {
    databaseId: string;
    assetId: string;
    /** Only the active tab loads and polls. */
    isActive: boolean;
}

/** The asset page's "Jobs" tab: the caller's jobs on this asset, and the shared view when allowed. */
const JobsTab: React.FC<JobsTabProps> = ({ databaseId, assetId, isActive }) => (
    <JobsTable databaseId={databaseId} assetId={assetId} isActive={isActive} />
);

export default JobsTab;
