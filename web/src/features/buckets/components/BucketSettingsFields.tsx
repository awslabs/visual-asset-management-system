/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React, { useEffect, useId, useState } from "react";
import { fetchAllDatabases } from "../../../services/APIService";
import { BusyInput } from "../../orchestration/components/BusyControls";
import InfoTooltip from "../../orchestration/components/InfoTooltip";
import { SETTINGS_HELP, SETTINGS_TEXT } from "../constants";
import {
    BucketSettings,
    databaseIdError,
    descriptionError,
    kmsKeyArnError,
    layoutAllowsDatabaseCreate,
} from "../bucketRegistrations";
import { describedBy, Field } from "./BucketParts";
import { choiceInput, fieldDescription, fieldInput, fieldLabel } from "./bucketStyles";

/**
 * The fallback database suggestions: the databases the role may list that are on the registration
 * `bucketId` (their `defaultBucketId`), the only existing databases the API takes as a fallback; any other
 * name is the base of a new database bucket sync creates. Without a registration (the register form: a new
 * registration has no database yet) there are none, and nothing is read. A failed listing offers none;
 * the field still takes a typed id, which the API checks.
 */
export const useDatabaseIdOptions = (
    bucketId?: string | null
): { options: string[]; loading: boolean } => {
    const [options, setOptions] = useState<string[]>([]);
    const [loading, setLoading] = useState(!!bucketId);
    useEffect(() => {
        if (!bucketId) {
            setOptions([]);
            setLoading(false);
            return undefined;
        }
        let current = true;
        setLoading(true);
        fetchAllDatabases()
            .then((result: any) => {
                if (!current) return;
                const ids = Array.isArray(result)
                    ? result
                          .filter((database: any) => database?.defaultBucketId === bucketId)
                          .map((database: any) => database?.databaseId)
                          .filter((id: unknown): id is string => typeof id === "string")
                    : [];
                setOptions(ids.sort());
            })
            .catch(() => current && setOptions([]))
            .finally(() => current && setLoading(false));
        return () => {
            current = false;
        };
    }, [bucketId]);
    return { options, loading };
};

/** A setting's information control: what bucket sync does with the setting on and with it off. */
export const OnOffHelp: React.FC<{ name: string; help: { on: string; off: string } }> = ({
    name,
    help,
}) => (
    <InfoTooltip
        label={SETTINGS_HELP.label(name)}
        text={
            <span className="block space-y-1.5" data-testid="setting-help">
                <span className="block">
                    <span className="font-semibold">{SETTINGS_HELP.whenOn}</span> {help.on}
                </span>
                <span className="block">
                    <span className="font-semibold">{SETTINGS_HELP.whenOff}</span> {help.off}
                </span>
            </span>
        }
    />
);

/**
 * A direct-write checkbox with its information control after the label, outside it: a press on the
 * control inside the label would toggle the checkbox. The control sits on the label's first line.
 */
const SettingRow: React.FC<{ help: React.ReactNode; children: React.ReactNode }> = ({
    help,
    children,
}) => (
    <div className="flex items-start gap-1.5">
        {children}
        <span className="mt-0.5 flex shrink-0">{help}</span>
    </div>
);

export interface BucketSettingsFieldsProps {
    settings: BucketSettings;
    onChange: (settings: BucketSettings) => void;
    /** The registration's layout; database auto-create exists only with `{databaseId}/{assetId}`. */
    layout: string | null;
    /** Show the inline errors (after the first submit attempt). */
    showErrors: boolean;
    /** Editing an existing registration: a changed key sets it back to pending. */
    editing?: boolean;
    /** The registration being edited, whose databases the fallback database suggests. */
    bucketId?: string | null;
    /**
     * Editing a registration whose fallback database the API did not name to this role (it answered
     * `defaultSyncDatabaseId` null): the field may stay empty, and an empty field is not sent.
     */
    fallbackHidden?: boolean;
    /** The form is being sent: the fields keep focus and their values (`BusyInput`). */
    busy?: boolean;
}

/**
 * The settings a run-time registration's register and edit forms share: the fallback database
 * (typed, with the databases the role may list as suggestions), the KMS key, the direct-write
 * switches and the description.
 */
const BucketSettingsFields: React.FC<BucketSettingsFieldsProps> = ({
    settings,
    onChange,
    layout,
    showErrors,
    editing = false,
    bucketId = null,
    fallbackHidden = false,
    busy = false,
}) => {
    const { options } = useDatabaseIdOptions(editing ? bucketId : null);
    const set = (patch: Partial<BucketSettings>) => onChange({ ...settings, ...patch });
    const databaseLayout = layoutAllowsDatabaseCreate(layout);
    const base = useId();
    const ids = {
        database: `${base}-database`,
        databaseList: `${base}-database-list`,
        kms: `${base}-kms`,
        description: `${base}-description-field`,
        directWrites: `${base}-direct-writes`,
    };
    const databaseErr = showErrors
        ? databaseIdError(settings.defaultSyncDatabaseId, {
              register: !editing,
              fallbackHidden: editing && fallbackHidden,
          })
        : undefined;
    const kmsErr = showErrors ? kmsKeyArnError(settings.bucketKmsKeyArn) : undefined;
    const descriptionErr = showErrors ? descriptionError(settings.description) : undefined;
    const databaseHelp = !editing
        ? SETTINGS_TEXT.fallbackDatabaseRegisterDescription()
        : fallbackHidden
        ? SETTINGS_TEXT.fallbackDatabaseHiddenDescription()
        : SETTINGS_TEXT.fallbackDatabaseEditDescription();
    const kmsHelp = editing
        ? SETTINGS_TEXT.kmsKeyEditDescription
        : SETTINGS_TEXT.kmsKeyRegisterDescription;
    return (
        <div className="space-y-4">
            <Field
                id={ids.database}
                label={SETTINGS_TEXT.fallbackDatabase()}
                description={databaseHelp}
                error={databaseErr}
                info={
                    <InfoTooltip
                        label={SETTINGS_HELP.label(SETTINGS_TEXT.fallbackDatabase())}
                        text={SETTINGS_HELP.fallbackDatabase()}
                    />
                }
            >
                <BusyInput
                    busy={busy}
                    id={ids.database}
                    type="text"
                    list={options.length > 0 ? ids.databaseList : undefined}
                    autoComplete="off"
                    value={settings.defaultSyncDatabaseId}
                    onChange={(event) => set({ defaultSyncDatabaseId: event.target.value })}
                    placeholder={SETTINGS_TEXT.fallbackDatabasePlaceholder()}
                    aria-invalid={databaseErr ? true : undefined}
                    aria-describedby={describedBy(ids.database, {
                        description: databaseHelp,
                        error: databaseErr,
                    })}
                    data-testid="bucket-fallback-database"
                    className={fieldInput}
                />
                {options.length > 0 && (
                    <datalist
                        id={ids.databaseList}
                        aria-label={SETTINGS_TEXT.fallbackDatabaseSuggestions()}
                    >
                        {options.map((value) => (
                            <option key={value} value={value} />
                        ))}
                    </datalist>
                )}
            </Field>
            <Field id={ids.kms} label={SETTINGS_TEXT.kmsKey} description={kmsHelp} error={kmsErr}>
                <BusyInput
                    busy={busy}
                    id={ids.kms}
                    type="text"
                    autoComplete="off"
                    spellCheck={false}
                    value={settings.bucketKmsKeyArn}
                    onChange={(event) => set({ bucketKmsKeyArn: event.target.value })}
                    aria-invalid={kmsErr ? true : undefined}
                    aria-describedby={describedBy(ids.kms, { description: kmsHelp, error: kmsErr })}
                    data-testid="bucket-kms-key"
                    className={`${fieldInput} font-mono`}
                />
            </Field>
            <fieldset className="m-0 min-w-0 border-0 p-0">
                <legend className={fieldLabel}>{SETTINGS_TEXT.directWrites}</legend>
                <div className="space-y-2">
                    <SettingRow
                        help={
                            <OnOffHelp
                                name={SETTINGS_TEXT.autoCreateAssets()}
                                help={SETTINGS_HELP.autoCreateAssets(layout)}
                            />
                        }
                    >
                        <label className="flex min-w-0 items-start gap-2 text-sm text-text-primary">
                            <BusyInput
                                busy={busy}
                                type="checkbox"
                                checked={settings.autoCreateAssets}
                                onChange={(event) =>
                                    set({ autoCreateAssets: event.target.checked })
                                }
                                className={choiceInput}
                            />
                            <span>{SETTINGS_TEXT.autoCreateAssets()}</span>
                        </label>
                    </SettingRow>
                    <SettingRow
                        help={
                            <OnOffHelp
                                name={SETTINGS_TEXT.autoCreateDatabases()}
                                help={SETTINGS_HELP.autoCreateDatabases(layout)}
                            />
                        }
                    >
                        <label
                            className={`flex min-w-0 items-start gap-2 text-sm ${
                                databaseLayout ? "text-text-primary" : "text-text-disabled"
                            }`}
                        >
                            <BusyInput
                                busy={busy}
                                type="checkbox"
                                checked={databaseLayout && settings.autoCreateDatabases}
                                disabled={!databaseLayout}
                                onChange={(event) =>
                                    set({ autoCreateDatabases: event.target.checked })
                                }
                                aria-describedby={
                                    databaseLayout ? undefined : `${ids.directWrites}-layout-only`
                                }
                                className={choiceInput}
                            />
                            <span>
                                {SETTINGS_TEXT.autoCreateDatabases()}
                                {!databaseLayout && (
                                    <span
                                        id={`${ids.directWrites}-layout-only`}
                                        className="block text-xs text-text-secondary"
                                    >
                                        {SETTINGS_TEXT.autoCreateDatabasesLayoutOnly}
                                    </span>
                                )}
                            </span>
                        </label>
                    </SettingRow>
                    <SettingRow
                        help={
                            <OnOffHelp
                                name={SETTINGS_TEXT.tagSyncedObjects()}
                                help={SETTINGS_HELP.tagSyncedObjects(layout)}
                            />
                        }
                    >
                        <label className="flex min-w-0 items-start gap-2 text-sm text-text-primary">
                            <BusyInput
                                busy={busy}
                                type="checkbox"
                                checked={settings.tagSyncedObjects}
                                onChange={(event) =>
                                    set({ tagSyncedObjects: event.target.checked })
                                }
                                className={choiceInput}
                            />
                            <span>{SETTINGS_TEXT.tagSyncedObjects()}</span>
                        </label>
                    </SettingRow>
                </div>
            </fieldset>
            <div>
                <label htmlFor={ids.description} className={fieldLabel}>
                    {SETTINGS_TEXT.description}
                </label>
                <textarea
                    id={ids.description}
                    value={settings.description}
                    readOnly={busy}
                    aria-disabled={busy || undefined}
                    onChange={(event) => {
                        if (!busy) set({ description: event.target.value });
                    }}
                    rows={2}
                    aria-invalid={descriptionErr ? true : undefined}
                    aria-describedby={describedBy(ids.description, {
                        description: SETTINGS_TEXT.descriptionConstraint,
                        error: descriptionErr,
                    })}
                    className={`${fieldInput} resize-y`}
                />
                <p id={`${ids.description}-description`} className={fieldDescription}>
                    {SETTINGS_TEXT.descriptionConstraint}
                </p>
                {descriptionErr && (
                    <p id={`${ids.description}-error`} className="mt-1 text-sm text-vams-error">
                        {descriptionErr}
                    </p>
                )}
            </div>
        </div>
    );
};

export default BucketSettingsFields;
