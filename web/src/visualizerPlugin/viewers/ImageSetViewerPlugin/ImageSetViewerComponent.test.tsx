/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";

jest.mock("../../../services/apiClient", () => ({
    apiClient: { get: jest.fn(), post: jest.fn(), put: jest.fn(), del: jest.fn() },
    isRequestBlocked: () => false,
}));
jest.mock("../../../services/APIService", () => ({
    downloadAsset: jest.fn(),
    isRequestBlocked: () => false,
}));

import { apiClient } from "../../../services/apiClient";
import { downloadAsset } from "../../../services/APIService";
import { clearPresignedUrlCache } from "../../core/presignedFetch";
import {
    QUARANTINE_REFUSAL_BODY,
    QUARANTINE_REFUSAL_MESSAGE,
    QUARANTINE_REFUSAL_STATUS,
    QUARANTINE_REFUSED_DOWNLOAD,
} from "../../core/quarantineRefusal.testdata";
import ImageSetViewerComponent, {
    IMAGE_LINK_BLOCK,
    IMAGE_UNAVAILABLE_MESSAGE,
} from "./ImageSetViewerComponent";

const post = apiClient.post as jest.Mock;
const download = downloadAsset as jest.Mock;

let observers: { callback: (e: any[]) => void; element: Element; disconnect: jest.Mock }[] = [];
/** Marks every watched element visible, or only the ones the predicate accepts. */
function show(predicate: (el: Element) => boolean = () => true) {
    act(() => {
        observers
            .filter((o) => predicate(o.element))
            .forEach((o) => o.callback([{ isIntersecting: true, target: o.element }]));
    });
}

/** Marks every watched element as out of the viewport. */
function hide() {
    act(() => {
        observers.forEach((o) => o.callback([{ isIntersecting: false, target: o.element }]));
    });
}

let generation = 0;
function mint() {
    post.mockImplementation(async (_p: string, opts: any) => {
        generation += 1;
        const n = generation;
        return {
            expiresIn: 60,
            files: opts.body.keys.map((k: any) => ({
                key: k.key,
                success: true,
                downloadUrl: `https://s3.example${k.key}?gen=${n}`,
            })),
        };
    });
}

const png = (name: string, key = `/${name}`) => ({
    filename: name,
    key,
    isDirectory: false,
    assetId: "a1",
    databaseId: "db1",
});
const props = (extra: any = {}): any => ({
    assetId: "a1",
    databaseId: "db1",
    viewerMode: "wide",
    onViewerModeChange: () => undefined,
    ...extra,
});

beforeEach(() => {
    jest.spyOn(console, "log").mockImplementation(() => undefined);
    jest.spyOn(console, "error").mockImplementation(() => undefined);
    observers = [];
    (global as any).IntersectionObserver = jest.fn().mockImplementation((callback) => {
        const entry = { callback, element: undefined as any, disconnect: jest.fn() };
        observers.push(entry);
        return {
            observe: (el: Element) => {
                entry.element = el;
            },
            disconnect: entry.disconnect,
            unobserve: jest.fn(),
        };
    });
    post.mockReset();
    download.mockReset();
    clearPresignedUrlCache();
    generation = 0;
    mint();
});
afterEach(() => jest.restoreAllMocks());

describe("ImageSetViewerComponent dataset mode", () => {
    it("mints nothing until a tile is near, and draws only the near tiles", async () => {
        render(
            <ImageSetViewerComponent
                {...props({ datasetMode: true, datasetFiles: [png("a.png"), png("b.png")] })}
            />
        );
        expect(post).not.toHaveBeenCalled();
        show((el) => el.textContent?.includes("a.png") === true);
        await screen.findByAltText("a.png preview");
        expect(post).toHaveBeenCalledTimes(1);
        expect(screen.queryByAltText("b.png preview")).toBeNull();
    });

    it("a 1,500-image set mints once per block of tiles that came near, never per tile", async () => {
        const files = Array.from({ length: 1500 }, (_, i) => png(`i${i}.png`));
        render(<ImageSetViewerComponent {...props({ datasetMode: true, datasetFiles: files })} />);
        expect(post).not.toHaveBeenCalled();
        // The first screenful: 30 tiles near, which touches two blocks.
        show((el) => {
            const n = Number(/i(\d+)\.png/.exec(el.textContent ?? "")?.[1]);
            return n < 30;
        });
        await waitFor(() => expect(post).toHaveBeenCalledTimes(2));
        post.mock.calls.forEach((c) =>
            expect(c[1].body.keys.length).toBeLessThanOrEqual(IMAGE_LINK_BLOCK)
        );
        // Every tile near at once: at most one request per block.
        show();
        await waitFor(() => expect(post).toHaveBeenCalledTimes(Math.ceil(1500 / IMAGE_LINK_BLOCK)));
        await act(async () => {
            await Promise.resolve();
        });
        expect(post.mock.calls.length).toBeLessThanOrEqual(Math.ceil(1500 / IMAGE_LINK_BLOCK));
    });

    it("a tile that leaves the viewport releases its image and comes back without a new mint", async () => {
        render(
            <ImageSetViewerComponent
                {...props({ datasetMode: true, datasetFiles: [png("a.png")] })}
            />
        );
        show();
        await screen.findByAltText("a.png preview");
        hide();
        await waitFor(() => expect(screen.queryByAltText("a.png preview")).toBeNull());
        show();
        expect(await screen.findByAltText("a.png preview")).toBeInTheDocument();
        expect(post).toHaveBeenCalledTimes(1);
    });

    it("a file whose key has an empty segment is requested as given", async () => {
        render(
            <ImageSetViewerComponent
                {...props({ datasetMode: true, datasetFiles: [png("x.png", "//x.png")] })}
            />
        );
        show();
        await screen.findByAltText("x.png preview");
        expect(post.mock.calls[0][1].body.keys).toEqual([{ key: "//x.png" }]);
    });

    it('each tile\'s alt is "<filename> preview"', async () => {
        render(
            <ImageSetViewerComponent
                {...props({ datasetMode: true, datasetFiles: [png("a.png")] })}
            />
        );
        show();
        expect(await screen.findByAltText("a.png preview")).toBeInTheDocument();
    });

    it("an image whose onerror fires re-mints and reloads", async () => {
        render(
            <ImageSetViewerComponent
                {...props({ datasetMode: true, datasetFiles: [png("a.png")] })}
            />
        );
        show();
        const img = (await screen.findByAltText("a.png preview")) as HTMLImageElement;
        expect(img.src).toContain("gen=1");
        await act(async () => {
            fireEvent.error(img);
        });
        await waitFor(() =>
            expect((screen.getByAltText("a.png preview") as HTMLImageElement).src).toContain(
                "gen=2"
            )
        );
        expect(post).toHaveBeenCalledTimes(2);
    });

    it('a second error for the same mint shows "Image unavailable" without a third call', async () => {
        render(
            <ImageSetViewerComponent
                {...props({ datasetMode: true, datasetFiles: [png("a.png")] })}
            />
        );
        show();
        const img = (await screen.findByAltText("a.png preview")) as HTMLImageElement;
        await act(async () => {
            fireEvent.error(img);
        });
        await waitFor(() =>
            expect((screen.getByAltText("a.png preview") as HTMLImageElement).src).toContain(
                "gen=2"
            )
        );
        await act(async () => {
            fireEvent.error(screen.getByAltText("a.png preview"));
        });
        expect(await screen.findByText(IMAGE_UNAVAILABLE_MESSAGE)).toBeInTheDocument();
        expect(post).toHaveBeenCalledTimes(2);
    });

    it("opens the lightbox on click", async () => {
        render(
            <ImageSetViewerComponent
                {...props({ datasetMode: true, datasetFiles: [png("a.png")] })}
            />
        );
        show();
        await screen.findByAltText("a.png preview");
        fireEvent.click(screen.getByRole("button", { name: "Open a.png" }));
        const close = await screen.findByRole("button", { name: "Close" });
        expect(screen.getByAltText("a.png")).toBeInTheDocument();
        fireEvent.click(close);
        await waitFor(() => expect(screen.queryByAltText("a.png")).toBeNull());
    });

    it("shows a refused mint as the API answered", async () => {
        post.mockRejectedValue({
            status: QUARANTINE_REFUSAL_STATUS,
            body: QUARANTINE_REFUSAL_BODY,
        });
        render(
            <ImageSetViewerComponent
                {...props({ datasetMode: true, datasetFiles: [png("a.png")] })}
            />
        );
        show();
        expect(await screen.findByText(QUARANTINE_REFUSAL_MESSAGE)).toBeInTheDocument();
    });
});

describe("ImageSetViewerComponent visualize mode", () => {
    it("signs each visible image with getPresignedFileUrl", async () => {
        download.mockResolvedValue([true, "https://s3.example/a.png?x=1"]);
        render(
            <ImageSetViewerComponent
                {...props({ multiFiles: [png("a.png"), png("b.png")], assetKey: "/a.png" })}
            />
        );
        show((el) => el.textContent?.includes("a.png") === true);
        await screen.findByAltText("a.png preview");
        expect(download).toHaveBeenCalledTimes(1);
        expect(download.mock.calls[0][0].key).toBe("/a.png");
    });

    it("shows the API's refusal", async () => {
        download.mockResolvedValue(QUARANTINE_REFUSED_DOWNLOAD);
        render(<ImageSetViewerComponent {...props({ multiFiles: [png("a.png")] })} />);
        show();
        expect(await screen.findByText(QUARANTINE_REFUSAL_MESSAGE)).toBeInTheDocument();
    });
});
