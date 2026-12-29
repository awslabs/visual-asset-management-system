/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { PART_RETRY_WINDOW_MS, PartUploadError, RETRY_MAX_MS, RETRY_MIN_MS } from "./retry";
import { PART, buildEngine, fakeServer, fileSource, until } from "./testHarness";

const target = { databaseId: "db1", assetId: "a1" };
const itemOf = (store: any) => store.all()[0];

describe("TransferEngine hand-over", () => {
    it("uploads every part, completes the files and finalizes the session", async () => {
        const server = fakeServer();
        const { engine, store } = buildEngine(server);
        const result = await engine.enqueue({
            ...target,
            files: [fileSource("a.bin", PART * 2 + 10), fileSource("b.txt", 100)],
        });
        expect(result).toEqual({ kind: "queued", id: "item-1" });
        await until(() => itemOf(store).state === "succeeded", "succeeded");
        expect(server.sent).toHaveLength(4); // 3 parts + 1 part
        expect(server.calls).toContain("completeSession");
        expect(itemOf(store).canAbort).toBe(false); // terminal: nothing left to cancel
    });

    it("answers legacy when the deployment has no upload sessions", async () => {
        const server = fakeServer();
        const { engine, store } = buildEngine(server, { sessionsEnabled: () => false });
        const result = await engine.enqueue({ ...target, files: [fileSource("a", 1)] });
        expect(result).toEqual({ kind: "legacy", reason: "disabled" });
        expect(server.calls).toHaveLength(0);
        expect(store.all()).toHaveLength(0);
    });

    it.each([403, 404])(
        "answers legacy when create is refused with %s, and remembers it",
        async (status) => {
            const server = fakeServer();
            server.failNext.create = [Object.assign(new Error("no"), { status })];
            const { engine, store } = buildEngine(server);
            expect(await engine.enqueue({ ...target, files: [fileSource("a", 1)] })).toEqual({
                kind: "legacy",
                reason: "denied",
            });
            expect(store.all()).toHaveLength(0);
            // The second hand-over does not ask the API again.
            expect(await engine.enqueue({ ...target, files: [fileSource("a", 1)] })).toEqual({
                kind: "legacy",
                reason: "denied",
            });
            expect(server.calls.filter((c) => c === "create")).toHaveLength(1);
        }
    );

    it("remembers a refusal for that asset only, so another asset still gets a session", async () => {
        const server = fakeServer();
        server.failNext.create = [Object.assign(new Error("no"), { status: 403 })];
        const { engine } = buildEngine(server);
        const denied = { databaseId: "db1", assetId: "denied", files: [fileSource("a", 1)] };
        expect((await engine.enqueue(denied)).kind).toBe("legacy");
        expect((await engine.enqueue(denied)).kind).toBe("legacy");
        const other = await engine.enqueue({ ...denied, assetId: "other" });
        expect(other.kind).toBe("queued");
        expect(server.calls.filter((c) => c === "create")).toHaveLength(2);
    });

    it("cancels the session and leaves no row when the queue cannot start after create", async () => {
        const server = fakeServer();
        const broken: any = {
            markDirty: () => {
                throw new TypeError("Illegal invocation");
            },
            markRemoved: () => undefined,
        };
        const { engine, store } = buildEngine(server, { persistence: broken });
        await expect(engine.enqueue({ ...target, files: [fileSource("a", 1)] })).rejects.toThrow(
            "Illegal invocation"
        );
        expect(server.calls).toContain("create");
        expect(server.calls).toContain("cancel");
        expect(store.all()).toHaveLength(0);
    });

    it("surfaces other create failures to the caller", async () => {
        const server = fakeServer();
        server.failNext.create = [Object.assign(new Error("limit"), { status: 409 })];
        const { engine } = buildEngine(server);
        await expect(engine.enqueue({ ...target, files: [fileSource("a", 1)] })).rejects.toThrow(
            "limit"
        );
    });
});

describe("TransferEngine notices (#1528)", () => {
    it("keeps the server's notice on a file stored in a folder named like system data", async () => {
        const server = fakeServer();
        const { engine, store } = buildEngine(server);
        await engine.enqueue({
            ...target,
            files: [fileSource("src/pipeline/run.py", 10), fileSource("src/main.py", 10)],
        });
        await until(() => itemOf(store).state === "succeeded", "succeeded");
        const files = itemOf(store).files;
        expect(files.find((f: any) => f.relativeKey === "src/pipeline/run.py").notices).toEqual([
            { code: "reservedFolderNotIndexed", segment: "pipeline" },
        ]);
        expect(files.find((f: any) => f.relativeKey === "src/main.py").notices).toBeUndefined();
    });
});

describe("TransferEngine completion mode", () => {
    // The second file's only part is held until the test lets it go.
    const holdSecond = () => {
        let release: () => void = () => undefined;
        const gate = new Promise<void>((resolve) => (release = resolve));
        const server = fakeServer();
        const put = async (url: string, body: Blob) => {
            if (String(url).includes(`f${"0".repeat(24)}1`)) await gate;
            server.sent.push({ url, size: body.size });
        };
        return { server, put, release };
    };

    it.each(["autoMove", "holdUntilComplete"] as const)(
        "sends the chosen mode %s in the create request",
        async (mode) => {
            const server = fakeServer();
            const { engine } = buildEngine(server);
            await engine.enqueue({ ...target, completionMode: mode, files: [fileSource("a", 1)] });
            expect(server.createBodies[0].completionMode).toBe(mode);
        }
    );

    it.each([
        ["autoMove", true],
        ["holdUntilComplete", false],
    ] as const)(
        "%s: a finished file is completed while another file still uploads: %s",
        async (mode, early) => {
            const { server, put, release } = holdSecond();
            const { engine, store } = buildEngine(server, { putPart: put });
            await engine.enqueue({
                ...target,
                completionMode: mode,
                files: [fileSource("fast.bin", 10), fileSource("slow.bin", 10)],
            });
            await until(() => server.sent.length >= 1, "first part sent");
            await new Promise((resolve) => setTimeout(resolve, 50));
            expect(server.calls.includes("completeFiles")).toBe(early);
            release();
            await until(() => itemOf(store).state === "succeeded", "succeeded");
        }
    );
});

describe("TransferEngine file states for the confirmation counts", () => {
    it("takes the server's per-file state, so files already in the asset are counted", async () => {
        const server = fakeServer();
        server.completeScript = (ids) =>
            ids.map((fileId) => ({
                fileId,
                status: "completed",
                state: "UPLOADED",
                httpStatus: 200,
            }));
        const { engine, store } = buildEngine(server);
        await engine.enqueue({
            ...target,
            completionMode: "autoMove",
            files: [fileSource("a.bin", 10), fileSource("b.bin", 10)],
        });
        await until(() => itemOf(store).state === "succeeded", "succeeded");
        // The server has moved both files since the last answer this tab saw.
        server.fileStates = Object.fromEntries(server.fileIds.map((id) => [id, "DONE"]));
        expect(itemOf(store).files.filter((f: any) => f.state === "done")).toHaveLength(0);
        await engine.refreshFileStates(itemOf(store).id);
        expect(itemOf(store).files.filter((f: any) => f.state === "done")).toHaveLength(2);
    });
});

describe("TransferEngine retries", () => {
    it("retries a failed part and goes on", async () => {
        const server = fakeServer();
        let failures = 2;
        const { engine, store } = buildEngine(server, {
            putPart: async (url, body) => {
                if (failures-- > 0) throw new PartUploadError("throttle", 503);
                server.sent.push({ url, size: body.size });
            },
        });
        await engine.enqueue({ ...target, files: [fileSource("a.bin", 100)] });
        await until(() => itemOf(store).state === "succeeded", "succeeded");
        expect(server.sent).toHaveLength(1);
    });

    it("asks for a fresh URL when S3 refuses the old one", async () => {
        const server = fakeServer();
        let first = true;
        const { engine, store } = buildEngine(server, {
            putPart: async (url, body) => {
                if (first) {
                    first = false;
                    throw new PartUploadError("urlRefused", 403);
                }
                server.sent.push({ url, size: body.size });
            },
        });
        await engine.enqueue({ ...target, files: [fileSource("a.bin", 100)] });
        await until(() => itemOf(store).state === "succeeded", "succeeded");
        expect(server.calls.filter((c) => c === "partUrls").length).toBeGreaterThanOrEqual(2);
    });

    it("keeps retrying a part for about three minutes on a fake clock, then fails the file", async () => {
        const server = fakeServer();
        let attempts = 0;
        let clock = 1_000_000;
        const waits: number[] = [];
        const { engine, store } = buildEngine(server, {
            now: () => clock,
            random: () => 0.5,
            sleep: async (ms: number) => {
                waits.push(ms);
                clock += ms;
            },
            putPart: async () => {
                attempts += 1;
                throw new PartUploadError("network", 0);
            },
        });
        await engine.enqueue({ ...target, files: [fileSource("a.bin", 100)] });
        await until(() => itemOf(store).state === "failed", "failed");
        const total = waits.reduce((a, b) => a + b, 0);
        expect(total).toBeGreaterThanOrEqual(PART_RETRY_WINDOW_MS);
        expect(total).toBeLessThan(PART_RETRY_WINDOW_MS + RETRY_MAX_MS);
        expect(attempts).toBe(waits.length + 1);
        expect(waits.every((w) => w >= RETRY_MIN_MS && w <= RETRY_MAX_MS)).toBe(true);
        expect(itemOf(store).files[0].state).toBe("failed");
        expect(itemOf(store).canResume).toBe(true);
        expect(itemOf(store).message ?? "").not.toContain("Trying again");
    });

    it("shows the wait on the row while a part is retried", async () => {
        const server = fakeServer();
        let calls = 0;
        const seen: string[] = [];
        let store: any;
        const built = buildEngine(server, {
            putPart: async (url, body) => {
                calls += 1;
                if (calls === 1) throw new PartUploadError("network", 0);
                seen.push(itemOf(store).message ?? "");
                server.sent.push({ url, size: body.size });
            },
            sleep: async () => {
                seen.push(`${itemOf(store).state}: ${itemOf(store).message}`);
            },
        });
        store = built.store;
        await built.engine.enqueue({ ...target, files: [fileSource("a.bin", 100)] });
        await until(() => itemOf(store).state === "succeeded", "succeeded");
        expect(seen[0]).toMatch(/^retrying: A part did not go through\. Trying again in \d+ s\.$/);
        expect(itemOf(store).message).toBeUndefined();
    });

    it("does not retry a request the server will always refuse", async () => {
        const server = fakeServer();
        let attempts = 0;
        const { engine, store } = buildEngine(server, {
            putPart: async () => {
                attempts += 1;
                throw new PartUploadError("fatal", 400);
            },
        });
        await engine.enqueue({ ...target, files: [fileSource("a.bin", 100)] });
        await until(() => itemOf(store).state === "failed", "failed");
        expect(attempts).toBe(1);
    });

    it("never puts a presigned URL in an item message or file error", async () => {
        const server = fakeServer();
        const { engine, store } = buildEngine(server, {
            putPart: async () => {
                throw new PartUploadError("fatal", 400);
            },
        });
        await engine.enqueue({ ...target, files: [fileSource("a.bin", 100)] });
        await until(() => itemOf(store).state === "failed", "failed");
        expect(JSON.stringify(store.all())).not.toMatch(/X-Amz|https?:\/\//);
    });
});

describe("TransferEngine pause, offline and sign-in", () => {
    it("pauses while offline and continues when the connection returns", async () => {
        const server = fakeServer();
        let release: () => void = () => undefined;
        const gate = new Promise<void>((resolve) => (release = resolve));
        const { engine, store } = buildEngine(server, {
            putPart: async (url, body) => {
                await gate;
                server.sent.push({ url, size: body.size });
            },
        });
        await engine.enqueue({ ...target, files: [fileSource("a.bin", 100)] });
        await until(() => itemOf(store).state === "active", "active");
        engine.setOnline(false);
        expect(itemOf(store).state).toBe("offline");
        engine.setOnline(true);
        expect(itemOf(store).state).toBe("active");
        release();
        await until(() => itemOf(store).state === "succeeded", "succeeded");
    });

    it("shows Sign in required instead of redirecting, then resumes", async () => {
        const server = fakeServer();
        const lapse = Object.assign(new Error("Sign in required"), { name: "SignInRequiredError" });
        server.failNext.registerFiles = [lapse];
        let alive = false;
        const { engine, store } = buildEngine(server, { checkSession: async () => alive });
        await engine.enqueue({ ...target, files: [fileSource("a.bin", 100)] });
        await until(() => itemOf(store).state === "signInRequired", "signInRequired");
        await engine.resume("item-1");
        expect(itemOf(store).state).toBe("signInRequired"); // still signed out
        alive = true;
        await engine.resume("item-1");
        await until(() => itemOf(store).state === "succeeded", "succeeded");
    });

    it("pauses on request and resumes with the parts the server lacks", async () => {
        const server = fakeServer();
        let release: () => void = () => undefined;
        const gate = new Promise<void>((resolve) => (release = resolve));
        let blocked = true;
        const { engine, store } = buildEngine(server, {
            putPart: async (url, body, options) => {
                if (blocked) {
                    await new Promise<void>((_resolve, reject) =>
                        options.signal?.addEventListener("abort", () =>
                            reject(new PartUploadError("aborted", 0))
                        )
                    );
                }
                await gate;
                server.sent.push({ url, size: body.size });
            },
        });
        await engine.enqueue({ ...target, files: [fileSource("a.bin", 100)] });
        await until(() => itemOf(store).state === "active", "active");
        engine.pause("item-1");
        expect(itemOf(store).state).toBe("paused");
        blocked = false;
        release();
        await engine.resume("item-1");
        await until(() => itemOf(store).state === "succeeded", "succeeded");
    });
});

describe("TransferEngine permissions", () => {
    it("enables Cancel only from canAbort and Resume only from canResume", async () => {
        const server = fakeServer({ canResume: false, canAbort: false });
        const { engine, store } = buildEngine(server, {
            putPart: async () => {
                throw new PartUploadError("fatal", 400);
            },
        });
        await engine.enqueue({ ...target, files: [fileSource("a.bin", 100)] });
        await until(() => itemOf(store).state === "failed", "failed");
        await engine.resume("item-1");
        await engine.cancel("item-1");
        expect(server.calls).not.toContain("cancel");
        expect(itemOf(store).state).toBe("failed");
    });

    it("cancels through the API when canAbort is true", async () => {
        const server = fakeServer();
        let release: () => void = () => undefined;
        const gate = new Promise<void>((resolve) => (release = resolve));
        const { engine, store } = buildEngine(server, { putPart: async () => gate });
        await engine.enqueue({ ...target, files: [fileSource("a.bin", 100)] });
        await until(() => itemOf(store).state === "active", "active");
        await engine.cancel("item-1");
        expect(server.calls).toContain("cancel");
        expect(itemOf(store).state).toBe("cancelled");
        release();
    });
});

describe("TransferEngine session without files", () => {
    it("fails once and stays failed, without completing the session or looping", async () => {
        const server = fakeServer();
        const { engine, store } = buildEngine(server);
        store.put({
            id: "empty-1",
            userId: "user-1",
            sessionId: "s-empty",
            databaseId: "db1",
            assetId: "a1",
            completionMode: "autoMove",
            state: "needsFiles",
            createdAt: Date.now(),
            files: [],
            canResume: true,
            canAbort: true,
        } as any);
        await (engine as any).run("empty-1");
        await (engine as any).run("empty-1");
        const item = store.get("empty-1")!;
        expect(item.state).toBe("failed");
        expect(item.canResume).toBe(false);
        expect(item.canAbort).toBe(true);
        expect(item.message).toMatch(/no files/);
        expect(server.calls).not.toContain("completeSession");
    });
});

describe("TransferEngine stored entries", () => {
    async function storedEngine(server = fakeServer()) {
        const first = buildEngine(server, { putPart: async () => new Promise(() => undefined) });
        await first.engine.enqueue({
            ...target,
            files: [fileSource("a.bin", 100, 5), fileSource("b.bin", 50, 7)],
        });
        await until(() => itemOf(first.store).state === "active", "active");
        await first.persistence.flushNow();
        const second = buildEngine(server);
        // Share the stored records with the new tab's engine.
        const records = await first.backend.all();
        await second.backend.putMany(records);
        return { server, second };
    }

    it("loads this user's entries as Needs files and asks the API what each can do", async () => {
        const { second, server } = await storedEngine();
        await second.engine.init();
        await until(() => server.calls.includes("get"), "get");
        const item = itemOf(second.store);
        expect(item.state).toBe("needsFiles");
        expect(item.canResume).toBe(true);
    });

    it("finishes without the failed files after a reload, without asking for any file", async () => {
        const { second, server } = await storedEngine();
        await second.engine.init();
        await until(() => itemOf(second.store).canResume, "canResume");
        const item = itemOf(second.store);
        item.files.forEach((file: { state: string }) => (file.state = "failed"));
        item.state = "failed";
        await second.engine.finishWithoutFailed(item.id);
        await until(() => server.calls.includes("completeSession"), "completeSession");
        expect(itemOf(second.store).state).not.toBe("needsFiles");
    });

    it("drops entries of another user", async () => {
        const { second } = await storedEngine();
        const other = buildEngine(fakeServer(), { userId: () => "someone-else" });
        await other.backend.putMany(await second.backend.all());
        await other.engine.init();
        expect(other.store.all()).toHaveLength(0);
        expect(await other.backend.all()).toHaveLength(0);
    });

    it("shows the generic state and grants nothing on a 404", async () => {
        const server = fakeServer();
        const { second } = await storedEngine(server);
        server.failNext.get = [Object.assign(new Error("not found"), { status: 404 })];
        await second.engine.init();
        await until(() => itemOf(second.store).state === "failed", "failed");
        const item = itemOf(second.store);
        expect(item.canResume).toBe(false);
        expect(item.canAbort).toBe(false);
        expect(item.message).toMatch(/no longer available/);
        await second.engine.resume(item.id);
        expect(itemOf(second.store).state).toBe("failed");
    });

    it("matches re-selected files by path, size and time, and resumes when all are back", async () => {
        const { second, server } = await storedEngine();
        await second.engine.init();
        await until(() => itemOf(second.store).canResume, "canResume");
        const id = itemOf(second.store).id;
        second.engine.reselect(id, [fileSource("a.bin", 100, 5)]);
        expect(itemOf(second.store).state).toBe("needsFiles");
        expect(itemOf(second.store).message).toMatch(/1 of 2/);
        second.engine.reselect(id, [fileSource("b.bin", 50, 7)]);
        await until(() => itemOf(second.store).state === "succeeded", "succeeded");
        expect(server.calls).toContain("completeSession");
    });

    it("keeps a changed file Failed with the reason and does not send it", async () => {
        const { second, server } = await storedEngine();
        await second.engine.init();
        await until(() => itemOf(second.store).canResume, "canResume");
        const id = itemOf(second.store).id;
        second.engine.reselect(id, [
            fileSource("a.bin", 100, 5, "edited"),
            fileSource("b.bin", 50, 7),
        ]);
        await until(() => itemOf(second.store).state === "failed", "failed");
        const changed = itemOf(second.store).files.find(
            (file: any) => file.relativeKey === "a.bin"
        );
        expect(changed.state).toBe("failed");
        expect(changed.changed).toBe(true);
        expect(changed.error).toBe("This file changed since the upload started.");
        expect(itemOf(second.store).message).toMatch(/changed since the upload started/);
        expect(server.calls).not.toContain("completeSession");
        // The unchanged file was sent; the changed one was not.
        expect(server.sent).toHaveLength(1);
    });

    it("stays Failed after another reload, still naming the reason", async () => {
        const { second } = await storedEngine();
        await second.engine.init();
        await until(() => itemOf(second.store).canResume, "canResume");
        second.engine.reselect(itemOf(second.store).id, [
            fileSource("a.bin", 100, 5, "edited"),
            fileSource("b.bin", 50, 7),
        ]);
        await until(() => itemOf(second.store).state === "failed", "failed");
        await second.persistence.flushNow();
        const stored = (await second.backend.all())[0];
        expect(stored.files.find((file: any) => file.relativeKey === "a.bin")!.changed).toBe(true);
    });

    it("expires an item at its stored expiry and purges it", async () => {
        const server = fakeServer();
        const { second } = await storedEngine(server);
        const records = await second.backend.all();
        records[0].expiresAt = Date.now() - 1000;
        await second.backend.putMany(records);
        await second.engine.init();
        expect(second.store.all()).toHaveLength(0);
        expect(await second.backend.all()).toHaveLength(0);
    });

    it("empties store and queue after sign-out", async () => {
        const { second } = await storedEngine();
        await second.engine.init();
        await second.engine.purgeAfterSignOut();
        expect(second.store.all()).toHaveLength(0);
        expect(await second.backend.all()).toHaveLength(0);
    });
});

describe("TransferEngine at scale and under rate limits", () => {
    const many = (count: number) =>
        Array.from({ length: count }, (_v, i) => fileSource(`f/${i}.bin`, 10));

    it.each([1000, 10000])(
        "%i files finish in a few batched API calls (hold mode)",
        async (count) => {
            const server = fakeServer();
            const { engine, store } = buildEngine(server);
            await engine.enqueue({
                ...target,
                completionMode: "holdUntilComplete",
                files: many(count),
            });
            await until(() => itemOf(store).state === "succeeded", "succeeded");
            const calls = (name: string) => server.calls.filter((c) => c === name).length;
            // 100 files per register call, 100 files per URL call, 100 files per complete call.
            expect(calls("registerFiles")).toBe(Math.ceil(count / 100));
            expect(calls("partUrlsForFiles")).toBeLessThanOrEqual(Math.ceil(count / 100) + 1);
            expect(calls("partUrls")).toBe(0);
            expect(calls("completeFiles")).toBeLessThanOrEqual(Math.ceil(count / 100) + 1);
            expect(server.sent).toHaveLength(count);
        },
        60_000
    );

    it("1000 files in add-as-finished mode still use far fewer complete calls than files", async () => {
        const server = fakeServer();
        // A short real wait stands in for the gap between two complete calls.
        const { engine, store } = buildEngine(server, {
            sleep: () => new Promise((resolve) => setTimeout(resolve, 15)),
        });
        await engine.enqueue({ ...target, completionMode: "autoMove", files: many(1000) });
        await until(() => itemOf(store).state === "succeeded", "succeeded");
        const completes = server.calls.filter((c) => c === "completeFiles").length;
        expect(completes).toBeLessThan(100);
        expect(server.sent).toHaveLength(1000);
    }, 60_000);

    it("ends Failed and resumable, not stuck, when the server keeps limiting requests", async () => {
        const server = fakeServer();
        server.failNext.registerFiles = [
            Object.assign(new Error("Too many requests"), { status: 429 }),
        ];
        const { engine, store } = buildEngine(server);
        await engine.enqueue({ ...target, files: many(3) });
        await until(() => itemOf(store).state === "failed", "failed");
        expect(itemOf(store).message).toMatch(/limiting requests/);
        expect(itemOf(store).canResume).toBe(true);
        await engine.resume("item-1");
        await until(() => itemOf(store).state === "succeeded", "succeeded");
    });
});

describe("TransferEngine batch file complete (S6-D11)", () => {
    const small = (count: number) =>
        Array.from({ length: count }, (_v, i) => fileSource(`s/${i}.bin`, 10));
    const done = (fileId: string) => ({
        fileId,
        status: "completed",
        state: "UPLOADED",
        httpStatus: 200,
    });

    it("asks again for files answered retry, error, pending or left out, and finishes only when all are completed", async () => {
        const server = fakeServer();
        // First call: a mix with no httpStatus on the files the server could not get to.
        server.completeScript = (ids, call) =>
            call === 1
                ? [
                      done(ids[0]),
                      { fileId: ids[1], status: "retry" },
                      { fileId: ids[2], status: "error" },
                      { fileId: ids[4], status: "pending", state: "PENDING" },
                      // ids[3] is left out of the answer.
                  ]
                : ids.map(done);
        const { engine, store } = buildEngine(server);
        await engine.enqueue({ ...target, completionMode: "holdUntilComplete", files: small(5) });
        await until(() => itemOf(store).state === "succeeded", "succeeded");
        const completeCalls = server.calls.filter((c) => c === "completeFiles").length;
        expect(completeCalls).toBe(2);
        // The session is completed only after the second call finished every file.
        expect(server.calls.indexOf("completeSession")).toBeGreaterThan(
            server.calls.lastIndexOf("completeFiles")
        );
        expect(itemOf(store).files.every((file: any) => file.state === "uploaded")).toBe(true);
    });

    it("completes again a file answered partsChanged instead of failing it (D2)", async () => {
        const server = fakeServer();
        server.completeScript = (ids, call) =>
            call === 1
                ? ids.map((fileId) => ({
                      fileId,
                      status: "partsChanged",
                      state: "PENDING",
                      httpStatus: 409,
                  }))
                : ids.map(done);
        const { engine, store } = buildEngine(server);
        await engine.enqueue({ ...target, completionMode: "holdUntilComplete", files: small(2) });
        await until(() => itemOf(store).state === "succeeded", "succeeded");
        expect(server.calls.filter((c) => c === "completeFiles").length).toBe(2);
        expect(itemOf(store).files.every((file: any) => file.state === "uploaded")).toBe(true);
    });

    it("never counts a result without a status as uploaded", async () => {
        const server = fakeServer();
        let call = 0;
        server.completeScript = (ids) => {
            call += 1;
            return call === 1 ? ids.map((fileId) => ({ fileId })) : ids.map(done);
        };
        const { engine, store } = buildEngine(server);
        await engine.enqueue({ ...target, completionMode: "holdUntilComplete", files: small(3) });
        await until(() => itemOf(store).state === "succeeded", "succeeded");
        expect(call).toBe(2);
    });

    it("fails a file the server reports as a mismatch and does not complete the session", async () => {
        const server = fakeServer();
        server.completeScript = (ids) => [
            { fileId: ids[0], status: "mismatch", httpStatus: 422 },
            done(ids[1]),
        ];
        const { engine, store } = buildEngine(server);
        await engine.enqueue({ ...target, completionMode: "holdUntilComplete", files: small(2) });
        await until(() => itemOf(store).state === "failed", "failed");
        expect(server.calls).not.toContain("completeSession");
        expect(itemOf(store).files.filter((file: any) => file.state === "failed")).toHaveLength(1);
        expect(itemOf(store).canResume).toBe(true);
    });

    it("stops and stays resumable when the server keeps answering retry", async () => {
        const server = fakeServer();
        server.completeScript = (ids) => ids.map((fileId) => ({ fileId, status: "retry" }));
        const { engine, store } = buildEngine(server);
        await engine.enqueue({ ...target, files: small(2) });
        await until(() => itemOf(store).state === "failed", "failed");
        expect(server.calls).not.toContain("completeSession");
        expect(itemOf(store).message).toMatch(/did not upload/);
        expect(itemOf(store).canResume).toBe(true);
    });

    it("waits for files the server assembles itself before completing the session", async () => {
        const server = fakeServer();
        server.completeScript = (ids) =>
            ids.map((fileId) => ({ fileId, status: "queued", httpStatus: 202 }));
        const { engine, store } = buildEngine(server);
        await engine.enqueue({ ...target, files: small(2) });
        await until(() => itemOf(store).state === "succeeded", "succeeded");
        expect(server.calls.indexOf("listFiles")).toBeGreaterThan(-1);
        expect(server.calls.indexOf("completeSession")).toBeGreaterThan(
            server.calls.indexOf("listFiles")
        );
    });

    it("does not complete the session while a queued file is still being assembled", async () => {
        const server = fakeServer();
        server.completeScript = (ids) =>
            ids.map((fileId) => ({ fileId, status: "queued", httpStatus: 202 }));
        let clock = 0;
        const { engine, store } = buildEngine(server, {
            // Each reading of the clock moves it a minute, so the ten-minute wait ends quickly.
            now: () => (clock += 60_000),
        });
        server.fileStates = new Proxy({}, { get: () => "PENDING" }) as Record<string, string>;
        await engine.enqueue({ ...target, files: small(1) });
        await until(() => itemOf(store).state === "failed", "failed");
        expect(server.calls).not.toContain("completeSession");
    });
});

describe("TransferEngine resume of many files (S6-D12)", () => {
    const multi = (count: number) =>
        Array.from({ length: count }, (_v, i) => fileSource(`m/${i}.bin`, PART + 10));

    async function failedThenResumed(server: ReturnType<typeof fakeServer>, count: number) {
        let failing = true;
        const { engine, store } = buildEngine(server, {
            putPart: async (url, body) => {
                if (failing) throw new PartUploadError("fatal", 400);
                server.sent.push({ url, size: body.size });
            },
        });
        await engine.enqueue({ ...target, files: multi(count) });
        await until(() => itemOf(store).state === "failed", "failed");
        server.calls.length = 0;
        server.multiRequests.length = 0;
        failing = false;
        await engine.resume("item-1");
        await until(() => itemOf(store).state === "succeeded", "succeeded");
        return { store };
    }

    it("asks for the missing parts of many files in one call, not one call per file", async () => {
        const server = fakeServer();
        await failedThenResumed(server, 50);
        const calls = (name: string) => server.calls.filter((c) => c === name).length;
        expect(calls("partUrls")).toBe(0);
        expect(calls("partUrlsForFiles")).toBe(1);
        expect(server.multiRequests[0]).toHaveLength(50);
        expect(server.multiRequests[0].every((entry) => entry.missing === true)).toBe(true);
        expect(server.sent).toHaveLength(100);
    });

    it("goes back to one call per file when the server does not know the missing shape", async () => {
        const server = fakeServer();
        server.rejectMissingMulti = true;
        await failedThenResumed(server, 3);
        expect(server.calls.filter((c) => c === "partUrls").length).toBe(3);
        expect(server.sent).toHaveLength(6);
    });
});

describe("TransferEngine after the server keeps failing (S6-D12)", () => {
    it("ends Failed and resumable with a message that names the cause", async () => {
        const server = fakeServer();
        server.failNext.registerFiles = [
            Object.assign(new Error("Internal server error"), { status: 500 }),
        ];
        const { engine, store } = buildEngine(server);
        await engine.enqueue({ ...target, files: [fileSource("a.bin", 10)] });
        await until(() => itemOf(store).state === "failed", "failed");
        expect(itemOf(store).message).toMatch(/did not answer properly/);
        expect(itemOf(store).canResume).toBe(true);
        await engine.resume("item-1");
        await until(() => itemOf(store).state === "succeeded", "succeeded");
    });
});

describe("TransferEngine reload with files the server already finished (S6-D13)", () => {
    const names = (count: number) => Array.from({ length: count }, (_v, i) => `r/${i}.bin`);
    const sources = (list: string[]) => list.map((name) => fileSource(name, 10, 5));

    /** A first tab that registers the files and stalls; its stored records go to a second engine. */
    async function reloaded(count: number, finished: number) {
        const server = fakeServer();
        const first = buildEngine(server, { putPart: async () => new Promise(() => undefined) });
        await first.engine.enqueue({ ...target, files: sources(names(count)) });
        await until(
            () => server.fileIds.length === count && itemOf(first.store).state === "active",
            "active"
        );
        await first.persistence.flushNow();
        // The server finished the first files while the tab was away; the stored records do not know.
        server.fileIds.slice(0, finished).forEach((id) => (server.fileStates[id] = "DONE"));
        const second = buildEngine(server);
        await second.backend.putMany(await first.backend.all());
        const states: string[] = [];
        second.store.subscribe(() => states.push(second.store.all()[0]?.state));
        await second.engine.init();
        await until(() => itemOf(second.store)?.canResume === true, "canResume");
        server.calls.length = 0;
        server.multiRequests.length = 0;
        return { server, second, states };
    }

    it("takes the server's file states first and sends nothing for files the server has", async () => {
        const { server, second } = await reloaded(10, 5);
        const item = itemOf(second.store);
        expect(item.files.filter((file: any) => file.state === "done")).toHaveLength(5);
        // Only the five unfinished files have to be chosen again.
        second.engine.reselect(item.id, sources(names(10).slice(5)));
        await until(() => itemOf(second.store).state === "succeeded", "succeeded");
        const asked = [...server.multiRequests.flat().map((entry) => entry.fileId)];
        const finishedIds = server.fileIds.slice(0, 5);
        expect(asked.some((id) => finishedIds.includes(id))).toBe(false);
        expect(server.sent).toHaveLength(5);
        expect(server.calls).toContain("completeSession");
    });

    it("never shows Paused for a pause the user did not make, and runs after the re-select", async () => {
        const { second, states } = await reloaded(4, 2);
        const item = itemOf(second.store);
        second.engine.reselect(item.id, sources(names(4)));
        await until(() => itemOf(second.store).state === "succeeded", "succeeded");
        expect(states).not.toContain("paused");
        expect(itemOf(second.store).message ?? "").not.toMatch(/paused/i);
    });

    it("waits for the server's answer before deciding what a re-selected item may do", async () => {
        const server = fakeServer();
        const first = buildEngine(server, { putPart: async () => new Promise(() => undefined) });
        await first.engine.enqueue({ ...target, files: sources(names(2)) });
        await until(() => itemOf(first.store).state === "active", "active");
        await first.persistence.flushNow();
        const second = buildEngine(server);
        await second.backend.putMany(await first.backend.all());
        await second.engine.init();
        // Re-select at once, before the API has answered canResume.
        second.engine.reselect(itemOf(second.store).id, sources(names(2)));
        await until(() => itemOf(second.store).state === "succeeded", "succeeded");
    });

    it("shows a clear message, not Paused, when the server says the item cannot be resumed", async () => {
        const server = fakeServer({ canResume: false });
        const first = buildEngine(server, { putPart: async () => new Promise(() => undefined) });
        await first.engine.enqueue({ ...target, files: sources(names(1)) });
        await until(() => itemOf(first.store).state === "active", "active");
        await first.persistence.flushNow();
        const second = buildEngine(server);
        await second.backend.putMany(await first.backend.all());
        await second.engine.init();
        second.engine.reselect(itemOf(second.store).id, sources(names(1)));
        await until(() => itemOf(second.store).state === "failed", "failed");
        expect(itemOf(second.store).message).toMatch(/does not allow resuming/);
    });

    it("takes the server's state for one file that answers 409 and goes on with the others", async () => {
        const server = fakeServer();
        // The server finishes the second file right after it is registered, as a lost tab's request might.
        server.afterRegister = (ids) => {
            server.fileStates[ids[1]] = "DONE";
        };
        const { engine, store } = buildEngine(server);
        await engine.enqueue({ ...target, files: sources(names(3)) });
        await until(() => itemOf(store).state === "succeeded", "succeeded");
        expect(itemOf(store).files[1].state).toBe("done");
        expect(server.sent).toHaveLength(2);
    });

    it("treats a file the server skipped as finished, not failed", async () => {
        const server = fakeServer();
        server.afterRegister = (ids) => {
            server.fileStates[ids[0]] = "SKIPPED";
        };
        const { engine, store } = buildEngine(server);
        await engine.enqueue({ ...target, files: sources(names(2)) });
        await until(() => itemOf(store).state === "succeeded", "succeeded");
        expect(itemOf(store).files[0].state).toBe("skipped");
    });

    it("keeps files the server finished as finished when the user chooses every file again, changed or not", async () => {
        const { server, second } = await reloaded(6, 3);
        const item = itemOf(second.store);
        // Every file chosen again with a new modification time, as a browser gives a re-picked file.
        second.engine.reselect(
            item.id,
            names(6).map((name, index) => fileSource(name, 10, index < 3 ? 999 : 5))
        );
        await until(() => itemOf(second.store).state === "succeeded", "succeeded");
        const finishedIds = server.fileIds.slice(0, 3);
        expect(
            server.multiRequests.flat().some((entry) => finishedIds.includes(entry.fileId))
        ).toBe(false);
        expect(item.files.slice(0, 3).every((file: any) => file.state === "done")).toBe(true);
    });
});

describe("TransferEngine Upload again for a changed file", () => {
    async function changedItem(server = fakeServer()) {
        const first = buildEngine(server, { putPart: async () => new Promise(() => undefined) });
        await first.engine.enqueue({
            ...target,
            files: [fileSource("a.bin", 100, 5), fileSource("b.bin", 50, 7)],
        });
        await until(() => itemOf(first.store).state === "active", "active");
        await first.persistence.flushNow();
        let counter = 0;
        const second = buildEngine(server, { newId: () => `fresh-${++counter}` });
        await second.backend.putMany(await first.backend.all());
        await second.engine.init();
        await until(
            () =>
                itemOf(second.store).state === "needsFiles" &&
                itemOf(second.store).files.length === 2,
            "loaded"
        );
        await until(() => server.calls.includes("get"), "get");
        await new Promise((resolve) => setTimeout(resolve, 20));
        second.engine.reselect(itemOf(second.store).id, [
            fileSource("a.bin", 100, 5, "edited"),
            fileSource("b.bin", 50, 7),
        ]);
        await until(() => itemOf(second.store).state === "failed", "failed");
        return second;
    }

    it("starts a new session for that file only, for the same asset and path", async () => {
        const server = fakeServer();
        const second = await changedItem(server);
        const before = server.calls.filter((c) => c === "create").length;
        const old = itemOf(second.store);
        expect(await second.engine.uploadAgain(old.id, "a.bin")).toBe("queued");
        expect(server.calls.filter((c) => c === "create").length).toBe(before + 1);
        const items = second.store.all();
        expect(items).toHaveLength(2);
        const fresh = items.find((item: any) => item.id !== old.id)!;
        expect(fresh.assetId).toBe(old.assetId);
        expect(fresh.databaseId).toBe(old.databaseId);
        expect(fresh.files.map((file: any) => file.relativeKey)).toEqual(["a.bin"]);
        await until(
            () => second.store.get(fresh.id)!.state === "succeeded",
            "new session succeeded"
        );
        // The original session's other file is as it was, and the replaced file is out of it.
        const original = second.store.get(old.id)!;
        expect(original.files.find((file: any) => file.relativeKey === "a.bin")!.state).toBe(
            "skipped"
        );
        expect(original.files.find((file: any) => file.relativeKey === "b.bin")!.state).not.toBe(
            "failed"
        );
    });

    it("is not allowed when the API did not say the item may be resumed", async () => {
        const server = fakeServer({ canResume: false });
        const second = await changedItem(server);
        const creates = server.calls.filter((c) => c === "create").length;
        expect(await second.engine.uploadAgain(itemOf(second.store).id, "a.bin")).toBe(
            "unavailable"
        );
        expect(server.calls.filter((c) => c === "create").length).toBe(creates);
    });

    it("shows the server's refusal when a new session is refused", async () => {
        const server = fakeServer();
        const second = await changedItem(server);
        server.failNext.create = [Object.assign(new Error("no"), { status: 403 })];
        expect(await second.engine.uploadAgain(itemOf(second.store).id, "a.bin")).toBe("refused");
        expect(itemOf(second.store).message).toMatch(/does not allow a new upload/);
        expect(
            itemOf(second.store).files.find((file: any) => file.relativeKey === "a.bin")!.changed
        ).toBe(true);
    });

    it("offers nothing for a file that did not change", async () => {
        const server = fakeServer();
        const second = await changedItem(server);
        expect(await second.engine.uploadAgain(itemOf(second.store).id, "b.bin")).toBe(
            "unavailable"
        );
    });
});

describe("TransferEngine what counts as a changed file (S6-D15)", () => {
    async function stored(fingerprints = true) {
        const server = fakeServer();
        const first = buildEngine(server, { putPart: async () => new Promise(() => undefined) });
        await first.engine.enqueue({
            ...target,
            files: [fileSource("a.bin", 100, 5, "same"), fileSource("b.bin", 50, 7)],
        });
        await until(() => itemOf(first.store).state === "active", "active");
        // Each file is fingerprinted when its first part goes out.
        await until(
            () => itemOf(first.store).files.every((file: any) => !!file.fingerprint),
            "fingerprints"
        );
        await first.persistence.flushNow();
        const records = await first.backend.all();
        if (!fingerprints) {
            records.forEach((record) => record.files.forEach((file) => delete file.fingerprint));
        } else {
            // The fingerprints were recorded and stored before the reload.
            expect(records[0].files.every((file) => !!file.fingerprint)).toBe(true);
        }
        const second = buildEngine(server);
        await second.backend.putMany(records);
        await second.engine.init();
        await until(() => itemOf(second.store).canResume === true, "canResume");
        return { server, second };
    }

    it("resumes a copy with the same bytes and a new modification time", async () => {
        const { second } = await stored();
        second.engine.reselect(itemOf(second.store).id, [
            fileSource("a.bin", 100, 999, "same"),
            fileSource("b.bin", 50, 12345),
        ]);
        await until(() => itemOf(second.store).state === "succeeded", "succeeded");
        expect(itemOf(second.store).files.some((file: any) => file.changed)).toBe(false);
    });

    it("calls a file changed when its size is the same but its bytes differ", async () => {
        const { second } = await stored();
        second.engine.reselect(itemOf(second.store).id, [
            fileSource("a.bin", 100, 5, "edited"),
            fileSource("b.bin", 50, 7),
        ]);
        await until(() => itemOf(second.store).state === "failed", "failed");
        expect(itemOf(second.store).files[0].changed).toBe(true);
    });

    it("calls a file changed when its size differs", async () => {
        const { second } = await stored();
        second.engine.reselect(itemOf(second.store).id, [
            fileSource("a.bin", 101, 5, "same"),
            fileSource("b.bin", 50, 7),
        ]);
        await until(() => itemOf(second.store).state === "failed", "failed");
        expect(itemOf(second.store).files[0].changed).toBe(true);
    });

    it("falls back to size only for an item stored without fingerprints", async () => {
        const { second } = await stored(false);
        second.engine.reselect(itemOf(second.store).id, [
            fileSource("a.bin", 100, 5, "edited"),
            fileSource("b.bin", 50, 7),
        ]);
        await until(() => itemOf(second.store).state === "succeeded", "succeeded");
    });

    it("stores a hash and never file bytes, urls or tokens", async () => {
        const { second } = await stored();
        const text = JSON.stringify(await second.backend.all());
        expect(text).toContain("fp:100:same");
        expect(text).not.toMatch(/X-Amz|https?:|Bearer/);
    });
});

describe("TransferEngine fingerprints one file at a time (S6-D16)", () => {
    it("starts sending the first file before the other files are fingerprinted", async () => {
        const server = fakeServer();
        let fingerprinted = 0;
        let atFirstPut = -1;
        const { engine, store } = buildEngine(server, {
            fingerprint: async (blob: Blob) => {
                fingerprinted += 1;
                return `fp:${blob.size}`;
            },
            putPart: async (url, body) => {
                if (atFirstPut < 0) atFirstPut = fingerprinted;
                server.sent.push({ url, size: body.size });
            },
        });
        const files = Array.from({ length: 1000 }, (_v, i) => fileSource(`q/${i}.bin`, 10));
        await engine.enqueue({ ...target, files });
        await until(() => itemOf(store).state === "succeeded", "succeeded");
        // At the first byte sent, only the files being sent had been fingerprinted: a handful, not the queue.
        expect(atFirstPut).toBeGreaterThan(0);
        expect(atFirstPut).toBeLessThanOrEqual(8);
        // Every file got its fingerprint by the time it went out.
        expect(fingerprinted).toBe(1000);
        expect(itemOf(store).files.every((file: any) => !!file.fingerprint)).toBe(true);
    });

    it("fingerprints a file once, not once per part", async () => {
        const server = fakeServer();
        let fingerprinted = 0;
        const { engine, store } = buildEngine(server, {
            fingerprint: async (blob: Blob) => {
                fingerprinted += 1;
                return `fp:${blob.size}`;
            },
        });
        await engine.enqueue({ ...target, files: [fileSource("big.bin", PART * 4 + 1)] });
        await until(() => itemOf(store).state === "succeeded", "succeeded");
        expect(fingerprinted).toBe(1);
    });

    it("sends a file whose fingerprint cannot be taken, and compares it by size only", async () => {
        const server = fakeServer();
        const { engine, store } = buildEngine(server, {
            fingerprint: async () => {
                throw new Error("no crypto here");
            },
        });
        await engine.enqueue({ ...target, files: [fileSource("a.bin", 10)] });
        await until(() => itemOf(store).state === "succeeded", "succeeded");
        expect(itemOf(store).files[0].fingerprint).toBeUndefined();
    });

    it("hashes only the file being matched when files are chosen again", async () => {
        const server = fakeServer();
        const first = buildEngine(server, { putPart: async () => new Promise(() => undefined) });
        await first.engine.enqueue({
            ...target,
            files: Array.from({ length: 20 }, (_v, i) => fileSource(`m/${i}.bin`, 10, 5, "same")),
        });
        await until(
            () => itemOf(first.store).files.filter((file: any) => file.fingerprint).length >= 4,
            "some fingerprints"
        );
        await first.persistence.flushNow();
        const records = await first.backend.all();
        let hashed = 0;
        const second = buildEngine(server, {
            fingerprint: async (blob: Blob) => {
                hashed += 1;
                return `fp:${blob.size}:${(blob as { tag?: string }).tag ?? ""}`;
            },
        });
        await second.backend.putMany(records);
        await second.engine.init();
        await until(() => itemOf(second.store).canResume === true, "canResume");
        // Only one of the 20 files is chosen again: only that one is hashed.
        second.engine.reselect(itemOf(second.store).id, [fileSource("m/0.bin", 10, 99, "same")]);
        await new Promise((resolve) => setTimeout(resolve, 30));
        expect(hashed).toBeLessThanOrEqual(1);
    });
});

describe("TransferEngine trigger result of a completed session (O3)", () => {
    const gaps = { totalFiles: 1500, workflows: [], otherWorkflows: 1 };

    it("reads the session once after it succeeds and keeps the files its triggers did not launch", async () => {
        const server = fakeServer();
        const { engine, store } = buildEngine(server, { triggerCheckDelayMs: 0 });
        await engine.enqueue({ ...target, files: [fileSource("a.bin", 100)] });
        server.extraView = { filesNotLaunchedByTriggers: gaps };
        await until(() => itemOf(store).state === "succeeded", "succeeded");
        await until(() => itemOf(store).filesNotLaunchedByTriggers === 1500, "trigger result");
    });

    const settle = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms));

    it("shows nothing when the API reports no such files", async () => {
        const server = fakeServer();
        const { engine, store } = buildEngine(server, { triggerCheckDelayMs: 20 });
        await engine.enqueue({ ...target, files: [fileSource("a.bin", 100)] });
        await until(() => itemOf(store).state === "succeeded", "succeeded");
        const gets = server.calls.filter((c) => c === "get").length;
        await settle(60);
        expect(server.calls.filter((c) => c === "get").length).toBe(gets + 1);
        expect(itemOf(store).filesNotLaunchedByTriggers).toBeUndefined();
    });

    it("shows nothing when the follow-up read fails", async () => {
        const server = fakeServer();
        const { engine, store } = buildEngine(server, { triggerCheckDelayMs: 20 });
        await engine.enqueue({ ...target, files: [fileSource("a.bin", 100)] });
        await until(() => itemOf(store).state === "succeeded", "succeeded");
        server.extraView = { filesNotLaunchedByTriggers: gaps };
        server.failNext.get = [Object.assign(new Error("gone"), { status: 404 })];
        await settle(60);
        expect(itemOf(store).filesNotLaunchedByTriggers).toBeUndefined();
        expect(itemOf(store).state).toBe("succeeded");
    });
});

describe("TransferEngine sessions held elsewhere (S2-M2)", () => {
    const view = (over: Record<string, unknown> = {}) => ({
        uploadId: "remote1",
        status: "OPEN",
        databaseId: "db1",
        assetId: "a1",
        createdAt: "2026-12-27T10:00:00Z",
        expiresAt: new Date(Date.now() + 3600_000).toISOString(),
        fileCount: 2,
        totalBytesDeclared: 300,
        counters: { filesDone: 1 },
        canResume: true,
        canAbort: true,
        ...over,
    });
    const rows = [
        { fileId: "f1", relativeKey: "dir/a.bin", sizeBytes: 100, partCount: 1, state: "DONE" },
        { fileId: "f2", relativeKey: "dir/b.bin", sizeBytes: 200, partCount: 1, state: "PENDING" },
    ];

    it("lists an open session this browser does not hold, from the API's flags only", async () => {
        const server = fakeServer();
        server.listed = [view({ canResume: false })];
        const { engine, store, persistence } = buildEngine(server);
        const markDirty = jest.spyOn(persistence, "markDirty");
        await engine.discoverRemote();
        const item = itemOf(store);
        expect(item.remote).toEqual({ fileCount: 2, filesDone: 1, totalBytes: 300 });
        expect(item.state).toBe("needsFiles");
        expect(item.canResume).toBe(false);
        expect(item.canAbort).toBe(true);
        expect(markDirty).not.toHaveBeenCalled();
        expect(store.getSnapshot().activeCount).toBe(0);
        expect(store.getSnapshot().needsAttention).toBe(false);
    });

    it("does not list a session the browser already holds, and drops a row whose session left the list", async () => {
        const server = fakeServer();
        const { engine, store } = buildEngine(server);
        await engine.enqueue({ ...target, files: [fileSource("a.bin", 100)] });
        server.listed = [view({ uploadId: "s1" }), view()];
        await engine.discoverRemote();
        expect(store.all().filter((i: any) => i.remote)).toHaveLength(1);
        server.listed = [];
        await engine.discoverRemote();
        expect(store.all().filter((i: any) => i.remote)).toHaveLength(0);
    });

    it("shows nothing when the list is refused", async () => {
        const server = fakeServer();
        server.failNext.list = [Object.assign(new Error("no"), { status: 403 })];
        const { engine, store } = buildEngine(server);
        await engine.discoverRemote();
        expect(store.all()).toHaveLength(0);
    });

    it("sends only the file the server lacks once the files are chosen", async () => {
        const server = fakeServer();
        server.listed = [view({ uploadId: "s1" })];
        // The other client registered both files on the server.
        const reg = await server.api.registerFiles("s1", [
            { relativeKey: "dir/a.bin", sizeBytes: 100 },
            { relativeKey: "dir/b.bin", sizeBytes: 200 },
        ]);
        server.fileStates[reg.files[0].fileId!] = "DONE";
        server.listedFiles = rows.map((row, i) => ({ ...row, fileId: reg.files[i].fileId }));
        const { engine, store } = buildEngine(server);
        await engine.discoverRemote();
        const id = itemOf(store).id;
        const adopted = await engine.adoptRemote(id);
        expect(adopted?.remote).toBeUndefined();
        expect(adopted?.files.map((f: any) => f.state)).toEqual(["done", "pending"]);
        // Only b.bin is chosen: a.bin is already on the server and needs no file.
        engine.reselect(id, [fileSource("dir/b.bin", 200)]);
        await until(() => itemOf(store).state === "succeeded" || server.sent.length > 0, "sent");
        expect(server.sent).toHaveLength(1);
    });

    it("lists the files still missing by name", async () => {
        const server = fakeServer();
        server.listed = [view({ uploadId: "s1" })];
        server.listedFiles = [
            {
                fileId: "f2",
                relativeKey: "dir/b.bin",
                sizeBytes: 200,
                partCount: 1,
                state: "PENDING",
            },
            {
                fileId: "f3",
                relativeKey: "dir/c.bin",
                sizeBytes: 200,
                partCount: 1,
                state: "PENDING",
            },
        ];
        const { engine, store } = buildEngine(server);
        await engine.discoverRemote();
        const id = itemOf(store).id;
        await engine.adoptRemote(id);
        engine.reselect(id, [fileSource("dir/b.bin", 200)]);
        expect(itemOf(store).message).toContain("dir/c.bin");
        expect(itemOf(store).state).toBe("needsFiles");
    });

    it("marks a chosen file of another size as changed, so only that file restarts", async () => {
        const server = fakeServer();
        server.listed = [view({ uploadId: "s1" })];
        server.listedFiles = [rows[1]];
        const { engine, store } = buildEngine(server);
        await engine.discoverRemote();
        const id = itemOf(store).id;
        await engine.adoptRemote(id);
        engine.reselect(id, [fileSource("dir/b.bin", 999)]);
        await until(() => itemOf(store).files[0].changed === true, "changed");
        expect(itemOf(store).files[0].state).toBe("failed");
    });

    it("cancels a session held elsewhere from its row", async () => {
        const server = fakeServer();
        server.listed = [view()];
        const { engine, store } = buildEngine(server);
        await engine.discoverRemote();
        await engine.cancel(itemOf(store).id);
        expect(server.calls).toContain("cancel");
        expect(itemOf(store).state).toBe("cancelled");
    });
});

describe("TransferEngine start again after expiry (S2-L10)", () => {
    it("starts a new session for the same files when this tab still holds them", async () => {
        const server = fakeServer();
        const { engine, store } = buildEngine(server);
        await engine.enqueue({ ...target, files: [fileSource("a.bin", 100)] });
        await until(() => itemOf(store).state === "succeeded", "succeeded");
        const item = itemOf(store);
        item.state = "expired";
        item.files[0].state = "pending";
        expect(await engine.startAgain(item.id)).toBe("queued");
        expect(server.calls.filter((c) => c === "create")).toHaveLength(2);
        expect(store.all().find((i: any) => i.id === item.id)).toBeUndefined();
    });

    it("asks for the files when the tab no longer holds them", async () => {
        const server = fakeServer();
        const { engine, store } = buildEngine(server);
        await engine.enqueue({ ...target, files: [fileSource("a.bin", 100)] });
        await until(() => itemOf(store).state === "succeeded", "succeeded");
        const item = itemOf(store);
        item.state = "expired";
        item.files[0].state = "pending";
        (engine as any).sources.delete(item.id);
        expect(await engine.startAgain(item.id)).toBe("needsFiles");
        expect(await engine.startAgain(item.id, [fileSource("a.bin", 100)])).toBe("queued");
    });
});

describe("TransferEngine answers of the session routes (R1-M1, R1-M3)", () => {
    const conflict = (code: string) =>
        Object.assign(new Error("conflict"), { status: 409, body: { code } });

    it("creates again with a fresh id when the request id belongs to a closed session", async () => {
        const server = fakeServer();
        server.failNext.create = [conflict("CLIENT_REQUEST_ID_USED")];
        const { engine, store } = buildEngine(server);
        const result = await engine.enqueue({ ...target, files: [fileSource("a.bin", 100)] });
        expect(result).toEqual({ kind: "queued", id: "item-2" });
        expect(server.calls.filter((c) => c === "create")).toHaveLength(2);
        await until(() => itemOf(store).state === "succeeded", "succeeded");
        expect(store.all()).toHaveLength(1);
    });

    it("stops with a clear error when the request id is open with other settings", async () => {
        const server = fakeServer();
        server.failNext.create = [conflict("CLIENT_REQUEST_ID_CONFLICT")];
        const { engine, store } = buildEngine(server);
        await expect(
            engine.enqueue({ ...target, files: [fileSource("a.bin", 100)] })
        ).rejects.toThrow(/already open/);
        expect(server.calls.filter((c) => c === "create")).toHaveLength(1);
        expect(store.all()).toHaveLength(0);
    });

    it("tells the user to try again in a minute when cancel meets a session that is finishing", async () => {
        const server = fakeServer();
        const { engine, store } = buildEngine(server);
        await engine.enqueue({ ...target, files: [fileSource("a.bin", 100)] });
        const item = itemOf(store);
        await until(() => item.state === "succeeded" || item.state === "finalizing", "end");
        item.state = "paused";
        item.canAbort = true;
        server.failNext.cancel = [conflict("SESSION_COMPLETING")];
        await engine.cancel(item.id);
        expect(item.message).toBe("Finishing up: try again in a minute.");
        expect(item.state).toBe("paused");
    });
});
