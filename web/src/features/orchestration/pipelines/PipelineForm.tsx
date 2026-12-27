/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React, { useState } from "react";
import { useForm } from "react-hook-form";
import type { Pipeline, PipelineCreateRequest, ExecutionType } from "../types";
import {
    DEADLINE_JOB_SETTING_RANGES,
    DEADLINE_TEMPLATE_TYPES,
    omitBlankEventBus,
    pruneExecutionConfig,
    validatePipeline,
    withStoredWaitForCallback,
} from "./pipelineValidation";
import { useCreatePipeline, useUpdatePipeline } from "../api/queries";
import Dialog from "../components/Dialog";
import InfoTooltip from "../components/InfoTooltip";
import StringListInput from "../components/StringListInput";
import CollapsibleSection from "../components/CollapsibleSection";
import AssetSpanControl, {
    assetSpanFromScope,
    normalizeAssetScope,
} from "../components/AssetSpanControl";
import type { AssetScope } from "../components/AssetSpanControl";
import Breadcrumb from "../components/Breadcrumb";
import Stepper from "../components/Stepper";
import { btnPrimary, btnSecondary } from "../components/controlStyles";
import { BusyButton } from "../components/BusyControls";
import { DisabledReasonButton, DisabledReasonTooltip } from "../components/DisabledReason";
import { useAllowedRoutes } from "../permissions/useAllowedRoutes";
import { routeDisabledReason } from "../permissions/routeDisabledReason";
import { useFocusHandOff } from "../components/useFocusHandOff";
import { appCache } from "../../../services/appCache";
import { useToast, toastErrorMessage } from "../components/ToastProvider";
import {
    METADATA_LABELS,
    OPT_IN_METADATA_HELP,
    metadataEnabled,
} from "../wizard/resolveRestrictions";
import type { MetadataKey } from "../wizard/resolveRestrictions";

// The metadata-input toggles, in the order the form shows them: widest entity first, so the rows read
// database -> asset -> file as the containment they describe, then the two opt-in envelope sections
// (off unless set).
const METADATA_INPUT_FIELDS: { key: MetadataKey; label: string; info: string }[] = [
    {
        key: "databaseMetadata",
        label: METADATA_LABELS.databaseMetadata,
        info: "Include the metadata of each involved database. With input files these are the databases of the files' assets; a run with no input files reads the one database it names.",
    },
    {
        key: "assetMetadata",
        label: METADATA_LABELS.assetMetadata,
        info: "Include each input asset's asset-level metadata.",
    },
    {
        key: "fileMetadata",
        label: METADATA_LABELS.fileMetadata,
        info: "Include per-file metadata for each input file.",
    },
    {
        key: "fileAttributes",
        label: METADATA_LABELS.fileAttributes,
        info: "Include per-file attributes (the string-typed file attribute fields).",
    },
    {
        key: "assetFileMetadata",
        label: METADATA_LABELS.assetFileMetadata,
        info: OPT_IN_METADATA_HELP.assetFileMetadata,
    },
    {
        key: "metadataSchema",
        label: METADATA_LABELS.metadataSchema,
        info: OPT_IN_METADATA_HELP.metadataSchema,
    },
];

// Registration options for an optional numeric input: a blank field carries no value, so it is
// submitted as undefined rather than NaN.
const optionalNumberField = {
    setValueAs: (v: string) => (v === "" || v === undefined || v === null ? undefined : Number(v)),
};

// Validation-error keys that have a dedicated message element next to their field. Any other key is
// surfaced in the form-level summary so a save is never refused without feedback.
const MAPPED_ERROR_KEYS = new Set([
    "_form",
    "pipelineName",
    "category",
    "description",
    "executionConfig.executionType",
    "executionConfig.waitForCallback",
    "executionConfig.taskTimeout",
    "executionConfig.taskHeartbeatTimeout",
]);

// Per-type inline message elements, keyed by the execution type that renders them. A message is only
// reachable while its own type is selected, so an error on any other type's field has to fall through
// to the form-level summary rather than being silently suppressed by MAPPED_ERROR_KEYS.
const EXECUTION_TYPE_ERROR_KEYS: Record<ExecutionType, string[]> = {
    Lambda: ["executionConfig.lambda.resourceId"],
    SQS: ["executionConfig.sqs.queueUrl"],
    EventBridge: [
        "executionConfig.eventBridge.busArn",
        "executionConfig.eventBridge.source",
        "executionConfig.eventBridge.detailType",
    ],
    DeadlineCloud: [
        "executionConfig.deadlineCloud.farmId",
        "executionConfig.deadlineCloud.queueId",
        "executionConfig.deadlineCloud.priority",
        "executionConfig.deadlineCloud.maxRetriesPerTask",
        "executionConfig.deadlineCloud.maxFailedTasksCount",
        "executionConfig.deadlineCloud.templateType",
        "executionConfig.deadlineCloud.template",
    ],
};

// Deadline Cloud job-template dialects, with a blank entry for the createJob task's own default so a
// stored pipeline that never set one is not displayed as having chosen the first option.
const DEADLINE_TEMPLATE_TYPE_OPTIONS: { value: string; label: string }[] = [
    { value: "", label: "Default (YAML)" },
    ...DEADLINE_TEMPLATE_TYPES.map((type) => ({ value: type, label: type })),
];

// The four canonical asset-scope booleans, every one resolved. Used to seed a CREATE, where the author
// is choosing all four rules from nothing and the record should say so explicitly.
const completeAssetScope = (scope: AssetScope | undefined): Record<string, boolean> => {
    const normalized = normalizeAssetScope(scope);
    return {
        crossAssetAllowed: assetSpanFromScope(normalized) === "multiple",
        singleAssetOnly: assetSpanFromScope(normalized) === "single",
        wholeAssetAllowed: !!normalized.wholeAssetAllowed,
        folderAllowed: !!normalized.folderAllowed,
    };
};

const ASSET_SCOPE_KEYS = [
    "crossAssetAllowed",
    "singleAssetOnly",
    "wholeAssetAllowed",
    "folderAllowed",
] as const;

// Which rules a stored scope says nothing about, for the note beside the control.
const ASSET_SCOPE_RULE_LABELS: Record<(typeof ASSET_SCOPE_KEYS)[number], string> = {
    crossAssetAllowed: "cross-asset input",
    singleAssetOnly: "single-asset-only",
    wholeAssetAllowed: "whole-asset selection",
    folderAllowed: "folder selection",
};

const undeclaredAssetScopeRules = (scope: AssetScope | undefined): string[] => {
    const normalized = normalizeAssetScope(scope);
    return ASSET_SCOPE_KEYS.filter((key) => normalized[key] === undefined).map(
        (key) => ASSET_SCOPE_RULE_LABELS[key]
    );
};

/**
 * The scope to persist: exactly the rules the record declares, plus whichever ones this session set.
 *
 * The backend's pipeline-level check evaluates only the keys a scope DECLARES
 * (executionValidation._scope_errors with declared_only), so an omitted key defers to the workflow
 * gate while an explicit `false` denies at the pipeline. Resolving all four on save therefore turns a
 * registration that declares `{"wholeAsset": true}` into three additional pipeline-level denials —
 * breaking every multi-asset workflow that used it, from an edit to some unrelated field.
 * `AssetSpanControl` carries the incoming keys through and adds only the rule the admin changed, so
 * what it hands back is already the declared set.
 */
const declaredAssetScope = (scope: AssetScope | undefined): Record<string, boolean> => {
    const normalized = normalizeAssetScope(scope);
    const declared: Record<string, boolean> = {};
    ASSET_SCOPE_KEYS.forEach((key) => {
        if (normalized[key] !== undefined) declared[key] = !!normalized[key];
    });
    return declared;
};

// Page-wizard steps, in order. Module scope so onSubmit can gate on the final step.
const PIPELINE_STEPS = [
    { id: "basic", label: "Basic" },
    { id: "execution", label: "Execution" },
    { id: "settings", label: "Settings" },
];
const LAST_PIPELINE_STEP = PIPELINE_STEPS[PIPELINE_STEPS.length - 1].id;

// Which wizard step owns each inline error message, so a page-mode save failure lands on the step
// showing the offending field.
const errorStep = (key: string) =>
    key.startsWith("executionConfig.") ? "execution" : key === "_form" ? null : "basic";

/** The `aria-describedby` value naming the hint and error paragraphs that are on screen. */
const describedBy = (...ids: Array<string | false | undefined>): string | undefined =>
    ids.filter(Boolean).join(" ") || undefined;

const createDefaults = (): Partial<Pipeline> => ({
    pipelineName: "",
    category: "",
    description: "",
    enabled: true,
    executionConfig: {
        executionType: "Lambda",
        waitForCallback: "Disabled",
    },
    systemConfig: {
        inputFileArity: "one",
        // Seeded with all four keys so the create default is the same explicit declaration a
        // save persists, rather than an empty map the backend reads as declaring nothing.
        assetScope: completeAssetScope(undefined),
        metadataInputs: {},
        requireTemplate: false,
        allowCustomTemplateOverride: false,
        inputFileFilters: { allow: [], exclude: [] },
    },
});

interface PipelineFormProps {
    mode: "create" | "edit";
    databaseId: string;
    initial?: Partial<Pipeline>;
    onDone: () => void;
    /** "dialog" (default, modal) or "page" (full-page wizard with breadcrumb + stepper). */
    variant?: "dialog" | "page";
}

const PipelineForm: React.FC<PipelineFormProps> = ({
    mode,
    databaseId,
    initial,
    onDone,
    variant = "dialog",
}) => {
    const toast = useToast();
    const [isOpen, setIsOpen] = useState(true);
    const createMutation = useCreatePipeline();
    const updateMutation = useUpdatePipeline();
    const [validationErrors, setValidationErrors] = useState<Record<string, string>>({});
    // Non-blocking warnings returned alongside a successful save (e.g. a require-template pipeline
    // in an auto-trigger with no default template). The save succeeded; the user acknowledges them
    // before the form closes.
    const [saveWarnings, setSaveWarnings] = useState<string[]>([]);

    const config = appCache.getItem("config");
    const featuresEnabled = config?.featuresEnabled || [];
    // GovCloud is not re-checked here: getConfig() already refuses to synthesize a stack that enables
    // Deadline Cloud in GovCloud or any non-'aws' partition, so the feature flag cannot be present in
    // such a deployment.
    const showDeadlineCloud = featuresEnabled.includes("DEADLINECLOUD_PIPELINES");

    const isDeadlineCloudDisabled =
        mode === "edit" &&
        initial?.executionConfig?.executionType === "DeadlineCloud" &&
        !showDeadlineCloud;

    // A system pipeline (shipped by a vamsSchema bundle) accepts only `enabled` on update; every other
    // field is locked and the save sends nothing else.
    const isSystemPipeline = mode === "edit" && !!initial?.isSystem;
    // The View page of a system pipeline is open to every role that may read it; Enabled and Update
    // change the pipeline, so they follow the role's update route (web/CLAUDE.md 6.4: the route
    // check runs first). An ordinary pipeline's Edit is only offered with that route.
    const {
        loading: permissionsLoading,
        failed: permissionsFailed,
        can,
    } = useAllowedRoutes({
        databaseId,
    });
    const systemChangeDeniedReason = isSystemPipeline
        ? routeDisabledReason(
              permissionsLoading,
              !!permissionsFailed,
              can("PUT", "/database/{databaseId}/pipelines/{pipelineId}"),
              "Your role does not allow changing this pipeline."
          )
        : undefined;
    const pageTitle =
        mode === "create"
            ? "Create Pipeline"
            : isSystemPipeline
            ? "View Pipeline"
            : "Edit Pipeline";

    // Input-file filters are add-to lists (each entry an ext/path/name/wildcard), not comma text.
    const [allowFilters, setAllowFilters] = React.useState<string[]>(
        initial?.systemConfig?.inputFileFilters?.allow || []
    );
    const [excludeFilters, setExcludeFilters] = React.useState<string[]>(
        initial?.systemConfig?.inputFileFilters?.exclude || []
    );
    // Wizard step (page variant only). Dialog variant shows all sections at once.
    const [wizardStep, setWizardStep] = React.useState<string>("basic");

    const {
        register,
        handleSubmit,
        watch,
        setValue,
        reset,
        formState: { isSubmitting },
    } = useForm<Partial<Pipeline>>({
        // A stored pipeline without waitForCallback is seeded with the mode it runs with, so the
        // select neither shows nor saves its first option (Enabled) for it.
        defaultValues: withStoredWaitForCallback(initial) || createDefaults(),
    });

    const executionType = watch("executionConfig.executionType");
    const waitForCallback = watch("executionConfig.waitForCallback");
    const inputFileArity = watch("systemConfig.inputFileArity") || "one";
    const undeclaredRules = undeclaredAssetScopeRules(watch("systemConfig.assetScope"));
    // Each toggle's effective value: a key the stored map omits reads its builder default (ON for the four
    // metadata types, OFF for the opt-in sections), so a pipeline saved with a partial map is not shown
    // as having opted out of what it still gets.
    const storedMetadataInputs = watch("systemConfig.metadataInputs");
    const metadataInputs = React.useMemo(
        () =>
            Object.fromEntries(
                METADATA_INPUT_FIELDS.map(({ key }) => [
                    key,
                    metadataEnabled(storedMetadataInputs, key),
                ])
            ) as Record<MetadataKey, boolean>,
        [storedMetadataInputs]
    );

    React.useEffect(() => {
        if (executionType === "DeadlineCloud") {
            setValue("executionConfig.waitForCallback", "Enabled");
        }
    }, [executionType, setValue]);

    // Fields are seeded from `initial` at mount. A route change between two edit targets can swap
    // the prop without remounting the form, so every field is re-seeded when the pipeline identity
    // changes — otherwise the previous pipeline's values would be saved onto the new one.
    const seededPipelineId = React.useRef(initial?.pipelineId);
    const seededMode = React.useRef(mode);
    React.useEffect(() => {
        const nextId = initial?.pipelineId;
        if (nextId === seededPipelineId.current && mode === seededMode.current) return;
        seededPipelineId.current = nextId;
        seededMode.current = mode;
        reset(withStoredWaitForCallback(initial) || createDefaults());
        setAllowFilters(initial?.systemConfig?.inputFileFilters?.allow || []);
        setExcludeFilters(initial?.systemConfig?.inputFileFilters?.exclude || []);
        setValidationErrors({});
        setSaveWarnings([]);
        // A different target starts on the first step, not on the step the previous one was left on.
        setWizardStep("basic");
    }, [initial, mode, reset]);

    const onSubmit = async (data: Partial<Pipeline>) => {
        // A save that returned warnings leaves the form open on the acknowledge banner; the entity
        // already exists, so a further submit would create/update a second time.
        if (saveWarnings.length > 0) return;

        // In the page wizard only the final step saves. Any submit raised from an earlier step is
        // spurious — an Enter keypress in a text input, or a click that lands as the footer swaps
        // Next for Save — and would persist a half-configured pipeline, then navigate away before
        // the remaining steps were ever shown.
        if (variant === "page" && wizardStep !== LAST_PIPELINE_STEP) {
            return;
        }

        if (isSystemPipeline) {
            if (systemChangeDeniedReason) return;
            try {
                await updateMutation.mutateAsync({
                    databaseId,
                    pipelineId: initial?.pipelineId || "",
                    body: { enabled: !!data.enabled },
                });
                toast.success("Pipeline saved", {
                    description: initial?.pipelineName || undefined,
                });
                setIsOpen(false);
                onDone();
            } catch (err) {
                const message = toastErrorMessage(err, "Submission failed");
                setValidationErrors({ _form: message });
                toast.error("Save failed", { description: message });
            }
            return;
        }

        // Fields keep their values when unmounted (react-hook-form's shouldUnregister defaults to
        // false), so a form session that visited another execution type still carries that type's
        // sub-block. Pruning to the selected type is what the backend reads anyway, and it keeps a
        // value from an abandoned type out of both the validation and the request body. An empty
        // event-bus input is dropped rather than sent as "": no bus means the default event bus.
        const executionConfig = omitBlankEventBus(pruneExecutionConfig(data.executionConfig));

        const validation = validatePipeline({ ...data, executionConfig });
        if (!validation.ok) {
            const errors = (validation.errors as Record<string, string>) || {};
            setValidationErrors(errors);
            // Page mode saves from the last step, so move to the step holding the first message.
            const target = Object.keys(errors)
                .map(errorStep)
                .find((step) => !!step);
            if (variant === "page" && target) setWizardStep(target);
            return;
        }

        setValidationErrors({});

        const allow = allowFilters;
        const exclude = excludeFilters;

        // pipelineId is sent as null when the user did not supply one, so the backend auto-generates
        // it. An empty string is rejected (min_length=1), so never send "".
        const body: PipelineCreateRequest = {
            databaseId,
            pipelineId: data.pipelineId || null,
            pipelineName: data.pipelineName || "",
            category: data.category,
            description: data.description,
            enabled: data.enabled,
            executionConfig: executionConfig as PipelineCreateRequest["executionConfig"],
            systemConfig: {
                ...data.systemConfig,
                assetScope: declaredAssetScope(data.systemConfig?.assetScope),
                inputFileFilters: { allow, exclude },
            },
        };

        try {
            const result =
                mode === "create"
                    ? await createMutation.mutateAsync(body)
                    : await updateMutation.mutateAsync({
                          databaseId,
                          pipelineId: initial?.pipelineId || "",
                          // The update route takes the id from the path; the body must not carry a
                          // null id (the update model ignores it, but keep the payload honest).
                          body: { ...body, pipelineId: initial?.pipelineId },
                      });
            // The save succeeded. If the backend returned non-blocking warnings, show them and let
            // the user acknowledge before closing; otherwise close immediately.
            const warnings = (result as any)?.warnings;
            if (Array.isArray(warnings) && warnings.length > 0) {
                setSaveWarnings(warnings);
                toast.warning(mode === "create" ? "Pipeline created" : "Pipeline saved", {
                    description: warnings[0],
                });
            } else {
                // The form closes here, so the toast is the only confirmation the save landed.
                toast.success(mode === "create" ? "Pipeline created" : "Pipeline saved", {
                    description: body.pipelineName || undefined,
                });
                setIsOpen(false);
                onDone();
            }
        } catch (err) {
            // Kept as the form-level summary (it sits with the fields) AND raised as a toast, so a
            // rejection is visible even when the summary is scrolled out of view.
            const message = toastErrorMessage(err, "Submission failed");
            setValidationErrors({ _form: message });
            toast.error(mode === "create" ? "Create failed" : "Save failed", {
                description: message,
            });
        }
    };

    const handleClose = () => {
        setIsOpen(false);
        onDone();
    };

    // A save answered with warnings swaps Save for the Acknowledge banner; focus Save held moves there.
    const acknowledgeRef = React.useRef<HTMLButtonElement>(null);
    const saveRef = useFocusHandOff<HTMLButtonElement>(() => acknowledgeRef.current);

    const isPage = variant === "page";

    // Errors whose inline message element is not currently on screen, shown as a form-level summary.
    // A per-type field's message renders only under its own execution type, so an error carried by
    // another type would otherwise refuse the save with nothing displayed anywhere.
    const visibleErrorKeys = React.useMemo(() => {
        const keys = new Set(MAPPED_ERROR_KEYS);
        (EXECUTION_TYPE_ERROR_KEYS[executionType as ExecutionType] || []).forEach((key) =>
            keys.add(key)
        );
        return keys;
    }, [executionType]);
    const unmappedErrors = Object.entries(validationErrors).filter(
        ([key]) => !visibleErrorKeys.has(key)
    );

    // Page variant is a stepper wizard (mirrors the workflow builder). Dialog variant shows every
    // section at once. Each section maps to a step; the last step (settings) shows Save.
    const stepIndex = PIPELINE_STEPS.findIndex((s) => s.id === wizardStep);
    // In dialog mode all sections render; in page mode only the active step's section renders.
    const showSection = (id: string) => !isPage || wizardStep === id;
    const isLastStep = stepIndex === PIPELINE_STEPS.length - 1;

    // Per-step validity gate for the page wizard: the Basic step needs a name; the Execution step
    // needs the execution-type-specific required fields. Blocks Next until the step is valid. The
    // EventBridge bus is optional (the default event bus is used without one), so it is not gated.
    const pipelineNameVal = watch("pipelineName");
    const stepValid = (() => {
        if (wizardStep === "basic") return !!(pipelineNameVal || "").trim();
        if (wizardStep === "execution") {
            if (executionType === "SQS") return !!watch("executionConfig.sqs.queueUrl");
            if (executionType === "EventBridge")
                return !!(
                    watch("executionConfig.eventBridge.source") &&
                    watch("executionConfig.eventBridge.detailType")
                );
            if (executionType === "DeadlineCloud")
                return !!(
                    watch("executionConfig.deadlineCloud.farmId") &&
                    watch("executionConfig.deadlineCloud.queueId") &&
                    watch("executionConfig.deadlineCloud.template")
                );
            return true;
        }
        return true;
    })();

    const footerButtons = (
        <>
            <BusyButton busy={isSubmitting} onClick={handleClose} className={btnSecondary}>
                Cancel
            </BusyButton>
            {/* Page mode: Back/Next between steps, Save on the last. Dialog mode: single Save. */}
            {isPage && stepIndex > 0 && (
                <BusyButton
                    busy={isSubmitting}
                    onClick={() => setWizardStep(PIPELINE_STEPS[stepIndex - 1].id)}
                    className={btnSecondary}
                >
                    Back
                </BusyButton>
            )}
            {/* The Next and submit buttons carry distinct keys so React mounts a NEW DOM node when the
                step changes instead of reusing one and only swapping its `type`. Advancing onto the
                last step re-renders this footer during the Next click; a reused element would already
                be `type="submit"` by the time the browser completed that click, submitting the form
                and saving a half-configured pipeline before the last step was ever shown. */}
            {isPage && !isLastStep ? (
                <button
                    key="wizard-next"
                    type="button"
                    onClick={() => setWizardStep(PIPELINE_STEPS[stepIndex + 1].id)}
                    disabled={!stepValid}
                    className={btnPrimary}
                >
                    Next
                </button>
            ) : (
                !isDeadlineCloudDisabled &&
                saveWarnings.length === 0 &&
                (systemChangeDeniedReason ? (
                    <DisabledReasonButton
                        key="wizard-save"
                        disabledReason={systemChangeDeniedReason}
                        className={btnPrimary}
                    >
                        Update
                    </DisabledReasonButton>
                ) : (
                    <BusyButton
                        key="wizard-save"
                        ref={saveRef}
                        type="submit"
                        form="pipeline-form"
                        busy={isSubmitting}
                        busyLabel="Saving..."
                        className={btnPrimary}
                    >
                        {mode === "create" ? "Create" : "Update"}
                    </BusyButton>
                ))
            )}
        </>
    );

    const formBody = (
        <form id="pipeline-form" onSubmit={handleSubmit(onSubmit)} className="space-y-4">
            {isPage && <Stepper steps={PIPELINE_STEPS} current={wizardStep} />}
            {isDeadlineCloudDisabled && (
                <div className="p-3 bg-yellow-100 dark:bg-yellow-900/20 text-yellow-800 dark:text-yellow-300 rounded">
                    <strong>Read-only:</strong> This DeadlineCloud pipeline cannot be edited because
                    the DeadlineCloud feature is disabled on this system. You may delete it or
                    remove it from workflows.
                </div>
            )}
            {isSystemPipeline && (
                <div className="p-3 bg-blue-100 dark:bg-blue-900/20 text-blue-800 dark:text-blue-300 rounded">
                    <strong>System pipeline:</strong> shipped with the deployment and read-only
                    here. Only <em>Enabled</em> can be changed, and a redeploy re-asserts the
                    shipped values.
                </div>
            )}
            {validationErrors._form && (
                <div className="p-3 bg-red-100 dark:bg-red-900/20 text-red-700 dark:text-red-400 rounded whitespace-pre-line">
                    {validationErrors._form}
                </div>
            )}

            {unmappedErrors.length > 0 && (
                <div className="p-3 bg-red-100 dark:bg-red-900/20 text-red-700 dark:text-red-400 rounded">
                    <ul className="list-disc list-inside space-y-1">
                        {unmappedErrors.map(([key, message]) => (
                            <li key={key}>
                                {key}: {message}
                            </li>
                        ))}
                    </ul>
                </div>
            )}

            {saveWarnings.length > 0 && (
                <div className="p-3 bg-yellow-100 dark:bg-yellow-900/20 text-yellow-800 dark:text-yellow-300 rounded space-y-2">
                    <strong>Pipeline saved with warnings:</strong>
                    <ul className="list-disc list-inside space-y-1">
                        {saveWarnings.map((warning, idx) => (
                            <li key={idx}>{warning}</li>
                        ))}
                    </ul>
                    <button
                        ref={acknowledgeRef}
                        type="button"
                        onClick={() => {
                            setSaveWarnings([]);
                            setIsOpen(false);
                            onDone();
                        }}
                        className={btnPrimary}
                    >
                        Acknowledge
                    </button>
                </div>
            )}

            {showSection("basic") && (
                <CollapsibleSection
                    title="Basic information"
                    description="Name, category, description, and status."
                >
                    <fieldset
                        disabled={isSystemPipeline}
                        className={`m-0 p-0 border-0 min-w-0 space-y-4${
                            isSystemPipeline ? " [&_:disabled]:opacity-50" : ""
                        }`}
                    >
                        {/* Pipeline ID is auto-generated by the backend on create (prevents collisions); it
                        is not a user-entered field on the web. Shown read-only when editing. The CLI
                        keeps it as an optional override for CDK auto-registration. */}
                        {mode === "edit" && initial?.pipelineId && (
                            <div>
                                <label
                                    htmlFor="pipelineId"
                                    className="block text-sm font-medium mb-1"
                                >
                                    Pipeline ID
                                </label>
                                <input
                                    id="pipelineId"
                                    value={initial.pipelineId}
                                    disabled
                                    className="orch-outline w-full px-3 py-2 border border-border-input rounded bg-surface-secondary text-text-primary opacity-50"
                                />
                            </div>
                        )}

                        <div>
                            <label
                                htmlFor="pipelineName"
                                className="block text-sm font-medium mb-1"
                            >
                                Pipeline Name *
                            </label>
                            <input
                                id="pipelineName"
                                {...register("pipelineName")}
                                aria-invalid={!!validationErrors.pipelineName}
                                aria-describedby={describedBy(
                                    validationErrors.pipelineName && "pipelineName-error"
                                )}
                                disabled={isDeadlineCloudDisabled}
                                maxLength={256}
                                className="orch-outline w-full px-3 py-2 border border-border-input rounded bg-surface-input text-text-primary disabled:opacity-50"
                                placeholder="Pipeline name"
                            />
                            {validationErrors.pipelineName && (
                                <p id="pipelineName-error" className="text-vams-error text-sm mt-1">
                                    {validationErrors.pipelineName}
                                </p>
                            )}
                        </div>

                        <div>
                            <label htmlFor="category" className="block text-sm font-medium mb-1">
                                Category
                            </label>
                            <input
                                id="category"
                                {...register("category")}
                                aria-invalid={!!validationErrors.category}
                                aria-describedby={describedBy(
                                    validationErrors.category && "category-error"
                                )}
                                disabled={isDeadlineCloudDisabled}
                                maxLength={256}
                                className="orch-outline w-full px-3 py-2 border border-border-input rounded bg-surface-input text-text-primary disabled:opacity-50"
                                placeholder="e.g. 3D, GenAI"
                            />
                            {validationErrors.category && (
                                <p id="category-error" className="text-vams-error text-sm mt-1">
                                    {validationErrors.category}
                                </p>
                            )}
                        </div>

                        <div>
                            <label htmlFor="description" className="block text-sm font-medium mb-1">
                                Description
                            </label>
                            <textarea
                                id="description"
                                {...register("description")}
                                aria-invalid={!!validationErrors.description}
                                aria-describedby={describedBy(
                                    validationErrors.description && "description-error"
                                )}
                                disabled={isDeadlineCloudDisabled}
                                rows={3}
                                maxLength={1024}
                                className="orch-outline w-full px-3 py-2 border border-border-input rounded bg-surface-input text-text-primary disabled:opacity-50"
                                placeholder="Pipeline description"
                            />
                            {validationErrors.description && (
                                <p id="description-error" className="text-vams-error text-sm mt-1">
                                    {validationErrors.description}
                                </p>
                            )}
                        </div>
                    </fieldset>

                    <div className="flex items-center gap-2">
                        <DisabledReasonTooltip reason={systemChangeDeniedReason}>
                            <input
                                {...register("enabled")}
                                // React still reports a change for a cancelled click.
                                {...(systemChangeDeniedReason ? { onChange: () => undefined } : {})}
                                type="checkbox"
                                id="enabled"
                                disabled={isDeadlineCloudDisabled}
                                aria-disabled={systemChangeDeniedReason ? true : undefined}
                                aria-description={systemChangeDeniedReason}
                                // A denied change keeps the box focusable with its reason; the
                                // click is cancelled, so the box keeps its value.
                                onClick={
                                    systemChangeDeniedReason
                                        ? (event) => event.preventDefault()
                                        : undefined
                                }
                                className={
                                    systemChangeDeniedReason
                                        ? "opacity-50 cursor-not-allowed"
                                        : undefined
                                }
                            />
                        </DisabledReasonTooltip>
                        <label htmlFor="enabled" className="text-sm font-medium">
                            Enabled
                        </label>
                    </div>
                </CollapsibleSection>
            )}

            {showSection("execution") && (
                <CollapsibleSection
                    title="Execution configuration"
                    description="How the pipeline runs: execution type and its resource/callback settings."
                >
                    <fieldset
                        disabled={isSystemPipeline}
                        className={`m-0 p-0 border-0 min-w-0 space-y-4${
                            isSystemPipeline ? " [&_:disabled]:opacity-50" : ""
                        }`}
                    >
                        <div>
                            <label
                                htmlFor="executionType"
                                className="block text-sm font-medium mb-1"
                            >
                                Execution Type *
                            </label>
                            <select
                                id="executionType"
                                aria-invalid={!!validationErrors["executionConfig.executionType"]}
                                aria-describedby={describedBy(
                                    validationErrors["executionConfig.executionType"] &&
                                        "executionType-error"
                                )}
                                {...register("executionConfig.executionType")}
                                disabled={isDeadlineCloudDisabled}
                                className="orch-outline w-full px-3 py-2 border border-border-input rounded bg-surface-input text-text-primary disabled:opacity-50"
                            >
                                <option value="Lambda">Lambda</option>
                                <option value="SQS">SQS</option>
                                <option value="EventBridge">EventBridge</option>
                                {(showDeadlineCloud ||
                                    initial?.executionConfig?.executionType ===
                                        "DeadlineCloud") && (
                                    <option value="DeadlineCloud">DeadlineCloud</option>
                                )}
                            </select>
                            {validationErrors["executionConfig.executionType"] && (
                                <p
                                    id="executionType-error"
                                    className="text-vams-error text-sm mt-1"
                                >
                                    {validationErrors["executionConfig.executionType"]}
                                </p>
                            )}
                        </div>

                        {executionType === "Lambda" && (
                            <div>
                                <label
                                    htmlFor="lambdaResourceId"
                                    className="block text-sm font-medium mb-1"
                                >
                                    Lambda Resource ID
                                </label>
                                <input
                                    id="lambdaResourceId"
                                    aria-invalid={
                                        !!validationErrors["executionConfig.lambda.resourceId"]
                                    }
                                    aria-describedby={describedBy(
                                        !watch("executionConfig.lambda.resourceId") &&
                                            "lambdaResourceId-hint",
                                        validationErrors["executionConfig.lambda.resourceId"] &&
                                            "lambdaResourceId-error"
                                    )}
                                    {...register("executionConfig.lambda.resourceId")}
                                    disabled={isDeadlineCloudDisabled}
                                    className="orch-outline w-full px-3 py-2 border border-border-input rounded bg-surface-input text-text-primary disabled:opacity-50"
                                    placeholder="Lambda function ARN or name"
                                />
                                {validationErrors["executionConfig.lambda.resourceId"] && (
                                    <p
                                        id="lambdaResourceId-error"
                                        className="text-vams-error text-sm mt-1"
                                    >
                                        {validationErrors["executionConfig.lambda.resourceId"]}
                                    </p>
                                )}
                                {!watch("executionConfig.lambda.resourceId") && (
                                    <p
                                        id="lambdaResourceId-hint"
                                        className="text-text-secondary text-sm mt-1"
                                    >
                                        Leave blank to auto-provision a new Lambda
                                    </p>
                                )}
                            </div>
                        )}

                        {executionType === "SQS" && (
                            <div>
                                <label
                                    htmlFor="queueUrl"
                                    className="block text-sm font-medium mb-1"
                                >
                                    Queue URL *
                                </label>
                                <input
                                    id="queueUrl"
                                    aria-invalid={
                                        !!validationErrors["executionConfig.sqs.queueUrl"]
                                    }
                                    aria-describedby={describedBy(
                                        validationErrors["executionConfig.sqs.queueUrl"] &&
                                            "queueUrl-error"
                                    )}
                                    {...register("executionConfig.sqs.queueUrl")}
                                    disabled={isDeadlineCloudDisabled}
                                    className="orch-outline w-full px-3 py-2 border border-border-input rounded bg-surface-input text-text-primary disabled:opacity-50"
                                    placeholder="https://sqs.region.amazonaws.com/account/queue"
                                />
                                {validationErrors["executionConfig.sqs.queueUrl"] && (
                                    <p id="queueUrl-error" className="text-vams-error text-sm mt-1">
                                        {validationErrors["executionConfig.sqs.queueUrl"]}
                                    </p>
                                )}
                            </div>
                        )}

                        {executionType === "EventBridge" && (
                            <>
                                <div>
                                    <label
                                        htmlFor="busArn"
                                        className="block text-sm font-medium mb-1"
                                    >
                                        Event Bus ARN
                                    </label>
                                    <input
                                        id="busArn"
                                        aria-invalid={
                                            !!validationErrors["executionConfig.eventBridge.busArn"]
                                        }
                                        aria-describedby={describedBy(
                                            !watch("executionConfig.eventBridge.busArn") &&
                                                "busArn-hint",
                                            validationErrors[
                                                "executionConfig.eventBridge.busArn"
                                            ] && "busArn-error"
                                        )}
                                        {...register("executionConfig.eventBridge.busArn")}
                                        disabled={isDeadlineCloudDisabled}
                                        className="orch-outline w-full px-3 py-2 border border-border-input rounded bg-surface-input text-text-primary disabled:opacity-50"
                                        placeholder="arn:aws:events:region:account:event-bus/name"
                                    />
                                    {validationErrors["executionConfig.eventBridge.busArn"] && (
                                        <p
                                            id="busArn-error"
                                            className="text-vams-error text-sm mt-1"
                                        >
                                            {validationErrors["executionConfig.eventBridge.busArn"]}
                                        </p>
                                    )}
                                    {!watch("executionConfig.eventBridge.busArn") && (
                                        <p
                                            id="busArn-hint"
                                            className="text-text-secondary text-sm mt-1"
                                        >
                                            Leave empty to use the account&apos;s default event bus
                                        </p>
                                    )}
                                </div>
                                <div>
                                    <label
                                        htmlFor="source"
                                        className="block text-sm font-medium mb-1"
                                    >
                                        Source *
                                    </label>
                                    <input
                                        id="source"
                                        aria-invalid={
                                            !!validationErrors["executionConfig.eventBridge.source"]
                                        }
                                        aria-describedby={describedBy(
                                            validationErrors[
                                                "executionConfig.eventBridge.source"
                                            ] && "source-error"
                                        )}
                                        {...register("executionConfig.eventBridge.source")}
                                        disabled={isDeadlineCloudDisabled}
                                        className="orch-outline w-full px-3 py-2 border border-border-input rounded bg-surface-input text-text-primary disabled:opacity-50"
                                        placeholder="e.g. vams.pipeline"
                                    />
                                    {validationErrors["executionConfig.eventBridge.source"] && (
                                        <p
                                            id="source-error"
                                            className="text-vams-error text-sm mt-1"
                                        >
                                            {validationErrors["executionConfig.eventBridge.source"]}
                                        </p>
                                    )}
                                </div>
                                <div>
                                    <label
                                        htmlFor="detailType"
                                        className="block text-sm font-medium mb-1"
                                    >
                                        Detail Type *
                                    </label>
                                    <input
                                        id="detailType"
                                        aria-invalid={
                                            !!validationErrors[
                                                "executionConfig.eventBridge.detailType"
                                            ]
                                        }
                                        aria-describedby={describedBy(
                                            validationErrors[
                                                "executionConfig.eventBridge.detailType"
                                            ] && "detailType-error"
                                        )}
                                        {...register("executionConfig.eventBridge.detailType")}
                                        disabled={isDeadlineCloudDisabled}
                                        className="orch-outline w-full px-3 py-2 border border-border-input rounded bg-surface-input text-text-primary disabled:opacity-50"
                                        placeholder="e.g. PipelineExecution"
                                    />
                                    {validationErrors["executionConfig.eventBridge.detailType"] && (
                                        <p
                                            id="detailType-error"
                                            className="text-vams-error text-sm mt-1"
                                        >
                                            {
                                                validationErrors[
                                                    "executionConfig.eventBridge.detailType"
                                                ]
                                            }
                                        </p>
                                    )}
                                </div>
                            </>
                        )}

                        {executionType === "DeadlineCloud" && (
                            <>
                                <div>
                                    <label
                                        htmlFor="farmId"
                                        className="block text-sm font-medium mb-1"
                                    >
                                        Farm ID *
                                    </label>
                                    <input
                                        id="farmId"
                                        aria-invalid={
                                            !!validationErrors[
                                                "executionConfig.deadlineCloud.farmId"
                                            ]
                                        }
                                        aria-describedby={describedBy(
                                            validationErrors[
                                                "executionConfig.deadlineCloud.farmId"
                                            ] && "farmId-error"
                                        )}
                                        {...register("executionConfig.deadlineCloud.farmId")}
                                        disabled={isDeadlineCloudDisabled}
                                        className="orch-outline w-full px-3 py-2 border border-border-input rounded bg-surface-input text-text-primary disabled:opacity-50"
                                        placeholder="farm-..."
                                    />
                                    {validationErrors["executionConfig.deadlineCloud.farmId"] && (
                                        <p
                                            id="farmId-error"
                                            className="text-vams-error text-sm mt-1"
                                        >
                                            {
                                                validationErrors[
                                                    "executionConfig.deadlineCloud.farmId"
                                                ]
                                            }
                                        </p>
                                    )}
                                </div>
                                <div>
                                    <label
                                        htmlFor="queueId"
                                        className="block text-sm font-medium mb-1"
                                    >
                                        Queue ID *
                                    </label>
                                    <input
                                        id="queueId"
                                        aria-invalid={
                                            !!validationErrors[
                                                "executionConfig.deadlineCloud.queueId"
                                            ]
                                        }
                                        aria-describedby={describedBy(
                                            validationErrors[
                                                "executionConfig.deadlineCloud.queueId"
                                            ] && "queueId-error"
                                        )}
                                        {...register("executionConfig.deadlineCloud.queueId")}
                                        disabled={isDeadlineCloudDisabled}
                                        className="orch-outline w-full px-3 py-2 border border-border-input rounded bg-surface-input text-text-primary disabled:opacity-50"
                                        placeholder="queue-..."
                                    />
                                    {validationErrors["executionConfig.deadlineCloud.queueId"] && (
                                        <p
                                            id="queueId-error"
                                            className="text-vams-error text-sm mt-1"
                                        >
                                            {
                                                validationErrors[
                                                    "executionConfig.deadlineCloud.queueId"
                                                ]
                                            }
                                        </p>
                                    )}
                                </div>
                                <div>
                                    <label
                                        htmlFor="dcStorageProfileId"
                                        className="block text-sm font-medium mb-1"
                                    >
                                        Storage Profile ID
                                    </label>
                                    <input
                                        id="dcStorageProfileId"
                                        {...register(
                                            "executionConfig.deadlineCloud.storageProfileId"
                                        )}
                                        disabled={isDeadlineCloudDisabled}
                                        className="orch-outline w-full px-3 py-2 border border-border-input rounded bg-surface-input text-text-primary disabled:opacity-50"
                                    />
                                </div>
                                <div>
                                    <label
                                        htmlFor="dcPriority"
                                        className="block text-sm font-medium mb-1"
                                    >
                                        Priority
                                    </label>
                                    <input
                                        id="dcPriority"
                                        aria-invalid={
                                            !!validationErrors[
                                                "executionConfig.deadlineCloud.priority"
                                            ]
                                        }
                                        aria-describedby={describedBy(
                                            validationErrors[
                                                "executionConfig.deadlineCloud.priority"
                                            ] && "dcPriority-error"
                                        )}
                                        {...register(
                                            "executionConfig.deadlineCloud.priority",
                                            optionalNumberField
                                        )}
                                        type="number"
                                        min={0}
                                        max={DEADLINE_JOB_SETTING_RANGES.priority.max}
                                        disabled={isDeadlineCloudDisabled}
                                        className="orch-outline w-full px-3 py-2 border border-border-input rounded bg-surface-input text-text-primary disabled:opacity-50"
                                    />
                                    {validationErrors["executionConfig.deadlineCloud.priority"] && (
                                        <p
                                            id="dcPriority-error"
                                            className="text-vams-error text-sm mt-1"
                                        >
                                            {
                                                validationErrors[
                                                    "executionConfig.deadlineCloud.priority"
                                                ]
                                            }
                                        </p>
                                    )}
                                </div>
                                <div>
                                    <label
                                        htmlFor="dcMaxRetries"
                                        className="block text-sm font-medium mb-1"
                                    >
                                        Max Retries Per Task
                                    </label>
                                    <input
                                        id="dcMaxRetries"
                                        aria-invalid={
                                            !!validationErrors[
                                                "executionConfig.deadlineCloud.maxRetriesPerTask"
                                            ]
                                        }
                                        aria-describedby={describedBy(
                                            validationErrors[
                                                "executionConfig.deadlineCloud.maxRetriesPerTask"
                                            ] && "dcMaxRetries-error"
                                        )}
                                        {...register(
                                            "executionConfig.deadlineCloud.maxRetriesPerTask",
                                            optionalNumberField
                                        )}
                                        type="number"
                                        min={0}
                                        max={DEADLINE_JOB_SETTING_RANGES.maxRetriesPerTask.max}
                                        disabled={isDeadlineCloudDisabled}
                                        className="orch-outline w-full px-3 py-2 border border-border-input rounded bg-surface-input text-text-primary disabled:opacity-50"
                                    />
                                    {validationErrors[
                                        "executionConfig.deadlineCloud.maxRetriesPerTask"
                                    ] && (
                                        <p
                                            id="dcMaxRetries-error"
                                            className="text-vams-error text-sm mt-1"
                                        >
                                            {
                                                validationErrors[
                                                    "executionConfig.deadlineCloud.maxRetriesPerTask"
                                                ]
                                            }
                                        </p>
                                    )}
                                </div>
                                <div>
                                    <label
                                        htmlFor="dcMaxFailed"
                                        className="block text-sm font-medium mb-1"
                                    >
                                        Max Failed Tasks Count
                                    </label>
                                    <input
                                        id="dcMaxFailed"
                                        aria-invalid={
                                            !!validationErrors[
                                                "executionConfig.deadlineCloud.maxFailedTasksCount"
                                            ]
                                        }
                                        aria-describedby={describedBy(
                                            validationErrors[
                                                "executionConfig.deadlineCloud.maxFailedTasksCount"
                                            ] && "dcMaxFailed-error"
                                        )}
                                        {...register(
                                            "executionConfig.deadlineCloud.maxFailedTasksCount",
                                            optionalNumberField
                                        )}
                                        type="number"
                                        min={0}
                                        max={DEADLINE_JOB_SETTING_RANGES.maxFailedTasksCount.max}
                                        disabled={isDeadlineCloudDisabled}
                                        className="orch-outline w-full px-3 py-2 border border-border-input rounded bg-surface-input text-text-primary disabled:opacity-50"
                                    />
                                    {validationErrors[
                                        "executionConfig.deadlineCloud.maxFailedTasksCount"
                                    ] && (
                                        <p
                                            id="dcMaxFailed-error"
                                            className="text-vams-error text-sm mt-1"
                                        >
                                            {
                                                validationErrors[
                                                    "executionConfig.deadlineCloud.maxFailedTasksCount"
                                                ]
                                            }
                                        </p>
                                    )}
                                </div>
                                <div>
                                    <label
                                        htmlFor="dcTemplateType"
                                        className="block text-sm font-medium mb-1"
                                    >
                                        Template Type
                                    </label>
                                    <select
                                        id="dcTemplateType"
                                        aria-invalid={
                                            !!validationErrors[
                                                "executionConfig.deadlineCloud.templateType"
                                            ]
                                        }
                                        aria-describedby={describedBy(
                                            validationErrors[
                                                "executionConfig.deadlineCloud.templateType"
                                            ] && "dcTemplateType-error"
                                        )}
                                        {...register("executionConfig.deadlineCloud.templateType")}
                                        disabled={isDeadlineCloudDisabled}
                                        className="orch-outline w-full px-3 py-2 border border-border-input rounded bg-surface-input text-text-primary disabled:opacity-50"
                                    >
                                        {DEADLINE_TEMPLATE_TYPE_OPTIONS.map(({ value, label }) => (
                                            <option key={value} value={value}>
                                                {label}
                                            </option>
                                        ))}
                                    </select>
                                    {validationErrors[
                                        "executionConfig.deadlineCloud.templateType"
                                    ] && (
                                        <p
                                            id="dcTemplateType-error"
                                            className="text-vams-error text-sm mt-1"
                                        >
                                            {
                                                validationErrors[
                                                    "executionConfig.deadlineCloud.templateType"
                                                ]
                                            }
                                        </p>
                                    )}
                                </div>
                                <div>
                                    <div className="flex items-center gap-1.5 text-sm font-medium mb-1">
                                        <label htmlFor="dcTemplate">Job Template *</label>
                                        <InfoTooltip text="The Open Job Description job template submitted to Deadline Cloud. It must declare a string parameter for every Vams-prefixed value the workflow passes (VamsInputManifestS3Location and the rest of the shared envelope)." />
                                    </div>
                                    <textarea
                                        id="dcTemplate"
                                        aria-invalid={
                                            !!validationErrors[
                                                "executionConfig.deadlineCloud.template"
                                            ]
                                        }
                                        aria-describedby={describedBy(
                                            validationErrors[
                                                "executionConfig.deadlineCloud.template"
                                            ] && "dcTemplate-error"
                                        )}
                                        {...register("executionConfig.deadlineCloud.template")}
                                        disabled={isDeadlineCloudDisabled}
                                        rows={10}
                                        spellCheck={false}
                                        className="orch-outline w-full px-3 py-2 border border-border-input rounded bg-surface-input text-text-primary font-mono text-xs disabled:opacity-50"
                                        placeholder={
                                            "specificationVersion: jobtemplate-2023-09\nname: my-job\nparameterDefinitions:\n  - name: VamsInputManifestS3Location\n    type: STRING\nsteps: []"
                                        }
                                    />
                                    {validationErrors["executionConfig.deadlineCloud.template"] && (
                                        <p
                                            id="dcTemplate-error"
                                            className="text-vams-error text-sm mt-1"
                                        >
                                            {
                                                validationErrors[
                                                    "executionConfig.deadlineCloud.template"
                                                ]
                                            }
                                        </p>
                                    )}
                                </div>
                            </>
                        )}

                        <div>
                            <label
                                htmlFor="waitForCallback"
                                className="block text-sm font-medium mb-1"
                            >
                                Wait For Callback
                            </label>
                            <select
                                id="waitForCallback"
                                aria-invalid={!!validationErrors["executionConfig.waitForCallback"]}
                                aria-describedby={describedBy(
                                    executionType === "DeadlineCloud" && "waitForCallback-hint",
                                    validationErrors["executionConfig.waitForCallback"] &&
                                        "waitForCallback-error"
                                )}
                                {...register("executionConfig.waitForCallback")}
                                disabled={
                                    executionType === "DeadlineCloud" || isDeadlineCloudDisabled
                                }
                                className="orch-outline w-full px-3 py-2 border border-border-input rounded bg-surface-input text-text-primary disabled:opacity-50"
                            >
                                <option value="Enabled">Enabled</option>
                                <option value="Disabled">Disabled</option>
                            </select>
                            {executionType === "DeadlineCloud" && (
                                <p
                                    id="waitForCallback-hint"
                                    className="text-text-secondary text-sm mt-1"
                                >
                                    Locked to Enabled for DeadlineCloud
                                </p>
                            )}
                            {validationErrors["executionConfig.waitForCallback"] && (
                                <p
                                    id="waitForCallback-error"
                                    className="text-vams-error text-sm mt-1"
                                >
                                    {validationErrors["executionConfig.waitForCallback"]}
                                </p>
                            )}
                        </div>

                        <div>
                            <label htmlFor="taskTimeout" className="block text-sm font-medium mb-1">
                                Task Timeout (seconds)
                            </label>
                            <input
                                id="taskTimeout"
                                aria-invalid={!!validationErrors["executionConfig.taskTimeout"]}
                                aria-describedby={describedBy(
                                    validationErrors["executionConfig.taskTimeout"] &&
                                        "taskTimeout-error"
                                )}
                                {...register("executionConfig.taskTimeout")}
                                disabled={isDeadlineCloudDisabled}
                                className="orch-outline w-full px-3 py-2 border border-border-input rounded bg-surface-input text-text-primary disabled:opacity-50"
                                placeholder="1-604800 (max 1 week)"
                            />
                            {validationErrors["executionConfig.taskTimeout"] && (
                                <p id="taskTimeout-error" className="text-vams-error text-sm mt-1">
                                    {validationErrors["executionConfig.taskTimeout"]}
                                </p>
                            )}
                        </div>

                        <div>
                            <label
                                htmlFor="taskHeartbeatTimeout"
                                className="block text-sm font-medium mb-1"
                            >
                                Task Heartbeat Timeout (seconds)
                            </label>
                            <input
                                id="taskHeartbeatTimeout"
                                aria-invalid={
                                    !!validationErrors["executionConfig.taskHeartbeatTimeout"]
                                }
                                aria-describedby={describedBy(
                                    validationErrors["executionConfig.taskHeartbeatTimeout"] &&
                                        "taskHeartbeatTimeout-error"
                                )}
                                {...register("executionConfig.taskHeartbeatTimeout")}
                                disabled={isDeadlineCloudDisabled}
                                className="orch-outline w-full px-3 py-2 border border-border-input rounded bg-surface-input text-text-primary disabled:opacity-50"
                                placeholder="1-604800 (max 1 week)"
                            />
                            {validationErrors["executionConfig.taskHeartbeatTimeout"] && (
                                <p
                                    id="taskHeartbeatTimeout-error"
                                    className="text-vams-error text-sm mt-1"
                                >
                                    {validationErrors["executionConfig.taskHeartbeatTimeout"]}
                                </p>
                            )}
                        </div>
                    </fieldset>
                </CollapsibleSection>
            )}

            {showSection("settings") && (
                <CollapsibleSection
                    title="Execution settings"
                    description="Admin controls: input-file count, asset selection rules, metadata inputs, templates, and filters."
                >
                    <fieldset
                        disabled={isSystemPipeline}
                        className={`m-0 p-0 border-0 min-w-0 space-y-4${
                            isSystemPipeline ? " [&_:disabled]:opacity-50" : ""
                        }`}
                    >
                        <div>
                            {/* The visible text is a <label htmlFor> inside the flex row rather than the
                                row itself, so the tooltip can sit beside it without joining the name. */}
                            <div className="flex items-center gap-1.5 text-sm font-medium mb-1">
                                <label htmlFor="inputFileArity">Input file count</label>
                                <InfoTooltip text="How many input files an execution of this pipeline takes: 'None' (no input file), 'One file', or 'Multiple files'." />
                            </div>
                            <select
                                id="inputFileArity"
                                value={inputFileArity}
                                onChange={(e) => {
                                    const value = e.target.value;
                                    // Results-only ('none') runs take no input files, so the input-file
                                    // filters do not apply — clear them so a stale filter isn't persisted.
                                    if (value === "none") {
                                        setAllowFilters([]);
                                        setExcludeFilters([]);
                                    }
                                    setValue("systemConfig.inputFileArity", value as any);
                                }}
                                disabled={isDeadlineCloudDisabled}
                                className="orch-outline w-full px-3 py-2 border border-border-input rounded bg-surface-input text-text-primary disabled:opacity-50"
                            >
                                <option value="none">None</option>
                                <option value="one">One file</option>
                                <option value="multi">Multiple files</option>
                            </select>
                        </div>

                        <div>
                            <div className="flex items-center gap-1.5 text-sm font-medium mb-2">
                                Asset selection rules
                                <InfoTooltip text="Constrains which input-file selections an execution of this pipeline may make. Each rule is enforced at execute time." />
                            </div>
                            {/* A rule this pipeline does not declare is not the same as one it forbids: the
                                execute-time check skips it and the workflow's own rule decides. The
                                controls below have no third state, so they show the effective default —
                                which rules are actually undeclared is stated here instead, and a save
                                leaves them undeclared until one is changed. */}
                            {undeclaredRules.length > 0 && (
                                <p className="text-xs text-text-secondary mb-2">
                                    Not declared on this pipeline: {undeclaredRules.join(", ")}. An
                                    undeclared rule defers to the workflow&apos;s own rule; changing
                                    it below declares it here.
                                </p>
                            )}
                            <AssetSpanControl
                                scope={watch("systemConfig.assetScope") || {}}
                                disabled={isDeadlineCloudDisabled}
                                onChange={(s) =>
                                    setValue(
                                        "systemConfig.assetScope",
                                        s as Record<string, boolean>
                                    )
                                }
                            />
                        </div>

                        {/* Input-file filters sit directly beneath the asset selection rules (both
                            constrain the input selection). Hidden for results-only ('none') pipelines,
                            which take no input files. */}
                        {inputFileArity !== "none" && (
                            <>
                                <div>
                                    <div className="flex items-center gap-1.5 text-sm font-medium mb-1">
                                        Input file filters — allow
                                        <InfoTooltip text="Only files matching an allow entry are eligible as inputs (when any allow entry is set). Each entry may be an extension (*.glb), a file name, a path (/models/), or a wildcard." />
                                    </div>
                                    <StringListInput
                                        ariaLabel="Add allow filter"
                                        value={allowFilters}
                                        onChange={setAllowFilters}
                                        placeholder="e.g. *.glb  or  /models/*  or  building.fbx"
                                    />
                                </div>

                                <div>
                                    <div className="flex items-center gap-1.5 text-sm font-medium mb-1">
                                        Input file filters — exclude
                                        <InfoTooltip text="Files matching an exclude entry are never eligible as inputs. Each entry may be an extension, file name, path, or wildcard. Exclude takes precedence over allow." />
                                    </div>
                                    <StringListInput
                                        ariaLabel="Add exclude filter"
                                        value={excludeFilters}
                                        onChange={setExcludeFilters}
                                        placeholder="e.g. *.tmp  or  /drafts/*"
                                    />
                                </div>
                            </>
                        )}

                        <div>
                            <div className="flex items-center gap-1.5 text-sm font-medium mb-2">
                                Metadata provided to the pipeline
                                <InfoTooltip text="Which metadata is gathered from the input assets/files and passed to the pipeline in the shared metadata envelope." />
                            </div>
                            {/* Controlled rather than registered: an omitted key reads its builder
                                default (ON for the four metadata types, OFF for the two opt-in
                                sections), so a plain registration would render a pipeline whose map
                                omits a type as opted out of it and save it that way. */}
                            <div className="space-y-2">
                                {METADATA_INPUT_FIELDS.map(({ key, label, info }) => (
                                    <label key={key} className="flex items-center gap-2">
                                        <input
                                            type="checkbox"
                                            checked={metadataInputs[key]}
                                            disabled={isDeadlineCloudDisabled}
                                            onChange={(e) =>
                                                // A fresh map: setting the nested key alone mutates the
                                                // watched object in place, so the memo above never sees a
                                                // change and the box keeps its old state.
                                                setValue(
                                                    "systemConfig.metadataInputs",
                                                    {
                                                        ...(storedMetadataInputs || {}),
                                                        [key]: e.target.checked,
                                                    },
                                                    { shouldDirty: true }
                                                )
                                            }
                                        />
                                        <span className="text-sm">{label}</span>
                                        <InfoTooltip text={info} />
                                    </label>
                                ))}
                            </div>
                        </div>

                        <div className="flex items-center gap-2">
                            <input
                                {...register("systemConfig.requireTemplate")}
                                type="checkbox"
                                id="requireTemplate"
                                disabled={isDeadlineCloudDisabled}
                            />
                            <label htmlFor="requireTemplate" className="text-sm font-medium">
                                Require template
                            </label>
                            <InfoTooltip text="When on, every execution of this pipeline must select one of its configuration templates — an execution cannot run without a template." />
                        </div>

                        <div className="flex items-center gap-2">
                            <input
                                {...register("systemConfig.allowCustomTemplateOverride")}
                                type="checkbox"
                                id="allowCustom"
                                disabled={isDeadlineCloudDisabled}
                            />
                            <label htmlFor="allowCustom" className="text-sm font-medium">
                                Allow custom template override
                            </label>
                            <InfoTooltip text="When on, an execution may supply its own raw configuration body in place of a saved template (a one-off override), instead of choosing a predefined template." />
                        </div>

                        <div>
                            <label
                                htmlFor="auxPreviewPipelineSuffix"
                                className="block text-sm font-medium mb-1"
                            >
                                Aux Preview Pipeline Suffix
                            </label>
                            <input
                                id="auxPreviewPipelineSuffix"
                                {...register("systemConfig.auxPreviewPipelineSuffix")}
                                disabled={isDeadlineCloudDisabled}
                                className="orch-outline w-full px-3 py-2 border border-border-input rounded bg-surface-input text-text-primary disabled:opacity-50"
                                placeholder="e.g. -preview"
                            />
                        </div>
                    </fieldset>
                </CollapsibleSection>
            )}
        </form>
    );

    // Page variant: full-page with breadcrumb + heading + footer buttons at the bottom.
    if (isPage) {
        return (
            <div className="orchestration-root orchestration-page space-y-6 bg-surface min-h-full">
                <div className="space-y-2">
                    <Breadcrumb
                        items={[
                            { label: "Pipelines", to: `/databases/${databaseId}/pipelines` },
                            {
                                label:
                                    mode === "create"
                                        ? "Create Pipeline"
                                        : initial?.pipelineName ||
                                          initial?.pipelineId ||
                                          "Edit Pipeline",
                            },
                        ]}
                    />
                    <h1 className="text-text-primary">{pageTitle}</h1>
                </div>
                {formBody}
                <div className="flex justify-end gap-2">{footerButtons}</div>
            </div>
        );
    }

    // Dialog variant (default).
    return (
        <Dialog
            open={isOpen}
            onOpenChange={handleClose}
            title={pageTitle}
            footer={footerButtons}
            busy={isSubmitting}
        >
            {formBody}
        </Dialog>
    );
};

export default PipelineForm;
