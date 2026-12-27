/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * An upload started in the command line and finished in the browser (#1528).
 *
 * The CLI starts an upload session for a generated 12 MiB file with a small part size, the spec stops
 * the CLI once the session is open on the server, and the Transfers page must list the session as
 * "Started on another device". Choosing the same file finishes it, and the file ends up in the asset.
 *
 * It skips with its reason unless every one of these is true, so it never fails on a clean deployment
 * or a fork: the deployment has upload sessions (`UPLOADSESSIONS`), `vamscli` is on the PATH, and the
 * opt-in variables `E2E_VAMSCLI_PROFILE` (a signed-in CLI profile of the same user as the browser
 * login), `E2E_REMOTE_DATABASE` and `E2E_REMOTE_ASSET` (an existing asset that user may add files to)
 * are set. The file is generated in a temporary folder, uploaded under a name made unique for the run,
 * and deleted from the asset and the disk afterwards.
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
        fs.writeFileSync(file, Buffer.alloc(12 * 1024 * 1024, 7));
        let child: ReturnType<typeof spawn> | undefined;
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
                    "5MiB",
                    "--slow-network",
                    file,
                ],
                { stdio: "ignore" }
            );
            // Wait until the server holds an open session for the asset, then stop the CLI mid-upload.
            await expect
                .poll(
                    async () => {
                        const out = await cli("upload-session", "list", "--json-output");
                        return out.includes(ASSET!) && out.includes("OPEN");
                    },
                    { timeout: 90_000, intervals: [2_000] }
                )
                .toBe(true);
            child.kill("SIGKILL");

            await gotoFresh(page, "/#/transfers");
            const row = page.locator(
                '[data-testid="transfer-row"][data-transfer-state="needsFiles"]'
            );
            await expect(row.first()).toContainText("Started on another device", {
                timeout: 30_000,
            });
            const chooser = page.waitForEvent("filechooser");
            await row.first().getByRole("button", { name: "Choose files to continue" }).click();
            await (await chooser).setFiles(file);
            await expect(page.getByTestId("transfer-row").first()).toContainText("Complete", {
                timeout: 120_000,
            });
        } finally {
            child?.kill("SIGKILL");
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
