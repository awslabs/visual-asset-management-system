/*
 * Copyright 2023 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import ExpandableSection from "@cloudscape-design/components/expandable-section";
import SpaceBetween from "@cloudscape-design/components/space-between";
import FormField from "@cloudscape-design/components/form-field";
import Select from "@cloudscape-design/components/select";
import Button from "@cloudscape-design/components/button";
import Box from "@cloudscape-design/components/box";
import Toggle from "@cloudscape-design/components/toggle";
import { FAVORITE_ASSET_COLUMN_LABEL } from "../../../common/constants/usageMetricsLabels";
import {
    SEARCH_STAR_COLUMN,
    SEARCH_USAGE_ASSET_COLUMNS,
    SEARCH_USAGE_FILE_COLUMNS,
    isSearchUsageColumn,
} from "../utils/searchUsage";
import { SearchPreferences, FIELD_MAPPINGS, SearchFilters, SearchMode } from "../types";
import { RECORD_TYPE_FIELD } from "../utils/recordType";
import DraggableColumnList from "./DraggableColumnList";
import { searchRunningReason } from "./searchRunning";

interface PreferencesPanelProps {
    preferences: SearchPreferences;
    onPreferencesChange: (prefs: Partial<SearchPreferences>) => void;
    recordType: "asset" | "file";
    /** True while a search runs: the controls keep focus and ignore input (see searchRunning). */
    disabled?: boolean;
    filters: SearchFilters;
    onFilterChange: (key: string, value: any) => void;
    /** The effective search mode; the keyword-only Show result explanation toggle is left out under `nlp`. */
    searchMode?: SearchMode;
    /** Usage metrics and favorites are available (#3103): the usage columns are offered. */
    usageAvailable?: boolean;
}

/** The star column of a file table is the file's asset's: it reads "Favorite Asset" (#3103). */
const columnLabel = (key: string, label: string, recordType: "asset" | "file"): string =>
    key === SEARCH_STAR_COLUMN && recordType === "file" ? FAVORITE_ASSET_COLUMN_LABEL : label;

const PreferencesPanel: React.FC<PreferencesPanelProps> = ({
    preferences,
    onPreferencesChange,
    recordType,
    disabled = false,
    filters,
    onFilterChange,
    searchMode = "keyword",
    usageAvailable = false,
}) => {
    const pageSizeOptions = [
        { label: "25 per page", value: "25" },
        { label: "50 per page", value: "50" },
        { label: "100 per page", value: "100" },
        { label: "200 per page", value: "200" },
    ];

    // Define asset-specific and file-specific columns (all available columns from API)
    const assetSpecificColumns = [
        "str_assetname",
        "str_assetid",
        "str_assettype",
        "str_description",
        "str_bucketid",
        "str_bucketname",
        "str_bucketprefix",
        "str_asset_version_id",
        "date_asset_version_createdate",
        "str_asset_version_comment",
        "bool_isdistributable",
        "bool_has_asset_children",
        "bool_has_asset_parents",
        "bool_has_assets_related",
    ];

    const fileSpecificColumns = [
        "str_key",
        "str_assetname",
        "str_assetid",
        "str_bucketid",
        "str_bucketname",
        "str_bucketprefix",
        "str_fileext",
        "num_filesize",
        "date_lastmodified",
        "str_etag",
        "str_s3_version_id",
    ];

    const commonColumns = [
        "str_databaseid",
        "list_tags",
        "bool_archived",
        "date_created",
        "str_createdby",
        "metadata",
    ];

    // Build column options filtered by record type
    const columnOptions = Object.entries(FIELD_MAPPINGS)
        .filter(([key]) => {
            // Exclude MD_* pattern and rectype, but keep 'metadata' column
            if (key.startsWith("MD_") && key !== "metadata") return false;
            if (key === RECORD_TYPE_FIELD) return false;

            // Filter by record type
            if (isSearchUsageColumn(key)) {
                // The usage columns exist only where usage is available, and the star only for assets.
                const offered =
                    recordType === "asset" ? SEARCH_USAGE_ASSET_COLUMNS : SEARCH_USAGE_FILE_COLUMNS;
                return usageAvailable && offered.includes(key);
            }
            if (recordType === "asset") {
                return assetSpecificColumns.includes(key) || commonColumns.includes(key);
            } else {
                return fileSpecificColumns.includes(key) || commonColumns.includes(key);
            }
        })
        .map(([key, config]) => ({
            label: columnLabel(key, config.label, recordType),
            value: key,
        }));

    // Get the appropriate column list based on record type
    const currentColumns =
        recordType === "asset" ? preferences.assetTableColumns : preferences.fileTableColumns;

    const selectedColumns = (currentColumns || []).map((col) => {
        const mapping = FIELD_MAPPINGS[col];
        return {
            label: columnLabel(col, mapping?.label || col, recordType),
            value: col,
        };
    });

    const cardSizeOptions = [
        { label: "Small Cards", value: "small" },
        { label: "Medium Cards", value: "medium" },
        { label: "Large Cards", value: "large" },
    ];

    const handleResetPreferences = () => {
        // Use the same defaults as defined in types.ts DEFAULT_PREFERENCES
        const defaultAssetColumns = [
            "str_assetname",
            "um_star",
            "str_databaseid",
            "str_assettype",
            "str_description",
            "str_asset_version_id",
            "list_tags",
            "num_um_dl_count",
            "metadata",
        ];
        const defaultFileColumns = [
            "str_key",
            "str_assetname",
            "um_star",
            "str_databaseid",
            "str_fileext",
            "num_filesize",
            "date_lastmodified",
            "list_tags",
            "num_um_dl_count",
            "metadata",
        ];

        onPreferencesChange({
            pageSize: 50, // Match DEFAULT_PREFERENCES in types.ts
            assetTableColumns: defaultAssetColumns,
            fileTableColumns: defaultFileColumns,
            cardSize: "medium",
            sortField: "str_assetname",
            sortDirection: "asc",
            viewMode: "table",
        });
    };

    return (
        <ExpandableSection
            headerText="Display & Preferences"
            variant="footer"
            defaultExpanded={false}
            headingTagOverride="h5"
        >
            <SpaceBetween direction="vertical" size="m">
                {/* Page Size */}
                <FormField label="Page Size" description="Number of results per page">
                    <Select
                        selectedOption={
                            pageSizeOptions.find(
                                (opt) => opt.value === String(preferences.pageSize)
                            ) || pageSizeOptions[2]
                        }
                        onChange={({ detail }) =>
                            onPreferencesChange({
                                pageSize: parseInt(detail.selectedOption.value || "100"),
                            })
                        }
                        options={pageSizeOptions}
                        readOnly={disabled}
                    />
                </FormField>

                {/* Table Columns - Drag & Drop */}
                <FormField label="Table Columns" description="Columns to show in table view">
                    <DraggableColumnList
                        selectedColumns={currentColumns || []}
                        availableColumns={columnOptions}
                        onColumnsChange={(newColumns) => {
                            // Update the appropriate column list based on record type
                            if (recordType === "asset") {
                                onPreferencesChange({ assetTableColumns: newColumns });
                            } else {
                                onPreferencesChange({ fileTableColumns: newColumns });
                            }
                        }}
                        disabled={disabled}
                    />
                </FormField>

                {/* Show Result Explanation Toggle. Keyword search only: a natural-language search
                    does not send it (its hits carry a relevance popover instead), so it is not
                    offered there. */}
                {searchMode !== "nlp" && (
                    <FormField
                        label="Search Insights"
                        description="Show detailed information about why each result matched"
                    >
                        <Toggle
                            onChange={({ detail }) =>
                                onFilterChange("showResultExplanation", detail.checked)
                            }
                            checked={filters.showResultExplanation || false}
                            readOnly={disabled}
                        >
                            Show result explanation
                        </Toggle>
                    </FormField>
                )}

                {/* Reset Button */}
                <Box textAlign="center">
                    <Button
                        onClick={handleResetPreferences}
                        disabled={disabled}
                        disabledReason={searchRunningReason(disabled)}
                        iconName="refresh"
                    >
                        Reset to Defaults
                    </Button>
                </Box>
            </SpaceBetween>
        </ExpandableSection>
    );
};

export default PreferencesPanel;
