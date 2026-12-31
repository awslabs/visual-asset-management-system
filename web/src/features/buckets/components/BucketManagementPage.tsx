/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { fetchBucketRegistrations } from "../../../services/APIService";
import { useFeaturesEnabled } from "../../../context/RuntimeConfigContext";
import { loadFailureMessage } from "../../../components/compliance/listingStates";
import { useLatestRequest } from "../../../components/compliance/listingFilters";
import { useAllowedRoutes } from "../../orchestration/permissions/useAllowedRoutes";
import Callout from "../../orchestration/components/Callout";
import { FilterFacets, type FilterValue } from "../../orchestration/components/FilterBar";
import LoadMoreButton from "../../orchestration/components/LoadMoreButton";
import RefreshButton from "../../orchestration/components/RefreshButton";
import SearchInput from "../../orchestration/components/SearchInput";
import { DisabledReasonButton } from "../../orchestration/components/DisabledReason";
import { PERMISSIONS_LOADING_REASON } from "../../orchestration/permissions/routeDisabledReason";
import { btnPrimary, btnSecondary } from "../../orchestration/components/controlStyles";
import {
    controlNamed,
    rowActionsTrigger,
    useRemovedRowRef,
} from "../../orchestration/components/useReturnFocus";
import { useToast } from "../../orchestration/components/ToastProvider";
import {
    BUCKET_LISTING_PAGE_SIZE,
    BUCKET_MANAGEMENT_TITLE,
    PAGE_TEXT,
    REGISTER_PARAM,
    REGISTER_PARAM_ON,
    SOURCE_LABELS,
    SOURCE_RUNTIME,
    SOURCE_STATIC,
    STATUS_FILTER_VALUES,
    TOAST_TEXT,
} from "../constants";
import {
    BucketActionId,
    BucketRegistration,
    featuresAllow,
    filterBucketRows,
    sortBucketRows,
    locationText,
    REGISTER_ACTION,
    RouteGate,
    routeReason,
    rowActionReason,
    statusDisplay,
} from "../bucketRegistrations";
import BucketTable, { useContentWidth } from "./BucketTable";
import {
    AccessPolicyDialog,
    DeleteBucketDialog,
    DisableBucketDialog,
    EditBucketDialog,
    EnableBucketDialog,
    ValidateBucketDialog,
} from "./BucketDialogs";
import RegisterBucketWizard from "./RegisterBucketWizard";
import { filterRowClasses, linkButton, pageDescription, titleCounter } from "./bucketStyles";

type OpenDialog = { kind: BucketActionId; bucket: BucketRegistration };

const SOURCE_FACET = "source";
const STATUS_FACET = "status";

const FACETS = () => [
    {
        key: SOURCE_FACET,
        label: PAGE_TEXT.sourceFilterLabel,
        options: [SOURCE_STATIC, SOURCE_RUNTIME].map((value) => ({
            value,
            label: SOURCE_LABELS[value],
        })),
    },
    {
        key: STATUS_FACET,
        label: PAGE_TEXT.statusFilterLabel,
        options: STATUS_FILTER_VALUES.map((value) => ({
            value,
            label: statusDisplay(value).label,
        })),
    },
];

const NO_FILTERS: FilterValue = { searchText: "", facets: {} };

/** A centred state in the table's place: loading, empty, no match. */
const StatePanel: React.FC<{
    title?: string;
    children?: React.ReactNode;
    testId: string;
    status?: boolean;
}> = ({ title, children, testId, status }) => (
    <div
        role={status ? "status" : undefined}
        data-testid={testId}
        className="orch-outline rounded-lg border border-border-default bg-surface-container px-6 py-10 text-center"
    >
        {title && <p className="text-sm font-semibold text-text-primary">{title}</p>}
        {children && <div className="mt-1 space-y-3 text-sm text-text-secondary">{children}</div>}
    </div>
);

/**
 * Bucket Management, on the Tailwind + Radix kit of the orchestration pages: every bucket registration
 * the role may read, from the deployment configuration and added at run time, with the run-time
 * registration actions. The list shows on every deployment; without the RUNTIMEBUCKETS switch it is
 * read-only and says so. Each action is offered from the switch, the API's route listing, the row's
 * per-row `permissions` and its state as the API answered it, and the API decides each call: its
 * refusal is shown as it answers. The register wizard opens at `#/buckets/?register=1`.
 */
const BucketManagementPage: React.FC = () => {
    const toast = useToast();
    const enabledFeatures = useFeaturesEnabled();
    // The API's route decisions (fail closed while loading or after a failed check).
    const routes: RouteGate = useAllowedRoutes();
    const toolbar = useContentWidth<HTMLDivElement>();
    const toolbarClasses = filterRowClasses(toolbar.width);
    const registerShown = featuresAllow(REGISTER_ACTION, enabledFeatures);
    const registerReason = routeReason(REGISTER_ACTION, routes);
    const readOnly = !registerShown;

    const [searchParams, setSearchParams] = useSearchParams();
    const wizardAsked = searchParams.get(REGISTER_PARAM) === REGISTER_PARAM_ON;
    const wizardOpen = wizardAsked && registerShown && !registerReason;

    const [rows, setRows] = useState<BucketRegistration[]>([]);
    const [loading, setLoading] = useState(true);
    const [loadingMore, setLoadingMore] = useState(false);
    const [loadError, setLoadError] = useState<string | null>(null);
    const [nextToken, setNextToken] = useState<string | null>(null);
    const [filters, setFilters] = useState<FilterValue>(NO_FILTERS);
    const [dialog, setDialog] = useState<OpenDialog | null>(null);
    const beginLoad = useLatestRequest();
    const pageRef = useRef<HTMLDivElement>(null);
    const removedRef = useRemovedRowRef<string>(dialog);

    const loadPage = useCallback(
        async (startingToken: string | null) => {
            const isCurrent = beginLoad();
            if (startingToken) setLoadingMore(true);
            else setLoading(true);
            setLoadError(null);
            const result = await fetchBucketRegistrations({
                pageSize: BUCKET_LISTING_PAGE_SIZE,
                startingToken: startingToken ?? undefined,
            });
            if (!isCurrent()) return;
            if (result[0] !== true) {
                if (!startingToken) setRows([]);
                setLoadError(result[1]);
            } else {
                const items: BucketRegistration[] = Array.isArray(result[1]?.Items)
                    ? result[1].Items
                    : [];
                setRows((previous) => {
                    if (!startingToken) return items;
                    const seen = new Set(previous.map((row) => row.bucketId));
                    return [...previous, ...items.filter((row) => !seen.has(row.bucketId))];
                });
                setNextToken(result[1]?.NextToken || null);
            }
            setLoading(false);
            setLoadingMore(false);
        },
        [beginLoad]
    );

    // A reload restarts the walk: tokens of an earlier listing address rows that may have moved.
    const reload = useCallback(() => {
        setNextToken(null);
        void loadPage(null);
    }, [loadPage]);

    useEffect(() => {
        reload();
    }, [reload]);

    // A link to the wizard on a deployment or for a role that does not offer it opens the list.
    useEffect(() => {
        if (wizardAsked && !routes.loading && (!registerShown || registerReason)) {
            setSearchParams(
                (previous) => {
                    const next = new URLSearchParams(previous);
                    next.delete(REGISTER_PARAM);
                    return next;
                },
                { replace: true }
            );
        }
    }, [wizardAsked, routes.loading, registerShown, registerReason, setSearchParams]);

    const setWizard = useCallback(
        (open: boolean) =>
            setSearchParams((previous) => {
                const next = new URLSearchParams(previous);
                if (open) next.set(REGISTER_PARAM, REGISTER_PARAM_ON);
                else next.delete(REGISTER_PARAM);
                return next;
            }),
        [setSearchParams]
    );

    // The loaded rows that match, in the list's default order (bucket, then prefix); a column the user
    // sorts by orders the table instead.
    const filtered = useMemo(
        () =>
            sortBucketRows(
                filterBucketRows(rows, {
                    text: filters.searchText,
                    source: filters.facets[SOURCE_FACET] || null,
                    status: filters.facets[STATUS_FACET] || null,
                })
            ),
        [rows, filters]
    );
    const filtersActive =
        !!filters.searchText || Object.values(filters.facets).some((value) => !!value);
    const more = !!nextToken;
    // Only the first load (no rows yet) replaces the list with the loading panel. A reload keeps the
    // rows on the page, the refresh button showing it is busy, so a dialog that reloads as it closes
    // can return focus to the row's actions button, and the list does not jump.
    const firstLoad = loading && rows.length === 0;
    // The count after the title: none while the first page loads, after a failed load, or with no rows.
    const countShown = !firstLoad && !loadError && rows.length > 0;
    const counter = countShown
        ? PAGE_TEXT.counter(filtered.length, rows.length, filtersActive, more)
        : null;
    const countAnnouncement = countShown
        ? PAGE_TEXT.countAnnouncement(filtered.length, rows.length, filtersActive, more)
        : "";

    const onAction = useCallback((kind: BucketActionId, bucket: BucketRegistration) => {
        setDialog({ kind, bucket });
    }, []);

    const closeDialog = () => setDialog(null);
    const done = (change: { removed?: boolean }) => {
        if (change.removed && dialog) removedRef.current = dialog.bucket.bucketId;
        setDialog(null);
        reload();
    };
    // A dialog opened from a row's menu returns focus to that row's actions button (the list stays on
    // the page while the dialog's reload runs), or to the search box once its action took the row off
    // the list.
    const returnFocusTo = () => {
        const search = controlNamed(pageRef.current, PAGE_TEXT.searchLabel);
        if (!dialog) return search;
        return removedRef.current === dialog.bucket.bucketId
            ? search
            : rowActionsTrigger(pageRef.current, dialog.bucket.bucketId) ?? search;
    };

    const onLeftPending = useCallback(
        (registered: BucketRegistration) => {
            toast.info(TOAST_TEXT.leftPending, {
                description: TOAST_TEXT.leftPendingDescription(locationText(registered)),
            });
            reload();
        },
        [toast, reload]
    );

    if (wizardOpen) {
        return (
            <div
                ref={pageRef}
                className="orchestration-root orchestration-page bg-surface min-h-full"
                data-testid="bucket-management"
            >
                <RegisterBucketWizard
                    routes={routes}
                    onClose={() => setWizard(false)}
                    onLeftPending={onLeftPending}
                    onFinished={() => {
                        setWizard(false);
                        reload();
                    }}
                />
            </div>
        );
    }

    const dialogProps = dialog
        ? { bucket: dialog.bucket, onClose: closeDialog, onDone: done, returnFocusTo }
        : null;

    return (
        <div
            ref={pageRef}
            className="orchestration-root orchestration-page space-y-4 bg-surface min-h-full"
            data-testid="bucket-management"
        >
            <div className="flex flex-wrap items-start justify-between gap-3">
                <div className="min-w-0 space-y-1">
                    {/* The counter sits inside the heading, as a Cloudscape Header's does (the
                        Databases page), so the heading's name carries it, in the Header counter's
                        colour (theme.css aliases its token) and normal weight. */}
                    <h1 className="text-text-primary">
                        {BUCKET_MANAGEMENT_TITLE}
                        {counter && (
                            <span className={titleCounter} data-testid="bucket-counter">
                                {" "}
                                {counter}
                            </span>
                        )}
                    </h1>
                    <p className={pageDescription}>{PAGE_TEXT.description()}</p>
                    {/* The count in words for screen readers, which the visible counter is not:
                        a polite status present from the start, so a change of the search or a
                        filter is announced. */}
                    <p role="status" className="sr-only" data-testid="bucket-count-announcement">
                        {countAnnouncement}
                    </p>
                </div>
                {registerShown &&
                    (routes.loading ? (
                        // While the route listing loads, the skeleton the kit shows for a control
                        // that waits on it (the workflow builder's triggers step), the size of the
                        // button, so a slow answer does not read as a refusal.
                        <div
                            role="status"
                            aria-busy="true"
                            aria-label={PERMISSIONS_LOADING_REASON}
                            title={PERMISSIONS_LOADING_REASON}
                            className="orch-outline h-8 w-[8.75rem] shrink-0 rounded-lg border border-border-default bg-surface-secondary animate-pulse"
                            data-testid="register-bucket-loading"
                        />
                    ) : (
                        <DisabledReasonButton
                            disabledReason={registerReason}
                            onClick={() => setWizard(true)}
                            className={btnPrimary}
                            data-testid="register-bucket-button"
                        >
                            {REGISTER_ACTION.label}
                        </DisabledReasonButton>
                    ))}
            </div>

            {readOnly && (
                <div data-testid="bucket-read-only">
                    <Callout tone="info">{PAGE_TEXT.readOnly}</Callout>
                </div>
            )}

            {/* One aligned filter row (the Pipelines and Executions layout): search and refresh on the
                left, the filter drop-downs and Clear on the right. Where the list shows cards (the
                content width the list measures, which the side navigation narrows) the search box
                and refresh take one full-width row and the filters a second one in two equal
                halves, so their edges line up with the cards; until the width is measured, the
                viewport decides (below `sm` the stacked rows). */}
            <div ref={toolbar.ref} className={toolbarClasses.row} data-testid="bucket-toolbar">
                <div className={toolbarClasses.search}>
                    <SearchInput
                        className={toolbarClasses.searchInput}
                        value={filters.searchText}
                        onChange={(event) =>
                            setFilters((previous) => ({
                                ...previous,
                                searchText: event.target.value,
                            }))
                        }
                        ariaLabel={PAGE_TEXT.searchLabel}
                        placeholder={PAGE_TEXT.searchPlaceholder}
                    />
                    <RefreshButton
                        onClick={reload}
                        busy={loading}
                        ariaLabel={PAGE_TEXT.refreshLabel}
                    />
                </div>
                <div className={toolbarClasses.filters} data-testid="bucket-filters">
                    <FilterFacets value={filters} onChange={setFilters} facets={FACETS()} />
                    {filtersActive && (
                        <button
                            type="button"
                            onClick={() => setFilters(NO_FILTERS)}
                            className={`${linkButton} col-span-2 justify-self-start`}
                        >
                            {PAGE_TEXT.clearFilters}
                        </button>
                    )}
                </div>
            </div>

            {loadError && (
                <div data-testid="bucket-load-error">
                    <Callout tone="error" role="alert">
                        <p className="[overflow-wrap:anywhere]">
                            {loadFailureMessage(PAGE_TEXT.loadFailureWhat, loadError)}
                        </p>
                        <button type="button" onClick={reload} className={`${btnSecondary} mt-3`}>
                            {PAGE_TEXT.retry}
                        </button>
                    </Callout>
                </div>
            )}

            {firstLoad ? (
                <StatePanel testId="bucket-loading" status>
                    <span className="inline-flex items-center gap-2">
                        <span
                            aria-hidden="true"
                            className="orch-outline inline-block h-4 w-4 rounded-full border-2 border-current border-r-transparent animate-spin"
                        />
                        {PAGE_TEXT.loading}
                    </span>
                </StatePanel>
            ) : loadError && rows.length === 0 ? null : rows.length === 0 ? (
                <StatePanel title={PAGE_TEXT.emptyTitle} testId="bucket-empty">
                    <p>{PAGE_TEXT.emptyBody}</p>
                </StatePanel>
            ) : filtered.length === 0 ? (
                <StatePanel title={PAGE_TEXT.noMatchTitle} testId="bucket-no-match">
                    <p>
                        {PAGE_TEXT.noMatchBody}
                        {more ? ` ${PAGE_TEXT.noMatchLoadMore}` : ""}
                    </p>
                    <button
                        type="button"
                        onClick={() => setFilters(NO_FILTERS)}
                        className={btnSecondary}
                    >
                        {PAGE_TEXT.clearFilters}
                    </button>
                </StatePanel>
            ) : (
                <BucketTable
                    rows={filtered}
                    readOnly={readOnly}
                    enabledFeatures={enabledFeatures}
                    routes={routes}
                    onAction={onAction}
                    sortScopeNote={more ? PAGE_TEXT.sortScopeNote(rows.length) : undefined}
                />
            )}

            {/* Outside the rows branch: a page whose rows the filters all hide still loads more. The
                note that the search, filters and sorting cover the loaded rows sits beside it. */}
            {!loading && more && (
                <div className="flex flex-wrap items-center justify-center gap-x-4 gap-y-2">
                    <LoadMoreButton
                        onClick={() => void loadPage(nextToken)}
                        busy={loadingMore}
                        busyLabel={PAGE_TEXT.loadingMore}
                        className={btnSecondary}
                        data-testid="bucket-load-more"
                    >
                        {PAGE_TEXT.loadMore}
                    </LoadMoreButton>
                    <p className="text-xs text-text-secondary" data-testid="bucket-paging-note">
                        {PAGE_TEXT.filtersCoverLoaded}
                    </p>
                </div>
            )}

            {dialog?.kind === "edit" && dialogProps && <EditBucketDialog {...dialogProps} />}
            {dialog?.kind === "enable" && dialogProps && <EnableBucketDialog {...dialogProps} />}
            {dialog?.kind === "disable" && dialogProps && <DisableBucketDialog {...dialogProps} />}
            {dialog?.kind === "delete" && dialogProps && <DeleteBucketDialog {...dialogProps} />}
            {dialog?.kind === "policy" && dialogProps && (
                <AccessPolicyDialog
                    bucket={dialog.bucket}
                    onClose={closeDialog}
                    returnFocusTo={returnFocusTo}
                />
            )}
            {dialog?.kind === "validate" && (
                <ValidateBucketDialog
                    bucket={dialog.bucket}
                    onClose={() => {
                        setDialog(null);
                        reload();
                    }}
                    returnFocusTo={returnFocusTo}
                    runDisabledReason={rowActionReason(
                        "validate",
                        dialog.bucket,
                        enabledFeatures,
                        routes
                    )}
                />
            )}
        </div>
    );
};

export default BucketManagementPage;
