/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import Box from "@cloudscape-design/components/box";
import Grid from "@cloudscape-design/components/grid";
import TextContent from "@cloudscape-design/components/text-content";
import JobsTable from "../components/jobs/JobsTable";
import { JOBS_PAGE_TITLE } from "../components/jobs/jobs";
import { usePageTitle } from "../hooks/usePageTitle";

/**
 * The Jobs page (#/jobs): the caller's own jobs across assets, laid out like the other list pages
 * (the page shell Box, an h1, then the container table). It is served in every deployment.
 */
const JobsPage: React.FC = () => {
    usePageTitle(JOBS_PAGE_TITLE);
    return (
        <Box padding={{ top: "m", horizontal: "l" }}>
            <Grid gridDefinition={[{ colspan: 12 }]}>
                <div>
                    <TextContent>
                        <h1>{JOBS_PAGE_TITLE}</h1>
                    </TextContent>
                </div>
            </Grid>
            <Grid gridDefinition={[{ colspan: 12 }]}>
                <JobsTable headerVariant="h2" />
            </Grid>
            <div style={{ paddingBottom: "20px" }} />
        </Box>
    );
};

export default JobsPage;
