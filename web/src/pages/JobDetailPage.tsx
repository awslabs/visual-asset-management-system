/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React, { useCallback, useEffect, useRef, useState } from "react";
import Alert from "@cloudscape-design/components/alert";
import BreadcrumbGroup from "@cloudscape-design/components/breadcrumb-group";
import Box from "@cloudscape-design/components/box";
import Button from "@cloudscape-design/components/button";
import ColumnLayout from "@cloudscape-design/components/column-layout";
import Container from "@cloudscape-design/components/container";
import ExpandableSection from "@cloudscape-design/components/expandable-section";
import Header from "@cloudscape-design/components/header";
import Link from "@cloudscape-design/components/link";
import Modal from "@cloudscape-design/components/modal";
import ProgressBar from "@cloudscape-design/components/progress-bar";
import SpaceBetween from "@cloudscape-design/components/space-between";
import StatusIndicator from "@cloudscape-design/components/status-indicator";
import { useNavigate, useParams } from "react-router-dom";
import { cancelJob, fetchJob, fetchJobKinds, getJobOutputUrl } from "../services/APIService";
import { triggerBrowserDownload } from "../components/zipDownloads/zipDownloads";
import { useAllowedRoutes } from "../features/orchestration/permissions/useAllowedRoutes";
import { routeDisabledReason } from "../features/orchestration/permissions/routeDisabledReason";
import {
    formatJobTime,
    formatJobValue,
    humanizeKey,
    isTerminalState,
    Job,
    JOB_POLL_INTERVAL_MS,
    JOB_ROUTES,
    databaseJobsPath,
    jobOutputsOf,
    jobScopeOf,
    outputLabel,
    SCOPE_LABELS,
    JOBS_PAGE_TITLE,
    jobKindLabel,
    JobKind,
    paramLabel,
    progressPercent,
    STATE_INDICATOR,
    stateLabel,
} from "../components/jobs/jobs";
import Synonyms from "../synonyms";
import { usePageTitle } from "../hooks/usePageTitle";

const Field: React.FC<{ label: string; children: React.ReactNode }> = ({ label, children }) => (
    <div>
        <Box variant="awsui-key-label">{label}</Box>
        <div style={{ overflowWrap: "anywhere" }}>{children || "-"}</div>
    </div>
);

const JobValue: React.FC<{ value: unknown }> = ({ value }) => {
    const { text, raw } = formatJobValue(value);
    if (!raw) return <>{text}</>;
    return (
        <>
            <div>{text}</div>
            <ExpandableSection headerText="Raw JSON" variant="footer">
                <pre style={{ margin: 0, whiteSpace: "pre-wrap" }}>{raw}</pre>
            </ExpandableSection>
        </>
    );
};

const KeyValues: React.FC<{
    values: Record<string, unknown>;
    label: (key: string) => string;
}> = ({ values, label }) => {
    const entries = Object.entries(values);
    if (entries.length === 0) return <Box color="text-body-secondary">None</Box>;
    return (
        <ColumnLayout columns={2} variant="text-grid">
            {entries.map(([key, value]) => (
                <Field key={key} label={label(key)}>
                    <JobValue value={value} />
                </Field>
            ))}
        </ColumnLayout>
    );
};

/**
 * One job (#/jobs/:jobId): its status, times, asset, parameters and progress. It reads only the
 * caller's own job (another user's job answers not found). Cancel is offered from the API's
 * `capabilities.canCancel` and the role's route listing, asks for confirmation, and the page
 * follows an open job until it ends.
 */
const JobDetailPage: React.FC = () => {
    const { jobId = "" } = useParams<{ jobId: string }>();
    const navigate = useNavigate();
    usePageTitle(JOBS_PAGE_TITLE, jobId);
    const { loading: permissionsLoading, failed, can } = useAllowedRoutes();
    const [job, setJob] = useState<Job | null>(null);
    const [kinds, setKinds] = useState<JobKind[]>([]);
    const [error, setError] = useState<{ message: string; status?: number } | null>(null);
    const [loading, setLoading] = useState(true);
    const [notice, setNotice] = useState<{
        type: "success" | "info" | "error";
        text: string;
    } | null>(null);
    const [announcement, setAnnouncement] = useState("");
    const [busyOutput, setBusyOutput] = useState<string | null>(null);
    const [confirm, setConfirm] = useState(false);
    const [confirming, setConfirming] = useState(false);
    const mounted = useRef(true);
    const lastState = useRef<string | null>(null);
    useEffect(() => {
        mounted.current = true;
        return () => {
            mounted.current = false;
        };
    }, []);

    const load = useCallback(
        async (quiet = false) => {
            if (!quiet) setLoading(true);
            const result: any = await fetchJob({ jobId });
            if (!mounted.current) return;
            setLoading(false);
            if (!Array.isArray(result) || result[0] !== true) {
                // A poll that fails keeps the last answer on screen.
                if (!quiet || result?.[2] === 404) {
                    setError({
                        message: result?.[1] || "The job could not be loaded.",
                        status: result?.[2],
                    });
                }
                return;
            }
            const fresh = result[1] as Job;
            setError(null);
            if (lastState.current !== null && lastState.current !== fresh.state) {
                setAnnouncement(`The job is now ${stateLabel(fresh.state)}.`);
            }
            lastState.current = fresh.state;
            setJob(fresh);
        },
        [jobId]
    );

    useEffect(() => {
        lastState.current = null;
        setJob(null);
        load(false);
    }, [load]);

    useEffect(() => {
        fetchJobKinds().then((result: any) => {
            if (mounted.current && Array.isArray(result) && result[0] === true) {
                setKinds(result[1]?.Items ?? []);
            }
        });
    }, []);

    const open = !!job && !isTerminalState(job.state);
    useEffect(() => {
        if (!open) return;
        const timer = setTimeout(() => load(true), JOB_POLL_INTERVAL_MS);
        return () => clearTimeout(timer);
    }, [open, job, load]);

    const cancelReason = routeDisabledReason(
        permissionsLoading,
        !!failed,
        can("POST", JOB_ROUTES.cancel),
        "Your role does not allow cancelling jobs."
    );
    const outputReason = routeDisabledReason(
        permissionsLoading,
        !!failed,
        can("POST", JOB_ROUTES.outputUrl),
        "Your role does not allow downloading job outputs."
    );
    const outputs = job ? jobOutputsOf(job) : [];
    const kind = kinds.find((k) => k.kind === job?.kind);
    const kindLabel = job ? jobKindLabel(job.kind, kinds) : "";

    // Requests a short-lived link for one output and opens it. The link is never shown or logged. A
    // refusal is shown and announced; the API's answer carries no reason beyond its generic text.
    const downloadOutput = async (output: { id: string }) => {
        if (!job) return;
        setBusyOutput(output.id);
        setNotice(null);
        const result: any = await getJobOutputUrl({ jobId: job.jobId, outputId: output.id });
        if (!mounted.current) return;
        setBusyOutput(null);
        if (!Array.isArray(result) || result[0] !== true) {
            const text = `Download of ${outputLabel(output)} failed: ${
                result?.[2] === 404
                    ? "the output is not available."
                    : result?.[1] || "the download link could not be created."
            }`;
            setNotice({ type: "error", text });
            setAnnouncement(text);
            return;
        }
        triggerBrowserDownload(result[1].url, outputLabel(output));
        setAnnouncement(`Download of ${outputLabel(output)} started.`);
    };

    const runCancel = async () => {
        if (!job) return;
        setConfirming(true);
        const result: any = await cancelJob({ jobId: job.jobId });
        if (!mounted.current) return;
        setConfirming(false);
        setConfirm(false);
        if (!Array.isArray(result) || result[0] !== true) {
            setNotice({
                type: result?.[2] === 409 ? "info" : "error",
                text:
                    result?.[2] === 409
                        ? "The job could not be cancelled: it already ended, or it cannot be cancelled."
                        : `Cancel failed: ${result?.[1] || "the request was not accepted."}`,
            });
        } else {
            setNotice({
                type: "success",
                text: isTerminalState(result[1]?.state)
                    ? "The job was cancelled."
                    : "Cancel was requested. The job stops when it confirms.",
            });
        }
        load(true);
    };

    const crumbs = (
        <BreadcrumbGroup
            items={[
                { text: JOBS_PAGE_TITLE, href: "#/jobs/" },
                { text: jobId, href: "#" },
            ]}
            onFollow={(event) => {
                event.preventDefault();
                if (event.detail.href === "#/jobs/") navigate("/jobs");
            }}
        />
    );

    return (
        <Box padding={{ top: "m", horizontal: "l" }}>
            <SpaceBetween size="m">
                {crumbs}
                <div role="status" aria-live="polite" data-testid="job-live-region">
                    {announcement}
                </div>
                {error && (
                    <Alert
                        type={error.status === 404 ? "info" : "error"}
                        statusIconAriaLabel={error.status === 404 ? "Info" : "Error"}
                        header={
                            error.status === 404 ? "Job not found" : "The job could not be loaded"
                        }
                        action={
                            error.status === 404 ? (
                                <Button onClick={() => navigate("/jobs")}>Back to jobs</Button>
                            ) : (
                                <Button onClick={() => load(false)}>Retry</Button>
                            )
                        }
                    >
                        {error.status === 404
                            ? "This job does not exist, has expired, or is not yours."
                            : error.message}
                    </Alert>
                )}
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
                {loading && !job && !error && <Box>Loading the job...</Box>}
                {job && (
                    <Container
                        header={
                            <Header
                                variant="h1"
                                description={`Job ID: ${job.jobId}`}
                                actions={
                                    job.capabilities?.canCancel === true && open ? (
                                        <Button
                                            onClick={() => setConfirm(true)}
                                            disabled={!!cancelReason}
                                            disabledReason={cancelReason}
                                        >
                                            Cancel job
                                        </Button>
                                    ) : undefined
                                }
                            >
                                {kindLabel}
                            </Header>
                        }
                    >
                        <SpaceBetween size="l">
                            <ColumnLayout columns={3} variant="text-grid">
                                <Field label="Status">
                                    <StatusIndicator type={STATE_INDICATOR[job.state] ?? "info"}>
                                        {stateLabel(job.state)}
                                    </StatusIndicator>
                                    {job.cancelRequestedAt && open ? (
                                        <Box variant="small" color="text-body-secondary">
                                            Cancel requested {formatJobTime(job.cancelRequestedAt)}
                                        </Box>
                                    ) : null}
                                </Field>
                                <Field label="Status reason">{job.stateReason ?? ""}</Field>
                                <Field label="Kind">{`${job.kind}${
                                    job.kindVersion ? ` (version ${job.kindVersion})` : ""
                                }`}</Field>
                                <Field label="Created">{formatJobTime(job.createdAt)}</Field>
                                <Field label="Updated">{formatJobTime(job.updatedAt)}</Field>
                                <Field label="Ended">{formatJobTime(job.endedAt)}</Field>
                                <Field label="Kept until">{formatJobTime(job.expiresAt)}</Field>
                                <Field label="Scope">{SCOPE_LABELS[jobScopeOf(job)]}</Field>
                                <Field label={Synonyms.Database}>
                                    {job.databaseId ? (
                                        <Link
                                            href={`#${databaseJobsPath(job.databaseId)}`}
                                            onFollow={(event) => {
                                                event.preventDefault();
                                                navigate(
                                                    databaseJobsPath(job.databaseId as string)
                                                );
                                            }}
                                        >
                                            {job.databaseId}
                                        </Link>
                                    ) : (
                                        ""
                                    )}
                                </Field>
                                <Field label={Synonyms.Asset}>
                                    {job.databaseId && job.assetId ? (
                                        <Link
                                            href={`#/databases/${
                                                job.databaseId
                                            }/assets/${encodeURIComponent(job.assetId)}`}
                                            onFollow={(event) => {
                                                event.preventDefault();
                                                navigate(
                                                    `/databases/${
                                                        job.databaseId
                                                    }/assets/${encodeURIComponent(
                                                        job.assetId as string
                                                    )}`
                                                );
                                            }}
                                        >
                                            {job.assetId}
                                        </Link>
                                    ) : (
                                        ""
                                    )}
                                </Field>
                            </ColumnLayout>
                            {open && progressPercent(job.progress) !== null && (
                                <ProgressBar
                                    value={progressPercent(job.progress) as number}
                                    label="Progress"
                                />
                            )}
                            <div>
                                <Header variant="h3">Parameters</Header>
                                <KeyValues
                                    values={job.params ?? {}}
                                    label={(key) => paramLabel(kind, key)}
                                />
                            </div>
                            <div>
                                <Header variant="h3">Progress</Header>
                                <KeyValues values={job.progress ?? {}} label={humanizeKey} />
                            </div>
                            <div>
                                <Header variant="h3">Outputs</Header>
                                {outputs.length === 0 ? (
                                    <Box color="text-body-secondary">None</Box>
                                ) : (
                                    <SpaceBetween size="xs">
                                        {outputs.map((output) => (
                                            <SpaceBetween
                                                key={output.id}
                                                direction="horizontal"
                                                size="s"
                                                alignItems="center"
                                            >
                                                <span style={{ overflowWrap: "anywhere" }}>
                                                    {outputLabel(output)}
                                                </span>
                                                <Button
                                                    iconName="download"
                                                    onClick={() => downloadOutput(output)}
                                                    loading={busyOutput === output.id}
                                                    disabled={!!outputReason}
                                                    disabledReason={outputReason}
                                                    ariaLabel={`Download ${outputLabel(output)}`}
                                                >
                                                    Download
                                                </Button>
                                            </SpaceBetween>
                                        ))}
                                    </SpaceBetween>
                                )}
                            </div>
                        </SpaceBetween>
                    </Container>
                )}
            </SpaceBetween>
            {confirm && (
                <Modal
                    visible={confirm}
                    onDismiss={() => {
                        if (!confirming) setConfirm(false);
                    }}
                    closeAriaLabel="Close modal"
                    header="Cancel job"
                    footer={
                        <Box float="right">
                            <SpaceBetween direction="horizontal" size="xs">
                                <Button
                                    variant="link"
                                    onClick={() => setConfirm(false)}
                                    disabled={confirming}
                                >
                                    {job && isTerminalState(job.state) ? "Close" : "Keep it"}
                                </Button>
                                <Button
                                    variant="primary"
                                    onClick={runCancel}
                                    loading={confirming}
                                    disabled={!job || isTerminalState(job.state)}
                                >
                                    Cancel job
                                </Button>
                            </SpaceBetween>
                        </Box>
                    }
                >
                    {job && isTerminalState(job.state)
                        ? `This job ended (${stateLabel(
                              job.state
                          )}) before it was cancelled. Nothing was cancelled.`
                        : `Stop ${kindLabel} job ${jobId}? Work already done may be discarded.`}
                </Modal>
            )}
            <div style={{ paddingBottom: "20px" }} />
        </Box>
    );
};

export default JobDetailPage;
