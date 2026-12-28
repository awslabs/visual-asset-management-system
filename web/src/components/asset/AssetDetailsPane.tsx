/*
 * Copyright 2022 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React, { useState, useEffect } from "react";
import {
    Box,
    Button,
    Container,
    Grid,
    Header,
    SpaceBetween,
    Select,
    FormField,
    Popover,
    Icon,
    Spinner,
} from "@cloudscape-design/components";
import Alert from "@cloudscape-design/components/alert";
import Badge from "@cloudscape-design/components/badge";
import { useNavigate } from "react-router";
import {
    createSubscription,
    checkSubscription,
    unsubscribeFromAsset,
    downloadAsset,
} from "../../services/APIService";
import {
    fetchComplianceState,
    onComplianceStateAnnounced,
    ComplianceState,
    liveDatabaseId,
} from "../../services/ComplianceService";
import {
    complianceStateBadgeColor,
    complianceStateIndicator,
} from "../compliance/complianceStateBadge";
import PreviewModal from "../filemanager/components/PreviewModal";
import { usageMetricsEnabled } from "../usageMetrics/usageMetricsView";
import { useAssetUsage } from "../usageMetrics/useAssetUsage";
import FavoriteStarButton from "../usageMetrics/FavoriteStarButton";
import AssetUsagePanel from "../usageMetrics/AssetUsagePanel";
import { usageHiddenForArchived } from "../../common/constants/usageMetricsLabels";
import { downloadRefusalReason } from "../../visualizerPlugin/core/streamFailure";
import BellIcon from "../../resources/img/bellIcon.svg";
import { useStatusMessage } from "../common/StatusMessage";
import ErrorBoundary from "../common/ErrorBoundary";
import Synonyms from "../../synonyms";
import { readCachedTagTypes } from "../../common/utils/tagOptions";
import { useAllowedRoutes } from "../../features/orchestration/permissions/useAllowedRoutes";
import { routeDisabledReason } from "../../features/orchestration/permissions/routeDisabledReason";
import type { GridProps } from "@cloudscape-design/components/grid";

// The API route the badge reads; the badge is fetched only when the caller may call it.
const COMPLIANCE_STATE_API_ROUTE = "/compliance/state/{databaseId}/{assetId}";
// The route Edit saves with.
const ASSET_UPDATE_API_ROUTE = "/database/{databaseId}/assets/{assetId}";

// The routes the subscribe toggle calls, and why it is unavailable when it is.
const SUBSCRIPTIONS_API_ROUTE = "/subscriptions";
const UNSUBSCRIBE_API_ROUTE = "/unsubscribe";
export const SUBSCRIBE_DENIED_REASON = "Your role cannot subscribe to notifications.";
export const UNSUBSCRIBE_DENIED_REASON = "Your role cannot unsubscribe from notifications.";
export const SUBSCRIPTION_NO_USER_REASON =
    "Your user ID could not be read, so subscriptions are unavailable. Reload the page to try again.";

// Header columns (id + description | type + tags | version). Cloudscape's Grid breakpoints follow
// the grid's container width: one column per row below xxs, two then a full-width third up to xs,
// and the 4 / 3 / 5 split from xs up.
export const ASSET_HEADER_GRID: GridProps.ElementDefinition[] = [
    { colspan: { default: 12, xxs: 6, xs: 4 } },
    { colspan: { default: 12, xxs: 6, xs: 3 } },
    { colspan: { default: 12, xs: 5 } },
];

interface AssetDetailsPaneProps {
    asset: any;
    databaseId: string;
    /** The asset id the route names; `asset` can still be the previous asset while it loads. */
    assetId: string;
    onOpenUpdateAsset: () => void;
    onOpenDeleteModal: () => void;
    /** Why Delete is unavailable to the signed-in role; Delete is enabled when undefined. */
    deleteDisabledReason?: string;
    /** The asset is archived: shown read-only, offering Unarchive and Delete permanently. */
    isArchived?: boolean;
    onOpenUnarchiveModal?: () => void;
    /** Why Unarchive is unavailable to the signed-in role; enabled when undefined. */
    unarchiveDisabledReason?: string;
    // Version selector props (passed through from ViewAsset)
    versions?: any[];
    versionsLoading?: boolean;
    selectedVersionId?: string | null;
    onVersionChange?: (versionId: string | null) => void;
}

/** When and by whom the asset was archived; a missing or unreadable date is said to be unrecorded. */
export function archivedSummary(asset: any): string {
    const archivedAt = asset?.archivedAt ? new Date(asset.archivedAt) : null;
    const by = asset?.archivedBy ? ` by ${asset.archivedBy}` : "";
    if (archivedAt && !isNaN(archivedAt.getTime())) {
        return `Archived ${archivedAt.toLocaleString()}${by}.`;
    }
    return `Archived${by} (date not recorded).`;
}

/** The asset's current version as "v<id>", or "none" when the record carries no version. */
export function currentVersionLabel(asset: any): string {
    const version = asset?.currentVersion?.Version;
    return version !== undefined && version !== null && version !== "" ? `v${version}` : "none";
}

export const AssetDetailsPane: React.FC<AssetDetailsPaneProps> = ({
    asset,
    databaseId,
    assetId,
    onOpenUpdateAsset,
    onOpenDeleteModal,
    deleteDisabledReason,
    isArchived = false,
    onOpenUnarchiveModal,
    unarchiveDisabledReason,
    versions = [],
    versionsLoading = false,
    selectedVersionId,
    onVersionChange,
}) => {
    const navigate = useNavigate();
    const { showMessage } = useStatusMessage();
    const [subscribed, setSubscribed] = useState<boolean>(false);
    const [isSubscribing, setIsSubscribing] = useState<boolean>(false);
    // Usage counts and the favorite star: only when the deployment lists the USAGEMETRICS switch, and
    // not for an archived asset (the API has no live counters for it). With it off nothing is
    // requested and nothing renders.
    const usageSwitchOn = usageMetricsEnabled();
    const usageOn = usageSwitchOn && !isArchived;
    const usage = useAssetUsage(databaseId, assetId, usageOn);

    // The route listing also carries the signed-in user ID the API read it for. Each subscription
    // route acts for that user only, so the toggle names it and nothing the browser stored.
    const {
        loading: routesLoading,
        failed: routesFailed,
        can: canCallRoute,
        userId,
    } = useAllowedRoutes({ databaseId, assetId });
    // Edit saves with PUT on the asset route. The listing is scoped to this asset, so a grant for one
    // database or asset is reported; a rule on the asset's name, type or tags keeps the unscoped answer.
    const updateDisabledReason = routeDisabledReason(
        routesLoading,
        routesFailed,
        canCallRoute("PUT", ASSET_UPDATE_API_ROUTE),
        `Your role does not allow editing this ${Synonyms.asset}.`
    );
    // Compliance badge state
    const canReadCompliance = canCallRoute("GET", COMPLIANCE_STATE_API_ROUTE);
    // The badge is read for the asset the route names (`databaseId`, `assetId`), not for the loaded
    // `asset`, which still holds the previous asset until the new one is fetched. It is kept with
    // the ids it was read for and shown only while they are the route's, so after an in-app
    // navigation the previous asset's state is neither requested nor shown, and a late response
    // for it is dropped.
    const [complianceBadge, setComplianceBadge] = useState<{
        databaseId: string;
        assetId: string;
        state: ComplianceState;
    } | null>(null);

    useEffect(() => {
        setComplianceBadge(null);
        if (!canReadCompliance || !assetId || !databaseId) return;
        let current = true;
        fetchComplianceState(databaseId, assetId).then(([success, result]) => {
            if (current && success && typeof result !== "string") {
                setComplianceBadge({ databaseId, assetId, state: result });
            }
        });
        // The Compliance tab re-reads the state after each of its actions (Evaluate Now, release,
        // an exception) and shares it; the badge follows it for this asset only.
        const stopFollowing = onComplianceStateAnnounced((announcedDb, announcedAsset, state) => {
            if (current && announcedDb === databaseId && announcedAsset === assetId) {
                setComplianceBadge({ databaseId, assetId, state });
            }
        });
        return () => {
            current = false;
            stopFollowing();
        };
    }, [canReadCompliance, assetId, databaseId]);
    // The header pairs the badge with the loaded record's name, so the badge also waits until that
    // record is the route's asset; otherwise the previous asset's name would carry the new state.
    const recordIsRouteAsset =
        asset?.assetId === assetId &&
        (!asset?.databaseId || liveDatabaseId(asset.databaseId) === databaseId);
    const shownBadge =
        recordIsRouteAsset &&
        complianceBadge &&
        complianceBadge.databaseId === databaseId &&
        complianceBadge.assetId === assetId
            ? complianceBadge.state
            : null;

    // Asset preview thumbnail state
    const previewKey = asset?.previewLocation?.Key || asset?.previewLocation?.key || "";
    // The preview is served by the asset download API, which refuses a non-distributable asset, so
    // treat that asset as having no preview: the thumbnail, its enlarging modal, and the download
    // call that would fail are all skipped. A fetched record without the flag is not distributable,
    // as the API treats it; the empty placeholder passed before the fetch (no assetId) is not.
    const isNotDistributable = !!asset?.assetId && asset.isDistributable !== true;
    // An archived asset's preview is archived with it, so it has none to show either.
    const hasPreview = !!previewKey && !isNotDistributable && !isArchived;
    const [thumbnailUrl, setThumbnailUrl] = useState<string | null>(null);
    const [thumbnailLoading, setThumbnailLoading] = useState<boolean>(false);
    const [thumbnailError, setThumbnailError] = useState<boolean>(false);
    // The API's own reason when it refused the preview (D166), shown in its place.
    const [thumbnailRefusal, setThumbnailRefusal] = useState<string | null>(null);
    const [showPreviewModal, setShowPreviewModal] = useState<boolean>(false);

    // Load preview thumbnail when asset changes
    useEffect(() => {
        if (!hasPreview || !asset?.assetId || !databaseId) {
            setThumbnailUrl(null);
            setThumbnailLoading(false);
            return;
        }

        let cancelled = false;
        setThumbnailLoading(true);
        setThumbnailError(false);
        setThumbnailRefusal(null);
        setThumbnailUrl(null);

        (async () => {
            try {
                const response = await downloadAsset({
                    downloadContext: "preview",
                    databaseId,
                    assetId: asset.assetId,
                    versionId: "",
                    downloadType: "assetPreview",
                });
                if (cancelled) return;
                if (response !== false && Array.isArray(response) && response[0] !== false) {
                    setThumbnailUrl(response[1]);
                } else {
                    setThumbnailError(true);
                    setThumbnailRefusal(downloadRefusalReason(response));
                }
            } catch {
                if (!cancelled) setThumbnailError(true);
            } finally {
                if (!cancelled) setThumbnailLoading(false);
            }
        })();

        return () => {
            cancelled = true;
        };
    }, [asset?.assetId, databaseId, previewKey, hasPreview]);

    // Check the signed-in user's subscription once the route listing has named the user, on mount
    // and when the asset changes
    useEffect(() => {
        // An archived asset offers no subscription, so its status is not asked for
        if (asset?.assetId && userId && !isArchived) {
            checkSubscriptionStatus(userId);
        }
    }, [asset?.assetId, databaseId, isArchived, userId]);

    // The toggle calls DELETE /unsubscribe when subscribed and POST /subscriptions otherwise; it is
    // offered only when the API listed that route for the role and named the signed-in user.
    const subscriptionDisabledReason =
        !routesLoading && !routesFailed && !userId
            ? SUBSCRIPTION_NO_USER_REASON
            : routeDisabledReason(
                  routesLoading,
                  routesFailed,
                  subscribed
                      ? canCallRoute("DELETE", UNSUBSCRIBE_API_ROUTE)
                      : canCallRoute("POST", SUBSCRIPTIONS_API_ROUTE),
                  subscribed ? UNSUBSCRIBE_DENIED_REASON : SUBSCRIBE_DENIED_REASON
              );

    // Check if user is subscribed to this asset
    const checkSubscriptionStatus = async (username: string): Promise<void> => {
        if (!asset?.assetId) return;

        try {
            const result = (await checkSubscription({
                userId: username,
                assetId: asset.assetId,
                databaseId,
            })) as [boolean, any];

            if (result[0] && result[1] === "success") {
                setSubscribed(true);
            } else {
                setSubscribed(false);
            }
        } catch (error) {
            console.error("Error checking subscription status:", error);
            setSubscribed(false);
        }
    };

    // Subscription handling
    const handleSubscriptionToggle = async () => {
        if (!asset?.assetId || !userId) return;

        setIsSubscribing(true);

        const subscriptionBody = {
            eventName: "Asset Version Change",
            entityName: "Asset",
            subscribers: [userId],
            entityId: asset.assetId,
            databaseId,
        };

        try {
            if (subscribed) {
                // Unsubscribe
                const result = await unsubscribeFromAsset(subscriptionBody);

                if (result && result[0]) {
                    setSubscribed(false);
                    showMessage({
                        type: "success",
                        message: (
                            <span>
                                You've successfully unsubscribed from{" "}
                                <i>{subscriptionBody.eventName}</i> updates for{" "}
                                <i>{asset.assetName}</i>. To resume receiving updates, please
                                subscribe again.
                            </span>
                        ),
                        autoDismiss: true,
                        dismissible: true,
                    });
                } else {
                    // A refused or failed unsubscribe keeps the subscription, and says so
                    showMessage({
                        type: "error",
                        message: `Failed to unsubscribe: ${
                            (result && typeof result[1] === "string" && result[1]) ||
                            "Unknown error"
                        }`,
                        dismissible: true,
                    });
                }
            } else {
                // Subscribe
                const response = await createSubscription(subscriptionBody);

                if (response) {
                    setSubscribed(true);
                    showMessage({
                        type: "success",
                        message: (
                            <span>
                                You've successfully signed up for receiving updates on{" "}
                                <i>{subscriptionBody.eventName}</i> for <i>{asset.assetName}</i>.
                                Please check your inbox and confirm the subscription.
                            </span>
                        ),
                        // The message asks the user to act, so it stays until they dismiss it.
                        dismissible: true,
                    });
                }
            }
        } catch (error: any) {
            console.error("Subscription error:", error);
            showMessage({
                type: "error",
                message: `Failed to ${subscribed ? "unsubscribe" : "subscribe"}: ${
                    error.message || "Unknown error"
                }`,
                dismissible: true,
            });
        } finally {
            setIsSubscribing(false);
        }
    };

    return (
        <ErrorBoundary componentName="Asset Details">
            <Container
                header={
                    <Header
                        variant="h2"
                        actions={
                            isArchived ? (
                                <SpaceBetween direction="horizontal" size="xs">
                                    <Button
                                        onClick={onOpenDeleteModal}
                                        disabled={!!deleteDisabledReason}
                                        disabledReason={deleteDisabledReason}
                                    >
                                        Delete permanently
                                    </Button>
                                    <Button
                                        variant="primary"
                                        onClick={onOpenUnarchiveModal}
                                        disabled={!!unarchiveDisabledReason}
                                        disabledReason={unarchiveDisabledReason}
                                    >
                                        Unarchive
                                    </Button>
                                </SpaceBetween>
                            ) : (
                                <SpaceBetween direction="horizontal" size="xs">
                                    {usageOn && asset && recordIsRouteAsset && (
                                        <FavoriteStarButton
                                            usage={usage}
                                            assetName={asset?.assetName || ""}
                                        />
                                    )}
                                    <Button
                                        onClick={onOpenDeleteModal}
                                        disabled={!!deleteDisabledReason}
                                        disabledReason={deleteDisabledReason}
                                    >
                                        Delete
                                    </Button>
                                    <Button
                                        onClick={onOpenUpdateAsset}
                                        disabled={!!updateDisabledReason}
                                        disabledReason={updateDisabledReason}
                                    >
                                        Edit
                                    </Button>
                                    {asset && (
                                        <Button
                                            iconAlign="right"
                                            iconUrl={subscribed ? BellIcon : ""}
                                            variant={subscribed ? "normal" : "primary"}
                                            onClick={handleSubscriptionToggle}
                                            loading={isSubscribing}
                                            disabled={!!subscriptionDisabledReason}
                                            disabledReason={subscriptionDisabledReason}
                                        >
                                            {subscribed ? "Subscribed" : "Subscribe"}
                                        </Button>
                                    )}
                                </SpaceBetween>
                            )
                        }
                    >
                        <SpaceBetween direction="horizontal" size="xs">
                            <span style={{ fontSize: "1.2em" }}>
                                {asset?.assetName || `${Synonyms.Asset} Details`}
                            </span>
                            {shownBadge && (
                                <Badge
                                    color={complianceStateBadgeColor(shownBadge.complianceState)}
                                >
                                    {complianceStateIndicator(shownBadge.complianceState).label}
                                </Badge>
                            )}
                        </SpaceBetween>
                    </Header>
                }
            >
                {isArchived && (
                    <Box margin={{ bottom: "s" }}>
                        <Alert type="info" header={`This ${Synonyms.asset} is archived`}>
                            <SpaceBetween size="xxs">
                                <span>{archivedSummary(asset)}</span>
                                {asset?.archivedReason && (
                                    <span>{`Reason: ${asset.archivedReason}`}</span>
                                )}
                                <span>
                                    {`Its files, versions, metadata, relationships and ${Synonyms.comments} are read-only. Unarchive the ${Synonyms.asset} to change, download or view them.`}
                                </span>
                            </SpaceBetween>
                        </Alert>
                    </Box>
                )}
                <div style={{ marginBottom: "-10px" }}>
                    <div style={{ display: "flex", flexWrap: "wrap", gap: "20px" }}>
                        {/* Not-distributable notice. It sits in the slot the preview thumbnail would
                            occupy, which is always free when this shows because a non-distributable
                            asset renders no thumbnail, and it is capped in width and shorter than the
                            info columns beside it — so it consumes otherwise-empty space rather than
                            adding any height to the page. */}
                        {isNotDistributable && (
                            <div
                                style={{
                                    flexShrink: 0,
                                    maxWidth: "200px",
                                    display: "flex",
                                    alignItems: "center",
                                }}
                            >
                                <div
                                    style={{
                                        border: "1px solid #8d6605",
                                        borderRadius: "4px",
                                        padding: "8px 10px",
                                        backgroundColor: "rgba(141, 102, 5, 0.08)",
                                    }}
                                >
                                    <div
                                        style={{
                                            display: "flex",
                                            alignItems: "center",
                                            gap: "6px",
                                            fontWeight: "bold",
                                            marginBottom: "4px",
                                        }}
                                    >
                                        <Icon name="status-warning" variant="warning" />
                                        Not distributable
                                    </div>
                                    <Box variant="small">
                                        {`File downloads, previews, and viewers are turned off for this ${Synonyms.asset}. Processing pipelines are unaffected.`}
                                    </Box>
                                </div>
                            </div>
                        )}

                        {/* A preview the API refused shows the API's reason in its place (D166). */}
                        {hasPreview && !thumbnailLoading && thumbnailRefusal && (
                            <div style={{ flexShrink: 0, maxWidth: "240px" }}>
                                <Box color="text-status-error" fontSize="body-s">
                                    {thumbnailRefusal}
                                </Box>
                            </div>
                        )}
                        {/* Optional preview thumbnail — only takes the space it needs */}
                        {hasPreview && thumbnailUrl && (
                            <div
                                style={{
                                    flexShrink: 0,
                                    display: "flex",
                                    alignItems: "center",
                                }}
                            >
                                {thumbnailLoading && <Spinner size="normal" />}
                                {!thumbnailLoading && !thumbnailError && thumbnailUrl && (
                                    <img
                                        src={thumbnailUrl}
                                        alt={`Preview of ${asset?.assetName || Synonyms.asset}`}
                                        onClick={() => setShowPreviewModal(true)}
                                        onError={() => setThumbnailError(true)}
                                        style={{
                                            maxHeight: "150px",
                                            cursor: "pointer",
                                            borderRadius: "4px",
                                            objectFit: "contain",
                                            marginBottom: "6px",
                                        }}
                                    />
                                )}
                            </div>
                        )}

                        {/* Info columns — fill remaining space */}
                        {/* The columns stack on a narrow container (one per row, then two) and sit side
                            by side from xs up; the block wraps below a preview or notice that leaves it
                            under 280px. */}
                        <div style={{ flex: "1 1 280px", minWidth: 0 }}>
                            <Grid gridDefinition={ASSET_HEADER_GRID}>
                                {/* Col: Asset Id */}
                                <div>
                                    <div
                                        style={{
                                            fontSize: "16px",
                                            fontWeight: "bold",
                                            marginBottom: "4px",
                                        }}
                                    >
                                        {Synonyms.Asset} Id
                                    </div>
                                    <div style={{ marginBottom: "16px" }}>{asset?.assetId}</div>
                                    <div
                                        style={{
                                            fontSize: "16px",
                                            fontWeight: "bold",
                                            marginBottom: "4px",
                                        }}
                                    >
                                        Description
                                    </div>
                                    <div style={{ marginBottom: "16px" }}>{asset?.description}</div>
                                </div>

                                {/* Row 1, Col 2: Type / Distributable (combined) + Tags */}
                                <div>
                                    <div
                                        style={{
                                            fontSize: "16px",
                                            fontWeight: "bold",
                                            marginBottom: "4px",
                                            display: "flex",
                                            alignItems: "center",
                                            gap: "4px",
                                        }}
                                    >
                                        Type / Distributable
                                        <Popover
                                            dismissButton={false}
                                            position="top"
                                            size="medium"
                                            triggerType="custom"
                                            content={
                                                <Box padding="s">
                                                    <strong>Type:</strong> "folder" means the asset
                                                    contains multiple files. Otherwise it shows the
                                                    file extension of the single file contained.
                                                    <br />
                                                    <br />
                                                    <strong>Distributable:</strong> Indicates
                                                    whether the asset is currently enabled to allow
                                                    file downloads.
                                                </Box>
                                            }
                                        >
                                            <span
                                                style={{
                                                    cursor: "help",
                                                    color: "var(--vams-color-info)",
                                                }}
                                            >
                                                <Icon name="status-info" size="small" />
                                            </span>
                                        </Popover>
                                    </div>
                                    <div style={{ marginBottom: "16px" }}>
                                        {asset?.assetType} /{" "}
                                        {asset?.isDistributable === true ? "Yes" : "No"}
                                    </div>
                                    <div
                                        style={{
                                            fontSize: "16px",
                                            fontWeight: "bold",
                                            marginBottom: "4px",
                                        }}
                                    >
                                        Tags
                                    </div>
                                    <div style={{ marginBottom: "16px" }}>
                                        {Array.isArray(asset?.tags) && asset.tags.length > 0
                                            ? asset.tags
                                                  .map((tag: any) => {
                                                      const tagType = readCachedTagTypes().find(
                                                          (type: any) =>
                                                              Array.isArray(type?.tags) &&
                                                              type.tags.includes(tag)
                                                      );
                                                      if (tagType && tagType.required === "True") {
                                                          tagType.tagTypeName += " [R]";
                                                      }
                                                      return tagType
                                                          ? `${tag} (${tagType.tagTypeName})`
                                                          : tag;
                                                  })
                                                  .join(", ")
                                            : "No tags assigned"}
                                    </div>
                                </div>

                                {/* Row 1, Col 3: Latest Version + Version Selector */}
                                <div>
                                    <div
                                        style={{
                                            fontSize: "16px",
                                            fontWeight: "bold",
                                            marginBottom: "4px",
                                        }}
                                    >
                                        Current Last Version
                                    </div>
                                    <div style={{ marginBottom: "16px" }}>
                                        {currentVersionLabel(asset)}
                                        {(() => {
                                            const currentVer = versions.find(
                                                (v: any) =>
                                                    v.Version === asset?.currentVersion?.Version
                                            );
                                            return currentVer?.versionAlias
                                                ? ` (${currentVer.versionAlias})`
                                                : "";
                                        })()}
                                        {asset?.currentVersion?.DateModified && (
                                            <span
                                                style={{
                                                    color: "var(--vams-text-secondary)",
                                                    marginLeft: "4px",
                                                }}
                                            >
                                                [
                                                {new Date(
                                                    asset.currentVersion.DateModified
                                                ).toLocaleString("en-US", {
                                                    year: "numeric",
                                                    month: "numeric",
                                                    day: "numeric",
                                                    hour: "numeric",
                                                    minute: "numeric",
                                                    second: "numeric",
                                                    hour12: true,
                                                })}
                                                ]
                                            </span>
                                        )}
                                    </div>
                                    {/* Version selector */}
                                    {versions.length > 0 && onVersionChange && (
                                        <FormField label="Version Selection">
                                            <Select
                                                selectedOption={
                                                    selectedVersionId
                                                        ? {
                                                              label: `v${selectedVersionId}${
                                                                  versions.find(
                                                                      (v: any) =>
                                                                          v.Version ===
                                                                          selectedVersionId
                                                                  )?.versionAlias
                                                                      ? ` (${
                                                                            versions.find(
                                                                                (v: any) =>
                                                                                    v.Version ===
                                                                                    selectedVersionId
                                                                            )?.versionAlias
                                                                        })`
                                                                      : ""
                                                              }`,
                                                              value: selectedVersionId,
                                                          }
                                                        : {
                                                              label: "LATEST (Non-Versioned)",
                                                              value: "__LATEST__",
                                                          }
                                                }
                                                onChange={({ detail }) => {
                                                    const val = detail.selectedOption.value;
                                                    onVersionChange(
                                                        val === "__LATEST__" ? null : val || null
                                                    );
                                                }}
                                                options={[
                                                    {
                                                        label: "LATEST (Non-Versioned)",
                                                        value: "__LATEST__",
                                                    },
                                                    ...versions.map((v: any) => ({
                                                        label: `v${v.Version}${
                                                            v.versionAlias
                                                                ? ` (${v.versionAlias})`
                                                                : ""
                                                        } - ${
                                                            v.Comment || "No comment"
                                                        } (${new Date(
                                                            v.DateModified
                                                        ).toLocaleDateString()})`,
                                                        value: v.Version,
                                                    })),
                                                ]}
                                                placeholder="Select version"
                                                loadingText="Loading versions..."
                                                statusType={
                                                    versionsLoading ? "loading" : "finished"
                                                }
                                            />
                                        </FormField>
                                    )}
                                </div>
                            </Grid>
                            {/* Usage under the header fields, in the same column grid, so its
                                values line up with the columns above at every breakpoint. */}
                            {usageOn && asset && recordIsRouteAsset && (
                                <AssetUsagePanel usage={usage} gridDefinition={ASSET_HEADER_GRID} />
                            )}
                        </div>
                    </div>
                    {usageSwitchOn && isArchived && asset && recordIsRouteAsset && (
                        <Box
                            margin={{ top: "xs" }}
                            color="text-status-inactive"
                            data-testid="usage-archived-notice"
                        >
                            {usageHiddenForArchived()}
                        </Box>
                    )}
                </div>
            </Container>

            {/* Full-size preview modal */}
            {hasPreview && (
                <PreviewModal
                    visible={showPreviewModal}
                    onDismiss={() => setShowPreviewModal(false)}
                    assetId={asset?.assetId || ""}
                    databaseId={databaseId}
                    previewKey={previewKey}
                    preloadedUrl={thumbnailUrl || undefined}
                />
            )}
        </ErrorBoundary>
    );
};

export default AssetDetailsPane;
