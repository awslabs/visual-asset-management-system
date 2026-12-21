/*
 * Copyright 2024 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { storedVersionEntryKey } from "../versionFilePath";

/**
 * Normalize path to the form a version entry is sent, stored and compared in
 * @param path Path to normalize
 * @returns "x" for "/x" or "x", and "//x" for "//x" (the key with an empty segment after the location)
 */
export const normalizePath = (path: string): string => storedVersionEntryKey(path);

/**
 * Format file size for display
 * @param size File size in bytes
 * @returns Formatted file size string
 */
export const formatFileSize = (size?: number): string => {
    if (size === undefined) return "Unknown";
    if (size === 0) return "0 B";

    const units = ["B", "KB", "MB", "GB", "TB"];
    const i = Math.floor(Math.log(size) / Math.log(1024));
    return `${(size / Math.pow(1024, i)).toFixed(2)} ${units[i]}`;
};

/**
 * Format date for display
 * @param dateString Date string
 * @returns Formatted date string
 */
export const formatDate = (dateString?: string): string => {
    if (!dateString) return "Unknown";
    try {
        const date = new Date(dateString);
        return date.toLocaleString();
    } catch (e) {
        return dateString;
    }
};
