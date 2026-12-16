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
    Alert,
    Spinner,
    Container,
    ColumnLayout,
    Toggle,
} from "@cloudscape-design/components";
import { fetchAsset, unarchiveAsset } from "../../services/APIService";
import Synonyms from "../../synonyms";

interface AssetUnarchiveModalProps {
    visible: boolean;
    onDismiss: () => void;
    onSuccess: () => void;
    selectedAsset: any;
    databaseId?: string;
}

interface AssetUnarchiveState {
    reason: string;
    unarchiveFiles: boolean;
    loading: boolean;
    error: string | null;
    assetDetails: any | null;
    loadingDetails: boolean;
}

const AssetUnarchiveModal: React.FC<AssetUnarchiveModalProps> = ({
    visible,
    onDismiss,
    onSuccess,
    selectedAsset,
    databaseId,
}) => {
    const [state, setState] = useState<AssetUnarchiveState>({
        reason: "",
        unarchiveFiles: false,
        loading: false,
        error: null,
        assetDetails: null,
        loadingDetails: false,
    });
    const [reasonError, setReasonError] = useState("");

    // Fetch asset details when modal opens
    useEffect(() => {
        if (visible && selectedAsset) {
            fetchAssetDetails();
        }
    }, [visible, selectedAsset]);

    // Reset state when modal closes
    useEffect(() => {
        if (!visible) {
            setState({
                reason: "",
                unarchiveFiles: false,
                loading: false,
                error: null,
                assetDetails: null,
                loadingDetails: false,
            });
            setReasonError("");
        }
    }, [visible]);

    const fetchAssetDetails = async () => {
        setState((prev) => ({ ...prev, loadingDetails: true, error: null }));

        try {
            const dbId = databaseId || selectedAsset.databaseId || selectedAsset.str_databaseid;
            const assetId = selectedAsset.assetId || selectedAsset.str_assetid;

            if (!dbId || !assetId) {
                throw new Error(`Missing ${Synonyms.database} ID or ${Synonyms.asset} ID`);
            }

            // Fetch asset details with showArchived=true to get archived assets
            const response = await fetchAsset({ databaseId: dbId, assetId, showArchived: true });

            // Check for API error tuple [false, errorMessage]
            if (Array.isArray(response) && response[0] === false) {
                setState((prev) => ({
                    ...prev,
                    error: response[1] || `Failed to fetch ${Synonyms.asset} details`,
                    loadingDetails: false,
                }));
                return;
            }

            const details = Array.isArray(response) ? response[1] : response;
            // A failed read answers with its message (or false), which is not the asset record.
            if (!details || typeof details !== "object") {
                setState((prev) => ({
                    ...prev,
                    error:
                        typeof details === "string" && details
                            ? details
                            : `Failed to fetch ${Synonyms.asset} details`,
                    loadingDetails: false,
                }));
                return;
            }

            setState((prev) => ({
                ...prev,
                assetDetails: details,
                loadingDetails: false,
            }));
        } catch (error: any) {
            console.error("Error fetching asset details:", error);
            setState((prev) => ({
                ...prev,
                error: error.message || `Failed to fetch ${Synonyms.asset} details`,
                loadingDetails: false,
            }));
        }
    };

    const handleReasonChange = (value: string) => {
        setState((prev) => ({ ...prev, reason: value }));
    };

    const validateForm = (): boolean => {
        if (!state.reason.trim()) {
            setState((prev) => ({
                ...prev,
                error: "Please provide a reason for unarchiving.",
            }));
            return false;
        }
        return true;
    };

    const isFormValid = (): boolean => {
        return state.reason.trim().length > 0;
    };

    const handleSubmit = async () => {
        if (!validateForm()) {
            return;
        }

        setState((prev) => ({ ...prev, loading: true, error: null }));

        try {
            const dbId = databaseId || selectedAsset.databaseId || selectedAsset.str_databaseid;
            const assetId = selectedAsset.assetId || selectedAsset.str_assetid;

            if (!dbId || !assetId) {
                throw new Error(`Missing ${Synonyms.database} ID or ${Synonyms.asset} ID`);
            }

            const response = await unarchiveAsset({
                databaseId: dbId,
                assetId,
                body: {
                    confirmUnarchive: true,
                    reason: state.reason,
                    unarchiveFiles: state.unarchiveFiles,
                },
            });

            // Check for API error tuple [false, errorMessage]
            if (Array.isArray(response) && response[0] === false) {
                setState((prev) => ({
                    ...prev,
                    loading: false,
                    error: response[1] || `Failed to unarchive ${Synonyms.asset}.`,
                }));
                return;
            }

            setState((prev) => ({ ...prev, loading: false }));
            onSuccess();
        } catch (error: any) {
            console.error("Error unarchiving asset:", error);
            setState((prev) => ({
                ...prev,
                loading: false,
                error:
                    error?.response?.data?.message ||
                    error?.message ||
                    `An error occurred while unarchiving the ${Synonyms.asset}.`,
            }));
        }
    };

    const assetName =
        selectedAsset?.assetName || selectedAsset?.str_assetname || `Unknown ${Synonyms.Asset}`;

    const formatDate = (dateString: string | undefined) => {
        if (!dateString) return "N/A";
        try {
            return new Date(dateString).toLocaleString();
        } catch {
            return dateString;
        }
    };

    return (
        <Modal
            visible={visible}
            onDismiss={onDismiss}
            header={`Unarchive ${Synonyms.Asset}`}
            size="medium"
            footer={
                <Box float="right">
                    <SpaceBetween direction="horizontal" size="xs">
                        <Button variant="link" onClick={onDismiss} disabled={state.loading}>
                            Cancel
                        </Button>
                        <Button
                            variant="primary"
                            onClick={handleSubmit}
                            disabled={state.loading || !isFormValid() || state.loadingDetails}
                        >
                            {state.loading ? (
                                <SpaceBetween direction="horizontal" size="xs">
                                    <Spinner />
                                    Unarchiving...
                                </SpaceBetween>
                            ) : (
                                "Unarchive"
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
                    Are you sure you want to unarchive <b>{assetName}</b>?
                    <br />
                    {`This will restore the ${Synonyms.asset} and make it visible in normal search results. ` +
                        `Files previously archived remain archived unless the option below is enabled; ` +
                        `individual files can also be unarchived from the file manager.`}
                </Box>

                {/* Archive Information */}
                {state.loadingDetails ? (
                    <Container>
                        <SpaceBetween direction="horizontal" size="xs">
                            <Spinner />
                            <Box>Loading archive information...</Box>
                        </SpaceBetween>
                    </Container>
                ) : state.assetDetails ? (
                    <Container header={<Box variant="h3">Archive Information</Box>}>
                        <ColumnLayout columns={1} variant="text-grid">
                            <div>
                                <Box variant="awsui-key-label">Archived By</Box>
                                <div>{state.assetDetails.archivedBy || "N/A"}</div>
                            </div>
                            <div>
                                <Box variant="awsui-key-label">Archived At</Box>
                                <div>{formatDate(state.assetDetails.archivedAt)}</div>
                            </div>
                            <div>
                                <Box variant="awsui-key-label">Archive Reason</Box>
                                <div>{state.assetDetails.archivedReason || "N/A"}</div>
                            </div>
                        </ColumnLayout>
                    </Container>
                ) : null}

                {/* Restore files archived by the asset archive */}
                <FormField
                    label="Restore archived files"
                    description={`Also restore the files that were archived when this ${Synonyms.asset} was archived. Files archived individually beforehand always stay archived.`}
                >
                    <Toggle
                        checked={state.unarchiveFiles}
                        onChange={({ detail }) =>
                            setState((prev) => ({ ...prev, unarchiveFiles: detail.checked }))
                        }
                        disabled={state.loading}
                    >
                        {state.unarchiveFiles
                            ? "Files archived by the asset archive will be restored"
                            : `Restore the ${Synonyms.asset} record only`}
                    </Toggle>
                </FormField>

                {/* Reason for Unarchiving */}
                <FormField
                    label="Reason for unarchiving *"
                    description={`Please provide a reason for unarchiving this ${Synonyms.asset}.`}
                    errorText={reasonError}
                >
                    <Input
                        value={state.reason}
                        onChange={({ detail }) => {
                            handleReasonChange(detail.value);
                            setReasonError(!detail.value.trim() ? "Reason is required" : "");
                        }}
                        placeholder="Enter reason for unarchiving"
                        disabled={state.loading}
                    />
                </FormField>
            </SpaceBetween>
        </Modal>
    );
};

export default AssetUnarchiveModal;
