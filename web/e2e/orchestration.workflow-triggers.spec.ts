/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Workflow Triggers page (`/#/databases/<databaseId>/workflows/<workflowId>/triggers`): add, edit, disable and
 * delete a file-upload trigger, and the form's own checks.
 *
 * Each case creates its own workflow in a scratch database (`support/scratchData.ts`), built on whichever
 * GLOBAL pipeline the deployment already lists, and removes it afterwards. It skips with the reason when
 * the role may not create databases or workflows, or the deployment lists no GLOBAL pipeline. Which controls the page
 * offers follows the role: the cases read the role's allowed routes from the API and expect the Add
 * button exactly when the trigger route is allowed.
 *
 * Users: the scratch data is created and removed as the suite's signed-in user (`E2E_USERNAME` /
 * `E2E_PASSWORD`, an admin). The limited-role case signs in a second user from
 * `E2E_READONLY_USERNAME` / `E2E_READONLY_PASSWORD` (for example one with the shipped `basicReadOnly`
 * role) in its own browser context, checks the page as that user and that the API refuses its writes,
 * and skips with the reason without the variables. A scratch leftover fails the test.
 */

import { allowedApiRoutes, collectPageErrors, routeAllowed } from "./support/fixtures";
import {
    expect,
    expectOk,
    itemsOf,
    LIMITED_ROLE_SKIP,
    test,
    uniqueSuffix,
} from "./support/scratchData";
import type { Scratch } from "./support/scratchData";

const TRIGGER_ROUTE = "/database/{databaseId}/workflows/{workflowId}/triggers/{triggerType}";

interface WorkflowSetup {
    workflowId: string;
    /** "<pipelineDatabaseId>:<pipelineId>", the key the trigger form and API use per pipeline. */
    pipelineKey: string;
    /** A template of that pipeline: a triggered run cannot choose one, so each trigger names it. */
    templateId: string;
}

async function createWorkflow(scratch: Scratch): Promise<WorkflowSetup> {
    // A workflow may name only GLOBAL pipelines or pipelines of its own database: the API refuses
    // a pipeline of another database with 400.
    const pipelines = itemsOf((await scratch.api.get("/pipelines")).body).filter((p: any) => {
        const databaseId = p?.databaseId ?? p?.pipelineDatabaseId;
        return (
            p?.pipelineId &&
            !p.archived &&
            (databaseId === "GLOBAL" || databaseId === scratch.databaseId)
        );
    });
    test.skip(
        pipelines.length === 0,
        "This deployment lists no GLOBAL pipeline to build a workflow on"
    );
    const pipeline = pipelines[0];
    const pipelineDatabaseId = pipeline.databaseId ?? pipeline.pipelineDatabaseId;
    const templates = itemsOf(
        (
            await scratch.api.get(
                `/database/${pipelineDatabaseId}/pipelines/${pipeline.pipelineId}/templates`
            )
        ).body
    );
    const templateId = templates[0]?.templateId ?? "";
    const res = await scratch.api.post(`/database/${scratch.databaseId}/workflows`, {
        databaseId: scratch.databaseId,
        workflowName: `e2e-workflow-${uniqueSuffix()}`,
        description: "Playwright scratch workflow",
        specifiedPipelines: [
            {
                pipelineId: pipeline.pipelineId,
                pipelineDatabaseId,
            },
        ],
    });
    test.skip(res.status === 403, "This role may not create workflows");
    expectOk("create workflow", res);
    const workflowId = res.body?.workflowId ?? res.body?.message?.workflowId;
    expect(workflowId, "the new workflow's id").toBeTruthy();
    scratch.onCleanup("workflow", () =>
        scratch.api.del(`/database/${scratch.databaseId}/workflows/${workflowId}`)
    );
    return {
        workflowId,
        pipelineKey: `${pipelineDatabaseId}:${pipeline.pipelineId}`,
        templateId,
    };
}

async function listTriggers(scratch: Scratch, workflowId: string): Promise<any[]> {
    const res = await scratch.api.get(
        `/database/${scratch.databaseId}/workflows/${workflowId}/triggers`
    );
    expect(res.status).toBeLessThan(400);
    return itemsOf(res.body?.triggers ? res.body.triggers : res.body);
}

async function openTriggers(page: any, scratch: Scratch, workflowId: string): Promise<void> {
    await page.goto(`/#/databases/${scratch.databaseId}/workflows/${workflowId}/triggers`, {
        waitUntil: "domcontentloaded",
    });
    await expect(page.getByRole("heading", { name: "Triggers", level: 2 })).toBeVisible({
        timeout: 60_000,
    });
}

const addButton = (page: any) => page.getByRole("button", { name: "Add file upload trigger" });

test.describe("Workflow triggers", () => {
    test("adds, disables and deletes a trigger", async ({ page, scratch }) => {
        const errors = collectPageErrors(page);
        const routes = await allowedApiRoutes(page);
        test.skip(!routes, "The role's allowed routes could not be read");
        const mayWrite = routeAllowed(routes!, "PUT", TRIGGER_ROUTE);
        const { workflowId, pipelineKey, templateId } = await createWorkflow(scratch);
        await openTriggers(page, scratch, workflowId);
        await expect(page.getByText("No triggers configured")).toBeVisible({ timeout: 30_000 });

        test.skip(
            !mayWrite,
            "The signed-in user may not write triggers; set E2E_USERNAME to an admin"
        );

        // Add.
        await addButton(page).click();
        await expect(
            page.getByRole("heading", { name: /^Add file upload trigger$/i })
        ).toBeVisible();
        await page.getByLabel("Trigger name").fill("nightly-e2e");
        await page.getByLabel("Add trigger allow filter").fill("*.glb");
        await page.keyboard.press("Enter");
        if (templateId) await page.locator("select").first().selectOption(templateId);
        await page.getByRole("button", { name: "Save", exact: true }).click();
        const row = page.getByRole("row", { name: /nightly-e2e/ });
        await expect(row).toBeVisible({ timeout: 30_000 });
        await expect(row).toContainText("*.glb");
        const stored = (await listTriggers(scratch, workflowId)).find(
            (t) => t.triggerType === "fileUpload#nightly-e2e"
        );
        expect(stored, "the trigger in the API listing").toBeTruthy();
        expect(stored.enabled).not.toBe(false);
        expect(stored.triggerConfig?.inputFileFilters?.allow).toEqual(["*.glb"]);
        expect(stored.triggerConfig?.defaultTemplateIds).toEqual(
            templateId ? { [pipelineKey]: templateId } : {}
        );

        // Edit: disable it.
        await page.getByRole("button", { name: "Edit trigger fileUpload#nightly-e2e" }).click();
        await expect(page.getByLabel("Trigger name")).toBeDisabled();
        await page.getByLabel("Enabled", { exact: true }).uncheck();
        await page.getByRole("button", { name: "Save", exact: true }).click();
        await expect(page.getByRole("row", { name: /nightly-e2e/ })).toBeVisible({
            timeout: 30_000,
        });
        await expect
            .poll(
                async () =>
                    (
                        await listTriggers(scratch, workflowId)
                    ).find((t) => t.triggerType === "fileUpload#nightly-e2e")?.enabled,
                { timeout: 30_000 }
            )
            .toBe(false);

        // Delete asks first.
        await page.getByRole("button", { name: "Delete trigger fileUpload#nightly-e2e" }).click();
        const confirm = page.getByRole("dialog", { name: "Confirm Delete" });
        await expect(confirm).toContainText("fileUpload#nightly-e2e");
        await confirm.getByRole("button", { name: "Cancel" }).click();
        expect(await listTriggers(scratch, workflowId)).toHaveLength(1);
        await page.getByRole("button", { name: "Delete trigger fileUpload#nightly-e2e" }).click();
        await page
            .getByRole("dialog", { name: "Confirm Delete" })
            .getByRole("button", { name: "Delete", exact: true })
            .click();
        await expect(page.getByText("No triggers configured")).toBeVisible({ timeout: 30_000 });
        expect(await listTriggers(scratch, workflowId)).toHaveLength(0);
        expect(errors, errors.join(" | ")).toHaveLength(0);
    });

    test("the form refuses a bad or taken name before anything is sent", async ({
        page,
        scratch,
    }) => {
        const routes = await allowedApiRoutes(page);
        test.skip(
            !routes || !routeAllowed(routes, "PUT", TRIGGER_ROUTE),
            "Role may not write triggers"
        );
        const { workflowId, pipelineKey, templateId } = await createWorkflow(scratch);
        const first = await scratch.api.put(
            `/database/${scratch.databaseId}/workflows/${workflowId}/triggers/fileUpload%23taken-one`,
            {
                enabled: true,
                inputFileFilters: { allow: ["*.glb"] },
                defaultTemplateIds: templateId ? { [pipelineKey]: templateId } : {},
            }
        );
        expectOk("seed trigger", first);
        await openTriggers(page, scratch, workflowId);

        const writes: string[] = [];
        page.on("request", (r) => {
            if (r.method() === "PUT" && /\/triggers\//.test(r.url())) writes.push(r.url());
        });
        await addButton(page).click();
        const save = page.getByRole("button", { name: "Save", exact: true });
        await page.getByLabel("Trigger name").fill("a!");
        await expect(
            page.getByText(/Letters, numbers, hyphens and underscores only/)
        ).toBeVisible();
        await expect(save).toBeDisabled();
        await page.getByLabel("Trigger name").fill("taken-one");
        await expect(page.getByText(/already has a trigger with that name/)).toBeVisible();
        await expect(save).toBeDisabled();
        expect(writes, "PUT trigger for an invalid name").toHaveLength(0);
        await page.getByRole("button", { name: "Cancel" }).click();
        await expect(page.getByRole("row", { name: /taken-one/ })).toBeVisible();
    });
});

test.describe("Workflow triggers — limited role", () => {
    test("a limited role sees the trigger but no add, edit or delete, and the API refuses", async ({
        scratch,
        limited,
    }) => {
        test.skip(!limited, LIMITED_ROLE_SKIP);
        test.skip(
            routeAllowed(limited!.routes, "PUT", TRIGGER_ROUTE) ||
                routeAllowed(limited!.routes, "DELETE", TRIGGER_ROUTE),
            "The limited role may write triggers, so there is no denial to check"
        );
        const { workflowId, pipelineKey, templateId } = await createWorkflow(scratch);
        const path = `/database/${scratch.databaseId}/workflows/${workflowId}/triggers/fileUpload%23seen-one`;
        const body = {
            enabled: true,
            inputFileFilters: { allow: ["*.glb"] },
            defaultTemplateIds: templateId ? { [pipelineKey]: templateId } : {},
        };
        expectOk("seed trigger", await scratch.api.put(path, body));

        const page = limited!.page;
        await openTriggers(page, scratch, workflowId);
        await expect(page.getByRole("row", { name: /seen-one/ })).toBeVisible({ timeout: 30_000 });
        await expect(addButton(page)).toHaveCount(0);
        await expect(page.getByRole("button", { name: /^(Edit|Delete) trigger / })).toHaveCount(0);

        expect((await limited!.api.put(path, { ...body, enabled: false })).status).toBe(403);
        expect((await limited!.api.del(path)).status).toBe(403);
        const stored = await listTriggers(scratch, workflowId);
        expect(stored.map((t) => [t.triggerType, t.enabled])).toEqual([
            ["fileUpload#seen-one", true],
        ]);
    });
});
