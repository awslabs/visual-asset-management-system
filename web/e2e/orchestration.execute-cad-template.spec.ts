/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Execute workflow wizard, Inputs step before the template is chosen (native CAD to USD).
 *
 * The Inputs step comes before the template step, so until a template is chosen the file picker
 * offers every file any of the pipeline's templates accepts. A native CAD file therefore appears in
 * the picker, is accepted with the "Native CAD to USD" template, and is refused when a mesh template
 * ("Convert to STL") is chosen instead: the Inputs step turns "Incomplete" and its "To continue" note
 * names the chosen template and the file.
 *
 * Data: the spec creates its own scratch database, a workflow on the deployment's GLOBAL 3D Basic
 * pipeline, and an asset holding one placeholder file named `e2e-probe.jt` (a few bytes; the wizard
 * judges the file by its name, nothing is converted and the run is never launched), and removes all
 * of it afterwards. With search on, the wizard's pickers list what the search index holds, so the spec
 * first waits (up to four minutes each) for the new asset and file to reach the index. The "Native CAD to USD" template is registered only when the deployment turns
 * `useConversion3dBasic.nvidiaCadConverter.enabled` on, so the spec skips with that reason on any
 * other deployment, including a fresh one or a fork. No external file or opt-in variable is needed.
 */

import { expect, expectOk, itemsOf, test, uniqueSuffix } from "./support/scratchData";
import { gotoOrchestration, wizardRail } from "./support/fixtures";

const CAD_TEMPLATE = "Native CAD to USD";
const MESH_TEMPLATE = "Convert to STL";
const PROBE_KEY = "e2e-probe.jt";

test.describe("Execute wizard: native CAD file before a template is chosen", () => {
    test.describe.configure({ timeout: 600_000 }); // includes waiting for the search index to hold the new asset and file

    test("offers the CAD file, accepts it with the CAD template and refuses it with a mesh template", async ({
        page,
        scratch,
    }) => {
        // A pipeline of the deployment that lists both templates.
        const pipelines = itemsOf((await scratch.api.get("/pipelines")).body).filter(
            (p: any) =>
                p?.pipelineId && !p.archived && (p.databaseId ?? p.pipelineDatabaseId) === "GLOBAL"
        );
        let pipeline: any = null;
        for (const candidate of pipelines) {
            const res = await scratch.api.get(
                `/database/GLOBAL/pipelines/${candidate.pipelineId}/templates`
            );
            const names = itemsOf(res.body).map((t: any) => t?.templateName);
            if (names.includes(CAD_TEMPLATE) && names.includes(MESH_TEMPLATE)) {
                pipeline = candidate;
                break;
            }
        }
        test.skip(
            !pipeline,
            `No GLOBAL pipeline lists the "${CAD_TEMPLATE}" template: native CAD input is not enabled on this deployment`
        );

        const workflowName = `e2e-cad-wf-${uniqueSuffix()}`;
        const created = await scratch.api.post(`/database/${scratch.databaseId}/workflows`, {
            databaseId: scratch.databaseId,
            workflowName,
            description: "Playwright scratch workflow",
            specifiedPipelines: [{ pipelineId: pipeline.pipelineId, pipelineDatabaseId: "GLOBAL" }],
        });
        test.skip(created.status === 403, "This role may not create workflows");
        expectOk("create workflow", created);
        const workflowId = created.body?.workflowId ?? created.body?.message?.workflowId;
        expect(workflowId, "the new workflow's id").toBeTruthy();
        scratch.onCleanup("workflow", () =>
            scratch.api.del(`/database/${scratch.databaseId}/workflows/${workflowId}`)
        );

        const assetName = `e2e-cad-asset-${uniqueSuffix()}`;
        const assetId = await scratch.createAsset(assetName, {
            files: [{ key: PROBE_KEY, content: "e2e" }],
        });

        // With search on, the wizard's asset and file pickers list what the search index holds, and
        // a new asset and file reach the index some time after they are written. Wait until both are
        // there, with the same queries the pickers make, so the pickers have something to offer.
        const exact = (field: string, value: string) => ({
            query_string: { query: `${field}.keyword:"${value}"` },
        });
        const indexed = async (entityType: string, filters: object[]) => {
            const res = await scratch.api.post("/search", {
                query: "",
                from: 0,
                size: 10,
                entityTypes: [entityType],
                includeMetadataInSearch: false,
                filters,
                aggregations: false,
                includeHighlights: false,
                explainResults: false,
                includeArchived: false,
            });
            const hits = res.body?.hits?.hits;
            // No hit envelope means search is off or down; the pickers then list directly.
            return !Array.isArray(hits) || hits.length > 0;
        };
        const inDatabase = exact("str_databaseid", scratch.databaseId);
        await expect
            .poll(() => indexed("asset", [inDatabase]), {
                message: "the scratch asset reaches the search index",
                timeout: 240_000,
                intervals: [5_000],
            })
            .toBe(true);
        await expect
            .poll(() => indexed("file", [inDatabase, exact("str_assetid", assetId)]), {
                message: "the scratch file reaches the search index",
                timeout: 240_000,
                intervals: [5_000],
            })
            .toBe(true);

        await gotoOrchestration(page, "executions", /Executions/i);
        const button = page.getByRole("button", { name: "Execute workflow" });
        test.skip((await button.count()) === 0, "This session cannot execute workflows");
        await button.click();

        const dialog = page.getByRole("dialog");
        await expect(dialog).toBeVisible({ timeout: 20_000 });
        await expect(wizardRail(page)).toBeVisible();

        // Pick the scratch workflow by name.
        const search = dialog
            .getByRole("searchbox")
            .or(dialog.getByPlaceholder(/search/i))
            .first();
        if ((await search.count()) > 0) await search.fill(workflowName);
        await dialog
            .getByRole("option", { name: new RegExp(workflowName) })
            .first()
            .click();
        await dialog.getByRole("button", { name: "Continue" }).click();

        // Inputs step. A workflow that takes one input file shows a Database / Asset / File form;
        // one that takes several shows the "Add files…" picker. The spec drives whichever it gets.
        // Either way no template is chosen yet: the CAD file is offered and can be picked.
        const addFiles = dialog.getByRole("button", { name: "Add files…" });
        const singleAsset = dialog.getByRole("button", { name: "Asset", exact: true });
        await expect(addFiles.or(singleAsset)).toBeVisible({ timeout: 20_000 });
        if ((await addFiles.count()) > 0) {
            await addFiles.click();
            const picker = page.getByRole("dialog", { name: "Add input files" });
            await expect(picker).toBeVisible({ timeout: 20_000 });
            await picker.getByLabel("Database").selectOption(scratch.databaseId);
            await picker.getByLabel("Asset").fill(assetName);
            await picker
                .getByRole("option", { name: new RegExp(assetName) })
                .first()
                .click();
            const probe = picker.getByRole("checkbox", { name: new RegExp(`${PROBE_KEY}$`) });
            await expect(probe).toBeVisible({ timeout: 30_000 });
            await expect(probe).toBeEnabled();
            await probe.check();
            await picker.getByRole("button", { name: /^Add 1 file/ }).click();
            await expect(picker).toHaveCount(0);
        } else {
            await dialog.getByLabel("Database", { exact: true }).selectOption(scratch.databaseId);
            // The scratch database holds only this asset, so the first page the picker loads lists it.
            await singleAsset.click();
            await page
                .getByRole("option", { name: new RegExp(assetName) })
                .first()
                .click();
            await dialog.getByRole("button", { name: "File", exact: true }).click();
            await page.getByPlaceholder(/Type to search/).fill(PROBE_KEY);
            await expect(page.getByRole("option", { name: PROBE_KEY })).toBeVisible({
                timeout: 30_000,
            });
            await page.getByRole("option", { name: PROBE_KEY }).first().click();
        }

        // Pipeline step with the CAD template: accepted, no refusal.
        await dialog.getByRole("button", { name: "Next" }).click();
        const template = dialog
            .getByRole("combobox")
            .filter({ hasText: CAD_TEMPLATE })
            .or(
                dialog
                    .locator("select")
                    .filter({ has: page.locator("option", { hasText: CAD_TEMPLATE }) })
            )
            .first();
        // The Inputs step is the second row of the step rail. The wizard checks the selected inputs
        // against the CHOSEN template and reports a refusal on the Inputs step: its rail row reads
        // "Incomplete" and the step's "To continue" note gives the reason.
        const inputsRow = wizardRail(page).getByRole("listitem").nth(1);
        await template.selectOption({ label: CAD_TEMPLATE });
        await expect(inputsRow).not.toContainText("Incomplete");
        await expect(dialog.getByText("Validation Errors:")).toHaveCount(0);

        // Same file with a mesh template: refused, naming the chosen template and the file.
        await template.selectOption({ label: MESH_TEMPLATE });
        await expect(inputsRow).toContainText("Incomplete");
        await dialog.getByRole("button", { name: "Back" }).click();
        const note = dialog.getByText("To continue");
        await expect(note).toBeVisible();
        await expect(
            dialog.getByText(
                new RegExp(
                    `with the template "${MESH_TEMPLATE}" requires input files.*${PROBE_KEY.replace(
                        ".",
                        "\\."
                    )}`
                )
            )
        ).toBeVisible();

        await page.keyboard.press("Escape"); // never Launch
    });
});
