/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The database compliance page binds, changes and removes the database's compliance schema. A role
 * that holds only compliance permissions (the Compliance Admin template) cannot edit the database,
 * so this control is where it binds: it is offered to a caller who may list schemas and bind or
 * unbind one, asks before removing a binding, reports each outcome on the page, and re-reads the
 * binding and the overview after a change.
 */
import React from "react";
import { render, screen, waitFor, fireEvent, act } from "@testing-library/react";
import createWrapper from "@cloudscape-design/components/test-utils/dom";
import DatabaseCompliancePage from "./DatabaseCompliance";
import Synonyms from "../synonyms";

jest.mock("react-router-dom", () => ({
    ...jest.requireActual("react-router-dom"),
    useParams: () => ({ databaseId: "db1" }),
}));

jest.mock("../services/ComplianceService", () => ({
    ...jest.requireActual("../services/ComplianceService"),
    fetchDatabaseComplianceOverview: jest.fn(),
    getDatabaseBindings: jest.fn(),
    sweepSchema: jest.fn(),
    fetchComplianceSchemas: jest.fn(),
    bindSchemaToDatabase: jest.fn(),
    unbindSchemaFromDatabase: jest.fn(),
}));

// The routes the caller may call, as "METHOD path-template" strings.
let mockAllowed: string[] = [];
jest.mock("../features/orchestration/permissions/useAllowedRoutes", () => ({
    useAllowedRoutes: () => ({
        loading: false,
        can: (method: string, path: string) =>
            mockAllowed.includes(`${method} ${path}`) ||
            (method === "GET" && path === "/compliance/state/{databaseId}"),
    }),
}));

const service = () =>
    // eslint-disable-next-line @typescript-eslint/no-require-imports
    require("../services/ComplianceService");

const VIEW = ["GET /compliance/state/{databaseId}"];
const BIND = ["GET /compliance/schemas", "PUT /compliance/bind/{databaseId}"];
const UNBIND = ["GET /compliance/schemas", "DELETE /compliance/bind/{databaseId}"];
const COMPLIANCE_ADMIN = [...VIEW, ...BIND, ...UNBIND];

const overview = {
    databaseId: "db1",
    totalAssets: 1,
    summary: { compliant: 1 },
    assets: [
        {
            databaseId: "db1",
            assetId: "id-a",
            assetName: "asset-a",
            complianceState: "compliant",
            schemaName: "std",
        },
    ],
};

const bindings = (databaseSchema: string | null) => [
    true,
    { databaseId: "db1", databaseSchema, assetOverrides: [], assetOverrideCount: 0 },
];

const schemaSelect = () => {
    const select = createWrapper()
        .findAllFormFields()
        .find((field) => field.findLabel()?.getElement().textContent === "Bound schema")
        ?.findControl()
        ?.findSelect();
    if (!select) throw new Error("no select in the Bound schema field");
    return select;
};

const choose = (value: string) => {
    const select = schemaSelect();
    act(() => {
        select.openDropdown();
    });
    act(() => {
        select.selectOptionByValue(value);
    });
};

const mount = async () => {
    render(<DatabaseCompliancePage />);
    await screen.findByText("asset-a");
};

// Bind and Change open a confirmation; its primary action sends the request.
const confirmBinding = (label: "Bind schema" | "Change schema") =>
    fireEvent.click(screen.getByRole("button", { name: label }));

beforeEach(() => {
    jest.clearAllMocks();
    jest.spyOn(console, "log").mockImplementation(() => undefined);
    service().fetchDatabaseComplianceOverview.mockResolvedValue([true, overview]);
    service().getDatabaseBindings.mockResolvedValue(bindings(null));
    service().fetchComplianceSchemas.mockResolvedValue([
        true,
        [
            { schemaName: "std", schemaBody: {} },
            { schemaName: "strict", schemaBody: {} },
        ],
    ]);
});

afterEach(() => jest.restoreAllMocks());

describe(`${Synonyms.Database} compliance schema binding control`, () => {
    it("is not offered to a caller who may not bind or unbind", async () => {
        mockAllowed = VIEW;
        await mount();
        expect(screen.queryByText("Schema Binding")).not.toBeInTheDocument();
        expect(screen.queryByRole("button", { name: "Bind" })).not.toBeInTheDocument();
        expect(screen.queryByRole("button", { name: "Remove" })).not.toBeInTheDocument();
        expect(service().fetchComplianceSchemas).not.toHaveBeenCalled();
    });

    it("offers only the schemas this database may bind, and says so", async () => {
        mockAllowed = COMPLIANCE_ADMIN;
        await mount();
        // GLOBAL schemas and those available to this database: the listing is asked for db1's.
        await waitFor(() => expect(service().fetchComplianceSchemas).toHaveBeenCalledWith("db1"));
        expect(
            screen.getByText(/Offered: the GLOBAL schemas and those available to this/)
        ).toBeInTheDocument();
    });

    it("binds the selected schema and re-reads the binding and the overview", async () => {
        mockAllowed = COMPLIANCE_ADMIN;
        service().bindSchemaToDatabase.mockResolvedValue([true, "Schema bound"]);
        await mount();
        await waitFor(() => expect(service().fetchComplianceSchemas).toHaveBeenCalled());

        const bind = screen.getByRole("button", { name: "Bind" });
        expect(bind).toBeDisabled();
        service().getDatabaseBindings.mockResolvedValue(bindings("std"));
        choose("std");
        expect(bind).toBeEnabled();
        fireEvent.click(bind);
        confirmBinding("Bind schema");

        expect(
            await screen.findByText(`Compliance schema std bound to this ${Synonyms.database}.`)
        ).toBeInTheDocument();
        expect(service().bindSchemaToDatabase).toHaveBeenCalledWith("db1", "std");
        await waitFor(() => expect(service().getDatabaseBindings).toHaveBeenCalledTimes(2));
        expect(service().fetchDatabaseComplianceOverview).toHaveBeenCalledTimes(2);
        expect(await screen.findByText("Schema: std")).toBeInTheDocument();
        expect(screen.getByRole("button", { name: "Change" })).toBeInTheDocument();
    });

    it("changes a bound schema to another one", async () => {
        mockAllowed = COMPLIANCE_ADMIN;
        service().getDatabaseBindings.mockResolvedValue(bindings("std"));
        service().bindSchemaToDatabase.mockResolvedValue([true, "Schema bound"]);
        await mount();
        await screen.findByText("Schema: std");

        const change = screen.getByRole("button", { name: "Change" });
        // The bound schema is preselected, so there is nothing to change yet.
        expect(change).toBeDisabled();
        choose("strict");
        fireEvent.click(change);
        confirmBinding("Change schema");

        await waitFor(() =>
            expect(service().bindSchemaToDatabase).toHaveBeenCalledWith("db1", "strict")
        );
        expect(service().unbindSchemaFromDatabase).not.toHaveBeenCalled();
    });

    describe("asks before a binding changes (D182)", () => {
        // The confirmation open now (the page also holds the other, hidden one).
        const openDialog = () =>
            createWrapper()
                .findAllModals()
                .find((modal) => modal.isVisible());
        const dialogText = () => openDialog()?.findContent().getElement().textContent || "";

        it("opens a confirmation for Bind that names the database and the schema, and sends nothing until it is confirmed", async () => {
            mockAllowed = COMPLIANCE_ADMIN;
            service().bindSchemaToDatabase.mockResolvedValue([true, "Schema bound"]);
            await mount();
            await waitFor(() => expect(service().fetchComplianceSchemas).toHaveBeenCalled());

            choose("std");
            fireEvent.click(screen.getByRole("button", { name: "Bind" }));
            expect(screen.getByText("Bind a compliance schema")).toBeInTheDocument();
            expect(dialogText()).toContain(`Bind std to the ${Synonyms.database} db1?`);
            expect(dialogText()).toContain(
                `reaches every ${Synonyms.asset} of the ${Synonyms.database} without a schema of its own and is applied in the background`
            );
            expect(dialogText()).toContain(
                `Quarantined ${Synonyms.assets} stay quarantined until an evaluation under the new binding decides them`
            );
            expect(dialogText()).toContain("with automatic evaluation on");
            expect(service().bindSchemaToDatabase).not.toHaveBeenCalled();

            fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
            expect(service().bindSchemaToDatabase).not.toHaveBeenCalled();
            expect(openDialog()).toBeUndefined();

            fireEvent.click(screen.getByRole("button", { name: "Bind" }));
            confirmBinding("Bind schema");
            await waitFor(() => expect(service().bindSchemaToDatabase).toHaveBeenCalledTimes(1));
            expect(service().bindSchemaToDatabase).toHaveBeenCalledWith("db1", "std");
            expect(
                await screen.findByText(`Compliance schema std bound to this ${Synonyms.database}.`)
            ).toBeInTheDocument();
            expect(service().bindSchemaToDatabase).toHaveBeenCalledTimes(1);
        });

        it("opens a confirmation for Change that names the schema bound now and the one chosen", async () => {
            mockAllowed = COMPLIANCE_ADMIN;
            service().getDatabaseBindings.mockResolvedValue(bindings("std"));
            service().bindSchemaToDatabase.mockResolvedValue([true, "Schema bound"]);
            await mount();
            await screen.findByText("Schema: std");

            choose("strict");
            fireEvent.click(screen.getByRole("button", { name: "Change" }));
            expect(screen.getByText("Change the compliance schema")).toBeInTheDocument();
            expect(dialogText()).toContain(
                `Change the compliance schema of the ${Synonyms.database} db1 from std to strict?`
            );
            expect(service().bindSchemaToDatabase).not.toHaveBeenCalled();

            fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
            expect(service().bindSchemaToDatabase).not.toHaveBeenCalled();

            fireEvent.click(screen.getByRole("button", { name: "Change" }));
            confirmBinding("Change schema");
            await waitFor(() =>
                expect(service().bindSchemaToDatabase).toHaveBeenCalledWith("db1", "strict")
            );
            expect(service().bindSchemaToDatabase).toHaveBeenCalledTimes(1);
        });

        it("says in the Remove confirmation that a quarantined asset stays quarantined, marked", async () => {
            mockAllowed = COMPLIANCE_ADMIN;
            service().getDatabaseBindings.mockResolvedValue(bindings("std"));
            await mount();
            await screen.findByText("Schema: std");

            fireEvent.click(screen.getByRole("button", { name: "Remove" }));
            const text = dialogText();
            expect(text).toContain(`Remove std from the ${Synonyms.database} db1?`);
            expect(text).toContain("The removal is applied in the background.");
            expect(text).toContain(
                `a quarantined ${Synonyms.asset} stays quarantined, with any download block, and is marked as awaiting re-evaluation`
            );
            expect(text).toContain(`${Synonyms.Assets} that bind their own schema keep it.`);
            expect(text).not.toContain("is deleted");
        });
    });

    it("removes the binding only after confirmation", async () => {
        mockAllowed = COMPLIANCE_ADMIN;
        service().getDatabaseBindings.mockResolvedValue(bindings("std"));
        service().unbindSchemaFromDatabase.mockResolvedValue([true, "Schema unbound"]);
        await mount();
        await screen.findByText("Schema: std");

        fireEvent.click(screen.getByRole("button", { name: "Remove" }));
        expect(service().unbindSchemaFromDatabase).not.toHaveBeenCalled();
        fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
        expect(service().unbindSchemaFromDatabase).not.toHaveBeenCalled();

        fireEvent.click(screen.getByRole("button", { name: "Remove" }));
        service().getDatabaseBindings.mockResolvedValue(bindings(null));
        fireEvent.click(screen.getByRole("button", { name: "Remove binding" }));

        expect(
            await screen.findByText(`Compliance schema std removed from this ${Synonyms.database}.`)
        ).toBeInTheDocument();
        expect(service().unbindSchemaFromDatabase).toHaveBeenCalledWith("db1");
        expect(await screen.findByText("No compliance schema bound")).toBeInTheDocument();
    });

    it("shows a refused bind on the page and re-reads the binding as it is", async () => {
        mockAllowed = COMPLIANCE_ADMIN;
        service().bindSchemaToDatabase.mockResolvedValue([false, "Not Authorized"]);
        await mount();
        await waitFor(() => expect(service().fetchComplianceSchemas).toHaveBeenCalled());

        choose("std");
        fireEvent.click(screen.getByRole("button", { name: "Bind" }));
        confirmBinding("Bind schema");

        expect(
            await screen.findByText("The compliance schema binding failed: Not Authorized")
        ).toBeInTheDocument();
        // A refusal re-reads the binding and the overview, as a success does (D162).
        await waitFor(() => expect(service().getDatabaseBindings).toHaveBeenCalledTimes(2));
        expect(service().fetchDatabaseComplianceOverview).toHaveBeenCalledTimes(2);
        expect(screen.getByText("No compliance schema bound")).toBeInTheDocument();
        expect(
            screen.getByText("The compliance schema binding failed: Not Authorized")
        ).toBeInTheDocument();
    });

    it("shows a refused bind beside the binding another user made meanwhile (D162)", async () => {
        mockAllowed = COMPLIANCE_ADMIN;
        service().bindSchemaToDatabase.mockResolvedValue([false, "The binding changed; try again"]);
        await mount();
        await waitFor(() => expect(service().fetchComplianceSchemas).toHaveBeenCalled());

        choose("std");
        service().getDatabaseBindings.mockResolvedValue(bindings("strict"));
        fireEvent.click(screen.getByRole("button", { name: "Bind" }));
        confirmBinding("Bind schema");

        expect(
            await screen.findByText(
                "The compliance schema binding failed: The binding changed; try again"
            )
        ).toBeInTheDocument();
        expect(await screen.findByText("Schema: strict")).toBeInTheDocument();
        expect(screen.getByRole("button", { name: "Change" })).toBeInTheDocument();
    });

    it("shows a refused removal on the page and re-reads the binding as it is", async () => {
        mockAllowed = COMPLIANCE_ADMIN;
        service().getDatabaseBindings.mockResolvedValue(bindings("std"));
        service().unbindSchemaFromDatabase.mockResolvedValue([false, "Not Authorized"]);
        await mount();
        await screen.findByText("Schema: std");

        fireEvent.click(screen.getByRole("button", { name: "Remove" }));
        fireEvent.click(screen.getByRole("button", { name: "Remove binding" }));

        expect(
            await screen.findByText("Removing the compliance schema binding failed: Not Authorized")
        ).toBeInTheDocument();
        await waitFor(() => expect(service().getDatabaseBindings).toHaveBeenCalledTimes(2));
        expect(service().fetchDatabaseComplianceOverview).toHaveBeenCalledTimes(2);
        expect(screen.getByText("Schema: std")).toBeInTheDocument();
    });

    it("offers no Remove to a caller who may bind but not unbind", async () => {
        mockAllowed = [...VIEW, ...BIND];
        service().getDatabaseBindings.mockResolvedValue(bindings("std"));
        await mount();
        await screen.findByText("Schema: std");
        expect(screen.getByRole("button", { name: "Change" })).toBeInTheDocument();
        expect(screen.queryByRole("button", { name: "Remove" })).not.toBeInTheDocument();
    });

    it("shows the server's answer when a bind changes nothing", async () => {
        mockAllowed = COMPLIANCE_ADMIN;
        const nothing =
            "Schema 'std' is already bound to database 'db1' with automatic evaluation on; nothing changed";
        service().bindSchemaToDatabase.mockResolvedValue([
            true,
            nothing,
            { message: nothing, changed: false, evaluationsQueued: 0 },
        ]);
        await mount();
        await waitFor(() => expect(service().fetchComplianceSchemas).toHaveBeenCalled());
        choose("std");
        fireEvent.click(screen.getByRole("button", { name: "Bind" }));
        confirmBinding("Bind schema");
        expect(await screen.findByText(nothing)).toBeInTheDocument();
    });

    describe("before the binding read has answered (D154)", () => {
        // A binding read that answers only when the test says so.
        const deferBindingRead = () => {
            let answer: (value: unknown) => void = () => undefined;
            service().getDatabaseBindings.mockReturnValue(
                new Promise((resolve) => {
                    answer = resolve;
                })
            );
            return (value: unknown) => act(async () => answer(value));
        };

        it("says the binding is loading, not that none is bound, and offers no empty select", async () => {
            mockAllowed = COMPLIANCE_ADMIN;
            const answer = deferBindingRead();
            await mount();
            await waitFor(() => expect(service().fetchComplianceSchemas).toHaveBeenCalled());

            expect(screen.getByText("Loading the schema binding")).toBeInTheDocument();
            expect(screen.queryByText("No compliance schema bound")).not.toBeInTheDocument();
            expect(screen.queryByText("Select a compliance schema")).not.toBeInTheDocument();
            expect(screen.getByText("Loading the bound schema")).toBeInTheDocument();
            expect(schemaSelect().isDisabled()).toBe(true);
            expect(screen.getByRole("button", { name: "Bind" })).toBeDisabled();
            expect(screen.queryByRole("button", { name: "Remove" })).not.toBeInTheDocument();

            await answer(bindings("std"));
            expect(await screen.findByText("Schema: std")).toBeInTheDocument();
            expect(screen.queryByText("Loading the schema binding")).not.toBeInTheDocument();
            expect(schemaSelect().isDisabled()).toBe(false);
            expect(screen.getByRole("button", { name: "Remove" })).toBeInTheDocument();
        });

        it("says no schema is bound only once the read has said so", async () => {
            mockAllowed = COMPLIANCE_ADMIN;
            const answer = deferBindingRead();
            await mount();
            expect(screen.queryByText("No compliance schema bound")).not.toBeInTheDocument();
            await answer(bindings(null));
            expect(await screen.findByText("No compliance schema bound")).toBeInTheDocument();
            expect(screen.getByText("Select a compliance schema")).toBeInTheDocument();
        });

        it("says it is loading to a reader who may not bind either", async () => {
            mockAllowed = VIEW;
            const answer = deferBindingRead();
            await mount();
            expect(screen.getByText("Loading the schema binding")).toBeInTheDocument();
            expect(screen.queryByText("No compliance schema bound")).not.toBeInTheDocument();
            await answer(bindings("std"));
            expect(await screen.findByText("Schema: std")).toBeInTheDocument();
        });

        it("shows a failed read's error, not that none is bound, and reads again on Retry", async () => {
            mockAllowed = COMPLIANCE_ADMIN;
            service().getDatabaseBindings.mockResolvedValue([false, "Not Authorized"]);
            await mount();

            expect(
                await screen.findByText("The schema binding could not be loaded: Not Authorized")
            ).toBeInTheDocument();
            expect(screen.queryByText("No compliance schema bound")).not.toBeInTheDocument();
            expect(schemaSelect().findPlaceholder()?.getElement().textContent).toBe("Not loaded");
            expect(schemaSelect().isDisabled()).toBe(true);
            expect(screen.getByRole("button", { name: "Bind" })).toBeDisabled();

            service().getDatabaseBindings.mockResolvedValue(bindings("std"));
            fireEvent.click(screen.getByRole("button", { name: "Retry" }));
            expect(await screen.findByText("Schema: std")).toBeInTheDocument();
            expect(screen.queryByRole("button", { name: "Retry" })).not.toBeInTheDocument();
        });
    });

    describe("a failed binding read at narrow widths and for every reader (D160)", () => {
        const failedRead = async (allowed: string[]) => {
            mockAllowed = allowed;
            service().getDatabaseBindings.mockResolvedValue([false, "Not Authorized"]);
            await mount();
            return screen.findByText("The schema binding could not be loaded: Not Authorized");
        };
        const indicatorTexts = () =>
            createWrapper()
                .findAllStatusIndicators()
                .map((indicator) => indicator.getElement().textContent || "");

        it("puts a short label in the status indicator and the reason in text that wraps between words", async () => {
            const reason = await failedRead(COMPLIANCE_ADMIN);
            // A status indicator breaks words wherever it wraps: it holds the label only.
            expect(indicatorTexts()).toContain("Not loaded");
            expect(indicatorTexts().some((text) => text.includes("could not be loaded"))).toBe(
                false
            );
            expect(createWrapper(reason).findStatusIndicator()).toBeNull();
            expect(reason.closest("[data-testid='database-compliance-bound-schema']")).toBeNull();
        });

        it("gives the disabled select a placeholder short enough for a 390 px column", async () => {
            await failedRead(COMPLIANCE_ADMIN);
            const placeholder = schemaSelect().findPlaceholder()?.getElement().textContent || "";
            expect(placeholder).toBe("Not loaded");
            expect(placeholder.length).toBeLessThanOrEqual("Select a compliance schema".length);
        });

        it("offers Retry to a reader without bind rights, and no binding control", async () => {
            await failedRead(VIEW);
            expect(screen.getByRole("button", { name: "Retry" })).toBeInTheDocument();
            expect(
                createWrapper()
                    .findAllFormFields()
                    .some((field) => field.findLabel()?.getElement().textContent === "Bound schema")
            ).toBe(false);
            expect(screen.queryByRole("button", { name: "Bind" })).not.toBeInTheDocument();
            expect(screen.queryByRole("button", { name: "Change" })).not.toBeInTheDocument();
            expect(screen.queryByRole("button", { name: "Remove" })).not.toBeInTheDocument();

            service().getDatabaseBindings.mockResolvedValue(bindings("std"));
            fireEvent.click(screen.getByRole("button", { name: "Retry" }));
            expect(await screen.findByText("Schema: std")).toBeInTheDocument();
            expect(screen.queryByRole("button", { name: "Retry" })).not.toBeInTheDocument();
            expect(screen.queryByRole("button", { name: "Remove" })).not.toBeInTheDocument();
        });

        it("offers one Retry to a caller who may bind", async () => {
            await failedRead(COMPLIANCE_ADMIN);
            expect(screen.getAllByRole("button", { name: "Retry" })).toHaveLength(1);
        });
    });

    it("says how many quarantined assets stay quarantined and how many evaluations were queued", async () => {
        mockAllowed = COMPLIANCE_ADMIN;
        service().bindSchemaToDatabase.mockResolvedValue([
            true,
            "Schema bound",
            { changed: true, assetsKeptQuarantined: 2, evaluationsQueued: 5 },
        ]);
        await mount();
        await waitFor(() => expect(service().fetchComplianceSchemas).toHaveBeenCalled());
        choose("std");
        fireEvent.click(screen.getByRole("button", { name: "Bind" }));
        confirmBinding("Bind schema");
        expect(
            await screen.findByText(
                `Compliance schema std bound to this ${Synonyms.database}. 2 quarantined assets stay quarantined until re-evaluated. 5 evaluations were queued.`
            )
        ).toBeInTheDocument();
    });
});
