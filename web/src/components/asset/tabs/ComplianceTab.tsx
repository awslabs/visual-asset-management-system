/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React, { useCallback, useEffect, useState } from "react";
import { useNavigate } from "react-router";
import Alert from "@cloudscape-design/components/alert";
import Box from "@cloudscape-design/components/box";
import Button from "@cloudscape-design/components/button";
import ColumnLayout from "@cloudscape-design/components/column-layout";
import Container from "@cloudscape-design/components/container";
import Header from "@cloudscape-design/components/header";
import Link from "@cloudscape-design/components/link";
import Pagination from "@cloudscape-design/components/pagination";
import SpaceBetween from "@cloudscape-design/components/space-between";
import Table from "@cloudscape-design/components/table";
import { useAllowedRoutes } from "../../../features/orchestration/permissions/useAllowedRoutes";
import {
    EXECUTION_DETAILS_API_ROUTE,
    executionDetailPath,
} from "../../filemanager/utils/executionLinks";
import {
    announceComplianceState,
    fetchComplianceState,
    fetchEvaluationHistory,
    evaluateAssetCompliance,
    releaseFromQuarantine,
    grantException,
    revokeException,
    awaitingReevaluationText,
    erroredRuleNames,
    evaluationClosedMessage,
    evaluationNotAppliedMessage,
    executionFailureReasons,
    waitingRuleNames,
    EVALUATION_NOT_APPLIED_LABEL,
    EVALUATION_NOT_COMPLETED_LABEL,
    PIPELINE_RULE_WAITING_MESSAGE,
    ComplianceState,
    EvaluateAssetResponse,
    EvaluationRecord,
    COMPLIANCE_LISTING_PAGE_SIZE,
} from "../../../services/ComplianceService";
import ReasonModal from "../../compliance/ReasonModal";
import RevokeExceptionModal from "../../compliance/RevokeExceptionModal";
import ExecutionFailureReasons from "../../compliance/ExecutionFailureReasons";
import {
    evaluationResultLabel,
    evaluationRuleResults,
} from "../../compliance/EvaluationHistoryModal";
import {
    ComplianceStateBadge,
    EvaluationErrorIndicator,
    StatusLabel,
    schemaSourceLabel,
} from "../../compliance/complianceStateBadge";
import Synonyms from "../../../synonyms";
import { useLatestRequest } from "../../compliance/listingFilters";
import {
    ListingLoadFailed,
    loadFailureMessage,
    pageReachable,
    tokenPagerCounts,
} from "../../compliance/listingStates";
import { PAGE_SORTING_NOTE, byDate, byText, useSortedItems } from "../../list/tableSorting";

interface ComplianceTabProps {
    databaseId: string;
    assetId: string;
    isActive: boolean;
}

// API routes the tab reads and acts through; each control is shown only when its route is allowed.
const COMPLIANCE_STATE_API_ROUTE = "/compliance/state/{databaseId}/{assetId}";
const COMPLIANCE_EVALUATE_API_ROUTE = "/compliance/evaluate/{databaseId}/{assetId}";
const COMPLIANCE_RELEASE_API_ROUTE = "/compliance/quarantine/{databaseId}/{assetId}/release";
const COMPLIANCE_EXCEPTION_API_ROUTE = "/compliance/quarantine/{databaseId}/{assetId}/exception";

const verdictIndicatorMap: Record<string, { type: string; label: string }> = {
    compliant: { type: "success", label: "Compliant" },
    non_compliant: { type: "warning", label: "Non-Compliant" },
    quarantined: { type: "error", label: "Quarantined" },
    pending_pipeline: { type: "in-progress", label: "Pipeline Running" },
    error: { type: "error", label: "Error" },
};

const formatTimestamp = (value?: string) => (value ? new Date(value).toLocaleString() : "-");

/**
 * What Evaluate Now reports: that the evaluation started, and, when pipeline rules wait for a
 * running execution of their workflow, that they start once it ends (the execution is not named:
 * it may be another user's run).
 */
export const evaluationStartedMessage = (result: EvaluateAssetResponse | string): string => {
    const waiting = typeof result === "string" ? 0 : result.pipelineRulesWaiting || 0;
    if (waiting === 0) {
        return "Evaluation triggered successfully";
    }
    const rules = waiting === 1 ? "1 pipeline rule waits" : `${waiting} pipeline rules wait`;
    return `Evaluation triggered successfully. ${rules} for a running execution of the workflow and starts when it ends.`;
};

const ComplianceTabForAsset: React.FC<ComplianceTabProps> = ({ databaseId, assetId, isActive }) => {
    const navigate = useNavigate();
    const { can: canCallRoute, loading: routesLoading } = useAllowedRoutes({ databaseId, assetId });
    const canViewCompliance = canCallRoute("GET", COMPLIANCE_STATE_API_ROUTE);
    const canEvaluate = canCallRoute("POST", COMPLIANCE_EVALUATE_API_ROUTE);
    const canRelease = canCallRoute("POST", COMPLIANCE_RELEASE_API_ROUTE);
    const canGrantException = canCallRoute("POST", COMPLIANCE_EXCEPTION_API_ROUTE);
    const canRevokeException = canCallRoute("DELETE", COMPLIANCE_EXCEPTION_API_ROUTE);
    const canViewExecution = canCallRoute("GET", EXECUTION_DETAILS_API_ROUTE);

    const [complianceState, setComplianceState] = useState<ComplianceState | null>(null);
    // Why the last read of the compliance state failed (the section says so instead of a state).
    const [stateFailure, setStateFailure] = useState<string | null>(null);
    const [evaluations, setEvaluations] = useState<EvaluationRecord[]>([]);
    // Whether the last read of the evaluation history failed.
    const [historyFailed, setHistoryFailed] = useState(false);
    const [loading, setLoading] = useState(false);
    const [evaluating, setEvaluating] = useState(false);
    const [error, setError] = useState<string | null>(null);
    const [actionMessage, setActionMessage] = useState<string | null>(null);
    // Why the API refused the last action. Kept apart from `error`, which every load clears, so
    // the refusal stays on the tab while the state and history are read again after it.
    const [actionError, setActionError] = useState<string | null>(null);
    const [releaseModalVisible, setReleaseModalVisible] = useState(false);
    const [releasing, setReleasing] = useState(false);
    const [exceptionModalVisible, setExceptionModalVisible] = useState(false);
    const [granting, setGranting] = useState(false);
    const [revokeModalVisible, setRevokeModalVisible] = useState(false);
    const [revoking, setRevoking] = useState(false);

    // Server-side token paging of the evaluation history: tokens[i] is the startingToken that
    // fetches page i (tokens[0] is undefined).
    const [tokens, setTokens] = useState<Record<number, string | undefined>>({});
    const [hasMore, setHasMore] = useState(false);
    const [currentPageIndex, setCurrentPageIndex] = useState(1);
    const [loadedPages, setLoadedPages] = useState(1);

    // Each load is dropped when a later one has begun (another asset, another page, a reload
    // after an action), so the state and history shown are always the latest request's.
    const beginStateLoad = useLatestRequest();
    const beginHistoryLoad = useLatestRequest();
    const loadEvaluationsPage = useCallback(
        async (pageNumber: number, startingToken: string | undefined) => {
            const isCurrent = beginHistoryLoad();
            setError(null);
            const [evalSuccess, evalResult] = await fetchEvaluationHistory(databaseId, assetId, {
                maxItems: COMPLIANCE_LISTING_PAGE_SIZE,
                startingToken,
            });
            if (!isCurrent()) return;
            if (evalSuccess && typeof evalResult !== "string") {
                setHistoryFailed(false);
                setEvaluations(evalResult.evaluations);
                setLoadedPages((prev) => Math.max(prev, pageNumber + 1));
                if (evalResult.nextToken) {
                    setTokens((prev) => ({ ...prev, [pageNumber + 1]: evalResult.nextToken }));
                    setHasMore(true);
                } else {
                    setHasMore(false);
                }
            } else {
                // The table says the history could not be loaded, not that none was recorded.
                setHistoryFailed(true);
                setEvaluations([]);
                setHasMore(false);
                setError(loadFailureMessage("the evaluation history", evalResult));
            }
        },
        [beginHistoryLoad, databaseId, assetId]
    );

    // Reads the current state and restarts the history walk from its first page.
    const loadComplianceData = useCallback(async () => {
        const isCurrent = beginStateLoad();
        setLoading(true);
        setError(null);

        try {
            const [stateSuccess, stateResult] = await fetchComplianceState(databaseId, assetId);
            if (!isCurrent()) return;
            if (stateSuccess && typeof stateResult !== "string") {
                setStateFailure(null);
                setComplianceState(stateResult);
                // The asset header's badge shows the same state (D131).
                announceComplianceState(databaseId, assetId, stateResult);
            } else {
                // The section says the state could not be loaded, and shows none read before.
                setComplianceState(null);
                setStateFailure(loadFailureMessage("the compliance state", stateResult));
            }

            setTokens({});
            setCurrentPageIndex(1);
            setLoadedPages(1);
            setHasMore(false);
            await loadEvaluationsPage(0, undefined);
        } catch (err: any) {
            if (isCurrent()) {
                setError(err?.message || "Failed to load compliance data");
            }
        } finally {
            if (isCurrent()) {
                setLoading(false);
            }
        }
    }, [beginStateLoad, databaseId, assetId, loadEvaluationsPage]);

    useEffect(() => {
        if (isActive && canViewCompliance && databaseId && assetId) {
            loadComplianceData();
        }
    }, [isActive, canViewCompliance, databaseId, assetId, loadComplianceData]);

    // The evaluations of the history page shown, in the order of the column header chosen.
    const { items: sortedEvaluations, sortingProps } = useSortedItems(evaluations);

    const handlePageChange = async ({ detail }: { detail: { currentPageIndex: number } }) => {
        const newIndex = detail.currentPageIndex;
        if (!pageReachable(tokens, newIndex)) return;
        setCurrentPageIndex(newIndex);
        setLoading(true);
        try {
            await loadEvaluationsPage(newIndex - 1, tokens[newIndex - 1]);
        } finally {
            setLoading(false);
        }
    };

    // Clears the last action's outcome before the next action is sent.
    const beginAction = () => {
        setActionMessage(null);
        setActionError(null);
    };

    // Reports an action's outcome, then reads the state and history again whether the action
    // succeeded or was refused (D162). A refusal usually means the record is not as the tab shows
    // it: another tab or user released the asset ("Asset is not quarantined"), or the record
    // changed while the request was made (D159). After the read the state, the actions offered and
    // the header badge follow the record as the API now holds it, and the refusal stays shown.
    const finishAction = async (outcome: { message: string } | { refusal: string }) => {
        if ("message" in outcome) {
            setActionMessage(outcome.message);
        } else {
            setActionError(outcome.refusal);
        }
        await loadComplianceData();
    };

    const handleEvaluate = async () => {
        setEvaluating(true);
        beginAction();
        const [success, result] = await evaluateAssetCompliance(databaseId, assetId);
        await finishAction(
            success
                ? { message: evaluationStartedMessage(result) }
                : { refusal: typeof result === "string" ? result : "Evaluation failed" }
        );
        setEvaluating(false);
    };

    const handleRelease = async (reason: string) => {
        setReleasing(true);
        beginAction();
        const [success, message] = await releaseFromQuarantine(databaseId, assetId, reason);
        setReleasing(false);
        setReleaseModalVisible(false);
        await finishAction(
            success
                ? { message: `The ${Synonyms.asset} was released from quarantine.` }
                : { refusal: message }
        );
    };

    const handleException = async (reason: string) => {
        setGranting(true);
        beginAction();
        const [success, message] = await grantException(databaseId, assetId, reason);
        setGranting(false);
        setExceptionModalVisible(false);
        await finishAction(
            success
                ? { message: `Exception granted for this ${Synonyms.asset}.` }
                : { refusal: message }
        );
    };

    const handleRevokeException = async () => {
        setRevoking(true);
        beginAction();
        const [success, result] = await revokeException(databaseId, assetId);
        setRevoking(false);
        setRevokeModalVisible(false);
        await finishAction(
            success && typeof result !== "string"
                ? { message: result.message }
                : { refusal: typeof result === "string" ? result : "Failed to revoke exception" }
        );
    };

    if (!routesLoading && !canViewCompliance) {
        return (
            <Box padding="l">
                <Alert type="info">
                    You do not have permission to view compliance information for this{" "}
                    {Synonyms.asset}.
                </Alert>
            </Box>
        );
    }

    const exceptionActive = !!complianceState?.exceptionGranted;
    const lastEvaluated = complianceState?.lastEvaluatedAt || complianceState?.lastEvaluationAt;
    // An archived asset is not evaluated while it is archived; its record keeps the state it had.
    const archived = complianceState?.complianceState === "archived";
    const historyPaging = hasMore || currentPageIndex > 1;

    // The status fields side by side, as the asset details spread theirs; each keeps its own small
    // line beneath. They stack on a narrow screen.
    const statusFields: { id: string; node: React.ReactNode }[] = [
        {
            id: "current",
            node: (
                <div>
                    <Box variant="awsui-key-label">Current State</Box>
                    <SpaceBetween direction="horizontal" size="xs">
                        <ComplianceStateBadge state={complianceState?.complianceState} />
                        <EvaluationErrorIndicator
                            lastEvaluationStatus={complianceState?.lastEvaluationStatus}
                        />
                    </SpaceBetween>
                </div>
            ),
        },
    ];
    if (archived && complianceState?.recordedComplianceState) {
        statusFields.push({
            id: "recorded",
            node: (
                <div>
                    <Box variant="awsui-key-label">Recorded State</Box>
                    <ComplianceStateBadge state={complianceState.recordedComplianceState} />
                </div>
            ),
        });
    }
    if (complianceState?.schemaName) {
        statusFields.push({
            id: "schema",
            node: (
                <div>
                    <Box variant="awsui-key-label">Assigned Schema</Box>
                    <div>{complianceState.schemaName}</div>
                    {complianceState.schemaSource && (
                        <Box variant="small" color="text-body-secondary">
                            {schemaSourceLabel(complianceState.schemaSource)}
                        </Box>
                    )}
                </div>
            ),
        });
    }
    if (lastEvaluated) {
        statusFields.push({
            id: "evaluated",
            node: (
                <div>
                    <Box variant="awsui-key-label">Last Evaluated</Box>
                    <div>{formatTimestamp(lastEvaluated)}</div>
                </div>
            ),
        });
    }
    // The longer notes about the state, in a full-width row under the fields, so a long note does
    // not stretch one column.
    const evaluationErrored = complianceState?.lastEvaluationStatus === "error";
    const quarantined = complianceState?.complianceState === "quarantined";
    const awaitingText = awaitingReevaluationText(complianceState);
    const hasStateNotes =
        evaluationErrored ||
        (quarantined &&
            executionFailureReasons(complianceState?.quarantineExecutionFailures).length > 0) ||
        !!awaitingText;

    return (
        <SpaceBetween size="l">
            {actionError && (
                <Alert type="error" dismissible onDismiss={() => setActionError(null)}>
                    {actionError}
                </Alert>
            )}
            {error && (
                <Alert type="error" dismissible onDismiss={() => setError(null)}>
                    {error}
                </Alert>
            )}
            {actionMessage && (
                <Alert type="success" dismissible onDismiss={() => setActionMessage(null)}>
                    {actionMessage}
                </Alert>
            )}

            <Container
                header={
                    <Header
                        variant="h3"
                        actions={
                            <SpaceBetween direction="horizontal" size="xs">
                                {complianceState?.complianceState === "quarantined" &&
                                    canRelease && (
                                        <Button onClick={() => setReleaseModalVisible(true)}>
                                            Release
                                        </Button>
                                    )}
                                {complianceState?.complianceState === "quarantined" &&
                                    canGrantException && (
                                        <Button onClick={() => setExceptionModalVisible(true)}>
                                            Grant Exception
                                        </Button>
                                    )}
                                {exceptionActive && canRevokeException && !archived && (
                                    <Button onClick={() => setRevokeModalVisible(true)}>
                                        Revoke exception
                                    </Button>
                                )}
                                {canEvaluate && !archived && (
                                    <Button
                                        variant="primary"
                                        loading={evaluating}
                                        onClick={handleEvaluate}
                                    >
                                        Evaluate Now
                                    </Button>
                                )}
                            </SpaceBetween>
                        }
                    >
                        Compliance Status
                    </Header>
                }
            >
                <SpaceBetween size="m">
                    {stateFailure && (
                        // A failed read clears the state, so none of the sections below shows.
                        <Alert
                            type="error"
                            action={
                                <Button
                                    ariaLabel="Retry loading the compliance state"
                                    loading={loading}
                                    onClick={() => loadComplianceData()}
                                >
                                    Retry
                                </Button>
                            }
                        >
                            {stateFailure}
                        </Alert>
                    )}
                    {archived && (
                        <Alert type="info" header={`Archived ${Synonyms.asset}`}>
                            This {Synonyms.asset} is archived, so it is not evaluated and it is left
                            out of the compliance overview of its {Synonyms.database} and the
                            quarantine list. Its compliance record is kept: the state below applies
                            again once the {Synonyms.asset} is unarchived.
                        </Alert>
                    )}
                    {!stateFailure && (
                        <ColumnLayout
                            columns={Math.min(4, statusFields.length) as 1 | 2 | 3 | 4}
                            variant="text-grid"
                            data-testid="compliance-status-fields"
                        >
                            {statusFields.map((field) => (
                                <React.Fragment key={field.id}>{field.node}</React.Fragment>
                            ))}
                        </ColumnLayout>
                    )}
                    {!stateFailure && hasStateNotes && (
                        <SpaceBetween size="xxs" data-testid="compliance-status-notes">
                            {evaluationErrored && (
                                <Box variant="small" color="text-status-error">
                                    The last evaluation produced no verdict, so the state is the one
                                    the {Synonyms.asset} held before it. The evaluation history
                                    shows the cause.
                                </Box>
                            )}
                            {quarantined && (
                                <ExecutionFailureReasons
                                    entries={complianceState?.quarantineExecutionFailures}
                                />
                            )}
                            {awaitingText && (
                                <Box variant="small" color="text-status-warning">
                                    {awaitingText}
                                </Box>
                            )}
                        </SpaceBetween>
                    )}
                    {exceptionActive && (
                        <Container
                            header={
                                <Header
                                    variant="h3"
                                    description={`This ${Synonyms.asset} stays released from quarantine while the exception holds. It ends when it is revoked or when the schema it was granted against changes.`}
                                >
                                    Active exception
                                </Header>
                            }
                        >
                            <ColumnLayout columns={2} variant="text-grid">
                                <div>
                                    <Box variant="awsui-key-label">Reason</Box>
                                    <div>{complianceState?.exceptionReason || "-"}</div>
                                </div>
                                <div>
                                    <Box variant="awsui-key-label">Granted by</Box>
                                    <div>{complianceState?.exceptionGrantedBy || "-"}</div>
                                </div>
                                <div>
                                    <Box variant="awsui-key-label">Granted at</Box>
                                    <div>
                                        {formatTimestamp(complianceState?.exceptionGrantedAt)}
                                    </div>
                                </div>
                                <div>
                                    <Box variant="awsui-key-label">Schema</Box>
                                    <div>
                                        {complianceState?.exceptionSchemaName
                                            ? complianceState.exceptionSchemaVersion !== undefined
                                                ? `${complianceState.exceptionSchemaName} (version ${complianceState.exceptionSchemaVersion})`
                                                : complianceState.exceptionSchemaName
                                            : "-"}
                                    </div>
                                </div>
                            </ColumnLayout>
                        </Container>
                    )}
                </SpaceBetween>
            </Container>

            <Container
                header={
                    <Header
                        variant="h3"
                        counter={
                            historyFailed
                                ? undefined
                                : `(${evaluations.length}${hasMore ? "+" : ""})`
                        }
                        description={historyPaging ? PAGE_SORTING_NOTE : undefined}
                    >
                        Evaluation History
                    </Header>
                }
            >
                <Table
                    // Columns wrap, so the history fits the tab at 1280 px with the navigation open
                    // instead of scrolling sideways and cutting off the Execution column.
                    wrapLines
                    loading={loading}
                    items={sortedEvaluations}
                    {...sortingProps}
                    pagination={
                        <Pagination
                            currentPageIndex={currentPageIndex}
                            {...tokenPagerCounts(tokens, loadedPages)}
                            onChange={handlePageChange}
                            disabled={loading}
                            ariaLabels={{
                                nextPageLabel: "Next page of evaluations",
                                previousPageLabel: "Previous page of evaluations",
                                pageLabel: (pageNumber) => `Page ${pageNumber} of evaluations`,
                            }}
                        />
                    }
                    empty={
                        historyFailed ? (
                            <ListingLoadFailed
                                what="The evaluation history"
                                onRetry={() => handlePageChange({ detail: { currentPageIndex } })}
                            />
                        ) : (
                            <Box textAlign="center" padding="l">
                                No evaluations recorded for this {Synonyms.asset}.
                            </Box>
                        )
                    }
                    columnDefinitions={[
                        {
                            id: "evaluatedAt",
                            header: "Date",
                            cell: (item) => new Date(item.evaluatedAt).toLocaleString(),
                            sortingField: "evaluatedAt",
                            sortingComparator: byDate((item) => item.evaluatedAt),
                        },
                        {
                            id: "schemaName",
                            header: "Schema",
                            cell: (item) => item.schemaName,
                            sortingField: "schemaName",
                            sortingComparator: byText((item) => item.schemaName),
                        },
                        {
                            id: "result",
                            header: "Result",
                            sortingField: "result",
                            sortingComparator: byText(evaluationResultLabel),
                            cell: (item) => {
                                // Closed without a verdict (superseded, or its asset or database
                                // gone): no verdict, rule-error or waiting label applies.
                                if (evaluationClosedMessage(item)) {
                                    return (
                                        <StatusLabel type="stopped">
                                            {EVALUATION_NOT_COMPLETED_LABEL}
                                        </StatusLabel>
                                    );
                                }
                                const verdict =
                                    verdictIndicatorMap[item.verdict || item.result] ||
                                    verdictIndicatorMap.error;
                                return (
                                    <SpaceBetween direction="horizontal" size="xs">
                                        <StatusLabel type={verdict.type as any}>
                                            {verdict.label}
                                        </StatusLabel>
                                        {item.exceptionApplied && (
                                            <StatusLabel type="info">Exception applied</StatusLabel>
                                        )}
                                        {evaluationNotAppliedMessage(item) && (
                                            <StatusLabel type="stopped">
                                                {EVALUATION_NOT_APPLIED_LABEL}
                                            </StatusLabel>
                                        )}
                                        {(item.hasRuleErrors ||
                                            erroredRuleNames(item).length > 0) && (
                                            <StatusLabel type="error">Rule errors</StatusLabel>
                                        )}
                                        {waitingRuleNames(item).length > 0 && (
                                            <StatusLabel type="pending">Waiting</StatusLabel>
                                        )}
                                    </SpaceBetween>
                                );
                            },
                        },
                        {
                            id: "violations",
                            header: "Violations",
                            cell: (item) => {
                                // An errored rule was not evaluated, so it is listed apart from the
                                // rules that failed: its enforcement did not apply to the verdict.
                                // Each violation is a line of its own that wraps between words;
                                // the rule names that were not evaluated follow in error text,
                                // which (unlike a status indicator) does not break mid-word.
                                const closed = evaluationClosedMessage(item);
                                if (closed) {
                                    return <Box color="text-status-inactive">{closed}</Box>;
                                }
                                const errored = erroredRuleNames(item);
                                const waiting = waitingRuleNames(item);
                                const violations = item.violations || [];
                                const results = evaluationRuleResults(item);
                                // A release or exception made after the evaluation began kept its
                                // verdict from the asset's state: said first, in plain words.
                                const notApplied = evaluationNotAppliedMessage(item);
                                if (
                                    !notApplied &&
                                    violations.length === 0 &&
                                    errored.length === 0 &&
                                    waiting.length === 0 &&
                                    executionFailureReasons(results).length === 0
                                ) {
                                    return "-";
                                }
                                return (
                                    <SpaceBetween size="xxs">
                                        {notApplied && (
                                            <Box color="text-status-inactive">{notApplied}</Box>
                                        )}
                                        {violations.map((violation, index) => (
                                            <span key={index}>{violation}</span>
                                        ))}
                                        {violations.length === 0 && <span>-</span>}
                                        <ExecutionFailureReasons entries={results} />
                                        {errored.length > 0 && (
                                            <Box color="text-status-error">
                                                Not evaluated: {errored.join(", ")}
                                            </Box>
                                        )}
                                        {waiting.length > 0 && (
                                            <Box color="text-status-info">
                                                {PIPELINE_RULE_WAITING_MESSAGE}:{" "}
                                                {waiting.join(", ")}
                                            </Box>
                                        )}
                                    </SpaceBetween>
                                );
                            },
                        },
                        {
                            id: "executionId",
                            header: "Execution",
                            cell: (item) => {
                                const executionId = item.executionId;
                                if (!executionId) return "-";
                                if (!canViewExecution) return executionId;
                                return (
                                    <Link
                                        href={`#${executionDetailPath(executionId)}`}
                                        onFollow={(e) => {
                                            e.preventDefault();
                                            navigate(executionDetailPath(executionId));
                                        }}
                                    >
                                        {executionId}
                                    </Link>
                                );
                            },
                        },
                    ]}
                />
            </Container>

            <ReasonModal
                visible={releaseModalVisible}
                header="Release from quarantine"
                label="Reason for release"
                description={`Why this ${Synonyms.asset} leaves quarantine. Recorded in the compliance audit log; the next evaluation may quarantine it again.`}
                confirmLabel={`Release ${Synonyms.asset}`}
                loading={releasing}
                onConfirm={handleRelease}
                onDismiss={() => setReleaseModalVisible(false)}
            />

            <ReasonModal
                visible={exceptionModalVisible}
                header="Grant compliance exception"
                label="Reason for exception"
                description={`Why this ${Synonyms.asset} may stay in use while quarantined. Recorded in the compliance audit log.`}
                confirmLabel="Grant exception"
                loading={granting}
                onConfirm={handleException}
                onDismiss={() => setExceptionModalVisible(false)}
            />

            <RevokeExceptionModal
                visible={revokeModalVisible}
                revoking={revoking}
                onConfirm={handleRevokeException}
                onDismiss={() => setRevokeModalVisible(false)}
            />
        </SpaceBetween>
    );
};

/**
 * The Compliance tab of the asset the route names. Its body is keyed by the database and asset ids,
 * so an in-app navigation to another asset starts it afresh: nothing read for the previous asset
 * (state, history, messages) is shown, and a load still in flight for it is dropped (each load is
 * checked with `useLatestRequest`, which a remount invalidates).
 */
export const ComplianceTab: React.FC<ComplianceTabProps> = (props) => (
    <ComplianceTabForAsset key={JSON.stringify([props.databaseId, props.assetId])} {...props} />
);

export default ComplianceTab;
