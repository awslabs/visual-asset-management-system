/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Folder download with streaming Range requests that resume after a dropped connection (#2938, part
 * of #1528).
 *
 * A headless run cannot drive the browser's folder picker, so the case stands in for it from the page:
 * an init script replaces `window.showDirectoryPicker` with a function that returns a directory handle from the
 * origin private file system (a real FileSystemDirectoryHandle, writable without a prompt). The case
 * then reads the written file back from that folder.
 *
 * The case creates its own small scratch asset (text it writes itself, no file from outside the repo) and
 * removes it afterwards. It needs Chromium (File System Access API); it skips with that reason in other
 * engines. It also skips when the bucket does not allow Range and If-Match from the web origin (an
 * imported bucket): the page then keeps the whole-file download, which the skip names. Opt-in variables:
 * none.
 *
 * What it proves: the download shows in the transfer panel and in the Transfers page's Downloads segment,
 * the object request carries a Range header, the first connection is cut after the
 * response starts, the page resumes with Range from the received offset plus If-Match, and the written
 * file equals the stored bytes.
 */

import {
    gotoFresh,
    openFileManager,
    readFeaturesEnabled,
    selectTreePath,
} from "./support/fixtures";
import { expect, test, uniqueSuffix } from "./support/scratchData";

const FOLDER = "e2e-range-target";

test.beforeEach(async ({ page, browserName }) => {
    test.skip(browserName !== "chromium", "The File System Access API is Chromium only");
    // Installed before the first navigation: an init script added after the page loaded only applies to
    // the next navigation, so the real folder picker (which a headless run cannot answer) would be used.
    await page.addInitScript((folder: string) => {
        (window as any).showDirectoryPicker = async () => {
            const root = await navigator.storage.getDirectory();
            return root.getDirectoryHandle(folder, { create: true });
        };
    }, FOLDER);
    await gotoFresh(page, "/#/");
    const features = (await readFeaturesEnabled(page)) ?? [];
    test.skip(
        !features.includes("UPLOADSESSIONS"),
        "This deployment has no upload sessions, which the case uses to create its asset"
    );
});

test("a dropped connection resumes with Range and If-Match and the file is intact", async ({
    page,
    scratch,
}) => {
    // Large enough that the cut lands mid-body; still small for a scratch file.
    const content = `range-resume ${uniqueSuffix()}\n`.repeat(40000);
    // Created through an upload session: the legacy two-step upload of `createAsset` leaves a file
    // whose stored version S3 answers NoSuchVersion for (seen on a live stack; the cause was not isolated), so the
    // download could not run on that fixture. The session path is the one the web queue and the CLI use.
    const id = await scratch.createAssetViaSession(`e2e-range-${uniqueSuffix()}`, {
        files: [{ key: "folder/range-me.txt", content }],
    });

    const rangeHeaders: Array<{ range?: string; ifMatch?: string }> = [];
    let cut = false;
    await page.route(/https:\/\/[^/]*s3[^/]*\/.*range-me\.txt/, async (route) => {
        const headers = route.request().headers();
        if (route.request().method() !== "GET" || !headers["range"]) {
            await route.continue();
            return;
        }
        rangeHeaders.push({ range: headers["range"], ifMatch: headers["if-match"] });
        // The CORS probe (a one-byte request with an If-Match no object has) passes through.
        if (headers["range"] === "bytes=0-0") {
            await route.continue();
            return;
        }
        if (!cut && headers["range"] === "bytes=0-") {
            cut = true;
            const real = await route.fetch();
            const body = await real.body();
            const half = Math.floor(body.length / 2);
            // Serve half of the body with the full Content-Range, then end the stream short.
            await route.fulfill({
                status: 206,
                headers: real.headers(),
                body: body.subarray(0, half),
            });
            return;
        }
        await route.continue();
    });

    await openFileManager(page, scratch.databaseId, id);
    await selectTreePath(page, "folder");
    await page.getByRole("button", { name: "Export" }).click();
    await page.getByRole("menuitem", { name: "Download Folder" }).click();
    await page.getByRole("button", { name: /Start Download|Restart Download/ }).click();

    await expect(page.getByText("Completed").first()).toBeVisible({ timeout: 60_000 });

    // The probe was readable, so the bucket allows both headers from this origin.
    test.skip(
        !rangeHeaders.some((h) => h.range === "bytes=0-0"),
        "The page did not use the Range download here (the bucket refused Range or If-Match)"
    );
    expect(rangeHeaders.some((h) => h.range === "bytes=0-")).toBe(true);
    // A short body counts as a drop: the page asks for the rest with the offset and the ETag.
    const resumed = rangeHeaders.find((h) => /^bytes=[1-9]\d*-$/.test(h.range ?? ""));
    expect(resumed?.ifMatch).toBeTruthy();

    // The download is an item in the transfer queue: the top-bar panel lists it as complete, and so
    // does the Downloads segment of the Transfers page.
    await page.getByRole("button", { name: /^Transfers/ }).click();
    const panelRow = page.getByTestId("transfer-panel").getByTestId("download-row");
    await expect(panelRow).toHaveCount(1);
    await expect(panelRow).toHaveAttribute("data-download-state", "succeeded");
    await expect(panelRow).toContainText("range-me.txt");
    await page.keyboard.press("Escape");

    // A hash change keeps the page session, so the in-memory queue and its row stay.
    await page.evaluate(() => {
        window.location.hash = "#/transfers";
    });
    await page.getByRole("tab", { name: "Downloads" }).click();
    const pageRow = page.getByTestId("download-row");
    await expect(pageRow).toHaveCount(1);
    await expect(pageRow).toHaveAttribute("data-download-state", "succeeded");
    await expect(page.getByText(/shows as Interrupted/)).toBeVisible();

    const written = await page.evaluate(async (folder: string) => {
        const root = await navigator.storage.getDirectory();
        const dir = await root.getDirectoryHandle(folder);
        const handle = await dir.getFileHandle("range-me.txt").catch(async () => {
            const sub = await dir.getDirectoryHandle("folder");
            return sub.getFileHandle("range-me.txt");
        });
        return (await handle.getFile()).text();
    }, FOLDER);
    expect(written).toBe(content);

    await page.evaluate(async (folder: string) => {
        const root = await navigator.storage.getDirectory();
        await root.removeEntry(folder, { recursive: true }).catch(() => undefined);
    }, FOLDER);
});
