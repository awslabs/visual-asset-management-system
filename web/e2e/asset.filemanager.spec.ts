/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * File Manager actions on an asset's files: rename, copy, move, delete (archive), download and file
 * versions, each driven through the page and confirmed against the API's file listing.
 *
 * Every case works on files it uploads itself into a scratch database (`support/scratchData.ts`), so it
 * needs no seed data and removes everything afterwards. A role that may not create databases skips with
 * the reason. Menu items follow the role: the cases read the role's allowed routes from the API (the list
 * the app itself reads) and expect an item enabled exactly when the API lists the route behind it.
 *
 * Users: the scratch data is created and removed as the suite's signed-in user (`E2E_USERNAME` /
 * `E2E_PASSWORD`, an admin). The limited-role case signs in a second user from
 * `E2E_READONLY_USERNAME` / `E2E_READONLY_PASSWORD` (for example one with the shipped `basicReadOnly`
 * role) in its own browser context, checks the page as that user and that the API refuses its writes,
 * and skips with the reason without the variables. A scratch leftover fails the test.
 */

import {
    allowedApiRoutes,
    collectPageErrors,
    openFileManager,
    routeAllowed,
    selectTreePath,
    treeNode,
} from "./support/fixtures";
import { expect, itemsOf, LIMITED_ROLE_SKIP, test, uniqueSuffix } from "./support/scratchData";

async function liveKeys(api: any, databaseId: string, assetId: string): Promise<string[]> {
    const res = await api.get(`/database/${databaseId}/assets/${assetId}/listFiles?basic=true`);
    expect(res.status).toBeLessThan(400);
    return itemsOf(res.body)
        .filter((f: any) => !f.isFolder && !f.isArchived)
        .map((f: any) => String(f.relativePath).replace(/^\//, ""));
}

async function chooseFileOperation(page: any, item: string): Promise<boolean> {
    await page.getByRole("button", { name: "File Operations" }).click();
    const entry = page.getByRole("menuitem", { name: item });
    if ((await entry.getAttribute("aria-disabled")) === "true") {
        await page.keyboard.press("Escape");
        return false;
    }
    await entry.click();
    return true;
}

/** The `File Operations` items a role may use, from its allowed routes. */
async function mayUse(page: any) {
    const routes = await allowedApiRoutes(page);
    test.skip(!routes, "The role's allowed routes could not be read");
    const r = routes!;
    return {
        move: routeAllowed(r, "POST", "/database/{databaseId}/assets/{assetId}/moveFile"),
        copy: routeAllowed(r, "POST", "/database/{databaseId}/assets/{assetId}/copyFile"),
        archive: routeAllowed(r, "DELETE", "/database/{databaseId}/assets/{assetId}/archiveFile"),
    };
}

test.describe("File Manager actions", () => {
    test("renames a file", async ({ page, scratch }) => {
        const errors = collectPageErrors(page);
        const may = await mayUse(page);
        const id = await scratch.createAsset(`e2e-fm-${uniqueSuffix()}`, {
            files: [{ key: "old-name.txt", content: "rename me" }],
        });
        await openFileManager(page, scratch.databaseId, id);
        await selectTreePath(page, "old-name.txt");

        const opened = await chooseFileOperation(page, "Rename File");
        expect(opened, "Rename File enabled exactly when the role may call moveFile").toBe(
            may.move
        );
        test.skip(!opened, "This role may not rename files; the item is disabled");

        const dialog = page.getByRole("dialog", { name: "Rename File" });
        await expect(dialog).toBeVisible();
        await dialog.getByLabel("New filename").fill("new-name.txt");
        await dialog.getByRole("button", { name: "Rename", exact: true }).click();
        await expect(dialog).toBeHidden({ timeout: 60_000 });
        await expect(treeNode(page, "new-name.txt")).toBeVisible({ timeout: 30_000 });
        await expect(treeNode(page, "old-name.txt")).toHaveCount(0);
        const keys = await liveKeys(scratch.api, scratch.databaseId, id);
        expect(keys).toContain("new-name.txt");
        expect(keys).not.toContain("old-name.txt");
        expect(errors, errors.join(" | ")).toHaveLength(0);
    });

    test("an empty or unchanged name is not sent", async ({ page, scratch }) => {
        const may = await mayUse(page);
        test.skip(!may.move, "This role may not rename files");
        const id = await scratch.createAsset(`e2e-fm-${uniqueSuffix()}`, {
            files: [{ key: "same.txt", content: "x" }],
        });
        await openFileManager(page, scratch.databaseId, id);
        await selectTreePath(page, "same.txt");
        await chooseFileOperation(page, "Rename File");
        const dialog = page.getByRole("dialog", { name: "Rename File" });
        const moves: string[] = [];
        page.on("request", (r) => {
            if (/\/moveFile$/.test(r.url())) moves.push(r.url());
        });
        await dialog.getByLabel("New filename").fill("");
        await dialog.getByRole("button", { name: "Rename", exact: true }).click();
        await expect(dialog).toBeVisible();
        await dialog.getByLabel("New filename").fill("same.txt");
        await dialog.getByRole("button", { name: "Rename", exact: true }).click();
        await page.waitForTimeout(1000);
        expect(moves, "moveFile for an empty or unchanged name").toHaveLength(0);
        await dialog.getByRole("button", { name: "Cancel" }).click();
        expect(await liveKeys(scratch.api, scratch.databaseId, id)).toEqual(["same.txt"]);
    });

    test("copies a file into a folder and keeps the original", async ({ page, scratch }) => {
        const may = await mayUse(page);
        const id = await scratch.createAsset(`e2e-fm-${uniqueSuffix()}`, {
            files: [{ key: "copy-me.txt", content: "copy me" }],
        });
        const folder = await scratch.api.post(
            `/database/${scratch.databaseId}/assets/${id}/createFolder`,
            { relativeKey: "target/" }
        );
        test.skip(folder.status >= 400, `A folder could not be created (${folder.status})`);
        await openFileManager(page, scratch.databaseId, id);
        await selectTreePath(page, "copy-me.txt");

        const opened = await chooseFileOperation(page, "Move/Copy File");
        expect(opened, "Move/Copy enabled exactly when the role may move or copy").toBe(
            may.move || may.copy
        );
        test.skip(!opened || !may.copy, "This role may not copy files");

        const dialog = page.getByRole("dialog", { name: /(Move|Copy) Files/ });
        await expect(dialog).toBeVisible();
        await dialog.getByText("Copy", { exact: true }).click();
        await expect(page.getByRole("dialog", { name: "Copy Files" })).toBeVisible();
        await page
            .getByRole("dialog", { name: "Copy Files" })
            .getByText("target", { exact: true })
            .click();
        await page.getByRole("button", { name: "Copy 1 File" }).click();
        await expect
            .poll(async () => liveKeys(scratch.api, scratch.databaseId, id), { timeout: 60_000 })
            .toContain("target/copy-me.txt");
        await page.keyboard.press("Escape");

        const keys = await liveKeys(scratch.api, scratch.databaseId, id);
        expect(keys).toContain("copy-me.txt");
        expect(keys).toContain("target/copy-me.txt");
    });

    test("moves a file into a folder and archives the original", async ({ page, scratch }) => {
        const may = await mayUse(page);
        test.skip(!may.move, "This role may not move files");
        const id = await scratch.createAsset(`e2e-fm-${uniqueSuffix()}`, {
            files: [{ key: "move-me.txt", content: "move me" }],
        });
        const folder = await scratch.api.post(
            `/database/${scratch.databaseId}/assets/${id}/createFolder`,
            { relativeKey: "dest/" }
        );
        test.skip(folder.status >= 400, `A folder could not be created (${folder.status})`);
        await openFileManager(page, scratch.databaseId, id);
        await selectTreePath(page, "move-me.txt");
        await chooseFileOperation(page, "Move/Copy File");
        const dialog = page.getByRole("dialog", { name: "Move Files" });
        await expect(dialog).toBeVisible();
        await dialog.getByText("dest", { exact: true }).click();
        await dialog.getByRole("button", { name: "Move 1 File" }).click();
        await expect
            .poll(async () => liveKeys(scratch.api, scratch.databaseId, id), { timeout: 60_000 })
            .toContain("dest/move-me.txt");
        await page.keyboard.press("Escape");

        const keys = await liveKeys(scratch.api, scratch.databaseId, id);
        expect(keys).toContain("dest/move-me.txt");
        expect(keys).not.toContain("move-me.txt");
    });

    test("deleting a file archives it, and the file leaves the tree", async ({ page, scratch }) => {
        const may = await mayUse(page);
        const id = await scratch.createAsset(`e2e-fm-${uniqueSuffix()}`, {
            files: [
                { key: "delete-me.txt", content: "delete me" },
                { key: "stay.txt", content: "stay" },
            ],
        });
        await openFileManager(page, scratch.databaseId, id);
        await selectTreePath(page, "delete-me.txt");
        const opened = await chooseFileOperation(page, "Delete File");
        const mayDelete =
            may.archive ||
            routeAllowed(
                (await allowedApiRoutes(page))!,
                "DELETE",
                "/database/{databaseId}/assets/{assetId}/deleteFile"
            );
        expect(opened, "Delete File enabled exactly when the role may archive or delete").toBe(
            mayDelete
        );
        test.skip(!opened, "This role may not delete files");

        const dialog = page.getByRole("dialog", { name: /Archive File|Permanently Delete File/ });
        await expect(dialog).toBeVisible();
        // Cancel keeps the file.
        await dialog.getByRole("button", { name: "Cancel" }).click();
        await expect(dialog).toBeHidden();
        expect(await liveKeys(scratch.api, scratch.databaseId, id)).toContain("delete-me.txt");

        await chooseFileOperation(page, "Delete File");
        const again = page.getByRole("dialog", { name: /Archive File|Permanently Delete File/ });
        const archive = again.getByRole("button", { name: /^(Archive|Delete)$/ });
        await archive.click();
        await expect(again).toBeHidden({ timeout: 60_000 });
        await expect(treeNode(page, "delete-me.txt")).toHaveCount(0, { timeout: 30_000 });
        await expect(treeNode(page, "stay.txt")).toBeVisible();
        const keys = await liveKeys(scratch.api, scratch.databaseId, id);
        expect(keys).not.toContain("delete-me.txt");
        expect(keys).toContain("stay.txt");
    });

    test("downloads a file: the page asks for a link and the link serves the stored bytes", async ({
        page,
        scratch,
    }) => {
        const content = `download me ${uniqueSuffix()}`;
        const id = await scratch.createAsset(`e2e-fm-${uniqueSuffix()}`, {
            files: [{ key: "download-me.txt", content }],
        });
        await openFileManager(page, scratch.databaseId, id);
        await selectTreePath(page, "download-me.txt");
        const exportMenu = page.getByRole("button", { name: "Export" });
        await expect(exportMenu).toBeVisible();
        await exportMenu.click();
        const downloadItem = page.getByRole("menuitem", { name: "Download File" });
        const asked = page.waitForResponse(
            (r: any) =>
                r.request().method() === "POST" &&
                new RegExp(`/assets/${id}/download$`).test(new URL(r.url()).pathname)
        );
        await downloadItem.click();
        const response = await asked;
        expect(response.status()).toBe(200);
        const body = await response.json();
        const link = body?.downloadUrl ?? body?.message?.downloadUrl;
        expect(String(link)).toMatch(/^https:\/\//);
        const served = await page.request.get(String(link));
        expect(served.status()).toBe(200);
        expect(await served.text()).toBe(content);
    });

    test("lists each version of a file", async ({ page, scratch }) => {
        const id = await scratch.createAsset(`e2e-fm-${uniqueSuffix()}`, {
            files: [{ key: "versioned.txt", content: "version one" }],
        });
        await scratch.uploadFile(id, { key: "versioned.txt", content: "version two" });
        await openFileManager(page, scratch.databaseId, id);
        await selectTreePath(page, "versioned.txt");
        await page.getByText("(versions)").click();
        const dialog = page.getByRole("dialog", { name: "File Versions - versioned.txt" });
        await expect(dialog).toBeVisible();
        await expect
            .poll(async () => await dialog.getByRole("row").count(), { timeout: 30_000 })
            .toBeGreaterThanOrEqual(3); // header + two versions
        await dialog.getByRole("button", { name: "Close" }).click();
        await expect(dialog).toBeHidden();
    });
});

test.describe("File Manager actions — limited role", () => {
    test("a limited role may download but not rename, move or delete, and the API refuses", async ({
        scratch,
        limited,
    }) => {
        test.skip(!limited, LIMITED_ROLE_SKIP);
        const r = limited!.routes;
        const base = "/database/{databaseId}/assets/{assetId}";
        test.skip(
            routeAllowed(r, "POST", `${base}/moveFile`) ||
                routeAllowed(r, "DELETE", `${base}/archiveFile`),
            "The limited role may move or delete files, so there is no denial to check"
        );
        const content = `limited ${uniqueSuffix()}`;
        const id = await scratch.createAsset(`e2e-fm-${uniqueSuffix()}`, {
            files: [{ key: "kept.txt", content }],
        });
        const page = limited!.page;
        await openFileManager(page, scratch.databaseId, id);
        await selectTreePath(page, "kept.txt");

        // Each write item is offered greyed, with the reason, never enabled.
        await page.getByRole("button", { name: "File Operations" }).click();
        for (const item of ["Rename File", "Move/Copy File", "Delete File"]) {
            await expect(page.getByRole("menuitem", { name: item })).toHaveAttribute(
                "aria-disabled",
                "true"
            );
        }
        await page.keyboard.press("Escape");

        // Download is a read: when the role may call it, the link serves the bytes.
        if (routeAllowed(r, "POST", `${base}/download`)) {
            await page.getByRole("button", { name: "Export" }).click();
            const asked = page.waitForResponse(
                (res: any) =>
                    res.request().method() === "POST" &&
                    new RegExp(`/assets/${id}/download$`).test(new URL(res.url()).pathname)
            );
            await page.getByRole("menuitem", { name: "Download File" }).click();
            const body = await (await asked).json();
            const link = body?.downloadUrl ?? body?.message?.downloadUrl;
            expect(await (await page.request.get(String(link))).text()).toBe(content);
        }

        // The API refuses the writes, and the file is where it was.
        const move = await limited!.api.post(
            `/database/${scratch.databaseId}/assets/${id}/moveFile`,
            { sourcePath: "/kept.txt", destinationPath: "/moved.txt" }
        );
        expect(move.status).toBe(403);
        const archive = await limited!.api.del(
            `/database/${scratch.databaseId}/assets/${id}/archiveFile`,
            { filePath: "/kept.txt" }
        );
        expect(archive.status).toBe(403);
        expect(await liveKeys(scratch.api, scratch.databaseId, id)).toEqual(["kept.txt"]);
    });
});
