/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import Callout from "../../orchestration/components/Callout";
import RefreshButton from "../../orchestration/components/RefreshButton";
import InfoTooltip from "../../orchestration/components/InfoTooltip";
import { btnPrimary, btnSecondary } from "../../orchestration/components/controlStyles";
import {
    EMPTY_VALUE,
    RUN_STATE_DISPLAY,
    RUN_STATE_PASSED,
    RUN_STATE_RUNNING,
    TOAST_TEXT,
    VALIDATION_TEXT,
} from "../constants";
import {
    BucketValidation,
    checkHelp,
    checkLabel,
    checkResult,
    checkResultDisplay,
    dateOnly,
    failedChecks,
    notRunChecks,
    timeOnly,
} from "../bucketRegistrations";
import { ValidationRunOutcome, ValidationRunState } from "../useValidationRun";
import { ToastFlow, useToastFlow } from "../useToastFlow";
import { ActionButton, TonePill } from "./BucketParts";
import { breakAnywhere, card, sectionTitle } from "./bucketStyles";

const timeOf = (value: string | null | undefined): string | null => {
    const day = dateOnly(value);
    const time = timeOnly(value);
    return day && time ? VALIDATION_TEXT.timeUtc(day, time) : null;
};

/** "1 check failed: Layout", by the checks' names, or null when none failed. */
const failedText = (validation: BucketValidation | null | undefined): string | null => {
    const failed = failedChecks(validation).map((check) => checkLabel(check.check));
    return failed.length > 0 ? VALIDATION_TEXT.failedChecks(failed) : null;
};

/**
 * The information control beside a check's name: what the check verifies and what the bucket needs to
 * pass it (`CHECK_HELP`), or nothing for a check id the page does not know.
 */
export const CheckHelp: React.FC<{ check: string }> = ({ check }) => {
    const help = checkHelp(check);
    if (!help) return null;
    return (
        <InfoTooltip
            label={VALIDATION_TEXT.checkHelpLabel(checkLabel(check))}
            text={
                <span className="block space-y-1.5" data-testid="check-help">
                    <span className="block">
                        <span className="font-semibold">{VALIDATION_TEXT.checkHelpChecks}</span>{" "}
                        {help.checks}
                    </span>
                    <span className="block">
                        <span className="font-semibold">{VALIDATION_TEXT.checkHelpToPass}</span>{" "}
                        {help.toPass}
                    </span>
                </span>
            }
        />
    );
};

export interface ValidationReportProps {
    run: ValidationRunState;
    /** The registration's location, for the toasts the run raises. */
    location: string;
    /** Why a run cannot be started (the route listing or the row's state); undefined allows it. */
    runDisabledReason?: string;
    /** The run button's emphasis: primary where it is the surface's main action (the dialog). */
    emphasis?: "primary" | "secondary";
    /**
     * The toast flow the run's toasts belong to (the wizard's, so a run's toast replaces the register
     * toast); without it the report keeps a flow of its own, so a run's result replaces its start.
     */
    toastFlow?: ToastFlow;
}

/**
 * The validation report of one registration: the latest run's state and its checks, each with the
 * result and the fixed reason the API gives, and the button that starts a run. The page reads the
 * report from the API only; it judges no check itself. Starting a run, a refusal and the end of a
 * run this page started are confirmed with a toast, each replacing the flow's earlier one; the report
 * itself shows the result in place. A run going that the page did not start is followed to its end
 * (`useValidationRun`), with Run validation greyed and the reason meanwhile, and raises no toast.
 */
const ValidationReport: React.FC<ValidationReportProps> = ({
    run,
    location,
    runDisabledReason,
    emphasis = "secondary",
    toastFlow,
}) => {
    const ownFlow = useToastFlow();
    const toast = toastFlow ?? ownFlow;
    const { validation, polling, following, starting, error, note } = run;
    const busy = polling || starting;
    // A run the page follows (started elsewhere) greys the button with the reason; the caller's
    // reason (the route listing, the row's state) comes first.
    const runReason = runDisabledReason ?? (following ? VALIDATION_TEXT.runGoing : undefined);
    const state = validation ? RUN_STATE_DISPLAY[validation.state] : undefined;
    const finished = timeOf(validation?.finishedAt);
    const checks = validation?.checks ?? [];
    // Above the list, so the checks to fix are named first, also where the list runs below the fold.
    const failedSummary = validation?.state !== RUN_STATE_RUNNING ? failedText(validation) : null;
    const notRunCount = notRunChecks(validation).length;

    const onOutcome = (outcome: ValidationRunOutcome) => {
        if (outcome.kind === "started") {
            toast.info(TOAST_TEXT.validationStarted, { description: location });
        } else if (outcome.kind === "refused") {
            toast.error(TOAST_TEXT.validationStartFailed, {
                description: TOAST_TEXT.about(location, outcome.message),
            });
        } else if (outcome.kind === "finished") {
            if (outcome.validation.state === RUN_STATE_PASSED) {
                toast.success(TOAST_TEXT.validationPassed, { description: location });
            } else {
                // Only the checks that failed count; the ones that did not run because of them do not.
                toast.warning(TOAST_TEXT.validationDidNotPass, {
                    description: TOAST_TEXT.about(location, failedText(outcome.validation)),
                });
            }
        }
    };

    return (
        <section
            className={card}
            data-testid="validation-report"
            aria-busy={busy || following || undefined}
        >
            <div className="orch-outline flex flex-wrap items-center justify-between gap-3 border-b border-border-default px-4 py-3">
                <div className="min-w-0">
                    <div className="flex flex-wrap items-center gap-2">
                        <h3 className={sectionTitle}>{VALIDATION_TEXT.heading}</h3>
                        {state && (
                            <TonePill
                                tone={state.tone}
                                label={state.label}
                                testId="validation-state"
                            />
                        )}
                    </div>
                    <p className="mt-0.5 text-xs text-text-secondary">
                        {validation
                            ? finished
                                ? VALIDATION_TEXT.finished(finished)
                                : VALIDATION_TEXT.notFinished
                            : VALIDATION_TEXT.none}
                    </p>
                </div>
                <div className="flex items-center gap-2">
                    <RefreshButton
                        onClick={() => void run.refresh()}
                        busy={busy}
                        ariaLabel={VALIDATION_TEXT.refresh}
                    />
                    <ActionButton
                        onClick={() => void run.start(onOutcome)}
                        busy={busy}
                        busyLabel={VALIDATION_TEXT.running}
                        disabledReason={runReason}
                        className={emphasis === "primary" ? btnPrimary : btnSecondary}
                        testId="run-validation-button"
                    >
                        {VALIDATION_TEXT.run}
                    </ActionButton>
                </div>
            </div>
            {(error ||
                note ||
                (validation?.current === false && validation.state !== RUN_STATE_RUNNING)) && (
                <div className="space-y-2 px-4 pt-3">
                    {error && (
                        <div data-testid="validation-error">
                            <Callout tone="error" role="alert">
                                <span className={breakAnywhere}>{error}</span>
                            </Callout>
                        </div>
                    )}
                    {note && (
                        <div data-testid="validation-note">
                            <Callout tone="info">{note}</Callout>
                        </div>
                    )}
                    {validation?.current === false && validation.state !== RUN_STATE_RUNNING && (
                        <div data-testid="validation-stale">
                            <Callout tone="warning">{VALIDATION_TEXT.stale}</Callout>
                        </div>
                    )}
                </div>
            )}
            {failedSummary && (
                <p
                    className="orch-outline border-b border-border-default px-4 py-2.5 text-sm text-text-primary"
                    data-testid="validation-summary"
                >
                    <span className="font-medium">{failedSummary}.</span>
                    {notRunCount > 0 && (
                        <>
                            {" "}
                            {VALIDATION_TEXT.notRunChecks(
                                notRunCount,
                                failedChecks(validation).length
                            )}
                        </>
                    )}
                </p>
            )}
            {checks.length > 0 ? (
                <ul aria-label={VALIDATION_TEXT.checksLabel} className="m-0 list-none p-0">
                    {checks.map((item) => {
                        const display = checkResultDisplay(checkResult(item));
                        return (
                            // One baseline for the check's name, its result pill and the reason (a
                            // reason that wraps keeps its first line on it), as the header's title and
                            // pill share one line.
                            <li
                                key={item.check}
                                className="orch-outline flex flex-col gap-1 border-t border-border-default px-4 py-2.5 first:border-t-0 sm:flex-row sm:items-baseline sm:gap-4"
                                data-testid="validation-check"
                            >
                                {/* The information control sits on the name's line, after it; the
                                name's column keeps its width, so the pills and reasons stay aligned. */}
                                <span className="flex items-center gap-1.5 text-sm font-medium text-text-primary sm:w-48 sm:shrink-0">
                                    <span data-testid="validation-check-name">
                                        {checkLabel(item.check)}
                                    </span>
                                    <CheckHelp check={item.check} />
                                </span>
                                <span className="sm:w-28 sm:shrink-0">
                                    <TonePill tone={display.tone} label={display.label} />
                                </span>
                                <span
                                    className={`min-w-0 text-sm text-text-secondary ${breakAnywhere}`}
                                >
                                    {item.reason || EMPTY_VALUE}
                                </span>
                            </li>
                        );
                    })}
                </ul>
            ) : (
                <p role="status" className="px-4 py-6 text-center text-sm text-text-secondary">
                    {busy || validation?.state === RUN_STATE_RUNNING
                        ? VALIDATION_TEXT.checksRunning
                        : VALIDATION_TEXT.noChecks}
                </p>
            )}
        </section>
    );
};

export default ValidationReport;
