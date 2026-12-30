/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The direct-write settings of a registration read as plain sentences, and each has an information
 * control after its label (#1735): what bucket sync does with a file written straight to the bucket with
 * the setting on and with it off, with an example key in the registration's layout (`SETTINGS_HELP`).
 * The fallback database field has one too. The control sits outside the checkbox's label, so pressing it
 * never toggles the setting; it opens on keyboard focus and on a touch tap, and the control is described
 * by the text while it is open.
 */

import React from "react";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import BucketSettingsFields from "./BucketSettingsFields";
import { BucketSettings } from "../bucketRegistrations";
import { LAYOUT_ASSET, LAYOUT_DATABASE_ASSET, SETTINGS_HELP, SETTINGS_TEXT } from "../constants";

jest.mock("../../../services/APIService", () => ({ fetchAllDatabases: jest.fn(async () => []) }));

const SETTINGS: BucketSettings = {
    defaultSyncDatabaseId: "",
    bucketKmsKeyArn: "",
    autoCreateAssets: true,
    autoCreateDatabases: false,
    tagSyncedObjects: true,
    description: "",
};

const renderFields = (layout: string | null, onChange = jest.fn()) => {
    render(
        <BucketSettingsFields
            settings={SETTINGS}
            onChange={onChange}
            layout={layout}
            showErrors={false}
        />
    );
    return onChange;
};

const SWITCHES = [
    { name: () => SETTINGS_TEXT.autoCreateAssets(), help: SETTINGS_HELP.autoCreateAssets },
    { name: () => SETTINGS_TEXT.autoCreateDatabases(), help: SETTINGS_HELP.autoCreateDatabases },
    { name: () => SETTINGS_TEXT.tagSyncedObjects(), help: SETTINGS_HELP.tagSyncedObjects },
];

/** The explanation on screen, and the live region that reads its text once it is in place. */
const shownBody = async () => {
    const tip = await screen.findByRole("tooltip");
    const body = within(tip).getByTestId("info-tooltip-body");
    const announcement = within(tip).getByRole("status");
    await waitFor(() => expect(announcement).not.toBeEmptyDOMElement());
    return { body, announcement };
};

describe("the direct-write settings", () => {
    it("are labelled as plain sentences", () => {
        renderFields(null);
        expect(
            screen.getByRole("checkbox", { name: "Create assets for new folders" })
        ).toBeInTheDocument();
        expect(
            screen.getByRole("checkbox", {
                name: "Create a database when a folder names one that does not exist",
            })
        ).toBeInTheDocument();
        expect(
            screen.getByRole("checkbox", {
                name: "Tag each synced file version with its database and asset",
            })
        ).toBeInTheDocument();
    });

    it.each(SWITCHES.map((item) => [item.name(), item] as const))(
        "%s has an information control that opens on focus with both parts",
        async (name, item) => {
            renderFields(null);
            const control = screen.getByRole("button", { name: SETTINGS_HELP.label(name) });
            act(() => control.focus());
            const { body, announcement } = await shownBody();
            const help = item.help(null);
            expect(body).toHaveTextContent(`${SETTINGS_HELP.whenOn} ${help.on}`);
            expect(body).toHaveTextContent(`${SETTINGS_HELP.whenOff} ${help.off}`);
            expect(announcement).toHaveTextContent(help.off);
        }
    );

    it("puts each control outside its checkbox's label, so a press does not toggle the setting", async () => {
        const user = userEvent.setup();
        const onChange = renderFields(null);
        for (const item of SWITCHES) {
            const control = screen.getByRole("button", { name: SETTINGS_HELP.label(item.name()) });
            expect(control.closest("label")).toBeNull();
            await user.click(control);
            await user.pointer({ keys: "[TouchA]", target: control });
        }
        expect(onChange).not.toHaveBeenCalled();
    });

    it("opens on a touch tap", async () => {
        const user = userEvent.setup();
        renderFields(LAYOUT_ASSET);
        const control = screen.getByRole("button", {
            name: SETTINGS_HELP.label(SETTINGS_TEXT.tagSyncedObjects()),
        });
        await user.pointer({ keys: "[TouchA]", target: control });
        const { body } = await shownBody();
        expect(body).toHaveTextContent(SETTINGS_HELP.tagSyncedObjects(LAYOUT_ASSET).on);
    });

    it("gives the example key of the registration's layout", () => {
        expect(SETTINGS_HELP.autoCreateAssets(null).on).toContain("survey/site-17/scan.e57");
        expect(SETTINGS_HELP.autoCreateAssets(LAYOUT_DATABASE_ASSET).on).toContain(
            "survey/site-17/scan.e57"
        );
        expect(SETTINGS_HELP.autoCreateAssets(LAYOUT_ASSET).on).toContain(" site-17/scan.e57");
        expect(SETTINGS_HELP.autoCreateAssets(LAYOUT_ASSET).on).not.toContain("survey/");
        expect(SETTINGS_HELP.autoCreateDatabases(LAYOUT_ASSET).on).toContain("does not apply");
        expect(SETTINGS_HELP.tagSyncedObjects(LAYOUT_ASSET).on).toContain(" site-17/scan.e57");
    });
});

describe("the fallback database field", () => {
    it("has an information control after its label, outside it", async () => {
        renderFields(null);
        const control = screen.getByRole("button", {
            name: SETTINGS_HELP.label(SETTINGS_TEXT.fallbackDatabase()),
        });
        expect(control.closest("label")).toBeNull();
        expect(control.previousElementSibling?.tagName).toBe("LABEL");
        expect(screen.getByLabelText(SETTINGS_TEXT.fallbackDatabase())).toHaveAttribute(
            "data-testid",
            "bucket-fallback-database"
        );
        act(() => control.focus());
        const { body } = await shownBody();
        expect(body).toHaveTextContent(SETTINGS_HELP.fallbackDatabase());
    });
});
