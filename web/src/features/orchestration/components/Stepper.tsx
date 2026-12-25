/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import { BusyButton } from "./BusyControls";

interface StepperStep {
    id: string;
    label: string;
    /**
     * A step before the current one that was passed without its result (a validation that did not
     * run): it is never shown as done. It keeps its number and the neutral badge, shows `status`
     * after its label, and carries `reason` as its description and title.
     */
    incomplete?: { status: string; reason?: string };
}

interface StepperProps {
    steps: StepperStep[];
    current: string;
    /** Called with a step's id when its row is clicked; when absent every row is inert. */
    onJumpTo?: (stepId: string) => void;
    /** Which steps may be jumped to. Defaults to the steps before the current one. */
    canJumpTo?: (stepId: string) => boolean;
    /**
     * Whether the form's request is in flight. The step buttons then keep focus, carry
     * `aria-disabled` and the busy look, and a press does nothing (see `BusyButton`).
     */
    busy?: boolean;
}

/**
 * The wizard progress strip. With `onJumpTo` the reachable steps render as buttons, so a completed
 * step can be reopened without walking Back through the ones between.
 *
 * Below the `sm` breakpoint only the current step shows its label; the others keep theirs for
 * assistive technology (`sr-only`), so a five-step wizard fits a phone-width page. The strip also
 * wraps rather than widening the page when the labels still do not fit.
 */
const Stepper: React.FC<StepperProps> = ({ steps, current, onJumpTo, canJumpTo, busy = false }) => {
    const currentIndex = steps.findIndex((step) => step.id === current);

    return (
        <div className="flex min-w-0 flex-wrap items-center gap-x-1 gap-y-2 sm:gap-2">
            {steps.map((step, index) => {
                const isCurrent = step.id === current;
                const isIncomplete = !isCurrent && index < currentIndex && !!step.incomplete;
                const isCompleted = index < currentIndex && !isIncomplete;
                const jumpable =
                    !!onJumpTo &&
                    !isCurrent &&
                    (canJumpTo ? canJumpTo(step.id) : index < currentIndex);
                // A step button's name starts with the text it shows (Label in Name, #1592): the
                // badge's number and the label, then what the button does. A completed step's badge
                // is a check mark, a symbol rather than text, so in a step button it is hidden from
                // assistive technology and the name starts with the label.
                const badgeNumber = isCompleted ? "" : `${index + 1} `;
                const incompleteStatus = isIncomplete ? step.incomplete?.status : undefined;
                const incompleteReason = isIncomplete ? step.incomplete?.reason : undefined;
                const badge = (
                    <div
                        aria-hidden={(jumpable && isCompleted) || undefined}
                        className={`flex shrink-0 items-center justify-center w-8 h-8 rounded-full text-sm font-medium ${
                            isCurrent
                                ? "bg-blue-600 text-white"
                                : isCompleted
                                ? "bg-green-600 text-white"
                                : "bg-gray-300 dark:bg-gray-700 text-text-secondary"
                        }`}
                    >
                        {isCompleted ? "✓" : index + 1}
                    </div>
                );
                const label = (
                    <span
                        className={`text-sm ${
                            isCurrent ? "min-w-0 break-words" : "sr-only sm:not-sr-only"
                        } ${
                            isCurrent
                                ? "font-semibold text-text-primary"
                                : isCompleted
                                ? "text-text-primary"
                                : "text-text-secondary"
                        }`}
                    >
                        {step.label}
                        {incompleteStatus && (
                            <span className="ml-1.5 text-xs font-normal text-text-secondary">
                                {incompleteStatus}
                            </span>
                        )}
                    </span>
                );

                return (
                    <React.Fragment key={step.id}>
                        {jumpable ? (
                            <BusyButton
                                busy={busy}
                                onClick={() => onJumpTo?.(step.id)}
                                aria-label={`${badgeNumber}${step.label}${
                                    incompleteStatus ? ` ${incompleteStatus}` : ""
                                }: go to step ${index + 1}`}
                                aria-description={incompleteReason}
                                title={incompleteReason}
                                className="flex min-w-0 items-center gap-2 rounded-md px-1 py-0.5 hover:bg-surface-hover focus:outline-none focus:ring-2 focus:ring-blue-500"
                            >
                                {badge}
                                {/* A space between the badge and the label, so the button's text reads
                                    "2 Pipeline overrides" rather than "2Pipeline overrides" to a tool
                                    that joins its text nodes without a separator (axe-core's
                                    label-content-name-mismatch, #1592). A white-space-only run between
                                    flex items is not rendered, so nothing moves on screen. */}{" "}
                                {label}
                            </BusyButton>
                        ) : (
                            <div
                                className="flex min-w-0 items-center gap-2 px-1 py-0.5"
                                aria-current={isCurrent ? "step" : undefined}
                                aria-description={incompleteReason}
                                title={incompleteReason}
                            >
                                {badge}
                                {label}
                            </div>
                        )}
                        {index < steps.length - 1 && (
                            <div
                                className={`w-3 sm:w-8 h-0.5 shrink-0 ${
                                    isCompleted ? "bg-green-600" : "bg-gray-300 dark:bg-gray-700"
                                }`}
                            />
                        )}
                    </React.Fragment>
                );
            })}
        </div>
    );
};

export default Stepper;
