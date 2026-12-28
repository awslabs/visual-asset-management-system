/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * An upload started in the command line and finished in the browser (#1528).
 *
 * The CLI starts an upload session for a generated 700 MiB file in 8 MiB parts (large enough that
 * the upload is still running when the spec looks, even on a fast network), the spec stops
 * the CLI once the session is open on the server, and the Transfers page must list the session as
 * "Started on another device". Choosing the same file finishes it, and the file ends up in the asset.
 *
 * It skips with its reason unless every one of these is true, so it never fails on a clean deployment
 * or a fork: the deployment has upload sessions (`UPLOADSESSIONS`), `vamscli` is on the PATH, and the
 * opt-in variables `E2E_VAMSCLI_PROFILE` (a signed-in CLI profile of the same user as the browser
 * login), `E2E_REMOTE_DATABASE` and `E2E_REMOTE_ASSET` (an existing asset that user may add files to)
 * are set. Open sessions earlier runs left on that asset are cancelled first. The file is generated in
 * a temporary folder, uploaded under a name made unique for the run, and deleted from the asset and
 * the disk afterwards.
 */

import { execFile, spawn } from "child_process";
import * as fs from "fs";
import * as os from "os";
import * as path from "path";
import { promisify } from "util";
import { test, expect } from "@playwright/test";
import { gotoFresh, readFeaturesEnabled } from "./support/fixtures";

const run = promisify(execFile);
const PROFILE = process.env.E2E_VAMSCLI_PROFILE;
const DATABASE = process.env.E2E_REMOTE_DATABASE;
const ASSET = process.env.E2E_REMOTE_ASSET;

async function cli(...args: string[]): Promise<string> {
    const { stdout } = await run("vamscli", ["--profile", PROFILE!, ...args], {
        timeout: 120_000,
    });
    return stdout;
}

/** The user's upload sessions as the CLI lists them. */
async function sessions(): Promise<Array<Record<string, any>>> {
    const out = await cli("upload-session", "list", "--json-output");
    return JSON.parse(out.slice(out.indexOf("{"))).sessions ?? [];
}

async function hasCli(): Promise<boolean> {
    try {
        await run("vamscli", ["--version"], { timeout: 20_000 });
        return true;
    } catch {
        return false;
    }
}

test.describe("Upload started in the command line", () => {
    test.skip(
        !PROFILE || !DATABASE || !ASSET,
        "Set E2E_VAMSCLI_PROFILE, E2E_REMOTE_DATABASE and E2E_REMOTE_ASSET"
    );

    test("is listed as started on another device and finished in the browser", async ({ page }) => {
        test.setTimeout(240_000);
        test.skip(!(await hasCli()), "vamscli is not on the PATH");
        await gotoFresh(page, "/#/");
        const features = (await readFeaturesEnabled(page)) ?? [];
        test.skip(!features.includes("UPLOADSESSIONS"), "This deployment has no upload sessions");

        const name = `e2e-remote-${Date.now().toString(36)}.bin`;
        const dir = fs.mkdtempSync(path.join(os.tmpdir(), "vams-remote-"));
        const file = path.join(dir, name);
        fs.writeFileSync(file, Buffer.alloc(700 * 1024 * 1024, 7));
        let child: ReturnType<typeof spawn> | undefined;
        let uploadId: string | undefined;
        // Open sessions that earlier runs left on the asset would be listed on the Transfers page next to
        // this run's, so they are cancelled first (the asset is the one named for this spec). A session
        // is also listed before its files are registered, so only a new one that already declares the
        // file counts as this run's.
        for (const old of await sessions()) {
            if (old.assetId === ASSET && old.status === "OPEN") {
                await cli("upload-session", "cancel", old.uploadId).catch(() => undefined);
            }
        }
        const before = new Set((await sessions()).map((s) => s.uploadId));
        try {
            child = spawn(
                "vamscli",
                [
                    "--profile",
                    PROFILE!,
                    "file",
                    "upload",
                    "-d",
                    DATABASE!,
                    "-a",
                    ASSET!,
                    "--part-size",
                    "8MiB",
                    "--slow-network",
                    file,
                ],
                { stdio: "ignore" }
            );
            // Wait until the server holds an open session for the asset, then stop the CLI mid-upload.
            await expect
                .poll(
                    async () => {
                        const mine = (await sessions()).find(
                            (s) =>
                                s.assetId === ASSET &&
                                s.status === "OPEN" &&
                                s.fileCount >= 1 &&
                                !before.has(s.uploadId)
                        );
                        uploadId = mine?.uploadId;
                        return Boolean(mine);
                    },
                    { timeout: 90_000, intervals: [500] }
                )
                .toBe(true);
            child.kill("SIGKILL");

            await gotoFresh(page, "/#/transfers");
            const row = page
                .locator('[data-testid="transfer-row"][data-transfer-state="needsFiles"]')
                .filter({ hasText: ASSET! });
            await expect(row.first()).toContainText("Started on another device", {
                timeout: 30_000,
            });
            const chooser = page.waitForEvent("filechooser");
            await row.first().getByRole("button", { name: "Choose files to continue" }).click();
            await (await chooser).setFiles(file);
            await expect(
                page.getByTestId("transfer-row").filter({ hasText: ASSET! }).first()
            ).toContainText("Complete", { timeout: 120_000 });
        } finally {
            child?.kill("SIGKILL");
            if (uploadId) await cli("upload-session", "cancel", uploadId).catch(() => undefined);
            await cli(
                "file",
                "delete",
                "-d",
                DATABASE!,
                "-a",
                ASSET!,
                "-p",
                `/${name}`,
                "--confirm"
            ).catch(() => undefined);
            fs.rmSync(dir, { recursive: true, force: true });
        }
    });
});
