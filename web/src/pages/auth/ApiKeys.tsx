/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React, { useState, useEffect, useCallback } from "react";
import { useLocation, useNavigate } from "react-router-dom";
import Alert from "@cloudscape-design/components/alert";
import Box from "@cloudscape-design/components/box";
import Button from "@cloudscape-design/components/button";
import Header from "@cloudscape-design/components/header";
import Pagination from "@cloudscape-design/components/pagination";
import SegmentedControl from "@cloudscape-design/components/segmented-control";
import SpaceBetween from "@cloudscape-design/components/space-between";
import Table, { TableProps } from "@cloudscape-design/components/table";
import TextContent from "@cloudscape-design/components/text-content";
import TextFilter from "@cloudscape-design/components/text-filter";
import Grid from "@cloudscape-design/components/grid";
import Modal from "@cloudscape-design/components/modal";
import StatusIndicator from "@cloudscape-design/components/status-indicator";
import {
    fetchApiKeys,
    deleteApiKey,
    fetchUserApiKeys,
    deleteUserApiKey,
    fetchAllowedApiRoutes,
} from "../../services/APIService";
import { isApiRouteAllowed } from "../../common/constants/authRoutes";
import { cacheAllowedApiRoutes } from "../../FedAuth/allowedApiRoutesCache";
import {
    API_KEY_LISTING_PAGE_SIZE,
    USER_API_KEY_MAX_EXPIRATION_DAYS,
} from "../../common/constants/apiKeys";
import CreateApiKey from "./CreateApiKey";
import UpdateApiKey from "./UpdateApiKey";
import { usePageTitle } from "../../hooks/usePageTitle";
import { API_KEYS_ADMIN_NAV_HREF, useActiveNavHref } from "../../layout/activeNavHref";
import { routeDisabledReason } from "../../features/orchestration/permissions/routeDisabledReason";
import { useLatestRequest } from "../../components/compliance/listingFilters";
import { pageReachable, tokenPagerCounts } from "../../components/compliance/listingStates";

export type ApiKeyManagementMode = "admin" | "user"; // pragma: allowlist secret

export type ApiKeyStatus = "Active" | "Inactive" | "Expired"; // pragma: allowlist secret

/**
 * The status shown for an API key, matching how the authorizer treats it: Inactive when isActive is
 * not "true"; otherwise Expired when expiresAt is set and in the past, else Active. A date-only or
 * offset-less expiresAt is read as UTC, and a value that cannot be parsed counts as Expired.
 */
export function apiKeyStatus(
    item: { isActive?: string; expiresAt?: string | null },
    nowMs: number = Date.now()
): ApiKeyStatus {
    if (item.isActive !== "true") return "Inactive";
    if (!item.expiresAt) return "Active";

    let value = item.expiresAt.trim();
    if (/^\d{4}-\d{2}-\d{2}$/.test(value)) {
        value += "T00:00:00Z";
    } else if (/T/.test(value) && !/(Z|[+-]\d{2}:?\d{2})$/.test(value)) {
        value += "Z";
    }
    const expiryMs = Date.parse(value);
    if (Number.isNaN(expiryMs)) return "Expired";
    return nowMs > expiryMs ? "Expired" : "Active";
}

/** The `?mode=` the URL asks for, or null when it names no known mode. */
export function requestedApiKeyMode(search: string): ApiKeyManagementMode | null {
    const value = new URLSearchParams(search).get("mode");
    return value === "admin" || value === "user" ? value : null;
}

/**
 * The mode the page opens in. `?mode=` is a preference, honoured only for a mode the API's
 * allowed-routes listing allowed, so a URL never opens the tenant-wide admin mode for a role the
 * listing does not allow. Otherwise admin when allowed, else the user's own keys.
 */
export function resolveApiKeyMode(
    requested: ApiKeyManagementMode | null,
    adminAllowed: boolean,
    userAllowed: boolean
): ApiKeyManagementMode {
    if (requested === "admin" && adminAllowed) return "admin";
    if (requested === "user" && userAllowed) return "user";
    return adminAllowed ? "admin" : "user";
}

/** Which key actions the allowed-routes listing offers in one mode. */
interface ApiKeyActions {
    create: boolean;
    update: boolean;
    remove: boolean;
}

const NO_API_KEY_ACTIONS: ApiKeyActions = { create: false, update: false, remove: false };

/** The routes each mode's actions call. */
const API_KEY_ROUTES: Record<ApiKeyManagementMode, { list: string; item: string }> = {
    admin: { list: "/auth/api-keys", item: "/auth/api-keys/{apiKeyId}" },
    user: { list: "/auth/user/api-keys", item: "/auth/user/api-keys/{apiKeyId}" },
};

/** The actions the cached allowed-routes listing offers in a mode (unknown counts as refused). */
function allowedApiKeyActions(mode: ApiKeyManagementMode): ApiKeyActions {
    const { list, item } = API_KEY_ROUTES[mode];
    return {
        create: isApiRouteAllowed(list, "POST") === true,
        update: isApiRouteAllowed(item, "PUT") === true,
        remove: isApiRouteAllowed(item, "DELETE") === true,
    };
}

const API_KEY_STATUS_INDICATOR: Record<ApiKeyStatus, "success" | "stopped" | "error"> = {
    Active: "success",
    Inactive: "stopped",
    Expired: "error",
};

export default function ApiKeys() {
    // Matches the page's h1 and the navigation entry that opens it.
    usePageTitle("API Key Management");

    // The profile menu opens ?mode=user and Admin - Auth opens ?mode=admin; both are preferences,
    // validated against the modes the API allowed (resolveApiKeyMode).
    const location = useLocation();
    const navigate = useNavigate();
    const requestedMode = requestedApiKeyMode(location.search);

    // Available modes, resolved asynchronously from the allowed-API-routes
    // list. Admin mode: GET /auth/api-keys allowed. User mode:
    // GET /auth/user/api-keys allowed. The localStorage cache is preferred,
    // but when it is empty/expired (e.g. this page loads before the login
    // flow's fetch completes) the list is fetched directly rather than
    // guessing -- guessing admin for a self-service-only user would render
    // the wrong form and call the wrong API.
    const [modesResolved, setModesResolved] = useState(false);
    const [showAdminMode, setShowAdminMode] = useState(false);
    const [showUserMode, setShowUserMode] = useState(false);
    const showModeToggle = showAdminMode && showUserMode;
    // Set when neither mode could be determined. The page then offers a retry instead of
    // guessing a privilege level.
    const [permissionsUnavailable, setPermissionsUnavailable] = useState(false);
    const [resolveAttempt, setResolveAttempt] = useState(0);
    // Create, Edit and Delete per mode, from the same listing; the API still authorizes each call.
    const [actionsByMode, setActionsByMode] = useState<Record<ApiKeyManagementMode, ApiKeyActions>>(
        { admin: NO_API_KEY_ACTIONS, user: NO_API_KEY_ACTIONS }
    );

    const [mode, setMode] = useState<ApiKeyManagementMode>("admin");
    const [reload, setReload] = useState(false);
    const [loading, setLoading] = useState(true);

    useEffect(() => {
        let cancelled = false;
        const resolveModes = async () => {
            let admin = isApiRouteAllowed("/auth/api-keys", "GET");
            let user = isApiRouteAllowed("/auth/user/api-keys", "GET");
            // Set only when the backend does not serve the allowed-routes listing at all,
            // which is the one case with nothing to gate on.
            let listingAbsent = false;
            if (admin === null || user === null) {
                // Cache unavailable -- fetch the allowed routes directly
                try {
                    const result = await fetchAllowedApiRoutes();
                    if (result[0] === true && result[1]?.routes) {
                        cacheAllowedApiRoutes(result[1]);
                        admin = isApiRouteAllowed("/auth/api-keys", "GET");
                        user = isApiRouteAllowed("/auth/user/api-keys", "GET");
                    } else if (result[2] === 404) {
                        listingAbsent = true;
                    }
                } catch (err) {
                    console.log("Error fetching allowed API routes:", err);
                }
            }
            if (cancelled) return;
            // The gate fails closed: a permission check that could not complete must not open
            // the tenant-wide admin surface, which would render the admin form and call the
            // admin API for a self-service-only user and leave them no way to their own keys.
            // Only an absent listing (404) keeps the historical admin default.
            const undeterminable = !listingAbsent && (admin === null || user === null);
            const adminMode = listingAbsent || admin === true;
            const userMode = user === true;
            setPermissionsUnavailable(undeterminable);
            setShowAdminMode(adminMode);
            setShowUserMode(userMode);
            // With no listing served at all there is nothing to gate on, as for the modes.
            const allActions: ApiKeyActions = { create: true, update: true, remove: true };
            setActionsByMode(
                listingAbsent
                    ? { admin: allActions, user: allActions }
                    : { admin: allowedApiKeyActions("admin"), user: allowedApiKeyActions("user") }
            );
            setMode(resolveApiKeyMode(requestedMode, adminMode, userMode));
            setModesResolved(!undeterminable);
            if (undeterminable) {
                setLoading(false);
            } else {
                setReload(true);
            }
        };
        resolveModes();
        return () => {
            cancelled = true;
        };
        // The listing is resolved once per attempt; a later ?mode= change is applied by the
        // effect below, without resolving the listing again.
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [resolveAttempt]);

    // Follow a later ?mode= change while the page stays mounted (for example the Admin - Auth link
    // followed from the user view), within the allowed modes. The URL is kept on the mode shown, so
    // the profile menu marks API Key Management as the current page on the user view only.
    useEffect(() => {
        if (modesResolved) {
            const resolved = resolveApiKeyMode(requestedMode, showAdminMode, showUserMode);
            setMode(resolved);
            if (requestedMode !== resolved) {
                navigate({ search: `?mode=${resolved}` }, { replace: true });
            }
        }
    }, [requestedMode, modesResolved, showAdminMode, showUserMode, navigate]);

    // Highlight Admin - Auth > "API Keys (all users)" only on the admin view, from the mode resolved
    // against the API listing. The user view is opened from the profile menu and highlights no side
    // link, and nothing is highlighted until the modes are known.
    useActiveNavHref(modesResolved && mode === "admin" ? API_KEYS_ADMIN_NAV_HREF : "");

    const [allItems, setAllItems] = useState<any[]>([]);
    const [selectedItems, setSelectedItems] = useState<any[]>([]);
    const [createOpen, setCreateOpen] = useState(false);
    const [editOpen, setEditOpen] = useState(false);
    const [deleteConfirmOpen, setDeleteConfirmOpen] = useState(false);
    const [deleteInProgress, setDeleteInProgress] = useState(false);
    const [error, setError] = useState<string | null>(null);
    const [filterText, setFilterText] = useState("");
    const [sortingColumn, setSortingColumn] = useState<TableProps.SortingColumn<any> | undefined>(
        undefined
    );
    const [sortingDescending, setSortingDescending] = useState(false);
    const sortingField = sortingColumn?.sortingField;

    // Server-side token paging: tokens[i] is the startingToken that fetches page i
    // (tokens[0] is undefined). hasMore tracks whether the page shown reported a NextToken
    // (the counter's "+"); the pager follows the end of the walk (tokenPagerCounts).
    const [tokens, setTokens] = useState<Record<number, string | undefined>>({});
    const [hasMore, setHasMore] = useState(false);
    const [currentPageIndex, setCurrentPageIndex] = useState(1);
    const [loadedPages, setLoadedPages] = useState(1);
    // Only the latest load sets state: an answer for a mode switched away from is dropped.
    const beginLoad = useLatestRequest();

    const loadPage = useCallback(
        async (pageNumber: number, startingToken: string | undefined) => {
            const isCurrent = beginLoad();
            setLoading(true);
            setError(null);
            setSelectedItems([]);
            try {
                const fetchKeys = mode === "user" ? fetchUserApiKeys : fetchApiKeys;
                const result = await fetchKeys({
                    pageSize: API_KEY_LISTING_PAGE_SIZE,
                    startingToken,
                });
                if (!isCurrent()) return;
                if (result === false || (Array.isArray(result) && result[0] === false)) {
                    const errorMsg = Array.isArray(result) ? result[1] : "Failed to fetch API keys";
                    setError(errorMsg);
                    setAllItems([]);
                    setHasMore(false);
                } else {
                    const items = Array.isArray(result) ? result : result?.Items || [];
                    setAllItems(items);
                    const nextToken = Array.isArray(result) ? undefined : result?.NextToken;
                    setLoadedPages((prev) => Math.max(prev, pageNumber + 1));
                    if (nextToken) {
                        setTokens((prev) => ({ ...prev, [pageNumber + 1]: nextToken }));
                        setHasMore(true);
                    } else {
                        setHasMore(false);
                    }
                }
            } catch (err: any) {
                console.log(err);
                if (!isCurrent()) return;
                setError(err?.message || "Unknown error");
                setAllItems([]);
                setHasMore(false);
            } finally {
                if (isCurrent()) {
                    setLoading(false);
                    setReload(false);
                }
            }
        },
        [mode, beginLoad]
    );

    useEffect(() => {
        if (reload && modesResolved) {
            // A reload always restarts the walk: the tokens held from a previous
            // listing address rows that may no longer be there.
            setTokens({});
            setCurrentPageIndex(1);
            setLoadedPages(1);
            setHasMore(false);
            loadPage(0, undefined);
        }
    }, [reload, modesResolved, loadPage]);

    // Reload when switching between admin and user modes
    useEffect(() => {
        if (modesResolved) {
            setReload(true);
        }
    }, [mode, modesResolved]);

    const handlePageChange = ({ detail }: any) => {
        const newIndex = detail.currentPageIndex;
        if (!pageReachable(tokens, newIndex)) return;
        setCurrentPageIndex(newIndex);
        loadPage(newIndex - 1, tokens[newIndex - 1]);
    };

    const actions = actionsByMode[mode];
    const createDisabledReason = routeDisabledReason(
        !modesResolved,
        false,
        actions.create,
        "Your role does not allow creating API keys."
    );
    const editDisabledReason = routeDisabledReason(
        !modesResolved,
        false,
        actions.update,
        "Your role does not allow editing API keys."
    );
    const deleteDisabledReason = routeDisabledReason(
        !modesResolved,
        false,
        actions.remove,
        "Your role does not allow deleting API keys."
    );

    // Whether the listing spans more than the page shown. Only then are the filter and the
    // column sorting narrower than the whole key set, so only then is it worth saying so.
    const isPaging = hasMore || currentPageIndex > 1;

    const handleDelete = async () => {
        if (selectedItems.length !== 1) return;
        setDeleteInProgress(true);
        try {
            const deleteFn = mode === "user" ? deleteUserApiKey : deleteApiKey;
            const result = await deleteFn({ apiKeyId: selectedItems[0].apiKeyId });
            if (result && result[0] === true) {
                setDeleteConfirmOpen(false);
                setSelectedItems([]);
                setReload(true);
            } else {
                const errorMsg = result && result[1] ? result[1] : "Failed to delete API key";
                setError(errorMsg);
                setDeleteConfirmOpen(false);
            }
        } catch (err: any) {
            console.log(err);
            setError(err?.message || "Failed to delete API key");
            setDeleteConfirmOpen(false);
        } finally {
            setDeleteInProgress(false);
        }
    };

    const filteredItems = filterText
        ? allItems.filter((item: any) => {
              const search = filterText.toLowerCase();
              return (
                  (item.apiKeyName && item.apiKeyName.toLowerCase().includes(search)) ||
                  (item.userId && item.userId.toLowerCase().includes(search)) ||
                  (item.description && item.description.toLowerCase().includes(search))
              );
          })
        : allItems;

    // Sorting orders the page of keys shown; the server pages the list, so a sort does not reach
    // keys on other pages.
    const sortedItems = React.useMemo(() => {
        if (!sortingField) return filteredItems;
        const direction = sortingDescending ? -1 : 1;
        const compare = (a: any, b: any) => {
            const left = a?.[sortingField];
            const right = b?.[sortingField];
            // A key without the field sorts last, whichever way the column is ordered.
            if (left === undefined || left === null || left === "") {
                return right === undefined || right === null || right === "" ? 0 : 1;
            }
            if (right === undefined || right === null || right === "") return -1;
            if (typeof left === "boolean" || typeof right === "boolean") {
                return (Number(left) - Number(right)) * direction;
            }
            return (
                String(left).localeCompare(String(right), undefined, { numeric: true }) * direction
            );
        };
        return [...filteredItems].sort(compare);
    }, [filteredItems, sortingField, sortingDescending]);

    const columnDefinitions = [
        {
            id: "name",
            header: "Name",
            cell: (item: any) => item.apiKeyName || "-",
            sortingField: "apiKeyName",
        },
        {
            id: "apiKeyId",
            header: "Key ID",
            cell: (item: any) => item.apiKeyId || "-",
            sortingField: "apiKeyId",
        },
        {
            id: "description",
            header: "Description",
            cell: (item: any) => (
                <span style={{ whiteSpace: "normal", wordBreak: "break-word" }}>
                    {item.description || "-"}
                </span>
            ),
            sortingField: "description",
        },
        {
            id: "userId",
            header: "User ID",
            cell: (item: any) => item.userId || "-",
            sortingField: "userId",
        },
        {
            id: "createdBy",
            header: "Created By",
            cell: (item: any) => item.createdBy || "-",
            sortingField: "createdBy",
        },
        {
            id: "createdAt",
            header: "Created At",
            cell: (item: any) => {
                if (!item.createdAt) return "-";
                const date = new Date(item.createdAt);
                return date.toLocaleString();
            },
            sortingField: "createdAt",
        },
        {
            id: "expiresAt",
            header: "Expires At",
            cell: (item: any) => {
                if (!item.expiresAt) return "Never";
                const date = new Date(item.expiresAt);
                return date.toLocaleString();
            },
            sortingField: "expiresAt",
        },
        {
            id: "active",
            header: "Active",
            cell: (item: any) => {
                const status = apiKeyStatus(item);
                return (
                    <StatusIndicator type={API_KEY_STATUS_INDICATOR[status]}>
                        {status}
                    </StatusIndicator>
                );
            },
            sortingField: "isActive",
        },
    ];

    // Nothing about the user's access could be established, so no key list and no actions are
    // offered -- only a way to try the permission check again.
    if (permissionsUnavailable) {
        return (
            <Box padding={{ top: "m", horizontal: "l" }}>
                <Grid gridDefinition={[{ colspan: 12 }]}>
                    <div>
                        <TextContent>
                            <h1>API Key Management</h1>
                        </TextContent>
                    </div>
                </Grid>
                <Grid gridDefinition={[{ colspan: 12 }]}>
                    <Alert
                        type="error"
                        statusIconAriaLabel="Error"
                        header="Could not determine your permissions"
                        action={
                            <Button
                                onClick={() => {
                                    setPermissionsUnavailable(false);
                                    setLoading(true);
                                    setResolveAttempt((attempt) => attempt + 1);
                                }}
                                data-testid="retry-resolve-api-key-modes-button"
                            >
                                Retry
                            </Button>
                        }
                    >
                        The permission check for API key management did not complete, so API keys
                        cannot be shown. Retry, or reload the page.
                    </Alert>
                </Grid>
            </Box>
        );
    }

    return (
        <>
            <Box padding={{ top: "m", horizontal: "l" }}>
                <Grid gridDefinition={[{ colspan: 12 }]}>
                    <div>
                        <TextContent>
                            <h1>API Key Management</h1>
                        </TextContent>
                    </div>
                </Grid>
                {showModeToggle && (
                    <Grid gridDefinition={[{ colspan: 12 }]}>
                        <Box padding={{ bottom: "s" }}>
                            <SegmentedControl
                                selectedId={mode}
                                onChange={({ detail }) => {
                                    const selected = detail.selectedId as ApiKeyManagementMode;
                                    setMode(selected);
                                    // Keep the URL in step, so a menu link to the other mode
                                    // still switches the view.
                                    navigate({ search: `?mode=${selected}` }, { replace: true });
                                }}
                                label="API key management mode"
                                options={[
                                    { text: "All Keys (Admin)", id: "admin" },
                                    { text: "My Keys", id: "user" },
                                ]}
                            />
                        </Box>
                    </Grid>
                )}
                <Grid gridDefinition={[{ colspan: 12 }]}>
                    <Table
                        loading={loading}
                        loadingText="Loading API keys..."
                        items={sortedItems}
                        columnDefinitions={columnDefinitions}
                        selectionType="single"
                        selectedItems={selectedItems}
                        onSelectionChange={({ detail }) => setSelectedItems(detail.selectedItems)}
                        sortingColumn={sortingColumn}
                        sortingDescending={sortingDescending}
                        onSortingChange={({ detail }) => {
                            setSortingColumn(detail.sortingColumn);
                            setSortingDescending(!!detail.isDescending);
                        }}
                        pagination={
                            <Pagination
                                currentPageIndex={currentPageIndex}
                                {...tokenPagerCounts(tokens, loadedPages)}
                                onChange={handlePageChange}
                                disabled={loading}
                                ariaLabels={{
                                    nextPageLabel: "Next page of API keys",
                                    previousPageLabel: "Previous page of API keys",
                                    pageLabel: (pageNumber) => `Page ${pageNumber} of API keys`,
                                }}
                            />
                        }
                        filter={
                            <div
                                style={{ display: "inline-flex", alignItems: "center", gap: "8px" }}
                            >
                                <TextFilter
                                    filteringText={filterText}
                                    filteringAriaLabel="Filter API keys"
                                    onChange={({ detail }) => setFilterText(detail.filteringText)}
                                />
                                <Button
                                    iconName="refresh"
                                    variant="icon"
                                    onClick={() => setReload(true)}
                                    loading={loading}
                                    ariaLabel="Refresh data"
                                />
                            </div>
                        }
                        header={
                            <Header
                                counter={
                                    filterText
                                        ? `(${filteredItems.length}/${allItems.length}${
                                              hasMore ? "+" : ""
                                          })`
                                        : `(${allItems.length}${hasMore ? "+" : ""})`
                                }
                                description={
                                    (mode === "user"
                                        ? `Your own API keys. Keys require an expiration date no more than ${USER_API_KEY_MAX_EXPIRATION_DAYS} days from creation.`
                                        : "All API keys across users.") +
                                    (isPaging
                                        ? " More keys than one page holds: the filter and column sorting apply to the page shown."
                                        : "")
                                }
                                actions={
                                    <SpaceBetween direction="horizontal" size="xs">
                                        <Button
                                            disabled={
                                                !!editDisabledReason || selectedItems.length !== 1
                                            }
                                            disabledReason={editDisabledReason}
                                            onClick={() => setEditOpen(true)}
                                        >
                                            Edit
                                        </Button>
                                        <Button
                                            disabled={
                                                !!deleteDisabledReason || selectedItems.length !== 1
                                            }
                                            disabledReason={deleteDisabledReason}
                                            onClick={() => setDeleteConfirmOpen(true)}
                                        >
                                            Delete
                                        </Button>
                                        <Button
                                            variant="primary"
                                            disabled={!!createDisabledReason}
                                            disabledReason={createDisabledReason}
                                            onClick={() => setCreateOpen(true)}
                                            data-testid="create-api-key-button"
                                        >
                                            Create API Key
                                        </Button>
                                    </SpaceBetween>
                                }
                            >
                                {mode === "user" ? "My API Keys" : "API Keys"}
                            </Header>
                        }
                        empty={
                            <Box textAlign="center" color="inherit">
                                <b>No API keys</b>
                                <Box padding={{ bottom: "s" }} variant="p" color="inherit">
                                    No API keys have been created yet.
                                </Box>
                                <Button
                                    disabled={!!createDisabledReason}
                                    disabledReason={createDisabledReason}
                                    onClick={() => setCreateOpen(true)}
                                >
                                    Create API Key
                                </Button>
                            </Box>
                        }
                    />
                </Grid>
                {error && (
                    <Box padding={{ top: "s" }} color="text-status-error">
                        <TextContent>
                            <p>Error: {error}</p>
                        </TextContent>
                    </Box>
                )}
            </Box>

            <CreateApiKey
                open={createOpen}
                setOpen={setCreateOpen}
                setReload={setReload}
                userMode={mode === "user"}
            />

            {selectedItems.length === 1 && (
                <UpdateApiKey
                    open={editOpen}
                    setOpen={setEditOpen}
                    setReload={setReload}
                    apiKey={selectedItems[0]}
                    userMode={mode === "user"}
                />
            )}

            <Modal
                visible={deleteConfirmOpen}
                onDismiss={() => setDeleteConfirmOpen(false)}
                header="Delete API Key"
                footer={
                    <Box float="right">
                        <SpaceBetween direction="horizontal" size="xs">
                            <Button variant="link" onClick={() => setDeleteConfirmOpen(false)}>
                                Cancel
                            </Button>
                            <Button
                                variant="primary"
                                onClick={handleDelete}
                                disabled={deleteInProgress}
                                data-testid="confirm-delete-api-key-button"
                            >
                                {deleteInProgress ? "Deleting..." : "Delete"}
                            </Button>
                        </SpaceBetween>
                    </Box>
                }
            >
                <Box>
                    Are you sure you want to delete the API key{" "}
                    <strong>{selectedItems[0]?.apiKeyName}</strong>? This action cannot be undone.
                </Box>
            </Modal>
        </>
    );
}
