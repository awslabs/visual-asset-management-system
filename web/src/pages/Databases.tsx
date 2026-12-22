/*
 * Copyright 2022 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React, { useState, useMemo, useEffect, useCallback } from "react";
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
import { useRuntimeConfig } from "../context/RuntimeConfigContext";
import { readAssetCapabilities } from "../common/assetCapabilities";
import { useAllowedRoutesByDatabase } from "../features/orchestration/permissions/useAllowedRoutes";
import { routeDisabledReason } from "../features/orchestration/permissions/routeDisabledReason";
import { addonDatabaseLinks } from "../addons/addonDatabaseLinks";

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
// The routes the database's assets page lists from: search, or the database's asset listing when
// the deployment runs without OpenSearch (as useAssetPageAccess).
const SEARCH_API_ROUTE = "/search";
const DATABASE_ASSETS_API_ROUTE = "/database/{databaseId}/assets";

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
    // Each row's Edit, Delete, Compliance and Metadata links, and its name link, are decided for the
    // row's own database (one scoped listing per distinct database on the shown page,
    // useAllowedRoutesByDatabase); Create is decided on the unscoped listing.
    const [databaseRows, setDatabaseRows] = useState<any[]>([]);
    // The rows the table shows; a new array holding the same databases keeps the current state.
    const showRows = useCallback((rows: any[]) => {
        setDatabaseRows((previous) =>
            previous.length === rows.length &&
            previous.every((row, i) => row?.databaseId === rows[i]?.databaseId)
                ? previous
                : rows
        );
    }, []);
    const {
        loading: permissionsLoading,
        failed: permissionsFailed,
        can,
        canFor,
    } = useAllowedRoutesByDatabase(databaseRows.map((row: any) => row?.databaseId));
    const createDisabledReason = routeDisabledReason(
        permissionsLoading,
        permissionsFailed,
        can("POST", DATABASE_API_ROUTE),
        `Your role does not allow creating ${Synonyms.databases}.`
    );

    const config = appCache.getItem("config");
    const useMapView = config?.featuresEnabled?.includes(featuresEnabled.LOCATIONSERVICES);
    const mapStyleUrl = config?.locationServiceApiUrl;
    const noOpenSearch = config?.featuresEnabled?.includes(featuresEnabled.NOOPENSEARCH);
    const showComplianceFor = (row: any) =>
        canFor(row?.databaseId, "GET", COMPLIANCE_STATE_DATABASE_API_ROUTE);
    // The links add-ons add beneath a row's name: the add-on is on, the row allows its capability
    // (a field of the API's row), and the listing allows its route for that database.
    const databaseLinksFor = (row: any) =>
        addonDatabaseLinks.filter(
            (entry) =>
                entry.isEnabled() &&
                Array.isArray(row?.allowedAssetCapabilities) &&
                row.allowedAssetCapabilities.includes(entry.capabilityId) &&
                canFor(row?.databaseId, entry.route.method, entry.route.path)
        );
    const canEditRow = (row: any) => canFor(row?.databaseId, "PUT", DATABASE_BY_ID_API_ROUTE);
    const canDeleteRow = (row: any) => canFor(row?.databaseId, "DELETE", DATABASE_BY_ID_API_ROUTE);
    const showMetadataFor = (row: any) =>
        canFor(row?.databaseId, "GET", DATABASE_METADATA_API_ROUTE);
    // The name links to the database's assets page when the caller may open it (search, or the
    // database's asset listing without OpenSearch), else to its compliance page, else nothing.
    const nameLinkTargetFor = (row: any) =>
        (
            noOpenSearch
                ? canFor(row?.databaseId, "GET", DATABASE_ASSETS_API_ROUTE)
                : canFor(row?.databaseId, "POST", SEARCH_API_ROUTE)
        )
            ? "assets"
            : showComplianceFor(row)
            ? "compliance"
            : "none";
    // The row decisions as one value, so the column definitions are rebuilt when any of them changes.
    const rowDecisions = databaseRows
        .map(
            (row: any) =>
                `${row?.databaseId}:${showComplianceFor(row)}:${showMetadataFor(
                    row
                )}:${nameLinkTargetFor(row)}:${databaseLinksFor(row)
                    .map((entry) => entry.id)
                    .join(",")}`
        )
        .join("|");
    // Edit and Delete Selected are shown when the unscoped listing allows them, or any row's does.
    const canEditAny = can("PUT", DATABASE_BY_ID_API_ROUTE) || databaseRows.some(canEditRow);
    const canDeleteAny = can("DELETE", DATABASE_BY_ID_API_ROUTE) || databaseRows.some(canDeleteRow);

    const capabilityRegistry = readAssetCapabilities(useRuntimeConfig());
    const capabilityRegistryKey = capabilityRegistry.map((e) => `${e.id}:${e.label}`).join("|");

    const listDefinition = useMemo(
        () =>
            createDatabaseListDefinition({
                onMetadataClick: (databaseId: any) => setMetadataModalDatabaseId(databaseId),
                showMapThumbnails: showMapThumbnails && useMapView,
                MapThumbnailComponent: DatabaseMapThumbnail,
                mapStyleUrl,
                showCompliance: showComplianceFor,
                showMetadata: showMetadataFor,
                nameLinkTarget: nameLinkTargetFor,
                extraLinks: databaseLinksFor,
                items: databaseRows,
                capabilityRegistry,
            }),
        // eslint-disable-next-line react-hooks/exhaustive-deps
        [showMapThumbnails, useMapView, mapStyleUrl, rowDecisions, capabilityRegistryKey]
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
                editEnabled={canEditAny ? canEditRow : false}
                hideDeleteButton={!canDeleteAny}
                deleteEnabled={canDeleteRow}
                onItemsChange={showRows}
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
