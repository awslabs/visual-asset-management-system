/*
 * Copyright 2023 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import type { FieldMeta } from "../types";
import styles from "../styles.module.css";

interface Bucket {
    bucketArn: string;
    baseAssetsPrefix: string;
    defaultSyncDatabaseId: string;
    isDefault?: boolean;
    bucketAccountId?: string;
    bucketRegion?: string;
    bucketKmsKeyArn?: string;
    useS3TransferAcceleration?: boolean;
    tagSyncedObjects?: boolean;
    assetLayout?: string;
    autoCreateAssets?: boolean;
    autoCreateDatabases?: boolean;
}

// The folder layouts of new assets under the prefix (#1979). Blank emits no key: a registration the
// deployment creates then takes "{databaseId}/{assetId}", and the deployment refuses it on a prefix that
// already holds objects.
const ASSET_LAYOUT_OPTIONS = [
    {
        value: "",
        label: "Not set: {databaseId}/{assetId} for a new registration on an empty prefix",
    },
    { value: "{assetId}", label: "{assetId}" },
    { value: "{databaseId}/{assetId}", label: "{databaseId}/{assetId}" },
];

/** Optional keys omitted from the emitted config when left blank. */
type OptionalKey = "bucketAccountId" | "bucketRegion" | "bucketKmsKeyArn";

interface Props {
    field: FieldMeta;
    value: Bucket[] | null;
    onChange: (value: Bucket[] | null) => void;
}

const EMPTY: Bucket = {
    bucketArn: "",
    baseAssetsPrefix: "/",
    defaultSyncDatabaseId: "",
    isDefault: false,
};

/**
 * Editor for app.assetBuckets.externalAssetBuckets. Emits `null` when empty
 * (matching the template convention — config.ts treats null/[] differently:
 * createNewBucket=false with null externals is an error).
 */
export default function ExternalBucketsField({ field, value, onChange }: Props) {
    const buckets: Bucket[] = Array.isArray(value) ? value : [];

    const update = (next: Bucket[]) => onChange(next.length === 0 ? null : next);

    const updateField = (
        index: number,
        key: "bucketArn" | "baseAssetsPrefix" | "defaultSyncDatabaseId",
        next: string
    ) => {
        const copy = buckets.map((b) => ({ ...b }));
        copy[index][key] = next;
        update(copy);
    };

    // A blank optional value is deleted rather than emitted as "", which getConfig() would otherwise
    // read as a supplied-but-invalid account id, Region, or key ARN.
    const updateOptionalField = (index: number, key: OptionalKey, next: string) => {
        const copy = buckets.map((b) => ({ ...b }));
        if (next.trim() === "") {
            delete copy[index][key];
        } else {
            copy[index][key] = next;
        }
        update(copy);
    };

    // Only one bucket may be the default; setting one clears the rest.
    const setDefault = (index: number, next: boolean) => {
        const copy = buckets.map((b, i) => ({ ...b, isDefault: next && i === index }));
        update(copy);
    };

    // Emitted only when true, so an entry that does not use acceleration stays unchanged.
    const setAccelerated = (index: number, next: boolean) => {
        const copy = buckets.map((b) => ({ ...b }));
        if (next) {
            copy[index].useS3TransferAcceleration = true;
        } else {
            delete copy[index].useS3TransferAcceleration;
        }
        update(copy);
    };

    // Emitted only when off, so an entry that keeps the default (on) stays unchanged.
    const setTagged = (index: number, next: boolean) => {
        const copy = buckets.map((b) => ({ ...b }));
        if (next) {
            delete copy[index].tagSyncedObjects;
        } else {
            copy[index].tagSyncedObjects = false;
        }
        update(copy);
    };

    // Blank deletes the key, so the entry takes the default only for a new registration.
    const setLayout = (index: number, next: string) => {
        const copy = buckets.map((b) => ({ ...b }));
        if (next === "") {
            delete copy[index].assetLayout;
        } else {
            copy[index].assetLayout = next;
        }
        update(copy);
    };

    // autoCreateAssets is emitted only when off and autoCreateDatabases only when on, so an entry that
    // keeps the defaults stays unchanged.
    const setAutoCreate = (
        index: number,
        key: "autoCreateAssets" | "autoCreateDatabases",
        next: boolean
    ) => {
        const copy = buckets.map((b) => ({ ...b }));
        if (next === (key === "autoCreateAssets")) {
            delete copy[index][key];
        } else {
            copy[index][key] = next;
        }
        update(copy);
    };

    const removeAt = (index: number) => update(buckets.filter((_, i) => i !== index));

    const add = () => update([...buckets, { ...EMPTY }]);

    return (
        <div className={styles.field}>
            <label className={styles.fieldLabel}>{field.label}</label>
            {buckets.map((bucket, index) => (
                <div className={styles.bucketCard} key={index}>
                    <div className={styles.field}>
                        <label className={styles.fieldLabel}>Bucket ARN</label>
                        <input
                            className={styles.input}
                            placeholder="arn:aws:s3:::my-bucket"
                            value={bucket.bucketArn}
                            onChange={(e) => updateField(index, "bucketArn", e.target.value)}
                        />
                    </div>
                    <div className={styles.field}>
                        <label className={styles.fieldLabel}>Base assets prefix</label>
                        <input
                            className={styles.input}
                            placeholder="/"
                            value={bucket.baseAssetsPrefix}
                            onChange={(e) => updateField(index, "baseAssetsPrefix", e.target.value)}
                        />
                    </div>
                    <div className={styles.field}>
                        <label className={styles.fieldLabel}>Default sync database ID</label>
                        <input
                            className={styles.input}
                            value={bucket.defaultSyncDatabaseId}
                            onChange={(e) =>
                                updateField(index, "defaultSyncDatabaseId", e.target.value)
                            }
                        />
                    </div>
                    <div className={styles.field}>
                        <label className={styles.fieldLabel}>
                            <input
                                type="checkbox"
                                checked={!!bucket.isDefault}
                                onChange={(e) => setDefault(index, e.target.checked)}
                            />{" "}
                            Default asset bucket (houses pipeline template + run I/O data)
                        </label>
                    </div>
                    <div className={styles.field}>
                        <label className={styles.fieldLabel}>
                            <input
                                type="checkbox"
                                checked={!!bucket.useS3TransferAcceleration}
                                onChange={(e) => setAccelerated(index, e.target.checked)}
                            />{" "}
                            Use S3 Transfer Acceleration (the bucket owner must enable it first)
                        </label>
                    </div>
                    <div className={styles.field}>
                        <label className={styles.fieldLabel}>
                            <input
                                type="checkbox"
                                checked={bucket.tagSyncedObjects !== false}
                                onChange={(e) => setTagged(index, e.target.checked)}
                            />{" "}
                            Tag synced objects with VAMS:databaseId and VAMS:assetId
                        </label>
                    </div>
                    <div className={styles.field}>
                        <label className={styles.fieldLabel}>
                            Asset layout under the prefix (a stored registration keeps its own)
                        </label>
                        <select
                            className={styles.select}
                            value={bucket.assetLayout ?? ""}
                            onChange={(e) => setLayout(index, e.target.value)}
                        >
                            {ASSET_LAYOUT_OPTIONS.map((option) => (
                                <option key={option.value} value={option.value}>
                                    {option.label}
                                </option>
                            ))}
                        </select>
                    </div>
                    <div className={styles.field}>
                        <label className={styles.fieldLabel}>
                            <input
                                type="checkbox"
                                checked={bucket.autoCreateAssets !== false}
                                onChange={(e) =>
                                    setAutoCreate(index, "autoCreateAssets", e.target.checked)
                                }
                            />{" "}
                            Create an asset for a direct write into a folder no asset owns
                        </label>
                    </div>
                    <div className={styles.field}>
                        <label className={styles.fieldLabel}>
                            <input
                                type="checkbox"
                                checked={bucket.autoCreateDatabases === true}
                                onChange={(e) =>
                                    setAutoCreate(index, "autoCreateDatabases", e.target.checked)
                                }
                            />{" "}
                            Create the database a direct write names when it does not exist (only
                            with the {"{databaseId}/{assetId}"} layout)
                        </label>
                    </div>
                    <div className={styles.field}>
                        <label className={styles.fieldLabel}>
                            Bucket account ID (leave blank for the deployment account)
                        </label>
                        <input
                            className={styles.input}
                            placeholder="111122223333"
                            value={bucket.bucketAccountId ?? ""}
                            onChange={(e) =>
                                updateOptionalField(index, "bucketAccountId", e.target.value)
                            }
                        />
                    </div>
                    <div className={styles.field}>
                        <label className={styles.fieldLabel}>
                            Bucket Region (leave blank for the deployment Region)
                        </label>
                        <input
                            className={styles.input}
                            placeholder="us-east-1"
                            value={bucket.bucketRegion ?? ""}
                            onChange={(e) =>
                                updateOptionalField(index, "bucketRegion", e.target.value)
                            }
                        />
                    </div>
                    <div className={styles.field}>
                        <label className={styles.fieldLabel}>
                            Bucket KMS key ARN (required for a customer managed key)
                        </label>
                        <input
                            className={styles.input}
                            placeholder="arn:aws:kms:us-east-1:111122223333:key/00000000-0000-0000-0000-000000000000"
                            value={bucket.bucketKmsKeyArn ?? ""}
                            onChange={(e) =>
                                updateOptionalField(index, "bucketKmsKeyArn", e.target.value)
                            }
                        />
                    </div>
                    <button
                        type="button"
                        className={styles.iconButton}
                        onClick={() => removeAt(index)}
                    >
                        Remove bucket
                    </button>
                </div>
            ))}
            <button type="button" className={styles.addButton} onClick={add}>
                + Add external bucket
            </button>
            {field.help && <small className={styles.fieldHelp}>{field.help}</small>}
        </div>
    );
}
