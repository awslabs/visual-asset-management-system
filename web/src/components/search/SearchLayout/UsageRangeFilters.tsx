/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import Checkbox from "@cloudscape-design/components/checkbox";
import DatePicker from "@cloudscape-design/components/date-picker";
import FormField from "@cloudscape-design/components/form-field";
import Grid from "@cloudscape-design/components/grid";
import Input from "@cloudscape-design/components/input";
import Select from "@cloudscape-design/components/select";
import SpaceBetween from "@cloudscape-design/components/space-between";
import { SearchFilters } from "../types";
import { datePickerStrings } from "../../../common/helpers/datePickerStrings";
import {
    LAST_UPLOAD_FILTER_LABEL,
    TOTAL_DOWNLOADS_FILTER_LABEL,
    USAGE_FILTER_OPERATORS,
} from "../../../common/constants/usageMetricsLabels";
import {
    USAGE_DOWNLOADS_FILTER,
    USAGE_LAST_UPLOAD_FILTER,
    UsageOperator,
} from "../utils/searchUsage";

interface UsageRangeFiltersProps {
    filters: SearchFilters;
    onFilterChange: (key: string, value: any) => void;
    loading?: boolean;
    recordType: "asset" | "file";
}

const OPERATOR_OPTIONS = [
    { label: USAGE_FILTER_OPERATORS.atLeast, value: ">" },
    { label: USAGE_FILTER_OPERATORS.atMost, value: "<" },
    { label: USAGE_FILTER_OPERATORS.equalTo, value: "=" },
    { label: USAGE_FILTER_OPERATORS.between, value: "between" },
];

const operatorOption = (operator: UsageOperator) =>
    OPERATOR_OPTIONS.find((option) => option.value === operator) || OPERATOR_OPTIONS[0];

/** A non-negative whole number from the box, or "" while it is empty or not a number. */
const parseCount = (text: string): number | "" => {
    if (text.trim() === "") return "";
    const value = Number(text);
    return Number.isInteger(value) && value >= 0 ? value : "";
};

/**
 * The Total Downloads filter (assets and files) and the Last Upload Date filter (assets only) of the
 * search sidebar's Advanced filters (#3103). Same control style as the other numeric and date filters:
 * a checkbox, an operator and the value boxes. Both are sent as a range the API answers; this decides
 * nothing about access.
 */
export const UsageRangeFilters: React.FC<UsageRangeFiltersProps> = ({
    filters,
    onFilterChange,
    loading = false,
    recordType,
}) => {
    const downloads = filters[USAGE_DOWNLOADS_FILTER];
    const lastUpload = filters[USAGE_LAST_UPLOAD_FILTER];
    const downloadsOperator: UsageOperator = downloads?.operator || ">";
    const uploadOperator: UsageOperator = lastUpload?.operator || ">";
    const downloadsValue = downloads?.value;
    const uploadValue = lastUpload?.value;
    const pair = (value: unknown): [any, any] =>
        Array.isArray(value) ? [value[0] ?? "", value[1] ?? ""] : ["", ""];
    const single = (value: unknown) => (Array.isArray(value) ? "" : value ?? "");

    return (
        <SpaceBetween direction="vertical" size="m">
            <FormField label={TOTAL_DOWNLOADS_FILTER_LABEL}>
                <SpaceBetween direction="vertical" size="s">
                    <Checkbox
                        onChange={({ detail }) =>
                            onFilterChange(
                                USAGE_DOWNLOADS_FILTER,
                                detail.checked ? { operator: ">", value: "" } : null
                            )
                        }
                        checked={!!downloads}
                        readOnly={loading}
                        data-testid="search-usage-downloads-toggle"
                    >
                        {TOTAL_DOWNLOADS_FILTER_LABEL}
                    </Checkbox>
                    {downloads && (
                        <Grid gridDefinition={[{ colspan: 5 }, { colspan: 7 }]}>
                            <Select
                                selectedOption={operatorOption(downloadsOperator)}
                                onChange={({ detail }) =>
                                    onFilterChange(USAGE_DOWNLOADS_FILTER, {
                                        operator: detail.selectedOption.value,
                                        value:
                                            detail.selectedOption.value === "between"
                                                ? ["", ""]
                                                : "",
                                    })
                                }
                                options={OPERATOR_OPTIONS}
                                readOnly={loading}
                                ariaLabel={`${TOTAL_DOWNLOADS_FILTER_LABEL} operator`}
                            />
                            {downloadsOperator === "between" ? (
                                <Grid gridDefinition={[{ colspan: 6 }, { colspan: 6 }]}>
                                    <Input
                                        type="number"
                                        inputMode="numeric"
                                        value={String(pair(downloadsValue)[0])}
                                        placeholder="From"
                                        ariaLabel="Total Downloads from"
                                        onChange={({ detail }) =>
                                            onFilterChange(USAGE_DOWNLOADS_FILTER, {
                                                operator: downloadsOperator,
                                                value: [
                                                    parseCount(detail.value),
                                                    pair(downloadsValue)[1],
                                                ],
                                            })
                                        }
                                    />
                                    <Input
                                        type="number"
                                        inputMode="numeric"
                                        value={String(pair(downloadsValue)[1])}
                                        placeholder="To"
                                        ariaLabel="Total Downloads to"
                                        onChange={({ detail }) =>
                                            onFilterChange(USAGE_DOWNLOADS_FILTER, {
                                                operator: downloadsOperator,
                                                value: [
                                                    pair(downloadsValue)[0],
                                                    parseCount(detail.value),
                                                ],
                                            })
                                        }
                                    />
                                </Grid>
                            ) : (
                                <Input
                                    type="number"
                                    inputMode="numeric"
                                    value={String(single(downloadsValue))}
                                    placeholder="Downloads"
                                    ariaLabel="Total Downloads"
                                    onChange={({ detail }) =>
                                        onFilterChange(USAGE_DOWNLOADS_FILTER, {
                                            operator: downloadsOperator,
                                            value: parseCount(detail.value),
                                        })
                                    }
                                />
                            )}
                        </Grid>
                    )}
                </SpaceBetween>
            </FormField>

            {recordType === "asset" && (
                <FormField label={LAST_UPLOAD_FILTER_LABEL}>
                    <SpaceBetween direction="vertical" size="s">
                        <Checkbox
                            onChange={({ detail }) =>
                                onFilterChange(
                                    USAGE_LAST_UPLOAD_FILTER,
                                    detail.checked ? { operator: ">", value: "" } : null
                                )
                            }
                            checked={!!lastUpload}
                            readOnly={loading}
                            data-testid="search-usage-lastupload-toggle"
                        >
                            {LAST_UPLOAD_FILTER_LABEL}
                        </Checkbox>
                        {lastUpload && (
                            <Grid gridDefinition={[{ colspan: 5 }, { colspan: 7 }]}>
                                <Select
                                    selectedOption={operatorOption(uploadOperator)}
                                    onChange={({ detail }) =>
                                        onFilterChange(USAGE_LAST_UPLOAD_FILTER, {
                                            operator: detail.selectedOption.value,
                                            value:
                                                detail.selectedOption.value === "between"
                                                    ? ["", ""]
                                                    : "",
                                        })
                                    }
                                    options={OPERATOR_OPTIONS}
                                    readOnly={loading}
                                    ariaLabel={`${LAST_UPLOAD_FILTER_LABEL} operator`}
                                />
                                {/* A read-only DatePicker drops focus, so each stays editable and
                                    ignores a change while a search runs (as the other date filters). */}
                                {uploadOperator === "between" ? (
                                    <Grid gridDefinition={[{ colspan: 6 }, { colspan: 6 }]}>
                                        <DatePicker
                                            onChange={({ detail }) => {
                                                if (loading) return;
                                                onFilterChange(USAGE_LAST_UPLOAD_FILTER, {
                                                    operator: uploadOperator,
                                                    value: [detail.value, pair(uploadValue)[1]],
                                                });
                                            }}
                                            value={String(pair(uploadValue)[0])}
                                            placeholder="Start date"
                                            i18nStrings={datePickerStrings("start date")}
                                        />
                                        <DatePicker
                                            onChange={({ detail }) => {
                                                if (loading) return;
                                                onFilterChange(USAGE_LAST_UPLOAD_FILTER, {
                                                    operator: uploadOperator,
                                                    value: [pair(uploadValue)[0], detail.value],
                                                });
                                            }}
                                            value={String(pair(uploadValue)[1])}
                                            placeholder="End date"
                                            i18nStrings={datePickerStrings("end date")}
                                        />
                                    </Grid>
                                ) : (
                                    <DatePicker
                                        onChange={({ detail }) => {
                                            if (loading) return;
                                            onFilterChange(USAGE_LAST_UPLOAD_FILTER, {
                                                operator: uploadOperator,
                                                value: detail.value,
                                            });
                                        }}
                                        value={String(single(uploadValue))}
                                        placeholder="Date"
                                        i18nStrings={datePickerStrings("date")}
                                    />
                                )}
                            </Grid>
                        )}
                    </SpaceBetween>
                </FormField>
            )}
        </SpaceBetween>
    );
};

export default UsageRangeFilters;
