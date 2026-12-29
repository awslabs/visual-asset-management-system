/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The Databases list offers nine columns, several holding long single tokens (bucket names,
 * prefixes, extension lists). Unwrapped, the table was about 1,480 px wide at 1280 and 1440 px.
 * It wraps its cells and lets the long tokens break, and seven columns fit a 1280 px page beside the
 * navigation. Bucket Name, Base Bucket Prefix and Bucket Layout (#1735: the layout of the database's
 * bucket registration, as the API answers it in `bucketLayout`) say where a database's files live, so
 * they are shown; the two upload restrictions start hidden, and the column preferences show them.
 *
 * The Databases list carries the compliance page link beneath the database name, not in a column
 * of its own. The list already has many columns; a Compliance column (about 120 px) made it wider
 * than its container even at 1920 px. With the link under the name the list is no wider than
 * without compliance.
 */

import React from "react";
import { render, screen } from "@testing-library/react";
import { createDatabaseListDefinition } from "./DatabaseListDefinition";

const nameCell = (definition: any, item: any) => {
    const column = definition.columnDefinitions.find((c: any) => c.id === "databaseId");
    const CellWrapper = column.CellWrapper;
    return render(<CellWrapper item={item}>{item.databaseId}</CellWrapper>);
};

const columnIds = (definition: any) => definition.columnDefinitions.map((c: any) => c.id);

describe("DatabaseListDefinition", () => {
    it("asks the table to wrap and shows the bucket's name, prefix and layout, the upload restrictions hidden", () => {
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
            "baseAssetsPrefix",
            "bucketLayout",
        ]);
        expect(definition.hiddenColumns).toEqual([
            "restrictMetadataOutsideSchemas",
            "restrictFileUploadsToExtensions",
        ]);
        expect(
            definition.visibleColumns.filter((id: string) => !definition.hiddenColumns.includes(id))
        ).toHaveLength(7);
        const headers = Object.fromEntries(
            definition.columnDefinitions.map((c: any) => [c.id, c.header])
        );
        expect(headers.bucketName).toBe("Bucket Name");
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

/*
 * A bucket name broken at any character gave the column a one-character narrowest width, so the
 * table squeezed it and a 60-character name stacked in eight-character lines at 1280 px (#3103).
 * It now breaks after its separators, and only a segment longer than 16 characters may break
 * anywhere, so the column is never narrower than the name's longest short segment.
 */
describe("the Bucket Name cell breaks at the name's separators (#3103)", () => {
    const render_ = (value: any) => {
        const definition: any = createDatabaseListDefinition();
        const Cell = definition.columnDefinitions.find(
            (c: any) => c.id === "bucketName"
        ).CellWrapper;
        return render(<Cell item={{ bucketName: value }}>{value}</Cell>);
    };

    it("offers a break after each separator and keeps short segments whole", () => {
        const name = "vams-core-sandbox-us-east-1-sto-assetbucket1d025086-ppdvbqbcfkqh";
        const { container } = render_(name);
        const wrapper = screen.getByTestId("break-at-separators");
        expect(wrapper).toHaveStyle({ overflowWrap: "break-word" });
        expect(wrapper.textContent).toBe(name);
        expect(container.querySelectorAll("wbr")).toHaveLength(name.split("-").length - 1);
        // Only the 20-character segment may break anywhere.
        const anywhere = Array.from(wrapper.querySelectorAll("span"));
        expect(anywhere.map((s) => s.textContent)).toEqual(["assetbucket1d025086-"]);
        expect(anywhere[0]).toHaveStyle({ overflowWrap: "anywhere" });
    });

    it("lets a segment longer than 16 characters break anywhere", () => {
        const long = "a".repeat(20);
        render_(`bucket.${long}`);
        expect(screen.getByText(long)).toHaveStyle({ overflowWrap: "anywhere" });
    });

    it("breaks a description at spaces and separators, never inside a file name", () => {
        const definition: any = createDatabaseListDefinition();
        const Cell = definition.columnDefinitions.find(
            (c: any) => c.id === "description"
        ).CellWrapper;
        const text = "Compare-mode e2e smoke fixtures (seed_compare_smoke.py)";
        const { container } = render(<Cell item={{ description: text }}>{text}</Cell>);
        const wrapper = screen.getByTestId("break-at-separators");
        expect(wrapper.textContent).toBe(text);
        expect(wrapper).toHaveStyle({ overflowWrap: "break-word" });
        // A break is offered after "seed_" and "compare_", so the file name never splits mid-word.
        expect(container.innerHTML).toContain("(seed_<wbr>compare_<wbr>smoke.<wbr>py)");
        expect(wrapper.querySelectorAll("span")).toHaveLength(0);
    });

    it("keeps a short database name on one line and breaks a long one at its separators", () => {
        const definition: any = createDatabaseListDefinition();
        const Cell = definition.columnDefinitions.find(
            (c: any) => c.id === "databaseId"
        ).CellWrapper;
        const short = render(<Cell item={{ databaseId: "demo-training" }}>demo-training</Cell>);
        expect(screen.getByTestId("kept-whole")).toHaveStyle({ whiteSpace: "nowrap" });
        expect(screen.getByTestId("kept-whole")).toHaveTextContent("demo-training");
        short.unmount();
        const long = "plant-north-maintenance-archive-2026";
        const { container } = render(<Cell item={{ databaseId: long }}>{long}</Cell>);
        expect(screen.queryByTestId("kept-whole")).toBeNull();
        expect(screen.getByTestId("break-at-separators").textContent).toBe(long);
        expect(container.querySelectorAll("wbr")).toHaveLength(4);
    });

    it("keeps break-anywhere for a highlighted (non-text) value", () => {
        const { container } = render_(<strong>vams-bucket</strong>);
        expect(screen.queryByTestId("break-at-separators")).toBeNull();
        expect(container.querySelector("span")).toHaveStyle({ overflowWrap: "anywhere" });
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
