/*
 * Copyright 2023 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { apiClient } from "./apiClient";
import { Metadata } from "../components/single/Metadata";

export interface CreateAssetRequest {
    assetId?: string;
    assetName: string;
    databaseId: string;
    description: string;
    isDistributable: boolean;
    tags?: string[];
}

export interface CreateAssetLinkRequest {
    fromAssetId: string;
    fromAssetDatabaseId: string;
    toAssetId: string;
    toAssetDatabaseId: string;
    relationshipType: "related" | "parentChild";
    assetLinkAliasId?: string;
    tags?: string[];
}

export interface CreateAssetLinkResponse {
    assetLinkId: string;
    message: string;
}

export interface CreateAssetResponse {
    assetId: string;
    message: string;
}

export interface FileUploadRequest {
    relativeKey: string;
    file_size: number;
    num_parts?: number;
}

export interface InitializeUploadRequest {
    assetId: string;
    databaseId: string;
    uploadType: "assetFile" | "assetPreview";
    files: FileUploadRequest[];
}

export interface UploadPart {
    PartNumber: number;
    UploadUrl: string;
}

export interface UploadFileResponse {
    relativeKey: string;
    uploadIdS3: string;
    numParts: number;
    partUploadUrls: UploadPart[];
}

export interface InitializeUploadResponse {
    uploadId: string;
    files: UploadFileResponse[];
    message: string;
}

export interface UploadPartResult {
    PartNumber: number;
    ETag: string;
}

export interface CompleteFileUpload {
    relativeKey: string;
    uploadIdS3: string;
    parts: UploadPartResult[];
}

export interface CompleteUploadRequest {
    assetId: string;
    databaseId: string;
    uploadType: "assetFile" | "assetPreview";
    files: CompleteFileUpload[];
}

export interface FileCompletionResult {
    relativeKey: string;
    uploadIdS3: string;
    success: boolean;
    error?: string;
    largeFileAsynchronousHandling?: boolean;
}

export interface CompleteUploadResponse {
    message: string;
    uploadId: string;
    assetId: string;
    assetType?: string;
    version?: string;
    fileResults: FileCompletionResult[];
    overallSuccess: boolean;
    largeFileAsynchronousHandling?: boolean;
}

export type UploadAsyncFileStatus = "PENDING" | "SUCCEEDED" | "FAILED";

export interface UploadStatusResponse {
    uploadId: string;
    databaseId: string;
    assetId: string;
    /** processing_async while a file is PENDING, then completed or completed_with_errors. */
    status: string;
    asyncFiles: {
        relativeKey: string;
        status: UploadAsyncFileStatus;
        error?: string;
        updatedAt?: string;
    }[];
}

export class AssetUploadService {
    /**
     * Creates a new asset in the database
     * @param assetData Asset data to create
     * @returns Promise with the created asset ID
     */
    async createAsset(assetData: CreateAssetRequest): Promise<CreateAssetResponse> {
        try {
            const response = await apiClient.post("assets", {
                "Content-type": "application/json",
                body: assetData,
            } as any);
            return response;
        } catch (error) {
            console.error("Error creating asset:", error);
            throw error;
        }
    }

    /**
     * Creates a new asset link between two assets
     * @param linkData Asset link data to create
     * @returns Promise with the created asset link ID
     */
    async createAssetLink(linkData: CreateAssetLinkRequest): Promise<CreateAssetLinkResponse> {
        try {
            const response = await apiClient.post("asset-links", {
                "Content-type": "application/json",
                body: linkData,
            } as any);
            return response;
        } catch (error) {
            console.error("Error creating asset link:", error);
            throw error;
        }
    }

    /**
     * Adds metadata to an existing asset using the new bulk metadata API
     * @param databaseId Database ID
     * @param assetId Asset ID
     * @param metadata Metadata to add (can be old format or new format)
     * @returns Promise with the result
     */
    async addMetadata(databaseId: string, assetId: string, metadata: Metadata): Promise<any> {
        try {
            // Convert metadata to array format for new bulk API
            const metadataArray = Object.entries(metadata).map(([key, value]) => {
                // Check if value is an object with metadataValue and metadataValueType
                if (typeof value === "object" && value !== null && "metadataValue" in value) {
                    return {
                        metadataKey: key,
                        metadataValue: (value as any).metadataValue,
                        metadataValueType: (value as any).metadataValueType || "string",
                    };
                }
                // Otherwise treat as simple string value (backwards compatibility)
                return {
                    metadataKey: key,
                    metadataValue: String(value),
                    metadataValueType: "string",
                };
            });

            // Use new bulk metadata API
            const response = await apiClient.post(
                `database/${databaseId}/assets/${assetId}/metadata`,
                {
                    body: {
                        metadata: metadataArray, // New bulk API format
                    },
                }
            );
            return response;
        } catch (error) {
            console.error("Error adding metadata:", error);
            throw error;
        }
    }

    /**
     * Initializes a file upload process
     * @param uploadRequest Upload request data
     * @returns Promise with upload ID and presigned URLs
     */
    async initializeUpload(
        uploadRequest: InitializeUploadRequest
    ): Promise<InitializeUploadResponse> {
        try {
            const response = await apiClient.post("uploads", {
                "Content-type": "application/json",
                body: uploadRequest,
            } as any);
            return response;
        } catch (error) {
            console.error("Error initializing upload:", error);
            throw error;
        }
    }

    /**
     * Uploads a file part to a presigned URL
     * @param url Presigned URL
     * @param data File part data
     * @param signal Optional signal that aborts the request in flight
     * @returns Promise with ETag
     */
    async uploadPart(url: string, data: Blob, signal?: AbortSignal): Promise<string> {
        try {
            const response = await fetch(url, {
                method: "PUT",
                body: data,
                signal,
            });

            if (!response.ok) {
                throw new Error(`Failed to upload part: ${response.status} ${response.statusText}`);
            }

            // Extract ETag from response headers
            const etag = response.headers.get("ETag");
            if (!etag) {
                throw new Error("No ETag returned from upload");
            }

            // Read the (empty) body to its end. A response left unread is cancelled by the browser, and
            // some Chromium releases log that as a failed request (net::ERR_ABORTED) beside the 200, which
            // reads as a second PUT. The part is stored once the ETag is returned, so a failed read of the
            // body does not fail the part.
            await response.text().catch(() => undefined);

            // Remove quotes from ETag if present
            return etag.replace(/"/g, "");
        } catch (error) {
            console.error("Error uploading part:", error);
            throw error;
        }
    }

    /**
     * Creates metadata for an asset link using the new bulk metadata API
     * @param assetLinkId Asset link ID
     * @param metadataArray Array of metadata items to create
     * @returns Promise with the result
     */
    async createAssetLinkMetadata(
        assetLinkId: string,
        metadataArray: Array<{
            metadataKey: string;
            metadataValue: string;
            metadataValueType: string;
        }>
    ): Promise<any> {
        try {
            // Use new bulk metadata API
            const response = await apiClient.post(`asset-links/${assetLinkId}/metadata`, {
                "Content-type": "application/json",
                body: {
                    metadata: metadataArray, // New bulk API format
                },
            } as any);
            return response;
        } catch (error) {
            console.error("Error creating asset link metadata:", error);
            throw error;
        }
    }

    /**
     * Completes a file upload process
     * @param uploadId Upload ID
     * @param completionData Completion data
     * @returns Promise with upload result
     */
    async completeUpload(
        uploadId: string,
        completionData: CompleteUploadRequest
    ): Promise<CompleteUploadResponse> {
        try {
            const response = await apiClient.post(`uploads/${uploadId}/complete`, {
                "Content-type": "application/json",
                body: completionData,
            } as any);
            return response;
        } catch (error) {
            console.error("Error completing upload:", error);
            throw error;
        }
    }

    /**
     * Reads the outcome of the files an upload processes asynchronously (files over 1 GiB).
     * A 404 means the upload keeps no status: its files all landed at completion, its record
     * expired, or the caller may not read the asset.
     */
    async getUploadStatus(
        uploadId: string,
        assetId: string,
        databaseId: string
    ): Promise<UploadStatusResponse> {
        return apiClient.get(`uploads/${encodeURIComponent(uploadId)}`, {
            queryStringParameters: { assetId, databaseId },
        });
    }
}

export default new AssetUploadService();
