/*
 * Copyright 2022 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React, { useState, useMemo, useEffect } from "react";
import { appCache } from "../services/appCache";
import { fetchAllDatabases } from "../services/APIService";
import CreateDatabase from "../components/createupdate/CreateDatabase";
import { createDatabaseListDefinition } from "../components/list/list-definitions/DatabaseListDefinition";
import ListPage from "./ListPage";
import Synonyms from "../synonyms";
import Modal from "@cloudscape-design/components/modal";
import Header from "@cloudscape-design/components/header";
import Toggle from "@cloudscape-design/components/toggle";
import { MetadataContainer } from "../components/metadataV2/MetadataContainer";
import { featuresEnabled } from "../common/constants/featuresEnabled";
import DatabaseMapThumbnail from "../components/search/SearchResults/DatabaseMapThumbnail";
import { clearDatabaseMetadataCache } from "../components/search/SearchResults/databaseMetadataRequests";
import { usePageTitle } from "../hooks/usePageTitle";
import { useAllowedRoutes } from "../features/orchestration/permissions/useAllowedRoutes";
import { routeDisabledReason } from "../features/orchestration/permissions/routeDisabledReason";
import { useAssetPageAccess } from "../hooks/useAssetPageAccess";

// The API route the database compliance page reads; the column linking to it is shown only
// when the caller may call it.
const COMPLIANCE_STATE_DATABASE_API_ROUTE = "/compliance/state/{databaseId}";
// The routes behind the Create, Edit and Delete Selected actions. A caller who may only list
// databases (for example the Compliance Admin template) sees the list with Create disabled and
// without Edit and Delete Selected.
const DATABASE_API_ROUTE = "/database";
const DATABASE_BY_ID_API_ROUTE = "/database/{databaseId}";
// The route the database metadata modal reads; the Metadata column opening it is shown only when
// the caller may call it.
const DATABASE_METADATA_API_ROUTE = "/database/{databaseId}/metadata";
// The database name links to the database's assets page when the caller may open it
// (useAssetPageAccess); otherwise to the compliance page, or it is not a link.

export default function Databases() {
    usePageTitle(Synonyms.Databases);
    const [metadataModalDatabaseId, setMetadataModalDatabaseId] = useState(null);
    const [showMapThumbnails, setShowMapThumbnails] = useState(false);
    // Thumbnail locations are cached for this visit to the page, so a return reads current metadata.
    useEffect(() => {
        clearDatabaseMetadataCache();
        return () => clearDatabaseMetadataCache();
    }, []);
    // Create is disabled, and Edit and Delete Selected are hidden, for a role whose API route
    // permissions do not allow them.
    const { loading: permissionsLoading, failed: permissionsFailed, can } = useAllowedRoutes();
    const createDisabledReason = routeDisabledReason(
        permissionsLoading,
        permissionsFailed,
        can("POST", DATABASE_API_ROUTE),
        `Your role does not allow creating ${Synonyms.databases}.`
    );

    const config = appCache.getItem("config");
    const useMapView = config?.featuresEnabled?.includes(featuresEnabled.LOCATIONSERVICES);
    const mapStyleUrl = config?.locationServiceApiUrl;
    const showCompliance = can("GET", COMPLIANCE_STATE_DATABASE_API_ROUTE);
    const canEdit = can("PUT", DATABASE_BY_ID_API_ROUTE);
    const canDelete = can("DELETE", DATABASE_BY_ID_API_ROUTE);
    const showMetadata = can("GET", DATABASE_METADATA_API_ROUTE);
    const { canOpenDatabaseAssets } = useAssetPageAccess();
    const nameLinkTarget = canOpenDatabaseAssets
        ? "assets"
        : showCompliance
        ? "compliance"
        : "none";

    const listDefinition = useMemo(
        () =>
            createDatabaseListDefinition({
                onMetadataClick: (databaseId: any) => setMetadataModalDatabaseId(databaseId),
                showMapThumbnails: showMapThumbnails && useMapView,
                MapThumbnailComponent: DatabaseMapThumbnail,
                mapStyleUrl,
                showCompliance,
                showMetadata,
                nameLinkTarget,
            }),
        [showMapThumbnails, useMapView, mapStyleUrl, showCompliance, showMetadata, nameLinkTarget]
    );

    const mapThumbnailToggle =
        useMapView && mapStyleUrl ? (
            <Toggle
                onChange={({ detail }) => setShowMapThumbnails(detail.checked)}
                checked={showMapThumbnails}
            >
                Show map thumbnails
            </Toggle>
        ) : null;

    return (
        <>
            <ListPage
                singularName={Synonyms.Database}
                singularNameTitleCase={Synonyms.Database}
                pluralName={Synonyms.databases}
                pluralNameTitleCase={Synonyms.Databases}
                listDefinition={listDefinition}
                CreateNewElement={CreateDatabase || undefined}
                createDisabledReason={createDisabledReason}
                fetchAllElements={fetchAllDatabases}
                fetchElements={fetchAllDatabases}
                editEnabled={canEdit}
                hideDeleteButton={!canDelete}
                customFilterControls={mapThumbnailToggle}
            />
            <Modal
                visible={metadataModalDatabaseId !== null}
                onDismiss={() => setMetadataModalDatabaseId(null)}
                size="large"
                header={
                    <Header variant="h2">
                        {Synonyms.Database} Metadata: {metadataModalDatabaseId}
                    </Header>
                }
            >
                {/* Metadata removal is not gated on the listing here: the database-user template
                    grants DELETE on this route for its own database only, which the listing cannot
                    report (web/CLAUDE.md 6.4), and the API allows that role's removals. */}
                {metadataModalDatabaseId && (
                    <MetadataContainer
                        entityType="database"
                        entityId={metadataModalDatabaseId}
                        mode="online"
                    />
                )}
            </Modal>
        </>
    );
}
