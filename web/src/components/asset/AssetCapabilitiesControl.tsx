/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { useState } from "react";
import Box from "@cloudscape-design/components/box";
import Button from "@cloudscape-design/components/button";
import Checkbox from "@cloudscape-design/components/checkbox";
import ExpandableSection from "@cloudscape-design/components/expandable-section";
import FormField from "@cloudscape-design/components/form-field";
import Modal from "@cloudscape-design/components/modal";
import SpaceBetween from "@cloudscape-design/components/space-between";
import Synonyms from "../../synonyms";
import { SecureConfigAssetCapability, sortedCapabilityIds } from "../../common/assetCapabilities";

export const CAPABILITY_NOT_AVAILABLE_TEXT = "Not available in this deployment";

export interface AssetCapabilitiesControlProps {
    /** The registry the API returned in /secure-config. */
    registry: SecureConfigAssetCapability[];
    /** The ids currently selected, stored unavailable ids included. */
    selected: string[];
    /** The ids the asset stored when the form opened (edit mode). */
    stored?: string[];
    mode: "create" | "edit" | "readOnly";
    onChange?: (ids: string[]) => void;
    /** A refusal from the API, shown inline. */
    error?: string;
    /** When given, only these ids may be added (the database's allowed list, read from the API). */
    allowedIds?: string[];
}

/**
 * Shows and sets the capabilities of an asset. What may be picked is the intersection of what the
 * API reports as available and what the caller passes as `allowedIds` (the database's list, also
 * from the API). The API re-validates every write; this component decides nothing about access.
 */
export const AssetCapabilitiesControl = ({
    registry,
    selected,
    stored = [],
    mode,
    onChange,
    error,
    allowedIds,
}: AssetCapabilitiesControlProps) => {
    const [pendingRemoval, setPendingRemoval] = useState<SecureConfigAssetCapability | null>(null);
    const byId = new Map(registry.map((entry) => [entry.id, entry]));
    const current = sortedCapabilityIds(selected);
    const storedIds = sortedCapabilityIds(stored);
    const isAllowed = (id: string) => allowedIds === undefined || allowedIds.includes(id);

    if (mode === "readOnly") {
        if (current.length === 0) return null;
        return (
            <div data-testid="asset-capabilities-readonly">
                <SpaceBetween size="xxs">
                    {current.map((id) => {
                        const entry = byId.get(id);
                        return (
                            <Box key={id} data-testid={`capability-readonly-${id}`}>
                                {entry?.label || id}
                                {!entry?.available && (
                                    <Box
                                        variant="small"
                                        color="text-status-inactive"
                                        display="inline"
                                    >
                                        {` (${CAPABILITY_NOT_AVAILABLE_TEXT})`}
                                    </Box>
                                )}
                            </Box>
                        );
                    })}
                </SpaceBetween>
            </div>
        );
    }

    // A stored id that is not available (or no longer registered) is read-only text and is always
    // kept in what onChange reports.
    const unavailableStored = storedIds.filter((id) => !byId.get(id)?.available);
    // A pickable entry is available and either allowed, or already stored (so it stays removable).
    const pickable = registry.filter(
        (entry) =>
            entry.available &&
            (mode === "create"
                ? isAllowed(entry.id)
                : isAllowed(entry.id) || storedIds.includes(entry.id))
    );

    if (pickable.length === 0 && unavailableStored.length === 0) return null;

    const emit = (ids: string[]) => onChange?.(sortedCapabilityIds(ids));
    const toggle = (entry: SecureConfigAssetCapability, checked: boolean) => {
        if (checked) {
            emit([...current, entry.id]);
        } else if (mode === "edit" && storedIds.includes(entry.id)) {
            setPendingRemoval(entry);
        } else {
            emit(current.filter((id) => id !== entry.id));
        }
    };

    return (
        <FormField
            label="Capabilities"
            description={`Optional features this ${Synonyms.asset} takes part in.`}
            errorText={error}
            data-testid="asset-capabilities-control"
        >
            <div role="group" aria-label="Capabilities" data-testid="asset-capabilities-group">
                <SpaceBetween size="xs">
                    {pickable.map((entry) => (
                        <div key={entry.id}>
                            <Checkbox
                                checked={current.includes(entry.id)}
                                onChange={({ detail }) => toggle(entry, detail.checked)}
                                description={entry.description}
                                data-testid={`capability-${entry.id}`}
                            >
                                {entry.label}
                            </Checkbox>
                            {(entry.filesConsidered.length > 0 || entry.produces.length > 0) && (
                                <ExpandableSection
                                    headerText={`${entry.label} details`}
                                    variant="footer"
                                >
                                    {entry.filesConsidered.length > 0 && (
                                        <Box variant="small">
                                            Files considered: {entry.filesConsidered.join(", ")}
                                        </Box>
                                    )}
                                    {entry.produces.length > 0 && (
                                        <Box variant="small">
                                            Produces: {entry.produces.join(", ")}
                                        </Box>
                                    )}
                                </ExpandableSection>
                            )}
                        </div>
                    ))}
                    {unavailableStored.map((id) => (
                        <Box key={id} data-testid={`capability-unavailable-${id}`}>
                            {byId.get(id)?.label || id}
                            <Box variant="small" color="text-status-inactive" display="inline">
                                {` (${CAPABILITY_NOT_AVAILABLE_TEXT})`}
                            </Box>
                        </Box>
                    ))}
                </SpaceBetween>
            </div>
            <Modal
                visible={pendingRemoval !== null}
                onDismiss={() => setPendingRemoval(null)}
                header={`Remove ${pendingRemoval?.label ?? "capability"}?`}
                footer={
                    <Box float="right">
                        <SpaceBetween direction="horizontal" size="xs">
                            <Button variant="link" onClick={() => setPendingRemoval(null)}>
                                Cancel
                            </Button>
                            <Button
                                variant="primary"
                                data-testid="capability-remove-confirm"
                                onClick={() => {
                                    if (pendingRemoval) {
                                        emit(current.filter((id) => id !== pendingRemoval.id));
                                    }
                                    setPendingRemoval(null);
                                }}
                            >
                                Remove
                            </Button>
                        </SpaceBetween>
                    </Box>
                }
            >
                {pendingRemoval?.removalEffect}
            </Modal>
        </FormField>
    );
};

export default AssetCapabilitiesControl;
