/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import {
    deleteZipDownload,
    fetchAssetZipDownloads,
    fetchAssetZipDownloadsAllUsers,
    fetchZipDownloads,
    getZipDownloadUrl,
} from "../../services/APIService";
import { useAllowedRoutes } from "../../features/orchestration/permissions/useAllowedRoutes";
import { routeDisabledReason } from "../../features/orchestration/permissions/routeDisabledReason";
import {
    filterZipJobs,
    isTerminalStatus,
    mergeZipJobs,
    ZIP_DISABLED_MESSAGE,
    ZIP_PAGE_SIZE,
    ZIP_ROUTES,
    zipRefetchInterval,
    ZipDownloadJob,
} from "./zipDownloads";
import { queueArchiveDownload } from "./archiveDownload";

/**
 * The zip download jobs of the Processed Download Queue: the list and its paging, the poll while a job is queued or
 * running, the role's route decisions (from the API's route listing, never worked out here), and the
 * actions (download link, cancel, delete, the whose-jobs scope). It is shared by the Cloudscape table of
 * the asset tab and Processed Download Queue page (`ZipDownloadsTable`) and the Archive segment of the Transfers
 * page (`ArchiveView`), so both views follow one set of rules. The API still checks every call.
 */

export interface UseZipDownloadsOptions {
    /** Scope the list to one asset; omitted, the list is the caller's jobs across assets. */
    databaseId?: string;
    assetId?: string;
    /** False while the surface is hidden (an inactive tab): nothing loads or polls. */
    isActive?: boolean;
    /** Bumped by the parent to force a reload (a job was just created). */
    refreshToken?: number;
}

export interface ZipNotice {
    type: "success" | "error" | "info";
    text: string;
}

export type ZipConfirmKind = "cancel" | "delete";

const useDocumentVisible = (): boolean => {
    const [visible, setVisible] = useState(
        typeof document === "undefined" ? true : document.visibilityState !== "hidden"
    );
    useEffect(() => {
        const onChange = () => setVisible(document.visibilityState !== "hidden");
        document.addEventListener("visibilitychange", onChange);
        return () => document.removeEventListener("visibilitychange", onChange);
    }, []);
    return visible;
};

/** What one row offers the caller: the API's own row decision and the role's route decision combined. */
export interface ZipRowActions {
    terminal: boolean;
    offerDownload: boolean;
    offerRemove: boolean;
    /** Why Download is off for this role, or undefined. */
    downloadDisabledReason?: string;
    /** Why cancel or delete is off, or undefined. */
    removeDisabledReason?: string;
}

export function useZipDownloads({
    databaseId,
    assetId,
    isActive = true,
    refreshToken = 0,
}: UseZipDownloadsOptions = {}) {
    const assetScoped = !!(databaseId && assetId);
    const documentVisible = useDocumentVisible();
    const {
        loading: permissionsLoading,
        failed: permissionsFailed,
        retry: retryPermissions,
        can,
    } = useAllowedRoutes(assetScoped ? { databaseId, assetId } : undefined);

    const canList = can("GET", assetScoped ? ZIP_ROUTES.asset : ZIP_ROUTES.global);
    // "Show all users" is offered only when the API's route listing allows the all-users route; the
    // API still checks the route and the asset on each call.
    const canListAllUsers = assetScoped && !permissionsLoading && can("GET", ZIP_ROUTES.allUsers);
    const [scope, setScope] = useState<"mine" | "all">("mine");
    const showAllUsers = canListAllUsers && scope === "all";
    const canDownload = can("POST", ZIP_ROUTES.url);
    const canRemove = can("DELETE", ZIP_ROUTES.request);
    const downloadReason = routeDisabledReason(
        permissionsLoading,
        !!permissionsFailed,
        canDownload,
        "Your role does not allow downloading archives from the Processed Download Queue."
    );
    const removeReason = routeDisabledReason(
        permissionsLoading,
        !!permissionsFailed,
        canRemove,
        "Your role does not allow cancelling or deleting download jobs."
    );

    const [jobs, setJobs] = useState<ZipDownloadJob[]>([]);
    const [nextToken, setNextToken] = useState<string | null>(null);
    const [loading, setLoading] = useState(false);
    const [loadingMore, setLoadingMore] = useState(false);
    const [loaded, setLoaded] = useState(false);
    const [loadError, setLoadError] = useState<string | null>(null);
    // Polls that failed in a row, and the last one's message. A poll is re-armed after a failure
    // too, so a job's status keeps updating once the service answers again.
    const [pollFailures, setPollFailures] = useState(0);
    const [pollError, setPollError] = useState("");
    const [disabled, setDisabled] = useState(false);
    const [notice, setNotice] = useState<ZipNotice | null>(null);
    const [busyId, setBusyId] = useState<string | null>(null);
    const [confirm, setConfirm] = useState<{ job: ZipDownloadJob; kind: ZipConfirmKind } | null>(
        null
    );
    const [confirming, setConfirming] = useState(false);
    const [filterText, setFilterText] = useState("");
    const mounted = useRef(true);
    useEffect(() => {
        mounted.current = true;
        return () => {
            mounted.current = false;
        };
    }, []);

    // The list the rows, the page token and every answer in flight belong to: the scope toggle and
    // the asset. A reused asset page hands the table another asset without remounting it. When the
    // list changes, the rows, token and the previous list's messages go, and an answer sent for the
    // previous list is dropped, so a late answer never replaces the rows or sends another route's
    // token with Load more.
    const listKey = `${showAllUsers ? "all" : "mine"}|${databaseId ?? ""}|${assetId ?? ""}`;
    const [shownListKey, setShownListKey] = useState(listKey);
    if (shownListKey !== listKey) {
        setShownListKey(listKey);
        setJobs([]);
        setNextToken(null);
        setLoaded(false);
        setLoading(false);
        setLoadingMore(false);
        setPollFailures(0);
        setLoadError(null);
        setPollError("");
        setNotice(null);
    }
    const currentListKey = useRef(listKey);
    useLayoutEffect(() => {
        currentListKey.current = listKey;
    }, [listKey]);

    const fetchPage = useCallback(
        (startingToken?: string | null) =>
            assetScoped && showAllUsers
                ? fetchAssetZipDownloadsAllUsers({
                      databaseId,
                      assetId,
                      pageSize: ZIP_PAGE_SIZE,
                      maxItems: ZIP_PAGE_SIZE,
                      startingToken,
                  })
                : assetScoped
                ? fetchAssetZipDownloads({
                      databaseId,
                      assetId,
                      pageSize: ZIP_PAGE_SIZE,
                      maxItems: ZIP_PAGE_SIZE,
                      startingToken,
                  })
                : fetchZipDownloads({
                      pageSize: ZIP_PAGE_SIZE,
                      maxItems: ZIP_PAGE_SIZE,
                      startingToken,
                  }),
        [assetScoped, showAllUsers, databaseId, assetId]
    );

    /** Load the first page. `quiet` (a poll) keeps the rows and their later pages on screen. */
    const load = useCallback(
        async (quiet = false) => {
            if (!quiet) setLoading(true);
            const result: any = await fetchPage(null);
            if (!mounted.current || currentListKey.current !== listKey) return;
            if (!quiet) setLoading(false);
            if (!Array.isArray(result) || result[0] !== true) {
                const message = (Array.isArray(result) && result[1]) || "";
                if (result?.[2] === 404 && `${message}`.includes(ZIP_DISABLED_MESSAGE)) {
                    setDisabled(true);
                } else if (!quiet) {
                    setLoadError(message || "The Processed Download Queue could not be loaded.");
                } else {
                    setPollError(message);
                    setPollFailures((count) => count + 1);
                }
                return;
            }
            const page = result[1] as { Items: ZipDownloadJob[]; NextToken: string | null };
            setLoadError(null);
            setDisabled(false);
            setLoaded(true);
            setPollFailures(0);
            if (quiet) {
                // A poll reads the first page again: a row it no longer lists within that page
                // has gone from the list, and a first page with no token is the whole list.
                setJobs((current) =>
                    mergeZipJobs(current, page.Items, { hasMore: !!page.NextToken })
                );
                if (!page.NextToken) setNextToken(null);
            } else {
                setJobs(page.Items);
                setNextToken(page.NextToken);
            }
        },
        [fetchPage, listKey]
    );

    // Load when the surface becomes active, and again when the parent asks.
    useEffect(() => {
        if (!isActive || permissionsLoading || !canList) return;
        load(false);
    }, [isActive, permissionsLoading, canList, load, refreshToken]);

    // Poll only while a job is queued or running, the surface is active and the tab is visible.
    // Each answer re-arms the timer: a success changes `jobs`, a failure `pollFailures`.
    const interval = zipRefetchInterval(jobs, isActive && canList, documentVisible);
    useEffect(() => {
        if (interval === null) return;
        const timer = setTimeout(() => load(true), interval);
        return () => clearTimeout(timer);
    }, [interval, jobs, pollFailures, load]);

    const loadMore = async () => {
        if (!nextToken) return;
        const sentFor = listKey;
        setLoadingMore(true);
        const result: any = await fetchPage(nextToken);
        if (!mounted.current || currentListKey.current !== sentFor) return;
        setLoadingMore(false);
        if (!Array.isArray(result) || result[0] !== true) {
            setNotice({
                type: "error",
                text: result?.[1] || "More download jobs could not be loaded.",
            });
            return;
        }
        const page = result[1] as { Items: ZipDownloadJob[]; NextToken: string | null };
        setJobs((current) => mergeZipJobs(current, page.Items));
        setNextToken(page.NextToken);
    };

    const download = async (job: ZipDownloadJob) => {
        setBusyId(job.requestId);
        setNotice(null);
        const result: any = await getZipDownloadUrl({
            databaseId: job.databaseId,
            assetId: job.assetId,
            requestId: job.requestId,
        });
        if (!mounted.current) return;
        setBusyId(null);
        if (!Array.isArray(result) || result[0] !== true) {
            setNotice({
                type: "error",
                text: `Download of ${job.archiveFileName} failed: ${
                    result?.[1] || "the download link could not be created."
                }`,
            });
            return;
        }
        await queueArchiveDownload(job, result[1].url, result[1].archiveFileName);
    };

    // The job behind an open cancel confirm as the latest poll shows it. A job that finished while
    // the dialog was open is not cancelled: the dialog says so and offers no confirm (#1125 D23).
    const confirmJob = confirm
        ? jobs.find((j) => j.requestId === confirm.job.requestId) ?? confirm.job
        : null;
    const finishedWhileOpen =
        confirm?.kind === "cancel" && !!confirmJob && isTerminalStatus(confirmJob.status);

    const runConfirm = async () => {
        if (!confirm || finishedWhileOpen) return;
        const { job, kind } = confirm;
        setConfirming(true);
        const target = {
            databaseId: job.databaseId,
            assetId: job.assetId,
            requestId: job.requestId,
        };
        // A cancel carries the cancel intent, so the API never deletes a job that finished
        // after this dialog last saw it; it keeps it and answers "ended".
        const result: any = await deleteZipDownload(
            kind === "cancel" ? { ...target, intent: "cancel" } : target
        );
        if (!mounted.current) return;
        setConfirming(false);
        setConfirm(null);
        if (!Array.isArray(result) || result[0] !== true) {
            setNotice({
                type: "error",
                text: `${kind === "cancel" ? "Cancel" : "Delete"} of ${
                    job.archiveFileName
                } failed: ${result?.[1] || "the request was not accepted."}`,
            });
            return;
        }
        const action = result[1]?.action;
        if (action === "deleted") {
            setJobs((current) => current.filter((j) => j.requestId !== job.requestId));
            setNotice({ type: "success", text: `${job.archiveFileName} was deleted.` });
        } else if (action === "ended") {
            // The job finished before the cancel was recorded; it keeps its outcome.
            setNotice({
                type: "info",
                text: `${job.archiveFileName} finished before it could be cancelled.`,
            });
        } else {
            setNotice({ type: "success", text: `${job.archiveFileName} was cancelled.` });
        }
        load(true);
    };

    /**
     * What a row offers. Every view follows the API's own decision for this row (the canDownload /
     * canRemove flags it returns): a finished job on a quarantined asset offers no Download, and another
     * user's job is never cancelled or deleted here. The role's route decisions still gate the controls,
     * and the API checks each call. A response without the flags (an older API) is read as before.
     */
    const rowActions = (job: ZipDownloadJob): ZipRowActions => {
        const shared = showAllUsers;
        const removeDeniedByRow = !shared && job.canRemove === false;
        return {
            terminal: isTerminalStatus(job.status),
            offerDownload:
                job.status === "SUCCEEDED" &&
                (shared ? !!job.canDownload : job.canDownload !== false),
            offerRemove: shared ? !!job.canRemove : true,
            downloadDisabledReason: shared ? undefined : downloadReason,
            removeDisabledReason: shared
                ? undefined
                : removeReason ??
                  (removeDeniedByRow
                      ? "Your role does not allow cancelling or deleting download jobs."
                      : undefined),
        };
    };

    // The search filters the rows loaded so far; Load more adds older jobs, which the search then
    // also filters. The list is paged by the API (newest first), so nothing is searched server-side.
    const shownJobs = filterZipJobs(jobs, filterText);
    const filtering = filterText.trim() !== "";

    return {
        assetScoped,
        // Permissions (the API's route listing).
        permissionsLoading,
        permissionsFailed: !!permissionsFailed,
        retryPermissions,
        canList,
        canListAllUsers,
        scope,
        setScope,
        showAllUsers,
        // The list.
        jobs,
        shownJobs,
        filtering,
        filterText,
        setFilterText,
        nextToken,
        loading,
        loadingMore,
        loaded,
        loadError,
        pollFailures,
        pollError,
        disabled,
        notice,
        setNotice,
        busyId,
        // Actions.
        load,
        loadMore,
        download,
        rowActions,
        confirm,
        setConfirm,
        confirming,
        confirmJob,
        finishedWhileOpen,
        runConfirm,
    };
}
