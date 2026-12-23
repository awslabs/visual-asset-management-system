/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React, { useEffect, useState } from "react";
import Autosuggest from "@cloudscape-design/components/autosuggest";
import Checkbox from "@cloudscape-design/components/checkbox";
import FormField from "@cloudscape-design/components/form-field";
import Input from "@cloudscape-design/components/input";
import SpaceBetween from "@cloudscape-design/components/space-between";
import Textarea from "@cloudscape-design/components/textarea";
import { fetchAllDatabases } from "../../services/APIService";
import Synonyms from "../../synonyms";
import {
    databaseIdError,
    descriptionError,
    kmsKeyArnError,
    LAYOUT_DATABASE_ASSET,
    MAX_DESCRIPTION_LENGTH,
} from "./bucketRegistrations";

/** The settings of a run-time registration that register and edit both set. */
export interface BucketSettings {
    defaultSyncDatabaseId: string;
    bucketKmsKeyArn: string;
    autoCreateAssets: boolean;
    autoCreateDatabases: boolean;
    tagSyncedObjects: boolean;
    description: string;
}

/** The first inline error of the settings, or undefined when the form may be sent. */
export const settingsError = (settings: BucketSettings): string | undefined =>
    databaseIdError(settings.defaultSyncDatabaseId) ||
    kmsKeyArnError(settings.bucketKmsKeyArn) ||
    descriptionError(settings.description);

/**
 * The database ids the role may list, for the fallback database suggestions. A failed listing
 * offers none; the field still takes a typed id, which the API checks.
 */
export const useDatabaseIdOptions = (): { options: { value: string }[]; loading: boolean } => {
    const [options, setOptions] = useState<{ value: string }[]>([]);
    const [loading, setLoading] = useState(true);
    useEffect(() => {
        let current = true;
        fetchAllDatabases()
            .then((result: any) => {
                if (!current) return;
                const ids = Array.isArray(result)
                    ? result
                          .map((database: any) => database?.databaseId)
                          .filter((id: unknown): id is string => typeof id === "string")
                    : [];
                setOptions(ids.sort().map((value) => ({ value })));
            })
            .catch(() => current && setOptions([]))
            .finally(() => current && setLoading(false));
        return () => {
            current = false;
        };
    }, []);
    return { options, loading };
};

export interface BucketSettingsFieldsProps {
    settings: BucketSettings;
    onChange: (settings: BucketSettings) => void;
    /** The registration's layout; database auto-create exists only with `{databaseId}/{assetId}`. */
    layout: string | null;
    /** Show the inline errors (after the first submit attempt). */
    showErrors: boolean;
    /** Editing an existing registration: a changed key sets it back to pending. */
    editing?: boolean;
}

const BucketSettingsFields: React.FC<BucketSettingsFieldsProps> = ({
    settings,
    onChange,
    layout,
    showErrors,
    editing = false,
}) => {
    const { options, loading } = useDatabaseIdOptions();
    const set = (patch: Partial<BucketSettings>) => onChange({ ...settings, ...patch });
    const databaseLayout = layout === null || layout === LAYOUT_DATABASE_ASSET;
    return (
        <SpaceBetween size="m">
            <FormField
                label={`Fallback ${Synonyms.database}`}
                description={`Bucket sync puts a file written directly to the bucket into this ${Synonyms.database} when its folder names none it can use.`}
                errorText={showErrors ? databaseIdError(settings.defaultSyncDatabaseId) : undefined}
            >
                <Autosuggest
                    value={settings.defaultSyncDatabaseId}
                    onChange={({ detail }) => set({ defaultSyncDatabaseId: detail.value })}
                    options={options}
                    statusType={loading ? "loading" : "finished"}
                    loadingText={`Loading ${Synonyms.databases}`}
                    enteredTextLabel={(value) => `Use "${value}"`}
                    placeholder={`${Synonyms.Database} ID`}
                    ariaLabel={`Fallback ${Synonyms.database}`}
                    empty={`No ${Synonyms.databases} found`}
                    data-testid="bucket-fallback-database"
                />
            </FormField>
            <FormField
                label="KMS key ARN - optional"
                description={
                    editing
                        ? "The customer managed key the bucket encrypts with. A changed key sets the bucket back to pending until it passes validation again; clear the field to remove the key."
                        : "The customer managed key the bucket encrypts with: a key of this account in the bucket's Region. Leave empty for SSE-S3."
                }
                errorText={showErrors ? kmsKeyArnError(settings.bucketKmsKeyArn) : undefined}
            >
                <Input
                    value={settings.bucketKmsKeyArn}
                    onChange={({ detail }) => set({ bucketKmsKeyArn: detail.value })}
                    ariaLabel="KMS key ARN"
                    data-testid="bucket-kms-key"
                />
            </FormField>
            <FormField label="Direct writes">
                <SpaceBetween size="xs">
                    <Checkbox
                        checked={settings.autoCreateAssets}
                        onChange={({ detail }) => set({ autoCreateAssets: detail.checked })}
                    >
                        {`Create an ${Synonyms.asset} for a file written into a folder no ${Synonyms.asset} owns`}
                    </Checkbox>
                    <Checkbox
                        checked={databaseLayout && settings.autoCreateDatabases}
                        disabled={!databaseLayout}
                        onChange={({ detail }) => set({ autoCreateDatabases: detail.checked })}
                        description={
                            databaseLayout
                                ? undefined
                                : `Only with the ${LAYOUT_DATABASE_ASSET} layout.`
                        }
                    >
                        {`Create the ${Synonyms.database} a folder names when it does not exist`}
                    </Checkbox>
                    <Checkbox
                        checked={settings.tagSyncedObjects}
                        onChange={({ detail }) => set({ tagSyncedObjects: detail.checked })}
                    >
                        Tag the file versions bucket sync records
                    </Checkbox>
                </SpaceBetween>
            </FormField>
            <FormField
                label="Description - optional"
                constraintText={`At most ${MAX_DESCRIPTION_LENGTH} characters.`}
                errorText={showErrors ? descriptionError(settings.description) : undefined}
            >
                <Textarea
                    value={settings.description}
                    onChange={({ detail }) => set({ description: detail.value })}
                    ariaLabel="Description"
                    rows={2}
                />
            </FormField>
        </SpaceBetween>
    );
};

export default BucketSettingsFields;
