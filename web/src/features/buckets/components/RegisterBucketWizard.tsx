/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React, { useEffect, useId, useLayoutEffect, useRef, useState } from "react";
import { useRuntimeConfig } from "../../../context/RuntimeConfigContext";
import { registerBucket, updateBucketRegistration } from "../../../services/APIService";
import Breadcrumb from "../../orchestration/components/Breadcrumb";
import { BusyButton, BusyInput } from "../../orchestration/components/BusyControls";
import Callout from "../../orchestration/components/Callout";
import CollapsibleSection from "../../orchestration/components/CollapsibleSection";
import Stepper from "../../orchestration/components/Stepper";
import { btnPrimary, btnSecondary } from "../../orchestration/components/controlStyles";
import { toastErrorMessage } from "../../orchestration/components/ToastProvider";
import {
    BUCKET_MANAGEMENT_TITLE,
    BUCKETS_ROUTE,
    EMPTY_VALUE,
    LAYOUT_ASSET,
    LAYOUT_DATABASE_ASSET,
    LAYOUT_DEFAULT_CHOICE,
    RUN_STATE_DISPLAY,
    RUN_STATE_PASSED,
    STATUS_ACTIVE,
    STATUS_PENDING,
    TOAST_TEXT,
    VALIDATION_TEXT,
    WIZARD_TEXT,
} from "../constants";
import {
    allowedBucketRegions,
    BucketAccessPolicy,
    BucketRegistration,
    bucketNameError,
    chosenLayout,
    detailsError,
    EMPTY_DETAILS,
    LayoutChoice,
    locationText,
    prefixError,
    regionError,
    RegisterDetails,
    registerBody,
    RouteGate,
    statusDisplay,
    wizardActionReason,
} from "../bucketRegistrations";
import { useValidationRun } from "../useValidationRun";
import { ToastFlow, useToastFlow } from "../useToastFlow";
import { AccessPolicyPanel } from "./AccessPolicyPanel";
import BucketSettingsFields from "./BucketSettingsFields";
import { ActionButton, describedBy, Field, SummaryItem, TonePill } from "./BucketParts";
import {
    breakAnywhere,
    card,
    choiceInput,
    fieldDescription,
    fieldInput,
    fieldLabel,
    mono,
} from "./bucketStyles";
import ValidationReport from "./ValidationReport";

type StepId = "details" | "access" | "validate" | "enable";

const STEPS: { id: StepId; label: string }[] = [
    { id: "details", label: WIZARD_TEXT.stepDetails },
    { id: "access", label: WIZARD_TEXT.stepAccess },
    { id: "validate", label: WIZARD_TEXT.stepValidate },
    { id: "enable", label: WIZARD_TEXT.stepEnable },
];

export interface RegisterBucketWizardProps {
    routes: RouteGate;
    /** Cancel or Finish later: the page closes the wizard (the URL loses `?register=1`). */
    onClose: () => void;
    /**
     * The wizard left the page with a pending registration it made (Finish later, the breadcrumb,
     * the browser's Back): the page says it stays pending and reloads the list.
     */
    onLeftPending: (registered: BucketRegistration) => void;
    /** Enabled: the page closes the wizard and reloads the list. */
    onFinished: (registered: BucketRegistration) => void;
}

/** The step's heading, which takes focus when the step opens so a screen reader reads it first. */
const StepHeading = React.forwardRef<
    HTMLHeadingElement,
    { title: string; description: React.ReactNode }
>(({ title, description }, ref) => (
    <div>
        <h2
            ref={ref}
            tabIndex={-1}
            className="text-lg font-semibold text-text-primary focus:outline-none"
        >
            {title}
        </h2>
        <p className="mt-0.5 text-sm text-text-secondary">{description}</p>
    </div>
));
StepHeading.displayName = "StepHeading";

const LAYOUT_CHOICES = (): { value: LayoutChoice; label: string; description: string }[] => [
    {
        value: LAYOUT_DEFAULT_CHOICE,
        label: WIZARD_TEXT.layoutDefault,
        description: WIZARD_TEXT.layoutDefaultDescription,
    },
    {
        value: LAYOUT_DATABASE_ASSET,
        label: LAYOUT_DATABASE_ASSET,
        description: WIZARD_TEXT.layoutDatabaseAssetDescription(),
    },
    {
        value: LAYOUT_ASSET,
        label: LAYOUT_ASSET,
        description: WIZARD_TEXT.layoutAssetDescription(),
    },
];

const DetailsForm: React.FC<{
    details: RegisterDetails;
    onChange: (details: RegisterDetails) => void;
    showErrors: boolean;
    busy: boolean;
    error: string | null;
    /** The Regions the deployment allows (`GET /secure-config`); empty when not known. */
    regions: readonly string[];
}> = ({ details, onChange, showErrors, busy, error, regions }) => {
    const set = (patch: Partial<RegisterDetails>) => onChange({ ...details, ...patch });
    const base = useId();
    const ids = { name: `${base}-name`, prefix: `${base}-prefix`, region: `${base}-region` };
    const nameErr = showErrors ? bucketNameError(details.bucketName) : undefined;
    const prefixErr = showErrors ? prefixError(details.baseAssetsPrefix) : undefined;
    const regionErr = showErrors ? regionError(details.bucketRegion, regions) : undefined;
    const layoutName = `${base}-layout`;
    return (
        <div className="space-y-4">
            {error && (
                <div data-testid="register-bucket-error">
                    <Callout tone="error" role="alert">
                        <span className={breakAnywhere}>{error}</span>
                    </Callout>
                </div>
            )}
            <CollapsibleSection
                title={WIZARD_TEXT.detailsHeading}
                description={WIZARD_TEXT.detailsDescription}
            >
                <div className="grid gap-4 md:grid-cols-2">
                    <Field id={ids.name} label={WIZARD_TEXT.bucketName} error={nameErr}>
                        <BusyInput
                            busy={busy}
                            id={ids.name}
                            type="text"
                            autoComplete="off"
                            spellCheck={false}
                            value={details.bucketName}
                            onChange={(event) => set({ bucketName: event.target.value })}
                            aria-invalid={nameErr ? true : undefined}
                            aria-describedby={describedBy(ids.name, { error: nameErr })}
                            data-testid="register-bucket-name"
                            className={fieldInput}
                        />
                    </Field>
                    <Field
                        id={ids.region}
                        label={WIZARD_TEXT.region}
                        description={WIZARD_TEXT.regionDescription}
                        error={regionErr}
                    >
                        {regions.length > 0 ? (
                            <select
                                id={ids.region}
                                value={details.bucketRegion}
                                onChange={(event) => {
                                    if (!busy) set({ bucketRegion: event.target.value });
                                }}
                                aria-disabled={busy || undefined}
                                aria-invalid={regionErr ? true : undefined}
                                aria-describedby={describedBy(ids.region, {
                                    description: WIZARD_TEXT.regionDescription,
                                    error: regionErr,
                                })}
                                data-testid="register-bucket-region"
                                className={fieldInput}
                            >
                                <option value="">{WIZARD_TEXT.regionPlaceholder}</option>
                                {regions.map((region, index) => (
                                    <option key={region} value={region}>
                                        {index === 0
                                            ? WIZARD_TEXT.deploymentRegion(region)
                                            : region}
                                    </option>
                                ))}
                            </select>
                        ) : (
                            <BusyInput
                                busy={busy}
                                id={ids.region}
                                type="text"
                                autoComplete="off"
                                spellCheck={false}
                                value={details.bucketRegion}
                                onChange={(event) => set({ bucketRegion: event.target.value })}
                                placeholder={WIZARD_TEXT.regionTypedPlaceholder}
                                aria-invalid={regionErr ? true : undefined}
                                aria-describedby={describedBy(ids.region, {
                                    description: WIZARD_TEXT.regionDescription,
                                    error: regionErr,
                                })}
                                data-testid="register-bucket-region"
                                className={fieldInput}
                            />
                        )}
                    </Field>
                </div>
                <Field
                    id={ids.prefix}
                    label={WIZARD_TEXT.prefix}
                    description={WIZARD_TEXT.prefixDescription}
                    error={prefixErr}
                >
                    <BusyInput
                        busy={busy}
                        id={ids.prefix}
                        type="text"
                        autoComplete="off"
                        spellCheck={false}
                        value={details.baseAssetsPrefix}
                        onChange={(event) => set({ baseAssetsPrefix: event.target.value })}
                        aria-invalid={prefixErr ? true : undefined}
                        aria-describedby={describedBy(ids.prefix, {
                            description: WIZARD_TEXT.prefixDescription,
                            error: prefixErr,
                        })}
                        data-testid="register-bucket-prefix"
                        className={`${fieldInput} font-mono`}
                    />
                </Field>
                <fieldset
                    className="m-0 min-w-0 border-0 p-0"
                    aria-describedby={`${layoutName}-help`}
                >
                    <legend className={fieldLabel}>{WIZARD_TEXT.layout}</legend>
                    <p id={`${layoutName}-help`} className={`${fieldDescription} mb-2 mt-0`}>
                        {WIZARD_TEXT.layoutDescription()}
                    </p>
                    <div className="grid gap-2 md:grid-cols-3">
                        {LAYOUT_CHOICES().map((choice) => {
                            const checked = details.layout === choice.value;
                            return (
                                <label
                                    key={choice.value}
                                    className={`orch-outline flex cursor-pointer items-start gap-2 rounded-lg border p-3 ${
                                        checked
                                            ? "border-blue-600 bg-surface-selected"
                                            : "border-border-default hover:bg-surface-hover"
                                    }`}
                                >
                                    <BusyInput
                                        busy={busy}
                                        type="radio"
                                        name={layoutName}
                                        value={choice.value}
                                        checked={checked}
                                        onChange={() => set({ layout: choice.value })}
                                        className={choiceInput}
                                    />
                                    <span className="min-w-0">
                                        <span
                                            className={`block text-sm font-medium ${breakAnywhere}`}
                                        >
                                            {choice.label}
                                        </span>
                                        <span
                                            className={`block text-xs text-text-secondary ${breakAnywhere}`}
                                        >
                                            {choice.description}
                                        </span>
                                    </span>
                                </label>
                            );
                        })}
                    </div>
                </fieldset>
            </CollapsibleSection>
            <CollapsibleSection
                title={WIZARD_TEXT.settingsHeading}
                description={WIZARD_TEXT.settingsDescription}
            >
                <BucketSettingsFields
                    settings={details.settings}
                    onChange={(settings) => set({ settings })}
                    layout={chosenLayout(details)}
                    showErrors={showErrors}
                    busy={busy}
                />
            </CollapsibleSection>
        </div>
    );
};

/** The registration the details step made: its name, prefix, Region and layout no longer change. */
const RegisteredSummary: React.FC<{ registered: BucketRegistration; revived: boolean }> = ({
    registered,
    revived,
}) => {
    const status = statusDisplay(registered.status ?? STATUS_PENDING);
    return (
        <div className="space-y-4">
            {revived && (
                <div data-testid="bucket-revived">
                    <Callout tone="info">{WIZARD_TEXT.revive()}</Callout>
                </div>
            )}
            <section className={card} data-testid="registered-location">
                <div className="orch-outline border-b border-border-default bg-surface-secondary px-4 py-3">
                    <h3 className="text-sm font-semibold text-text-primary">
                        {WIZARD_TEXT.registeredHeading}
                    </h3>
                </div>
                <dl className="m-0 grid gap-4 p-4 sm:grid-cols-2 lg:grid-cols-3">
                    <SummaryItem label={WIZARD_TEXT.registeredLocation}>
                        {locationText(registered)}
                    </SummaryItem>
                    <SummaryItem label={WIZARD_TEXT.region}>
                        {registered.bucketRegion || EMPTY_VALUE}
                    </SummaryItem>
                    <SummaryItem label={WIZARD_TEXT.layout}>
                        <span className={mono}>{registered.assetLayout || EMPTY_VALUE}</span>
                    </SummaryItem>
                    <SummaryItem label={WIZARD_TEXT.registeredId}>
                        <span className={mono}>{registered.bucketId}</span>
                    </SummaryItem>
                    <SummaryItem label={WIZARD_TEXT.registeredStatus}>
                        <TonePill tone={status.tone} label={status.label} />
                    </SummaryItem>
                </dl>
                <p className="orch-outline border-t border-border-default px-4 py-3 text-sm text-text-secondary">
                    {WIZARD_TEXT.registeredNote}
                </p>
            </section>
        </div>
    );
};

const ValidateStep: React.FC<{
    bucket: BucketRegistration;
    routes: RouteGate;
    toastFlow: ToastFlow;
    /** Told the state of the registration's latest run as the API answers it (null: none ran). */
    onValidationState: (state: string | null) => void;
}> = ({ bucket, routes, toastFlow, onValidationState }) => {
    const run = useValidationRun(bucket.bucketId);
    const state = run.validation?.state ?? null;
    const answered = !!run.bucket;
    useEffect(() => {
        if (answered) onValidationState(state);
    }, [answered, state, onValidationState]);
    return (
        <ValidationReport
            run={run}
            location={locationText(bucket)}
            runDisabledReason={wizardActionReason("validate", bucket, routes)}
            toastFlow={toastFlow}
        />
    );
};

/**
 * Register a bucket at run time, as a page of its own on the Tailwind kit (`Breadcrumb`, `Stepper`,
 * `CollapsibleSection`): details (Next registers it as pending), access setup, validate (the report,
 * read until the run finishes), then enable. Leaving before the last step keeps the pending
 * registration, which the list shows, and the page says so.
 */
const RegisterBucketWizard: React.FC<RegisterBucketWizardProps> = ({
    routes,
    onClose,
    onLeftPending,
    onFinished,
}) => {
    // One toast at a time for the whole flow: each later toast (validation started, its result,
    // enabled) replaces the earlier one, so the step stays in view on a phone.
    const toast = useToastFlow();
    const [step, setStep] = useState<StepId>("details");
    // The Regions the deployment allows, from the secure config; the deployment Region is preselected.
    const regions = allowedBucketRegions(useRuntimeConfig());
    const [details, setDetails] = useState<RegisterDetails>(() => ({
        ...EMPTY_DETAILS,
        bucketRegion: regions[0] ?? "",
    }));
    const [showErrors, setShowErrors] = useState(false);
    const [registered, setRegistered] = useState<BucketRegistration | null>(null);
    const [revived, setRevived] = useState(false);
    const [accessPolicy, setAccessPolicy] = useState<BucketAccessPolicy | null>(null);
    const [busy, setBusy] = useState(false);
    const [registerError, setRegisterError] = useState<string | null>(null);
    const [enableError, setEnableError] = useState<string | null>(null);
    // The state of the registration's latest validation run as the Validate step last read it (null:
    // none ran). The rail shows Validate as done only for a passed run.
    const [validationState, setValidationState] = useState<string | null>(null);
    const headingRef = useRef<HTMLHeadingElement>(null);
    const firstStep = useRef(true);

    // Leaving the page with a pending registration (Finish later, the breadcrumb, Back) says so once.
    const registeredRef = useRef<BucketRegistration | null>(null);
    const finishedRef = useRef(false);
    const onLeftPendingRef = useRef(onLeftPending);
    onLeftPendingRef.current = onLeftPending;
    useEffect(
        () => () => {
            if (registeredRef.current && !finishedRef.current) {
                onLeftPendingRef.current(registeredRef.current);
            }
        },
        []
    );

    // A new step's heading takes focus, as a wizard step change announces the step.
    useLayoutEffect(() => {
        if (firstStep.current) {
            firstStep.current = false;
            return;
        }
        headingRef.current?.focus();
    }, [step]);

    const index = STEPS.findIndex((candidate) => candidate.id === step);
    const go = (next: StepId) => setStep(next);

    const register = async (): Promise<boolean> => {
        setShowErrors(true);
        if (detailsError(details, regions)) return false;
        setBusy(true);
        setRegisterError(null);
        const result = await registerBucket(registerBody(details));
        setBusy(false);
        const asked = locationText({
            bucketName: details.bucketName.trim(),
            baseAssetsPrefix: details.baseAssetsPrefix.trim(),
        });
        if (result[0] !== true) {
            setRegisterError(result[1]);
            toast.error(TOAST_TEXT.registerFailed, {
                description: TOAST_TEXT.about(asked, toastErrorMessage(result[1])),
            });
            return false;
        }
        const bucket: BucketRegistration | null = result[1]?.bucket ?? null;
        if (!bucket) return false;
        const wasRevived = result[1]?.revived === true;
        registeredRef.current = bucket;
        setRegistered(bucket);
        setRevived(wasRevived);
        setValidationState(bucket.validation?.state ?? null);
        setAccessPolicy((result[1]?.accessPolicy as BucketAccessPolicy | undefined) ?? null);
        toast.success(wasRevived ? TOAST_TEXT.revived : TOAST_TEXT.registered, {
            description: TOAST_TEXT.about(locationText(bucket), result[1]?.message),
        });
        return true;
    };

    const next = async () => {
        if (busy) return;
        if (step === "details" && !registered) {
            if (!(await register())) return;
        }
        if (index < STEPS.length - 1) go(STEPS[index + 1].id);
    };

    const enableReason = wizardActionReason("enable", registered, routes);

    const enable = async () => {
        if (!registered || busy) return;
        if (enableReason) {
            setEnableError(enableReason);
            return;
        }
        setBusy(true);
        setEnableError(null);
        const location = locationText(registered);
        const result = await updateBucketRegistration({
            bucketId: registered.bucketId,
            status: STATUS_ACTIVE,
        });
        setBusy(false);
        if (result[0] !== true) {
            setEnableError(result[1]);
            toast.error(TOAST_TEXT.enableFailed, {
                description: TOAST_TEXT.about(location, toastErrorMessage(result[1])),
            });
            return;
        }
        finishedRef.current = true;
        toast.success(TOAST_TEXT.enabled, {
            description: TOAST_TEXT.about(location, result[1]?.message),
        });
        onFinished(registered);
    };

    const heading = (title: string, description: React.ReactNode) => (
        <StepHeading ref={headingRef} title={title} description={description} />
    );

    let content: React.ReactNode;
    if (step === "details") {
        content = (
            <>
                {heading(WIZARD_TEXT.stepDetails, WIZARD_TEXT.detailsStepDescription)}
                {registered ? (
                    <RegisteredSummary registered={registered} revived={revived} />
                ) : (
                    <DetailsForm
                        details={details}
                        onChange={setDetails}
                        showErrors={showErrors}
                        busy={busy}
                        error={registerError}
                        regions={regions}
                    />
                )}
            </>
        );
    } else if (!registered) {
        content = <p className="text-sm text-text-secondary">{WIZARD_TEXT.registerFirst}</p>;
    } else if (step === "access") {
        content = (
            <>
                {heading(WIZARD_TEXT.stepAccess, WIZARD_TEXT.accessDescription)}
                {revived && (
                    <div data-testid="bucket-revived">
                        <Callout tone="info">{WIZARD_TEXT.revive()}</Callout>
                    </div>
                )}
                <AccessPolicyPanel bucket={registered} policy={accessPolicy} />
            </>
        );
    } else if (step === "validate") {
        content = (
            <>
                {heading(WIZARD_TEXT.stepValidate, VALIDATION_TEXT.stepDescription)}
                <ValidateStep
                    bucket={registered}
                    routes={routes}
                    toastFlow={toast}
                    onValidationState={setValidationState}
                />
            </>
        );
    } else {
        content = (
            <>
                {heading(WIZARD_TEXT.stepEnable, WIZARD_TEXT.enableDescription())}
                <section className={`${card} space-y-3 p-4`}>
                    <p className="text-sm">{WIZARD_TEXT.enableRequirement()}</p>
                    {enableReason && (
                        <div data-testid="enable-denied">
                            <Callout tone="info">{enableReason}</Callout>
                        </div>
                    )}
                    {enableError && enableError !== enableReason && (
                        <div data-testid="enable-bucket-error">
                            <Callout tone="error" role="alert">
                                <span className={breakAnywhere}>{enableError}</span>
                            </Callout>
                        </div>
                    )}
                </section>
            </>
        );
    }

    const isLast = index === STEPS.length - 1;
    // Passed without a passed run (a role that may not validate, Next without running, a run that
    // failed or is still going): the rail says so, with the reason the Validate step gives when none
    // ran, instead of a check mark.
    const validateResult =
        validationState === RUN_STATE_PASSED
            ? null
            : validationState
            ? { status: RUN_STATE_DISPLAY[validationState]?.label ?? validationState }
            : {
                  status: WIZARD_TEXT.validateNotRun,
                  reason:
                      wizardActionReason("validate", registered, routes) ?? VALIDATION_TEXT.none,
              };
    const railSteps = STEPS.map((candidate) =>
        candidate.id === "validate" && registered && validateResult
            ? { ...candidate, incomplete: validateResult }
            : candidate
    );
    return (
        <div className="space-y-6" data-testid="register-bucket-wizard">
            <div className="space-y-2">
                <Breadcrumb
                    items={[
                        { label: BUCKET_MANAGEMENT_TITLE, to: BUCKETS_ROUTE },
                        { label: WIZARD_TEXT.title },
                    ]}
                />
                <h1 className="text-text-primary">{WIZARD_TEXT.title}</h1>
            </div>
            <Stepper
                steps={railSteps}
                current={step}
                busy={busy}
                onJumpTo={(id) => go(id as StepId)}
                canJumpTo={(id) => !!registered && id !== step}
            />
            <div className="space-y-4">{content}</div>
            <div className="flex flex-wrap justify-end gap-2">
                <BusyButton busy={busy} onClick={onClose} className={btnSecondary}>
                    {registered ? WIZARD_TEXT.finishLater : WIZARD_TEXT.cancel}
                </BusyButton>
                {index > 0 && (
                    <BusyButton
                        busy={busy}
                        onClick={() => go(STEPS[index - 1].id)}
                        className={btnSecondary}
                    >
                        {WIZARD_TEXT.back}
                    </BusyButton>
                )}
                {isLast ? (
                    <ActionButton
                        key="wizard-enable"
                        onClick={() => void enable()}
                        busy={busy}
                        busyLabel={WIZARD_TEXT.enabling}
                        disabledReason={registered ? enableReason : WIZARD_TEXT.registerFirst}
                        className={btnPrimary}
                        testId="wizard-enable-button"
                    >
                        {WIZARD_TEXT.enableBucket}
                    </ActionButton>
                ) : (
                    <BusyButton
                        key="wizard-next"
                        busy={busy}
                        busyLabel={
                            step === "details" && !registered ? WIZARD_TEXT.registering : undefined
                        }
                        onClick={() => void next()}
                        className={btnPrimary}
                        data-testid="wizard-next-button"
                    >
                        {WIZARD_TEXT.next}
                    </BusyButton>
                )}
            </div>
        </div>
    );
};

export default RegisterBucketWizard;
