/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * What the Review and Upload step of Create Asset shows (#1528, owner UAT 2026-12-30): everything the
 * earlier steps collected, grouped in sections, from the wizard's own state. A section with nothing to show
 * is left out (`null`), so the page never renders an empty box. Nothing here fetches or decides anything:
 * the compliance details are passed in by the caller, which read them through the existing service calls.
 */
import Synonyms from "../../synonyms";
import { COMPLETION_MODE_COPY } from "../../transfers/copy";
import type { CompletionMode } from "../../transfers/types";
import type { Metadata } from "../../components/single/Metadata";
import { PREVIEW_FILE_PATTERN } from "../../common/constants/fileFormats";
import { formatBytes } from "../../components/form/UploadPreview";
import type { AssetDetail } from "./AssetUpload";

export interface ReviewRow {
    label: string;
    value: string;
    /** Several values, one per line (names of linked assets, rules). */
    values?: string[];
    /** The value is still being read: a placeholder that keeps the row's place until it settles. */
    loading?: boolean;
}

/** The rules the compliance schema in force requires, read through the existing schema listing. */
export interface ReviewComplianceSchema {
    name: string;
    description?: string;
    rules: { name: string; ruleType: string; enforcement: string }[];
}

export interface ReviewInput {
    assetDetail: AssetDetail;
    metadata: Metadata;
    /** Whether uploads go through upload sessions on this deployment. */
    sessionsEnabled: boolean;
    completionMode: CompletionMode;
    /** The schema in force, when the caller could read it; otherwise only its name is shown. */
    schema?: ReviewComplianceSchema | null;
    /** The schema read is still running: its row is shown as loading so the block does not jump. */
    schemaLoading?: boolean;
}

export interface ReviewLinkRow {
    /** "Related", "Child" or "Parent". */
    type: string;
    assetName: string;
}

export interface ReviewModel {
    details: ReviewRow[];
    /** Null when no file or preview image was chosen. */
    files: {
        summary: string;
        rows: ReviewRow[];
        fileCount: number;
    } | null;
    /** Null when no metadata was entered. */
    metadata: ReviewRow[] | null;
    /** One row per linked asset (link type, then asset); null when no linked asset was chosen. */
    links: ReviewLinkRow[] | null;
}

const LINK_LABELS: Record<string, string> = {
    parents: "Parent",
    child: "Child",
    related: "Related",
};

export function metadataDisplayValue(value: unknown): string {
    return typeof value === "object" && value !== null && "metadataValue" in value
        ? String((value as { metadataValue: unknown }).metadataValue ?? "")
        : String(value);
}

function complianceRows(input: ReviewInput): ReviewRow[] {
    const { assetDetail, schema } = input;
    const chosen = assetDetail.complianceSchemaName;
    const inherited = assetDetail.databaseInfo?.complianceSchemaName;
    const name = chosen || inherited;
    const rows: ReviewRow[] = [];
    if (!name) {
        rows.push({
            label: "Compliance schema",
            value: `None (the ${Synonyms.database} has no schema bound)`,
        });
        return rows;
    }
    rows.push({
        label: "Compliance schema",
        value: chosen
            ? `${name} (chosen for this ${Synonyms.asset})`
            : `${name} (inherited from the ${Synonyms.database})`,
    });
    if (input.schemaLoading) {
        rows.push({ label: "Required by the schema", value: "Loading...", loading: true });
    } else if (schema && schema.name === name) {
        if (schema.description)
            rows.push({ label: "Schema description", value: schema.description });
        rows.push({
            label: "Required by the schema",
            value:
                schema.rules.length === 0
                    ? "No rules"
                    : `${schema.rules.length} ${schema.rules.length === 1 ? "rule" : "rules"}`,
            values: schema.rules.map((r) => `${r.name}: ${r.ruleType}, ${r.enforcement}`),
        });
    }
    const autoEval = assetDetail.databaseInfo?.complianceAutoEval;
    if (autoEval !== undefined && autoEval !== null) {
        rows.push({
            label: "Evaluated automatically",
            value: autoEval ? "Yes" : "No",
        });
    }
    return rows;
}

export function buildReviewModel(input: ReviewInput): ReviewModel {
    const { assetDetail, metadata } = input;

    const details: ReviewRow[] = [
        { label: `${Synonyms.Asset} Name`, value: assetDetail.assetName || "" },
        { label: Synonyms.Database, value: assetDetail.databaseId || "" },
        { label: "Description", value: assetDetail.description || "" },
        {
            label: "Is Distributable",
            value: assetDetail.isDistributable === false ? "No" : "Yes",
        },
    ];
    const tags = (assetDetail.frontendTags || []).map((t) => t?.label).filter(Boolean);
    if (tags.length > 0) details.push({ label: "Tags", value: tags.join(", ") });
    const info = assetDetail.databaseInfo;
    if (info?.bucketName) {
        details.push({
            label: "Storage location",
            value: `${info.bucketName}${
                info.baseAssetsPrefix ? `/${info.baseAssetsPrefix}` : ""
            }`.replace(/\/+$/, ""),
        });
    }
    if (assetDetail.restrictFileUploadsToExtensions) {
        details.push({
            label: "Allowed file extensions",
            value: assetDetail.restrictFileUploadsToExtensions,
        });
    }
    if (assetDetail.restrictMetadataOutsideSchemas) {
        details.push({
            label: "Metadata",
            value: "Only fields defined in a metadata schema are allowed",
        });
    }
    details.push(...complianceRows(input));

    const items = assetDetail.Asset || [];
    const preview = assetDetail.Preview || null;
    const totalBytes = items.reduce((n, item) => n + (item.total || 0), 0);
    let files: ReviewModel["files"] = null;
    if (items.length > 0 || preview) {
        const rows: ReviewRow[] = [];
        rows.push({
            label: "Files",
            value:
                items.length === 0
                    ? "None"
                    : `${items.length} ${items.length === 1 ? "file" : "files"}, ${formatBytes(
                          totalBytes
                      )}`,
        });
        rows.push({ label: "Target folder", value: `/ (the root of the new ${Synonyms.asset})` });
        const previewNamed = items.filter((i) => i.name.includes(PREVIEW_FILE_PATTERN)).length;
        if (previewNamed > 0) {
            rows.push({
                label: "Preview files by name",
                value: `${previewNamed} ${
                    previewNamed === 1 ? "file is" : "files are"
                } used as a preview`,
            });
        }
        if (preview) {
            rows.push({
                label: `Overall preview image`,
                value: `${preview.name} (${formatBytes(preview.size)})`,
            });
        }
        if (items.length > 0 || preview) {
            rows.push({
                label: "How files are added",
                value: input.sessionsEnabled
                    ? COMPLETION_MODE_COPY[input.completionMode].label.replace(" (recommended)", "")
                    : "Direct upload, each file on its own",
            });
        }
        files = {
            summary:
                items.length === 0
                    ? "Preview image only"
                    : `${items.length} ${items.length === 1 ? "file" : "files"}, ${formatBytes(
                          totalBytes
                      )}`,
            rows,
            fileCount: items.length,
        };
    }

    // A field with no value (an empty field the editor holds) is not part of the summary.
    const metadataRows = Object.keys(metadata || {})
        .map((key) => ({
            label: key,
            value: metadataDisplayValue(metadata[key as keyof Metadata]),
        }))
        .filter((row) => row.value.trim() !== "");

    const linkRows: ReviewLinkRow[] = [];
    const fe = assetDetail.assetLinksFe;
    if (fe) {
        for (const type of Object.keys(fe)) {
            const list = (fe as Record<string, any[] | undefined>)[type];
            if (!Array.isArray(list) || list.length === 0) continue;
            for (const a of list) {
                linkRows.push({
                    type: LINK_LABELS[type] || type,
                    assetName: String(a.assetName ?? a.assetId),
                });
            }
        }
    }

    return {
        details,
        files,
        metadata: metadataRows.length > 0 ? metadataRows : null,
        links: linkRows.length > 0 ? linkRows : null,
    };
}
