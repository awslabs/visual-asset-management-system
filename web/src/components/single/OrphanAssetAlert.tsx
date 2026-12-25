/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React, { useState } from "react";
import { Alert, Box, Button, SpaceBetween } from "@cloudscape-design/components";
import { deleteAssetPermanentDelete } from "../../services/APIService";
import { useAllowedRoutes } from "../../features/orchestration/permissions/useAllowedRoutes";
import Synonyms from "../../synonyms";

/** The route the delete goes through. The listing of allowed routes decides whether the action shows. */
export const ORPHAN_DELETE_ROUTE = "/database/{databaseId}/assets/{assetId}/deleteAsset";

interface Props {
    databaseId: string;
    assetId: string;
    assetName: string;
    /** Why the file did not reach the queue, without a URL or token. */
    reason: string;
}

/**
 * Shown when an asset was created but its file could not be handed to an upload session. The asset
 * exists with no files, so the page says that, links to it, and offers to upload files to it now or
 * to delete it. The delete shows only when the API's route listing allows it for this asset, and the
 * API still authorizes the call.
 */
export default function OrphanAssetAlert({ databaseId, assetId, assetName, reason }: Props) {
    const { loading, can } = useAllowedRoutes({ databaseId, assetId });
    const [confirming, setConfirming] = useState(false);
    const [deleting, setDeleting] = useState(false);
    const [deleted, setDeleted] = useState(false);
    const [deleteError, setDeleteError] = useState("");
    const base = `#/databases/${encodeURIComponent(databaseId)}/assets/${encodeURIComponent(
        assetId
    )}`;
    const canDelete = !loading && can("DELETE", ORPHAN_DELETE_ROUTE);

    const remove = async () => {
        setDeleting(true);
        setDeleteError("");
        try {
            const response: any = await deleteAssetPermanentDelete({
                databaseId,
                assetId,
                body: { confirmPermanentDelete: true },
            });
            if (Array.isArray(response) && response[0] === false) {
                setDeleteError(String(response[1] || `The ${Synonyms.asset} was not deleted.`));
            } else {
                setDeleted(true);
            }
        } finally {
            setDeleting(false);
            setConfirming(false);
        }
    };

    if (deleted) {
        return (
            <Alert type="info" header={`Empty ${Synonyms.asset} deleted`}>
                {`The ${Synonyms.asset} "${assetName}" was deleted. Nothing was uploaded.`}
            </Alert>
        );
    }

    return (
        <Alert
            type="warning"
            header={`${Synonyms.Asset} created without its file`}
            data-testid="orphan-asset-alert"
        >
            <SpaceBetween size="s">
                <Box>
                    The {Synonyms.asset} <a href={base}>{assetName}</a> ({assetId}) was created, but
                    its file was not uploaded: {reason} It has no files.
                </Box>
                {deleteError && <Box color="text-status-error">{deleteError}</Box>}
                {confirming ? (
                    <SpaceBetween direction="horizontal" size="xs">
                        <Button variant="primary" loading={deleting} onClick={remove}>
                            Confirm delete
                        </Button>
                        <Button disabled={deleting} onClick={() => setConfirming(false)}>
                            Keep {Synonyms.asset}
                        </Button>
                    </SpaceBetween>
                ) : (
                    <SpaceBetween direction="horizontal" size="xs">
                        <Button variant="primary" href={`${base}/uploads`}>
                            Upload files now
                        </Button>
                        {canDelete && (
                            <Button onClick={() => setConfirming(true)}>
                                {`Delete empty ${Synonyms.asset}`}
                            </Button>
                        )}
                    </SpaceBetween>
                )}
            </SpaceBetween>
        </Alert>
    );
}
