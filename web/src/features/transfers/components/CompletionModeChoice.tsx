/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React, { useId, useState } from "react";
import { COMPLETION_MODE_COPY, UPLOAD_FORM_COPY } from "../../../transfers/copy";
import { readCompletionMode, saveCompletionMode } from "../../../transfers/completionPreference";
import { uploadSessionsEnabled } from "../../../transfers";
import type { CompletionMode } from "../../../transfers/types";

const OPTIONS: CompletionMode[] = ["holdUntilComplete", "autoMove"];

/**
 * "How files are added" on the Create Asset and Add Files forms (#1528, owner UAT): one upload session that
 * adds every file when it completes (the default, recommended), or each file as it finishes. Shown as a
 * compact two-option segmented radio group with the chosen option's one-line help and a "Learn more"
 * disclosure that states both. The choice is the user's, remembered per user in this browser, and the
 * transfer queue reads it at hand-over. Shown only where uploads go through sessions.
 */
const CompletionModeChoice: React.FC<{ onChange?: (mode: CompletionMode) => void }> = ({
    onChange,
}) => {
    const [mode, setMode] = useState<CompletionMode>(() => readCompletionMode());
    const [more, setMore] = useState(false);
    const name = useId();
    if (!uploadSessionsEnabled()) return null;
    const choose = (next: CompletionMode) => {
        setMode(next);
        saveCompletionMode(next);
        onChange?.(next);
    };
    return (
        <div className="orchestration-root" data-testid="completion-mode-choice">
            <fieldset className="m-0 flex flex-col gap-2 border-0 p-0">
                <legend className="mb-1 p-0 text-sm font-bold text-text-primary">
                    {COMPLETION_MODE_COPY.legend}
                </legend>
                <div className="flex flex-wrap gap-2">
                    {OPTIONS.map((option) => {
                        const id = `${name}-${option}`;
                        const selected = mode === option;
                        return (
                            <label
                                key={option}
                                htmlFor={id}
                                className={`orch-outline flex cursor-pointer items-center gap-2 rounded-lg border px-3 py-2 text-sm font-semibold text-text-primary ${
                                    selected
                                        ? "border-blue-600 bg-surface-hover"
                                        : "border-border-input bg-surface-container hover:bg-surface-hover"
                                }`}
                            >
                                <input
                                    id={id}
                                    type="radio"
                                    name={name}
                                    value={option}
                                    checked={selected}
                                    onChange={() => choose(option)}
                                    aria-describedby={`${name}-help`}
                                    className="h-4 w-4 shrink-0 accent-blue-600 focus:outline-none focus-visible:ring-2 focus-visible:ring-blue-500"
                                />
                                {COMPLETION_MODE_COPY[option].label}
                            </label>
                        );
                    })}
                </div>
                <p id={`${name}-help`} className="m-0 text-xs text-text-secondary">
                    {COMPLETION_MODE_COPY[mode].help}{" "}
                    <button
                        type="button"
                        className="orch-outline rounded bg-transparent p-0 text-xs font-semibold text-vams-info hover:underline"
                        aria-expanded={more}
                        onClick={() => setMore(!more)}
                        data-testid="completion-mode-learn-more"
                    >
                        {more ? UPLOAD_FORM_COPY.learnMoreHide : UPLOAD_FORM_COPY.learnMore}
                    </button>
                </p>
                {more && (
                    <dl
                        className="orch-outline m-0 flex flex-col gap-2 rounded-lg border border-border-default bg-surface-container px-3 py-2"
                        data-testid="completion-mode-details"
                    >
                        {OPTIONS.map((option) => (
                            <div key={option}>
                                <dt className="text-xs font-semibold text-text-primary">
                                    {COMPLETION_MODE_COPY[option].label}
                                </dt>
                                <dd className="m-0 text-xs text-text-secondary">
                                    {COMPLETION_MODE_COPY[option].help}
                                </dd>
                            </div>
                        ))}
                    </dl>
                )}
            </fieldset>
        </div>
    );
};

export default CompletionModeChoice;
