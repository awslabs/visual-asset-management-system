/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { useEffect, useMemo, useRef, useState } from "react";
import { TRANSFER_SPEED_WINDOW_MS } from "../../common/constants/transfers";
import { PANEL_COPY, assetDisplayName } from "../../transfers/copy";
import {
    DOWNLOAD_TERMINAL_STATES,
    type DownloadSnapshot,
    type DownloadState,
} from "../../transfers/downloads";
import { itemBytes } from "../../transfers/store";
import { TERMINAL_STATES, TransferSnapshot, TransferState } from "../../transfers/types";
import { useToast } from "../orchestration/components/ToastProvider";

export interface AggregateProgress {
    done: number;
    total: number;
    percent: number;
    /** Bytes per second over the last window, or null while there is too little to say. */
    speed: number | null;
    /** Seconds left at that speed, or null. */
    etaSeconds: number | null;
    /** True while an unfinished upload waits for the connection: no speed or time left is shown. */
    offline: boolean;
}

/** Totals over the unfinished transfers, with a speed and time left averaged over a short window. */
export function useAggregateProgress(
    snapshot: TransferSnapshot,
    downloads?: DownloadSnapshot
): AggregateProgress {
    const totals = useMemo(() => {
        let done = 0;
        let total = 0;
        let offline = false;
        for (const item of snapshot.items) {
            if (TERMINAL_STATES.includes(item.state)) continue;
            if (item.state === "offline") offline = true;
            const bytes = itemBytes(item);
            done += bytes.done;
            total += bytes.total;
        }
        // The downloads the queue tracks count in the same total (#2938).
        done += downloads?.openBytesDone ?? 0;
        total += downloads?.openBytesTotal ?? 0;
        return { done, total, offline };
    }, [snapshot, downloads]);
    const samples = useRef<{ at: number; done: number }[]>([]);
    const [rate, setRate] = useState<{ speed: number | null; etaSeconds: number | null }>({
        speed: null,
        etaSeconds: null,
    });

    useEffect(() => {
        const now = Date.now();
        const list = samples.current;
        // Offline: the old rate is stale. Show none and start the window over when the link returns.
        if (totals.offline) {
            list.length = 0;
            setRate({ speed: null, etaSeconds: null });
            return;
        }
        // A drop means a transfer left the unfinished set or restarted: start the window over.
        if (list.length && totals.done < list[list.length - 1].done) list.length = 0;
        list.push({ at: now, done: totals.done });
        while (list.length > 1 && now - list[0].at > TRANSFER_SPEED_WINDOW_MS) list.shift();
        const first = list[0];
        const seconds = (now - first.at) / 1000;
        if (list.length < 2 || seconds < 1 || totals.done <= first.done) {
            setRate({ speed: null, etaSeconds: null });
            return;
        }
        const speed = (totals.done - first.done) / seconds;
        setRate({ speed, etaSeconds: (totals.total - totals.done) / speed });
    }, [totals]);

    return {
        ...totals,
        percent: totals.total === 0 ? 0 : Math.floor((totals.done / totals.total) * 100),
        ...rate,
    };
}

const TOASTED: Partial<Record<TransferState, "success" | "error" | "info" | "warning">> = {
    succeeded: "success",
    failed: "error",
    cancelled: "info",
    expired: "warning",
};

/**
 * Raises one toast, through the app's toast layer, when a transfer this tab watched ends. A transfer
 * that was already finished when it first appeared (loaded from storage) raises nothing.
 */
export function useTransferToasts(snapshot: TransferSnapshot): void {
    const toast = useToast();
    const seen = useRef(new Map<string, TransferState>());
    useEffect(() => {
        for (const item of snapshot.items) {
            const before = seen.current.get(item.id);
            seen.current.set(item.id, item.state);
            const variant = TOASTED[item.state];
            if (!variant || before === undefined || before === item.state) continue;
            if (TERMINAL_STATES.includes(before)) continue;
            const title = PANEL_COPY.toast[item.state as keyof typeof PANEL_COPY.toast];
            toast.notify(variant, title, { description: assetDisplayName(item) });
        }
        const ids = new Set(snapshot.items.map((item) => item.id));
        for (const id of Array.from(seen.current.keys())) if (!ids.has(id)) seen.current.delete(id);
    }, [snapshot, toast]);
}

const DOWNLOAD_TOASTED: Partial<Record<DownloadState, "success" | "error" | "info">> = {
    succeeded: "success",
    failed: "error",
    cancelled: "info",
};

/**
 * One toast, through the app's toast layer, when a download this tab watched ends (#2938). An item
 * that was already finished when it first appeared, as an interrupted one is after a reload, raises
 * nothing.
 */
export function useDownloadToasts(downloads: DownloadSnapshot): void {
    const toast = useToast();
    const seen = useRef(new Map<string, DownloadState>());
    useEffect(() => {
        for (const item of downloads.items) {
            const before = seen.current.get(item.id);
            seen.current.set(item.id, item.state);
            const variant = DOWNLOAD_TOASTED[item.state];
            if (!variant || before === undefined || before === item.state) continue;
            if (DOWNLOAD_TERMINAL_STATES.includes(before)) continue;
            toast.notify(variant, PANEL_COPY.downloadToast[item.state as "succeeded"], {
                description: item.fileName,
            });
        }
        const ids = new Set(downloads.items.map((item) => item.id));
        for (const id of Array.from(seen.current.keys())) if (!ids.has(id)) seen.current.delete(id);
    }, [downloads, toast]);
}
