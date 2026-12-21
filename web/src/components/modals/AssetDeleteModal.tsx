/*
 * Copyright 2024 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React, { useState, useEffect } from "react";
import {
    Modal,
    Box,
    SpaceBetween,
    Button,
    FormField,
    Input,
    SegmentedControl,
    Alert,
    Spinner,
    Toggle,
} from "@cloudscape-design/components";
import {
    archiveAssetDelete,
    deleteAssetPermanentDelete,
    archiveFile,
    deleteFilePermanent,
} from "../../services/APIService";
import Synonyms from "../../synonyms";

interface AssetDeleteModalProps {
    visible: boolean;
    onDismiss: () => void;
    onSuccess: (operation: "archive" | "delete") => void;

    // Mode selection (defaults to 'asset' for backward compatibility)
    mode?: "asset" | "file";

    // Asset mode props
    selectedAssets?: any[];

    // File mode props
    selectedFiles?: any[];
    assetId?: string;

    // Common props
    databaseId?: string;

    // Force delete mode for archived files
    forceDeleteMode?: boolean;

    // Whether the role may permanently delete; without it only archiving is offered
    canPermanentlyDelete?: boolean;
}

interface AssetDeleteState {
    operation: "archive" | "delete";
    reason: string;
    confirmationText: string;
    loading: boolean;
    error: string | null;
    currentItemIndex: number;
    processedCount: number;
    // Items finished before another was refused; the list behind the modal needs a refresh on close.
    completedBeforeFailure: number;
}

const AssetDeleteModal: React.FC<AssetDeleteModalProps> = ({
    visible,
    onDismiss,
    onSuccess,
    mode = "asset",
    selectedAssets = [],
    selectedFiles = [],
    databaseId,
    assetId,
    forceDeleteMode = false,
    canPermanentlyDelete = true,
}) => {
    const [state, setState] = useState<AssetDeleteState>({
        operation: forceDeleteMode ? "delete" : "archive",
        reason: "",
        confirmationText: "",
        loading: false,
        error: null,
        currentItemIndex: 0,
        processedCount: 0,
        completedBeforeFailure: 0,
    });
    const [reasonError, setReasonError] = useState("");

    // Reset state when modal opens/closes
    useEffect(() => {
        if (visible) {
            setState({
                operation: forceDeleteMode ? "delete" : "archive",
                reason: "",
                confirmationText: "",
                loading: false,
                error: null,
                currentItemIndex: 0,
                processedCount: 0,
                completedBeforeFailure: 0,
            });
            setReasonError("");
        }
    }, [visible, forceDeleteMode]);

    // Determine if we're dealing with assets or files
    const isAssetMode = mode === "asset";
    const items = isAssetMode ? selectedAssets : selectedFiles;

    // Get display information
    const isMultipleItems = items.length > 1;
    const itemName = isMultipleItems
        ? `${items.length} ${isAssetMode ? Synonyms.Assets : "Files"}`
        : isAssetMode
        ? items[0]?.assetName || items[0]?.str_assetname
        : items[0]?.name || items[0]?.displayName || "file";

    const handleOperationChange = (operation: "archive" | "delete") => {
        setState((prev) => ({ ...prev, operation }));
    };

    const handleReasonChange = (value: string) => {
        setState((prev) => ({ ...prev, reason: value }));
    };

    const handleConfirmationTextChange = (value: string) => {
        setState((prev) => ({ ...prev, confirmationText: value }));
    };

    const validateForm = (): boolean => {
        // For asset archive, reason is required
        if (isAssetMode && state.operation === "archive" && !state.reason.trim()) {
            setState((prev) => ({ ...prev, error: "Please provide a reason for archiving." }));
            return false;
        }

        // For both asset and file delete, confirmation is required
        if (state.operation === "delete" && state.confirmationText !== "delete") {
            setState((prev) => ({
                ...prev,
                error: "Please type 'delete' to confirm permanent deletion.",
            }));
            return false;
        }

        return true;
    };

    // Check if the form is valid for enabling/disabling the submit button
    const isFormValid = (): boolean => {
        if (state.operation === "archive") {
            // For asset archive, reason is required; for file archive, no reason needed
            return !isAssetMode || state.reason.trim().length > 0;
        }

        if (state.operation === "delete") {
            return state.confirmationText === "delete";
        }

        return false;
    };

    const processAsset = async (asset: any) => {
        // Get the database ID either from props or from the asset itself
        const dbId = databaseId || asset.databaseId || asset.str_databaseid;
        const aId = asset.assetId || asset.str_assetid;

        if (!dbId || !aId) {
            throw new Error("Missing database ID or asset ID");
        }

        let response;

        if (state.operation === "archive") {
            response = await archiveAssetDelete({
                databaseId: dbId,
                assetId: aId,
                body: {
                    confirmArchive: true,
                    reason: state.reason,
                },
            });
        } else {
            response = await deleteAssetPermanentDelete({
                databaseId: dbId,
                assetId: aId,
                body: {
                    confirmPermanentDelete: true,
                },
            });
        }

        // Check for API error tuple [false, errorMessage]
        if (Array.isArray(response) && response[0] === false) {
            throw new Error(response[1] || `Failed to ${state.operation} ${Synonyms.asset}.`);
        }

        return response;
    };

    const processFile = async (file: any) => {
        // For files, we need both databaseId and assetId
        if (!databaseId || !assetId) {
            throw new Error("Missing database ID or asset ID for file operation");
        }

        // Get the file path
        const filePath = file.relativePath;
        const isFolder = file.isFolder || file.keyPrefix?.endsWith("/") || false;

        let response;

        if (state.operation === "archive") {
            response = await archiveFile({
                databaseId,
                assetId,
                body: {
                    filePath: filePath,
                    isPrefix: isFolder,
                },
            });
        } else {
            response = await deleteFilePermanent({
                databaseId,
                assetId,
                body: {
                    filePath: filePath,
                    isPrefix: isFolder,
                    confirmPermanentDelete: true,
                },
            });
        }

        // Check for API error tuple [false, errorMessage]
        if (Array.isArray(response) && response[0] === false) {
            throw new Error(response[1] || `Failed to ${state.operation} file.`);
        }

        return response;
    };

    const handleSubmit = async () => {
        if (!validateForm()) {
            return;
        }

        setState((prev) => ({ ...prev, loading: true, error: null }));

        // Every item is attempted: one refusal does not stop the rest, and the refusals are named.
        const refused: string[] = [];
        const refusedReasons: string[] = [];
        let done = 0;
        for (let i = 0; i < items.length; i++) {
            setState((prev) => ({
                ...prev,
                currentItemIndex: i,
                processedCount: i,
            }));
            try {
                // Process asset or file based on mode
                if (isAssetMode) {
                    await processAsset(items[i]);
                } else {
                    await processFile(items[i]);
                }
                done += 1;
            } catch (error: any) {
                // Console logging only: a % specifier in the interpolated value can at most garble this
                // one log line; nothing is executed, stored or returned from it.
                // nosemgrep: javascript.lang.security.audit.unsafe-formatstring.unsafe-formatstring
                console.error(`Error processing ${isAssetMode ? "assets" : "files"}:`, error);
                const item = items[i];
                const label = isAssetMode
                    ? item?.assetName || item?.str_assetname || item?.assetId || item?.str_assetid
                    : item?.name || item?.displayName || item?.relativePath;
                const reason =
                    error?.message ||
                    `An error occurred while processing the ${
                        isAssetMode ? Synonyms.asset : "file"
                    }.`;
                refused.push(`${label || `Item ${i + 1}`}: ${reason}`);
                refusedReasons.push(reason);
            }
        }

        if (refused.length === 0) {
            // All items processed successfully
            setState((prev) => ({
                ...prev,
                loading: false,
                processedCount: items.length,
            }));

            // Call the success callback
            onSuccess(state.operation);
            return;
        }

        setState((prev) => ({
            ...prev,
            loading: false,
            processedCount: items.length,
            completedBeforeFailure: done,
            error:
                // One selected item keeps the API's own message as it was.
                items.length === 1
                    ? refusedReasons[0]
                    : (done > 0
                          ? `${done} of ${items.length} ${
                                isAssetMode ? Synonyms.assets : "files"
                            } done. Not done: `
                          : `Nothing was done. `) + refused.join("; "),
        }));
    };

    // Closing after some items finished refreshes the list behind the modal.
    const handleDismiss = () => {
        if (state.completedBeforeFailure > 0) {
            onSuccess(state.operation);
        } else {
            onDismiss();
        }
    };

    const getModalTitle = () => {
        const itemType = isAssetMode
            ? isMultipleItems
                ? Synonyms.Assets
                : Synonyms.Asset
            : isMultipleItems
            ? "Files"
            : "File";

        if (state.operation === "archive") {
            return `Archive ${itemType}`;
        } else {
            return `Permanently Delete ${itemType}`;
        }
    };

    return (
        <Modal
            visible={visible}
            onDismiss={handleDismiss}
            header={getModalTitle()}
            size="medium"
            footer={
                <Box float="right">
                    <SpaceBetween direction="horizontal" size="xs">
                        <Button variant="link" onClick={handleDismiss} disabled={state.loading}>
                            Cancel
                        </Button>
                        <Button
                            variant="primary"
                            onClick={handleSubmit}
                            disabled={state.loading || !isFormValid()}
                        >
                            {state.loading ? (
                                <SpaceBetween direction="horizontal" size="xs">
                                    <Spinner />
                                    {`Processing ${state.processedCount + 1}/${items.length}`}
                                </SpaceBetween>
                            ) : state.operation === "archive" ? (
                                "Archive"
                            ) : (
                                "Delete"
                            )}
                        </Button>
                    </SpaceBetween>
                </Box>
            }
        >
            <SpaceBetween direction="vertical" size="l">
                {state.error && (
                    <Alert
                        type="error"
                        dismissible
                        onDismiss={() => setState((prev) => ({ ...prev, error: null }))}
                    >
                        {state.error}
                    </Alert>
                )}

                <Box variant="p">
                    {state.operation === "archive" ? (
                        <>
                            Are you sure you want to archive <b>{itemName}</b>?
                            <br />
                            {isAssetMode
                                ? `Archived ${Synonyms.assets} will not appear in normal results but can be restored later.`
                                : "Archived files will not appear in normal results but can be restored later."}
                        </>
                    ) : (
                        <>
                            Are you sure you want to permanently delete <b>{itemName}</b>?
                            <br />
                            <b>Warning:</b> This action cannot be undone. All data will be
                            permanently removed.
                        </>
                    )}
                </Box>

                {!forceDeleteMode && canPermanentlyDelete && (
                    <Toggle
                        onChange={({ detail }) =>
                            handleOperationChange(detail.checked ? "delete" : "archive")
                        }
                        checked={state.operation === "delete"}
                    >
                        Permanently delete {isAssetMode ? Synonyms.asset : "file"} instead of
                        archiving. This will remove all versions and sub-versions associated with
                        the entity.
                    </Toggle>
                )}

                {/* Only show reason field for asset archiving */}
                {isAssetMode && state.operation === "archive" && (
                    <FormField
                        label="Reason for archiving *"
                        description={`Please provide a reason for archiving this ${Synonyms.asset}.`}
                        errorText={reasonError}
                    >
                        <Input
                            value={state.reason}
                            onChange={({ detail }) => {
                                handleReasonChange(detail.value);
                                setReasonError(!detail.value.trim() ? "Reason is required" : "");
                            }}
                            placeholder="Enter reason for archiving"
                            disabled={state.loading}
                        />
                    </FormField>
                )}

                {state.operation === "delete" && (
                    <FormField
                        label="Confirmation"
                        description="Type 'delete' to confirm permanent deletion."
                        errorText={
                            state.error && state.confirmationText !== "delete"
                                ? "Please type 'delete' to confirm"
                                : undefined
                        }
                    >
                        <Input
                            value={state.confirmationText}
                            onChange={({ detail }) => handleConfirmationTextChange(detail.value)}
                            placeholder="Type 'delete' to confirm"
                            disabled={state.loading}
                        />
                    </FormField>
                )}
            </SpaceBetween>
        </Modal>
    );
};

export default AssetDeleteModal;
