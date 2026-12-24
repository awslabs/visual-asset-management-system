/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Upload session trigger form on a deployed stack (#2936, part of #1528): add, read back, edit and
 * delete an `uploadSession` trigger on a workflow of the deployment's own, and the form's own checks.
 * The look-and-feel and option coverage run in `orchestration.upload-session-trigger.lookandfeel.spec.ts`
 * against the harness.
 *
 * The case creates its own workflow in a scratch database (`support/scratchData.ts`), built on whichever
 * GLOBAL pipeline the deployment already lists, and removes it afterwards. It skips with the reason when
 * the deployment has upload sessions off, the role may not write triggers, or the deployment lists no
 * GLOBAL pipeline, so it never fails on a clean deployment or a fork.
 */

import {
    allowedApiRoutes,
    collectPageErrors,
    readFeaturesEnabled,
    routeAllowed,
} from "./support/fixtures";
import { expect, expectOk, itemsOf, test, uniqueSuffix } from "./support/scratchData";

const TRIGGER_ROUTE = "/database/{databaseId}/workflows/{workflowId}/triggers/{triggerType}";

test.describe("Upload session trigger", () => {
    test("adds, reads back, edits and deletes an upload session trigger", async ({
        page,
        scratch,
    }) => {
        const errors = collectPageErrors(page);
        const features = await readFeaturesEnabled(page);
        test.skip(
            !features?.includes("UPLOADSESSIONS"),
            "This deployment has upload sessions off, so it has no upload session trigger"
        );
        const routes = await allowedApiRoutes(page);
        test.skip(
            !routes || !routeAllowed(routes, "PUT", TRIGGER_ROUTE),
            "The signed-in user may not write triggers"
        );

        const pipelines = itemsOf((await scratch.api.get("/pipelines")).body).filter((p: any) => {
            const databaseId = p?.databaseId ?? p?.pipelineDatabaseId;
            return p?.pipelineId && !p.archived && databaseId === "GLOBAL";
        });
        test.skip(pipelines.length === 0, "This deployment lists no GLOBAL pipeline");
        const res = await scratch.api.post(`/database/${scratch.databaseId}/workflows`, {
            databaseId: scratch.databaseId,
            workflowName: `e2e-session-trigger-${uniqueSuffix()}`,
            description: "Playwright scratch workflow",
            specifiedPipelines: [
                { pipelineId: pipelines[0].pipelineId, pipelineDatabaseId: "GLOBAL" },
            ],
        });
        test.skip(res.status === 403, "This role may not create workflows");
        expectOk("create workflow", res);
        const workflowId = res.body?.workflowId ?? res.body?.message?.workflowId;
        expect(workflowId, "the new workflow's id").toBeTruthy();
        scratch.onCleanup("workflow", () =>
            scratch.api.del(`/database/${scratch.databaseId}/workflows/${workflowId}`)
        );

        await page.goto(`/#/databases/${scratch.databaseId}/workflows/${workflowId}/triggers`, {
            waitUntil: "domcontentloaded",
        });
        await expect(page.getByRole("heading", { name: "Triggers", level: 2 })).toBeVisible({
            timeout: 60_000,
        });

        // Add, with every session field.
        await page.getByRole("button", { name: "Add upload session trigger" }).click();
        await expect(
            page.getByRole("heading", { name: /^Add upload session trigger$/i })
        ).toBeVisible();
        await page.getByLabel("Add trigger allow filter").fill("*.glb");
        await page.keyboard.press("Enter");
        await page.getByLabel("Session outcome").selectOption("completed");
        await page.getByLabel("File match").selectOption("all");
        await page.getByLabel(/name pattern/i).fill("E2E*");
        await page.getByLabel("Minimum files").fill("2");
        await page.getByLabel("Maximum files").fill("50");
        await page.getByLabel("Maximum total size", { exact: true }).fill("1");
        await page.getByRole("button", { name: "Save", exact: true }).click();
        await expect(page.getByRole("row", { name: /Upload session/ })).toBeVisible({
            timeout: 30_000,
        });

        const read = async () => {
            const listing = await scratch.api.get(
                `/database/${scratch.databaseId}/workflows/${workflowId}/triggers`
            );
            expect(listing.status).toBeLessThan(400);
            return itemsOf(listing.body).find((t: any) => t.triggerType === "uploadSession");
        };
        const stored = await read();
        expect(stored, "the trigger in the API listing").toBeTruthy();
        expect(stored.triggerConfig).toMatchObject({
            inputFileFilters: { allow: ["*.glb"] },
            fileMatchMode: "all",
            outcome: "completed",
            assetNamePattern: "E2E*",
            minFiles: 2,
            maxFiles: 50,
            maxTotalBytes: 1073741824,
        });

        // The form reads the stored values back; clearing a limit unsets it.
        await page.getByRole("button", { name: "Edit trigger uploadSession" }).click();
        await expect(page.getByLabel("Session outcome")).toHaveValue("completed");
        await expect(page.getByLabel("Maximum files")).toHaveValue("50");
        await page.getByLabel("Maximum files").fill("");
        await page.getByRole("button", { name: "Save", exact: true }).click();
        await expect(page.getByRole("button", { name: "Edit trigger uploadSession" })).toBeVisible({
            timeout: 30_000,
        });
        await expect
            .poll(async () => (await read())?.triggerConfig?.maxFiles, { timeout: 30_000 })
            .toBeUndefined();

        // A value the form refuses is not sent.
        await page.getByRole("button", { name: "Edit trigger uploadSession" }).click();
        await page.getByLabel("Minimum files").fill("99");
        await page.getByLabel("Maximum files").fill("3");
        await expect(page.getByRole("button", { name: "Save", exact: true })).toBeDisabled();
        await page.getByRole("button", { name: "Cancel" }).click();

        // Delete.
        await page.getByRole("button", { name: "Delete trigger uploadSession" }).click();
        await page
            .getByRole("dialog", { name: "Confirm Delete" })
            .getByRole("button", { name: "Delete", exact: true })
            .click();
        await expect(page.getByText("No triggers configured")).toBeVisible({ timeout: 30_000 });
        expect(await read()).toBeUndefined();
        expect(errors, errors.join(" | ")).toHaveLength(0);
    });
});
