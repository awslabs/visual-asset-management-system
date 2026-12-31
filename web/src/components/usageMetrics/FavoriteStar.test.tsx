/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The favorite star and the asset usage hook (#3103): nothing is requested with the switch off, the
 * star is a labeled pressed-state button, the change is optimistic and rolls back on a refusal, and a
 * second click while one is in flight is dropped.
 */

import React from "react";
import { act, render, renderHook, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useAssetUsage } from "./useAssetUsage";
import FavoriteStarButton from "./FavoriteStarButton";
import AssetUsagePanel, { usageRows } from "./AssetUsagePanel";
import { FAVORITES_BUSY_MESSAGE } from "../../services/UsageMetricsService";
import createWrapper from "@cloudscape-design/components/test-utils/dom";

const mockFetch = jest.fn();
const mockSet = jest.fn();
jest.mock("../../services/UsageMetricsService", () => ({
    ...jest.requireActual("../../services/UsageMetricsService"),
    fetchAssetMetrics: (...args: any[]) => mockFetch(...args),
    setAssetFavorite: (...args: any[]) => mockSet(...args),
}));

const mockToastError = jest.fn();
jest.mock("../../features/orchestration/components/ToastProvider", () => ({
    useToast: () => ({ error: mockToastError }),
}));

const METRICS = {
    dl: { count: 7, fileCount: 31, lastAt: "2026-12-26T10:00:00.000Z" },
    dlViewer: { count: 2 },
    ul: { count: 1, lastAt: "2026-12-20T08:00:00.000Z" },
    wf: { count: 3 },
    fav: { count: 4 },
};

beforeEach(() => {
    jest.clearAllMocks();
    mockFetch.mockResolvedValue([true, { metrics: METRICS, isFavorite: false }]);
});

describe("useAssetUsage", () => {
    it("requests nothing when the switch is off", async () => {
        const { result } = renderHook(() => useAssetUsage("d", "a", false));
        await act(async () => {});
        expect(mockFetch).not.toHaveBeenCalled();
        expect(result.current.metrics).toBeNull();
        await act(async () => {
            await result.current.toggleFavorite();
        });
        expect(mockSet).not.toHaveBeenCalled();
    });

    it("reads the counters and the caller's flag from one call", async () => {
        mockFetch.mockResolvedValue([true, { metrics: METRICS, isFavorite: true }]);
        const { result } = renderHook(() => useAssetUsage("d", "a", true));
        await waitFor(() => expect(result.current.loading).toBe(false));
        expect(mockFetch).toHaveBeenCalledTimes(1);
        expect(result.current.isFavorite).toBe(true);
        expect(result.current.metrics?.dl.count).toBe(7);
    });

    it("a failed read leaves no metrics and says failed, not zero", async () => {
        mockFetch.mockResolvedValue([false, "boom", 500]);
        const { result } = renderHook(() => useAssetUsage("d", "a", true));
        await waitFor(() => expect(result.current.failed).toBe(true));
        expect(result.current.metrics).toBeNull();
    });

    it("adds the favorite optimistically and keeps it on success", async () => {
        let finish: (value: any) => void = () => {};
        mockSet.mockReturnValue(new Promise((resolve) => (finish = resolve)));
        const { result } = renderHook(() => useAssetUsage("d", "a", true));
        await waitFor(() => expect(result.current.loading).toBe(false));
        let pending: Promise<string | null>;
        act(() => {
            pending = result.current.toggleFavorite();
        });
        // Before the API answers: star on, count up, toggle busy.
        expect(result.current.isFavorite).toBe(true);
        expect(result.current.metrics?.fav.count).toBe(5);
        expect(result.current.favoriteBusy).toBe(true);
        await act(async () => {
            finish([true, { isFavorite: true, changed: true }]);
            expect(await pending!).toBeNull();
        });
        expect(result.current.isFavorite).toBe(true);
        expect(result.current.favoriteBusy).toBe(false);
    });

    it("rolls the star and the count back when the API refuses", async () => {
        mockSet.mockResolvedValue([false, "Favorites are busy. Try again in a moment.", 429]);
        const { result } = renderHook(() => useAssetUsage("d", "a", true));
        await waitFor(() => expect(result.current.loading).toBe(false));
        let message: string | null = null;
        await act(async () => {
            message = await result.current.toggleFavorite();
        });
        expect(message).toBe(FAVORITES_BUSY_MESSAGE);
        expect(result.current.isFavorite).toBe(false);
        expect(result.current.metrics?.fav.count).toBe(4);
        expect(result.current.favoriteBusy).toBe(false);
    });

    it("drops a second toggle while one is in flight", async () => {
        mockSet.mockReturnValue(new Promise(() => {}));
        const { result } = renderHook(() => useAssetUsage("d", "a", true));
        await waitFor(() => expect(result.current.loading).toBe(false));
        act(() => {
            void result.current.toggleFavorite();
        });
        await act(async () => {
            await result.current.toggleFavorite();
        });
        expect(mockSet).toHaveBeenCalledTimes(1);
    });
});

const Star = ({ on = true }: { on?: boolean }) => {
    const usage = useAssetUsage("d", "a", on);
    return <FavoriteStarButton usage={usage} assetName="Widget" />;
};

describe("FavoriteStarButton", () => {
    it("starts its accessible name with the visible text, pressed or not (WCAG 2.5.3)", async () => {
        mockFetch.mockResolvedValue([true, { metrics: METRICS, isFavorite: false }]);
        const first = render(<Star />);
        const off = await screen.findByRole("button", { name: /Add Widget to your favorites/ });
        expect(off.getAttribute("aria-label")).toBe("Favorite (4): Add Widget to your favorites");
        first.unmount();
        mockFetch.mockResolvedValue([true, { metrics: METRICS, isFavorite: true }]);
        render(<Star />);
        const on = await screen.findByRole("button", { name: /Remove Widget from your favorites/ });
        expect(on.getAttribute("aria-label")).toBe(
            "Favorited (4): Remove Widget from your favorites"
        );
    });

    it("is a pressed-state button named for the asset, with the count in words", async () => {
        mockFetch.mockResolvedValue([true, { metrics: METRICS, isFavorite: true }]);
        render(<Star />);
        const button = await screen.findByRole("button", {
            name: /Remove Widget from your favorites/,
        });
        expect(button).toHaveAttribute("aria-pressed", "true");
        expect(screen.getByText("4 favorites")).toBeInTheDocument();
    });

    it("is a normal-size toggle button like Delete and Edit beside it, with text and a star", async () => {
        mockFetch.mockResolvedValue([true, { metrics: METRICS, isFavorite: false }]);
        const { container } = render(<Star />);
        const button = await screen.findByRole("button", { name: /Add Widget to your favorites/ });
        const toggle = createWrapper(container).findToggleButton()!;
        expect(toggle).not.toBeNull();
        // The icon variant has no text region; the normal variant (the header buttons' size, hit
        // target and focus ring) has one, holding the words and the count.
        expect(toggle.findTextRegion()!.getElement().textContent).toContain("Favorite");
        expect(toggle.findTextRegion()!.getElement().textContent).toContain("(4)");
        expect(toggle.isPressed()).toBe(false);
        expect(button.querySelector("svg")).not.toBeNull();
        expect(button.tagName).toBe("BUTTON");
    });

    it("says Favorited when pressed", async () => {
        mockFetch.mockResolvedValue([true, { metrics: METRICS, isFavorite: true }]);
        const { container } = render(<Star />);
        await screen.findByRole("button", { name: /Remove Widget from your favorites/ });
        const toggle = createWrapper(container).findToggleButton()!;
        expect(toggle.isPressed()).toBe(true);
        expect(toggle.findTextRegion()!.getElement().textContent).toContain("Favorited");
    });

    it("adds, then shows a dismissible toast when the API refuses", async () => {
        mockSet.mockResolvedValue([false, "You have reached the limit of 5000 favorites.", 409]);
        render(<Star />);
        const button = await screen.findByRole("button", { name: /Add Widget to your favorites/ });
        expect(button).toHaveAttribute("aria-pressed", "false");
        await userEvent.click(button);
        await waitFor(() =>
            expect(mockToastError).toHaveBeenCalledWith("Favorite update failed", {
                description: "You have reached the limit of 5000 favorites.",
            })
        );
        expect(
            screen.getByRole("button", { name: /Add Widget to your favorites/ })
        ).toHaveAttribute("aria-pressed", "false");
    });

    it("is disabled while a change is in flight", async () => {
        mockSet.mockReturnValue(new Promise(() => {}));
        render(<Star />);
        const button = await screen.findByRole("button", { name: /Add Widget to your favorites/ });
        await userEvent.click(button);
        await waitFor(() =>
            expect(screen.getByRole("button", { name: /Widget.*favorites/ })).toBeDisabled()
        );
    });

    it("shows Cloudscape's loading spinner in the button while a change is in flight", async () => {
        mockSet.mockReturnValue(new Promise(() => {}));
        const { container } = render(<Star />);
        const button = await screen.findByRole("button", { name: /Add Widget to your favorites/ });
        expect(createWrapper(container).findToggleButton()!.findLoadingIndicator()).toBeNull();
        await userEvent.click(button);
        await waitFor(() =>
            expect(
                createWrapper(container).findToggleButton()!.findLoadingIndicator()
            ).not.toBeNull()
        );
    });

    it("offers Retry as a button-sized link with an icon when the state is unknown", async () => {
        mockFetch.mockResolvedValue([true, { metrics: METRICS, isFavorite: null }]);
        const { container } = render(<Star />);
        const retry = await screen.findByRole("button", {
            name: "Retry reading your favorite state for Widget",
        });
        expect(retry.querySelector("svg")).not.toBeNull();
        const wrapper = createWrapper(container).findButton('[data-testid="favorite-retry"]')!;
        expect(wrapper.findTextRegion()!.getElement().textContent).toBe("Retry");
    });
});

describe("AssetUsagePanel", () => {
    const usage = (over: any = {}) => ({
        loading: false,
        metrics: METRICS,
        failed: false,
        isFavorite: false,
        favoriteBusy: false,
        toggleFavorite: jest.fn(),
        ...over,
    });

    it("is one icon; the popover lists counts and dates, and the actor only when the API sent it", async () => {
        const user = userEvent.setup();
        const { rerender } = render(<AssetUsagePanel usage={usage()} />);
        // Nothing is listed until the icon is opened: one row, one icon.
        expect(screen.queryByText("Downloads")).toBeNull();
        await user.click(screen.getByRole("button", { name: "Asset usage" }));
        expect(await screen.findByText("Downloads")).toBeInTheDocument();
        expect(screen.getAllByTestId("asset-usage-field")[3]).toHaveTextContent("7 (31 files)");
        expect(screen.queryByText(/by alice/)).toBeNull();
        rerender(
            <AssetUsagePanel
                usage={usage({
                    metrics: { ...METRICS, dl: { ...METRICS.dl, lastBy: "alice" } },
                })}
            />
        );
        expect(screen.getByText(/by alice/)).toBeInTheDocument();
    });

    it("lists all nine fields in the popover, with a long actor kept on one line", async () => {
        const user = userEvent.setup();
        render(
            <AssetUsagePanel
                usage={usage({
                    metrics: {
                        ...METRICS,
                        dl: { ...METRICS.dl, lastBy: "a.very.long.name@example.com" },
                    },
                })}
            />
        );
        await user.click(screen.getByRole("button", { name: "Asset usage" }));
        await screen.findByText("Downloads");
        for (const label of [
            "Downloads",
            "Viewer downloads",
            "Uploads",
            "Workflow runs",
            "Favorites",
            "Last workflow run",
            "Last download",
            "Last viewed",
            "Last upload",
        ]) {
            expect(screen.getByText(label)).toBeInTheDocument();
        }
        expect(screen.getAllByTestId("asset-usage-field")).toHaveLength(9);
        const actor = screen.getByTestId("usage-actor");
        expect(actor).toHaveTextContent("by a.very.long.name@example.com");
        expect(actor).toHaveAttribute("title", "by a.very.long.name@example.com");
        expect(actor).toHaveStyle({
            display: "block",
            textOverflow: "ellipsis",
            whiteSpace: "nowrap",
        });
    });

    it("says usage is not available in the popover after a failed read instead of showing zeros", async () => {
        const user = userEvent.setup();
        render(<AssetUsagePanel usage={usage({ metrics: null, failed: true })} />);
        expect(screen.getByTestId("usage-unavailable")).toBeInTheDocument();
        await user.click(screen.getByRole("button", { name: "Asset usage" }));
        expect(await screen.findByRole("status")).toHaveTextContent(/not available/);
        expect(screen.queryByText("Downloads")).toBeNull();
    });

    it("lists a dash for a metric that has not happened", () => {
        const rows = usageRows({ dl: { count: 0 } });
        expect(rows.find((r) => r.label === "Last upload")?.value).toBe("\u2014");
        expect(rows.find((r) => r.label === "Downloads")?.value).toBe("0");
    });
});

describe("an unknown favorite state", () => {
    it("is null from the API when the favorites row could not be read, with the counters kept", async () => {
        mockFetch.mockResolvedValue([true, { metrics: METRICS, isFavorite: null }]);
        const { result } = renderHook(() => useAssetUsage("d", "a", true));
        await waitFor(() => expect(result.current.loading).toBe(false));
        expect(result.current.isFavorite).toBeNull();
        expect(result.current.metrics?.dl.count).toBe(7);
        await act(async () => {
            expect(await result.current.toggleFavorite()).toBeNull();
        });
        expect(mockSet).not.toHaveBeenCalled();
    });

    it("shows the star disabled with an accessible name and a Retry that reads again", async () => {
        mockFetch
            .mockResolvedValueOnce([true, { metrics: METRICS, isFavorite: null }])
            .mockResolvedValueOnce([true, { metrics: METRICS, isFavorite: true }]);
        render(<Star />);
        const unknown = await screen.findByRole("button", {
            name: /Your favorite state for Widget is not known/,
        });
        expect(unknown).toBeDisabled();
        await userEvent.click(
            screen.getByRole("button", { name: "Retry reading your favorite state for Widget" })
        );
        expect(
            await screen.findByRole("button", { name: /Remove Widget from your favorites/ })
        ).toHaveAttribute("aria-pressed", "true");
        expect(mockFetch).toHaveBeenCalledTimes(2);
    });

    it("disables the star after a failed metrics read", async () => {
        mockFetch.mockResolvedValue([false, "boom", 500]);
        render(<Star />);
        expect(
            await screen.findByRole("button", {
                name: /Your favorite state for Widget is not known/,
            })
        ).toBeDisabled();
    });
});

describe("moving between assets", () => {
    const Wrapper = ({ asset }: { asset: string }) => {
        const usage = useAssetUsage("d", asset, true);
        return <FavoriteStarButton usage={usage} assetName={asset} />;
    };

    it("ignores a favorite answer for the asset that was left, and keeps the new asset's busy flag", async () => {
        let finishA: (value: any) => void = () => {};
        mockFetch.mockResolvedValue([true, { metrics: METRICS, isFavorite: false }]);
        mockSet.mockReturnValueOnce(new Promise((resolve) => (finishA = resolve)));
        const { rerender } = render(<Wrapper asset="a1" />);
        await userEvent.click(
            await screen.findByRole("button", { name: /Add a1 to your favorites/ })
        );
        rerender(<Wrapper asset="a2" />);
        const second = await screen.findByRole("button", { name: /Add a2 to your favorites/ });
        // A late answer for a1 must not change a2's star or count.
        mockSet.mockReturnValueOnce(new Promise(() => {}));
        await userEvent.click(second);
        await act(async () => {
            finishA([true, { isFavorite: true, changed: true }]);
        });
        const pending = screen.getByRole("button", { name: /a2/ });
        expect(pending).toBeDisabled();
        expect(screen.getByText("5 favorites")).toBeInTheDocument();
    });

    it("does not show the first asset's state when the second asset's read fails", async () => {
        mockFetch.mockResolvedValueOnce([true, { metrics: METRICS, isFavorite: true }]);
        const { rerender } = render(<Wrapper asset="a1" />);
        await screen.findByRole("button", { name: /Remove a1 from your favorites/ });
        mockFetch.mockResolvedValueOnce([false, "boom", 500]);
        rerender(<Wrapper asset="a2" />);
        const star = await screen.findByRole("button", {
            name: /Your favorite state for a2 is not known/,
        });
        expect(star).toHaveAttribute("aria-pressed", "false");
    });
});

describe("the busy flag across assets", () => {
    it("a late answer for the previous asset does not free the new asset's in-flight toggle", async () => {
        let finishA: (value: any) => void = () => {};
        mockFetch.mockResolvedValue([true, { metrics: METRICS, isFavorite: false }]);
        const { result, rerender } = renderHook(({ asset }) => useAssetUsage("d", asset, true), {
            initialProps: { asset: "a1" },
        });
        await waitFor(() => expect(result.current.isFavorite).toBe(false));
        mockSet.mockReturnValueOnce(new Promise((resolve) => (finishA = resolve)));
        act(() => {
            void result.current.toggleFavorite();
        });
        rerender({ asset: "a2" });
        await waitFor(() => expect(result.current.isFavorite).toBe(false));
        mockSet.mockReturnValueOnce(new Promise(() => {}));
        act(() => {
            void result.current.toggleFavorite();
        });
        expect(mockSet).toHaveBeenCalledTimes(2);
        await act(async () => {
            finishA([true, { isFavorite: true, changed: true }]);
        });
        // a2's toggle is still in flight: a further call is dropped, not sent.
        await act(async () => {
            await result.current.toggleFavorite();
        });
        expect(mockSet).toHaveBeenCalledTimes(2);
        expect(result.current.favoriteBusy).toBe(true);
    });
});
