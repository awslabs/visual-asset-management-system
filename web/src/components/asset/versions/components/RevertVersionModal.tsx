/*
 * Copyright 2024 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React, { useState } from "react";
import {
    Box,
    Button,
    Modal,
    SpaceBetween,
    Alert,
    FormField,
    Textarea,
    Toggle,
} from "@cloudscape-design/components";
import { useParams } from "react-router";
import { revertAssetVersion } from "../../../../services/AssetVersionService";
import { AssetVersion } from "../AssetVersionManager";
import Synonyms from "../../../../synonyms";
import { useAllowedRoutes } from "../../../../features/orchestration/permissions/useAllowedRoutes";
import { routeDisabledReason } from "../../../../features/orchestration/permissions/routeDisabledReason";

export const REVERT_VERSION_ROUTE =
    "/database/{databaseId}/assets/{assetId}/revertAssetVersion/{assetVersionId}";
export const ASSET_METADATA_ROUTE = "/database/{databaseId}/assets/{assetId}/metadata";
export const FILE_METADATA_ROUTE = "/database/{databaseId}/assets/{assetId}/metadata/file";

interface RevertVersionModalProps {
    visible: boolean;
    onDismiss: () => void;
    version: AssetVersion;
    onSuccess: () => void;
}

export const RevertVersionModal: React.FC<RevertVersionModalProps> = ({
    visible,
    onDismiss,
    version,
    onSuccess,
}) => {
    const { databaseId, assetId } = useParams<{ databaseId: string; assetId: string }>();

    // State
    const [loading, setLoading] = useState<boolean>(false);
    const [error, setError] = useState<string | null>(null);
    const [comment, setComment] = useState<string>("");
    const [revertMetadata, setRevertMetadata] = useState<boolean>(false);

    // Each action is offered only when the API allows the routes it calls; the API still authorizes
    // the request. Restoring metadata also removes the asset's metadata keys (DELETE on the asset
    // metadata route) and, for a version that holds files, those files' metadata and attributes
    // (DELETE on the file metadata route).
    const {
        loading: permissionsLoading,
        failed: permissionsFailed,
        can,
    } = useAllowedRoutes({ databaseId, assetId });
    const revertDisabledReason = routeDisabledReason(
        permissionsLoading,
        permissionsFailed,
        can("POST", REVERT_VERSION_ROUTE),
        `Your role does not allow reverting this ${Synonyms.asset}.`
    );
    const versionHoldsFiles = version.fileCount !== 0;
    const revertMetadataDisabledReason = routeDisabledReason(
        permissionsLoading,
        permissionsFailed,
        can("DELETE", ASSET_METADATA_ROUTE) &&
            (!versionHoldsFiles || can("DELETE", FILE_METADATA_ROUTE)),
        versionHoldsFiles
            ? `Your role does not allow removing the metadata of this ${Synonyms.asset} and its files.`
            : `Your role does not allow removing the metadata of this ${Synonyms.asset}.`
    );
    const restoreMetadata = revertMetadata && !revertMetadataDisabledReason;

    // Handle revert
    const handleRevert = async () => {
        if (!databaseId || !assetId) {
            setError(`${Synonyms.Database} ID and ${Synonyms.Asset} ID are required`);
            return;
        }

        setLoading(true);
        setError(null);

        try {
            const [success, response] = await revertAssetVersion({
                databaseId,
                assetId,
                assetVersionId: `${version.Version}`,
                comment,
                revertMetadata: restoreMetadata,
            });

            if (success) {
                onSuccess();
            } else {
                setError(typeof response === "string" ? response : "Failed to revert version");
            }
        } catch (err) {
            setError("An error occurred while reverting the version");
            console.error("Error reverting version:", err);
        } finally {
            setLoading(false);
        }
    };

    // Format date
    const formatDate = (dateString: string): string => {
        try {
            const date = new Date(dateString);
            return date.toLocaleString();
        } catch (e) {
            return dateString;
        }
    };

    return (
        <Modal
            visible={visible}
            onDismiss={onDismiss}
            header={`Revert to Version v${version.Version}`}
            footer={
                <Box float="right">
                    <SpaceBetween direction="horizontal" size="xs">
                        <Button onClick={onDismiss} disabled={loading}>
                            Cancel
                        </Button>
                        <Button
                            variant="primary"
                            onClick={handleRevert}
                            loading={loading}
                            disabled={loading || !comment.trim() || !!revertDisabledReason}
                            disabledReason={revertDisabledReason}
                        >
                            Revert
                        </Button>
                    </SpaceBetween>
                </Box>
            }
        >
            <SpaceBetween direction="vertical" size="l">
                {error && (
                    <Alert type="error" dismissible onDismiss={() => setError(null)}>
                        {error}
                    </Alert>
                )}

                <Alert type="warning">
                    <div>
                        <strong>Warning:</strong> Reverting to this version will create a new
                        version that matches the state of version v{version.Version}.
                    </div>
                    <div>
                        Permanently deleted files will not be restored and will be discarded from
                        the new version.
                    </div>
                    {restoreMetadata && (
                        <div style={{ marginTop: "8px" }}>
                            <strong>Note:</strong> Metadata and attributes will also be reverted to
                            match version v{version.Version} for the {Synonyms.asset} and the files
                            this revert restores. Files that version does not hold keep their own
                            metadata and attributes.
                        </div>
                    )}
                </Alert>

                <Box>
                    <SpaceBetween direction="vertical" size="s">
                        <div>
                            <strong>Version:</strong> v{version.Version}
                        </div>
                        <div>
                            <strong>Created:</strong> {formatDate(version.DateModified)}
                        </div>
                        <div>
                            <strong>Created By:</strong> {version.createdBy || "SYSTEM_USER"}
                        </div>
                        {version.Comment && (
                            <div>
                                <strong>Comment:</strong> {version.Comment}
                            </div>
                        )}
                    </SpaceBetween>
                </Box>

                <FormField
                    label="Revert Options"
                    description="Choose what to revert from this version"
                >
                    <Toggle
                        checked={restoreMetadata}
                        disabled={!!revertMetadataDisabledReason}
                        onChange={({ detail }) => setRevertMetadata(detail.checked)}
                    >
                        <Box variant="span">
                            <strong>Revert Metadata and Attributes</strong>
                            <Box variant="p" color="text-body-secondary" margin={{ top: "xxs" }}>
                                {revertMetadataDisabledReason ??
                                    `Also restore the metadata and attributes from this version to the ${Synonyms.asset} and files (default: off)`}
                            </Box>
                        </Box>
                    </Toggle>
                </FormField>

                <FormField
                    label="Revert Comment *"
                    description="Add a comment to describe this revert operation (required)"
                    errorText={!comment.trim() ? "Comment is required" : undefined}
                >
                    <Textarea
                        value={comment}
                        onChange={({ detail }) => setComment(detail.value)}
                        placeholder="Enter a comment for the revert operation"
                        invalid={!comment.trim()}
                    />
                </FormField>
            </SpaceBetween>
        </Modal>
    );
};
