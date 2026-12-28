/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

// Test support for the transfer queue: a fake session API, a fake part sender and an engine wired to
// them. Not imported by app code.

import { RESERVED_FOLDER_NAMES } from "../common/constants/transfers";
import { CrossTabCoordinator } from "./crossTab";
import { TransferEngine } from "./engine";
import { MemoryBackend, TransferPersistence } from "./persistence";
import { StreamScheduler } from "./scheduler";
import type { SessionApi } from "./sessionApi";
import { TransferStore } from "./store";
import type { FileSource } from "./types";

export const PART = 5 * 1024 * 1024;

/** `tag` stands for the file's bytes: two sources of one size with different tags differ in content. */
export function fileSource(name: string, size: number, modified = 1000, tag = ""): FileSource {
    return {
        relativeKey: name,
        sizeBytes: size,
        lastModified: modified,
        getFile: async () => Object.assign(new Blob([new Uint8Array(size)]), { tag }),
    };
}

export interface FakeServer {
    api: SessionApi;
    calls: string[];
    sent: { url: string; size: number }[];
    /** The body of every create call. */
    createBodies: any[];
    status: string;
    failNext: Record<string, any[]>;
    /** Answers a batch complete call with per-file results instead of `completed` for each. */
    completeScript?: (ids: string[], call: number) => any[];
    /** The state the file list reports for a file (default UPLOADED). */
    fileStates: Record<string, string>;
    /** The bodies of every several-files part URL call. */
    multiRequests: { fileId: string; partNumbers?: number[]; missing?: boolean }[][];
    /** Answer 400 to a several-files call that asks in missing mode, as a server that lacks it would. */
    rejectMissingMulti?: boolean;
    /** The file ids the server has registered, in order. */
    fileIds: string[];
    /** Sessions the list route answers with (started elsewhere): a view each. */
    listed: any[];
    /** When set, the file list answers with these rows (a session another client registered). */
    listedFiles?: any[];
    /** Called after a register call, with the file ids it created. */
    afterRegister?: (ids: string[]) => void;
    /** Extra fields the session GET answers with. */
    extraView?: Record<string, unknown>;
}

/** An in-memory server that follows the routes' response shapes. */
export function fakeServer(options: { canResume?: boolean; canAbort?: boolean } = {}): FakeServer {
    const files = new Map<string, { relativeKey: string; size: number; parts: number }>();
    const completed = new Set<string>();
    const FINISHED = ["DONE", "UPLOADED", "MOVING", "SKIPPED"];
    const stateOf = (fileId: string) =>
        server.fileStates[fileId] ?? (completed.has(fileId) ? "UPLOADED" : "PENDING");
    /** The answer the real route gives for a file that is not pending: 409 with its state. */
    const notPending = (fileId: string) => {
        if (!FINISHED.includes(stateOf(fileId))) return;
        throw Object.assign(new Error("The file is not in a state that allows this"), {
            status: 409,
            body: { state: stateOf(fileId) },
        });
    };
    const server: FakeServer = {
        calls: [],
        sent: [],
        createBodies: [],
        status: "OPEN",
        failNext: {},
        fileStates: {},
        multiRequests: [],
        fileIds: [],
        listed: [],
        api: undefined as unknown as SessionApi,
    };
    const hit = async (name: string) => {
        server.calls.push(name);
        const queue = server.failNext[name];
        if (queue && queue.length) throw queue.shift();
    };
    server.api = {
        create: async (body: any) => {
            server.createBodies.push(body);
            await hit("create");
            return {
                sessionId: "s1",
                expiresAt: new Date(Date.now() + 3600_000).toISOString(),
                partSizeBytes: PART,
                completionMode: "autoMove",
                canResume: options.canResume ?? true,
                canAbort: options.canAbort ?? true,
                limits: { maxFilesPerRegisterCall: 100, maxUrlsPerCall: 500 },
            };
        },
        list: async () => {
            await hit("list");
            return { sessions: server.listed };
        },
        get: async () => {
            await hit("get");
            return {
                uploadId: "s1",
                status: server.status,
                expiresAt: "",
                fileCount: files.size,
                canResume: options.canResume ?? true,
                canAbort: options.canAbort ?? true,
                ...(server.extraView ?? {}),
            };
        },
        registerFiles: async (_id: string, list: any[]) => {
            await hit("registerFiles");
            const created: string[] = [];
            const answer = {
                registered: list.length,
                files: list.map((file) => {
                    const fileId = `f${String(files.size).padStart(25, "0")}`;
                    const parts = file.sizeBytes === 0 ? 0 : Math.ceil(file.sizeBytes / PART);
                    files.set(fileId, {
                        relativeKey: file.relativeKey,
                        size: file.sizeBytes,
                        parts,
                    });
                    // As the server does (#1528): a folder named like system data is stored, with a notice.
                    const reserved = String(file.relativeKey)
                        .split("/")
                        .slice(0, -1)
                        .find((segment) => RESERVED_FOLDER_NAMES.includes(segment));
                    return {
                        relativeKey: file.relativeKey,
                        fileId,
                        status: "registered" as const,
                        partCount: parts,
                        partSizeBytes: PART,
                        ...(reserved
                            ? { notices: [{ code: "reservedFolderNotIndexed", segment: reserved }] }
                            : {}),
                    };
                }),
            };
            for (const entry of answer.files) {
                created.push(entry.fileId);
                server.fileIds.push(entry.fileId);
            }
            server.afterRegister?.(created);
            return answer;
        },
        listFiles: async () => {
            await hit("listFiles");
            if (server.listedFiles) return { status: server.status, files: server.listedFiles };
            return {
                status: server.status,
                files: [...files.keys()].map((fileId) => ({
                    fileId,
                    relativeKey: files.get(fileId)!.relativeKey,
                    sizeBytes: files.get(fileId)!.size,
                    partCount: files.get(fileId)!.parts,
                    partSizeBytes: PART,
                    state: stateOf(fileId),
                })),
            };
        },
        partUrls: async (_id: string, fileId: string, request: any) => {
            await hit("partUrls");
            notPending(fileId);
            const file = files.get(fileId)!;
            const numbers: number[] = request.partNumbers
                ? request.partNumbers
                : Array.from({ length: file.parts }, (_v, i) => i + 1).filter(
                      (n) => n >= (request.fromPart ?? 1)
                  );
            const slice = numbers.slice(0, request.count ?? 500);
            return {
                fileId,
                partCount: file.parts,
                partSizeBytes: PART,
                partsPresent: request.missing ? 0 : undefined,
                urls: slice.map((n) => ({
                    partNumber: n,
                    url: `https://bucket.example/obj?X-Amz-Signature=secret${n}`,
                    contentLength: Math.min(PART, file.size - (n - 1) * PART),
                })),
            };
        },
        partUrlsForFiles: async (
            _id: string,
            list: { fileId: string; partNumbers?: number[]; missing?: boolean }[]
        ) => {
            await hit("partUrlsForFiles");
            server.multiRequests.push(list);
            if (server.rejectMissingMulti && list.some((entry) => entry.missing)) {
                throw Object.assign(new Error("Validation error"), { status: 400 });
            }
            return {
                files: list.map((entry) =>
                    FINISHED.includes(stateOf(entry.fileId))
                        ? { fileId: entry.fileId, error: "state" }
                        : {
                              fileId: entry.fileId,
                              partSizeBytes: PART,
                              ...(entry.missing ? { partsPresent: 0 } : {}),
                              urls: (
                                  entry.partNumbers ??
                                  Array.from(
                                      { length: files.get(entry.fileId)!.parts },
                                      (_v, i) => i + 1
                                  )
                              ).map((n) => ({
                                  partNumber: n,
                                  url: `https://bucket.example/obj?X-Amz-Signature=secret${entry.fileId}${n}`,
                                  contentLength: Math.min(
                                      PART,
                                      files.get(entry.fileId)!.size - (n - 1) * PART
                                  ),
                              })),
                          }
                ),
            };
        },
        completeFile: async (_id: string, fileId: string) => ({ fileId, status: "completed" }),
        completeFiles: async (_id: string, ids: string[]) => {
            await hit("completeFiles");
            if (server.completeScript) {
                const call = server.calls.filter((c) => c === "completeFiles").length;
                const answers = server.completeScript(ids, call);
                for (const entry of answers) {
                    if (entry.status === "completed" || entry.status === "queued")
                        completed.add(entry.fileId);
                }
                return { files: answers };
            }
            ids.forEach((id) => completed.add(id));
            return {
                files: ids.map((fileId) => ({
                    fileId,
                    status: "completed",
                    state: "UPLOADED",
                    httpStatus: 200,
                })),
            };
        },
        completeSession: async () => {
            await hit("completeSession");
            server.status = "COMPLETED";
            return { status: "COMPLETING" };
        },
        skipFile: async () => ({ state: "SKIPPED" }),
        cancel: async () => {
            await hit("cancel");
            server.status = "CANCELLED";
            return { status: "CANCELLED" };
        },
    } as SessionApi;
    return server;
}

export function buildEngine(
    server: FakeServer,
    overrides: Partial<ConstructorParameters<typeof TransferEngine>[0]> = {}
) {
    const store = new TransferStore();
    const backend = new MemoryBackend();
    const persistence = new TransferPersistence(backend, ((fn: () => void) =>
        setTimeout(fn, 0)) as any);
    const scheduler = new StreamScheduler();
    const crossTab = new CrossTabCoordinator({ channelFactory: () => null, locks: null });
    let counter = 0;
    const engine = new TransferEngine({
        api: server.api,
        store,
        persistence,
        scheduler,
        crossTab,
        putPart: async (url, body) => {
            server.sent.push({ url, size: body.size });
        },
        fingerprint: async (blob: Blob) =>
            `fp:${blob.size}:${(blob as { tag?: string }).tag ?? ""}`,
        userId: () => "user-1",
        sessionsEnabled: () => true,
        checkSession: async () => true,
        sleep: async () => undefined,
        random: () => 0,
        newId: () => `item-${++counter}`,
        ...overrides,
    });
    return { engine, store, backend, persistence, scheduler, crossTab };
}

/** Wait until a condition holds, yielding to the event loop between checks. */
export async function until(check: () => boolean, label = "condition"): Promise<void> {
    for (let i = 0; i < 400; i++) {
        if (check()) return;
        await new Promise((resolve) => setTimeout(resolve, 5));
    }
    throw new Error(`Timed out waiting for ${label}`);
}
