/*
 * Copyright 2022 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { useState, useEffect } from "react";
import PropTypes from "prop-types";
import { useCollection } from "@cloudscape-design/collection-hooks";
import {
    Button,
    Header,
    Pagination,
    Select,
    Table,
    TextFilter,
    Flashbar,
    SpaceBetween,
    Modal,
    Box,
    Alert,
} from "@cloudscape-design/components";
import CollectionPreferences from "@cloudscape-design/components/collection-preferences";
import { EmptyState } from "../../common/common-components";
import { paginationLabels, tableSelectionLabels } from "../../common/helpers/labels";
import { escapeRegExp } from "../../common/utils/escapeRegExp";
import ListDefinition from "./list-definitions/types/ListDefinition";
import { byText } from "./tableSorting";

export default function TableList(props: any) {
    //props
    const {
        allItems,
        loading,
        listDefinition,
        databaseId,
        setReload,
        createNewElement,
        UpdateSelectedElement,
        editEnabled,
        onReload,
        hideDeleteButton = false,
        // Decides Delete Selected per row: every selected row must allow it.
        deleteEnabled,
        // Receives the rows the table shows (the current page).
        onItemsChange,
        customHeaderActions,
        onSelectionChange,
        customFilterControls,
        // The last load failed: the empty table says nothing was loaded rather than that none exist.
        loadFailed = false,
    } = props;
    const {
        columnDefinitions,
        visibleColumns,
        filterColumns,
        pluralName,
        pluralNameTitleCase,
        singularNameTitleCase,
        deleteFunction,
        wrapLines = false,
        hiddenColumns: defaultHiddenColumns,
        emptyTitle,
        emptySubtitle,
    } = listDefinition;
    // A row's value in a column: the column's own `value` for a column computed from the row, else
    // the row's field of the column's id. The cell, the text filter and the sorting all read it.
    const columnValues: Record<string, (item: any) => any> = Object.fromEntries(
        columnDefinitions
            .filter((column: any) => typeof column.value === "function")
            .map((column: any) => [column.id, column.value])
    );
    const valueOf = (item: any, columnName: string) =>
        columnValues[columnName] ? columnValues[columnName](item) : item?.[columnName];
    const columnPreferencesEnabled = Array.isArray(defaultHiddenColumns);
    const [hiddenColumns, setHiddenColumns] = useState<string[]>(defaultHiddenColumns || []);
    const offeredColumns = visibleColumns.filter((columnName: any) => {
        if (!databaseId) return true;
        if (columnName === "databaseId") return false;
        return true;
    });
    const filteredVisibleColumns = offeredColumns.filter(
        (columnName: any) => !hiddenColumns.includes(columnName)
    );
    const filteredFilterColumns = filterColumns.filter((filterColumn: any) => {
        if (!databaseId) return true;
        if (filterColumn.name === "databaseId") return false;
        return true;
    });
    //state
    const [editOpen, setEditOpen] = useState(false);
    const [showDeleteModal, setShowDeleteModal] = useState(false);

    const [activeFilters, setActiveFilters] = useState<any>(
        filteredFilterColumns.reduce((acc: any, cur: any) => {
            acc[cur.name] = null;
            return acc;
        }, {})
    );
    const [deleting, setDeleting] = useState(false);
    const [deleteResult, setDeleteResult] = useState<any>({
        result: "",
        items: [],
    });
    //private functions
    const getMatchesCountText = (items: any) => {
        return `Found ${items} ${pluralName}.`;
    };
    // The name a row's selection checkbox is announced with: its first visible column.
    const selectionItemName = (item: any) =>
        String(item?.[filteredVisibleColumns[0]] || item?.[listDefinition.elementId] || "");
    const highlightMatches = (text: any, match: any = ""): any => {
        let newText = text + "";
        if (match !== "") {
            // The filter text is raw user input read out of the live DOM on every cell render, so it
            // must be escaped before it becomes a pattern: `new RegExp("(")` THROWS rather than
            // failing to match, and a throw in a cell renderer blanks the whole page. Empty tokens are
            // dropped as well — consecutive spaces yield "", whose regex matches at every position and
            // would wrap every character in the highlight markers.
            match = match
                .split(" ")
                .map((word: any) => word.toLowerCase())
                .filter((word: string) => word !== "");
            for (let i = 0; i < match.length; i++) {
                const regEx = new RegExp(escapeRegExp(match[i]), "ig");
                newText = newText.replaceAll(regEx, ($replace: any) => `||${$replace}||`);
            }
            return newText.split("||").map((segment: any, i: number) => {
                if (match.includes(segment.toLowerCase())) {
                    return <strong key={i}>{segment}</strong>;
                }
                return <span key={i}>{segment}</span>;
            });
        }
        return newText;
    };

    //implementation per polaris docs example
    const { items, actions, filteredItemsCount, collectionProps, filterProps, paginationProps } =
        useCollection(allItems, {
            selection: {
                trackBy: listDefinition.elementId,
            },
            filtering: {
                empty: loadFailed ? (
                    <EmptyState
                        title={`${pluralNameTitleCase} not loaded`}
                        subtitle={`The ${pluralName} could not be loaded.`}
                    />
                ) : (
                    <EmptyState
                        title={emptyTitle || `No ${pluralName}`}
                        subtitle={emptySubtitle || `No ${pluralName} to display.`}
                    />
                ),
                noMatch: (
                    <EmptyState
                        title="No matches"
                        subtitle="We can't find a match."
                        action={
                            <Button onClick={() => actions.setFiltering("")}>Clear filter</Button>
                        }
                    />
                ),
                filteringFunction: (item: any, filteringText: string) => {
                    // First check active filters
                    for (let i = 0; i < filteredFilterColumns.length; i++) {
                        const filterColumnName = filteredFilterColumns[i].name;
                        if (activeFilters[filterColumnName] !== null) {
                            if (item[filterColumnName] !== activeFilters[filterColumnName])
                                return false;
                        }
                    }

                    const filteringTextLowerCase = filteringText.toLowerCase();
                    if (filteringTextLowerCase !== "") {
                        // Check if ANY offered column matches, shown or hidden by preference
                        for (let i = 0; i < offeredColumns.length; i++) {
                            const visibleColumnName = offeredColumns[i];
                            const value = valueOf(item, visibleColumnName);
                            // Handle null, undefined, and convert to string for comparison
                            if (
                                value !== undefined &&
                                value !== null &&
                                value.toString().toLowerCase().indexOf(filteringTextLowerCase) !==
                                    -1
                            ) {
                                return true;
                            }
                        }
                        // If we get here, no match was found
                        return false;
                    }
                    // If no filtering text, include the item
                    return true;
                },
            },
            pagination: { pageSize: 15 },
            sorting: {},
        });

    useEffect(() => {
        if (onItemsChange) onItemsChange(items);
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [items]);

    // Notify parent of selection changes
    useEffect(() => {
        if (onSelectionChange) {
            onSelectionChange(collectionProps.selectedItems || []);
        }
    }, [collectionProps.selectedItems, onSelectionChange]);

    const handleFilterSelected = (prop: any, value: any) => {
        const newActiveFilters = Object.assign({}, activeFilters);
        newActiveFilters[prop] = value;
        setActiveFilters(newActiveFilters);
    };

    const handleDeleteElements = async (selected: any) => {
        setDeleting(true);
        for (let i = 0; i < selected.length; i++) {
            const result = await deleteFunction(selected[i]);
            if (result !== false && Array.isArray(result)) {
                if (result[0] === false) {
                    // Some delete functions repeat the message as the detail, or leave it empty.
                    const detail = result[2];
                    setDeleteResult({
                        result: "Error",
                        items: [
                            {
                                header: "Failed to Delete",
                                type: "error",
                                content:
                                    detail && detail !== result[1]
                                        ? `${result[1]}. ${detail}`
                                        : result[1],
                                dismissible: true,
                                dismissLabel: "Dismiss message",
                                onDismiss: () =>
                                    setDeleteResult({
                                        result: "",
                                        items: [],
                                    }),
                            },
                        ],
                    });
                } else {
                    setDeleteResult({
                        result: "Success",
                        items: [],
                    });
                }
            }
        }
        setDeleting(false);
        setReload(true);
        if (onReload) {
            onReload();
        }
    };

    function DeleteModal({ selectedItems, onCancel, onOk }: any) {
        const length = selectedItems.length;
        const title = length > 1 ? pluralNameTitleCase : singularNameTitleCase;
        const shouldHideCancelButton = pluralName === "tag types";
        const itemNames: any[] = [];
        if (pluralName === "tag types") {
            for (let i = 0; i < length; i++) {
                itemNames[i] = selectedItems[i]?.tagTypeName || "unknown";
            }
        }
        if (pluralName === "tags") {
            for (let i = 0; i < length; i++) {
                itemNames[i] = selectedItems[i]?.tagName || "unknown";
            }
        }
        if (pluralName === "Subscriptions") {
            for (let i = 0; i < length; i++) {
                itemNames[i] = selectedItems[i]?.entityValue || "unknown";
            }
        }
        if (pluralName === "Roles") {
            for (let i = 0; i < length; i++) {
                itemNames[i] = selectedItems[i]?.roleName || "unknown";
            }
        }
        // Keyed on the element ID, not the display name: the database list takes its plural
        // name from Synonyms.
        if (listDefinition.elementId === "databaseId") {
            for (let i = 0; i < length; i++) {
                itemNames[i] = selectedItems[i]?.databaseId || "unknown";
            }
        }
        if (pluralName === "Users in Roles") {
            for (let i = 0; i < length; i++) {
                itemNames[i] = selectedItems[i]?.userId || "unknown";
            }
        }
        if (pluralName === "constraints") {
            for (let i = 0; i < length; i++) {
                itemNames[i] = selectedItems[i]?.name || "unknown";
            }
        }
        if (pluralName === "fields") {
            for (let i = 0; i < length; i++) {
                itemNames[i] = selectedItems[i]?.field || "unknown";
            }
        }
        if (pluralName === "pipelines") {
            for (let i = 0; i < length; i++) {
                itemNames[i] = selectedItems[i]?.pipelineId || "unknown";
            }
        }
        if (pluralName === "workflows") {
            for (let i = 0; i < length; i++) {
                itemNames[i] = selectedItems[i]?.workflowId || "unknown";
            }
        }
        if (pluralName === "Cognito User Management") {
            for (let i = 0; i < length; i++) {
                itemNames[i] = selectedItems[i]?.userId || "unknown";
            }
        }
        const showFeatureComingSoonModal = shouldHideCancelButton;
        return (
            <>
                <Modal
                    onDismiss={onCancel}
                    visible={showDeleteModal}
                    size="medium"
                    footer={
                        <Box float="right">
                            <SpaceBetween direction="horizontal" size="xs">
                                <Button variant="link" onClick={onCancel}>
                                    No
                                </Button>
                                <Button variant="primary" onClick={onOk}>
                                    Yes
                                </Button>
                            </SpaceBetween>
                        </Box>
                    }
                    header={"Delete " + title}
                >
                    <div>
                        <p>
                            Do you want to delete {title}: <i>{itemNames.join(", ")}</i>?
                        </p>
                    </div>
                </Modal>
            </>
        );
    }

    return (
        <>
            <Flashbar items={deleteResult.items} />
            <Table
                {...collectionProps}
                header={
                    <Header
                        counter={
                            items.length !== allItems.length
                                ? `(${items.length}/${allItems.length})`
                                : `(${allItems.length})`
                        }
                        actions={
                            <SpaceBetween direction="horizontal" size="xs">
                                {customHeaderActions}
                                {!!editEnabled && (
                                    <Button
                                        disabled={
                                            deleting ||
                                            (collectionProps.selectedItems as any)?.length !== 1 ||
                                            (typeof editEnabled === "function" &&
                                                !editEnabled(collectionProps.selectedItems?.[0]))
                                        }
                                        onClick={() => {
                                            setEditOpen(true);
                                        }}
                                    >
                                        Edit
                                    </Button>
                                )}
                                {!hideDeleteButton && (
                                    <Button
                                        disabled={
                                            deleting ||
                                            (collectionProps.selectedItems as any).length === 0 ||
                                            (!!deleteEnabled &&
                                                !(collectionProps.selectedItems as any[]).every(
                                                    (item) => deleteEnabled(item)
                                                ))
                                        }
                                        onClick={() => {
                                            setShowDeleteModal(true);
                                        }}
                                    >
                                        Delete Selected
                                    </Button>
                                )}
                                {createNewElement}
                            </SpaceBetween>
                        }
                    >
                        {pluralNameTitleCase}
                    </Header>
                }
                columnDefinitions={columnDefinitions.map(
                    ({ id, header, CellWrapper, sortingField, value: computed }: any) => {
                        return {
                            id,
                            header,
                            cell: (e: any) => {
                                const value = valueOf(e, id);
                                // Don't pass null or undefined to highlightMatches
                                if (value === null || value === undefined) {
                                    return <CellWrapper item={e}>{""}</CellWrapper>;
                                }
                                return (
                                    <CellWrapper item={e}>
                                        {highlightMatches(
                                            value,
                                            (() => {
                                                const textFilterCaptureElement =
                                                    document.getElementById("textFilterCapture");
                                                const textFilterInputElement =
                                                    textFilterCaptureElement!.querySelectorAll(
                                                        ":scope input"
                                                    )[0] as HTMLInputElement;
                                                return textFilterInputElement?.value;
                                            })()
                                        )}
                                    </CellWrapper>
                                );
                            },
                            sortingField,
                            // A computed column sorts by the value it shows (`sortingField` stays
                            // its key, which the table matches the sorted column by).
                            ...(computed && sortingField
                                ? { sortingComparator: byText(computed) }
                                : {}),
                        };
                    }
                )}
                visibleColumns={filteredVisibleColumns}
                wrapLines={wrapLines}
                items={items}
                loading={loading}
                selectionType={"multi"}
                ariaLabels={tableSelectionLabels(
                    selectionItemName,
                    `${pluralNameTitleCase} selection`
                )}
                pagination={<Pagination {...paginationProps} ariaLabels={paginationLabels} />}
                preferences={
                    columnPreferencesEnabled ? (
                        <CollectionPreferences
                            title="Preferences"
                            confirmLabel="Confirm"
                            cancelLabel="Cancel"
                            preferences={{ visibleContent: filteredVisibleColumns }}
                            onConfirm={({ detail }) => {
                                const shown = detail.visibleContent || filteredVisibleColumns;
                                setHiddenColumns(
                                    offeredColumns.filter(
                                        (columnName: string) => !shown.includes(columnName)
                                    )
                                );
                            }}
                            visibleContentPreference={{
                                title: "Select visible columns",
                                options: [
                                    {
                                        label: `${
                                            singularNameTitleCase || pluralNameTitleCase
                                        } properties`,
                                        options: offeredColumns.map((columnName: string) => {
                                            const column = columnDefinitions.find(
                                                (c: any) => c.id === columnName
                                            );
                                            return {
                                                id: columnName,
                                                label:
                                                    typeof column?.header === "string"
                                                        ? column.header
                                                        : columnName,
                                            };
                                        }),
                                    },
                                ],
                            }}
                        />
                    ) : undefined
                }
                filter={
                    <div
                        style={{
                            display: "flex",
                            alignItems: "center",
                            gap: "8px",
                            flexWrap: "wrap",
                        }}
                    >
                        <div
                            id="textFilterCapture"
                            style={{
                                display: "flex",
                                alignItems: "center",
                                gap: "8px",
                                flex: "1 1 250px",
                                minWidth: "200px",
                            }}
                        >
                            <TextFilter
                                id={"test"}
                                {...filterProps}
                                countText={getMatchesCountText(filteredItemsCount)}
                                filteringAriaLabel={`Filter ${pluralName}`}
                            />
                            <Button
                                iconName="refresh"
                                variant="icon"
                                onClick={() => setReload(true)}
                                loading={loading}
                                ariaLabel="Refresh data"
                            />
                        </div>
                        <div
                            style={{
                                display: "flex",
                                alignItems: "center",
                                gap: "8px",
                                flexWrap: "wrap",
                            }}
                        >
                            {customFilterControls}
                            <div
                                style={{
                                    display: "flex",
                                    alignItems: "center",
                                    gap: "8px",
                                    flexWrap: "wrap",
                                }}
                            >
                                {filteredFilterColumns.map((filterColumn: any, i: number) => {
                                    const selectedValue = activeFilters[filterColumn.name];
                                    if (
                                        pluralName !== "tag types" &&
                                        pluralName !== "tags" &&
                                        pluralName !== "Subscriptions" &&
                                        pluralName !== "User Roles" &&
                                        pluralName !== "Cognito User Management"
                                    )
                                        return (
                                            <Select
                                                key={i}
                                                selectedOption={
                                                    selectedValue === null ||
                                                    selectedValue === undefined
                                                        ? null
                                                        : {
                                                              label:
                                                                  typeof selectedValue === "boolean"
                                                                      ? selectedValue
                                                                          ? "True"
                                                                          : "False"
                                                                      : selectedValue === ""
                                                                      ? "(none)"
                                                                      : String(selectedValue),
                                                              value: selectedValue,
                                                          }
                                                }
                                                onChange={({ detail }) => {
                                                    handleFilterSelected(
                                                        filterColumn.name,
                                                        detail?.selectedOption?.value
                                                    );
                                                }}
                                                options={
                                                    (
                                                        [
                                                            {
                                                                label: <em>all</em>,
                                                                value: null,
                                                            },
                                                        ] as any
                                                    ).concat(
                                                        [
                                                            ...new Set(
                                                                allItems.map(
                                                                    (row: any) =>
                                                                        row[filterColumn.name]
                                                                )
                                                            ),
                                                        ]
                                                            .filter(
                                                                (v: any) =>
                                                                    v !== undefined && v !== null
                                                            )
                                                            .map((cellValue: any) => {
                                                                const displayLabel =
                                                                    typeof cellValue === "boolean"
                                                                        ? cellValue
                                                                            ? "True"
                                                                            : "False"
                                                                        : cellValue === ""
                                                                        ? "(none)"
                                                                        : String(cellValue);
                                                                return {
                                                                    label: displayLabel,
                                                                    value: cellValue,
                                                                };
                                                            })
                                                    ) as any
                                                }
                                                placeholder={filterColumn.placeholder}
                                                selectedAriaLabel="Selected"
                                            />
                                        );
                                })}
                            </div>
                        </div>
                    </div>
                }
            />
            <DeleteModal
                selectedItems={collectionProps.selectedItems}
                onCancel={() => setShowDeleteModal(false)}
                onOk={() => {
                    handleDeleteElements(collectionProps.selectedItems);
                    setShowDeleteModal(false);
                }}
            />

            {UpdateSelectedElement && (collectionProps.selectedItems as any)?.length === 1 && (
                <UpdateSelectedElement
                    open={editOpen}
                    setOpen={setEditOpen}
                    setReload={setReload}
                    initState={
                        // Resolve the selected item from the freshest allItems by its
                        // tracked id. useCollection retains the originally selected
                        // object reference across data reloads (selection is tracked
                        // by id, not by content), which would otherwise hand the edit
                        // modal stale pre-reload data.
                        allItems.find(
                            (item: any) =>
                                item[listDefinition.elementId] ===
                                (collectionProps.selectedItems?.[0] as any)?.[
                                    listDefinition.elementId
                                ]
                        ) ?? collectionProps.selectedItems?.[0]
                    }
                    reloadChild={onReload}
                />
            )}
        </>
    );
}

TableList.propTypes = {
    allItems: PropTypes.array.isRequired,
    loading: PropTypes.bool.isRequired,
    setReload: PropTypes.func.isRequired,
    listDefinition: PropTypes.instanceOf(ListDefinition as any).isRequired,
    databaseId: PropTypes.string,
    // A function decides Edit for the one selected row.
    editEnabled: PropTypes.oneOfType([PropTypes.bool, PropTypes.func]),
    deleteEnabled: PropTypes.func,
    onItemsChange: PropTypes.func,
    UpdateSelectedElement: PropTypes.func,
    createNewElement: PropTypes.element,
    onReload: PropTypes.func,
    customHeaderActions: PropTypes.element,
    onSelectionChange: PropTypes.func,
    hideDeleteButton: PropTypes.bool,
    customFilterControls: PropTypes.element,
    loadFailed: PropTypes.bool,
};
