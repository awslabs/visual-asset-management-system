/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React, { useCallback, useEffect, useState } from "react";
import { useParams } from "react-router-dom";
import Alert from "@cloudscape-design/components/alert";
import Box from "@cloudscape-design/components/box";
import BreadcrumbGroup from "@cloudscape-design/components/breadcrumb-group";
import Button from "@cloudscape-design/components/button";
import Grid from "@cloudscape-design/components/grid";
import SpaceBetween from "@cloudscape-design/components/space-between";
import StatusIndicator from "@cloudscape-design/components/status-indicator";
import TextContent from "@cloudscape-design/components/text-content";
import Synonyms from "../../../synonyms";
import { usePageTitle } from "../../../hooks/usePageTitle";
import { useAssetPageAccess } from "../../../hooks/useAssetPageAccess";
import { useAllowedRoutes } from "../../../features/orchestration/permissions/useAllowedRoutes";
import {
    getDatabaseDataCatalogSchema,
    type DataCatalogApiFailure,
    type DataCatalogSchemaTable,
} from "../api/assetDataCatalogAPIService";
import DataCatalogPanel from "../DataCatalogPanel";
import {
    DATABASE_PAGE_TITLE,
    DATABASE_QUERY_DENIED_MESSAGE,
    DATA_CATALOG_API_ROUTES,
} from "../constants";

const DatabaseDataCatalogPage: React.FC = () => {
    const { databaseId = "" } = useParams<{ databaseId: string }>();
    usePageTitle(databaseId, DATABASE_PAGE_TITLE);
    const { loading, failed, can } = useAllowedRoutes({ databaseId });
    const { canOpenDatabaseAssets } = useAssetPageAccess({ databaseId });

    const [tables, setTables] = useState<DataCatalogSchemaTable[] | null>(null);
    const [catalogedAssetCount, setCatalogedAssetCount] = useState<number | null>(null);
    const [failure, setFailure] = useState<DataCatalogApiFailure | null>(null);
    const [reading, setReading] = useState(false);

    // Nothing is read while the listing loads; a listing that cannot be read lets the API answer.
    const decided = !loading;
    const noAccess = decided && !failed && !can("GET", DATA_CATALOG_API_ROUTES.databaseSchema);

    const load = useCallback(async () => {
        setReading(true);
        setFailure(null);
        const [ok, body] = await getDatabaseDataCatalogSchema(databaseId);
        setReading(false);
        if (ok) {
            setTables(body.tables);
            setCatalogedAssetCount(body.catalogedAssetCount);
        } else {
            setFailure(body);
        }
    }, [databaseId]);

    useEffect(() => {
        if (!decided || noAccess || !databaseId) return;
        load();
    }, [decided, noAccess, databaseId, load]);

    const failureText = failure
        ? failure.status === 403 && !failure.blocked
            ? DATABASE_QUERY_DENIED_MESSAGE
            : failure.message
        : null;

    return (
        <Box padding={{ top: "m", horizontal: "l" }}>
            <SpaceBetween size="m">
                <BreadcrumbGroup
                    ariaLabel="Breadcrumbs"
                    items={
                        canOpenDatabaseAssets
                            ? [
                                  { text: Synonyms.Databases, href: "#/databases" },
                                  { text: databaseId, href: `#/databases/${databaseId}/assets/` },
                                  { text: DATABASE_PAGE_TITLE, href: "" },
                              ]
                            : [
                                  { text: Synonyms.Databases, href: "#/databases" },
                                  { text: `${databaseId} ${DATABASE_PAGE_TITLE}`, href: "" },
                              ]
                    }
                />
                <Grid gridDefinition={[{ colspan: 12 }]}>
                    <TextContent>
                        <h1>{DATABASE_PAGE_TITLE}</h1>
                        <p>
                            {`Search the files of every ${Synonyms.asset} in this ${Synonyms.database} that has a Data Catalog. Results include only ${Synonyms.assets} you may read.`}
                        </p>
                    </TextContent>
                </Grid>
                {noAccess ? (
                    <Alert
                        type="info"
                        statusIconAriaLabel="Info"
                        data-testid="data-catalog-no-access"
                    >
                        {DATABASE_QUERY_DENIED_MESSAGE}
                    </Alert>
                ) : (
                    <>
                        {failureText && (
                            <Alert
                                type="error"
                                statusIconAriaLabel="Error"
                                action={
                                    failure?.unanswered ? (
                                        <Button onClick={load}>Retry</Button>
                                    ) : undefined
                                }
                            >
                                {failureText}
                            </Alert>
                        )}
                        {reading && !tables && (
                            <StatusIndicator type="loading">Loading</StatusIndicator>
                        )}
                        {tables && (
                            <SpaceBetween size="s">
                                <Box color="text-body-secondary">
                                    {`${catalogedAssetCount ?? 0} ${
                                        catalogedAssetCount === 1 ? Synonyms.asset : Synonyms.assets
                                    } in this ${Synonyms.database} have a catalog you may read.`}
                                </Box>
                                <DataCatalogPanel
                                    scope={{ kind: "database", databaseId }}
                                    tables={tables}
                                />
                            </SpaceBetween>
                        )}
                    </>
                )}
            </SpaceBetween>
        </Box>
    );
};

export default DatabaseDataCatalogPage;
