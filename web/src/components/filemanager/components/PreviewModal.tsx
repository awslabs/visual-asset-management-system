import React, { useEffect, useState } from "react";
import { Box, Button, Modal, Spinner } from "@cloudscape-design/components";
import { downloadAsset } from "../../../services/APIService";
import { downloadRefusalReason } from "../../../visualizerPlugin/core/streamFailure";
import Synonyms from "../../../synonyms";

interface PreviewModalProps {
    visible: boolean;
    onDismiss: () => void;
    assetId: string;
    databaseId: string;
    previewKey?: string;
    isFilePreview?: boolean;
    preloadedUrl?: string;
}

/**
 * Modal component for displaying a full-size preview of an asset or file
 */
const PreviewModal: React.FC<PreviewModalProps> = ({
    visible,
    onDismiss,
    assetId,
    databaseId,
    previewKey,
    isFilePreview = false,
    preloadedUrl,
}) => {
    const [previewUrl, setPreviewUrl] = useState<string | null>(null);
    const [loading, setLoading] = useState<boolean>(true);
    const [error, setError] = useState<boolean>(false);
    // The API's own reason when it refused the file (D166), shown in place of the fixed text.
    const [refusal, setRefusal] = useState<string | null>(null);

    useEffect(() => {
        // Reset states when props change
        if (visible) {
            // If we have a preloaded URL, use it directly
            if (preloadedUrl) {
                setPreviewUrl(preloadedUrl);
                setLoading(false);
                setError(false);
                setRefusal(null);
                return;
            }

            // Otherwise, load the preview from scratch
            setPreviewUrl(null);
            setLoading(true);
            setError(false);
            setRefusal(null);

            if (!previewKey) {
                console.log("No preview key provided to PreviewModal");
                setLoading(false);
                setError(true);
                return;
            }

            console.log("Loading full preview with key:", previewKey);

            const loadPreviewImage = async () => {
                try {
                    // A file preview names the file by its path in the asset; an asset preview is
                    // the one the asset stores, so it names none
                    const response = await downloadAsset({
                        downloadContext: "preview",
                        databaseId,
                        assetId,
                        ...(isFilePreview ? { key: previewKey } : {}),
                        versionId: "",
                        downloadType: isFilePreview ? "assetFile" : "assetPreview",
                    });

                    console.log("Download asset response for full preview:", response);

                    if (response !== false && Array.isArray(response)) {
                        if (response[0] === false) {
                            console.error("Error downloading full preview:", response[1]);
                            setError(true);
                            setRefusal(downloadRefusalReason(response));
                        } else {
                            console.log("Full preview URL set:", response[1]);
                            setPreviewUrl(response[1]);
                        }
                    } else {
                        console.error("Invalid response format from downloadAsset:", response);
                        setError(true);
                    }
                } catch (err) {
                    console.error("Error loading full preview:", err);
                    setError(true);
                } finally {
                    setLoading(false);
                }
            };

            loadPreviewImage();
        }
    }, [visible, assetId, databaseId, previewKey, preloadedUrl]);

    return (
        <Modal
            visible={visible}
            onDismiss={onDismiss}
            size="large"
            header={isFilePreview ? "File Preview" : `${Synonyms.Asset} Preview`}
            footer={
                <Box float="right">
                    <Button onClick={onDismiss}>Close</Button>
                </Box>
            }
        >
            <Box padding="l" textAlign="center">
                {loading && (
                    <div style={{ padding: "40px" }}>
                        <Spinner size="large" />
                        <div style={{ marginTop: "20px" }}>Loading preview...</div>
                    </div>
                )}

                {!loading && error && (
                    <div style={{ padding: "40px" }}>
                        <div>{refusal ?? "Preview not available"}</div>
                    </div>
                )}

                {!loading && !error && previewUrl && (
                    <img
                        src={previewUrl}
                        alt={`${Synonyms.Asset} preview`}
                        style={{ maxWidth: "100%", maxHeight: "80vh" }}
                        onError={(e) => {
                            console.error("Error loading preview image");
                            setError(true);
                        }}
                    />
                )}
            </Box>
        </Modal>
    );
};

export default PreviewModal;
