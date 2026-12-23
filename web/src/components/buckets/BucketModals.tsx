/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React, { useState } from "react";
import Alert from "@cloudscape-design/components/alert";
import Box from "@cloudscape-design/components/box";
import Button from "@cloudscape-design/components/button";
import FormField from "@cloudscape-design/components/form-field";
import Input from "@cloudscape-design/components/input";
import Modal from "@cloudscape-design/components/modal";
import SpaceBetween from "@cloudscape-design/components/space-between";
import { deleteBucketRegistration, updateBucketRegistration } from "../../services/APIService";
import Synonyms from "../../synonyms";
import BucketSettingsFields, { BucketSettings, settingsError } from "./BucketSettingsFields";
import ValidationPanel from "./ValidationPanel";
import { AccessPolicyPanel } from "./AccessSetupStep";
import { useValidationRun } from "./useValidationRun";
import { BucketRegistration, deleteOutcome } from "./bucketRegistrations";

/** "bucket-name/prefix/" as the dialogs name a registration. */
export const locationText = (bucket: Pick<BucketRegistration, "bucketName" | "baseAssetsPrefix">) =>
    `${bucket.bucketName}/${
        bucket.baseAssetsPrefix && bucket.baseAssetsPrefix !== "/" ? bucket.baseAssetsPrefix : ""
    }`;

export const settingsOf = (bucket: BucketRegistration): BucketSettings => ({
    defaultSyncDatabaseId: bucket.defaultSyncDatabaseId ?? "",
    bucketKmsKeyArn: bucket.bucketKmsKeyArn ?? "",
    autoCreateAssets: bucket.autoCreateAssets ?? true,
    autoCreateDatabases: bucket.autoCreateDatabases ?? false,
    tagSyncedObjects: bucket.tagSyncedObjects ?? true,
    description: bucket.description ?? "",
});

/** The fields `PUT /buckets/{bucketId}` is sent: only those that changed. */
export const changedSettings = (
    before: BucketSettings,
    after: BucketSettings
): Record<string, string | boolean> => {
    const changes: Record<string, string | boolean> = {};
    if (after.defaultSyncDatabaseId.trim() !== before.defaultSyncDatabaseId) {
        changes.defaultSyncDatabaseId = after.defaultSyncDatabaseId.trim();
    }
    // An empty key removes the stored one.
    if (after.bucketKmsKeyArn.trim() !== before.bucketKmsKeyArn) {
        changes.bucketKmsKeyArn = after.bucketKmsKeyArn.trim();
    }
    (["autoCreateAssets", "autoCreateDatabases", "tagSyncedObjects"] as const).forEach((field) => {
        if (after[field] !== before[field]) changes[field] = after[field];
    });
    if (after.description.trim() !== before.description) {
        changes.description = after.description.trim();
    }
    return changes;
};

interface BucketModalProps {
    bucket: BucketRegistration;
    onDismiss: () => void;
    /** The API's success message; the page reloads the list. */
    onDone: (message: string) => void;
}

/** Edit settings of a run-time registration (fallback database, sync settings, KMS key, text). */
export const EditBucketModal: React.FC<BucketModalProps> = ({ bucket, onDismiss, onDone }) => {
    const before = settingsOf(bucket);
    const [settings, setSettings] = useState<BucketSettings>(before);
    const [showErrors, setShowErrors] = useState(false);
    const [saving, setSaving] = useState(false);
    const [error, setError] = useState<string | null>(null);
    const changes = changedSettings(before, settings);
    const nothingChanged = Object.keys(changes).length === 0;

    const save = async () => {
        setShowErrors(true);
        if (settingsError(settings) || nothingChanged) return;
        setSaving(true);
        setError(null);
        const result = await updateBucketRegistration({ bucketId: bucket.bucketId, ...changes });
        setSaving(false);
        if (result[0] !== true) {
            setError(result[1]);
            return;
        }
        onDone(result[1]?.message || "Bucket settings changed");
    };

    return (
        <Modal
            visible
            onDismiss={onDismiss}
            header={`Edit settings of ${locationText(bucket)}`}
            footer={
                <Box float="right">
                    <SpaceBetween direction="horizontal" size="xs">
                        <Button variant="link" onClick={onDismiss}>
                            Cancel
                        </Button>
                        <Button
                            variant="primary"
                            onClick={save}
                            loading={saving}
                            disabled={nothingChanged}
                            disabledReason={nothingChanged ? "Nothing changed." : undefined}
                            data-testid="save-bucket-settings-button"
                        >
                            Save
                        </Button>
                    </SpaceBetween>
                </Box>
            }
        >
            <SpaceBetween size="m">
                {error && (
                    <Alert type="error" statusIconAriaLabel="Error" data-testid="edit-bucket-error">
                        {error}
                    </Alert>
                )}
                <Box variant="p" color="text-body-secondary">
                    The bucket name, prefix, Region and layout do not change.
                </Box>
                <BucketSettingsFields
                    settings={settings}
                    onChange={setSettings}
                    layout={bucket.assetLayout ?? null}
                    showErrors={showErrors}
                    editing
                />
            </SpaceBetween>
        </Modal>
    );
};

/**
 * Delete a run-time registration. The user types the bucket name to confirm; the dialog says, from
 * the row's `deleteAction` as the API answered it, whether the registration is removed or disconnected.
 */
export const DeleteBucketModal: React.FC<BucketModalProps> = ({ bucket, onDismiss, onDone }) => {
    const [typed, setTyped] = useState("");
    const [deleting, setDeleting] = useState(false);
    const [error, setError] = useState<string | null>(null);
    const outcome = deleteOutcome(bucket);
    const confirmed = typed === bucket.bucketName;

    const remove = async () => {
        if (!confirmed) return;
        setDeleting(true);
        setError(null);
        const result = await deleteBucketRegistration({ bucketId: bucket.bucketId });
        setDeleting(false);
        if (result[0] !== true) {
            setError(result[1]);
            return;
        }
        const action = result[1]?.action;
        onDone(
            action === "disconnected"
                ? `${locationText(bucket)} is disconnected. Its ${Synonyms.databases} and ${
                      Synonyms.assets
                  } are kept.`
                : `${locationText(bucket)} is removed.`
        );
    };

    return (
        <Modal
            visible
            onDismiss={onDismiss}
            header={`Delete ${locationText(bucket)}`}
            footer={
                <Box float="right">
                    <SpaceBetween direction="horizontal" size="xs">
                        <Button variant="link" onClick={onDismiss}>
                            Cancel
                        </Button>
                        <Button
                            variant="primary"
                            onClick={remove}
                            loading={deleting}
                            disabled={!confirmed}
                            disabledReason={
                                confirmed ? undefined : "Type the bucket name to confirm."
                            }
                            data-testid="confirm-delete-bucket-button"
                        >
                            Delete
                        </Button>
                    </SpaceBetween>
                </Box>
            }
        >
            <SpaceBetween size="m">
                {error && (
                    <Alert
                        type="error"
                        statusIconAriaLabel="Error"
                        data-testid="delete-bucket-error"
                    >
                        {error}
                    </Alert>
                )}
                <Box variant="p" data-testid="delete-bucket-outcome">
                    {outcome === "disconnected"
                        ? `This registration was enabled before, so it is disconnected, not removed: it keeps its ID, and its ${Synonyms.databases} and ${Synonyms.assets} stay but cannot read or write files until the same bucket and prefix are registered again. Nothing in Amazon S3 changes.`
                        : outcome === "removed"
                        ? `This registration was never enabled, so it is removed. Nothing in Amazon S3 changes.`
                        : `A registration that was never enabled is removed; one that was enabled before is disconnected and keeps its ID. Nothing in Amazon S3 changes.`}
                </Box>
                <Box variant="p" color="text-body-secondary">
                    The bucket policy statements you added for VAMS stay until you remove them.
                </Box>
                <FormField label={`Type ${bucket.bucketName} to confirm`}>
                    <Input
                        value={typed}
                        onChange={({ detail }) => setTyped(detail.value)}
                        ariaLabel="Bucket name to confirm"
                        data-testid="delete-bucket-confirm-input"
                    />
                </FormField>
            </SpaceBetween>
        </Modal>
    );
};

/**
 * Disable a registration: VAMS stops using the bucket. Enabling it again needs, as any enable, a
 * validation run of its current settings that passed in the last 24 hours.
 */
export const DisableBucketModal: React.FC<BucketModalProps> = ({ bucket, onDismiss, onDone }) => {
    const [saving, setSaving] = useState(false);
    const [error, setError] = useState<string | null>(null);
    const disable = async () => {
        setSaving(true);
        setError(null);
        const result = await updateBucketRegistration({
            bucketId: bucket.bucketId,
            status: "disabled",
        });
        setSaving(false);
        if (result[0] !== true) {
            setError(result[1]);
            return;
        }
        onDone(result[1]?.message || `${locationText(bucket)} is disabled.`);
    };
    return (
        <Modal
            visible
            onDismiss={onDismiss}
            header={`Disable ${locationText(bucket)}`}
            footer={
                <Box float="right">
                    <SpaceBetween direction="horizontal" size="xs">
                        <Button variant="link" onClick={onDismiss}>
                            Cancel
                        </Button>
                        <Button
                            variant="primary"
                            onClick={disable}
                            loading={saving}
                            data-testid="confirm-disable-bucket-button"
                        >
                            Disable
                        </Button>
                    </SpaceBetween>
                </Box>
            }
        >
            <SpaceBetween size="m">
                {error && (
                    <Alert
                        type="error"
                        statusIconAriaLabel="Error"
                        data-testid="disable-bucket-error"
                    >
                        {error}
                    </Alert>
                )}
                <Box variant="p">
                    {`VAMS stops using the bucket: its ${Synonyms.assets} cannot read or write files, and no ${Synonyms.database} can be put on it until it is enabled again. The bucket's access for VAMS stays until you remove the bucket policy statements.`}
                </Box>
                <Box variant="p" data-testid="disable-bucket-files-note">
                    {`Files written to the bucket while it is disabled are not added to VAMS and stay in the bucket; enabling it again does not add them.`}
                </Box>
            </SpaceBetween>
        </Modal>
    );
};

/** The latest validation report of a registration, with the button that runs a new validation. */
export const ValidateBucketModal: React.FC<
    Omit<BucketModalProps, "onDone"> & { runDisabledReason?: string }
> = ({ bucket, onDismiss, runDisabledReason }) => {
    // Closing the dialog unmounts the hook, which stops a run's polling (the run itself goes on).
    const run = useValidationRun(bucket.bucketId);
    return (
        <Modal
            visible
            size="large"
            onDismiss={onDismiss}
            header={`Validate ${locationText(bucket)}`}
            footer={
                <Box float="right">
                    <Button variant="primary" onClick={onDismiss}>
                        Close
                    </Button>
                </Box>
            }
        >
            <ValidationPanel run={run} runDisabledReason={runDisabledReason} />
        </Modal>
    );
};

/** The generated bucket policy, key policy, EventBridge and CORS settings of a run-time registration. */
export const AccessPolicyModal: React.FC<Omit<BucketModalProps, "onDone">> = ({
    bucket,
    onDismiss,
}) => (
    <Modal
        visible
        size="large"
        onDismiss={onDismiss}
        header={`Access policy of ${locationText(bucket)}`}
        footer={
            <Box float="right">
                <Button variant="primary" onClick={onDismiss}>
                    Close
                </Button>
            </Box>
        }
    >
        <AccessPolicyPanel bucket={bucket} />
    </Modal>
);
