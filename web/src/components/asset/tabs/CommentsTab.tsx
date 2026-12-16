/*
 * Copyright 2023 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React, { useEffect, useState, useRef } from "react";
import { Box, Button, TextContent, Alert } from "@cloudscape-design/components";
import { generateUUID } from "../../../common/utils/utils";
import {
    fetchAllComments,
    fetchAssetWithStatus,
    createComment,
} from "../../../services/APIService";
import JoditEditor from "jodit-react";
import LoadingIcons from "react-loading-icons";
import PopulateComments from "./comments/PopulateComments";
import "./comments/Comments.css";
import ErrorBoundary from "../../common/ErrorBoundary";
import { useStatusMessage } from "../../common/StatusMessage";
import Synonyms from "../../../synonyms";
import { ARCHIVED_WRITE_REASON, useAssetArchived } from "../../../context/ArchivedAssetContext";

interface CommentsTabProps {
    assetId: string;
    databaseId: string;
    isActive: boolean;
}

export const CommentsTab: React.FC<CommentsTabProps> = ({ assetId, databaseId, isActive }) => {
    const assetArchived = useAssetArchived();
    const [reload, setReload] = useState<boolean>(false);
    const [loading, setLoading] = useState<boolean>(false);
    const [showLoadingIcon, setShowLoadingIcon] = useState<boolean>(false);
    const [displayItemsWhileLoading, setDisplayItemsWhileLoading] = useState<boolean>(false);
    const [allComments, setAllComments] = useState<Array<any>>([]);
    const [userId, setUserId] = useState<string>("");
    const [content, setContent] = useState<string>("");
    const [asset, setAsset] = useState<any>(null);
    const [error, setError] = useState<string | null>(null);
    const { showMessage } = useStatusMessage();
    const editor = useRef(null);
    const listInnerRef = useRef(null);

    // Config for the Jodit editor
    const config = {
        readonly: false,
        minHeight: 100,
        showCharsCounter: false,
        showWordsCounter: false,
        showXPathInStatusbar: false,
        // Jodit's own default width is 'auto', which sizes the editor to its content rather than to
        // its parent — so the box stops short of the container's right edge however wide the tab is.
        // The surrounding div is already width:100%, so only Jodit's setting has to change.
        width: "100%",
        maxWidth: "auto",
        placeholder: "",
        // Disable the 'source' plugin, which lazy-loads ACE + js-beautify from cdnjs (blocked by
        // the VAMS CSP). Keeps all script loading same-origin.
        disablePlugins: ["source"],
        buttons: [
            "bold",
            "italic",
            "strikethrough",
            "underline",
            "|",
            "ul",
            "ol",
            "link",
            "|",
            "eraser",
        ],
        buttonsMD: [
            "bold",
            "italic",
            "strikethrough",
            "underline",
            "|",
            "ul",
            "ol",
            "link",
            "|",
            "eraser",
        ],
        buttonsXS: [
            "bold",
            "italic",
            "strikethrough",
            "underline",
            "|",
            "ul",
            "ol",
            "link",
            "|",
            "eraser",
        ],
    };

    const handleUpdate = (event: string) => {
        const editorContent = event;
        setContent(editorContent);
    };

    // Load comments when the tab becomes active or when reload is triggered
    useEffect(() => {
        if (isActive || reload) {
            setError(null);

            const getUserId = async () => {
                try {
                    const userName = JSON.parse(localStorage.getItem("user")!).username;
                    setUserId(userName);
                } catch {
                    setUserId("");
                }
            };

            const getData = async () => {
                if (!displayItemsWhileLoading) {
                    setAllComments([]);
                }

                if (assetId && databaseId) {
                    setLoading(true);
                    try {
                        const items = await fetchAllComments({
                            databaseId,
                            assetId,
                            showArchived: assetArchived,
                        });
                        if (items !== false && Array.isArray(items)) {
                            setReload(false);
                            setDisplayItemsWhileLoading(false);
                            setAllComments(items);
                        } else if (typeof items === "string" && items.includes("not found")) {
                            setError(
                                `${Synonyms.Comments} data not found. The requested asset may have been deleted or you may not have permission to access it.`
                            );
                            showMessage({
                                type: "error",
                                message: `${Synonyms.Comments} data not found. The requested asset may have been deleted or you may not have permission to access it.`,
                                dismissible: true,
                            });
                        } else {
                            // Any other failure return (e.g. a 403 "Forbidden" string or false)
                            // must surface an error instead of falling through silently.
                            const failureMessage =
                                typeof items === "string" && items.trim() !== ""
                                    ? `Failed to load ${Synonyms.comments}: ${items}`
                                    : `Failed to load ${Synonyms.comments}. You may not have permission to access it.`;
                            setError(failureMessage);
                            showMessage({
                                type: "error",
                                message: failureMessage,
                                dismissible: true,
                            });
                        }
                    } catch (error: any) {
                        console.error("Error fetching comments:", error);
                        setError(
                            `Failed to load ${Synonyms.comments}: ${
                                error.message || "Unknown error"
                            }`
                        );
                        showMessage({
                            type: "error",
                            message: `Failed to load ${Synonyms.comments}: ${
                                error.message || "Unknown error"
                            }`,
                            dismissible: true,
                        });
                    } finally {
                        setLoading(false);
                        setShowLoadingIcon(false);
                    }
                }
            };

            // Fetch the asset data to get version information
            const loadAsset = async () => {
                if (assetId && databaseId) {
                    try {
                        const [ok, response] = await fetchAssetWithStatus({
                            databaseId,
                            assetId,
                            showArchived: assetArchived,
                        });
                        if (ok && response && typeof response === "object") {
                            setAsset(response);
                        } else {
                            // A failed read answers with its message, which is not the asset: the
                            // comment would be filed against a made-up version.
                            setAsset(null);
                            const reason =
                                typeof response === "string" && response
                                    ? response
                                    : "Unknown error";
                            setError(`Failed to load ${Synonyms.asset} data: ${reason}`);
                            showMessage({
                                type: "error",
                                message: `Failed to load ${Synonyms.asset} data: ${reason}`,
                                dismissible: true,
                            });
                        }
                    } catch (error: any) {
                        console.error("Error fetching asset:", error);
                        setError(`Failed to load asset data: ${error.message || "Unknown error"}`);
                        showMessage({
                            type: "error",
                            message: `Failed to load asset data: ${
                                error.message || "Unknown error"
                            }`,
                            dismissible: true,
                        });
                    }
                }
            };

            getUserId();
            loadAsset();
            getData();
        }
    }, [isActive, reload, assetId, databaseId, displayItemsWhileLoading, assetArchived]);

    // Add a comment to the database
    const addComment = async (event: { preventDefault: () => void }) => {
        // prevent page from reloading
        event.preventDefault();
        if (content.replace(/(<([^>]+)>)/gi, "") === "") {
            console.log("empty textbox, not adding comment");
            return;
        }
        setContent("");

        // Get the current version ID from the asset
        // Debug the asset structure
        console.log("Asset structure:", asset);
        console.log("Asset keys:", asset ? Object.keys(asset) : "No asset");

        // Try different ways to access the version ID
        let versionId = null;

        // Log all possible paths where version ID might be stored
        if (asset) {
            console.log("currentVersion:", asset.currentVersion);
            console.log("versions:", asset.versions);
            console.log("assetLocation:", asset.assetLocation);

            if (asset.currentVersion) {
                console.log("currentVersion keys:", Object.keys(asset.currentVersion));
            }
        }

        if (asset?.currentVersion?.S3Version) {
            versionId = asset.currentVersion.S3Version;
            console.log("Found version ID in currentVersion.S3Version:", versionId);
        } else if (asset?.versions && asset.versions.length > 0) {
            // Get the latest version
            const latestVersion = asset.versions[asset.versions.length - 1];
            versionId = latestVersion.S3Version;
            console.log("Found version ID in versions array:", versionId);
        } else if (asset?.assetLocation?.VersionId) {
            versionId = asset.assetLocation.VersionId;
            console.log("Found version ID in assetLocation.VersionId:", versionId);
        } else if (asset?.assetId) {
            // Use the assetId as a fallback
            versionId = asset.assetId;
            console.log("Using assetId as fallback version ID:", versionId);
        } else {
            // Use a hardcoded UUID as a last resort
            versionId = "default-version-" + generateUUID();
            console.log("Using generated UUID as version ID:", versionId);
        }

        // call the API to post the comment
        setDisplayItemsWhileLoading(true);
        setLoading(true);
        setShowLoadingIcon(true);
        try {
            // The API generates the comment id; the version the comment is about goes in the body
            const response = await createComment({
                databaseId,
                assetId,
                body: {
                    commentBody: content,
                    assetVersionId: String(versionId),
                },
            });
            console.log(response);
            // createComment resolves with [false, message] for a rejected request — a body over
            // the API's length limit, a permission denial — so the failure never reaches the catch
            // below and has to be read off the result.
            if (response[0] === false) {
                setShowLoadingIcon(false);
                const reason = response[1] || "Unknown error";
                showMessage({
                    type: "error",
                    message: `Unable to add ${Synonyms.comment}: ${reason}`,
                    dismissible: true,
                });
                return;
            }
            showMessage({
                type: "success",
                message: `${Synonyms.Comment} added successfully`,
                dismissible: true,
                autoDismiss: true,
            });
        } catch (e: any) {
            console.log("create comment error", e);
            setShowLoadingIcon(false);
            const errorMessage =
                e.response?.status === 403
                    ? `Unable to add ${Synonyms.comment}. You don't have permission to perform this action.`
                    : `Unable to add ${Synonyms.comment}: ${e.message || "Unknown error"}`;

            showMessage({
                type: "error",
                message: errorMessage,
                dismissible: true,
            });
        } finally {
            setReload(true);
        }
    };

    const showLoading = (keepItemsDisplayed: boolean | ((prevState: boolean) => boolean)) => {
        setDisplayItemsWhileLoading(keepItemsDisplayed);
        setLoading(true);
    };

    // If there's an error, show it
    if (error && !loading) {
        return (
            <ErrorBoundary componentName="Comments">
                <Box padding={{ top: "xxs" }}>
                    <div className="error-message">
                        {error}
                        <Button onClick={() => setReload(true)}>Retry</Button>
                    </div>
                </Box>
            </ErrorBoundary>
        );
    }

    return (
        <ErrorBoundary componentName="Comments">
            <Box padding={{ top: "xxs" }}>
                <div className="commentSectionDiv">
                    <table className="commentSectionTable commentSectionTableBorder">
                        <tbody>
                            <tr className="commentSectionAssetsContainerTable">
                                <td>
                                    <div className="populateCommentsDiv" ref={listInnerRef}>
                                        <div
                                            hidden={
                                                (!loading || displayItemsWhileLoading) &&
                                                !showLoadingIcon
                                            }
                                            style={{ color: "var(--vams-text-primary)" }}
                                        >
                                            <LoadingIcons.SpinningCircles
                                                className="center"
                                                fill="currentColor"
                                            />
                                        </div>
                                        {asset && (
                                            <PopulateComments
                                                loading={loading}
                                                showLoading={showLoading}
                                                userId={userId}
                                                asset={asset}
                                                allComments={allComments}
                                                setReload={setReload}
                                                showMessage={showMessage}
                                            />
                                        )}
                                    </div>
                                </td>
                            </tr>
                            <tr>
                                <td className="commentSectionTableBorder">
                                    {assetArchived ? (
                                        <Box color="text-body-secondary" padding="s">
                                            {ARCHIVED_WRITE_REASON}
                                        </Box>
                                    ) : (
                                        <div>
                                            <form onSubmit={addComment}>
                                                {/* No `container` class here: VAMS defines no such rule, so
                                                the only match is Tailwind's `.container` utility, which
                                                carries responsive max-widths (640/768/1024/1280/1536px).
                                                Tailwind is scoped to the orchestration module, but its
                                                utility CSS is global, so that class capped this
                                                Cloudscape tab's comment box at 1280px on a wider
                                                viewport — the editor filled its parent correctly, the
                                                parent was simply clamped. */}
                                                <div>
                                                    <div className="commentSectionTextBoxContainer">
                                                        <JoditEditor
                                                            ref={editor}
                                                            value={content}
                                                            config={config}
                                                            onBlur={handleUpdate}
                                                            onChange={(newContent) => {}}
                                                        />
                                                    </div>
                                                    <div className="commentSectionSubmitButton">
                                                        <Button
                                                            data-testid="submitButton"
                                                            variant="primary"
                                                            disabled={!assetId || !asset?.assetId}
                                                        >
                                                            Submit
                                                        </Button>
                                                    </div>
                                                </div>
                                            </form>
                                        </div>
                                    )}
                                </td>
                            </tr>
                        </tbody>
                    </table>
                </div>
            </Box>
        </ErrorBoundary>
    );
};

export default CommentsTab;
