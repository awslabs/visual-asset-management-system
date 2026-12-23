/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React, { useState } from "react";
import Alert from "@cloudscape-design/components/alert";
import Box from "@cloudscape-design/components/box";
import Container from "@cloudscape-design/components/container";
import FormField from "@cloudscape-design/components/form-field";
import Header from "@cloudscape-design/components/header";
import Input from "@cloudscape-design/components/input";
import KeyValuePairs from "@cloudscape-design/components/key-value-pairs";
import RadioGroup from "@cloudscape-design/components/radio-group";
import Select from "@cloudscape-design/components/select";
import SpaceBetween from "@cloudscape-design/components/space-between";
import Wizard from "@cloudscape-design/components/wizard";
import { useRuntimeConfig } from "../../context/RuntimeConfigContext";
import { registerBucket, updateBucketRegistration } from "../../services/APIService";
import Synonyms from "../../synonyms";
import AccessSetupStep from "./AccessSetupStep";
import BucketSettingsFields, { BucketSettings, settingsError } from "./BucketSettingsFields";
import { locationText } from "./BucketModals";
import ValidationPanel from "./ValidationPanel";
import { useValidationRun } from "./useValidationRun";
import {
    allowedBucketRegions,
    BucketAccessPolicy,
    BucketRegistration,
    bucketNameError,
    LAYOUT_ASSET,
    LAYOUT_DATABASE_ASSET,
    prefixError,
    regionError,
    REVIVE_MESSAGE,
    RouteGate,
    wizardActionReason,
} from "./bucketRegistrations";

/** The layout choice: unset lets a location registered before keep its stored layout. */
type LayoutChoice = "default" | typeof LAYOUT_DATABASE_ASSET | typeof LAYOUT_ASSET;

export interface RegisterDetails {
    bucketName: string;
    baseAssetsPrefix: string;
    bucketRegion: string;
    layout: LayoutChoice;
    settings: BucketSettings;
}

export const EMPTY_DETAILS: RegisterDetails = {
    bucketName: "",
    baseAssetsPrefix: "/",
    bucketRegion: "",
    layout: "default",
    settings: {
        defaultSyncDatabaseId: "",
        bucketKmsKeyArn: "",
        autoCreateAssets: true,
        autoCreateDatabases: false,
        tagSyncedObjects: true,
        description: "",
    },
};

/** The first inline error of the details step, or undefined. `regions`: the deployment's Regions. */
export const detailsError = (
    details: RegisterDetails,
    regions: readonly string[] = []
): string | undefined =>
    bucketNameError(details.bucketName) ||
    prefixError(details.baseAssetsPrefix) ||
    regionError(details.bucketRegion, regions) ||
    settingsError(details.settings);

/** The `POST /buckets/register` body; optional fields that are empty are left out. */
export const registerBody = (details: RegisterDetails): Record<string, unknown> => {
    const { settings } = details;
    const layout = details.layout === "default" ? null : details.layout;
    // Database auto-create exists only with the {databaseId}/{assetId} layout (the default one).
    const databaseLayout = layout === null || layout === LAYOUT_DATABASE_ASSET;
    const body: Record<string, unknown> = {
        bucketName: details.bucketName.trim(),
        baseAssetsPrefix: details.baseAssetsPrefix.trim() || "/",
        bucketRegion: details.bucketRegion.trim(),
        defaultSyncDatabaseId: settings.defaultSyncDatabaseId.trim(),
        autoCreateAssets: settings.autoCreateAssets,
        autoCreateDatabases: databaseLayout && settings.autoCreateDatabases,
        tagSyncedObjects: settings.tagSyncedObjects,
    };
    if (layout) body.assetLayout = layout;
    if (settings.bucketKmsKeyArn.trim()) body.bucketKmsKeyArn = settings.bucketKmsKeyArn.trim();
    if (settings.description.trim()) body.description = settings.description.trim();
    return body;
};

export interface RegisterBucketWizardProps {
    routes: RouteGate;
    /** Left without enabling; `registered` is the pending registration, when one was made. */
    onCancel: (registered: BucketRegistration | null) => void;
    /** Enabled; the API's message. */
    onFinished: (message: string) => void;
}

const DetailsStep: React.FC<{
    details: RegisterDetails;
    onChange: (details: RegisterDetails) => void;
    showErrors: boolean;
    registered: BucketRegistration | null;
    revived: boolean;
    error: string | null;
    /** The Regions the deployment allows (`GET /secure-config`); empty when not known. */
    regions: readonly string[];
}> = ({ details, onChange, showErrors, registered, revived, error, regions }) => {
    if (registered) {
        // The name, prefix, Region and layout never change once registered.
        return (
            <Container header={<Header variant="h2">Registered location</Header>}>
                <SpaceBetween size="m">
                    {revived && (
                        <Alert type="info" statusIconAriaLabel="Info">
                            {REVIVE_MESSAGE}
                        </Alert>
                    )}
                    <KeyValuePairs
                        columns={3}
                        items={[
                            { label: "Bucket and prefix", value: locationText(registered) },
                            { label: "Region", value: registered.bucketRegion || "-" },
                            { label: "Layout", value: registered.assetLayout || "-" },
                            { label: "Bucket ID", value: registered.bucketId },
                            { label: "Status", value: registered.status || "pending" },
                        ]}
                    />
                    <Box variant="p" color="text-body-secondary">
                        The bucket is registered as pending. Its name, prefix, Region and layout do
                        not change; to use other values, delete this registration from the list and
                        register again.
                    </Box>
                </SpaceBetween>
            </Container>
        );
    }
    const set = (patch: Partial<RegisterDetails>) => onChange({ ...details, ...patch });
    return (
        <SpaceBetween size="l">
            {error && (
                <Alert type="error" statusIconAriaLabel="Error" data-testid="register-bucket-error">
                    {error}
                </Alert>
            )}
            <Container
                header={
                    <Header
                        variant="h2"
                        description="A bucket of this account. Next registers it as pending; it is used only once it passes validation and is enabled."
                    >
                        Bucket and prefix
                    </Header>
                }
            >
                <SpaceBetween size="m">
                    <FormField
                        label="Bucket name"
                        errorText={showErrors ? bucketNameError(details.bucketName) : undefined}
                    >
                        <Input
                            value={details.bucketName}
                            onChange={({ detail }) => set({ bucketName: detail.value })}
                            ariaLabel="Bucket name"
                            data-testid="register-bucket-name"
                        />
                    </FormField>
                    <FormField
                        label="Prefix"
                        description="The folder VAMS uses in the bucket; / is the whole bucket. It may not overlap another registration of the bucket."
                        errorText={showErrors ? prefixError(details.baseAssetsPrefix) : undefined}
                    >
                        <Input
                            value={details.baseAssetsPrefix}
                            onChange={({ detail }) => set({ baseAssetsPrefix: detail.value })}
                            ariaLabel="Prefix"
                            data-testid="register-bucket-prefix"
                        />
                    </FormField>
                    <FormField
                        label="Region"
                        description="The bucket's AWS Region: the deployment Region or one the deployment allows for run-time buckets."
                        errorText={
                            showErrors ? regionError(details.bucketRegion, regions) : undefined
                        }
                    >
                        {regions.length > 0 ? (
                            <Select
                                selectedOption={
                                    details.bucketRegion
                                        ? {
                                              label: details.bucketRegion,
                                              value: details.bucketRegion,
                                          }
                                        : null
                                }
                                onChange={({ detail }) =>
                                    set({ bucketRegion: detail.selectedOption.value ?? "" })
                                }
                                options={regions.map((region, index) => ({
                                    label: region,
                                    value: region,
                                    description: index === 0 ? "Deployment Region" : undefined,
                                }))}
                                placeholder="Choose a Region"
                                ariaLabel="Region"
                                data-testid="register-bucket-region"
                            />
                        ) : (
                            <Input
                                value={details.bucketRegion}
                                onChange={({ detail }) => set({ bucketRegion: detail.value })}
                                placeholder="us-east-1"
                                ariaLabel="Region"
                                data-testid="register-bucket-region"
                            />
                        )}
                    </FormField>
                    <FormField
                        label="Layout"
                        description={`The folders of new ${Synonyms.assets} under the prefix. It does not change after registration.`}
                    >
                        <RadioGroup
                            value={details.layout}
                            onChange={({ detail }) => set({ layout: detail.value as LayoutChoice })}
                            ariaLabel="Layout"
                            items={[
                                {
                                    value: "default",
                                    label: "Default",
                                    description: `${LAYOUT_DATABASE_ASSET} for a new registration; a location registered before keeps its layout.`,
                                },
                                {
                                    value: LAYOUT_DATABASE_ASSET,
                                    label: LAYOUT_DATABASE_ASSET,
                                    description: `A folder per ${Synonyms.database}, then per ${Synonyms.asset}.`,
                                },
                                {
                                    value: LAYOUT_ASSET,
                                    label: LAYOUT_ASSET,
                                    description: `A folder per ${Synonyms.asset}.`,
                                },
                            ]}
                        />
                    </FormField>
                </SpaceBetween>
            </Container>
            <Container header={<Header variant="h2">Settings</Header>}>
                <BucketSettingsFields
                    settings={details.settings}
                    onChange={(settings) => set({ settings })}
                    layout={details.layout === "default" ? null : details.layout}
                    showErrors={showErrors}
                />
            </Container>
        </SpaceBetween>
    );
};

const ValidateStep: React.FC<{ bucket: BucketRegistration; routes: RouteGate }> = ({
    bucket,
    routes,
}) => {
    const run = useValidationRun(bucket.bucketId);
    return (
        <Container
            header={
                <Header
                    variant="h2"
                    description="The run checks the bucket's owner, Region, versioning, encryption, policy, events and CORS. It takes up to about two minutes."
                >
                    Validation
                </Header>
            }
        >
            <ValidationPanel
                run={run}
                runDisabledReason={wizardActionReason("validate", bucket, routes)}
            />
        </Container>
    );
};

/**
 * Register a bucket at run time: details (registers it as pending), access setup, validate
 * (the report, read until the run finishes), then enable. Leaving before the last step keeps the
 * pending registration, which the list shows.
 */
const RegisterBucketWizard: React.FC<RegisterBucketWizardProps> = ({
    routes,
    onCancel,
    onFinished,
}) => {
    const [activeStepIndex, setActiveStepIndex] = useState(0);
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

    const register = async (): Promise<boolean> => {
        setShowErrors(true);
        if (detailsError(details, regions)) return false;
        setBusy(true);
        setRegisterError(null);
        const result = await registerBucket(registerBody(details));
        setBusy(false);
        if (result[0] !== true) {
            setRegisterError(result[1]);
            return false;
        }
        setRegistered(result[1]?.bucket ?? null);
        setRevived(result[1]?.revived === true);
        setAccessPolicy((result[1]?.accessPolicy as BucketAccessPolicy | undefined) ?? null);
        return !!result[1]?.bucket;
    };

    const enableReason = wizardActionReason("enable", registered, routes);

    const enable = async () => {
        if (!registered) return;
        const reason = wizardActionReason("enable", registered, routes);
        if (reason) {
            setEnableError(reason);
            return;
        }
        setBusy(true);
        setEnableError(null);
        const result = await updateBucketRegistration({
            bucketId: registered.bucketId,
            status: "active",
        });
        setBusy(false);
        if (result[0] !== true) {
            setEnableError(result[1]);
            return;
        }
        onFinished(result[1]?.message || `${locationText(registered)} is enabled.`);
    };

    return (
        <Wizard
            data-testid="register-bucket-wizard"
            activeStepIndex={activeStepIndex}
            isLoadingNextStep={busy}
            onCancel={() => onCancel(registered)}
            onSubmit={enable}
            onNavigate={async ({ detail }) => {
                if (
                    detail.requestedStepIndex > activeStepIndex &&
                    activeStepIndex === 0 &&
                    !registered
                ) {
                    if (!(await register())) return;
                }
                setActiveStepIndex(detail.requestedStepIndex);
            }}
            submitButtonText="Enable bucket"
            i18nStrings={{
                stepNumberLabel: (stepNumber) => `Step ${stepNumber}`,
                collapsedStepsLabel: (stepNumber, stepsCount) =>
                    `Step ${stepNumber} of ${stepsCount}`,
                navigationAriaLabel: "Steps",
                cancelButton: registered ? "Finish later" : "Cancel",
                previousButton: "Previous",
                nextButton: "Next",
                optional: "optional",
            }}
            steps={[
                {
                    title: "Details",
                    description: "The bucket, its prefix and Region, and how VAMS uses it.",
                    content: (
                        <DetailsStep
                            details={details}
                            onChange={setDetails}
                            showErrors={showErrors}
                            registered={registered}
                            revived={revived}
                            error={registerError}
                            regions={regions}
                        />
                    ),
                },
                {
                    title: "Access setup",
                    description: "What the bucket needs before the validation run.",
                    content: registered ? (
                        <AccessSetupStep
                            bucket={registered}
                            revived={revived}
                            accessPolicy={accessPolicy}
                        />
                    ) : (
                        <Box>Register the bucket first.</Box>
                    ),
                },
                {
                    title: "Validate",
                    description: "Check the bucket against what VAMS needs.",
                    content: registered ? (
                        <ValidateStep bucket={registered} routes={routes} />
                    ) : (
                        <Box>Register the bucket first.</Box>
                    ),
                },
                {
                    title: "Enable",
                    description: `Start using the bucket for ${Synonyms.databases} and ${Synonyms.assets}.`,
                    errorText: enableError ?? undefined,
                    content: (
                        <Container>
                            <SpaceBetween size="s">
                                <Box variant="p">
                                    {`Enabling needs a validation run of the current settings that passed in the last 24 hours. Once enabled, ${Synonyms.databases} can be put on the bucket and files written to it directly are synced.`}
                                </Box>
                                {registered && enableReason && (
                                    <Alert
                                        type="info"
                                        statusIconAriaLabel="Info"
                                        data-testid="enable-denied"
                                    >
                                        {enableReason}
                                    </Alert>
                                )}
                            </SpaceBetween>
                        </Container>
                    ),
                },
            ]}
        />
    );
};

export default RegisterBucketWizard;
