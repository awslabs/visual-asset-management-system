/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The file versions table's Actions column fits a laptop width. At about 1280 px the column was about
 * 96 px wide and Download, View and Revert To wrapped one letter per line (#2322). The three text
 * buttons need 320 px side by side, and a minimum column width that wide makes the table wider than
 * its area (both measured in a browser; see the pull request), which the frontend rules also forbid.
 * So the row's actions are icon buttons, the way the rules put several row actions
 * (WEB_FRONTEND.md, "Table width"; components/zipDownloads/ZipDownloadsTable.tsx).
 *
 * jsdom does no layout, so what makes the column fit is pinned as the props the table gives its
 * buttons (the icon variant, an icon, no text): a text button with no label passes every other test
 * here and still wraps in a browser. The 1280 / 1440 / 1920 px widths were measured in a browser and
 * are recorded in the pull request.
 *
 * The icon buttons keep what the text buttons promised: each action is disabled for the same reasons,
 * and a disabled action still announces its reason.
 *
 * Button stands in for Cloudscape's here, as a plain button that carries the props it is given, so
 * the props can be read. What Cloudscape renders from them (a button's name, and the reason a disabled
 * one announces) is pinned against the real Button by the gates, archived and viewLink suites.
 */

import React from "react";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { FileVersionsTable } from "./FileVersionsTable";

// The props each row's buttons are given. The table imports Button from the package's barrel, so that
// is the module to mock; every other export is the real component.
const mockButtonProps: any[] = [];
// The row that holds a row's buttons: its size is the gap between them.
const mockRowProps: any[] = [];
// The props the table itself is given, to read whether its cells may wrap.
const mockTableProps: any[] = [];
jest.mock("@cloudscape-design/components", () => ({
    ...jest.requireActual("@cloudscape-design/components"),
    Button: (props: any) => {
        mockButtonProps.push(props);
        // A plain button, so a name, a disabled state and a click are read as they are in a browser.
        const { variant, iconName, ariaLabel, disabled, disabledReason, onClick } = props;
        return (
            <button
                aria-label={ariaLabel}
                disabled={disabled}
                data-variant={variant}
                data-icon={iconName}
                data-reason={disabledReason}
                onClick={onClick}
            />
        );
    },
    SpaceBetween: (props: any) => {
        const { direction, size, children } = props;
        if (direction === "horizontal") {
            mockRowProps.push({ size, children });
        }
        return <div>{children}</div>;
    },
    // A plain table, so what a cell is given can be read. The columns are called for each item.
    Table: (props: any) => {
        mockTableProps.push(props);
        return (
            <table>
                <tbody>
                    {props.items.map((item: unknown, index: number) => (
                        <tr key={index}>
                            {props.columnDefinitions.map((column: any) => (
                                <td key={column.id}>{column.cell(item)}</td>
                            ))}
                        </tr>
                    ))}
                </tbody>
            </table>
        );
    },
}));

jest.mock("../../../services/APIService", () => ({
    downloadAsset: jest.fn(),
    revertFileVersion: jest.fn(),
}));
jest.mock("../../../services/AssetVersionService", () => ({
    fetchFileVersions: jest.fn(),
}));

jest.mock("../../../features/orchestration/permissions/useAllowedRoutes", () => ({
    useAllowedRoutes: () => ({ loading: false, failed: false, can: () => true }),
}));

// eslint-disable-next-line @typescript-eslint/no-var-requires
const { fetchFileVersions } = require("../../../services/AssetVersionService");

const versions = [
    {
        versionId: "v2",
        lastModified: "2026-09-12T15:30:18+00:00",
        size: 10,
        isLatest: true,
        storageClass: "STANDARD",
        isArchived: false,
    },
    {
        versionId: "v1",
        lastModified: "2026-09-11T15:30:18+00:00",
        size: 10,
        isLatest: false,
        storageClass: "STANDARD",
        isArchived: false,
    },
];

async function renderTable() {
    (fetchFileVersions as jest.Mock).mockResolvedValue([true, { versions }]);
    render(
        <MemoryRouter>
            <FileVersionsTable
                databaseId="db1"
                assetId="a1"
                filePath="/model.glb"
                fileName="model.glb"
                currentVersionId="v2"
                displayMode="modal"
                visible
            />
        </MemoryRouter>
    );
    // The table is up once a row's Download button is in the document.
    await screen.findAllByRole("button", { name: /^Download version / });
}

const action = (name: string) => screen.getByRole("button", { name });

// The props of the button with this name. A cell renders more than once, so the first is read.
const buttonProps = (ariaLabel: string) =>
    mockButtonProps.find((props) => props.ariaLabel === ariaLabel);

beforeEach(() => {
    jest.clearAllMocks();
    mockButtonProps.length = 0;
    mockRowProps.length = 0;
    mockTableProps.length = 0;
});

describe("the file versions table's Actions column fits a laptop width", () => {
    it("gives each row one icon button per action, with no text button and no menu", async () => {
        await renderTable();

        // Each row's actions are buttons on the page, not items behind a menu.
        expect(screen.getAllByRole("button", { name: /^Download version / })).toHaveLength(
            versions.length
        );
        expect(screen.getAllByRole("button", { name: /^View version / })).toHaveLength(1);
        expect(screen.getAllByRole("button", { name: /^Revert to version / })).toHaveLength(1);
        expect(screen.queryByRole("button", { name: /^Actions/ })).not.toBeInTheDocument();
        expect(screen.queryByRole("menuitem")).not.toBeInTheDocument();
    });

    it("makes every action the icon variant with an icon and no text", async () => {
        await renderTable();

        // Every button of the table: v2 has Download; v1, which is neither latest nor current, has
        // all three.
        for (const name of [
            "Download version v2",
            "Download version v1",
            "View version v1",
            "Revert to version v1",
        ]) {
            const props = buttonProps(name);
            expect(props.variant).toBe("icon");
            expect(props.iconName).toBeTruthy();
            expect(props.children).toBeUndefined();
        }
    });

    it("puts a row's buttons in one tight row, as the zip downloads table does", async () => {
        await renderTable();

        // The row whose children are action buttons. The asset versions column also uses a horizontal
        // SpaceBetween, for its tags, so the row is found by holding a Revert To button. A button the
        // row leaves out is `false`, not an element.
        const buttonsOf = (children: any) =>
            [children].flat(Infinity).filter((child) => child !== false);
        const row = mockRowProps.find(({ children }) =>
            buttonsOf(children).some(
                (child: any) => child?.props?.ariaLabel === "Revert to version v1"
            )
        );
        expect(row.size).toBe("xxs");
        expect(buttonsOf(row.children)).toHaveLength(3);
    });

    it("gives the three actions three different icons", async () => {
        await renderTable();

        // The icons follow the file details panel's View File button and the asset versions table's
        // Revert button, so the same action looks the same across the app.
        expect(buttonProps("Download version v1").iconName).toBe("download");
        expect(buttonProps("View version v1").iconName).toBe("external");
        expect(buttonProps("Revert to version v1").iconName).toBe("undo");
    });

    // A version id is 32 characters with no spaces. Kept on one line, with its badges, a row's Version
    // cell is wider than a 1280 px table's area with the navigation open, which pushes the Actions
    // column to its narrowest width and stacks the icons. So the id and its badges may break between
    // any two characters, and the table lets its cells wrap, as the zip downloads table does
    // (WEB_FRONTEND.md, "Table width"; components/zipDownloads/ZipDownloadsTable.tsx). jsdom does no
    // layout, so both are pinned as the props that cause it; the widths were measured in a browser.
    it("lets the version id and its badges break anywhere, so a row's Version cell stays narrow", async () => {
        await renderTable();

        const versionCells = document.querySelectorAll(".version-cell");
        expect(versionCells).toHaveLength(versions.length);
        for (const cell of versionCells) {
            expect(cell).toHaveStyle({ overflowWrap: "anywhere" });
        }
    });

    it("lets the table's cells wrap, as the zip downloads table does", async () => {
        await renderTable();

        // The table is rendered once its rows are in the document.
        expect(mockTableProps).toHaveLength(1);
        expect(mockTableProps[0].wrapLines).toBe(true);
    });

    it("names the row's version in each button, so two rows' buttons are told apart", async () => {
        await renderTable();

        const names = screen
            .getAllByRole("button", { name: /^Download version / })
            .map((button) => button.getAttribute("aria-label") ?? "");
        expect(names).toEqual(["Download version v2", "Download version v1"]);
    });

    it("offers Download and Revert To for a row that is not the latest, and View for one that is not current", async () => {
        await renderTable();

        // v1 is not the latest and not the current version, so it has all three.
        expect(action("Download version v1")).toBeInTheDocument();
        expect(action("View version v1")).toBeInTheDocument();
        expect(action("Revert to version v1")).toBeInTheDocument();
    });

    it("does not offer Revert To on the latest row, or View on the current version", async () => {
        await renderTable();

        // v2 is the latest and the current version.
        expect(action("Download version v2")).toBeInTheDocument();
        expect(
            screen.queryByRole("button", { name: "Revert to version v2" })
        ).not.toBeInTheDocument();
        expect(screen.queryByRole("button", { name: "View version v2" })).not.toBeInTheDocument();
    });

    // Choosing an action must do what the control it replaces did. These two pin the buttons' wiring:
    // without them, a button that did nothing passed every test above.
    it("downloads the chosen row's version", async () => {
        await renderTable();
        const user = userEvent.setup();
        // eslint-disable-next-line @typescript-eslint/no-var-requires
        const { downloadAsset } = require("../../../services/APIService");

        await user.click(action("Download version v1"));

        expect(downloadAsset).toHaveBeenCalledTimes(1);
        expect(downloadAsset).toHaveBeenCalledWith(
            expect.objectContaining({ assetId: "a1", versionId: "v1", downloadType: "assetFile" })
        );
    });

    it("opens the revert confirmation for the chosen row's version", async () => {
        await renderTable();
        const user = userEvent.setup();

        await user.click(action("Revert to version v1"));

        // The confirmation names the file and the version it will revert to. They are in separate
        // <strong> elements, so the paragraph is matched on holding both.
        expect(
            await screen.findByText(
                (_, element) =>
                    element !== null &&
                    element.tagName === "P" &&
                    element.textContent?.includes("model.glb") === true &&
                    element.textContent.includes("v1")
            )
        ).toBeInTheDocument();
    });

    // View's wiring is pinned by FileVersionsTable.viewLink.test.tsx: it clicks View in the older row
    // and reads the location the router was given. It is not repeated here.
});
