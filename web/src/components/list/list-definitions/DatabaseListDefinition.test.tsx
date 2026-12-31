/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The Databases list offers ten columns, several holding long single tokens (bucket names,
 * prefixes, extension lists). Unwrapped, the table was about 1,480 px wide at 1280 and 1440 px.
 * It wraps its cells and lets the long tokens break, and seven columns fit a 1280 px page beside the
 * navigation. Bucket Name and Asset Location (#3309: the registration's prefix and layout resolved for
 * the database, where a new asset is written) say where a database's files live, so they are shown;
 * Base Bucket Prefix and Bucket Layout (#1735: the layout of the database's bucket registration, as
 * the API answers it in `bucketLayout`) and the two upload restrictions start hidden, and the column
 * preferences show them.
 *
 * The Databases list carries the compliance page link beneath the database name, not in a column
 * of its own. The list already has many columns; a Compliance column (about 120 px) made it wider
 * than its container even at 1920 px. With the link under the name the list is no wider than
 * without compliance.
 */

import React from "react";
import { render, screen } from "@testing-library/react";
import createWrapper from "@cloudscape-design/components/test-utils/dom";
import { createDatabaseListDefinition } from "./DatabaseListDefinition";
import TableList from "../TableList";
import Synonyms from "../../../synonyms";

const nameCell = (definition: any, item: any) => {
    const column = definition.columnDefinitions.find((c: any) => c.id === "databaseId");
    const CellWrapper = column.CellWrapper;
    return render(<CellWrapper item={item}>{item.databaseId}</CellWrapper>);
};

const columnIds = (definition: any) => definition.columnDefinitions.map((c: any) => c.id);

describe("DatabaseListDefinition", () => {
    it("asks the table to wrap and shows the bucket's name and the asset location, the prefix, layout and upload restrictions hidden", () => {
        const definition: any = createDatabaseListDefinition();
        expect(definition.wrapLines).toBe(true);
        expect(definition.visibleColumns).toEqual([
            "databaseId",
            "description",
            "assetCount",
            "metadata",
            "restrictMetadataOutsideSchemas",
            "restrictFileUploadsToExtensions",
            "bucketName",
            "assetLocation",
            "baseAssetsPrefix",
            "bucketLayout",
        ]);
        expect(definition.hiddenColumns).toEqual([
            "restrictMetadataOutsideSchemas",
            "restrictFileUploadsToExtensions",
            "baseAssetsPrefix",
            "bucketLayout",
        ]);
        expect(
            definition.visibleColumns.filter((id: string) => !definition.hiddenColumns.includes(id))
        ).toEqual([
            "databaseId",
            "description",
            "assetCount",
            "metadata",
            "bucketName",
            "assetLocation",
        ]);
        const headers = Object.fromEntries(
            definition.columnDefinitions.map((c: any) => [c.id, c.header])
        );
        expect(headers.bucketName).toBe("Bucket Name");
        expect(headers.assetLocation).toBe(`${Synonyms.Asset} Location`);
        expect(headers.baseAssetsPrefix).toBe("Base Bucket Prefix");
        expect(headers.bucketLayout).toBe("Bucket Layout");
    });

    it.each(["{databaseId}/{assetId}", "{assetId}"])(
        "shows the layout %s as Bucket Management shows it",
        (layout) => {
            const definition: any = createDatabaseListDefinition();
            const Cell = definition.columnDefinitions.find(
                (c: any) => c.id === "bucketLayout"
            ).CellWrapper;
            render(<Cell item={{ bucketLayout: layout }}>{layout}</Cell>);
            const value = screen.getByTestId("bucket-path-value");
            expect(value).toHaveTextContent(layout);
            expect(value.className).toContain("font-mono");
        }
    );

    it("shows nothing for a database without a bucket layout", () => {
        const definition: any = createDatabaseListDefinition();
        const Cell = definition.columnDefinitions.find(
            (c: any) => c.id === "bucketLayout"
        ).CellWrapper;
        const { container } = render(<Cell item={{ bucketLayout: null }}>{null}</Cell>);
        expect(container).toBeEmptyDOMElement();
    });

    it.each([
        ["bucketName", "vams-dev-assetbucket-0123456789abcdef"],
        ["baseAssetsPrefix", "assets/a-very-long-prefix-without-spaces/"],
        ["restrictFileUploadsToExtensions", ".glb,.gltf,.obj,.fbx,.usdz"],
    ])("lets a long %s value break anywhere", (id, value) => {
        const definition: any = createDatabaseListDefinition();
        const column = definition.columnDefinitions.find((c: any) => c.id === id);
        const Cell = column.CellWrapper;
        render(<Cell item={{ [id]: value }}>{value}</Cell>);
        expect(screen.getByText(value)).toHaveStyle({ overflowWrap: "anywhere" });
    });
});

describe("the Databases list's Asset Location (#3309)", () => {
    const locationColumn = () =>
        (createDatabaseListDefinition() as any).columnDefinitions.find(
            (c: any) => c.id === "assetLocation"
        );
    const locationCell = (item: any) => {
        const Cell = locationColumn().CellWrapper;
        return render(<Cell item={item}>{""}</Cell>);
    };

    it.each([
        [
            {
                databaseId: "test",
                baseAssetsPrefix: "/aba",
                bucketLayout: "{databaseId}/{assetId}",
            },
            "aba/test/{assetId}/",
        ],
        [
            { databaseId: "test", baseAssetsPrefix: "/", bucketLayout: "{databaseId}/{assetId}" },
            "test/{assetId}/",
        ],
        [
            { databaseId: "test", baseAssetsPrefix: "cfg/", bucketLayout: "{assetId}" },
            "cfg/{assetId}/",
        ],
    ])("shows %j as %s, as Bucket Management shows a path", (item, shown) => {
        locationCell(item);
        const value = screen.getByTestId("bucket-path-value");
        expect(screen.getByTestId("bucket-path-spoken").textContent).toBe(shown);
        expect(value.className).toContain("font-mono");
        expect(locationColumn().value(item)).toBe(shown);
    });

    it.each([
        [{ databaseId: "test", bucketLayout: null, baseAssetsPrefix: null }],
        [{ databaseId: "test" }],
        [{ databaseId: "test", baseAssetsPrefix: "aba/", bucketLayout: "custom" }],
    ])(
        "shows nothing for %j (no bucket, no layout answered, or a layout it does not know)",
        (item) => {
            const { container } = locationCell(item);
            expect(container).toBeEmptyDOMElement();
            expect(locationColumn().value(item)).toBeNull();
        }
    );

    describe("in the table", () => {
        // Neither in the order of the resolved location nor in that of the ids or prefixes.
        const rows = [
            { databaseId: "nobucket", description: "no bucket" },
            {
                databaseId: "alpha",
                baseAssetsPrefix: "zzz/",
                bucketLayout: "{assetId}",
                bucketName: "b1",
            },
            {
                databaseId: "zeta",
                baseAssetsPrefix: "/aba",
                bucketLayout: "{databaseId}/{assetId}",
                bucketName: "b1",
            },
        ];
        const mountTable = () => {
            const definition = createDatabaseListDefinition({ showMetadata: false });
            const tableList = (allItems: any[]) => (
                <TableList
                    allItems={allItems}
                    loading={false}
                    listDefinition={definition}
                    setReload={jest.fn()}
                    editEnabled={false}
                />
            );
            // The cell renderer reads the filter input from the DOM, which exists after the first commit.
            const utils = render(tableList([]));
            utils.rerender(tableList(rows));
            return utils;
        };
        const table = () => createWrapper(document.body).findTable()!;
        const headers = () =>
            table()
                .findColumnHeaders()
                .map((h) => h.getElement().textContent?.trim())
                .filter(Boolean);
        const shownLocations = () =>
            table()
                .findRows()
                .map(
                    (row) =>
                        // PathValue shows the path in segments and says it once in a spoken copy.
                        row.getElement().querySelector("[data-testid='bucket-path-spoken']")
                            ?.textContent ?? ""
                );

        it("shows Bucket Name and Asset Location, not the prefix or the layout", () => {
            mountTable();
            expect(headers()).toEqual(
                expect.arrayContaining(["Bucket Name", `${Synonyms.Asset} Location`])
            );
            expect(headers()).not.toContain("Base Bucket Prefix");
            expect(headers()).not.toContain("Bucket Layout");
        });

        it("finds a row by its resolved location", () => {
            mountTable();
            createWrapper(document.body).findTextFilter()!.findInput().setInputValue("aba/zeta/");
            expect(shownLocations()).toEqual(["aba/zeta/{assetId}/"]);
        });

        it("sorts by the resolved location, a row without one last", () => {
            mountTable();
            expect(shownLocations()).toEqual(["", "zzz/{assetId}/", "aba/zeta/{assetId}/"]);
            // Column indexes count the selection column too, as the header cells do.
            const column =
                table()
                    .findColumnHeaders()
                    .findIndex((h) =>
                        h.getElement().textContent?.includes(`${Synonyms.Asset} Location`)
                    ) + 1;
            table().findColumnSortingArea(column)!.click();
            expect(shownLocations()).toEqual(["aba/zeta/{assetId}/", "zzz/{assetId}/", ""]);
        });

        it("lists Asset Location, Base Bucket Prefix and Bucket Layout in the preferences", () => {
            mountTable();
            const prefs = createWrapper(document.body).findCollectionPreferences()!;
            prefs.findTriggerButton().click();
            const modal = createWrapper(document.body).findCollectionPreferences()!.findModal()!;
            const labels = modal
                .findVisibleContentPreference()!
                .findOptions()
                .map((option) => option.getElement().textContent);
            expect(labels).toEqual(
                expect.arrayContaining([
                    "Bucket Name",
                    `${Synonyms.Asset} Location`,
                    "Base Bucket Prefix",
                    "Bucket Layout",
                ])
            );
        });
    });
});

describe("a database whose bucket registration is disconnected (#1769)", () => {
    const bucketCell = (item: any) => {
        const definition: any = createDatabaseListDefinition();
        const Cell = definition.columnDefinitions.find(
            (c: any) => c.id === "bucketName"
        ).CellWrapper;
        return render(<Cell item={item}>{item.bucketName}</Cell>);
    };

    it("marks the bucket name from the API's bucketStatus", () => {
        bucketCell({ bucketName: "gone-bucket", bucketStatus: "disconnected" });
        expect(screen.getByText("gone-bucket")).toBeTruthy();
        expect(screen.getByText("Disconnected")).toBeTruthy();
    });

    it.each([[{ bucketStatus: "active" }], [{}]])("shows no mark for %j", (extra) => {
        bucketCell({ bucketName: "live-bucket", ...extra });
        expect(screen.queryByText("Disconnected")).toBeNull();
    });
});

describe("the Databases list's compliance link", () => {
    it("is beneath the database name, with no Compliance column", () => {
        const definition: any = createDatabaseListDefinition({ showCompliance: true });
        expect(columnIds(definition)).not.toContain("compliance");
        expect(definition.visibleColumns).not.toContain("compliance");
        nameCell(definition, { databaseId: "db1" });
        expect(screen.getByRole("link", { name: "db1" })).toHaveAttribute(
            "href",
            "#/databases/db1/assets/"
        );
        expect(screen.getByRole("link", { name: "Compliance" })).toHaveAttribute(
            "href",
            "#/databases/db1/compliance"
        );
    });

    it("is not shown to a caller who may not open the compliance page", () => {
        const definition: any = createDatabaseListDefinition({ showCompliance: false });
        expect(columnIds(definition)).not.toContain("compliance");
        nameCell(definition, { databaseId: "db1" });
        expect(screen.getByRole("link", { name: "db1" })).toBeInTheDocument();
        expect(screen.queryByRole("link", { name: "Compliance" })).toBeNull();
    });

    it("the columns are those of a list without compliance", () => {
        const withCompliance: any = createDatabaseListDefinition({ showCompliance: true });
        const without: any = createDatabaseListDefinition({ showCompliance: false });
        expect(columnIds(withCompliance)).toEqual(columnIds(without));
        expect(withCompliance.visibleColumns).toEqual(without.visibleColumns);
        expect(withCompliance.hiddenColumns).toEqual(without.hiddenColumns);
        expect(withCompliance.wrapLines).toBe(true);
    });
});

describe("DatabaseListDefinition allowed capabilities column", () => {
    const registry = [
        { id: "probeA", label: "Label probeA" },
        { id: "probeB", label: "Label probeB" },
    ];
    const cell = (definition: any, item: any) => {
        const column = definition.columnDefinitions.find(
            (c: any) => c.id === "allowedAssetCapabilities"
        );
        const Cell = column.CellWrapper;
        return render(<Cell item={item} />);
    };

    it("is offered with a registry but starts hidden, so the default columns still fit", () => {
        const restrictions = [
            "restrictMetadataOutsideSchemas",
            "restrictFileUploadsToExtensions",
            "baseAssetsPrefix",
            "bucketLayout",
        ];
        const definition: any = createDatabaseListDefinition({ capabilityRegistry: registry });
        expect(definition.hiddenColumns).toEqual([...restrictions, "allowedAssetCapabilities"]);
        expect(createDatabaseListDefinition().hiddenColumns).toEqual(restrictions);
    });

    it("is shown only when the registry holds an entry", () => {
        expect(createDatabaseListDefinition().visibleColumns).not.toContain(
            "allowedAssetCapabilities"
        );
        expect(
            createDatabaseListDefinition({ capabilityRegistry: registry }).visibleColumns
        ).toContain("allowedAssetCapabilities");
    });

    it("shows labels, marks defaults, and declares no sortingField", () => {
        const definition: any = createDatabaseListDefinition({ capabilityRegistry: registry });
        const column = definition.columnDefinitions.find(
            (c: any) => c.id === "allowedAssetCapabilities"
        );
        expect(column.sortingField).toBeUndefined();
        cell(definition, {
            allowedAssetCapabilities: ["probeA", "probeB", "unlisted"],
            defaultAssetCapabilities: ["probeA"],
        });
        expect(
            screen.getByText("Label probeA (default), Label probeB, unlisted")
        ).toBeInTheDocument();
    });

    it("reads a record with no lists as None", () => {
        cell(createDatabaseListDefinition({ capabilityRegistry: registry }), {});
        expect(screen.getByText("None")).toBeInTheDocument();
    });
});
