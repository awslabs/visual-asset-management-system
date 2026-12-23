/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import FormField from "@cloudscape-design/components/form-field";
import Multiselect from "@cloudscape-design/components/multiselect";
import { useRuntimeConfig } from "../../../context/RuntimeConfigContext";
import { readAssetCapabilities } from "../../../common/assetCapabilities";
import { SearchFilters } from "../types";

export const CAPABILITY_FILTER_LABEL = "Capabilities";

interface CapabilityFilterProps {
    filters: SearchFilters;
    onFilterChange: (key: string, value: any) => void;
    loading?: boolean;
    /** Natural-language search has no capability filter: the control is disabled and says so. */
    disabledReason?: string;
}

/**
 * Asset capability filter (#3001): keeps the assets that carry at least one selected capability. The
 * options are the entries the API reports as `available` in `/secure-config` (`assetCapabilities`;
 * retired entries are left out by the API, and an entry that is switched off in the deployment is not
 * offered, because a deployment with the add-on off shows nothing of it); nothing is named here and no
 * permission is derived. The control is not rendered when no entry is available. The API and CLI
 * still accept a known unavailable id, so stale holders can be found outside this page. The search API re-validates every id and
 * narrows only what the caller may read.
 */
const CapabilityFilter: React.FC<CapabilityFilterProps> = ({
    filters,
    onFilterChange,
    loading = false,
    disabledReason,
}) => {
    const registry = readAssetCapabilities(useRuntimeConfig()).filter((entry) => entry.available);
    if (registry.length === 0) return null;

    const options = registry.map((entry) => ({
        value: entry.id,
        label: entry.label || entry.id,
        description: entry.description || undefined,
    }));
    const selectedIds: string[] = filters.assetCapabilities?.values ?? [];
    const selectedOptions = options.filter((option) => selectedIds.includes(option.value));

    return (
        <FormField
            label={CAPABILITY_FILTER_LABEL}
            description={
                disabledReason ??
                "Show only assets that have at least one of the selected capabilities."
            }
        >
            <Multiselect
                selectedOptions={selectedOptions}
                options={options}
                placeholder="Choose capabilities"
                deselectAriaLabel={(option) => `Remove ${option.label}`}
                disabled={!!disabledReason}
                readOnly={loading}
                keepOpen
                onChange={({ detail }) => {
                    const values = detail.selectedOptions
                        .map((option) => option.value as string)
                        .sort();
                    onFilterChange("assetCapabilities", values.length > 0 ? { values } : null);
                }}
            />
        </FormField>
    );
};

export default CapabilityFilter;
