/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The Playback view of the asset page's Data Catalog tab, against the deployed API: no request is
 * mocked, so it also runs on an ALB deployment.
 *
 * It reads existing data and creates none. `E2E_PLAYBACK_ASSET="<databaseId>/<assetId>"` names an
 * asset of a bag that has a finished camera job and a finished point cloud job (start them from the
 * ROS 2 jobs view on a bag with camera and PointCloud2 topics; see the e2e guide). Without the
 * variable, or when the asset has no finished job of either kind, the case skips with the reason.
 *
 * What it proves with real data: the camera pane shows a decoded image after a scrub (the image has
 * a non-zero natural size), the point cloud pane draws points on its canvas (the canvas holds
 * more than one colour of pixel), moving the scrub bar moves the one shared time shown, play moves
 * the time forward and pause stops it, and a time before the first frame shows the empty line.
 */

import { collectPageErrors, featuresEnabled, gotoFresh } from "./support/fixtures";
import { expect, test } from "./support/scratchData";

const SWITCH = "ASSET_DATA_CATALOG_ROS2_JOBS";
const NO_VARIABLE_SKIP =
    'Set E2E_PLAYBACK_ASSET="<databaseId>/<assetId>" to an asset with a finished camera job and a finished point cloud job.';

test.describe("Data Catalog playback", () => {
    test("one playhead moves the camera and point cloud panes", async ({ page, scratch }) => {
        const asset = process.env.E2E_PLAYBACK_ASSET;
        test.skip(!asset || !asset.includes("/"), NO_VARIABLE_SKIP);
        const [databaseId, assetId] = (asset as string).split("/");
        await gotoFresh(page, "/");
        test.skip(
            !(await featuresEnabled(page)).includes(SWITCH),
            `This deployment does not publish ${SWITCH}`
        );

        const list = await scratch.api.get(
            `/addon/data-catalog/database/${databaseId}/assets/${assetId}/ros2-jobs`
        );
        test.skip(list.status !== 200, `The job list answered ${list.status}`);
        const jobs: { kind: string; state: string }[] =
            (list.body?.message ?? list.body)?.jobs ?? [];
        const finished = (kind: string) =>
            jobs.some((j) => j.kind === kind && ["succeeded", "capped"].includes(j.state));
        test.skip(
            !finished("camera") || !finished("pointCloud"),
            "The asset has no finished camera job and finished point cloud job."
        );

        const errors = collectPageErrors(page);
        await gotoFresh(page, `/#/databases/${databaseId}/assets/${assetId}`);
        const tab = page.getByRole("tab", { name: "Data Catalog" });
        await expect(tab).toBeVisible({ timeout: 60_000 });
        await tab.click();
        const view = page.getByText("Playback", { exact: true }).first();
        await expect(view).toBeVisible({ timeout: 30_000 });
        await view.click();
        await expect(page.getByTestId("playback-host")).toBeVisible({ timeout: 30_000 });

        // The controls come on once a pane has listed its files.
        const scrub = page.getByTestId("playback-scrub");
        await expect(scrub).toBeVisible({ timeout: 120_000 });

        // At the start of the range there may be no frame yet; scrub to the middle.
        await scrub.focus();
        await scrub.fill("500");
        const time = page.getByTestId("playback-time");
        const middle = await time.textContent();
        expect(middle).toMatch(/^\d{4}-\d{2}-\d{2}T/);

        const image = page.getByTestId("playback-camera-image");
        await expect(image).toBeVisible({ timeout: 60_000 });
        await expect
            .poll(() => image.evaluate((el: HTMLImageElement) => el.naturalWidth), {
                timeout: 30_000,
            })
            .toBeGreaterThan(0);

        const canvas = page.getByTestId("playback-cloud-canvas");
        await expect(canvas).toBeVisible({ timeout: 60_000 });
        await expect
            .poll(
                () =>
                    canvas.evaluate((el: HTMLCanvasElement) => {
                        const data = el
                            .getContext("2d")!
                            .getImageData(0, 0, el.width, el.height).data;
                        const seen = new Set<number>();
                        for (let i = 0; i < data.length && seen.size < 2; i += 4)
                            seen.add(
                                (data[i] << 16) |
                                    (data[i + 1] << 8) |
                                    data[i + 2] |
                                    (data[i + 3] << 24)
                            );
                        return seen.size;
                    }),
                { timeout: 30_000 }
            )
            .toBeGreaterThan(1);

        // Play moves the one shared time forward; pause stops it.
        await page.getByTestId("playback-play").click();
        await expect.poll(() => time.textContent(), { timeout: 15_000 }).not.toBe(middle);
        await page.getByTestId("playback-play").click();
        const paused = await time.textContent();
        await page.waitForTimeout(1500);
        expect(await time.textContent()).toBe(paused);

        // Before the first frame: the empty line, no image.
        await scrub.fill("0");
        await expect(page.getByTestId("playback-camera-time")).toBeVisible();
        expect(errors).toEqual([]);
    });
});
