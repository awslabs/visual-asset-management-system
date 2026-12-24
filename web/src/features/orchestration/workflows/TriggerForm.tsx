/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import { useTemplates } from "../api/queries";
import StringListInput from "../components/StringListInput";
import InfoTooltip from "../components/InfoTooltip";
import { BusyButton } from "../components/BusyControls";
import { useFocusHandOff } from "../components/useFocusHandOff";
import type { SpecifiedPipelineRef } from "../types";
import Callout from "../components/Callout";
import Synonyms from "../../../synonyms";
import {
    excludeCapabilitiesProblem,
    isUploadSessionDraft,
    limitValue,
    overlapWarning,
    sessionFieldProblems,
    typeLabel,
    validateDraft,
} from "./triggerDraft";
import type { TriggerDraft } from "./triggerDraft";
import type { WorkflowTrigger } from "../types";
import {
    UPLOAD_SESSION_SIZE_UNITS,
    UPLOAD_SESSION_TRIGGER_MAX_RUNS,
} from "../../../common/constants/uploadSessionTrigger";
import type {
    UploadSessionFileMatchMode,
    UploadSessionOutcome,
    UploadSessionSizeUnit,
} from "../../../common/constants/uploadSessionTrigger";
import { triggerBtnPrimary, triggerBtnSecondary, triggerCell } from "./triggerStyles";

/**
 * Per-pipeline default-template dropdown for the trigger form. Queries that pipeline's templates so
 * the user picks by name instead of typing a template id. Value/onChange operate on the templateId.
 */
const PipelineTemplateSelect: React.FC<{
    pipelineDatabaseId: string;
    pipelineId: string;
    value: string;
    onChange: (templateId: string) => void;
}> = ({ pipelineDatabaseId, pipelineId, value, onChange }) => {
    const { data: templates = [], isLoading } = useTemplates(pipelineDatabaseId, pipelineId);
    return (
        <select
            value={value}
            aria-label={`Default template for ${pipelineDatabaseId}:${pipelineId}`}
            onChange={(e) => onChange(e.target.value)}
            className="orch-outline w-full box-border px-3 py-2 border border-border-input rounded bg-surface-input text-text-primary text-sm"
        >
            <option value="">
                {isLoading ? "Loading templates…" : "None (choose at run time)"}
            </option>
            {/* A stored default the pipeline no longer has stays visible and selected, so an
                unchanged save keeps it and the user can see it and pick another. */}
            {!isLoading && value && !templates.some((t) => t.templateId === value) && (
                <option value={value}>Missing template {value}</option>
            )}
            {templates.map((t) => (
                <option key={t.templateId} value={t.templateId}>
                    {t.templateName}
                </option>
            ))}
        </select>
    );
};

interface TriggerFormProps {
    draft: TriggerDraft;
    onChange: (draft: TriggerDraft) => void;
    onSave: () => void;
    onCancel: () => void;
    isSaving: boolean;
    /** Shown inline above the fields: a rejection names the offending template or sibling trigger. */
    saveError: string | null;
    pipelineRefs: SpecifiedPipelineRef[];
    /** Keys already in use, so adding under a taken key is refused rather than replacing a sibling. */
    existingKeys: string[];
    /**
     * True for a system workflow's trigger: only `enabled` may change, so the name, filters and
     * templates are shown read-only (the backend answers 400 to any other change).
     */
    locked?: boolean;
    /** The workflow's other triggers, for the advisory about a file upload and a session trigger both firing. */
    siblingTriggers?: WorkflowTrigger[];
    /**
     * Names the element focus moves to when the form closes while focus is inside it; none leaves
     * focus to the browser.
     */
    focusAfterSave?: () => HTMLElement | null | undefined;
}

/**
 * The add/edit form for one trigger. Controlled: the owner holds the draft and decides what Save
 * does — a PUT for a stored workflow, a list update for one that is not created yet.
 */
const TriggerForm: React.FC<TriggerFormProps> = ({
    draft,
    onChange,
    onSave,
    onCancel,
    isSaving,
    saveError,
    pipelineRefs,
    existingKeys,
    locked = false,
    siblingTriggers = [],
    focusAfterSave,
}) => {
    const formRef = useFocusHandOff<HTMLDivElement>(() => focusAfterSave?.());
    const editing = !!draft.editingKey;
    const { triggerIdInvalid, keyCollides } = validateDraft(draft, existingKeys);
    const isSession = isUploadSessionDraft(draft);
    const sessionProblems = sessionFieldProblems(draft);
    const hasSessionProblem = Object.keys(sessionProblems).length > 0;
    const overlap = overlapWarning(draft, siblingTriggers);

    return (
        <div
            ref={formRef}
            className="orch-outline border border-border-default rounded p-6 bg-surface-container"
        >
            <h2 className="text-xl font-semibold text-text-primary mb-4">
                {editing ? "Edit" : "Add"} {typeLabel(draft.baseType).toLowerCase()} trigger
            </h2>
            <div className="space-y-4">
                {saveError && (
                    <div className="p-3 bg-red-100 dark:bg-red-900/20 text-red-700 dark:text-red-400 rounded whitespace-pre-line">
                        {saveError}
                    </div>
                )}
                {locked && (
                    <div className="p-3 bg-blue-100 dark:bg-blue-900/20 text-blue-800 dark:text-blue-300 rounded">
                        <strong>System workflow:</strong> this trigger's filters and templates are
                        shipped with the deployment; only <em>Enabled</em> can be changed.
                    </div>
                )}

                {overlap && (
                    <Callout tone="warning" title="Runs on the same files twice" aria-live="polite">
                        <p className="mt-1">{overlap}</p>
                        <p className="mt-1">
                            Disable one of the triggers if that is not what you want.
                        </p>
                    </Callout>
                )}

                <div>
                    <label className="flex items-center gap-2">
                        <input
                            type="checkbox"
                            aria-label="Enabled"
                            checked={draft.enabled}
                            onChange={(e) => onChange({ ...draft, enabled: e.target.checked })}
                        />
                        <span className="text-sm font-medium text-text-primary">
                            {draft.enabled ? "Enabled" : "Disabled"}
                        </span>
                    </label>
                </div>

                <fieldset disabled={locked} className="m-0 p-0 border-0 min-w-0 space-y-4">
                    {/* The id is what allows a SECOND trigger of this type. Editing an existing trigger
                    cannot change it, because the id is part of the key that addresses the row. */}
                    <div>
                        <div className="flex items-center gap-1.5 text-sm font-medium mb-1 text-text-primary">
                            Trigger name
                            <InfoTooltip text="Leave empty for this workflow's first trigger of the type. Give a name to add another trigger of the same type with its own filters and templates — an upload runs the workflow once per matching trigger. Letters, numbers, hyphens and underscores (3-63)." />
                        </div>
                        <input
                            type="text"
                            aria-label="Trigger name"
                            value={draft.triggerId}
                            disabled={editing}
                            onChange={(e) => onChange({ ...draft, triggerId: e.target.value })}
                            placeholder="e.g. nightly (optional)"
                            aria-invalid={triggerIdInvalid || keyCollides}
                            aria-describedby={
                                [
                                    triggerIdInvalid ? "trigger-name-invalid" : "",
                                    keyCollides ? "trigger-name-taken" : "",
                                ]
                                    .filter(Boolean)
                                    .join(" ") || undefined
                            }
                            className="orch-outline w-full box-border px-3 py-2 border border-border-input rounded bg-surface-input text-text-primary text-sm disabled:opacity-60"
                        />
                        {triggerIdInvalid && (
                            <p id="trigger-name-invalid" className="mt-1 text-sm text-vams-error">
                                Letters, numbers, hyphens and underscores only (3-63).
                            </p>
                        )}
                        {keyCollides && (
                            <p id="trigger-name-taken" className="mt-1 text-sm text-vams-error">
                                This workflow already has a trigger with that name. Choose another —
                                saving would replace it.
                            </p>
                        )}
                    </div>

                    <div>
                        <div className="flex items-center gap-1.5 text-sm font-medium mb-1 text-text-primary">
                            {isSession
                                ? "Fire on session files matching — allow"
                                : "Fire on uploads matching — allow"}
                            <InfoTooltip text="The trigger fires only when an uploaded file matches an allow entry. Each entry may be an extension (*.glb), a file name, a path, or a wildcard." />
                        </div>
                        <StringListInput
                            ariaLabel="Add trigger allow filter"
                            disabled={locked}
                            value={draft.allow}
                            onChange={(allow) => onChange({ ...draft, allow })}
                            placeholder="e.g. *.glb  or  /models/*"
                        />
                    </div>

                    <div>
                        <div className="flex items-center gap-1.5 text-sm font-medium mb-1 text-text-primary">
                            {isSession
                                ? "Fire on session files matching — exclude"
                                : "Fire on uploads matching — exclude"}
                            <InfoTooltip text="Uploaded files matching an exclude entry never fire the trigger. Exclude takes precedence over allow." />
                        </div>
                        <StringListInput
                            ariaLabel="Add trigger exclude filter"
                            disabled={locked}
                            value={draft.exclude}
                            onChange={(exclude) => onChange({ ...draft, exclude })}
                            placeholder="e.g. *.tmp"
                        />
                    </div>

                    {isSession && (
                        <div
                            className="space-y-4 border border-border-default rounded p-4"
                            role="group"
                            aria-label="Upload session conditions"
                        >
                            <div>
                                <h3 className="text-sm font-semibold text-text-primary">
                                    When a session ends
                                </h3>
                                <p className="text-xs text-text-secondary mt-1">
                                    The workflow starts once per session, with the files that
                                    landed. A session that ends with errors or fails never fires it.
                                    One trigger starts at most {UPLOAD_SESSION_TRIGGER_MAX_RUNS}{" "}
                                    runs for one session.
                                </p>
                            </div>

                            <div>
                                <div className="flex items-center gap-1.5 text-sm font-medium mb-1 text-text-primary">
                                    <label htmlFor="trigger-outcome">Session outcome</label>
                                    <InfoTooltip text="Any completed session fires. Choose 'no skipped files' to fire only when every file was stored, or 'with skipped files' to fire only when at least one file was skipped." />
                                </div>
                                <select
                                    id="trigger-outcome"
                                    value={draft.outcome}
                                    onChange={(e) =>
                                        onChange({
                                            ...draft,
                                            outcome: e.target.value as UploadSessionOutcome,
                                        })
                                    }
                                    className="orch-outline w-full box-border px-3 py-2 border border-border-input rounded bg-surface-input text-text-primary text-sm"
                                >
                                    <option value="any">Any completed session</option>
                                    <option value="completed">
                                        Completed with no skipped files
                                    </option>
                                    <option value="completedWithSkips">
                                        Completed with skipped files
                                    </option>
                                </select>
                            </div>

                            <div>
                                <div className="flex items-center gap-1.5 text-sm font-medium mb-1 text-text-primary">
                                    <label htmlFor="trigger-match-mode">File match</label>
                                    <InfoTooltip text="Which landed files must pass the allow and exclude filters. 'Some file' fires when at least one passes and starts the run with the files that pass. 'Every file' fires only when all of them pass and starts the run with all of them." />
                                </div>
                                <select
                                    id="trigger-match-mode"
                                    value={draft.fileMatchMode}
                                    onChange={(e) =>
                                        onChange({
                                            ...draft,
                                            fileMatchMode: e.target
                                                .value as UploadSessionFileMatchMode,
                                        })
                                    }
                                    className="orch-outline w-full box-border px-3 py-2 border border-border-input rounded bg-surface-input text-text-primary text-sm"
                                >
                                    <option value="any">Some file matches the filters</option>
                                    <option value="all">Every file matches the filters</option>
                                </select>
                            </div>

                            <div>
                                <div className="flex items-center gap-1.5 text-sm font-medium mb-1 text-text-primary">
                                    <label htmlFor="trigger-asset-name">
                                        {Synonyms.Asset} name pattern
                                    </label>
                                    <InfoTooltip
                                        text={`Fire only for a session on an ${Synonyms.asset} whose name matches. * stands for any characters and ? for one. Leave empty for every ${Synonyms.asset}.`}
                                    />
                                </div>
                                <input
                                    id="trigger-asset-name"
                                    type="text"
                                    value={draft.assetNamePattern}
                                    onChange={(e) =>
                                        onChange({ ...draft, assetNamePattern: e.target.value })
                                    }
                                    placeholder="e.g. Chair*"
                                    aria-invalid={!!sessionProblems.assetNamePattern}
                                    aria-describedby={
                                        sessionProblems.assetNamePattern
                                            ? "trigger-asset-name-error"
                                            : undefined
                                    }
                                    className="orch-outline w-full box-border px-3 py-2 border border-border-input rounded bg-surface-input text-text-primary text-sm"
                                />
                                {sessionProblems.assetNamePattern && (
                                    <p
                                        id="trigger-asset-name-error"
                                        className="mt-1 text-sm text-vams-error"
                                    >
                                        {sessionProblems.assetNamePattern}
                                    </p>
                                )}
                            </div>

                            <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
                                {(
                                    [
                                        ["minFiles", "Minimum files", null],
                                        ["maxFiles", "Maximum files", null],
                                        ["minTotalBytes", "Minimum total size", "minTotalUnit"],
                                        ["maxTotalBytes", "Maximum total size", "maxTotalUnit"],
                                    ] as const
                                ).map(([field, label, unitField]) => {
                                    const problem = sessionProblems[field];
                                    const errorId = `trigger-${field}-error`;
                                    const hintId = `trigger-${field}-bytes`;
                                    const bytes = unitField ? limitValue(draft, field) : null;
                                    // The error, then the byte value the API will store, name the field.
                                    const describedBy =
                                        [problem ? errorId : "", bytes !== null ? hintId : ""]
                                            .filter(Boolean)
                                            .join(" ") || undefined;
                                    return (
                                        <div key={field}>
                                            <label
                                                htmlFor={`trigger-${field}`}
                                                className="block text-sm font-medium mb-1 text-text-primary"
                                            >
                                                {label}
                                            </label>
                                            <div className="flex gap-2">
                                                <input
                                                    id={`trigger-${field}`}
                                                    type="text"
                                                    inputMode={unitField ? "decimal" : "numeric"}
                                                    value={draft[field]}
                                                    onChange={(e) =>
                                                        onChange({
                                                            ...draft,
                                                            [field]: e.target.value,
                                                        })
                                                    }
                                                    placeholder={
                                                        unitField ? "no limit" : "no limit (files)"
                                                    }
                                                    aria-invalid={!!problem}
                                                    aria-describedby={describedBy}
                                                    className="orch-outline w-full min-w-0 box-border px-3 py-2 border border-border-input rounded bg-surface-input text-text-primary text-sm"
                                                />
                                                {unitField && (
                                                    <select
                                                        aria-label={`${label} unit`}
                                                        value={draft[unitField]}
                                                        onChange={(e) =>
                                                            onChange({
                                                                ...draft,
                                                                [unitField]: e.target
                                                                    .value as UploadSessionSizeUnit,
                                                            })
                                                        }
                                                        className="orch-outline box-border px-2 py-2 border border-border-input rounded bg-surface-input text-text-primary text-sm"
                                                    >
                                                        {UPLOAD_SESSION_SIZE_UNITS.map((u) => (
                                                            <option key={u.unit} value={u.unit}>
                                                                {u.unit}
                                                            </option>
                                                        ))}
                                                    </select>
                                                )}
                                            </div>
                                            {unitField && bytes !== null && (
                                                <p
                                                    id={hintId}
                                                    className="mt-1 text-xs text-text-secondary"
                                                >
                                                    = {bytes.toLocaleString("en-US")} bytes (1 KB =
                                                    1,024 bytes)
                                                </p>
                                            )}
                                            {problem && (
                                                <p
                                                    id={errorId}
                                                    className="mt-1 text-sm text-vams-error"
                                                >
                                                    {problem}
                                                </p>
                                            )}
                                        </div>
                                    );
                                })}
                            </div>
                        </div>
                    )}

                    <div>
                        <div className="flex items-center gap-1.5 text-sm font-medium mb-1 text-text-primary">
                            Skip assets with these capabilities
                            <InfoTooltip text="An upload to an asset that holds any of these capability ids does not fire this trigger. A manual run still works. Leave empty to fire for every matching upload. At most 16 ids." />
                        </div>
                        <StringListInput
                            ariaLabel="Add excluded asset capability"
                            disabled={locked}
                            value={draft.excludeAssetCapabilities}
                            onChange={(excludeAssetCapabilities) =>
                                onChange({ ...draft, excludeAssetCapabilities })
                            }
                            placeholder="capability id"
                            describedBy={
                                excludeCapabilitiesProblem(draft)
                                    ? "trigger-capabilities-error"
                                    : undefined
                            }
                        />
                        {excludeCapabilitiesProblem(draft) && (
                            <p
                                id="trigger-capabilities-error"
                                className="mt-1 text-sm text-vams-error"
                            >
                                {excludeCapabilitiesProblem(draft)}
                            </p>
                        )}
                    </div>

                    <div>
                        <label className="block text-sm font-medium mb-1 text-text-primary">
                            Default Template IDs (per pipeline)
                        </label>
                        <table className="orch-outline min-w-full border-collapse border border-border-default">
                            <thead className="bg-surface-secondary">
                                <tr>
                                    <th className={`${triggerCell} text-left`}>Pipeline</th>
                                    <th className={`${triggerCell} text-left`}>Default template</th>
                                </tr>
                            </thead>
                            <tbody>
                                {pipelineRefs.map((item, idx) => {
                                    const compositeKey = `${item.pipelineDatabaseId}:${item.pipelineId}`;
                                    return (
                                        <tr key={idx} className="hover:bg-surface-hover">
                                            <td className={triggerCell}>{compositeKey}</td>
                                            <td className={triggerCell}>
                                                {/* Pick by template name — the trigger stores the id. */}
                                                <PipelineTemplateSelect
                                                    pipelineDatabaseId={
                                                        item.pipelineDatabaseId || ""
                                                    }
                                                    pipelineId={item.pipelineId}
                                                    value={
                                                        draft.defaultTemplateIds[compositeKey] || ""
                                                    }
                                                    onChange={(templateId) =>
                                                        onChange({
                                                            ...draft,
                                                            defaultTemplateIds: {
                                                                ...draft.defaultTemplateIds,
                                                                [compositeKey]: templateId,
                                                            },
                                                        })
                                                    }
                                                />
                                            </td>
                                        </tr>
                                    );
                                })}
                            </tbody>
                        </table>
                    </div>
                </fieldset>

                <div className="flex justify-end gap-2">
                    <BusyButton busy={isSaving} onClick={onCancel} className={triggerBtnSecondary}>
                        Cancel
                    </BusyButton>
                    <BusyButton
                        onClick={onSave}
                        busy={isSaving}
                        busyLabel="Saving..."
                        disabled={triggerIdInvalid || keyCollides || hasSessionProblem}
                        className={`${triggerBtnPrimary} disabled:opacity-50`}
                    >
                        Save
                    </BusyButton>
                </div>
            </div>
        </div>
    );
};

export default TriggerForm;
