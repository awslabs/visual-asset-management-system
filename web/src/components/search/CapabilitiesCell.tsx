/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import Box from "@cloudscape-design/components/box";
import { useRuntimeConfig } from "../../context/RuntimeConfigContext";
import { capabilityLabels, readAssetCapabilities } from "../../common/assetCapabilities";

const MAX_LENGTH = 60;

/**
 * The capabilities of an asset in the search results (#3001), by the label the API reports in `/secure-config`
 * (`assetCapabilities`); an id the API does not report shows as the id. Long text is cut with a tooltip of the whole.
 */
const CapabilitiesCell: React.FC<{ value: unknown }> = ({ value }) => {
    const registry = readAssetCapabilities(useRuntimeConfig());
    const text = capabilityLabels(value, registry).join(", ");
    if (!text) {
        return (
            <Box>
                <span>-</span>
            </Box>
        );
    }
    const cut = text.length > MAX_LENGTH;
    return (
        <Box>
            <span title={cut ? text : undefined}>
                {cut ? text.substring(0, MAX_LENGTH) + "\u2026" : text}
            </span>
        </Box>
    );
};

export default CapabilitiesCell;
