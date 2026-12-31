/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { PartUploadError, classifyStatus } from "./retry";

/**
 * PUT one part to its presigned URL over XHR, so the browser reports bytes sent. The part is sent with
 * exactly the signed Content-Length (the browser sets it from the Blob). The returned promise rejects
 * with a PartUploadError whose text never contains the URL.
 */
export function putPart(
    url: string,
    body: Blob,
    options: { onProgress?: (loaded: number) => void; signal?: AbortSignal } = {}
): Promise<void> {
    return new Promise((resolve, reject) => {
        if (options.signal?.aborted) {
            reject(new PartUploadError("aborted", 0));
            return;
        }
        const xhr = new XMLHttpRequest();
        const onAbort = () => xhr.abort();
        const cleanup = () => options.signal?.removeEventListener("abort", onAbort);
        options.signal?.addEventListener("abort", onAbort, { once: true });
        xhr.open("PUT", url);
        xhr.upload.onprogress = (event) => {
            if (event.lengthComputable) options.onProgress?.(event.loaded);
        };
        xhr.onload = () => {
            cleanup();
            if (xhr.status >= 200 && xhr.status < 300) {
                options.onProgress?.(body.size);
                resolve();
            } else {
                reject(new PartUploadError(classifyStatus(xhr.status), xhr.status));
            }
        };
        xhr.onerror = () => {
            cleanup();
            reject(new PartUploadError("network", 0));
        };
        xhr.ontimeout = () => {
            cleanup();
            reject(new PartUploadError("network", 0));
        };
        xhr.onabort = () => {
            cleanup();
            reject(new PartUploadError("aborted", 0));
        };
        xhr.send(body);
    });
}
