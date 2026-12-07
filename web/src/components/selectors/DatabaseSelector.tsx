/*
 * Copyright 2022 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React, { useEffect, useState } from "react";
import { fetchAllDatabases } from "../../services/APIService";
import { Select } from "@cloudscape-design/components";
import Synonyms from "../../synonyms";
import { isBucketDisconnected } from "../../context/BucketDisconnectedContext";

const DatabaseSelector = (props: any) => {
    // `disableDisconnected`: a database whose bucket registration left the configuration cannot take new
    // assets (the API answers 409), so the create-asset picker lists it disabled with the reason. Absent or
    // false elsewhere: the database itself is still valid, e.g. for tags and metadata.
    const { showGlobal = false, disableDisconnected = false, ...restProps } = props;
    const [reload, setReload] = useState(true);
    const [allItems, setAllItems] = useState<any[]>([]);

    useEffect(() => {
        const getData = async () => {
            const items = await fetchAllDatabases();
            if (items !== false && Array.isArray(items)) {
                setReload(false);
                setAllItems(items);
            }
        };
        if (reload) {
            getData();
        }
    }, [reload]);

    // Create a map of databaseId to full database object for easy lookup
    const databaseMap = React.useMemo(() => {
        const map: { [key: string]: any } = {};
        allItems.forEach((item: any) => {
            map[item.databaseId] = item;
        });
        return map;
    }, [allItems]);

    // Wrap the onChange to include the full database object (backwards compatible)
    const handleChange = (event: any) => {
        if (props.onChange) {
            // For backwards compatibility, check if the consumer expects the enhanced event
            // If selectedDatabase is accessed, provide it; otherwise, pass through as-is
            const selectedValue = event.detail.selectedOption.value;

            // Handle GLOBAL option (doesn't have a database object)
            const selectedDb = selectedValue === "GLOBAL" ? null : databaseMap[selectedValue];

            // Create enhanced event with selectedDatabase (can be null for GLOBAL)
            const enhancedEvent = {
                ...event,
                detail: {
                    ...event.detail,
                    selectedDatabase: selectedDb, // Add full database object (or null for GLOBAL)
                },
            };

            props.onChange(enhancedEvent);
        }
    };

    return (
        <Select
            /* Named and placeheld here rather than at each call site: `selectedAriaLabel` below
               names the SELECTED-STATE announcement, not the control, so a caller that wraps this in
               nothing renders a combobox a screen reader announces with no name at all. Declared
               before the spread so a caller can still override any of the three. */
            ariaLabel={`Select ${Synonyms.Database}`}
            placeholder={`Choose a ${Synonyms.database}`}
            selectedOption={null}
            {...restProps}
            onChange={handleChange}
            options={[
                // The globe marks the shared scope so it reads distinctly from a real database,
                // matching ScopeBadge, which labels a global tag/tag type the same way.
                ...(showGlobal ? [{ label: "🌐 GLOBAL", value: "GLOBAL" }] : []),
                ...allItems.map((item) => {
                    const disconnected = disableDisconnected && isBucketDisconnected(item);
                    return {
                        label: item.databaseId,
                        value: item.databaseId,
                        ...(disconnected
                            ? {
                                  disabled: true,
                                  description:
                                      "The storage bucket of this database is not connected",
                              }
                            : {}),
                    };
                }),
            ]}
            filteringType="auto"
            selectedAriaLabel="Selected"
            data-testid="database-select"
        />
    );
};

export default DatabaseSelector;
