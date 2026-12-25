/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The usage metric registry as the CDK code sees it. The source of truth is the Python registry
 * (backend/backend/common/usageMetricsRegistry.py); usageMetricsRegistry.json is its checked-in
 * export, and a backend test fails when the two disagree. The search mapping builder and the
 * metrics sync consumer (a later slice) generate their fields from these lists, and the aggregator
 * Lambda's grants and alarms need no per-metric code.
 */
import registryJson from "./usageMetricsRegistry.json";

export interface UsageMetricExtraCounter {
    name: string;
    attribute: string;
    entities: string[];
    source: string;
}

export interface UsageMetricDefinition {
    id: string;
    label: string;
    entities: string[];
    producer: "queue" | "direct";
    countAttribute: string;
    lastAtAttribute: string | null;
    lastByAttribute: string | null;
    fileRows: boolean;
    extraCounters: UsageMetricExtraCounter[];
    searchCountField: string;
    searchLastAtField: string | null;
}

export const USAGE_METRICS: UsageMetricDefinition[] =
    registryJson.metrics as unknown as UsageMetricDefinition[];

/** Every counter and last-* attribute the usage metrics table can carry, in registry order. */
export function usageMetricAttributeNames(): string[] {
    const names: string[] = [];
    for (const metric of USAGE_METRICS) {
        names.push(metric.countAttribute);
        for (const extra of metric.extraCounters) {
            names.push(extra.attribute);
        }
        if (metric.lastAtAttribute) names.push(metric.lastAtAttribute);
        if (metric.lastByAttribute) names.push(metric.lastByAttribute);
    }
    return names;
}
