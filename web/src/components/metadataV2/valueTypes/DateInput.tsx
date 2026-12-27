/*
 * Copyright 2022 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React, { useState, useEffect } from "react";
import { DatePicker, SpaceBetween, FormField } from "@cloudscape-design/components";
import { datePickerStrings } from "../../../common/helpers/datePickerStrings";

interface DateInputProps {
    value: string;
    onChange: (value: string) => void;
    placeholder?: string;
    disabled?: boolean;
    invalid?: boolean;
    ariaLabel?: string;
    error?: string;
}

export const DateInput: React.FC<DateInputProps> = ({
    value,
    onChange,
    placeholder = "YYYY-MM-DD",
    disabled = false,
    invalid = false,
    ariaLabel = "Date input",
    error,
}) => {
    const [dateValue, setDateValue] = useState("");

    // Parse the string value into date format
    useEffect(() => {
        if (value && value.trim() !== "") {
            try {
                // Try to parse ISO date string
                const date = new Date(value);
                if (!isNaN(date.getTime())) {
                    // A date field represents the written day, even if an API value
                    // includes a time zone offset that crosses midnight in UTC.
                    const writtenDate = value.match(/^\d{4}-\d{2}-\d{2}(?=$|[Tt ])/);
                    if (writtenDate) {
                        setDateValue(writtenDate[0]);
                        return;
                    }

                    // Keep the UTC fallback for other parseable formats.
                    const year = date.getUTCFullYear();
                    const month = String(date.getUTCMonth() + 1).padStart(2, "0");
                    const day = String(date.getUTCDate()).padStart(2, "0");
                    setDateValue(`${year}-${month}-${day}`);
                } else {
                    setDateValue("");
                }
            } catch (error) {
                setDateValue("");
            }
        } else {
            setDateValue("");
        }
    }, [value]);

    const handleDateChange = (newValue: string) => {
        setDateValue(newValue);

        if (newValue) {
            try {
                // Convert to ISO string format for storage
                const date = new Date(newValue + "T00:00:00.000Z");
                if (!isNaN(date.getTime())) {
                    onChange(date.toISOString());
                } else {
                    onChange("");
                }
            } catch (error) {
                onChange("");
            }
        } else {
            onChange("");
        }
    };

    return (
        <FormField errorText={error}>
            <DatePicker
                value={dateValue}
                onChange={({ detail }) => handleDateChange(detail.value)}
                placeholder={placeholder}
                disabled={disabled}
                invalid={invalid}
                ariaLabel={ariaLabel}
                expandToViewport={true}
                i18nStrings={datePickerStrings(
                    ariaLabel === "Date input" ? "date" : `date for ${ariaLabel}`
                )}
            />
        </FormField>
    );
};

export default DateInput;
