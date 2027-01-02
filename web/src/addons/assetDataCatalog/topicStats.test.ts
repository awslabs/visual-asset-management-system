/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import {
    formatGap,
    formatRate,
    formatTime,
    parseTopicStats,
    topicNeedsAttention,
} from "./topicStats";

const entry = (over: Record<string, unknown> = {}) => ({
    topic: "/imu",
    message_count: 10,
    first_time_ns: 1_700_000_000_000_000_000,
    last_time_ns: 1_700_000_009_000_000_000,
    max_gap_ns: 1_000_000_000,
    out_of_order_count: 0,
    clock_jump_count: 0,
    rate_hz: 1.111111,
    ...over,
});
const doc = (topics: unknown[], truncated = false) =>
    JSON.stringify({ version: 1, truncated, topics });

describe("parseTopicStats", () => {
    test("reads each topic's statistics", () => {
        const { topics, truncated } = parseTopicStats(doc([entry(), entry({ topic: "/gps" })]));
        expect(truncated).toBe(false);
        expect(topics.map((t) => t.topic)).toEqual(["/imu", "/gps"]);
        expect(topics[0].messageCount).toBe(10);
        expect(topics[0].maxGapNs).toBe(BigInt(1_000_000_000));
        expect(topics[0].rateHz).toBeCloseTo(1.111111);
    });

    test("carries the truncated flag", () => {
        expect(parseTopicStats(doc([entry()], true)).truncated).toBe(true);
    });

    test.each([null, undefined, "", "not json", "[]", "{}", '{"topics":3}', 7])(
        "gives no entry for %p",
        (value) => {
            expect(parseTopicStats(value).topics).toEqual([]);
        }
    );

    test("skips an entry of the wrong shape and keeps the rest", () => {
        const { topics } = parseTopicStats(
            doc([
                entry({ topic: 5 }),
                entry({ message_count: -1 }),
                entry({ out_of_order_count: "2" }),
                null,
                entry({ topic: "/ok", rate_hz: null, first_time_ns: null }),
            ])
        );
        expect(topics.map((t) => t.topic)).toEqual(["/ok"]);
        expect(topics[0].rateHz).toBeNull();
        expect(topics[0].firstTimeNs).toBeNull();
    });

    test("a hostile topic name is kept as text, never interpreted", () => {
        const { topics } = parseTopicStats(doc([entry({ topic: "<img src=x onerror=alert(1)>" })]));
        expect(topics[0].topic).toBe("<img src=x onerror=alert(1)>");
    });
});

describe("formatting", () => {
    test("gaps pick a readable unit", () => {
        expect(formatGap(BigInt(12))).toBe("12 ns");
        expect(formatGap(BigInt(2_500))).toBe("2.5 µs");
        expect(formatGap(BigInt(250_000_000))).toBe("250.0 ms");
        expect(formatGap(BigInt(5_000_000_000))).toBe("5.0 s");
        expect(formatGap(BigInt(7_200_000_000_000))).toBe("2.0 h");
    });

    test("rates", () => {
        expect(formatRate(null)).toBe("-");
        expect(formatRate(9.87)).toBe("9.9 Hz");
        expect(formatRate(250.4)).toBe("250 Hz");
    });

    test("times", () => {
        expect(formatTime(null)).toBe("-");
        expect(formatTime(BigInt(0))).toBe("1970-01-01T00:00:00.000Z");
        expect(formatTime(BigInt("9000000000000000000000"))).toMatch(/ns$/);
    });

    test("a topic needs attention for out-of-order messages or clock jumps only", () => {
        const base = parseTopicStats(doc([entry()])).topics[0];
        expect(topicNeedsAttention(base)).toBe(false);
        expect(topicNeedsAttention({ ...base, outOfOrderCount: 1 })).toBe(true);
        expect(topicNeedsAttention({ ...base, clockJumpCount: 1 })).toBe(true);
    });
});
