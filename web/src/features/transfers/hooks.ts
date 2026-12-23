/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { useEffect, useMemo, useRef, useState } from "react";
import { TRANSFER_SPEED_WINDOW_MS } from "../../common/constants/transfers";
import { PANEL_COPY, assetDisplayName } from "../../transfers/copy";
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
}

/** Totals over the unfinished transfers, with a speed and time left averaged over a short window. */
export function useAggregateProgress(snapshot: TransferSnapshot): AggregateProgress {
    const totals = useMemo(() => {
        let done = 0;
        let total = 0;
        for (const item of snapshot.items) {
            if (TERMINAL_STATES.includes(item.state)) continue;
            const bytes = itemBytes(item);
            done += bytes.done;
            total += bytes.total;
        }
        return { done, total };
    }, [snapshot]);
    const samples = useRef<{ at: number; done: number }[]>([]);
    const [rate, setRate] = useState<{ speed: number | null; etaSeconds: number | null }>({
        speed: null,
        etaSeconds: null,
    });

    useEffect(() => {
        const now = Date.now();
        const list = samples.current;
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
