import React, { useState, useEffect, useRef, useCallback } from "react";
import {
    Modal,
    Box,
    SpaceBetween,
    Button,
    Table,
    Spinner,
    Alert,
    StatusIndicator,
    Pagination,
    TextContent,
    Popover,
    SegmentedControl,
} from "@cloudscape-design/components";
import { TableProps } from "@cloudscape-design/components/table";
import CopyToClipboard from "@cloudscape-design/components/copy-to-clipboard";
import { appCache } from "../../../services/appCache";
import { generatePresignedUrls } from "../../../services/FileOperationsService";
import { getDualValidAccessToken } from "../../../utils/authTokenUtils";
import { FileTree } from "../types/FileManagerTypes";

type UrlMode = "presigned" | "stream";

interface ShareUrlsModalProps {
    visible: boolean;
    onDismiss: () => void;
    selectedFiles: FileTree[];
    databaseId: string;
    assetId: string;
    assetVersionId?: string;
}

interface UrlItem {
    fileName: string;
    filePath: string;
    url: string;
    copied: boolean;
    error?: string;
}

export const ShareUrlsModal: React.FC<ShareUrlsModalProps> = ({
    visible,
    onDismiss,
    selectedFiles,
    databaseId,
    assetId,
    assetVersionId,
}) => {
    const [isLoading, setIsLoading] = useState(false);
    const [error, setError] = useState<string | null>(null);
    const [urls, setUrls] = useState<UrlItem[]>([]);
    const [currentPage, setCurrentPage] = useState(1);
    const [itemsPerPage] = useState(10);
    const [allCopied, setAllCopied] = useState(false);
    const [urlMode, setUrlMode] = useState<UrlMode>("presigned");
    // Base URL toggle is disabled until backend supports website base URL routing for API stream
    const [useBaseUrl] = useState(false);
    const [tokenCopied, setTokenCopied] = useState(false);
    const DEFAULT_EXPIRATION_MESSAGE =
        "These URLs provide temporary access to the selected files. They will expire based on system expiration configuration.";
    const STREAM_URL_MESSAGE =
        "These URLs require an Authorization header with a Bearer token (e.g. 'Bearer <token>'). They do not expire and can be used in downstream applications as long as the caller has separately authenticated to VAMS.";
    const [expirationMessage, setExpirationMessage] = useState<string>(DEFAULT_EXPIRATION_MESSAGE);

    // Stabilize selectedFiles reference to prevent useEffect re-triggers
    const selectedFilesRef = useRef(selectedFiles);
    const prevVisibleRef = useRef(false);
    useEffect(() => {
        selectedFilesRef.current = selectedFiles;
    }, [selectedFiles]);

    // Collect files from selected items (shared between both modes)
    const collectSelectedFiles = (): {
        key: string;
        name: string;
        versionId?: string;
        relativePath: string;
    }[] => {
        const filesToShare: {
            key: string;
            name: string;
            versionId?: string;
            relativePath: string;
        }[] = [];

        const collectFilesFromFolder = (folder: FileTree) => {
            for (const subItem of folder.subTree) {
                const subItemIsFolder =
                    subItem.isFolder === true ||
                    (subItem.isFolder === undefined &&
                        (subItem.subTree.length > 0 || subItem.keyPrefix.endsWith("/")));

                if (subItemIsFolder) {
                    collectFilesFromFolder(subItem);
                } else {
                    if (subItem.keyPrefix && subItem.name && subItem.keyPrefix.trim() !== "") {
                        let displayPath = subItem.relativePath || "/";
                        if (displayPath === "/" || displayPath === "") {
                            displayPath = "/";
                        } else if (displayPath.startsWith("/")) {
                            displayPath = displayPath.substring(1);
                        }
                        if (displayPath === subItem.name) {
                            displayPath = "/";
                        } else if (displayPath.endsWith("/" + subItem.name)) {
                            displayPath = displayPath.substring(
                                0,
                                displayPath.length - subItem.name.length - 1
                            );
                            if (displayPath === "") {
                                displayPath = "/";
                            }
                        }
                        filesToShare.push({
                            key: subItem.relativePath,
                            name: subItem.name,
                            versionId: subItem.versionId,
                            relativePath: displayPath,
                        });
                    }
                }
            }
        };

        for (const item of selectedFilesRef.current) {
            const itemIsFolder =
                item.isFolder === true ||
                (item.isFolder === undefined &&
                    (item.subTree.length > 0 || item.keyPrefix.endsWith("/")));
            const isRootAsset =
                item.level === 0 ||
                item.relativePath === "/" ||
                item.relativePath === "" ||
                item.keyPrefix === "/" ||
                item.keyPrefix === "";

            if (itemIsFolder || isRootAsset) {
                collectFilesFromFolder(item);
            } else {
                if (item.keyPrefix && item.name && item.keyPrefix.trim() !== "") {
                    let displayPath = item.relativePath || "/";
                    if (displayPath === "/" || displayPath === "") {
                        displayPath = "/";
                    } else if (displayPath.startsWith("/")) {
                        displayPath = displayPath.substring(1);
                    }
                    if (displayPath === item.name) {
                        displayPath = "/";
                    } else if (displayPath.endsWith("/" + item.name)) {
                        displayPath = displayPath.substring(
                            0,
                            displayPath.length - item.name.length - 1
                        );
                        if (displayPath === "") {
                            displayPath = "/";
                        }
                    }
                    filesToShare.push({
                        key: item.relativePath,
                        name: item.name,
                        versionId: item.versionId,
                        relativePath: displayPath,
                    });
                }
            }
        }

        return filesToShare;
    };

    // Check if webDeployedUrl is available in config
    const config = appCache.getItem("config");
    const webDeployedUrl = config?.webDeployedUrl;
    const hasWebDeployedUrl = !!webDeployedUrl && webDeployedUrl.trim() !== "";

    // Generate stream URLs locally (no API call needed)
    const generateStreamUrls = useCallback(
        (baseUrlMode: boolean) => {
            setIsLoading(false);
            setError(null);

            let apiBase: string;
            if (baseUrlMode && hasWebDeployedUrl) {
                // Use deployed website base URL with /api/ prefix
                let baseUrl = webDeployedUrl!.trim();
                if (baseUrl.endsWith("/")) {
                    baseUrl = baseUrl.slice(0, -1);
                }
                apiBase = `${baseUrl}/api/`;
            } else {
                // Use direct API Gateway URL
                const cfg = appCache.getItem("config");
                if (!cfg?.api) {
                    setError("API configuration not available");
                    return;
                }
                apiBase = cfg.api;
            }

            const filesToShare = collectSelectedFiles();
            if (filesToShare.length === 0) {
                setError("No valid files found to share");
                return;
            }

            const urlItems: UrlItem[] = filesToShare.map((file) => {
                // Encode each path segment individually to preserve slashes
                const pathSegments = file.key.split("/");
                const encodedFileKey = pathSegments
                    .map((segment) => encodeURIComponent(segment))
                    .join("/");

                let streamUrl = `${apiBase}database/${databaseId}/assets/${encodeURIComponent(
                    assetId
                )}/download/stream/${encodedFileKey}`;
                if (assetVersionId) {
                    streamUrl += `?assetVersionId=${encodeURIComponent(assetVersionId)}`;
                }

                return {
                    fileName: file.name,
                    filePath: file.relativePath,
                    url: streamUrl,
                    copied: false,
                };
            });

            setUrls(urlItems);
            setExpirationMessage(STREAM_URL_MESSAGE);
        },
        [databaseId, assetId, assetVersionId]
    );

    // Generate URLs when modal becomes visible or mode/settings change
    useEffect(() => {
        if (!visible) {
            prevVisibleRef.current = false;
            return;
        }
        if (selectedFilesRef.current.length > 0) {
            prevVisibleRef.current = true;
            if (urlMode === "presigned") {
                generatePresignedUrlsForFiles();
            } else {
                generateStreamUrls(useBaseUrl);
            }
        }
    }, [visible, urlMode, useBaseUrl]);

    const generatePresignedUrlsForFiles = async () => {
        setIsLoading(true);
        setError(null);
        setUrls([]);

        try {
            const filesToShare = collectSelectedFiles();

            if (filesToShare.length === 0) {
                setError("No valid files found to share");
                setIsLoading(false);
                return;
            }

            // Generate presigned URLs for all files
            const [success, response] = await generatePresignedUrls({
                databaseId,
                assetId,
                assetVersionId,
                files: filesToShare,
            });

            if (!success) {
                setError(typeof response === "string" ? response : "Failed to generate URLs");
                setIsLoading(false);
                return;
            }

            // Format the response into our URL items
            const urlItems: UrlItem[] = [];

            if (Array.isArray(response)) {
                response.forEach((item, index) => {
                    // Find the corresponding file from filesToShare to get the relative path
                    const correspondingFile = filesToShare[index];
                    const filePath = correspondingFile ? correspondingFile.relativePath : "/";

                    urlItems.push({
                        fileName: item.fileName || "Unknown file",
                        filePath: filePath,
                        url: item.url,
                        copied: false,
                        error: item.error,
                    });
                });
            }

            setUrls(urlItems);

            // Reset to default message first
            setExpirationMessage(DEFAULT_EXPIRATION_MESSAGE);

            // Try to parse expiration time from the first URL
            if (urlItems.length > 0 && !urlItems[0].error) {
                try {
                    const url = urlItems[0].url;
                    const expiresMatch = url.match(/X-Amz-Expires=(\d+)/);

                    if (expiresMatch && expiresMatch[1]) {
                        const expiresSeconds = parseInt(expiresMatch[1], 10);
                        let expirationText = "";

                        if (expiresSeconds < 3600) {
                            // Less than an hour
                            const minutes = Math.floor(expiresSeconds / 60);
                            expirationText = `${minutes} minute${minutes !== 1 ? "s" : ""}`;
                        } else if (expiresSeconds < 86400) {
                            // Less than a day
                            const hours = Math.floor(expiresSeconds / 3600);
                            expirationText = `${hours} hour${hours !== 1 ? "s" : ""}`;
                        } else {
                            // Days
                            const days = Math.floor(expiresSeconds / 86400);
                            expirationText = `${days} day${days !== 1 ? "s" : ""}`;
                        }

                        setExpirationMessage(
                            `These URLs provide temporary access to the selected files. They will expire in ${expirationText}.`
                        );
                    }
                } catch (parseErr) {
                    console.error("Error parsing URL expiration:", parseErr);
                    // Explicitly reset to default message
                    setExpirationMessage(DEFAULT_EXPIRATION_MESSAGE);
                }
            }
        } catch (err) {
            console.error("Error generating presigned URLs:", err);
            setError("An unexpected error occurred while generating URLs");
        } finally {
            setIsLoading(false);
        }
    };

    const handleCopy = (index: number) => {
        setUrls((prev) => prev.map((item, i) => (i === index ? { ...item, copied: true } : item)));

        // Reset copied status after 2 seconds
        setTimeout(() => {
            setUrls((prev) =>
                prev.map((item, i) => (i === index ? { ...item, copied: false } : item))
            );
        }, 2000);
    };

    const handleCopyAll = () => {
        // Create a comma-delimited list of just the URLs
        const allUrls = urls
            .filter((item) => !item.error)
            .map((item) => item.url)
            .join(",");

        // Copy to clipboard
        navigator.clipboard.writeText(allUrls).then(
            () => {
                // Mark all as copied
                setUrls((prev) => prev.map((item) => ({ ...item, copied: true })));
                setAllCopied(true);

                // Reset copied status after 2 seconds
                setTimeout(() => {
                    setUrls((prev) => prev.map((item) => ({ ...item, copied: false })));
                    setAllCopied(false);
                }, 2000);
            },
            (err) => {
                console.error("Could not copy text: ", err);
                setError("Failed to copy URLs to clipboard");
            }
        );
    };

    const handleCopyAuthToken = async () => {
        try {
            const token = await getDualValidAccessToken();
            await navigator.clipboard.writeText(token);
            setTokenCopied(true);
            setTimeout(() => setTokenCopied(false), 2000);
        } catch (err) {
            console.log("Failed to copy auth token:", err);
            setError("Failed to retrieve auth token. You may need to re-authenticate.");
        }
    };

    const columnDefinitions: TableProps.ColumnDefinition<UrlItem>[] = [
        {
            id: "fileName",
            header: "File Name",
            cell: (item: UrlItem) => item.fileName,
            width: 200,
        },
        {
            id: "filePath",
            header: "Folder Path",
            cell: (item: UrlItem) => (
                <div
                    style={{
                        fontFamily: "monospace",
                        fontSize: "0.9em",
                        color: "var(--vams-text-secondary)",
                    }}
                    title={item.filePath}
                >
                    {item.filePath}
                </div>
            ),
            width: 150,
        },
        {
            id: "url",
            header: "Shareable URL",
            cell: (item: UrlItem) =>
                item.error ? (
                    <StatusIndicator type="error">{item.error}</StatusIndicator>
                ) : (
                    <Popover
                        dismissButton={false}
                        position="top"
                        size="large"
                        triggerType="custom"
                        content={
                            <div style={{ maxWidth: "600px", padding: "8px" }}>
                                <TextContent>
                                    <p style={{ wordBreak: "break-all" }}>{item.url}</p>
                                </TextContent>
                                <Button
                                    iconName="copy"
                                    onClick={() => {
                                        navigator.clipboard.writeText(item.url);
                                        const index = urls.findIndex(
                                            (u) =>
                                                u.fileName === item.fileName && u.url === item.url
                                        );
                                        handleCopy(index);
                                    }}
                                >
                                    {item.copied ? "Copied!" : "Copy URL"}
                                </Button>
                            </div>
                        }
                    >
                        <div
                            style={{
                                whiteSpace: "nowrap",
                                overflow: "hidden",
                                textOverflow: "ellipsis",
                                maxWidth: "1000px",
                                cursor: "pointer",
                            }}
                            title="Click to see full URL"
                        >
                            {item.url}
                        </div>
                    </Popover>
                ),
        },
        {
            id: "actions",
            header: "Actions",
            cell: (item: UrlItem) => {
                const index = urls.findIndex(
                    (u) => u.fileName === item.fileName && u.url === item.url
                );
                return item.error ? (
                    <Button
                        iconName="refresh"
                        onClick={() =>
                            urlMode === "presigned"
                                ? generatePresignedUrlsForFiles()
                                : generateStreamUrls(useBaseUrl)
                        }
                    >
                        Retry
                    </Button>
                ) : (
                    <Button
                        iconName="copy"
                        onClick={() => {
                            navigator.clipboard.writeText(item.url);
                            handleCopy(index);
                        }}
                        wrapText={false}
                    >
                        {item.copied ? "Copied!" : "Copy URL"}
                    </Button>
                );
            },
            width: 100,
        },
    ];

    // Get current items for pagination
    const indexOfLastItem = currentPage * itemsPerPage;
    const indexOfFirstItem = indexOfLastItem - itemsPerPage;
    const currentItems = urls.slice(indexOfFirstItem, indexOfLastItem);

    return (
        <Modal
            visible={visible}
            onDismiss={onDismiss}
            header="Share File URLs"
            size="max"
            footer={
                <Box float="right">
                    <SpaceBetween direction="horizontal" size="xs">
                        <Button variant="link" onClick={onDismiss}>
                            Close
                        </Button>
                        {urls.length > 0 && (
                            <Button
                                onClick={handleCopyAll}
                                disabled={urls.every((item) => !!item.error)}
                            >
                                {allCopied ? "Copied!" : "Copy All URLs"}
                            </Button>
                        )}
                    </SpaceBetween>
                </Box>
            }
        >
            <SpaceBetween direction="vertical" size="m">
                <SegmentedControl
                    selectedId={urlMode}
                    onChange={({ detail }) => setUrlMode(detail.selectedId as UrlMode)}
                    options={[
                        {
                            id: "presigned",
                            text: "URLs (Embedded Auth)",
                        },
                        {
                            id: "stream",
                            text: "URLs (API Stream)",
                        },
                    ]}
                />
                <Alert
                    type={urlMode === "presigned" ? "info" : "warning"}
                    action={
                        urlMode === "stream" ? (
                            <Button
                                iconName={tokenCopied ? "status-positive" : "copy"}
                                onClick={handleCopyAuthToken}
                            >
                                {tokenCopied ? "Token Copied!" : "Copy My Auth Token"}
                            </Button>
                        ) : undefined
                    }
                >
                    {expirationMessage}
                </Alert>

                {error && (
                    <Alert type="error" dismissible onDismiss={() => setError(null)}>
                        {error}
                    </Alert>
                )}

                {isLoading ? (
                    <Box textAlign="center" padding="l">
                        <SpaceBetween direction="vertical" size="m">
                            <Spinner size="large" />
                            <div>Generating shareable URLs...</div>
                        </SpaceBetween>
                    </Box>
                ) : (
                    <>
                        <Table
                            columnDefinitions={columnDefinitions}
                            items={currentItems}
                            loadingText="Generating URLs..."
                            empty={
                                <Box textAlign="center" padding="l">
                                    <b>No URLs generated</b>
                                    <Box variant="p" color="inherit">
                                        {error || "No files were selected for sharing."}
                                    </Box>
                                </Box>
                            }
                        />
                        {urls.length > itemsPerPage && (
                            <Box textAlign="center" margin={{ top: "m" }}>
                                <Pagination
                                    currentPageIndex={currentPage}
                                    pagesCount={Math.ceil(urls.length / itemsPerPage)}
                                    onChange={({ detail }) =>
                                        setCurrentPage(detail.currentPageIndex)
                                    }
                                />
                            </Box>
                        )}
                    </>
                )}
            </SpaceBetween>
        </Modal>
    );
};

export default ShareUrlsModal;
