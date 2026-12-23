/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import Alert from "@cloudscape-design/components/alert";
import Box from "@cloudscape-design/components/box";
import Button from "@cloudscape-design/components/button";
import Header from "@cloudscape-design/components/header";
import SpaceBetween from "@cloudscape-design/components/space-between";
import StatusIndicator from "@cloudscape-design/components/status-indicator";
import Table from "@cloudscape-design/components/table";
import {
    BucketValidationCheck,
    checkLabel,
    checkResultDisplay,
    dateOnly,
} from "./bucketRegistrations";
import { ValidationRunState } from "./useValidationRun";

const RUN_STATE_DISPLAY: Record<
    string,
    { label: string; type: "success" | "error" | "in-progress" | "info" }
> = {
    running: { label: "Running", type: "in-progress" },
    passed: { label: "Passed", type: "success" },
    failed: { label: "Failed", type: "error" },
};

const timeOf = (value: string | null | undefined): string | null => {
    if (!value || Number.isNaN(Date.parse(value))) return null;
    return `${dateOnly(value)} ${new Date(value).toISOString().slice(11, 19)} UTC`;
};

export interface ValidationPanelProps {
    run: ValidationRunState;
    /** Why a run cannot be started (the route listing or the row's state); undefined allows it. */
    runDisabledReason?: string;
}

/**
 * The validation report of one registration: the latest run's state and its checks, each with the
 * result and the fixed reason the API gives, and the button that starts a run (spec 6, 13). The page
 * reads the report from the API only; it judges no check itself.
 */
const ValidationPanel: React.FC<ValidationPanelProps> = ({ run, runDisabledReason }) => {
    const { validation, polling, starting, error, note } = run;
    const busy = polling || starting;
    const state = validation ? RUN_STATE_DISPLAY[validation.state] : undefined;
    const finished = timeOf(validation?.finishedAt);
    return (
        <SpaceBetween size="m">
            {error && (
                <Alert type="error" statusIconAriaLabel="Error" data-testid="validation-error">
                    {error}
                </Alert>
            )}
            {note && (
                <Alert type="info" statusIconAriaLabel="Info" data-testid="validation-note">
                    {note}
                </Alert>
            )}
            {validation && validation.current === false && validation.state !== "running" && (
                <Alert type="warning" statusIconAriaLabel="Warning" data-testid="validation-stale">
                    The settings changed after this run. Run the validation again before you enable
                    the bucket.
                </Alert>
            )}
            <Table<BucketValidationCheck>
                variant="embedded"
                data-testid="validation-report"
                header={
                    <Header
                        variant="h3"
                        description={
                            validation
                                ? finished
                                    ? `Finished ${finished}.`
                                    : "The run has not finished."
                                : "No validation has run for this bucket yet."
                        }
                        actions={
                            <SpaceBetween direction="horizontal" size="xs">
                                <Button
                                    iconName="refresh"
                                    variant="icon"
                                    ariaLabel="Refresh the validation report"
                                    onClick={() => void run.refresh()}
                                    disabled={busy}
                                />
                                <Button
                                    onClick={() => void run.start()}
                                    loading={busy}
                                    disabled={!!runDisabledReason}
                                    disabledReason={runDisabledReason}
                                    data-testid="run-validation-button"
                                >
                                    Run validation
                                </Button>
                            </SpaceBetween>
                        }
                    >
                        Validation{" "}
                        {state ? (
                            <StatusIndicator type={state.type} wrapText={false}>
                                {state.label}
                            </StatusIndicator>
                        ) : null}
                    </Header>
                }
                items={validation?.checks ?? []}
                loading={busy && !(validation?.checks ?? []).length}
                loadingText="Running the checks..."
                trackBy="check"
                wrapLines
                columnDefinitions={[
                    {
                        id: "check",
                        header: "Check",
                        cell: (item) => checkLabel(item.check),
                    },
                    {
                        id: "result",
                        header: "Result",
                        cell: (item) => {
                            const display = checkResultDisplay(item.result);
                            return (
                                <StatusIndicator type={display.type} wrapText={false}>
                                    {display.label}
                                </StatusIndicator>
                            );
                        },
                    },
                    {
                        id: "reason",
                        header: "Reason",
                        cell: (item) => item.reason || "-",
                    },
                ]}
                empty={
                    <Box textAlign="center" color="inherit" padding="s">
                        {validation?.state === "running"
                            ? "The checks are running."
                            : "No checks to show."}
                    </Box>
                }
            />
        </SpaceBetween>
    );
};

export default ValidationPanel;
