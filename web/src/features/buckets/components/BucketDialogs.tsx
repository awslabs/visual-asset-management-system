/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The row actions' dialogs of Bucket Management, on the kit's `Dialog`: edit settings, enable,
 * disable, delete, validate and the access policy. Each mutation is confirmed with a toast as the
 * dialog closes, and a refusal is shown both inline (with the API's message, the dialog stays open)
 * and as a toast. The API decides every call.
 */

import React, { useEffect, useId, useState } from "react";
import {
    deleteBucketRegistration,
    fetchBucketRegistration,
    updateBucketRegistration,
} from "../../../services/APIService";
import Callout from "../../orchestration/components/Callout";
import Dialog from "../../orchestration/components/Dialog";
import { BusyButton, BusyInput } from "../../orchestration/components/BusyControls";
import { btnDanger, btnPrimary, btnSecondary } from "../../orchestration/components/controlStyles";
import type { ReturnFocusTo } from "../../orchestration/components/useReturnFocus";
import { toastErrorMessage, useToast } from "../../orchestration/components/ToastProvider";
import {
    DELETE_RESULT_DISCONNECTED,
    DELETE_RESULT_REMOVED,
    DIALOG_TEXT,
    STATUS_ACTIVE,
    STATUS_DISABLED,
    TOAST_TEXT,
} from "../constants";
import {
    BucketRegistration,
    BucketSettings,
    BucketValidation,
    changedSettings,
    deleteOutcome,
    enableValidationReason,
    locationText,
    settingsError,
    settingsOf,
} from "../bucketRegistrations";
import { useValidationRun } from "../useValidationRun";
import { AccessPolicyPanel } from "./AccessPolicyPanel";
import BucketSettingsFields from "./BucketSettingsFields";
import { ActionButton, TextWithLocation } from "./BucketParts";
import { breakAnywhere, fieldInput, fieldLabel } from "./bucketStyles";
import ValidationReport from "./ValidationReport";

export interface BucketDialogProps {
    bucket: BucketRegistration;
    /** Closed without a change (Cancel, Escape, the close button). */
    onClose: () => void;
    /** The change was made; the page closes the dialog and reloads the list. */
    onDone: (change: { removed?: boolean }) => void;
    returnFocusTo?: ReturnFocusTo;
}

/** The dialog's inline refusal: the API's message, announced at once. */
const DialogError: React.FC<{ message: string | null; testId: string }> = ({ message, testId }) =>
    message ? (
        <div data-testid={testId}>
            <Callout tone="error" role="alert">
                <span className={breakAnywhere}>{message}</span>
            </Callout>
        </div>
    ) : null;

const closeHandler = (onClose: () => void) => (open: boolean) => {
    if (!open) onClose();
};

/** Edit settings of a run-time registration (fallback database, sync settings, KMS key, text). */
export const EditBucketDialog: React.FC<BucketDialogProps> = ({
    bucket,
    onClose,
    onDone,
    returnFocusTo,
}) => {
    const toast = useToast();
    const location = locationText(bucket);
    const [before] = useState<BucketSettings>(() => settingsOf(bucket));
    // The API answers the fallback database only to a role that may read it; otherwise the field starts
    // empty, may stay so, and is then not sent (the stored one stays).
    const rules = { fallbackHidden: !bucket.defaultSyncDatabaseId };
    const [settings, setSettings] = useState<BucketSettings>(before);
    const [showErrors, setShowErrors] = useState(false);
    const [saving, setSaving] = useState(false);
    const [error, setError] = useState<string | null>(null);
    const changes = changedSettings(before, settings);
    const nothingChanged = Object.keys(changes).length === 0;

    const save = async () => {
        setShowErrors(true);
        if (settingsError(settings, rules) || nothingChanged || saving) return;
        setSaving(true);
        setError(null);
        const result = await updateBucketRegistration({ bucketId: bucket.bucketId, ...changes });
        setSaving(false);
        if (result[0] !== true) {
            setError(result[1]);
            toast.error(TOAST_TEXT.saveFailed, {
                description: TOAST_TEXT.about(location, toastErrorMessage(result[1])),
            });
            return;
        }
        toast.success(TOAST_TEXT.saved, {
            description: TOAST_TEXT.about(location, result[1]?.message),
        });
        onDone({});
    };

    return (
        <Dialog
            open
            onOpenChange={closeHandler(onClose)}
            title={DIALOG_TEXT.editTitle(location)}
            titleContent={
                <TextWithLocation text={DIALOG_TEXT.editTitle(location)} location={location} />
            }
            busy={saving}
            returnFocusTo={returnFocusTo}
            footer={
                <>
                    <BusyButton busy={saving} onClick={onClose} className={btnSecondary}>
                        {DIALOG_TEXT.cancel}
                    </BusyButton>
                    <ActionButton
                        onClick={() => void save()}
                        busy={saving}
                        busyLabel={DIALOG_TEXT.saving}
                        disabledReason={nothingChanged ? DIALOG_TEXT.nothingChanged : undefined}
                        className={btnPrimary}
                        testId="save-bucket-settings-button"
                    >
                        {DIALOG_TEXT.save}
                    </ActionButton>
                </>
            }
        >
            <div className="space-y-4">
                <DialogError message={error} testId="edit-bucket-error" />
                <p className="text-sm text-text-secondary">{DIALOG_TEXT.editIntro}</p>
                <BucketSettingsFields
                    settings={settings}
                    onChange={setSettings}
                    layout={bucket.assetLayout ?? null}
                    showErrors={showErrors}
                    editing
                    bucketId={bucket.bucketId}
                    fallbackHidden={rules.fallbackHidden}
                    busy={saving}
                />
            </div>
        </Dialog>
    );
};

/**
 * Delete a run-time registration. The user types the bucket name to confirm; the dialog says, from
 * the row's `deleteAction` as the API answered it, whether the registration is removed or disconnected.
 */
export const DeleteBucketDialog: React.FC<BucketDialogProps> = ({
    bucket,
    onClose,
    onDone,
    returnFocusTo,
}) => {
    const toast = useToast();
    const location = locationText(bucket);
    const confirmId = useId();
    const [typed, setTyped] = useState("");
    const [deleting, setDeleting] = useState(false);
    const [error, setError] = useState<string | null>(null);
    const outcome = deleteOutcome(bucket);
    const confirmed = typed === bucket.bucketName;

    const remove = async () => {
        if (!confirmed || deleting) return;
        setDeleting(true);
        setError(null);
        const result = await deleteBucketRegistration({ bucketId: bucket.bucketId });
        setDeleting(false);
        if (result[0] !== true) {
            setError(result[1]);
            toast.error(TOAST_TEXT.deleteFailed, {
                description: TOAST_TEXT.about(location, toastErrorMessage(result[1])),
            });
            return;
        }
        const disconnected = result[1]?.action === DELETE_RESULT_DISCONNECTED;
        if (disconnected) {
            toast.success(TOAST_TEXT.disconnected, {
                description: TOAST_TEXT.disconnectedDescription(location),
            });
        } else {
            toast.success(TOAST_TEXT.removed, { description: location });
        }
        // A removed row leaves the list; a disconnected one stays, with its new status.
        onDone({ removed: !disconnected });
    };

    return (
        <Dialog
            open
            onOpenChange={closeHandler(onClose)}
            title={DIALOG_TEXT.deleteTitle(location)}
            titleContent={
                <TextWithLocation text={DIALOG_TEXT.deleteTitle(location)} location={location} />
            }
            busy={deleting}
            returnFocusTo={returnFocusTo}
            footer={
                <>
                    <BusyButton busy={deleting} onClick={onClose} className={btnSecondary}>
                        {DIALOG_TEXT.cancel}
                    </BusyButton>
                    <ActionButton
                        onClick={() => void remove()}
                        busy={deleting}
                        busyLabel={DIALOG_TEXT.deleting}
                        disabledReason={confirmed ? undefined : DIALOG_TEXT.typeToConfirm}
                        className={btnDanger}
                        testId="confirm-delete-bucket-button"
                    >
                        {DIALOG_TEXT.delete}
                    </ActionButton>
                </>
            }
        >
            <div className="space-y-4">
                <DialogError message={error} testId="delete-bucket-error" />
                <p className="text-sm" data-testid="delete-bucket-outcome">
                    {outcome === DELETE_RESULT_DISCONNECTED
                        ? DIALOG_TEXT.deleteDisconnects()
                        : outcome === DELETE_RESULT_REMOVED
                        ? DIALOG_TEXT.deleteRemoves
                        : DIALOG_TEXT.deleteEither}
                </p>
                <p className="text-sm text-text-secondary">{DIALOG_TEXT.deletePolicyNote}</p>
                <div>
                    <label htmlFor={confirmId} className={`${fieldLabel} ${breakAnywhere}`}>
                        {DIALOG_TEXT.deleteConfirmLabel(bucket.bucketName)}
                    </label>
                    <BusyInput
                        busy={deleting}
                        id={confirmId}
                        type="text"
                        autoComplete="off"
                        spellCheck={false}
                        value={typed}
                        onChange={(event) => setTyped(event.target.value)}
                        onKeyDown={(event) => {
                            if (event.key === "Enter") void remove();
                        }}
                        data-testid="delete-bucket-confirm-input"
                        className={fieldInput}
                    />
                </div>
            </div>
        </Dialog>
    );
};

/** The status change of Enable and Disable, with its texts. */
const StatusChangeDialog: React.FC<
    BucketDialogProps & {
        target: typeof STATUS_ACTIVE | typeof STATUS_DISABLED;
    }
> = ({ bucket, onClose, onDone, returnFocusTo, target }) => {
    const toast = useToast();
    const location = locationText(bucket);
    const [saving, setSaving] = useState(false);
    const [error, setError] = useState<string | null>(null);
    const enabling = target === STATUS_ACTIVE;
    // Enable reads the registration's latest validation run (the list does not carry it): undefined while
    // the read runs, null when none ran. A failed read greys nothing; the API decides the enable either way.
    const [latest, setLatest] = useState<BucketValidation | null | undefined>(undefined);
    const [latestRead, setLatestRead] = useState(!enabling);
    useEffect(() => {
        if (!enabling) return undefined;
        let current = true;
        fetchBucketRegistration({ bucketId: bucket.bucketId }).then((result) => {
            if (!current) return;
            setLatest(result[0] === true ? result[1]?.validation ?? null : undefined);
            setLatestRead(true);
        });
        return () => {
            current = false;
        };
    }, [enabling, bucket.bucketId]);
    const runReason = !enabling
        ? undefined
        : !latestRead
        ? DIALOG_TEXT.enableChecking
        : latest === undefined
        ? undefined
        : enableValidationReason(latest);

    const send = async () => {
        if (saving || runReason) return;
        setSaving(true);
        setError(null);
        const result = await updateBucketRegistration({
            bucketId: bucket.bucketId,
            status: target,
        });
        setSaving(false);
        if (result[0] !== true) {
            setError(result[1]);
            toast.error(enabling ? TOAST_TEXT.enableFailed : TOAST_TEXT.disableFailed, {
                description: TOAST_TEXT.about(location, toastErrorMessage(result[1])),
            });
            return;
        }
        toast.success(enabling ? TOAST_TEXT.enabled : TOAST_TEXT.disabled, {
            description: TOAST_TEXT.about(location, result[1]?.message),
        });
        onDone({});
    };

    const title = enabling ? DIALOG_TEXT.enableTitle(location) : DIALOG_TEXT.disableTitle(location);
    return (
        <Dialog
            open
            onOpenChange={closeHandler(onClose)}
            title={title}
            titleContent={<TextWithLocation text={title} location={location} />}
            busy={saving}
            returnFocusTo={returnFocusTo}
            footer={
                <>
                    <BusyButton busy={saving} onClick={onClose} className={btnSecondary}>
                        {DIALOG_TEXT.cancel}
                    </BusyButton>
                    <ActionButton
                        onClick={() => void send()}
                        busy={saving}
                        busyLabel={enabling ? DIALOG_TEXT.enabling : DIALOG_TEXT.disabling}
                        disabledReason={runReason}
                        className={enabling ? btnPrimary : btnDanger}
                        testId={
                            enabling
                                ? "confirm-enable-bucket-button"
                                : "confirm-disable-bucket-button"
                        }
                    >
                        {enabling ? DIALOG_TEXT.enable : DIALOG_TEXT.disable}
                    </ActionButton>
                </>
            }
        >
            <div className="space-y-4">
                <DialogError
                    message={error}
                    testId={enabling ? "enable-bucket-error" : "disable-bucket-error"}
                />
                {enabling ? (
                    <>
                        <p className="text-sm" data-testid="enable-bucket-requirement">
                            {DIALOG_TEXT.enableBody()}
                        </p>
                        {latestRead && runReason && (
                            <div data-testid="enable-bucket-not-validated">
                                <Callout tone="info">{DIALOG_TEXT.enableNotValidated}</Callout>
                            </div>
                        )}
                    </>
                ) : (
                    <>
                        <p className="text-sm">{DIALOG_TEXT.disableBody()}</p>
                        <div data-testid="disable-bucket-files-note">
                            <Callout tone="warning">{DIALOG_TEXT.disableFilesNote()}</Callout>
                        </div>
                    </>
                )}
            </div>
        </Dialog>
    );
};

/** Enable a registration: the API needs a passed validation run of the current settings. */
export const EnableBucketDialog: React.FC<BucketDialogProps> = (props) => (
    <StatusChangeDialog {...props} target={STATUS_ACTIVE} />
);

/**
 * Disable a registration: VAMS stops using the bucket. Enabling it again needs, as any enable, a
 * validation run of its current settings that passed in the last 24 hours.
 */
export const DisableBucketDialog: React.FC<BucketDialogProps> = (props) => (
    <StatusChangeDialog {...props} target={STATUS_DISABLED} />
);

/** The latest validation report of a registration, with the button that runs a new validation. */
export const ValidateBucketDialog: React.FC<
    Omit<BucketDialogProps, "onDone"> & { runDisabledReason?: string }
> = ({ bucket, onClose, returnFocusTo, runDisabledReason }) => {
    // Closing the dialog unmounts the hook, which stops a run's polling (the run itself goes on).
    const run = useValidationRun(bucket.bucketId);
    const location = locationText(bucket);
    return (
        <Dialog
            open
            size="lg"
            onOpenChange={closeHandler(onClose)}
            title={DIALOG_TEXT.validateTitle(location)}
            titleContent={
                <TextWithLocation text={DIALOG_TEXT.validateTitle(location)} location={location} />
            }
            returnFocusTo={returnFocusTo}
            footer={
                <button type="button" onClick={onClose} className={btnSecondary}>
                    {DIALOG_TEXT.close}
                </button>
            }
        >
            <ValidationReport
                run={run}
                location={location}
                runDisabledReason={runDisabledReason}
                emphasis="primary"
            />
        </Dialog>
    );
};

/** The generated bucket policy, key policy, EventBridge and CORS settings of a run-time registration. */
export const AccessPolicyDialog: React.FC<Omit<BucketDialogProps, "onDone">> = ({
    bucket,
    onClose,
    returnFocusTo,
}) => (
    <Dialog
        open
        size="lg"
        onOpenChange={closeHandler(onClose)}
        title={DIALOG_TEXT.policyTitle(locationText(bucket))}
        titleContent={
            <TextWithLocation
                text={DIALOG_TEXT.policyTitle(locationText(bucket))}
                location={locationText(bucket)}
            />
        }
        returnFocusTo={returnFocusTo}
        footer={
            <button type="button" onClick={onClose} className={btnSecondary}>
                {DIALOG_TEXT.close}
            </button>
        }
    >
        <AccessPolicyPanel bucket={bucket} />
    </Dialog>
);
