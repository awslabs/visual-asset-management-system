/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The asset page's Comments tab: add, edit and delete a comment through the page, and the archived
 * asset's read-only state. Each case works in its own scratch database (`support/scratchData.ts`) and
 * removes it again, so it needs no seed data. A role that may not create databases skips with the reason.
 *
 * The comment editor is a Jodit rich-text field (a `contenteditable` area, not an `<input>`); a case
 * types into it as a user does and the text reaches the API on submit.
 *
 * Users: the scratch data is created and removed as the suite's signed-in user (`E2E_USERNAME` /
 * `E2E_PASSWORD`, an admin). The limited-role case signs in a second user from
 * `E2E_READONLY_USERNAME` / `E2E_READONLY_PASSWORD` (for example one with the shipped `basicReadOnly`
 * role) in its own browser context, checks the page as that user and that the API refuses its writes,
 * and skips with the reason without the variables. A scratch leftover fails the test.
 */

import type { Locator, Page } from "@playwright/test";
import { collectPageErrors } from "./support/fixtures";
import {
    expect,
    expectOk,
    itemsOf,
    LIMITED_ROLE_SKIP,
    test,
    uniqueSuffix,
} from "./support/scratchData";

async function openCommentsTab(page: Page, databaseId: string, assetId: string): Promise<void> {
    await page.goto(`/#/databases/${databaseId}/assets/${assetId}`, {
        waitUntil: "domcontentloaded",
    });
    await expect(page.getByRole("heading", { level: 2 }).first()).toBeVisible({ timeout: 60_000 });
    await page
        .getByRole("tab", { name: /comments/i })
        .first()
        .click();
    await expect(page.locator(".jodit-wysiwyg:visible").first()).toBeVisible({ timeout: 30_000 });
}

async function listComments(api: any, databaseId: string, assetId: string): Promise<any[]> {
    const res = await api.get(`/comments/database/${databaseId}/assets/${assetId}`);
    expect(res.status).toBeLessThan(400);
    return itemsOf(res.body);
}

/**
 * Types into the editor that is visible (the tab's own, or the edit modal's) and leaves it, so Jodit
 * commits the text. The editor can still be mounting when it first shows: a click then does not focus
 * it, Ctrl+A selects the page and the typing goes nowhere. So the click and the typing are retried
 * until the editor holds the text.
 */
async function typeIntoEditor(page: Page, editor: Locator, text: string): Promise<void> {
    await expect(async () => {
        await editor.click();
        await expect(editor).toBeFocused({ timeout: 2_000 });
        await page.keyboard.press("Control+A");
        await page.keyboard.type(text);
        await expect(editor).toHaveText(text, { timeout: 2_000 });
    }).toPass({ timeout: 30_000 });
    // The tab keeps the text only once the editor loses focus (its onBlur stores it), so leave the
    // editor explicitly as well as by Tab.
    await page.keyboard.press("Tab");
    await editor.evaluate((el) => (el as HTMLElement).blur());
}

/**
 * Submits the comment box and returns the POST's status.
 *
 * The tab sends only what its own state holds, and it stores the editor's text when the editor fires
 * its blur. The editor can be re-created by a render of the tab after the text was typed, and the new
 * instance has not seen a blur yet, so a Submit then finds an empty state: the tab sends nothing and
 * logs "empty textbox, not adding comment". Each attempt therefore types the text into the editor that
 * is on the page now, moves focus to Submit (a real focus change, which fires the editor's blur), and
 * then clicks it, and it waits for the page's own answer: the POST, or that log line. Only an attempt
 * that ended in the log line is repeated, so no comment is sent twice.
 */
async function submitComment(page: Page, text: string): Promise<number> {
    let sent = 0;
    let refused = 0;
    const onRequest = (r: any) => {
        if (r.method() === "POST" && /\/comments\//.test(r.url())) sent += 1;
    };
    const onConsole = (m: any) => {
        if (/empty textbox, not adding comment/.test(m.text())) refused += 1;
    };
    page.on("request", onRequest);
    page.on("console", onConsole);
    try {
        const posted = page.waitForResponse(
            (r) => r.request().method() === "POST" && /\/comments\//.test(r.url()),
            { timeout: 60_000 }
        );
        const submit = page.getByTestId("submitButton");
        for (let attempt = 0; sent === 0; attempt++) {
            expect(attempt, "attempts before the tab sent the comment").toBeLessThan(5);
            const editor = page.locator(".jodit-wysiwyg:visible").first();
            if (attempt > 0 || (await editor.innerText()).trim() !== text) {
                await typeIntoEditor(page, editor, text);
            }
            await submit.focus();
            await expect(editor).not.toBeFocused();
            const before = refused;
            await submit.click();
            await expect.poll(() => sent > 0 || refused > before, { timeout: 15_000 }).toBe(true);
        }
        if (refused > 0) {
            // Evidence of the race this helper absorbs: the tab refused a submit before sending.
            test.info().annotations.push({
                type: "comment-submit-refused",
                description: String(refused),
            });
            console.log(`COMMENT_SUBMIT_REFUSED ${refused}`);
        }
        expect(sent, "one POST per submit").toBe(1);
        return (await posted).status();
    } finally {
        page.off("request", onRequest);
        page.off("console", onConsole);
    }
}

test.describe("Asset comments", () => {
    test("adds, edits and deletes a comment by the user who wrote it", async ({
        page,
        scratch,
    }) => {
        const errors = collectPageErrors(page);
        const assetId = await scratch.createAsset(`e2e-comments-${uniqueSuffix()}`, {
            files: [{ key: "note.txt", content: "comment target" }],
        });
        const first = `first comment ${uniqueSuffix()}`;
        const edited = `edited comment ${uniqueSuffix()}`;

        await openCommentsTab(page, scratch.databaseId, assetId);

        // Add.
        const editor = page.locator(".jodit-wysiwyg:visible").first();
        await typeIntoEditor(page, editor, first);
        expect(await submitComment(page, first), "POST comment").toBeLessThan(300);
        await expect(page.locator(".populateCommentsDiv").getByText(first)).toBeVisible({
            timeout: 30_000,
        });
        const stored = await listComments(scratch.api, scratch.databaseId, assetId);
        expect(stored).toHaveLength(1);
        expect(JSON.stringify(stored[0])).toContain(first);

        // Edit: the writer's own comment offers Edit and Delete.
        await page.locator(".commentActions").getByRole("button", { name: "Edit" }).click();
        const dialog = page.getByRole("dialog", { name: /^Edit / });
        await expect(dialog).toBeVisible();
        await typeIntoEditor(page, dialog.locator(".jodit-wysiwyg:visible"), edited);
        await dialog.getByRole("button", { name: "Save" }).click();
        await expect(dialog).toBeHidden({ timeout: 30_000 });
        await expect(page.locator(".populateCommentsDiv").getByText(edited)).toBeVisible({
            timeout: 30_000,
        });
        await expect(page.locator(".populateCommentsDiv").getByText(first)).toHaveCount(0);
        expect(
            JSON.stringify(await listComments(scratch.api, scratch.databaseId, assetId))
        ).toContain(edited);

        // Delete asks first; Cancel keeps the comment, Delete removes it.
        await page.locator(".commentActions").getByRole("button", { name: "Delete" }).click();
        const confirm = page.getByRole("dialog", { name: /^Delete / });
        await expect(confirm).toBeVisible();
        await confirm.getByRole("button", { name: "Cancel" }).click();
        await expect(confirm).toBeHidden();
        expect(await listComments(scratch.api, scratch.databaseId, assetId)).toHaveLength(1);
        await page.locator(".commentActions").getByRole("button", { name: "Delete" }).click();
        await page
            .getByRole("dialog", { name: /^Delete / })
            .getByRole("button", { name: "Delete" })
            .click();
        await expect(page.locator(".populateCommentsDiv").getByText(edited)).toHaveCount(0, {
            timeout: 30_000,
        });
        await expect
            .poll(
                async () => (await listComments(scratch.api, scratch.databaseId, assetId)).length,
                {
                    timeout: 30_000,
                }
            )
            .toBe(0);
        expect(errors, errors.join(" | ")).toHaveLength(0);
    });

    test("an empty comment is not sent", async ({ page, scratch }) => {
        const assetId = await scratch.createAsset(`e2e-comments-${uniqueSuffix()}`);
        await openCommentsTab(page, scratch.databaseId, assetId);
        const posts: string[] = [];
        page.on("request", (r) => {
            if (r.method() === "POST" && /\/comments\//.test(r.url())) posts.push(r.url());
        });
        await page.getByTestId("submitButton").click();
        await page.waitForTimeout(1500);
        expect(posts, "POST /comments for an empty box").toHaveLength(0);
        expect(await listComments(scratch.api, scratch.databaseId, assetId)).toHaveLength(0);
    });

    test("an archived asset's comments are read-only", async ({ page, scratch }) => {
        const assetId = await scratch.createAsset(`e2e-comments-${uniqueSuffix()}`, {
            files: [{ key: "note.txt", content: "comment target" }],
        });
        const body = `kept comment ${uniqueSuffix()}`;
        const added = await scratch.api.post(
            `/comments/database/${scratch.databaseId}/assets/${assetId}`,
            {
                assetVersionId: "1",
                commentBody: body,
            }
        );
        test.skip(added.status >= 400, `The API refused the seed comment (${added.status})`);
        const archived = await scratch.api.del(
            `/database/${scratch.databaseId}/assets/${assetId}/archiveAsset`,
            { confirmArchive: true, reason: "e2e archived comments" }
        );
        test.skip(archived.status >= 400, `The asset could not be archived (${archived.status})`);

        await page.goto(`/#/databases/${scratch.databaseId}/assets/${assetId}`, {
            waitUntil: "domcontentloaded",
        });
        await expect(page.getByText(/is archived/i).first()).toBeVisible({ timeout: 60_000 });
        await page
            .getByRole("tab", { name: /comments/i })
            .first()
            .click();
        await expect(page.locator(".populateCommentsDiv").getByText(body)).toBeVisible({
            timeout: 30_000,
        });
        await expect(page.getByTestId("submitButton")).toHaveCount(0);
        await expect(page.locator(".commentActions")).toHaveCount(0);

        // The API enforces it as well: a write to an archived asset is refused.
        const refused = await scratch.api.post(
            `/comments/database/${scratch.databaseId}/assets/${assetId}`,
            { assetVersionId: "1", commentBody: "must not be stored" }
        );
        expect(refused.status).toBeGreaterThanOrEqual(400);
    });
});

test.describe("Asset comments — limited role", () => {
    test("a limited role reads another user's comment without edit or delete, and the API refuses", async ({
        scratch,
        limited,
    }) => {
        test.skip(!limited, LIMITED_ROLE_SKIP);
        const assetId = await scratch.createAsset(`e2e-comments-${uniqueSuffix()}`);
        const body = `admin comment ${uniqueSuffix()}`;
        const path = `/comments/database/${scratch.databaseId}/assets/${assetId}`;
        expectOk(
            "seed comment",
            await scratch.api.post(path, { assetVersionId: "1", commentBody: body })
        );
        const [comment] = await listComments(scratch.api, scratch.databaseId, assetId);

        const page = limited!.page;
        await openCommentsTab(page, scratch.databaseId, assetId);
        await expect(page.locator(".populateCommentsDiv").getByText(body)).toBeVisible({
            timeout: 30_000,
        });
        // Edit and Delete belong to the comment's writer.
        await expect(page.locator(".commentActions")).toHaveCount(0);

        const added = await limited!.api.post(path, {
            assetVersionId: "1",
            commentBody: "must not be stored",
        });
        expect(added.status).toBe(403);
        const removed = await limited!.api.del(`${path}/${comment.commentId}`);
        expect(removed.status).toBe(403);
        const after = await listComments(scratch.api, scratch.databaseId, assetId);
        expect(after.map((c) => c.commentId)).toEqual([comment.commentId]);
    });
});
