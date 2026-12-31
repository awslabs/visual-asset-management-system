/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The Review and Upload step of Create Asset (#1528, owner UAT 2026-12-30): every field the earlier steps
 * collected is shown, the options picked are shown, and a section with nothing in it is not rendered.
 */
import React from "react";
import { fireEvent, render, screen, within } from "@testing-library/react";
import { buildReviewModel, ReviewInput } from "./reviewModel";
import UploadReview from "./UploadReview";

jest.mock("../../services/APIService", () => ({}));
jest.mock("../../services/ComplianceService", () => ({}));
jest.mock("./onSubmit", () => ({ __esModule: true, default: () => () => undefined }));
jest.mock("localforage", () => ({ setItem: jest.fn(), getItem: jest.fn() }));

const file = (name: string, total: number): any => ({
    name,
    total,
    size: total,
    relativePath: `/${name}`,
    index: 0,
});

function input(over: Partial<ReviewInput["assetDetail"]> = {}, rest: Partial<ReviewInput> = {}) {
    return {
        assetDetail: {
            isMultiFile: false,
            assetName: "Survey scan",
            databaseId: "db-1",
            description: "A survey",
            isDistributable: true,
            ...over,
        },
        metadata: {},
        sessionsEnabled: true,
        completionMode: "holdUntilComplete",
        ...rest,
    } as ReviewInput;
}

const row = (rows: { label: string; value: string }[] | null | undefined, label: string) =>
    rows?.find((r) => r.label === label)?.value;

describe("buildReviewModel", () => {
    it("shows the details the first step collected", () => {
        const model = buildReviewModel(
            input({
                isDistributable: false,
                frontendTags: [
                    { label: "Raw", value: "raw" },
                    { label: "Site", value: "site" },
                ],
                restrictFileUploadsToExtensions: ".usda,.png",
                restrictMetadataOutsideSchemas: true,
                databaseInfo: { bucketName: "bkt", baseAssetsPrefix: "assets/" },
            })
        );
        expect(row(model.details, "Asset Name")).toBe("Survey scan");
        expect(row(model.details, "Database")).toBe("db-1");
        expect(row(model.details, "Description")).toBe("A survey");
        expect(row(model.details, "Is Distributable")).toBe("No");
        expect(row(model.details, "Tags")).toBe("Raw, Site");
        expect(row(model.details, "Storage location")).toBe("bkt/assets");
        expect(row(model.details, "Allowed file extensions")).toBe(".usda,.png");
        expect(row(model.details, "Metadata")).toMatch(/Only fields defined/);
    });

    it("leaves out tags and storage when there are none", () => {
        const model = buildReviewModel(input());
        expect(row(model.details, "Tags")).toBeUndefined();
        expect(row(model.details, "Storage location")).toBeUndefined();
    });

    it("names the compliance schema the asset chose, or the one it inherits, and what it requires", () => {
        const inherited = buildReviewModel(
            input(
                { databaseInfo: { complianceSchemaName: "Studio", complianceAutoEval: true } },
                {
                    schema: {
                        name: "Studio",
                        description: "Studio rules",
                        rules: [
                            { name: "has-preview", ruleType: "fileStructure", enforcement: "warn" },
                        ],
                    },
                }
            )
        );
        expect(row(inherited.details, "Compliance schema")).toBe(
            "Studio (inherited from the database)"
        );
        expect(row(inherited.details, "Schema description")).toBe("Studio rules");
        expect(inherited.details.find((r) => r.label === "Required by the schema")?.values).toEqual(
            ["has-preview: fileStructure, warn"]
        );
        expect(row(inherited.details, "Evaluated automatically")).toBe("Yes");

        const chosen = buildReviewModel(
            input({
                complianceSchemaName: "Strict",
                databaseInfo: { complianceSchemaName: "Studio" },
            })
        );
        expect(row(chosen.details, "Compliance schema")).toBe("Strict (chosen for this asset)");
        // The rules are shown only for the schema in force.
        expect(row(chosen.details, "Required by the schema")).toBeUndefined();

        expect(row(buildReviewModel(input()).details, "Compliance schema")).toMatch(/^None/);
    });

    it("says '1 rule' for one rule and 'N rules' otherwise", () => {
        const one = buildReviewModel(
            input(
                { databaseInfo: { complianceSchemaName: "Studio" } },
                {
                    schema: {
                        name: "Studio",
                        rules: [{ name: "a", ruleType: "metadata", enforcement: "warn" }],
                    },
                }
            )
        );
        expect(row(one.details, "Required by the schema")).toBe("1 rule");
        const two = buildReviewModel(
            input(
                { databaseInfo: { complianceSchemaName: "Studio" } },
                {
                    schema: {
                        name: "Studio",
                        rules: [
                            { name: "a", ruleType: "metadata", enforcement: "warn" },
                            { name: "b", ruleType: "metadata", enforcement: "warn" },
                        ],
                    },
                }
            )
        );
        expect(row(two.details, "Required by the schema")).toBe("2 rules");
    });

    it("keeps a placeholder row for the schema rules while they are read", () => {
        const loading = buildReviewModel(
            input({ databaseInfo: { complianceSchemaName: "Studio" } }, { schemaLoading: true })
        );
        const placeholder = loading.details.find((r) => r.label === "Required by the schema");
        expect(placeholder).toMatchObject({ value: "Loading...", loading: true });
        // No schema in force: nothing to wait for, so no placeholder.
        const none = buildReviewModel(input({}, { schemaLoading: true }));
        expect(none.details.find((r) => r.label === "Required by the schema")).toBeUndefined();
    });

    it("omits metadata fields with no value from the summary", () => {
        const model = buildReviewModel(
            input(
                {},
                {
                    metadata: {
                        owner: { metadataValue: "Ana", metadataValueType: "string" },
                        Location: { metadataValue: "", metadataValueType: "string" },
                        blank: { metadataValue: "   ", metadataValueType: "string" },
                    } as any,
                }
            )
        );
        expect(model.metadata?.map((r) => r.label)).toEqual(["owner"]);
        const onlyEmpty = buildReviewModel(
            input(
                {},
                {
                    metadata: {
                        Location: { metadataValue: "", metadataValueType: "string" },
                    } as any,
                }
            )
        );
        expect(onlyEmpty.metadata).toBeNull();
    });

    it("has no files section when nothing was chosen", () => {
        expect(buildReviewModel(input()).files).toBeNull();
    });

    it("shows the file count, size, target, preview image and how files are added", () => {
        const preview = new File(["x"], "cover.png");
        const model = buildReviewModel(
            input({
                Asset: [file("a.bin", 2048), file("model.gltf.previewFile.png", 1024)],
                Preview: preview,
            })
        );
        expect(model.files?.fileCount).toBe(2);
        expect(row(model.files?.rows, "Files")).toBe("2 files, 3.0 KB");
        expect(row(model.files?.rows, "Target folder")).toBe("/ (the root of the new asset)");
        expect(row(model.files?.rows, "Preview files by name")).toMatch(/^1 file is/);
        expect(row(model.files?.rows, "Overall preview image")).toMatch(/^cover\.png/);
        expect(row(model.files?.rows, "How files are added")).toBe("Use an upload session");
    });

    it("says which way files are added", () => {
        const files = { Asset: [file("a.bin", 1)] };
        expect(
            row(
                buildReviewModel(input(files, { completionMode: "autoMove" })).files?.rows,
                "How files are added"
            )
        ).toBe("Add each file to the asset as it finishes");
        expect(
            row(
                buildReviewModel(input(files, { sessionsEnabled: false })).files?.rows,
                "How files are added"
            )
        ).toMatch(/^Direct upload/);
    });

    it("shows a preview image on its own", () => {
        const model = buildReviewModel(input({ Preview: new File(["x"], "cover.png") }));
        expect(model.files?.summary).toBe("Preview image only");
        expect(row(model.files?.rows, "Files")).toBe("None");
    });

    it("has no metadata section without metadata, and shows each field when there is some", () => {
        expect(buildReviewModel(input()).metadata).toBeNull();
        const model = buildReviewModel(
            input(
                {},
                {
                    metadata: {
                        owner: { metadataValue: "Ana", metadataValueType: "string" },
                        plain: "text",
                    } as any,
                }
            )
        );
        expect(row(model.metadata, "owner")).toBe("Ana");
        expect(row(model.metadata, "plain")).toBe("text");
    });

    it("has no linked section without links, and names each linked asset", () => {
        expect(buildReviewModel(input()).links).toBeNull();
        expect(
            buildReviewModel(input({ assetLinksFe: { parents: [], child: [], related: [] } })).links
        ).toBeNull();
        const model = buildReviewModel(
            input({
                assetLinksFe: {
                    parents: [{ assetId: "p1", assetName: "Parent one" }],
                    child: [],
                    related: [
                        { assetId: "r1", assetName: "Rel one" },
                        { assetId: "r2", assetName: "Rel two" },
                    ],
                },
            })
        );
        expect(model.links).toEqual([
            { type: "Parent", assetName: "Parent one" },
            { type: "Related", assetName: "Rel one" },
            { type: "Related", assetName: "Rel two" },
        ]);
    });
});

describe("UploadReview", () => {
    const mount = (over: Partial<ReviewInput["assetDetail"]>, rest: Partial<ReviewInput> = {}) => {
        const onEdit = jest.fn();
        render(
            <UploadReview
                model={buildReviewModel(input(over, rest))}
                fileList={<div data-testid="file-list">list</div>}
                onEdit={onEdit}
            />
        );
        return onEdit;
    };

    it("renders only the sections that have content", () => {
        mount({});
        expect(screen.getByTestId("review-details")).toBeInTheDocument();
        expect(screen.queryByTestId("review-files")).toBeNull();
        expect(screen.queryByTestId("review-metadata")).toBeNull();
        expect(screen.queryByTestId("review-links")).toBeNull();
    });

    it("renders every section when all have content, and Edit goes to the step that holds it", () => {
        const onEdit = mount(
            {
                Asset: [file("a.bin", 5)],
                assetLinksFe: { related: [{ assetId: "r1", assetName: "Rel" }] },
            },
            { metadata: { owner: { metadataValue: "Ana", metadataValueType: "string" } } as any }
        );
        for (const id of ["review-details", "review-files", "review-metadata", "review-links"]) {
            expect(screen.getByTestId(id)).toBeInTheDocument();
        }
        expect(screen.getByTestId("file-list")).toBeInTheDocument();
        fireEvent.click(within(screen.getByTestId("review-metadata")).getByText("Edit"));
        expect(onEdit).toHaveBeenLastCalledWith("metadata");
        fireEvent.click(within(screen.getByTestId("review-links")).getByText("Edit"));
        expect(onEdit).toHaveBeenLastCalledWith("links");
        fireEvent.click(within(screen.getByTestId("review-files")).getByText("Edit"));
        expect(onEdit).toHaveBeenLastCalledWith("files");
        fireEvent.click(within(screen.getByTestId("review-details")).getByText("Edit"));
        expect(onEdit).toHaveBeenLastCalledWith("details");
    });

    it("pages a long metadata list and a long linked-assets list, with the count", () => {
        const metadata: Record<string, unknown> = {};
        for (let i = 0; i < 250; i++) {
            metadata[`field${i}`] = { metadataValue: `v${i}`, metadataValueType: "string" };
        }
        mount(
            {
                assetLinksFe: {
                    related: Array.from({ length: 25 }, (_, i) => ({
                        assetId: `r${i}`,
                        assetName: `Rel ${i}`,
                    })),
                    child: [{ assetId: "c1", assetName: "Child one" }],
                },
            },
            { metadata: metadata as any }
        );
        expect(screen.getByTestId("review-metadata-rows-count")).toHaveTextContent("250 items");
        const metaTable = within(screen.getByTestId("review-metadata-rows"));
        expect(metaTable.getAllByRole("row")).toHaveLength(11); // header + one page of 10
        expect(metaTable.getByText("field0")).toBeInTheDocument();
        expect(metaTable.queryByText("field10")).toBeNull();
        const links = within(screen.getByTestId("review-links-rows"));
        expect(screen.getByTestId("review-links-rows-count")).toHaveTextContent("26 items");
        expect(links.getAllByRole("columnheader").map((h) => h.textContent)).toEqual([
            "Link type",
            "Asset",
        ]);
        expect(links.getAllByRole("row")).toHaveLength(11);
    });

    it("marks a row that is still being read as busy", () => {
        mount({ databaseInfo: { complianceSchemaName: "Studio" } }, { schemaLoading: true });
        const rows = screen.getByTestId("review-details-rows");
        const busy = rows.querySelector("[aria-busy=true]");
        expect(busy).toHaveTextContent("Required by the schema");
        expect(busy).toHaveTextContent("Loading...");
    });

    it("opens the details and collapses a long file list by default, and a section toggles", () => {
        mount({ Asset: Array.from({ length: 30 }, (_, i) => file(`f${i}.bin`, 1)) });
        const files = screen.getByTestId("review-files-toggle");
        expect(files).toHaveAttribute("aria-expanded", "false");
        expect(screen.getByTestId("review-details-toggle")).toHaveAttribute(
            "aria-expanded",
            "true"
        );
        fireEvent.click(files);
        expect(files).toHaveAttribute("aria-expanded", "true");
    });
});
