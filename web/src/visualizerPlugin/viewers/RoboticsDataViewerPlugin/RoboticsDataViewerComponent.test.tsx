/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The host component presigns every selected file under its own database and asset and frames the
 * Lichtblick app with the URLs in the iframe's fragment. A presigned URL is a bearer credential:
 * it must never sit in the query string of the framed page's request (CloudFront and ALB access
 * logs record it) and never reach the console. A file the caller may not read is that file's state;
 * the other files still open.
 */

import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import { act } from "@testing-library/react";
import { apiClient } from "../../../services/apiClient";
import {
    QUARANTINE_REFUSAL_BODY,
    QUARANTINE_REFUSAL_MESSAGE,
    QUARANTINE_REFUSAL_STATUS,
} from "../../core/quarantineRefusal.testdata";
import { DATASET_URL_DENIED_MESSAGE } from "../../core/useDatasetUrls";
import RoboticsDataViewerComponent, { ROBOTICS_RELOAD_NOTICE } from "./RoboticsDataViewerComponent";
import { checkSelection, fileNameOf, wholeFileOverLimitMessage } from "./roboticsDeepLink";
import { DEFAULT_BASE_PATH, parseDeepLink } from "./roboticsDeepLink";

const mockDownloadAsset = jest.fn();
jest.mock("../../../services/APIService", () => ({
    downloadAsset: (...args: any[]) => mockDownloadAsset(...args),
    isRequestBlocked: () => false,
}));
jest.mock("../../../services/apiClient", () => ({
    apiClient: { get: jest.fn(), post: jest.fn(), put: jest.fn(), del: jest.fn() },
    isRequestBlocked: () => false,
}));

const signed = (assetId: string, key: string) =>
    `https://s3.us-east-1.amazonaws.com/bucket/${assetId}${key}` +
    "?X-Amz-Algorithm=AWS4-HMAC-SHA256&X-Amz-Credential=ASIAEXAMPLE%2F20261023%2Fus-east-1" +
    "%2Fs3%2Faws4_request&X-Amz-Security-Token=abc%2B%2F%3D&X-Amz-Signature=deadbeef";

/** Presigns like the API: a signed URL per file, or the failure tuple with its HTTP status. */
const presignWith =
    (failures: Record<string, number> = {}) =>
    async ({ assetId, key }: any) =>
        key in failures
            ? [false, `request failed for ${key}`, failures[key]]
            : [true, signed(assetId, key)];

const baseProps = {
    assetId: "asset-1",
    databaseId: "db-1",
    viewerMode: "wide",
    onViewerModeChange: () => undefined,
};

const file = (key: string, assetId = "asset-1", databaseId = "db-1") => ({
    filename: key.slice(1),
    key,
    isDirectory: false,
    assetId,
    databaseId,
});

const iframeSrc = async (): Promise<string> => {
    const frame = await screen.findByTestId("robotics-viewer-iframe");
    return frame.getAttribute("src") ?? "";
};

const consoleCalls = () =>
    [console.log, console.warn, console.error, console.info, console.debug]
        .flatMap((fn) => (fn as jest.Mock).mock.calls)
        .map((args) => args.map(String).join(" "));

beforeEach(() => {
    mockDownloadAsset.mockReset();
    mockDownloadAsset.mockImplementation(presignWith());
    for (const level of ["log", "warn", "error", "info", "debug"] as const) {
        jest.spyOn(console, level).mockImplementation(() => undefined);
    }
});

afterEach(() => {
    jest.restoreAllMocks();
});

describe("RoboticsDataViewerComponent", () => {
    it("frames the app with the signed URL after # only", async () => {
        render(<RoboticsDataViewerComponent {...baseProps} assetKey="/logs/run.mcap" />);
        const src = await iframeSrc();
        const [beforeHash] = src.split("#");
        expect(beforeHash).toBe(DEFAULT_BASE_PATH);
        expect(beforeHash).not.toContain("?");
        expect(parseDeepLink(src)).toEqual(
            expect.objectContaining({
                source: "vams-remote",
                urls: [signed("asset-1", "/logs/run.mcap")],
            })
        );
    });

    it("never writes a signed URL to the console", async () => {
        render(
            <RoboticsDataViewerComponent
                {...baseProps}
                multiFileKeys={["/a.mcap", "/b.mcap"]}
                multiFiles={[file("/a.mcap"), file("/b.mcap")]}
            />
        );
        await iframeSrc();
        expect(consoleCalls().filter((line) => line.includes("X-Amz"))).toEqual([]);
    });

    it("presigns each file under its own database and asset", async () => {
        render(
            <RoboticsDataViewerComponent
                {...baseProps}
                assetVersionId="asset-version-7"
                multiFileKeys={["/a.mcap", "/b.mcap"]}
                multiFiles={[file("/a.mcap"), file("/b.mcap", "asset-2", "db-2")]}
            />
        );
        const src = await iframeSrc();
        expect(mockDownloadAsset).toHaveBeenCalledTimes(2);
        expect(mockDownloadAsset).toHaveBeenCalledWith(
            expect.objectContaining({
                databaseId: "db-1",
                assetId: "asset-1",
                key: "/a.mcap",
                assetVersionId: "asset-version-7",
                downloadType: "assetFile",
            })
        );
        // The asset version names a version of asset-1; it is not applied to another asset's file.
        const second = mockDownloadAsset.mock.calls.find(([params]) => params.key === "/b.mcap")[0];
        expect(second).toEqual(
            expect.objectContaining({ databaseId: "db-2", assetId: "asset-2", key: "/b.mcap" })
        );
        expect(second.assetVersionId).toBeUndefined();
        expect(parseDeepLink(src).urls).toEqual([
            signed("asset-1", "/a.mcap"),
            signed("asset-2", "/b.mcap"),
        ]);
    });

    it("opens the readable files and names each file it could not open", async () => {
        mockDownloadAsset.mockImplementation(presignWith({ "/b.mcap": 403, "/c.mcap": 410 }));
        render(
            <RoboticsDataViewerComponent
                {...baseProps}
                multiFileKeys={["/a.mcap", "/b.mcap", "/c.mcap"]}
                multiFiles={[file("/a.mcap"), file("/b.mcap", "asset-2"), file("/c.mcap")]}
            />
        );
        const src = await iframeSrc();
        expect(parseDeepLink(src).urls).toEqual([signed("asset-1", "/a.mcap")]);
        const banner = await screen.findByTestId("robotics-viewer-file-errors");
        expect(banner.textContent).toContain("b.mcap");
        expect(banner.textContent).toContain("do not have permission");
        expect(banner.textContent).toContain("c.mcap");
        expect(banner.textContent).toContain("archived");
        expect(banner.textContent).not.toContain("a.mcap");
    });

    it("renders no iframe when no file could be prepared", async () => {
        mockDownloadAsset.mockImplementation(presignWith({ "/a.mcap": 404, "/b.mcap": 403 }));
        render(
            <RoboticsDataViewerComponent
                {...baseProps}
                multiFileKeys={["/a.mcap", "/b.mcap"]}
                multiFiles={[file("/a.mcap"), file("/b.mcap")]}
            />
        );
        const error = await screen.findByTestId("robotics-viewer-error");
        expect(error.textContent).toContain("None of the selected files");
        expect(error.textContent).toContain("could not be found");
        expect(error.textContent).toContain("do not have permission");
        expect(screen.queryByTestId("robotics-viewer-iframe")).toBeNull();
    });

    it("names a refused download in the shared wording: 403 permission, 401 sign in (#1211)", async () => {
        mockDownloadAsset.mockImplementation(presignWith({ "/a.mcap": 403 }));
        const { unmount } = render(
            <RoboticsDataViewerComponent {...baseProps} assetKey="/a.mcap" />
        );
        const denied = await screen.findByTestId("robotics-viewer-error");
        expect(denied.textContent).toContain(
            "You do not have permission to view or download this file."
        );
        unmount();

        mockDownloadAsset.mockImplementation(presignWith({ "/a.mcap": 401 }));
        render(<RoboticsDataViewerComponent {...baseProps} assetKey="/a.mcap" />);
        const signedOut = await screen.findByTestId("robotics-viewer-error");
        expect(signedOut.textContent).toContain(
            "Your session has expired. Sign in again to view this file."
        );
        expect(signedOut.textContent).not.toContain("permission");
    });

    it("shows a single file's failure as that file's state", async () => {
        mockDownloadAsset.mockImplementation(presignWith({ "/run.bag": 410 }));
        render(<RoboticsDataViewerComponent {...baseProps} assetKey="/run.bag" />);
        const error = await screen.findByTestId("robotics-viewer-error");
        expect(error.textContent).toContain("archived");
        expect(screen.queryByTestId("robotics-viewer-iframe")).toBeNull();
    });

    it.each([
        [["/a.mcap", "/b.bag"], /different types/],
        [["/a.bag", "/b.bag"], /one file at a time/],
        [["/a.ulg", "/b.ulg"], /one file at a time/],
    ])("refuses %j before requesting any URL", async (keys, message) => {
        render(
            <RoboticsDataViewerComponent
                {...baseProps}
                multiFileKeys={keys}
                multiFiles={keys.map((key) => file(key))}
            />
        );
        const error = await screen.findByTestId("robotics-viewer-error");
        expect(error.textContent).toMatch(message);
        expect(screen.queryByTestId("robotics-viewer-iframe")).toBeNull();
        expect(mockDownloadAsset).not.toHaveBeenCalled();
    });

    it("opens a .db3 by whole download with the configured size limit", async () => {
        render(
            <RoboticsDataViewerComponent
                {...baseProps}
                assetKey="/bags/run_0.db3"
                customParameters={{
                    basePath: "/viewers/robotics/index.html",
                    maxWholeFileBytes: 52428800,
                }}
            />
        );
        const link = parseDeepLink(await iframeSrc());
        expect(link.source).toBe("vams-download");
        expect(link.maxBytes).toBe("52428800");
        expect(link.urls).toEqual([signed("asset-1", "/bags/run_0.db3")]);
    });

    it("keeps the whole-file limit at 1 GiB when no override is configured", async () => {
        render(<RoboticsDataViewerComponent {...baseProps} assetKey="/flight.ulog" />);
        const link = parseDeepLink(await iframeSrc());
        expect(link.source).toBe("vams-download");
        expect(link.maxBytes).toBe("1073741824");
    });

    it("passes the pinned file version when one is viewed", async () => {
        render(<RoboticsDataViewerComponent {...baseProps} assetKey="/run.mcap" versionId="v-3" />);
        await iframeSrc();
        await waitFor(() =>
            expect(mockDownloadAsset).toHaveBeenCalledWith(
                expect.objectContaining({ key: "/run.mcap", versionId: "v-3" })
            )
        );
    });
});

describe("RoboticsDataViewerComponent whole-file limit", () => {
    const MiB = 1024 * 1024;
    const sized = (key: string, size?: number) => ({ ...file(key), size });

    it("refuses a split bag over the limit before requesting any URL, naming each file", async () => {
        render(
            <RoboticsDataViewerComponent
                {...baseProps}
                multiFileKeys={["/bag/run_0.db3", "/bag/run_1.db3"]}
                multiFiles={[
                    sized("/bag/run_0.db3", 600 * MiB),
                    sized("/bag/run_1.db3", 600 * MiB),
                ]}
            />
        );
        const error = await screen.findByTestId("robotics-viewer-error");
        expect(error.textContent).toBe(
            "The selected files are 1.2 GiB together (run_0.db3 600 MiB, run_1.db3 600 MiB), " +
                "larger than the 1 GiB limit for files opened by whole download."
        );
        expect(mockDownloadAsset).not.toHaveBeenCalled();
        expect(screen.queryByTestId("robotics-viewer-iframe")).toBeNull();
    });

    it("applies the configured limit", async () => {
        render(
            <RoboticsDataViewerComponent
                {...baseProps}
                multiFileKeys={["/a.db3", "/b.db3"]}
                multiFiles={[sized("/a.db3", 30 * MiB), sized("/b.db3", 30 * MiB)]}
                customParameters={{ maxWholeFileBytes: 50 * MiB }}
            />
        );
        const error = await screen.findByTestId("robotics-viewer-error");
        expect(error.textContent).toContain("larger than the 50 MiB limit");
        expect(mockDownloadAsset).not.toHaveBeenCalled();
    });

    it("opens a whole-file selection within the limit", async () => {
        render(
            <RoboticsDataViewerComponent
                {...baseProps}
                multiFileKeys={["/a.db3", "/b.db3"]}
                multiFiles={[sized("/a.db3", 512 * MiB), sized("/b.db3", 512 * MiB)]}
            />
        );
        const link = parseDeepLink(await iframeSrc());
        expect(link.source).toBe("vams-download");
        expect(link.urls).toHaveLength(2);
    });

    it("leaves a selection with an unknown size to the viewer's own check", async () => {
        render(
            <RoboticsDataViewerComponent
                {...baseProps}
                multiFileKeys={["/a.db3", "/b.db3"]}
                multiFiles={[sized("/a.db3", 2048 * MiB), sized("/b.db3")]}
            />
        );
        const link = parseDeepLink(await iframeSrc());
        expect(link.maxBytes).toBe("1073741824");
        expect(mockDownloadAsset).toHaveBeenCalledTimes(2);
    });

    it("does not limit range-read files", async () => {
        render(
            <RoboticsDataViewerComponent
                {...baseProps}
                multiFileKeys={["/a.mcap", "/b.mcap"]}
                multiFiles={[sized("/a.mcap", 2048 * MiB), sized("/b.mcap", 2048 * MiB)]}
            />
        );
        expect(parseDeepLink(await iframeSrc()).source).toBe("vams-remote");
    });
});

describe("RoboticsDataViewerComponent dataset mode", () => {
    const post = apiClient.post as jest.Mock;
    let generation = 0;
    const mint = () =>
        post.mockImplementation(async (_p: string, opts: any) => {
            generation += 1;
            const n = generation;
            return {
                expiresIn: 60,
                files: opts.body.keys.map((k: any) => ({
                    key: k.key,
                    success: true,
                    downloadUrl: `https://s3.example${k.key}?X-Amz-Signature=x&gen=${n}`,
                })),
            };
        });
    const sized = (key: string, size?: number) => ({ ...file(key), size });
    const dataset = (files: any[], extra: any = {}) =>
        render(
            <RoboticsDataViewerComponent
                {...baseProps}
                datasetMode
                datasetFiles={files}
                {...extra}
            />
        );
    const expiry = (source?: any) =>
        act(async () => {
            const frame = (await screen.findByTestId(
                "robotics-viewer-iframe"
            )) as HTMLIFrameElement;
            window.dispatchEvent(
                new MessageEvent("message", {
                    data: { type: "vams-robotics-url-expired" },
                    origin: window.location.origin,
                    source: source ?? frame.contentWindow,
                })
            );
        });

    beforeEach(() => {
        jest.useFakeTimers();
        post.mockReset();
        generation = 0;
        mint();
    });
    afterEach(() => {
        jest.useRealTimers();
    });

    it("applies checkSelection to datasetFiles", async () => {
        dataset([file("/a.mcap"), file("/b.bag")]);
        const error = await screen.findByTestId("robotics-viewer-error");
        expect(error.textContent).toContain(
            (checkSelection(["/a.mcap", "/b.bag"]) as { message: string }).message
        );
        expect(post).not.toHaveBeenCalled();
    });

    it("applies the whole-file total cap", async () => {
        const MiB = 1024 * 1024;
        const files = [sized("/r/a.db3", 600 * MiB), sized("/r/b.db3", 600 * MiB)];
        dataset(files, { customParameters: { maxWholeFileBytes: 1024 * MiB } });
        const error = await screen.findByTestId("robotics-viewer-error");
        expect(error.textContent).toContain(
            wholeFileOverLimitMessage(
                files.map((f) => ({ name: fileNameOf(f.key), size: f.size })),
                1024 * MiB
            ) as string
        );
    });

    it("takes URLs from the hook, not downloadAsset", async () => {
        dataset([file("/a.mcap"), file("/b.mcap")]);
        const src = await iframeSrc();
        expect(mockDownloadAsset).not.toHaveBeenCalled();
        expect(parseDeepLink(src).urls).toEqual([
            "https://s3.example/a.mcap?X-Amz-Signature=x&gen=1",
            "https://s3.example/b.mcap?X-Amz-Signature=x&gen=1",
        ]);
    });

    it("shows each file's refusal when the mint is refused", async () => {
        post.mockImplementation(async () => {
            const error: any = new Error("refused");
            error.status = QUARANTINE_REFUSAL_STATUS;
            error.body = QUARANTINE_REFUSAL_BODY;
            throw error;
        });
        const files = [file("/a.mcap"), file("/b.mcap")];
        dataset(files);
        const error = await screen.findByTestId("robotics-viewer-error");
        files.forEach((f) =>
            expect(error.textContent).toContain(
                `${f.filename} could not be opened: ${QUARANTINE_REFUSAL_MESSAGE}`
            )
        );
        expect(screen.queryByTestId("robotics-viewer-iframe")).toBeNull();
    });

    it("an expiry message re-mints and reloads with fresh URLs", async () => {
        dataset([file("/a.mcap")]);
        expect(await iframeSrc()).toContain("gen%3D1");
        await expiry();
        await waitFor(() => expect(post).toHaveBeenCalledTimes(2));
        expect(await iframeSrc()).toContain("gen%3D2");
        expect(screen.getByText(ROBOTICS_RELOAD_NOTICE)).toBeInTheDocument();
    });

    it("ignores a message from another origin", async () => {
        dataset([file("/a.mcap")]);
        const before = await iframeSrc();
        await act(async () => {
            const frame = screen.getByTestId("robotics-viewer-iframe") as HTMLIFrameElement;
            window.dispatchEvent(
                new MessageEvent("message", {
                    data: { type: "vams-robotics-url-expired" },
                    origin: "https://other.example",
                    source: frame.contentWindow,
                })
            );
        });
        expect(post).toHaveBeenCalledTimes(1);
        expect(await iframeSrc()).toBe(before);
    });

    it("ignores a message from another window", async () => {
        dataset([file("/a.mcap")]);
        await iframeSrc();
        await expiry(window);
        expect(post).toHaveBeenCalledTimes(1);
    });

    it("the timer re-mints without a reload", async () => {
        dataset([file("/a.mcap")]);
        const before = await iframeSrc();
        await act(async () => {
            await jest.advanceTimersByTimeAsync(30_000);
        });
        expect(post).toHaveBeenCalledTimes(2);
        expect(await iframeSrc()).toBe(before);
        expect(screen.queryByText(ROBOTICS_RELOAD_NOTICE)).toBeNull();
    });

    it("mid-session expiry at expiresIn=60 starts over with the notice", async () => {
        dataset([file("/a.mcap")]);
        await iframeSrc();
        await act(async () => {
            await jest.advanceTimersByTimeAsync(61_000);
        });
        expect(post).toHaveBeenCalledTimes(3);
        await expiry();
        expect(post).toHaveBeenCalledTimes(3);
        expect(await iframeSrc()).toContain("gen%3D3");
        expect(screen.getByText(ROBOTICS_RELOAD_NOTICE)).toBeInTheDocument();
    });

    it("a second expiry message within 30 s of the reload shows the refusal and makes no third call", async () => {
        const files = [file("/a.mcap")];
        dataset(files);
        await iframeSrc();
        await expiry();
        await waitFor(() => expect(post).toHaveBeenCalledTimes(2));
        expect(await iframeSrc()).toContain("gen%3D2");
        await act(async () => {
            await jest.advanceTimersByTimeAsync(10_000);
        });
        await expiry();
        expect(post).toHaveBeenCalledTimes(2);
        expect(await iframeSrc()).toContain("gen%3D2");
        expect(
            await screen.findByText(
                `${files[0].filename} could not be opened: ${DATASET_URL_DENIED_MESSAGE}`
            )
        ).toBeInTheDocument();
    });
});
