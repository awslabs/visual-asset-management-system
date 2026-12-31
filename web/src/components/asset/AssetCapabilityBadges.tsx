/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import Badge from "@cloudscape-design/components/badge";
import Box from "@cloudscape-design/components/box";
import Popover from "@cloudscape-design/components/popover";
import SpaceBetween from "@cloudscape-design/components/space-between";
import { SecureConfigAssetCapability, sortedCapabilityIds } from "../../common/assetCapabilities";
import { CAPABILITY_NOT_AVAILABLE_TEXT } from "./AssetCapabilitiesControl";

/** How many capability badges show beside the asset name before the rest fold into "+N". */
export const MAX_INLINE_CAPABILITY_BADGES = 2;

// Text a screen reader reads but the page does not show. An aria-label on a plain span is not announced
// reliably (a span has no role), so the word "Capability" is real text, hidden from view.
const VISUALLY_HIDDEN: React.CSSProperties = {
    position: "absolute",
    width: 1,
    height: 1,
    padding: 0,
    margin: -1,
    overflow: "hidden",
    clip: "rect(0, 0, 0, 0)",
    whiteSpace: "nowrap",
    border: 0,
};

export interface AssetCapabilityBadgesProps {
    /** The registry the API returned in /secure-config. */
    registry: SecureConfigAssetCapability[];
    /** The capability ids stored on the asset, unavailable and unregistered ids included. */
    selected: string[];
}

/**
 * The capabilities an asset carries, as badges for the asset heading. Labels come from the API's
 * registry (an id the registry no longer names shows as the id); an id that is not available in
 * this deployment is still shown, marked "(unavailable)". Display only: nothing here decides access.
 */
export const AssetCapabilityBadges = ({ registry, selected }: AssetCapabilityBadgesProps) => {
    const ids = sortedCapabilityIds(selected);
    if (ids.length === 0) return null;
    const byId = new Map(registry.map((entry) => [entry.id, entry]));
    const nameOf = (id: string) => byId.get(id)?.label || id;
    const isAvailable = (id: string) => byId.get(id)?.available === true;
    const badgeText = (id: string) =>
        isAvailable(id) ? nameOf(id) : `${nameOf(id)} (unavailable)`;

    // Fold only when "+N" replaces at least two badges; one hidden badge would not save room.
    const fold = ids.length > MAX_INLINE_CAPABILITY_BADGES + 1;
    const inline = fold ? ids.slice(0, MAX_INLINE_CAPABILITY_BADGES) : ids;
    const rest = fold ? ids.slice(MAX_INLINE_CAPABILITY_BADGES) : [];

    return (
        <span data-testid="asset-capabilities-readonly">
            <SpaceBetween direction="horizontal" size="xs">
                {inline.map((id) => (
                    <span key={id} data-testid={`capability-readonly-${id}`}>
                        <Badge color="blue">
                            <span style={VISUALLY_HIDDEN}>Capability: </span>
                            {badgeText(id)}
                        </Badge>
                    </span>
                ))}
                {rest.length > 0 && (
                    <Popover
                        triggerType="custom"
                        header="Capabilities"
                        size="medium"
                        dismissAriaLabel="Close"
                        content={
                            <SpaceBetween size="xs">
                                {ids.map((id) => (
                                    <div key={id} data-testid={`capability-readonly-${id}-detail`}>
                                        <Box variant="strong">{nameOf(id)}</Box>
                                        {!isAvailable(id) && (
                                            <Box variant="small" color="text-status-inactive">
                                                {CAPABILITY_NOT_AVAILABLE_TEXT}
                                            </Box>
                                        )}
                                        {byId.get(id)?.description && (
                                            <Box variant="small">{byId.get(id)?.description}</Box>
                                        )}
                                    </div>
                                ))}
                            </SpaceBetween>
                        }
                    >
                        <button
                            type="button"
                            aria-label={`Show all ${ids.length} capabilities`}
                            data-testid="capability-badges-more"
                            style={{
                                background: "none",
                                border: 0,
                                padding: 0,
                                cursor: "pointer",
                                font: "inherit",
                            }}
                        >
                            <Badge color="blue">{`+${rest.length}`}</Badge>
                        </button>
                    </Popover>
                )}
            </SpaceBetween>
        </span>
    );
};

export default AssetCapabilityBadges;
