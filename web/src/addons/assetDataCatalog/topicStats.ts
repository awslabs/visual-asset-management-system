/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The per-topic health statistics of a bag: the `topic_stats` column of `file_index` holds them as JSON
 * (backendPipelines/system/assetDataCatalog/lambda/catalogTopicStats.py writes it). The text comes from a file the
 * user catalogued, so it is parsed defensively: anything that is not the expected shape gives no entries.
 */

export interface TopicStat {
    topic: string;
    messageCount: number;
    firstTimeNs: bigint | null;
    lastTimeNs: bigint | null;
    maxGapNs: bigint;
    outOfOrderCount: number;
    clockJumpCount: number;
    rateHz: number | null;
}

export interface ParsedTopicStats {
    topics: TopicStat[];
    /** The bag has more topics than the stored document holds. */
    truncated: boolean;
}

const isCount = (value: unknown): value is number =>
    typeof value === "number" && Number.isSafeInteger(value) && value >= 0;

function nanoseconds(value: unknown): bigint | null {
    if (typeof value === "number" && Number.isSafeInteger(value)) return BigInt(value);
    return null;
}

/** The entries of a `topic_stats` value; an absent or unreadable value gives none. */
export function parseTopicStats(text: unknown): ParsedTopicStats {
    const none: ParsedTopicStats = { topics: [], truncated: false };
    if (typeof text !== "string" || text === "") return none;
    let document: any;
    try {
        document = JSON.parse(text);
    } catch {
        return none;
    }
    if (!document || typeof document !== "object" || !Array.isArray(document.topics)) return none;
    const topics: TopicStat[] = [];
    for (const entry of document.topics) {
        if (
            !entry ||
            typeof entry.topic !== "string" ||
            !isCount(entry.message_count) ||
            !isCount(entry.out_of_order_count) ||
            !isCount(entry.clock_jump_count)
        ) {
            continue;
        }
        topics.push({
            topic: entry.topic,
            messageCount: entry.message_count,
            firstTimeNs: nanoseconds(entry.first_time_ns),
            lastTimeNs: nanoseconds(entry.last_time_ns),
            maxGapNs: nanoseconds(entry.max_gap_ns) ?? BigInt(0),
            outOfOrderCount: entry.out_of_order_count,
            clockJumpCount: entry.clock_jump_count,
            rateHz:
                typeof entry.rate_hz === "number" && Number.isFinite(entry.rate_hz)
                    ? entry.rate_hz
                    : null,
        });
    }
    return { topics, truncated: document.truncated === true };
}

/** A duration in nanoseconds in the unit that reads best: `250 ms`, `5.0 s`, `2.0 h`. */
export function formatGap(ns: bigint): string {
    const value = Number(ns);
    if (value < 1_000) return `${value} ns`;
    if (value < 1_000_000) return `${(value / 1_000).toFixed(1)} µs`;
    if (value < 1_000_000_000) return `${(value / 1_000_000).toFixed(1)} ms`;
    if (value < 3_600_000_000_000) return `${(value / 1_000_000_000).toFixed(1)} s`;
    return `${(value / 3_600_000_000_000).toFixed(1)} h`;
}

export function formatRate(rate: number | null): string {
    if (rate === null) return "-";
    return `${rate >= 100 ? rate.toFixed(0) : rate.toFixed(1)} Hz`;
}

/** A bag time in nanoseconds since the epoch as an ISO string; a value outside the date range is shown in ns. */
export function formatTime(ns: bigint | null): string {
    if (ns === null) return "-";
    const ms = Number(ns / BigInt(1_000_000));
    const date = new Date(ms);
    return Number.isNaN(date.getTime()) ? `${ns} ns` : date.toISOString();
}

/** Whether a topic shows a problem: out-of-order messages or clock jumps. */
export function topicNeedsAttention(topic: TopicStat): boolean {
    return topic.outOfOrderCount > 0 || topic.clockJumpCount > 0;
}
