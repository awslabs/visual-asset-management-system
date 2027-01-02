/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React, { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import Alert from "@cloudscape-design/components/alert";
import Box from "@cloudscape-design/components/box";
import Button from "@cloudscape-design/components/button";
import Header from "@cloudscape-design/components/header";
import Link from "@cloudscape-design/components/link";
import Modal from "@cloudscape-design/components/modal";
import ProgressBar from "@cloudscape-design/components/progress-bar";
import SegmentedControl from "@cloudscape-design/components/segmented-control";
import Select, { SelectProps } from "@cloudscape-design/components/select";
import SpaceBetween from "@cloudscape-design/components/space-between";
import StatusIndicator from "@cloudscape-design/components/status-indicator";
import Table, { TableProps } from "@cloudscape-design/components/table";
import TextFilter from "@cloudscape-design/components/text-filter";
import { useNavigate } from "react-router-dom";
import {
    cancelJob,
    fetchJobKinds,
    fetchJobs,
    fetchJobsAllUsers,
    getJobOutputUrl,
} from "../../services/APIService";
import { triggerBrowserDownload } from "../zipDownloads/zipDownloads";
import ListToolbar from "../list/ListToolbar";
import { useAllowedRoutes } from "../../features/orchestration/permissions/useAllowedRoutes";
import { routeDisabledReason } from "../../features/orchestration/permissions/routeDisabledReason";
import Synonyms from "../../synonyms";
import {
    describeStateChanges,
    expiresLabel,
    filterJobs,
    formatJobTime,
    databaseJobsPath,
    filterJobsByScope,
    isTerminalState,
    Job,
    JobScope,
    jobScopeOf,
    SCOPE_LABELS,
    JOB_PAGE_SIZE,
    JOB_ROUTES,
    JOB_STATES,
    jobKindLabel,
    jobOutputsOf,
    outputLabel,
    JobKind,
    jobRefetchInterval,
    mergeJobs,
    progressPercent,
    STATE_INDICATOR,
    stateLabel,
} from "./jobs";

export interface JobsTableProps {
    /** Scope the list to one asset; omitted, the table lists the caller's jobs across assets. */
    databaseId?: string;
    assetId?: string;
    /** False while the surface is hidden (an inactive tab): nothing loads or polls. */
    isActive?: boolean;
    /** Header variant of the table's own header (the page carries the page's h1). */
    headerVariant?: "h1" | "h2";
}

interface Notice {
    type: "success" | "error" | "info";
    text: string;
}

const ALL = "__all__";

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

/** Text that may break between any two characters rather than widen its column. */
const Breakable: React.FC<{ children: React.ReactNode }> = ({ children }) => (
    <span style={{ overflowWrap: "anywhere" }}>{children}</span>
);

const StateCell: React.FC<{ job: Job }> = ({ job }) => {
    const percent = job.state === "RUNNING" ? progressPercent(job.progress) : null;
    return (
        <SpaceBetween size="xxs">
            <StatusIndicator type={STATE_INDICATOR[job.state] ?? "info"} wrapText={false}>
                {stateLabel(job.state)}
            </StatusIndicator>
            {job.cancelRequestedAt && !isTerminalState(job.state) && (
                <Box variant="small" color="text-body-secondary">
                    Cancel requested
                </Box>
            )}
            {percent !== null && (
                <ProgressBar value={percent} ariaLabel={`Progress of job ${job.jobId}`} />
            )}
            {job.stateReason && (
                <Box variant="small" color="text-body-secondary">
                    <Breakable>{job.stateReason}</Breakable>
                </Box>
            )}
        </SpaceBetween>
    );
};

/**
 * The jobs list: the caller's own jobs across assets (the Jobs page) or on one asset (the asset's
 * Jobs tab, which also offers the shared view when the API allows it). Filters by kind and state go
 * to the API; the search covers the rows loaded. An open job's state is polled, and a change is
 * announced to screen readers. Cancel is offered from the API's `capabilities.canCancel` on the
 * row and the role's route listing, and asks for confirmation.
 */
export const JobsTable: React.FC<JobsTableProps> = ({
    databaseId,
    assetId,
    isActive = true,
    headerVariant = "h2",
}) => {
    const navigate = useNavigate();
    const assetScoped = !!(databaseId && assetId);
    // A database alone: the caller's database-level jobs (the contract's database scope level).
    const databaseScoped = !!databaseId && !assetId;
    const scoped = assetScoped || databaseScoped;
    const documentVisible = useDocumentVisible();
    const {
        loading: permissionsLoading,
        failed: permissionsFailed,
        retry: retryPermissions,
        can,
    } = useAllowedRoutes(scoped ? { databaseId, assetId } : undefined);

    const canList = can("GET", JOB_ROUTES.list);
    // The shared view is offered only when the route listing allows it; the API still checks the
    // route, the job constraint and the asset on each call.
    const canListAllUsers = scoped && !permissionsLoading && can("GET", JOB_ROUTES.allUsers);
    const canCancelRoute = can("POST", JOB_ROUTES.cancel);
    const cancelReason = routeDisabledReason(
        permissionsLoading,
        !!permissionsFailed,
        canCancelRoute,
        "Your role does not allow cancelling jobs."
    );

    const outputReason = routeDisabledReason(
        permissionsLoading,
        !!permissionsFailed,
        can("POST", JOB_ROUTES.outputUrl),
        "Your role does not allow downloading job outputs."
    );
    const [busyJob, setBusyJob] = useState<string | null>(null);

    const [scope, setScope] = useState<"mine" | "all">("mine");
    const showAllUsers = canListAllUsers && scope === "all";
    const [kindFilter, setKindFilter] = useState<string>(ALL);
    const [stateFilter, setStateFilter] = useState<string>(ALL);
    // The scope level (asset, database, deployment) narrows the rows loaded on the Jobs page; the
    // API has no such filter, so it covers the pages loaded so far like the search does.
    const [scopeFilter, setScopeFilter] = useState<JobScope | "all">("all");
    const [kinds, setKinds] = useState<JobKind[]>([]);
    const [jobs, setJobs] = useState<Job[]>([]);
    const [nextToken, setNextToken] = useState<string | null>(null);
    const [loading, setLoading] = useState(false);
    const [loadingMore, setLoadingMore] = useState(false);
    const [loaded, setLoaded] = useState(false);
    const [loadError, setLoadError] = useState<string | null>(null);
    const [pollFailures, setPollFailures] = useState(0);
    const [pollError, setPollError] = useState("");
    const [notice, setNotice] = useState<Notice | null>(null);
    const [announcement, setAnnouncement] = useState("");
    const [confirm, setConfirm] = useState<Job | null>(null);
    const [confirming, setConfirming] = useState(false);
    const [filterText, setFilterText] = useState("");
    const mounted = useRef(true);
    useEffect(() => {
        mounted.current = true;
        return () => {
            mounted.current = false;
        };
    }, []);

    // The kinds fill the kind filter. A failed read leaves the filter out; the list still works.
    useEffect(() => {
        if (!isActive || permissionsLoading || !canList) return;
        let current = true;
        fetchJobKinds()
            .then((result: any) => {
                if (current && Array.isArray(result) && result[0] === true) {
                    setKinds(result[1]?.Items ?? []);
                }
            })
            .catch(() => {
                // A failed read leaves the kind filter out.
            });
        return () => {
            current = false;
        };
    }, [isActive, permissionsLoading, canList]);

    // The list the rows, the page token and every answer in flight belong to. When it changes the
    // rows, token and messages go, and an answer sent for the previous list is dropped.
    const listKey = `${showAllUsers ? "all" : "mine"}|${databaseId ?? ""}|${
        assetId ?? ""
    }|${kindFilter}|${stateFilter}`;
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
        (startingToken?: string | null) => {
            const common = {
                kind: kindFilter === ALL ? undefined : kindFilter,
                state: stateFilter === ALL ? undefined : stateFilter,
                pageSize: JOB_PAGE_SIZE,
                startingToken,
            };
            const scope = assetScoped ? { databaseId, assetId } : { databaseId };
            return scoped && showAllUsers
                ? fetchJobsAllUsers({ ...common, ...scope })
                : fetchJobs({ ...common, ...(scoped ? scope : {}) });
        },
        [assetScoped, scoped, showAllUsers, databaseId, assetId, kindFilter, stateFilter]
    );

    const jobsRef = useRef<Job[]>([]);
    useEffect(() => {
        jobsRef.current = jobs;
    }, [jobs]);

    /** Load the first page. `quiet` (a poll) keeps the rows and their later pages on screen. */
    const load = useCallback(
        async (quiet = false) => {
            if (!quiet) setLoading(true);
            const result: any = await fetchPage(null);
            if (!mounted.current || currentListKey.current !== listKey) return;
            if (!quiet) setLoading(false);
            if (!Array.isArray(result) || result[0] !== true) {
                const message = (Array.isArray(result) && result[1]) || "";
                if (!quiet) setLoadError(message || "The jobs could not be loaded.");
                else {
                    setPollError(message);
                    setPollFailures((count) => count + 1);
                }
                return;
            }
            const page = result[1] as { Items: Job[]; NextToken: string | null };
            setLoadError(null);
            setLoaded(true);
            setPollFailures(0);
            if (quiet) {
                const merged = mergeJobs(jobsRef.current, page.Items, {
                    hasMore: !!page.NextToken,
                });
                const changes = describeStateChanges(jobsRef.current, merged, kinds);
                if (changes.length) setAnnouncement(changes.join(" "));
                setJobs(merged);
                if (!page.NextToken) setNextToken(null);
            } else {
                setJobs(page.Items);
                setNextToken(page.NextToken);
            }
        },
        [fetchPage, listKey, kinds]
    );

    useEffect(() => {
        if (!isActive || permissionsLoading || !canList) return;
        load(false);
        // `load` changes with the kinds read; only the list, activity and permissions reload.
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [isActive, permissionsLoading, canList, listKey]);

    const interval = jobRefetchInterval(jobs, isActive && canList, documentVisible);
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
            setNotice({ type: "error", text: result?.[1] || "More jobs could not be loaded." });
            return;
        }
        const page = result[1] as { Items: Job[]; NextToken: string | null };
        setJobs((current) => mergeJobs(current, page.Items));
        setNextToken(page.NextToken);
    };

    // The job behind an open confirm as the latest poll shows it. A job that ended while the dialog
    // was open is not cancelled: the dialog says so and offers no confirm.
    const confirmJob = confirm ? jobs.find((j) => j.jobId === confirm.jobId) ?? confirm : null;
    const endedWhileOpen = !!confirmJob && isTerminalState(confirmJob.state);

    const runCancel = async () => {
        if (!confirm || endedWhileOpen) return;
        setConfirming(true);
        const result: any = await cancelJob({ jobId: confirm.jobId });
        if (!mounted.current) return;
        setConfirming(false);
        const target = confirm;
        setConfirm(null);
        const label = `${jobKindLabel(target.kind, kinds)} job ${target.jobId.slice(-6)}`;
        if (!Array.isArray(result) || result[0] !== true) {
            setNotice({
                type: result?.[2] === 409 ? "info" : "error",
                text:
                    result?.[2] === 409
                        ? `${label} could not be cancelled: it already ended, or it cannot be cancelled.`
                        : `Cancel of ${label} failed: ${
                              result?.[1] || "the request was not accepted."
                          }`,
            });
        } else {
            const updated = result[1] as Job;
            setNotice({
                type: "success",
                text:
                    updated?.state && isTerminalState(updated.state)
                        ? `${label} was cancelled.`
                        : `Cancel of ${label} was requested. It stops when the job confirms.`,
            });
        }
        load(true);
    };

    // Requests a short-lived link for the job's one output and opens it. The link is never shown.
    const downloadOutput = async (job: Job, output: { id: string }) => {
        setBusyJob(job.jobId);
        const result: any = await getJobOutputUrl({ jobId: job.jobId, outputId: output.id });
        if (!mounted.current) return;
        setBusyJob(null);
        if (!Array.isArray(result) || result[0] !== true) {
            setNotice({
                type: "error",
                text: `Download of ${outputLabel(output)} failed: ${
                    result?.[2] === 404
                        ? "the output is not available."
                        : result?.[1] || "the download link could not be created."
                }`,
            });
            return;
        }
        triggerBrowserDownload(result[1].url, outputLabel(output));
    };

    const openDetail = (job: Job) => navigate(`/jobs/${encodeURIComponent(job.jobId)}`);

    const columns: TableProps.ColumnDefinition<Job>[] = [
        {
            id: "createdAt",
            header: "Created",
            cell: (job) => formatJobTime(job.createdAt),
        },
        {
            id: "kind",
            header: "Kind",
            cell: (job) => (
                <SpaceBetween size="xxs">
                    {showAllUsers ? (
                        // The detail page reads GET /jobs/{id}, which answers only the owner, so a row of the
                        // shared view carries no link to it.
                        <span>{jobKindLabel(job.kind, kinds)}</span>
                    ) : (
                        <Link
                            href={`#/jobs/${encodeURIComponent(job.jobId)}`}
                            onFollow={(event) => {
                                event.preventDefault();
                                openDetail(job);
                            }}
                            ariaLabel={`Open details of ${jobKindLabel(job.kind, kinds)} job ${
                                job.jobId
                            }`}
                        >
                            {jobKindLabel(job.kind, kinds)}
                        </Link>
                    )}
                    <Box variant="small" color="text-body-secondary">
                        <Breakable>{`Job ID: ${job.jobId}`}</Breakable>
                    </Box>
                </SpaceBetween>
            ),
        },
        ...(scoped
            ? []
            : [
                  {
                      id: "scope",
                      header: "Scope",
                      cell: (job: Job) => {
                          const level = jobScopeOf(job);
                          return (
                              <SpaceBetween size="xxs">
                                  <span>{SCOPE_LABELS[level]}</span>
                                  {job.databaseId && (
                                      <Link
                                          href={`#${databaseJobsPath(job.databaseId)}`}
                                          onFollow={(event) => {
                                              event.preventDefault();
                                              navigate(databaseJobsPath(job.databaseId as string));
                                          }}
                                          ariaLabel={`Open the jobs of database ${job.databaseId}`}
                                      >
                                          <Breakable>{job.databaseId}</Breakable>
                                      </Link>
                                  )}
                              </SpaceBetween>
                          );
                      },
                  },
              ]),
        ...(scoped
            ? []
            : [
                  {
                      id: "asset",
                      header: Synonyms.Asset,
                      cell: (job: Job) =>
                          job.databaseId && job.assetId ? (
                              <Link
                                  href={`#/databases/${job.databaseId}/assets/${encodeURIComponent(
                                      job.assetId
                                  )}`}
                                  ariaLabel={`Open asset ${job.assetId}`}
                                  onFollow={(event) => {
                                      event.preventDefault();
                                      navigate(
                                          `/databases/${job.databaseId}/assets/${encodeURIComponent(
                                              job.assetId as string
                                          )}`
                                      );
                                  }}
                              >
                                  <Breakable>{job.assetId}</Breakable>
                              </Link>
                          ) : (
                              ""
                          ),
                  },
              ]),
        ...(showAllUsers
            ? [
                  {
                      id: "owner",
                      header: "Requested by",
                      cell: (job: Job) => <Breakable>{job.ownerUserId ?? ""}</Breakable>,
                  },
              ]
            : []),
        { id: "state", header: "Status", cell: (job) => <StateCell job={job} /> },
        { id: "expires", header: "Kept until", cell: (job) => expiresLabel(job.expiresAt) },
        {
            id: "actions",
            header: "Actions",
            cell: (job) => {
                // A succeeded job with one output offers Download (greyed with the reason when the
                // role's route listing denies the link); with several outputs it points to the
                // detail page. The API decides the link again when it is requested.
                const outputs = job.state === "SUCCEEDED" ? jobOutputsOf(job) : [];
                if (outputs.length === 1) {
                    return (
                        <Button
                            iconName="download"
                            variant="inline-icon"
                            onClick={() => downloadOutput(job, outputs[0])}
                            loading={busyJob === job.jobId}
                            disabled={!!outputReason}
                            disabledReason={outputReason}
                            ariaLabel={`Download ${outputLabel(outputs[0])}`}
                        >
                            Download
                        </Button>
                    );
                }
                if (outputs.length > 1 && !showAllUsers) {
                    return (
                        <Link
                            href={`#/jobs/${encodeURIComponent(job.jobId)}`}
                            onFollow={(event) => {
                                event.preventDefault();
                                openDetail(job);
                            }}
                            ariaLabel={`View outputs of ${jobKindLabel(job.kind, kinds)} job ${
                                job.jobId
                            }`}
                        >
                            View outputs
                        </Link>
                    );
                }
                // The API's decision for this row: another user's job and a kind without cancel
                // carry canCancel false, and no control is offered.
                if (job.capabilities?.canCancel !== true || isTerminalState(job.state)) return null;
                return (
                    <Button
                        variant="icon"
                        iconName="close"
                        onClick={() => setConfirm(job)}
                        disabled={!!cancelReason}
                        disabledReason={cancelReason}
                        ariaLabel={`Cancel ${jobKindLabel(job.kind, kinds)} job ${job.jobId}`}
                    />
                );
            },
        },
    ];

    if (!permissionsLoading && permissionsFailed) {
        return (
            <Alert
                type="error"
                statusIconAriaLabel="Error"
                header="Your permissions could not be checked"
                action={<Button onClick={() => retryPermissions()}>Retry</Button>}
            >
                The check for what your role may do did not complete, so the jobs are not shown.
            </Alert>
        );
    }

    if (!permissionsLoading && !canList) {
        return (
            <Alert type="info" statusIconAriaLabel="Info" header="Jobs are not available">
                Your role does not allow listing jobs.
            </Alert>
        );
    }

    const shownJobs = filterJobs(filterJobsByScope(jobs, scopeFilter), filterText, kinds);
    const filtering = filterText.trim() !== "";
    const more = nextToken ? "+" : "";

    const kindOptions: SelectProps.Option[] = [
        { value: ALL, label: "All kinds" },
        ...kinds.map((k) => ({ value: k.kind, label: jobKindLabel(k.kind, kinds) })),
    ];
    const stateOptions: SelectProps.Option[] = [
        { value: ALL, label: "All states" },
        ...JOB_STATES.map((s) => ({ value: s, label: stateLabel(s) })),
    ];
    const scopeOptions: SelectProps.Option[] = [
        { value: "all", label: "All scopes" },
        { value: "asset", label: `${Synonyms.Asset} jobs` },
        { value: "database", label: `${Synonyms.Database} jobs` },
        { value: "none", label: "Deployment-level jobs" },
    ];
    const selected = (options: SelectProps.Option[], value: string) =>
        options.find((o) => o.value === value) ?? options[0];

    return (
        <SpaceBetween size="m">
            {/* Announces a job's change of state to screen readers; nothing on first load. */}
            <div
                role="status"
                aria-live="polite"
                data-testid="jobs-live-region"
                style={{
                    position: "absolute",
                    width: 1,
                    height: 1,
                    overflow: "hidden",
                    clip: "rect(0 0 0 0)",
                    whiteSpace: "nowrap",
                }}
            >
                {announcement}
            </div>
            {notice && (
                <Alert
                    type={notice.type}
                    dismissible
                    onDismiss={() => setNotice(null)}
                    dismissAriaLabel="Dismiss message"
                    statusIconAriaLabel={notice.type}
                >
                    {notice.text}
                </Alert>
            )}
            {pollFailures >= 2 && !loadError && (
                <Alert
                    type="warning"
                    statusIconAriaLabel="Warning"
                    header="Could not refresh the jobs"
                    action={<Button onClick={() => load(true)}>Retry</Button>}
                >
                    {`${
                        pollError ? `${pollError.replace(/\.$/, "")}. ` : ""
                    }The list shows the last answer and keeps trying.`}
                </Alert>
            )}
            {loadError && (
                <Alert
                    type="error"
                    statusIconAriaLabel="Error"
                    header="The jobs could not be loaded"
                    action={<Button onClick={() => load(false)}>Retry</Button>}
                >
                    {loadError}
                </Alert>
            )}
            <Table
                trackBy="jobId"
                items={shownJobs}
                columnDefinitions={columns}
                loading={loading || permissionsLoading || (!loaded && !loadError && isActive)}
                loadingText="Loading jobs"
                wrapLines
                variant={scoped ? "embedded" : "container"}
                filter={
                    <ListToolbar
                        search={
                            <TextFilter
                                filteringText={filterText}
                                filteringPlaceholder="Find by job ID, kind or status"
                                filteringAriaLabel="Search jobs"
                                filteringClearAriaLabel="Clear search text"
                                onChange={({ detail }) => setFilterText(detail.filteringText)}
                                countText={
                                    filtering
                                        ? `${shownJobs.length} ${
                                              shownJobs.length === 1 ? "match" : "matches"
                                          }`
                                        : undefined
                                }
                            />
                        }
                        onRefresh={() => load(false)}
                        refreshing={loading}
                        refreshLabel="Refresh jobs"
                        filters={
                            <>
                                {kinds.length > 0 && (
                                    <Select
                                        selectedOption={selected(kindOptions, kindFilter)}
                                        options={kindOptions}
                                        onChange={({ detail }) =>
                                            setKindFilter(detail.selectedOption.value ?? ALL)
                                        }
                                        ariaLabel="Filter jobs by kind"
                                    />
                                )}
                                {!scoped && (
                                    <Select
                                        selectedOption={selected(scopeOptions, scopeFilter)}
                                        options={scopeOptions}
                                        onChange={({ detail }) =>
                                            setScopeFilter(
                                                (detail.selectedOption.value ?? "all") as
                                                    | JobScope
                                                    | "all"
                                            )
                                        }
                                        ariaLabel="Filter jobs by scope"
                                    />
                                )}
                                <Select
                                    selectedOption={selected(stateOptions, stateFilter)}
                                    options={stateOptions}
                                    onChange={({ detail }) =>
                                        setStateFilter(detail.selectedOption.value ?? ALL)
                                    }
                                    ariaLabel="Filter jobs by status"
                                />
                                {canListAllUsers && (
                                    <SegmentedControl
                                        selectedId={scope}
                                        label="Whose jobs to show"
                                        onChange={({ detail }) =>
                                            setScope(detail.selectedId === "all" ? "all" : "mine")
                                        }
                                        options={[
                                            { id: "mine", text: "My jobs" },
                                            { id: "all", text: "Show all users" },
                                        ]}
                                    />
                                )}
                            </>
                        }
                    />
                }
                header={
                    <Header
                        variant={headerVariant}
                        counter={
                            !loaded
                                ? undefined
                                : filtering
                                ? `(${shownJobs.length}/${jobs.length}${more})`
                                : `(${jobs.length}${more})`
                        }
                        description={
                            (showAllUsers
                                ? `Jobs every user started for this ${
                                      assetScoped ? Synonyms.asset : Synonyms.database
                                  }. Only the owner can cancel a job.`
                                : databaseScoped
                                ? `Jobs you started for this ${Synonyms.database} as a whole. Jobs on its ${Synonyms.assets} are on each ${Synonyms.asset}'s Jobs tab.`
                                : assetScoped
                                ? `Jobs you started for this ${Synonyms.asset}.`
                                : `Jobs you started across all ${Synonyms.assets}.`) +
                            (nextToken
                                ? " The search covers the jobs loaded so far; Load more adds older jobs."
                                : "")
                        }
                    >
                        Jobs
                    </Header>
                }
                empty={
                    (filtering || scopeFilter !== "all") && jobs.length > 0 ? (
                        <Box textAlign="center" color="inherit" padding="m">
                            <b>No matching jobs</b>
                            <Box variant="p" color="inherit">
                                {filterText.trim()
                                    ? `No loaded job matches "${filterText.trim()}".`
                                    : "No loaded job has the chosen scope."}
                            </Box>
                            {filterText.trim() && (
                                <Button onClick={() => setFilterText("")}>Clear search</Button>
                            )}
                            {scopeFilter !== "all" && (
                                <Button onClick={() => setScopeFilter("all")}>Clear scope</Button>
                            )}
                        </Box>
                    ) : nextToken ? (
                        <Box textAlign="center" color="inherit" padding="m">
                            <b>No jobs on the pages loaded so far</b>
                            <Box variant="p" color="inherit">
                                Choose Load more to keep looking.
                            </Box>
                        </Box>
                    ) : (
                        <Box textAlign="center" color="inherit" padding="m">
                            <b>No jobs</b>
                            <Box variant="p" color="inherit">
                                {kindFilter !== ALL || stateFilter !== ALL
                                    ? "No job matches the filters."
                                    : "Jobs you start appear here."}
                            </Box>
                        </Box>
                    )
                }
                footer={
                    nextToken ? (
                        <Box textAlign="center">
                            <Button onClick={loadMore} loading={loadingMore}>
                                Load more
                            </Button>
                        </Box>
                    ) : undefined
                }
            />
            <Modal
                visible={!!confirm}
                onDismiss={() => {
                    if (!confirming) setConfirm(null);
                }}
                closeAriaLabel="Close modal"
                header="Cancel job"
                footer={
                    <Box float="right">
                        <SpaceBetween direction="horizontal" size="xs">
                            <Button
                                variant="link"
                                onClick={() => setConfirm(null)}
                                disabled={confirming}
                            >
                                {endedWhileOpen ? "Close" : "Keep it"}
                            </Button>
                            <Button
                                variant="primary"
                                onClick={runCancel}
                                loading={confirming}
                                disabled={endedWhileOpen}
                            >
                                Cancel job
                            </Button>
                        </SpaceBetween>
                    </Box>
                }
            >
                <SpaceBetween size="s">
                    {confirm && !endedWhileOpen && (
                        <Box variant="p">
                            {`Stop ${jobKindLabel(confirm.kind, kinds)} job ${
                                confirm.jobId
                            }? Work already done may be discarded.`}
                        </Box>
                    )}
                    <div role="status" aria-live="polite">
                        {endedWhileOpen && confirmJob && (
                            <Alert type="info" statusIconAriaLabel="Info" header="This job ended">
                                {`It ended (${stateLabel(
                                    confirmJob.state
                                )}) before it was cancelled. Nothing was cancelled.`}
                            </Alert>
                        )}
                    </div>
                </SpaceBetween>
            </Modal>
        </SpaceBetween>
    );
};

export default JobsTable;
