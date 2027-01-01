/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React, { useCallback, useEffect, useRef, useState } from "react";
import Alert from "@cloudscape-design/components/alert";
import Box from "@cloudscape-design/components/box";
import Button from "@cloudscape-design/components/button";
import ColumnLayout from "@cloudscape-design/components/column-layout";
import Container from "@cloudscape-design/components/container";
import Form from "@cloudscape-design/components/form";
import FormField from "@cloudscape-design/components/form-field";
import Header from "@cloudscape-design/components/header";
import Input from "@cloudscape-design/components/input";
import Modal from "@cloudscape-design/components/modal";
import Multiselect from "@cloudscape-design/components/multiselect";
import Select, { type SelectProps } from "@cloudscape-design/components/select";
import SpaceBetween from "@cloudscape-design/components/space-between";
import StatusIndicator, {
    type StatusIndicatorProps,
} from "@cloudscape-design/components/status-indicator";
import Table from "@cloudscape-design/components/table";
import Synonyms from "../../synonyms";
import {
    useBucketDisconnected,
    BUCKET_DISCONNECTED_REASON,
} from "../../context/BucketDisconnectedContext";
import { useAllowedRoutes } from "../../features/orchestration/permissions/useAllowedRoutes";
import { routeDisabledReason } from "../../features/orchestration/permissions/routeDisabledReason";
import { useToast } from "../../features/orchestration/components/ToastProvider";
import {
    cancelRos2Job,
    getRos2Job,
    listAssetBagFiles,
    listRos2Jobs,
    promoteRos2Job,
    startRos2Job,
    type DataCatalogApiFailure,
    type Ros2Job,
    type Ros2JobOutput,
    type Ros2JobStartBody,
    type Ros2PromoteSkip,
} from "./api/assetDataCatalogAPIService";
import RefreshFailedLine from "./RefreshFailedLine";
import { getJobOutputUrl } from "../../services/APIService";
import { triggerBrowserDownload } from "../../components/zipDownloads/zipDownloads";
import {
    DATA_CATALOG_API_ROUTES,
    ROS2_ACTIVE_STATES,
    ROS2_CANCEL_DENIED_MESSAGE,
    ROS2_DOWNLOAD_DENIED_MESSAGE,
    ROS2_JOBS_DENIED_MESSAGE,
    ROS2_JOBS_EMPTY_TEXT,
    ROS2_JOB_KINDS,
    ROS2_JOB_POLL_MS,
    ROS2_JOB_POLL_WINDOW_MS,
    ROS2_NO_KIND_MESSAGE,
    ROS2_OUTPUTS_PAGE_SIZE,
    ROS2_PROMOTABLE_STATES,
    ROS2_PROMOTE_DENIED_MESSAGE,
    ROS2_PROMOTE_MAX_BATCHES,
    ROS2_PROMOTE_OUTCOME_UNKNOWN_MESSAGE,
    ROS2_START_DENIED_MESSAGE,
    ROS2_START_OUTCOME_UNKNOWN_MESSAGE,
    enabledRos2JobKinds,
    isRos2BagPath,
    type Ros2JobKind,
} from "./constants";

const STATE_TEXT: Record<string, { type: StatusIndicatorProps.Type; text: string }> = {
    submitted: { type: "pending", text: "Submitted" },
    running: { type: "in-progress", text: "Running" },
    succeeded: { type: "success", text: "Succeeded" },
    capped: { type: "warning", text: "Capped" },
    failed: { type: "error", text: "Failed" },
    cancelled: { type: "stopped", text: "Cancelled" },
};

const KIND_LABEL: Record<string, string> = Object.fromEntries(
    ROS2_JOB_KINDS.map((k) => [k.kind, k.label])
);

const OPERATIONS: SelectProps.Option[] = [
    { value: "convert", label: "Convert to MCAP" },
    { value: "split", label: "Split" },
    { value: "merge", label: "Merge" },
];

export const NOT_A_BAG_HINT = "A job reads an MCAP or ROS 2 bag: .mcap, .db3 or .db3.zstd.";
export const CATALOG_BAG_HINT =
    "A file under .vams-catalog/ is a job output or a catalog file. Choose a bag of the asset.";
export const EMPTY_SEGMENT_HINT = "The path has an empty segment (//). Check the bag's path.";
/** Shown for a cancel or a copy the API answers 404 for a job the list shows: the job is another user's. */
export const NOT_YOUR_JOB_TEXT =
    "Only the user who started this job, or a user who may also update this asset, can cancel it or copy its outputs.";
export const MERGE_COUNT_HINT = "Choose 1 to 15 other bags of this asset to merge.";
/** How many copied file names the result names before it says "and N more". */
export const PROMOTE_NAMES_SHOWN = 3;

/** The result line of a finished copy: the count, the folder, a few names and the skip count. */
export function promoteDoneText(
    copiedKeys: string[],
    folder: string,
    skippedCount: number
): string {
    const count = copiedKeys.length;
    const shown = copiedKeys.slice(0, PROMOTE_NAMES_SHOWN).join(", ");
    const more = count > PROMOTE_NAMES_SHOWN ? ` and ${count - PROMOTE_NAMES_SHOWN} more` : "";
    const names = count > 0 ? `: ${shown}${more}` : "";
    const skipped = skippedCount ? `; ${skippedCount} skipped` : "";
    return `Copied ${count} file${count === 1 ? "" : "s"} to ${folder}${names}${skipped}.`;
}

export const PROMOTE_STOPPED_TEXT =
    "The copy stopped after the most batches one run sends. Copy again to continue.";

const isActiveState = (state: string) => (ROS2_ACTIVE_STATES as readonly string[]).includes(state);
const isPromotable = (state: string) =>
    (ROS2_PROMOTABLE_STATES as readonly string[]).includes(state);

/** A byte count in words (B, KiB, MiB, GiB). */
export function formatBytes(bytes?: number): string {
    if (bytes === undefined || bytes === null || !Number.isFinite(bytes)) return "-";
    const units = ["B", "KiB", "MiB", "GiB", "TiB"];
    let value = bytes;
    let unit = 0;
    while (value >= 1024 && unit < units.length - 1) {
        value /= 1024;
        unit += 1;
    }
    return unit === 0 ? `${value} B` : `${value.toFixed(1)} ${units[unit]}`;
}

/** A report value as text: JSON for an object, never markup. Cut at 2,000 characters. */
export function reportValueText(value: unknown): string {
    let text: string;
    if (typeof value === "string") text = value;
    else {
        try {
            text = JSON.stringify(value) ?? String(value);
        } catch {
            text = String(value);
        }
    }
    return text.length > 2000 ? `${text.slice(0, 2000)}…` : text;
}

/**
 * A copy folder as the promote route takes it: one leading and one trailing "/" ("a/b" and "/a/b" become "/a/b/"),
 * or "" for none (the folder beside the bag). The route checks the rest (no "..", not under .vams-catalog/).
 */
export function folderPathOf(raw: string): string {
    const trimmed = raw.trim();
    if (!trimmed) return "";
    return `${trimmed.startsWith("/") ? "" : "/"}${trimmed}${trimmed.endsWith("/") ? "" : "/"}`;
}

/** The comma-separated items of a field, trimmed, empty ones dropped. */
const splitList = (raw: string): string[] =>
    raw
        .split(",")
        .map((part) => part.trim())
        .filter((part) => part.length > 0);

/** The text of a failed call: the API's own sentence, or the outcome-unknown sentence for no reply. */
function failureText(failure: DataCatalogApiFailure, unknownText: string): string {
    return failure.unanswered ? unknownText : failure.message;
}

interface StartForm {
    kind: Ros2JobKind | "";
    bag: string;
    topics: string;
    operation: string;
    segmentSeconds: string;
    /** The other bags of a merge, as paths in the asset. */
    mergeWith: string[];
}

const EMPTY_FORM: StartForm = {
    kind: "",
    bag: "",
    topics: "",
    operation: "convert",
    segmentSeconds: "",
    mergeWith: [],
};

/**
 * A bag path as the API takes it: one leading "/" (a typed path without it gets one), or the sentence that says
 * what is wrong. The API resolves the path and refuses one that is not a file of the asset.
 */
export function bagPathOf(raw: string): { path: string } | { error: string } {
    const trimmed = raw.trim();
    if (!trimmed) return { error: "Choose the bag." };
    const path = trimmed.startsWith("/") ? trimmed : `/${trimmed}`;
    if (path.includes("//")) return { error: EMPTY_SEGMENT_HINT };
    if (path.toLowerCase().startsWith("/.vams-catalog/")) return { error: CATALOG_BAG_HINT };
    if (!isRos2BagPath(path)) return { error: NOT_A_BAG_HINT };
    return { path };
}

/** The start request body of the form, or the sentence that says what to fix. */
export function startBodyOf(form: StartForm): Ros2JobStartBody | string {
    if (!form.kind) return "Choose a kind of job.";
    const checked = bagPathOf(form.bag);
    if ("error" in checked) return checked.error;
    const bag = checked.path;
    const params: Record<string, unknown> = {};
    const topics = splitList(form.topics);
    if (topics.length > 0) params.topics = topics;
    if (form.kind === "conversion") {
        params.operation = form.operation;
        if (form.operation === "split") {
            const seconds = Number(form.segmentSeconds);
            if (!Number.isInteger(seconds) || seconds < 1 || seconds > 86400) {
                return "Enter the segment length in whole seconds, 1 to 86,400.";
            }
            params.segmentSeconds = seconds;
        }
        if (form.operation === "merge") {
            const others: string[] = [];
            for (const raw of form.mergeWith) {
                const other = bagPathOf(raw);
                if ("error" in other) return other.error;
                if (other.path === bag) return "A bag cannot be merged with itself.";
                if (!others.includes(other.path)) others.push(other.path);
            }
            if (others.length < 1 || others.length > 15) return MERGE_COUNT_HINT;
            params.mergeWith = others.map((relativeFileKey) => ({ relativeFileKey }));
        }
    }
    const body: Ros2JobStartBody = { kind: form.kind, relativeFileKey: bag };
    if (Object.keys(params).length > 0) body.params = params;
    return body;
}

interface Props {
    databaseId: string;
    assetId: string;
    /** True while the view is showing; polling runs only then. */
    isActive: boolean;
}

/** The ROS 2 jobs of an asset: start, list, report, cancel and promote. Every gate is the API's. */
const Ros2JobsPanel: React.FC<Props> = ({ databaseId, assetId, isActive }) => {
    const bucketDisconnected = useBucketDisconnected();
    const { notify } = useToast();
    const { loading, failed, can } = useAllowedRoutes({ databaseId, assetId });
    const mounted = useRef(true);

    const [jobs, setJobs] = useState<Ros2Job[] | null>(null);
    const [listTruncated, setListTruncated] = useState(false);
    const [listFailure, setListFailure] = useState<DataCatalogApiFailure | null>(null);
    const [listing, setListing] = useState(false);
    const [pollExpired, setPollExpired] = useState(false);
    const [pollRun, setPollRun] = useState(0);

    const [formOpen, setFormOpen] = useState(false);
    const [form, setForm] = useState<StartForm>(EMPTY_FORM);
    const [formError, setFormError] = useState<string | null>(null);
    const [starting, setStarting] = useState(false);

    const [selected, setSelected] = useState<Ros2Job | null>(null);
    const [selectedFailure, setSelectedFailure] = useState<DataCatalogApiFailure | null>(null);
    const [moreOutputs, setMoreOutputs] = useState(false);
    const [downloading, setDownloading] = useState<string | null>(null);
    const [cancelling, setCancelling] = useState<string | null>(null);
    const [confirmCancel, setConfirmCancel] = useState<Ros2Job | null>(null);
    // With a listing that stopped early, the user may type a path the list does not hold.
    const [typedBag, setTypedBag] = useState(false);
    // The asset's bags for the start form: null until read; a failed read falls back to a typed path.
    const [bagChoices, setBagChoices] = useState<string[] | null>(null);
    const [bagChoicesTruncated, setBagChoicesTruncated] = useState(false);
    const [bagChoicesFailed, setBagChoicesFailed] = useState(false);

    const [promoteJob, setPromoteJob] = useState<Ros2Job | null>(null);
    const [destination, setDestination] = useState("");
    const [promoting, setPromoting] = useState(false);
    const [promoteCopied, setPromoteCopied] = useState(0);
    const [promoteSkipped, setPromoteSkipped] = useState<Ros2PromoteSkip[]>([]);
    const [promoteError, setPromoteError] = useState<string | null>(null);
    const [promoteDone, setPromoteDone] = useState<string | null>(null);
    const promoteStop = useRef(false);

    const kinds = enabledRos2JobKinds();
    const listAllowed = can("GET", DATA_CATALOG_API_ROUTES.jobs);

    useEffect(() => {
        mounted.current = true;
        return () => {
            mounted.current = false;
            promoteStop.current = true;
        };
    }, []);

    const readList = useCallback(async () => {
        setListing(true);
        const [ok, body] = await listRos2Jobs(databaseId, assetId);
        if (!mounted.current) return;
        setListing(false);
        if (ok) {
            setJobs(Array.isArray(body.jobs) ? body.jobs : []);
            setListTruncated(body.truncated === true);
            setListFailure(null);
        } else {
            setListFailure(body);
        }
    }, [databaseId, assetId]);

    const readJob = useCallback(
        async (jobId: string, outputsStart?: number) => {
            const [ok, body] = await getRos2Job(databaseId, assetId, jobId, {
                outputsStart,
                outputsPageSize: ROS2_OUTPUTS_PAGE_SIZE,
            });
            if (!mounted.current) return;
            if (ok) {
                setSelected((previous) =>
                    outputsStart !== undefined && previous?.jobId === jobId
                        ? {
                              ...body,
                              outputs: [...(previous.outputs ?? []), ...(body.outputs ?? [])],
                          }
                        : body
                );
                setSelectedFailure(null);
            } else {
                setSelectedFailure(body);
            }
        },
        [databaseId, assetId]
    );

    // The first list read, once the API says the role may list.
    useEffect(() => {
        if (loading || failed || !listAllowed || jobs !== null) return;
        readList();
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [loading, failed, listAllowed]);

    const anyActive = (jobs ?? []).some((job) => isActiveState(job.state));
    const selectedId = selected?.jobId;
    const selectedActive = selected ? isActiveState(selected.state) : false;

    // Read the list (and the open job) again while a job is active and the view shows.
    useEffect(() => {
        if (!isActive || !anyActive) return;
        let elapsed = 0;
        setPollExpired(false);
        const timer = setInterval(async () => {
            elapsed += ROS2_JOB_POLL_MS;
            if (elapsed > ROS2_JOB_POLL_WINDOW_MS) {
                clearInterval(timer);
                if (mounted.current) setPollExpired(true);
                return;
            }
            await readList();
            if (selectedId && selectedActive) await readJob(selectedId);
        }, ROS2_JOB_POLL_MS);
        return () => clearInterval(timer);
    }, [isActive, anyActive, pollRun, readList, readJob, selectedId, selectedActive]);

    // The bag choices are read once, when the start form first opens.
    useEffect(() => {
        if (!formOpen || bagChoices !== null || bagChoicesFailed) return;
        let cancelled = false;
        listAssetBagFiles(databaseId, assetId).then(([ok, body]) => {
            if (cancelled || !mounted.current) return;
            if (ok) {
                setBagChoices(body.paths);
                setBagChoicesTruncated(body.truncated);
            } else {
                setBagChoicesFailed(true);
            }
        });
        return () => {
            cancelled = true;
        };
    }, [formOpen, bagChoices, bagChoicesFailed, databaseId, assetId]);

    const onRefresh = async () => {
        await readList();
        if (selectedId) await readJob(selectedId);
        setPollRun((n) => n + 1);
    };

    const onStart = async () => {
        const body = startBodyOf(form);
        if (typeof body === "string") {
            setFormError(body);
            return;
        }
        setFormError(null);
        setStarting(true);
        const [ok, answer] = await startRos2Job(databaseId, assetId, body);
        if (!mounted.current) return;
        setStarting(false);
        if (ok) {
            notify("success", `A ${KIND_LABEL[answer.kind] ?? answer.kind} job was started.`);
            setFormOpen(false);
            setForm(EMPTY_FORM);
            await readList();
            setPollRun((n) => n + 1);
            return;
        }
        const text = failureText(answer, ROS2_START_OUTCOME_UNKNOWN_MESSAGE);
        setFormError(text);
        notify("error", text, { duration: 0 });
        if (answer.unanswered) await readList();
    };

    const onCancel = async (job: Ros2Job) => {
        setConfirmCancel(null);
        setCancelling(job.jobId);
        const [ok, answer] = await cancelRos2Job(databaseId, assetId, job.jobId);
        if (!mounted.current) return;
        setCancelling(null);
        if (ok) notify("success", "The job was cancelled.");
        else
            notify("error", answer.status === 404 ? NOT_YOUR_JOB_TEXT : answer.message, {
                duration: 0,
            });
        await readList();
        if (selectedId === job.jobId) await readJob(job.jobId);
    };

    const openPromote = (job: Ros2Job) => {
        setPromoteJob(job);
        setDestination("");
        setPromoteCopied(0);
        setPromoteSkipped([]);
        setPromoteError(null);
        setPromoteDone(null);
    };

    const onPromote = async () => {
        if (!promoteJob) return;
        promoteStop.current = false;
        setPromoting(true);
        setPromoteError(null);
        setPromoteDone(null);
        const folder = folderPathOf(destination);
        const body = folder ? { destinationFolder: folder } : {};
        let start: number | undefined;
        // The keys every batch copied: the API answers each batch's copies as a list, never a count.
        const copiedKeys: string[] = [];
        const skipped: Ros2PromoteSkip[] = [];
        let finalFolder = folder;
        for (let batch = 0; batch < ROS2_PROMOTE_MAX_BATCHES; batch += 1) {
            const [ok, answer] = await promoteRos2Job(
                databaseId,
                assetId,
                promoteJob.jobId,
                // A continuation names the folder the first batch chose, so it cannot drift.
                start === undefined ? body : { destinationFolder: finalFolder },
                start
            );
            if (!mounted.current) return;
            if (!ok) {
                setPromoteError(
                    answer.status === 404
                        ? NOT_YOUR_JOB_TEXT
                        : failureText(answer, ROS2_PROMOTE_OUTCOME_UNKNOWN_MESSAGE)
                );
                setPromoting(false);
                return;
            }
            copiedKeys.push(
                ...(Array.isArray(answer.copied)
                    ? answer.copied.filter((key): key is string => typeof key === "string")
                    : [])
            );
            skipped.push(...(Array.isArray(answer.skipped) ? answer.skipped : []));
            finalFolder = answer.destinationFolder;
            setPromoteCopied(copiedKeys.length);
            setPromoteSkipped([...skipped]);
            if (answer.nextStart === undefined || answer.nextStart === null) {
                setPromoting(false);
                setPromoteDone(promoteDoneText(copiedKeys, finalFolder, skipped.length));
                notify("success", `Job outputs were copied to ${finalFolder}.`);
                if (selectedId === promoteJob.jobId) await readJob(promoteJob.jobId);
                return;
            }
            if (promoteStop.current) break;
            start = answer.nextStart;
        }
        setPromoting(false);
        setPromoteError(PROMOTE_STOPPED_TEXT);
    };

    if (loading) {
        return <StatusIndicator type="loading">Checking your permissions</StatusIndicator>;
    }
    if (!failed && !listAllowed) {
        return <Box color="text-body-secondary">{ROS2_JOBS_DENIED_MESSAGE}</Box>;
    }

    const startReason =
        routeDisabledReason(
            loading,
            failed,
            can("POST", DATA_CATALOG_API_ROUTES.jobs),
            ROS2_START_DENIED_MESSAGE
        ) ??
        (bucketDisconnected ? BUCKET_DISCONNECTED_REASON : undefined) ??
        (kinds.length === 0 ? ROS2_NO_KIND_MESSAGE : undefined);
    const cancelReason = routeDisabledReason(
        loading,
        failed,
        can("POST", DATA_CATALOG_API_ROUTES.jobCancel),
        ROS2_CANCEL_DENIED_MESSAGE
    );
    // Advisory only: the API decides each link (the job's creator or a user who may update the asset, a
    // distributable asset that is not quarantined).
    const downloadReason = routeDisabledReason(
        loading,
        failed,
        can("POST", DATA_CATALOG_API_ROUTES.jobOutputUrl),
        ROS2_DOWNLOAD_DENIED_MESSAGE
    );
    // Requests a short-lived link for one output and starts the download. The link is never shown or logged.
    const downloadOutput = async (jobId: string, output: Ros2JobOutput) => {
        if (!output.id) return;
        setDownloading(output.id);
        const result: any = await getJobOutputUrl({ jobId, outputId: output.id });
        if (!mounted.current) return;
        setDownloading(null);
        const name = output.key.split("/").pop() || output.key;
        if (!Array.isArray(result) || result[0] !== true) {
            const reason =
                result?.[2] === 404
                    ? "the output is not available to you."
                    : result?.[1] || "the download link could not be created.";
            notify("error", `Download of ${name} failed: ${reason}`, { duration: 0 });
            return;
        }
        triggerBrowserDownload(result[1].url, name);
    };
    const promoteReason =
        routeDisabledReason(
            loading,
            failed,
            can("POST", DATA_CATALOG_API_ROUTES.jobPromote),
            ROS2_PROMOTE_DENIED_MESSAGE
        ) ?? (bucketDisconnected ? BUCKET_DISCONNECTED_REASON : undefined);

    const bagOptions: SelectProps.Option[] = (bagChoices ?? []).map((path) => ({
        value: path,
        label: path,
    }));

    const kindOptions: SelectProps.Option[] = ROS2_JOB_KINDS.filter((k) =>
        kinds.includes(k.kind)
    ).map((k) => ({ value: k.kind, label: k.label, description: k.description }));

    const startForm = formOpen && (
        <Container
            data-testid="ros2-start-form"
            header={<Header variant="h3">Start a ROS 2 job</Header>}
        >
            <form
                onSubmit={(event) => {
                    event.preventDefault();
                    onStart();
                }}
            >
                <Form
                    errorText={formError ?? undefined}
                    actions={
                        <SpaceBetween direction="horizontal" size="xs">
                            <Button
                                formAction="none"
                                variant="link"
                                onClick={() => {
                                    setFormOpen(false);
                                    setFormError(null);
                                }}
                            >
                                Cancel
                            </Button>
                            <Button
                                variant="primary"
                                loading={starting}
                                data-testid="ros2-start-submit"
                            >
                                Start job
                            </Button>
                        </SpaceBetween>
                    }
                >
                    <SpaceBetween size="s">
                        <FormField
                            label="Kind"
                            description="The job runs on billed batch compute and writes under the asset's .vams-catalog/ros2/ folder."
                        >
                            <Select
                                selectedOption={
                                    kindOptions.find((o) => o.value === form.kind) ?? null
                                }
                                onChange={({ detail }) =>
                                    setForm({
                                        ...form,
                                        kind: (detail.selectedOption.value ?? "") as Ros2JobKind,
                                    })
                                }
                                options={kindOptions}
                                placeholder="Choose a kind"
                                ariaLabel="Kind"
                                data-testid="ros2-start-kind"
                            />
                        </FormField>
                        <FormField
                            label="Bag"
                            description={
                                bagOptions.length > 0
                                    ? `A bag of this ${Synonyms.asset} (.mcap, .db3 or .db3.zstd).${
                                          bagChoicesTruncated
                                              ? " The list stops at the first files; type a path below if yours is not listed."
                                              : ""
                                      }`
                                    : `The bag's path in this ${Synonyms.asset}, for example /bags/run1.mcap.`
                            }
                        >
                            {bagOptions.length > 0 && !typedBag ? (
                                <Select
                                    selectedOption={
                                        bagOptions.find((o) => o.value === form.bag) ?? null
                                    }
                                    onChange={({ detail }) =>
                                        setForm({ ...form, bag: detail.selectedOption.value ?? "" })
                                    }
                                    options={bagOptions}
                                    filteringType="auto"
                                    placeholder="Choose a bag"
                                    statusType={bagChoices === null ? "loading" : "finished"}
                                    ariaLabel="Bag"
                                    data-testid="ros2-start-bag-select"
                                />
                            ) : (
                                <Input
                                    value={form.bag}
                                    onChange={({ detail }) =>
                                        setForm({ ...form, bag: detail.value })
                                    }
                                    placeholder="/bags/run1.mcap"
                                    ariaLabel="Bag"
                                    data-testid="ros2-start-bag-input"
                                />
                            )}
                            {bagOptions.length > 0 && bagChoicesTruncated && (
                                <Button
                                    formAction="none"
                                    variant="inline-link"
                                    onClick={() => setTypedBag((typed) => !typed)}
                                >
                                    {typedBag ? "Choose from the list" : "Type a path"}
                                </Button>
                            )}
                        </FormField>
                        <FormField
                            label={
                                <span>
                                    Topics <i>- optional</i>
                                </span>
                            }
                            description="Separate topics with commas. Leave empty for every topic of the kind."
                        >
                            <Input
                                value={form.topics}
                                onChange={({ detail }) =>
                                    setForm({ ...form, topics: detail.value })
                                }
                                ariaLabel="Topics"
                            />
                        </FormField>
                        {form.kind === "conversion" && (
                            <FormField label="Operation">
                                <Select
                                    selectedOption={
                                        OPERATIONS.find((o) => o.value === form.operation) ?? null
                                    }
                                    onChange={({ detail }) =>
                                        setForm({
                                            ...form,
                                            operation: detail.selectedOption.value ?? "convert",
                                        })
                                    }
                                    options={OPERATIONS}
                                    ariaLabel="Operation"
                                />
                            </FormField>
                        )}
                        {form.kind === "conversion" && form.operation === "split" && (
                            <FormField label="Segment length (seconds)">
                                <Input
                                    type="number"
                                    value={form.segmentSeconds}
                                    onChange={({ detail }) =>
                                        setForm({ ...form, segmentSeconds: detail.value })
                                    }
                                    ariaLabel="Segment length (seconds)"
                                />
                            </FormField>
                        )}
                        {form.kind === "conversion" && form.operation === "merge" && (
                            <FormField
                                label="Bags to merge"
                                description={
                                    bagOptions.length > 0
                                        ? `1 to 15 other bags of this ${Synonyms.asset}.`
                                        : `Other bags of this ${Synonyms.asset}, separated by commas (1 to 15).`
                                }
                            >
                                {bagOptions.length > 0 && !typedBag ? (
                                    <Multiselect
                                        selectedOptions={bagOptions.filter((o) =>
                                            form.mergeWith.includes(o.value ?? "")
                                        )}
                                        onChange={({ detail }) =>
                                            setForm({
                                                ...form,
                                                mergeWith: detail.selectedOptions
                                                    .map((o) => o.value ?? "")
                                                    .filter((v) => v),
                                            })
                                        }
                                        options={bagOptions.filter((o) => o.value !== form.bag)}
                                        filteringType="auto"
                                        placeholder="Choose bags"
                                        ariaLabel="Bags to merge"
                                    />
                                ) : (
                                    <Input
                                        value={form.mergeWith.join(", ")}
                                        onChange={({ detail }) =>
                                            setForm({ ...form, mergeWith: splitList(detail.value) })
                                        }
                                        ariaLabel="Bags to merge"
                                    />
                                )}
                            </FormField>
                        )}
                    </SpaceBetween>
                </Form>
            </form>
        </Container>
    );

    const report = selected && (
        <Container
            data-testid="ros2-job-report"
            header={
                <Header
                    variant="h3"
                    description={selected.relativeFileKey}
                    actions={
                        <Button variant="link" onClick={() => setSelected(null)}>
                            Close
                        </Button>
                    }
                >
                    {`Job ${selected.jobId}`}
                </Header>
            }
        >
            <SpaceBetween size="m">
                <ColumnLayout columns={4} variant="text-grid">
                    <div>
                        <Box variant="awsui-key-label">State</Box>
                        <JobState state={selected.state} />
                    </div>
                    <div>
                        <Box variant="awsui-key-label">Kind</Box>
                        <div>{KIND_LABEL[selected.kind] ?? selected.kind}</div>
                    </div>
                    <div>
                        <Box variant="awsui-key-label">Outputs</Box>
                        <div>
                            {selected.outputCount ?? "-"} ({formatBytes(selected.outputBytes)})
                        </div>
                    </div>
                    <div>
                        <Box variant="awsui-key-label">Started by</Box>
                        <div>{selected.createdBy}</div>
                    </div>
                </ColumnLayout>
                {selected.reason && (
                    <Alert type={selected.state === "capped" ? "warning" : "error"}>
                        {selected.reason}
                    </Alert>
                )}
                {selectedFailure && <RefreshFailedLine message={selectedFailure.message} />}
                {selected.stats && Object.keys(selected.stats).length > 0 && (
                    <SpaceBetween size="xxs">
                        <Box variant="h4">Report</Box>
                        <ColumnLayout columns={2} variant="text-grid">
                            {Object.entries(selected.stats)
                                .slice(0, 50)
                                .map(([name, value]) => (
                                    <div key={name}>
                                        <Box variant="awsui-key-label">{name}</Box>
                                        <Box variant="code">{reportValueText(value)}</Box>
                                    </div>
                                ))}
                        </ColumnLayout>
                    </SpaceBetween>
                )}
                <Table
                    variant="embedded"
                    header={<Header variant="h3">Outputs</Header>}
                    items={selected.outputs ?? []}
                    trackBy="key"
                    columnDefinitions={[
                        { id: "key", header: "File", cell: (o) => o.key },
                        { id: "bytes", header: "Size", cell: (o) => formatBytes(o.bytes) },
                        {
                            id: "download",
                            header: "Download",
                            cell: (o) => (
                                <Button
                                    variant="inline-link"
                                    ariaLabel={`Download ${o.key}`}
                                    disabled={!o.id || !!downloadReason || downloading !== null}
                                    disabledReason={downloadReason}
                                    loading={downloading === o.id}
                                    onClick={() => downloadOutput(selected.jobId, o)}
                                >
                                    Download
                                </Button>
                            ),
                        },
                    ]}
                    empty={<Box color="text-body-secondary">No outputs.</Box>}
                    footer={
                        selected.outputsNextStart !== undefined ? (
                            <Box textAlign="center">
                                <Button
                                    loading={moreOutputs}
                                    onClick={async () => {
                                        setMoreOutputs(true);
                                        await readJob(selected.jobId, selected.outputsNextStart);
                                        if (mounted.current) setMoreOutputs(false);
                                    }}
                                >
                                    Show more outputs
                                </Button>
                            </Box>
                        ) : undefined
                    }
                />
                {(selected.promotions ?? []).length > 0 && (
                    <SpaceBetween size="xxs">
                        <Box variant="h4">Copied to</Box>
                        {(selected.promotions ?? []).map((promotion, index) => (
                            <Box key={index}>{reportValueText(promotion.destinationFolder)}</Box>
                        ))}
                    </SpaceBetween>
                )}
            </SpaceBetween>
        </Container>
    );

    return (
        <SpaceBetween size="m" data-testid="data-catalog-view-ros2-jobs">
            <Header
                variant="h3"
                counter={jobs ? `(${jobs.length}${listTruncated ? "+" : ""})` : undefined}
                actions={
                    <SpaceBetween direction="horizontal" size="xs">
                        <Button
                            iconName="refresh"
                            ariaLabel="Refresh the ROS 2 jobs"
                            loading={listing}
                            onClick={onRefresh}
                        />
                        <Button
                            variant="primary"
                            data-testid="ros2-start-open"
                            disabled={startReason !== undefined || formOpen}
                            disabledReason={startReason}
                            onClick={() => {
                                setFormOpen(true);
                                setForm({ ...EMPTY_FORM, kind: kinds[0] ?? "" });
                            }}
                        >
                            Start job
                        </Button>
                    </SpaceBetween>
                }
                description="Extract camera images or point clouds, or convert, split or merge bags. A job's outputs stay in its own folder until you copy them into the asset."
            >
                ROS 2 jobs
            </Header>
            {startForm}
            {listFailure && jobs === null && (
                <Alert type="error" statusIconAriaLabel="Error">
                    {listFailure.message}
                </Alert>
            )}
            {listFailure && jobs !== null && <RefreshFailedLine message={listFailure.message} />}
            {pollExpired && anyActive && (
                <Box color="text-body-secondary">
                    A job is still running. Refresh to read its state.
                </Box>
            )}
            <Table
                data-testid="ros2-job-list"
                items={jobs ?? []}
                loading={jobs === null && listing}
                loadingText="Loading ROS 2 jobs"
                trackBy="jobId"
                columnDefinitions={[
                    {
                        id: "job",
                        header: "Job",
                        cell: (job) => (
                            <Button
                                variant="inline-link"
                                ariaLabel={`Open job ${job.jobId}`}
                                onClick={() => {
                                    setSelected(job);
                                    readJob(job.jobId);
                                }}
                            >
                                {job.jobId.slice(0, 8)}
                            </Button>
                        ),
                    },
                    {
                        id: "kind",
                        header: "Kind",
                        cell: (job) => KIND_LABEL[job.kind] ?? job.kind,
                    },
                    { id: "bag", header: "Bag", cell: (job) => job.relativeFileKey },
                    { id: "state", header: "State", cell: (job) => <JobState state={job.state} /> },
                    {
                        id: "created",
                        header: "Started",
                        cell: (job) => new Date(job.createdAt).toLocaleString(),
                    },
                    {
                        id: "outputs",
                        header: "Outputs",
                        cell: (job) =>
                            job.outputCount !== undefined
                                ? `${job.outputCount} (${formatBytes(job.outputBytes)})`
                                : "-",
                    },
                    {
                        id: "actions",
                        header: "Actions",
                        cell: (job) => (
                            <SpaceBetween direction="horizontal" size="xs">
                                {isActiveState(job.state) &&
                                    (job as { canCancel?: boolean }).canCancel !== false && (
                                        <Button
                                            variant="inline-link"
                                            ariaLabel={`Cancel job ${job.jobId}`}
                                            disabled={cancelReason !== undefined}
                                            disabledReason={cancelReason}
                                            loading={cancelling === job.jobId}
                                            onClick={() => setConfirmCancel(job)}
                                        >
                                            Cancel
                                        </Button>
                                    )}
                                {isPromotable(job.state) && (
                                    <Button
                                        variant="inline-link"
                                        ariaLabel={`Copy the outputs of job ${job.jobId}`}
                                        disabled={promoteReason !== undefined}
                                        disabledReason={promoteReason}
                                        onClick={() => openPromote(job)}
                                    >
                                        Copy to asset
                                    </Button>
                                )}
                            </SpaceBetween>
                        ),
                    },
                ]}
                empty={
                    jobs !== null ? (
                        <Box color="text-body-secondary">{ROS2_JOBS_EMPTY_TEXT}</Box>
                    ) : undefined
                }
                footer={
                    listTruncated ? (
                        <Box color="text-body-secondary">Older jobs are not listed.</Box>
                    ) : undefined
                }
            />
            {report}
            <Modal
                visible={confirmCancel !== null}
                onDismiss={() => setConfirmCancel(null)}
                header="Cancel this ROS 2 job?"
                footer={
                    <Box float="right">
                        <SpaceBetween direction="horizontal" size="xs">
                            <Button variant="link" onClick={() => setConfirmCancel(null)}>
                                Keep running
                            </Button>
                            <Button
                                variant="primary"
                                onClick={() => confirmCancel && onCancel(confirmCancel)}
                            >
                                Cancel job
                            </Button>
                        </SpaceBetween>
                    </Box>
                }
            >
                {confirmCancel &&
                    `The job on ${confirmCancel.relativeFileKey} stops. What it wrote so far stays in its folder and cannot be copied into the ${Synonyms.asset}.`}
            </Modal>
            <Modal
                data-testid="ros2-promote-dialog"
                visible={promoteJob !== null}
                onDismiss={() => {
                    promoteStop.current = true;
                    if (!promoting) setPromoteJob(null);
                }}
                header="Copy job outputs to the asset"
                footer={
                    <Box float="right">
                        <SpaceBetween direction="horizontal" size="xs">
                            {promoting ? (
                                <Button onClick={() => (promoteStop.current = true)}>Stop</Button>
                            ) : (
                                <Button variant="link" onClick={() => setPromoteJob(null)}>
                                    {promoteDone ? "Close" : "Cancel"}
                                </Button>
                            )}
                            {!promoteDone && (
                                <Button
                                    variant="primary"
                                    loading={promoting}
                                    onClick={onPromote}
                                    data-testid="ros2-promote-submit"
                                >
                                    Copy
                                </Button>
                            )}
                        </SpaceBetween>
                    </Box>
                }
            >
                <SpaceBetween size="m">
                    <Box>
                        {`The outputs are copied into a folder of this ${Synonyms.asset} as new files, so versioning, quarantine and distribution apply. Existing files are never overwritten.`}
                    </Box>
                    <FormField
                        label={
                            <span>
                                Folder <i>- optional</i>
                            </span>
                        }
                        description="A folder path of this asset, such as /recordings/run1-images/. A name without a leading or trailing / gets them. Leave empty for a folder beside the bag. It cannot be under .vams-catalog/."
                    >
                        <Input
                            value={destination}
                            disabled={promoting || promoteDone !== null}
                            onChange={({ detail }) => setDestination(detail.value)}
                            ariaLabel="Folder"
                            placeholder="/recordings/run1-images/"
                            data-testid="ros2-promote-folder"
                        />
                    </FormField>
                    {(promoting || promoteCopied > 0) && (
                        <StatusIndicator type={promoting ? "in-progress" : "success"}>
                            {`Copied ${promoteCopied}${
                                promoteJob?.outputCount !== undefined
                                    ? ` of ${promoteJob.outputCount}`
                                    : ""
                            }`}
                        </StatusIndicator>
                    )}
                    {promoteDone && (
                        <Alert type="success" data-testid="ros2-promote-done">
                            {promoteDone}
                        </Alert>
                    )}
                    {promoteError && (
                        <Alert type="error" statusIconAriaLabel="Error">
                            {promoteError}
                        </Alert>
                    )}
                    {promoteSkipped.length > 0 && (
                        <Table
                            variant="embedded"
                            header={<Header variant="h3">Skipped</Header>}
                            items={promoteSkipped.slice(0, 200)}
                            columnDefinitions={[
                                { id: "key", header: "File", cell: (s) => s.key },
                                { id: "reason", header: "Reason", cell: (s) => s.reason },
                            ]}
                        />
                    )}
                </SpaceBetween>
            </Modal>
        </SpaceBetween>
    );
};

const JobState: React.FC<{ state: string }> = ({ state }) => {
    const shown = STATE_TEXT[state] ?? { type: "info" as StatusIndicatorProps.Type, text: state };
    return (
        <StatusIndicator type={shown.type} wrapText={false}>
            {shown.text}
        </StatusIndicator>
    );
};

export default Ros2JobsPanel;
