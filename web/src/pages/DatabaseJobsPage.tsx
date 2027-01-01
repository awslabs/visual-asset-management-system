/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import BreadcrumbGroup from "@cloudscape-design/components/breadcrumb-group";
import Box from "@cloudscape-design/components/box";
import Grid from "@cloudscape-design/components/grid";
import SpaceBetween from "@cloudscape-design/components/space-between";
import TextContent from "@cloudscape-design/components/text-content";
import { useNavigate, useParams } from "react-router-dom";
import JobsTable from "../components/jobs/JobsTable";
import { JOBS_PAGE_TITLE } from "../components/jobs/jobs";
import Synonyms from "../synonyms";
import { usePageTitle } from "../hooks/usePageTitle";

/**
 * The jobs of one database (#/databases/:databaseId/jobs): the caller's database-level jobs (the
 * jobs a kind scopes to the database as a whole), and every user's where the API allows it. The
 * jobs of the database's assets are on each asset's Jobs tab, and every job of the caller is on the
 * Jobs page.
 */
const DatabaseJobsPage: React.FC = () => {
    const { databaseId = "" } = useParams<{ databaseId: string }>();
    const navigate = useNavigate();
    usePageTitle(databaseId, JOBS_PAGE_TITLE);
    return (
        <Box padding={{ top: "s", horizontal: "l" }}>
            <SpaceBetween size="m">
                <BreadcrumbGroup
                    items={[
                        { text: Synonyms.Databases, href: "#/databases/" },
                        { text: databaseId, href: `#/databases/${databaseId}/assets` },
                        { text: JOBS_PAGE_TITLE, href: "#" },
                    ]}
                    onFollow={(event) => {
                        event.preventDefault();
                        if (event.detail.href === "#/databases/") navigate("/databases");
                        else if (event.detail.href !== "#") {
                            navigate(`/databases/${encodeURIComponent(databaseId)}/assets`);
                        }
                    }}
                />
                <Grid gridDefinition={[{ colspan: 12 }]}>
                    <TextContent>
                        <h1>{`${JOBS_PAGE_TITLE}: ${databaseId}`}</h1>
                    </TextContent>
                </Grid>
                <JobsTable databaseId={databaseId} headerVariant="h2" />
            </SpaceBetween>
            <div style={{ paddingBottom: "20px" }} />
        </Box>
    );
};

export default DatabaseJobsPage;
