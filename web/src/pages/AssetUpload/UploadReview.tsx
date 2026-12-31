/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import UploadSection from "../../features/transfers/components/UploadSection";
import { UPLOAD_FORM_COPY } from "../../transfers/copy";
import Synonyms from "../../synonyms";
import ReviewTable from "./ReviewTable";
import type { ReviewLinkRow, ReviewModel, ReviewRow } from "./reviewModel";

/** The rows of one review section: label above value on a narrow screen, side by side on a wide one. */
const Rows: React.FC<{ rows: ReviewRow[]; testId: string }> = ({ rows, testId }) => (
    <dl className="m-0 grid grid-cols-1 gap-x-6 gap-y-3 md:grid-cols-2" data-testid={testId}>
        {rows.map((row) => (
            <div key={row.label} className="min-w-0" aria-busy={row.loading || undefined}>
                <dt className="text-xs font-semibold uppercase text-text-secondary">{row.label}</dt>
                <dd
                    className={`m-0 break-words text-sm ${
                        row.loading ? "text-text-secondary" : "text-text-primary"
                    }`}
                    data-loading={row.loading || undefined}
                >
                    {row.values && row.values.length > 1 ? (
                        <ul className="m-0 list-none p-0">
                            {row.values.map((value) => (
                                <li key={value}>{value}</li>
                            ))}
                        </ul>
                    ) : (
                        row.value || "-"
                    )}
                </dd>
            </div>
        ))}
    </dl>
);

/**
 * The Review and Upload step body (#1528, owner UAT 2026-12-30): one collapsible section per kind of
 * information the wizard collected, each with an Edit action that goes to the step that holds it. A section
 * with nothing in it is not rendered. `fileList` is the table of every file, shown inside Files.
 */
const UploadReview: React.FC<{
    model: ReviewModel;
    fileList: React.ReactNode;
    onEdit: (step: "details" | "metadata" | "links" | "files") => void;
    /** The step's action row, above the sections. */
    actionBar?: React.ReactNode;
}> = ({ model, fileList, onEdit, actionBar }) => (
    <div className="orchestration-root" data-testid="upload-review">
        {actionBar}
        <div className="flex flex-col gap-3">
            <p className="m-0 text-sm text-text-secondary">{UPLOAD_FORM_COPY.reviewHelp}</p>
            <UploadSection
                title={`${Synonyms.Asset} details`}
                testId="review-details"
                onEdit={() => onEdit("details")}
                editLabel={UPLOAD_FORM_COPY.edit}
            >
                <Rows rows={model.details} testId="review-details-rows" />
            </UploadSection>
            <UploadSection
                title="Files"
                testId="review-files"
                summary={model.files?.summary}
                hidden={!model.files}
                defaultOpen={(model.files?.fileCount ?? 0) <= UPLOAD_FORM_COPY.listCollapsedAbove}
                onEdit={() => onEdit("files")}
                editLabel={UPLOAD_FORM_COPY.edit}
            >
                {model.files && (
                    <div className="flex flex-col gap-4">
                        <Rows rows={model.files.rows} testId="review-files-rows" />
                        {model.files.fileCount > 0 && fileList}
                    </div>
                )}
            </UploadSection>
            <UploadSection
                title="Metadata"
                testId="review-metadata"
                summary={
                    model.metadata
                        ? `${model.metadata.length} ${
                              model.metadata.length === 1 ? "field" : "fields"
                          }`
                        : undefined
                }
                hidden={!model.metadata}
                onEdit={() => onEdit("metadata")}
                editLabel={UPLOAD_FORM_COPY.edit}
            >
                {model.metadata && (
                    <ReviewTable<ReviewRow>
                        rows={model.metadata}
                        testId="review-metadata-rows"
                        ariaLabel="Metadata"
                        columns={[
                            { id: "field", header: "Field", cell: (r) => r.label },
                            { id: "value", header: "Value", cell: (r) => r.value || "-" },
                        ]}
                    />
                )}
            </UploadSection>
            <UploadSection
                title={`Linked ${Synonyms.Assets}`}
                testId="review-links"
                summary={
                    model.links
                        ? `${model.links.length} ${model.links.length === 1 ? "link" : "links"}`
                        : undefined
                }
                hidden={!model.links}
                onEdit={() => onEdit("links")}
                editLabel={UPLOAD_FORM_COPY.edit}
            >
                {model.links && (
                    <ReviewTable<ReviewLinkRow>
                        rows={model.links}
                        testId="review-links-rows"
                        ariaLabel={`Linked ${Synonyms.Assets}`}
                        columns={[
                            { id: "type", header: "Link type", cell: (r) => r.type },
                            { id: "asset", header: Synonyms.Asset, cell: (r) => r.assetName },
                        ]}
                    />
                )}
            </UploadSection>
        </div>
    </div>
);

export default UploadReview;
