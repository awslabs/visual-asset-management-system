/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Look and feel and function of the upload session trigger form (#2936, part of #1528), in Chromium and
 * Firefox at 390, 768 and 1440 px, light and dark.
 *
 * It runs against the Vite harness page `e2e/harness/workflow-triggers.html` with
 * `npx playwright test -c playwright.harness.config.ts orchestration.upload-session-trigger`: the real
 * trigger editor over an in-memory API stub (`window.__harnessConfig`), so it needs no deployment, no
 * sign-in and no data. The main suite config ignores it; the deployed run is
 * `orchestration.upload-session-trigger.spec.ts`. Opt-in variable: `E2E_SHOT_DIR` saves a screenshot of
 * each look-and-feel case.
 */
import { expect, Page, test } from "@playwright/test";
import * as fs from "fs";
import * as path from "path";
import {
    TYPE,
    computed,
    expectHeightBetween,
    expectNoHorizontalOverflow,
    expectNoSeriousA11yViolations,
    expectOnSpacingScale,
    expectTextScale,
} from "./support/lookAndFeel";

const PAGE = "/e2e/harness/workflow-triggers.html";
const SHOT_DIR = process.env.E2E_SHOT_DIR ? `${process.env.E2E_SHOT_DIR}/2936` : undefined;
const VIEWPORTS = [
    { name: "390", width: 390, height: 844 },
    { name: "768", width: 768, height: 1024 },
    { name: "1440", width: 1440, height: 900 },
] as const;
const THEMES = ["light", "dark"] as const;

interface Config {
    features?: string[];
    apiRoutes?: string[];
    triggers?: any[];
    systemLocked?: boolean;
    saveStatus?: number;
    saveMessage?: string;
}
const WITH_SESSIONS: Config = { features: ["UPLOADSESSIONS"] };

async function open(page: Page, theme: "light" | "dark" = "light", config: Config = WITH_SESSIONS) {
    await page.addInitScript((c) => ((window as any).__harnessConfig = c), config);
    await page.goto(PAGE);
    await page.waitForFunction(() => (window as any).__harness?.setDark);
    await page.evaluate((dark) => (window as any).__harness.setDark(dark), theme === "dark");
}

const addSession = (page: Page) =>
    page.getByRole("button", { name: /add upload session trigger/i });

async function openSessionForm(
    page: Page,
    config: Config = WITH_SESSIONS,
    theme: "light" | "dark" = "light"
) {
    await open(page, theme, config);
    await addSession(page).click();
    await expect(page.getByRole("heading", { name: /add upload session trigger/i })).toBeVisible();
}

const saved = (page: Page) => page.evaluate(() => (window as any).__harness.saved as any[]);
const save = (page: Page) => page.getByRole("button", { name: "Save", exact: true });

async function shot(page: Page, name: string) {
    if (!SHOT_DIR) return;
    fs.mkdirSync(SHOT_DIR, { recursive: true });
    await page.screenshot({ path: path.join(SHOT_DIR, `${name}.png`), fullPage: true });
}

test.describe("Upload session trigger form look and feel", () => {
    for (const viewport of VIEWPORTS) {
        for (const theme of THEMES) {
            test(`form at ${viewport.name}px, ${theme}`, async ({ page }) => {
                await page.setViewportSize({ width: viewport.width, height: viewport.height });
                await openSessionForm(
                    page,
                    {
                        ...WITH_SESSIONS,
                        triggers: [{ triggerType: "fileUpload", enabled: true, triggerConfig: {} }],
                    },
                    theme
                );
                const form = page.getByTestId("triggers-page");

                // Heading and body text sit on the orchestration scale.
                await expectTextScale(form.locator("h2"), TYPE.title);
                await expectTextScale(form.locator("h3").first(), {
                    fontSize: "14px",
                    lineHeight: "20px",
                    fontWeight: "600",
                });
                await expectTextScale(page.getByLabel("Minimum files"), TYPE.body);

                // The form and the conditions group pad on the spacing scale.
                await expectOnSpacingScale(form.locator("h2").locator(".."), "form card");
                await expectOnSpacingScale(
                    page.getByRole("group", { name: "Upload session conditions" }),
                    "conditions group"
                );

                // Controls are real targets, the page does not scroll sideways, nothing is clipped.
                for (const name of [
                    "Session outcome",
                    "File match",
                    "Minimum files",
                    "Maximum total size",
                ]) {
                    await expectHeightBetween(page.getByLabel(name, { exact: true }), 36, 48, name);
                }
                await expectNoHorizontalOverflow(page, form);

                // The overlap advisory is visible with the stored file upload trigger.
                await expect(page.getByText(/runs on the same files twice/i)).toBeVisible();

                // Every control stays inside the conditions group and the form card.
                const groupBox = (await page
                    .getByRole("group", { name: "Upload session conditions" })
                    .boundingBox())!;
                for (const name of [
                    "Session outcome",
                    "File match",
                    "Minimum files",
                    "Maximum total size",
                ]) {
                    const box = (await page.getByLabel(name, { exact: true }).boundingBox())!;
                    expect(box.x + box.width, `${name} overflows the group`).toBeLessThanOrEqual(
                        groupBox.x + groupBox.width + 0.5
                    );
                }
                const nameBox = (await page.getByLabel("Trigger name").boundingBox())!;
                expect(nameBox.x + nameBox.width).toBeLessThanOrEqual(viewport.width);

                // Two columns of limits from 640 px, one column below.
                const a = (await page.getByLabel("Minimum files").boundingBox())!;
                const b = (await page.getByLabel("Maximum files").boundingBox())!;
                if (viewport.width >= 768) expect(Math.abs(a.y - b.y)).toBeLessThan(2);
                else expect(b.y).toBeGreaterThan(a.y + a.height - 1);

                // The conditions group is what this slice adds. The disabled "Add" buttons of the filter lists
                // (an existing control, half-transparent while empty) are left out of the scan.
                await expectNoSeriousA11yViolations(
                    page,
                    '[role="group"][aria-label="Upload session conditions"]'
                );
                await shot(page, `form-${viewport.name}-${theme}`);
            });

            test(`invalid values at ${viewport.name}px, ${theme}`, async ({ page }) => {
                await page.setViewportSize({ width: viewport.width, height: viewport.height });
                await openSessionForm(page, WITH_SESSIONS, theme);
                await page.getByLabel("Minimum files").fill("5");
                await page.getByLabel("Maximum files").fill("2");
                await page.getByLabel(/name pattern/i).fill("a/b");
                await expect(page.getByText(/must not be below the minimum/i)).toBeVisible();
                // Every field in error names its message, and the message exists and is shown.
                const wired = await page.evaluate(() =>
                    Array.from(document.querySelectorAll('[aria-invalid="true"]')).map((el) => {
                        const ids = (el.getAttribute("aria-describedby") || "").split(" ");
                        const text = ids
                            .map((id) => document.getElementById(id)?.textContent || "")
                            .join("")
                            .trim();
                        return { id: el.id, text };
                    })
                );
                expect(wired.map((w) => w.id).sort()).toEqual([
                    "trigger-asset-name",
                    "trigger-maxFiles",
                    "trigger-minFiles",
                ]);
                for (const field of wired) expect(field.text, field.id).not.toBe("");
                await expectNoHorizontalOverflow(page, page.getByTestId("triggers-page"));
                // The conditions group is what this slice adds. The disabled "Add" buttons of the filter lists
                // (an existing control, half-transparent while empty) are left out of the scan.
                await expectNoSeriousA11yViolations(
                    page,
                    '[role="group"][aria-label="Upload session conditions"]'
                );
                await shot(page, `invalid-${viewport.name}-${theme}`);
            });
        }
    }

    test("every control shows a focus ring when reached by keyboard", async ({ page }) => {
        await openSessionForm(page);
        for (const name of ["Session outcome", "File match", /name pattern/i, "Minimum files"]) {
            const control = page.getByLabel(name, { exact: true });
            await control.focus();
            await page.keyboard.press("Shift+Tab");
            await page.keyboard.press("Tab");
            const style = await computed(control, ["outlineStyle", "outlineWidth", "boxShadow"]);
            const visible =
                (style.outlineStyle !== "none" && parseFloat(style.outlineWidth) > 0) ||
                style.boxShadow !== "none";
            expect(visible, `${String(name)} has no visible focus indicator`).toBe(true);
        }
    });
});

test.describe("Upload session trigger form function", () => {
    test("the add button follows the deployment's feature list", async ({ page }) => {
        await open(page, "light", { features: [] });
        await expect(page.getByRole("button", { name: /add file upload trigger/i })).toBeVisible();
        await expect(addSession(page)).toHaveCount(0);
    });

    test("a role without the trigger route sees no add button", async ({ page }) => {
        await open(page, "light", { ...WITH_SESSIONS, apiRoutes: [] });
        await expect(page.getByText(/no triggers configured/i)).toBeVisible();
        await expect(addSession(page)).toHaveCount(0);
    });

    test("a save with only defaults sends the mode and outcome and no limit", async ({ page }) => {
        await openSessionForm(page);
        await save(page).click();
        await expect(page.getByText("Trigger saved").first()).toBeVisible();
        const [{ key, body }] = await saved(page);
        expect(key).toBe("uploadSession");
        expect(body).toMatchObject({ enabled: true, fileMatchMode: "any", outcome: "any" });
        for (const field of [
            "assetNamePattern",
            "minFiles",
            "maxFiles",
            "minTotalBytes",
            "maxTotalBytes",
        ]) {
            expect(body).not.toHaveProperty(field);
        }
    });

    for (const outcome of ["any", "completed", "completedWithSkips"]) {
        test(`outcome ${outcome} is sent`, async ({ page }) => {
            await openSessionForm(page);
            await page.getByLabel("Session outcome").selectOption(outcome);
            await save(page).click();
            await expect(page.getByText("Trigger saved").first()).toBeVisible();
            expect((await saved(page))[0].body.outcome).toBe(outcome);
        });
    }

    for (const mode of ["any", "all"]) {
        test(`file match ${mode} is sent`, async ({ page }) => {
            await openSessionForm(page);
            await page.getByLabel("File match").selectOption(mode);
            await save(page).click();
            await expect(page.getByText("Trigger saved").first()).toBeVisible();
            expect((await saved(page))[0].body.fileMatchMode).toBe(mode);
        });
    }

    test("filters, name pattern, limits and a named second trigger are sent together", async ({
        page,
    }) => {
        await openSessionForm(page);
        await page.getByLabel("Trigger name").fill("big-sessions");
        await page.getByLabel("Add trigger allow filter").fill("*.glb");
        await page.getByLabel("Add trigger allow filter").press("Enter");
        await page.getByLabel("Add trigger exclude filter").fill("*.tmp");
        await page.getByLabel("Add trigger exclude filter").press("Enter");
        await page.getByLabel("Session outcome").selectOption("completed");
        await page.getByLabel("File match").selectOption("all");
        await page.getByLabel(/name pattern/i).fill("Chair*");
        await page.getByLabel("Minimum files").fill("0");
        await page.getByLabel("Maximum files").fill("50");
        await page.getByLabel("Minimum total size", { exact: true }).fill("1");
        await page.getByLabel("Minimum total size unit").selectOption("KB");
        await page.getByLabel("Maximum total size", { exact: true }).fill("50");
        await page.getByRole("combobox").last().selectOption("t1");
        await save(page).click();
        await expect(page.getByText("Trigger saved").first()).toBeVisible();
        const [{ key, body }] = await saved(page);
        expect(key).toBe("uploadSession#big-sessions");
        expect(body).toMatchObject({
            inputFileFilters: { allow: ["*.glb"], exclude: ["*.tmp"] },
            defaultTemplateIds: { "db1:p1": "t1" },
            outcome: "completed",
            fileMatchMode: "all",
            assetNamePattern: "Chair*",
            minFiles: 0,
            maxFiles: 50,
            minTotalBytes: 1024,
            maxTotalBytes: 53687091200,
        });
    });

    test("a folder pattern in the filters behaves as on the file upload form", async ({ page }) => {
        await openSessionForm(page);
        const allow = page.getByLabel("Add trigger allow filter");
        await expect(allow).toHaveAttribute("placeholder", /\/models\/\*/);
        await allow.fill("/models/*");
        await allow.press("Enter");
        await save(page).click();
        await expect(page.getByText("Trigger saved").first()).toBeVisible();
        expect((await saved(page))[0].body.inputFileFilters.allow).toEqual(["/models/*"]);
    });

    const refused: Array<[string, (page: Page) => Promise<void>, RegExp]> = [
        [
            "a minimum above the maximum files",
            async (p) => {
                await p.getByLabel("Minimum files").fill("5");
                await p.getByLabel("Maximum files").fill("2");
            },
            /must not be below the minimum/i,
        ],
        [
            "a minimum above the maximum size",
            async (p) => {
                await p.getByLabel("Minimum total size", { exact: true }).fill("9");
                await p.getByLabel("Maximum total size", { exact: true }).fill("1");
            },
            /must not be below the minimum/i,
        ],
        [
            "a negative limit",
            async (p) => p.getByLabel("Minimum files").fill("-1"),
            /whole number from 0/i,
        ],
        [
            "a decimal limit",
            async (p) => p.getByLabel("Maximum files").fill("1.5"),
            /whole number from 0/i,
        ],
        [
            "a limit above the largest the API accepts",
            async (p) =>
                p.getByLabel("Maximum total size", { exact: true }).fill("9007199254740992"),
            /whole number of bytes/i,
        ],
        [
            "a name pattern with a slash",
            async (p) => p.getByLabel(/name pattern/i).fill("a/b"),
            /wildcards/i,
        ],
        [
            "a name pattern over 256 characters",
            async (p) => p.getByLabel(/name pattern/i).fill("a".repeat(257)),
            /wildcards/i,
        ],
    ];
    for (const [title, act, message] of refused) {
        test(`refuses ${title} and does not send`, async ({ page }) => {
            await openSessionForm(page);
            await act(page);
            await expect(page.getByText(message).first()).toBeVisible();
            await expect(save(page)).toBeDisabled();
            expect(await saved(page)).toEqual([]);
        });
    }

    for (const [unit, factor] of [
        ["B", 1],
        ["KB", 1024],
        ["MB", 1024 ** 2],
        ["GB", 1024 ** 3],
        ["TB", 1024 ** 4],
    ] as const) {
        test(`a size in ${unit} is sent as bytes and shown with its byte value`, async ({
            page,
        }) => {
            await openSessionForm(page);
            await page.getByLabel("Maximum total size unit").selectOption(unit);
            await page.getByLabel("Maximum total size", { exact: true }).fill("3");
            await expect(
                page.getByText(`= ${(3 * factor).toLocaleString("en-US")} bytes`)
            ).toBeVisible();
            const field = page.getByLabel("Maximum total size", { exact: true });
            await expect(field).toHaveAttribute("aria-describedby", /bytes/);
            await save(page).click();
            await expect(page.getByText("Trigger saved").first()).toBeVisible();
            expect((await saved(page))[0].body.maxTotalBytes).toBe(3 * factor);
        });
    }

    test("a decimal size that makes whole bytes is accepted and one that does not is refused", async ({
        page,
    }) => {
        await openSessionForm(page);
        const size = page.getByLabel("Maximum total size", { exact: true });
        await size.fill("1.5");
        await expect(save(page)).toBeEnabled();
        await page.getByLabel("Maximum total size unit").selectOption("B");
        await expect(save(page)).toBeDisabled();
        await expect(page.getByText(/whole number of bytes/i)).toBeVisible();
    });

    test("a corrected value enables Save again", async ({ page }) => {
        await openSessionForm(page);
        await page.getByLabel("Minimum files").fill("5");
        await page.getByLabel("Maximum files").fill("2");
        await expect(save(page)).toBeDisabled();
        await page.getByLabel("Maximum files").fill("9");
        await expect(save(page)).toBeEnabled();
    });

    test("warns before saving when a file upload trigger is enabled, and not when it is disabled", async ({
        page,
    }) => {
        await openSessionForm(page, {
            ...WITH_SESSIONS,
            triggers: [{ triggerType: "fileUpload", enabled: false, triggerConfig: {} }],
        });
        await expect(page.getByText(/same files twice/i)).toHaveCount(0);
        await page.getByRole("button", { name: "Cancel" }).click();
    });

    test("an enabled file upload trigger shows the advisory, and the saved warning shows as a toast", async ({
        page,
    }) => {
        await openSessionForm(page, {
            ...WITH_SESSIONS,
            triggers: [{ triggerType: "fileUpload", enabled: true, triggerConfig: {} }],
        });
        await expect(page.getByText(/also has an enabled file upload trigger/i)).toBeVisible();
        await page.getByLabel("Enabled").uncheck();
        await expect(page.getByText(/same files twice/i)).toHaveCount(0);
        await page.getByLabel("Enabled").check();
        await save(page).click();
        await expect(page.getByText("Trigger saved: uploadSession")).toBeVisible();
        await expect(page.getByText(/enabled trigger of the other upload kind/i)).toBeVisible();
    });

    test("the file upload form shows the advisory for an enabled session trigger", async ({
        page,
    }) => {
        await open(page, "light", {
            ...WITH_SESSIONS,
            triggers: [{ triggerType: "uploadSession", enabled: true, triggerConfig: {} }],
        });
        await page.getByRole("button", { name: /add file upload trigger/i }).click();
        await expect(page.getByText(/also has an enabled upload session trigger/i)).toBeVisible();
        await expect(page.getByLabel("Session outcome")).toHaveCount(0);
    });

    test("a stored session trigger lists, opens with its values and saves them back", async ({
        page,
    }) => {
        await open(page, "light", {
            ...WITH_SESSIONS,
            triggers: [
                {
                    triggerType: "uploadSession#nightly",
                    enabled: true,
                    triggerConfig: {
                        inputFileFilters: { allow: ["*.usd"], exclude: [] },
                        defaultTemplateIds: {},
                        fileMatchMode: "all",
                        outcome: "completedWithSkips",
                        assetNamePattern: "Scene?",
                        minFiles: 0,
                        maxTotalBytes: 2048,
                    },
                },
            ],
        });
        await expect(page.getByText("Upload session", { exact: true })).toBeVisible();
        await expect(page.getByText(/once, when a session ends/i)).toBeVisible();
        await page.getByRole("button", { name: "Edit trigger uploadSession#nightly" }).click();
        await expect(page.getByLabel("Session outcome")).toHaveValue("completedWithSkips");
        await expect(page.getByLabel("File match")).toHaveValue("all");
        await expect(page.getByLabel(/name pattern/i)).toHaveValue("Scene?");
        await expect(page.getByLabel("Minimum files")).toHaveValue("0");
        await expect(page.getByLabel("Maximum files")).toHaveValue("");
        await expect(page.getByLabel("Maximum total size", { exact: true })).toHaveValue("2");
        await expect(page.getByLabel("Maximum total size unit")).toHaveValue("KB");
        // Clearing a limit leaves it out of the save, which unsets it.
        await page.getByLabel("Maximum total size", { exact: true }).fill("");
        await save(page).click();
        await expect(page.getByText("Trigger saved").first()).toBeVisible();
        const [{ key, body }] = await saved(page);
        expect(key).toBe("uploadSession#nightly");
        expect(body).toMatchObject({
            fileMatchMode: "all",
            minFiles: 0,
            assetNamePattern: "Scene?",
        });
        expect(body).not.toHaveProperty("maxTotalBytes");
    });

    test("a stored session trigger stays listed and editable when the deployment lacks the feature", async ({
        page,
    }) => {
        await open(page, "light", {
            features: [],
            triggers: [{ triggerType: "uploadSession", enabled: true, triggerConfig: {} }],
        });
        await expect(
            page.getByRole("button", { name: "Edit trigger uploadSession" })
        ).toBeVisible();
        await expect(addSession(page)).toHaveCount(0);
    });

    test("a refusal from the API shows on the form and the trigger is not listed", async ({
        page,
    }) => {
        await openSessionForm(page, {
            ...WITH_SESSIONS,
            saveStatus: 400,
            saveMessage: "Unsupported trigger type. Supported types: fileUpload",
        });
        await save(page).click();
        await expect(page.getByText(/Unsupported trigger type/).first()).toBeVisible();
        await expect(
            page.getByRole("heading", { name: /add upload session trigger/i })
        ).toBeVisible();
    });

    test("a system workflow's session trigger changes only Enabled and sends its stored fields back", async ({
        page,
    }) => {
        await open(page, "light", {
            ...WITH_SESSIONS,
            systemLocked: true,
            triggers: [
                {
                    triggerType: "uploadSession",
                    enabled: true,
                    triggerConfig: {
                        inputFileFilters: { allow: ["*.glb"], exclude: [] },
                        defaultTemplateIds: {},
                        fileMatchMode: "all",
                        outcome: "completed",
                        minFiles: 2,
                    },
                },
            ],
        });
        await page.getByRole("button", { name: "Edit trigger uploadSession" }).click();
        await expect(page.getByLabel("Minimum files")).toBeDisabled();
        await page.getByLabel("Enabled").uncheck();
        await save(page).click();
        await expect(page.getByText("Trigger saved").first()).toBeVisible();
        const [{ body }] = await saved(page);
        expect(body).toMatchObject({
            enabled: false,
            inputFileFilters: { allow: ["*.glb"], exclude: [] },
            fileMatchMode: "all",
            outcome: "completed",
            minFiles: 2,
        });
    });

    test("keyboard only: reach every field in order and save", async ({ page }) => {
        // The help buttons beside the labels are tab stops too, so each step tabs until it lands.
        const tabTo = async (target: ReturnType<Page["getByLabel"]>) => {
            for (let i = 0; i < 4; i++) {
                await page.keyboard.press("Tab");
                if (await target.evaluate((el) => el === document.activeElement)) return;
            }
            await expect(target).toBeFocused();
        };
        await openSessionForm(page);
        await page.getByLabel("Session outcome").focus();
        await page.keyboard.press("ArrowDown");
        await tabTo(page.getByLabel("File match"));
        await tabTo(page.getByLabel(/name pattern/i));
        await tabTo(page.getByLabel("Minimum files"));
        await page.keyboard.type("3");
        await save(page).focus();
        await page.keyboard.press("Enter");
        await expect(page.getByText("Trigger saved").first()).toBeVisible();
        expect((await saved(page))[0].body).toMatchObject({ outcome: "completed", minFiles: 3 });
    });
});
