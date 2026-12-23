import {
    Alert,
    FileUpload,
    FormField,
    Container,
    Button,
    Textarea,
    Header,
    Box,
    SpaceBetween,
    Grid,
    StatusIndicator,
} from "@cloudscape-design/components";
import { ingestAsset } from "../../services/APIService";
import AssetUploadService from "../../services/AssetUploadService";
import { uploadSessionsEnabled } from "../../transfers";
import { handOverToQueue } from "../../transfers/handover";
import OrphanAssetAlert from "./OrphanAssetAlert";
import { useState } from "react";
import { generateUUID } from "../../common/utils/utils";
import { usePageTitle } from "../../hooks/usePageTitle";
import Synonyms from "../../synonyms";

// A part upload that has not answered in this long is reported as failed.
const PART_UPLOAD_TIMEOUT_MS = 300000;

// Interface for file upload part
interface UploadPart {
    PartNumber: number;
    ETag: string;
}

// Interface for file upload URL
interface PartUploadUrl {
    PartNumber: number;
    UploadUrl: string;
}

// One file of the ingest initialize response (`files[]`)
interface FileUploadResponse {
    relativeKey: string;
    uploadIdS3: string;
    numParts: number;
    partUploadUrls: PartUploadUrl[];
}

// One file of the ingest complete response (`fileResults[]`)
interface FileCompletionResult {
    relativeKey?: string;
    success?: boolean;
    error?: string;
}

interface UploadedAsset {
    databaseId: string;
    assetId: string;
    assetName: string;
    message: string;
    largeFileAsynchronousHandling: boolean;
}

// What the page reports below the form: the step under way, the failure, or the uploaded asset.
type UploadStatus =
    | { kind: "progress"; text: string }
    | { kind: "error"; text: string }
    | { kind: "orphan"; databaseId: string; assetId: string; assetName: string; reason: string }
    | { kind: "queued"; databaseId: string; assetId: string; assetName: string }
    | { kind: "success"; asset: UploadedAsset };

/** The prefix the API puts before a general error's text; each layer of the ingest adds one. */
const GENERAL_ERROR_PREFIX = /VAMS General Error:\s*/g;

/** `message` without its `VAMS General Error:` prefixes, however many layers added one. */
function stripGeneralErrorPrefixes(message: string): string {
    return message.replace(GENERAL_ERROR_PREFIX, "").trim();
}

/** The server's reason for a refused step, without its general error prefixes. */
function serverReason(message: unknown): string {
    return (typeof message === "string" && stripGeneralErrorPrefixes(message)) || "no reason given";
}

/** The text of a thrown value or server message, for a failure the page reports. */
function describeError(error: unknown): string {
    const text = error instanceof Error ? error.message : typeof error === "string" ? error : "";
    return stripGeneralErrorPrefixes(text) || "An unexpected error occurred.";
}

/**
 * Upload one part, ending the request itself when it has not finished in `timeoutMs`: the timer
 * aborts the in-flight PUT, so a part that timed out does not keep uploading in the background.
 */
async function uploadPartWithTimeout(url: string, part: Blob, timeoutMs: number): Promise<string> {
    const controller = new AbortController();
    let timedOut = false;
    const timer = setTimeout(() => {
        timedOut = true;
        controller.abort();
    }, timeoutMs);
    try {
        return await AssetUploadService.uploadPart(url, part, controller.signal);
    } catch (error) {
        if (timedOut) throw new Error("the request timed out");
        throw error;
    } finally {
        clearTimeout(timer);
    }
}

/** The file split into `numParts` contiguous parts, the last one taking the remainder. */
function splitFile(file: File, numParts: number): Blob[] {
    const parts: Blob[] = [];
    const partSize = Math.ceil(file.size / numParts);
    for (let i = 0; i < numParts; i++) {
        const start = i * partSize;
        parts.push(file.slice(start, Math.min(start + partSize, file.size)));
    }
    return parts;
}

export default function AssetIngestion() {
    usePageTitle(`${Synonyms.Asset} Ingestion`);
    const [file, setFile] = useState<File | null>(null);
    const [errorMessage, setErrorMessage] = useState("");
    const [jsonBody, setJsonBody] = useState("");
    const [uploading, setUploading] = useState(false);
    const [status, setStatus] = useState<UploadStatus | null>(null);

    const showProgress = (text: string) => setStatus({ kind: "progress", text });

    /** Upload every part of `file` to its presigned URL, in order; the parts with their ETags. */
    const uploadFileParts = async (
        file: File,
        fileResponse: FileUploadResponse
    ): Promise<UploadPart[]> => {
        const numParts = fileResponse.numParts;
        const blobs = splitFile(file, numParts);
        const parts: UploadPart[] = [];

        for (let i = 0; i < numParts; i++) {
            const partNumber = i + 1;
            const partUploadUrl = (fileResponse.partUploadUrls || []).find(
                (p) => p.PartNumber === partNumber
            );
            if (!partUploadUrl) {
                throw new Error(
                    `The server returned no upload address for part ${partNumber} of ${numParts}.`
                );
            }

            showProgress(`Uploading part ${partNumber} of ${numParts}...`);
            try {
                const etag = await uploadPartWithTimeout(
                    partUploadUrl.UploadUrl,
                    blobs[i],
                    PART_UPLOAD_TIMEOUT_MS
                );
                parts.push({ PartNumber: partNumber, ETag: etag });
            } catch (error) {
                throw new Error(
                    `Part ${partNumber} of ${numParts} could not be uploaded: ${describeError(
                        error
                    )}`
                );
            }
        }

        return parts;
    };

    /** Create the asset, then queue its file as an upload session. */
    const createThenQueue = async (
        file: File,
        assetId: string,
        assetFields: {
            databaseId: string;
            assetName: string;
            description: string;
            isDistributable: boolean;
            tags: string[];
        }
    ) => {
        try {
            showProgress(`Creating ${Synonyms.asset}...`);
            await AssetUploadService.createAsset({ ...assetFields, assetId });
        } catch (error) {
            setStatus({
                kind: "error",
                text: `The ${Synonyms.asset} could not be created: ${describeError(error)}`,
            });
            return;
        }
        try {
            const result = await handOverToQueue(
                {
                    databaseId: assetFields.databaseId,
                    assetId,
                    assetLabel: assetFields.assetName,
                },
                [{ relativePath: file.name, size: file.size, name: file.name, handle: file }]
            );
            if (result.kind === "queued") {
                setStatus({
                    kind: "queued",
                    databaseId: assetFields.databaseId,
                    assetId,
                    assetName: assetFields.assetName,
                });
                return;
            }
            throw new Error(
                result.reason === "disabled"
                    ? "upload sessions are not available."
                    : "the server did not accept an upload session."
            );
        } catch (error) {
            // The asset exists and has no file: name it, link it, offer upload now or delete.
            setStatus({
                kind: "orphan",
                databaseId: assetFields.databaseId,
                assetId,
                assetName: assetFields.assetName,
                reason: describeError(error),
            });
        }
    };

    /** Initialize the ingest, upload the file's parts, then complete the ingest. */
    const ingestFile = async () => {
        if (!file) {
            setErrorMessage("Please choose a file.");
            return;
        }

        // Parse JSON body for all fields
        let jsonData;
        try {
            jsonData = jsonBody ? JSON.parse(jsonBody) : {};
        } catch (error) {
            setErrorMessage("Invalid JSON format in the JSON body.");
            return;
        }

        const databaseId = jsonData.databaseId || "";
        if (!databaseId) {
            setErrorMessage("Please provide a databaseId in the JSON body.");
            return;
        }
        if (!jsonData.assetName) {
            setErrorMessage("Please provide an assetName in the JSON body.");
            return;
        }
        if (!jsonData.description) {
            setErrorMessage("Please provide a description in the JSON body.");
            return;
        }
        setErrorMessage("");

        const assetId = `i${generateUUID()}`;
        // The /ingest-asset contract: a file's relativeKey starts with "{assetId}/". The route stores
        // the rest as the file's path in the asset, in the asset's folder wherever the bucket
        // registration puts it (a base prefix, the {databaseId}/{assetId} layout) (#2087).
        const relativeKey = `${assetId}/${file.name}`;
        const assetFields = {
            databaseId,
            assetId,
            assetName: jsonData.assetName,
            description: jsonData.description,
            isDistributable:
                jsonData.isDistributable !== undefined ? jsonData.isDistributable : true,
            tags: jsonData.tags || [],
        };

        setUploading(true);
        // With upload sessions on, the page creates the asset, then hands the file to the transfer
        // queue (resume, progress panel). /ingest-asset itself is unchanged for other callers.
        if (uploadSessionsEnabled()) {
            try {
                await createThenQueue(file, assetId, assetFields);
            } finally {
                setUploading(false);
            }
            return;
        }
        try {
            // Stage 1: initialize. The response names the upload and each file's part URLs.
            showProgress("Initializing upload...");
            const [initSuccess, initData] = (await ingestAsset({
                ...assetFields,
                files: [{ relativeKey, file_size: file.size }],
            })) as [boolean, any];
            if (!initSuccess) {
                throw new Error(`The upload could not be started: ${serverReason(initData)}`);
            }
            const files: FileUploadResponse[] = Array.isArray(initData?.files)
                ? initData.files
                : [];
            const fileResponse = files.find((f) => f.relativeKey === relativeKey) || files[0];
            if (!initData?.uploadId || !fileResponse) {
                throw new Error("The server did not return the upload details for the file.");
            }

            // Stage 2: upload the parts to their presigned URLs.
            const parts = await uploadFileParts(file, fileResponse);

            // Stage 3: complete. The call can succeed while a file is rejected, so the per-file
            // verdict in `overallSuccess` and `fileResults` decides whether the file was stored.
            showProgress(`Completing ${Synonyms.asset} upload...`);
            const [completeSuccess, completeData] = (await ingestAsset({
                ...assetFields,
                uploadId: initData.uploadId,
                files: [
                    {
                        relativeKey: fileResponse.relativeKey,
                        uploadIdS3: fileResponse.uploadIdS3,
                        parts,
                    },
                ],
            })) as [boolean, any];
            if (!completeSuccess) {
                throw new Error(`The upload could not be completed: ${serverReason(completeData)}`);
            }

            const rejected: FileCompletionResult[] = Array.isArray(completeData?.fileResults)
                ? completeData.fileResults.filter((r: FileCompletionResult) => r?.success === false)
                : [];
            if (completeData?.overallSuccess === false || rejected.length > 0) {
                const detail = rejected.length
                    ? rejected
                          .map((r) => `${r.relativeKey || "file"}: ${r.error || "no reason given"}`)
                          .join("; ")
                    : "the server reported the upload as unsuccessful";
                throw new Error(`Upload was rejected and is not stored — ${detail}`);
            }

            setStatus({
                kind: "success",
                asset: {
                    databaseId,
                    assetId,
                    assetName: jsonData.assetName,
                    message: typeof completeData?.message === "string" ? completeData.message : "",
                    largeFileAsynchronousHandling:
                        completeData?.largeFileAsynchronousHandling === true,
                },
            });
        } catch (error) {
            console.log("Error ingesting asset:", error);
            setStatus({ kind: "error", text: describeError(error) });
        } finally {
            setUploading(false);
        }
    };

    const defaultPlaceholder = `{
    "databaseId": "<database-name>",
    "assetName": "<name of asset>",
    "description": "<Enter Asset description here>",
    "isDistributable": true,
    "tags": ["optional", "tags", "to", "add"]
}`;

    return (
        <Box padding={{ top: "m", horizontal: "l" }}>
            <Container header={<Header variant="h2">{`${Synonyms.Asset} Ingestion`}</Header>}>
                <SpaceBetween size="l">
                    <Grid
                        gridDefinition={[
                            { colspan: { default: 12, s: 6, l: 4 } },
                            { colspan: { default: 12, s: 6, l: 3 } },
                        ]}
                    >
                        <FormField label="Choose File">
                            <FileUpload
                                errorText={errorMessage}
                                onChange={({ detail }) => setFile(detail.value[0] || null)}
                                value={file ? [file] : []}
                                i18nStrings={{
                                    uploadButtonText: (e) => (e ? "Choose files" : "Choose file"),
                                    dropzoneText: (e) =>
                                        e ? "Drop files to upload" : "Drop file to upload",
                                    removeFileAriaLabel: (e) => `Remove file ${e + 1}`,
                                    limitShowFewer: "Show fewer files",
                                    limitShowMore: "Show more files",
                                    errorIconAriaLabel: "Error",
                                }}
                                showFileLastModified
                                showFileSize
                                showFileThumbnail
                            />
                        </FormField>
                        <FormField label={`Upload ${Synonyms.Asset}`}>
                            <Button
                                variant="primary"
                                onClick={() => {
                                    ingestFile();
                                }}
                                loading={uploading}
                                disabled={!file}
                            >
                                {uploading ? "Uploading..." : `Upload ${Synonyms.Asset}`}
                            </Button>
                        </FormField>
                    </Grid>
                    <Grid gridDefinition={[{ colspan: { default: 12, m: 8, l: 6 } }]}>
                        <FormField label={`JSON Body - ${Synonyms.Asset} Data`}>
                            <Textarea
                                onChange={({ detail }) => setJsonBody(detail.value)}
                                value={jsonBody || defaultPlaceholder}
                                placeholder={defaultPlaceholder}
                                rows={10}
                            />
                        </FormField>
                    </Grid>
                    <div aria-live="polite">
                        {status?.kind === "progress" && (
                            <StatusIndicator type="in-progress">{status.text}</StatusIndicator>
                        )}
                        {status?.kind === "error" && (
                            <Alert type="error" header="Upload failed">
                                <span style={{ whiteSpace: "pre-line", overflowWrap: "anywhere" }}>
                                    {status.text}
                                </span>
                            </Alert>
                        )}
                        {status?.kind === "orphan" && (
                            <OrphanAssetAlert
                                databaseId={status.databaseId}
                                assetId={status.assetId}
                                assetName={status.assetName}
                                reason={status.reason}
                            />
                        )}
                        {status?.kind === "queued" && (
                            <Alert type="info" header={`${Synonyms.Asset} created, upload queued`}>
                                <SpaceBetween size="xxs">
                                    <Box>
                                        <strong>{Synonyms.Asset} Id:</strong> {status.assetId}
                                    </Box>
                                    <Box>
                                        <strong>{Synonyms.Asset} Name:</strong> {status.assetName}
                                    </Box>
                                    <Box>
                                        The file uploads in the background and resumes after a page
                                        reload. Follow it in the transfers panel. If the upload is
                                        cancelled or expires, the {Synonyms.asset} shows Upload
                                        incomplete.
                                    </Box>
                                </SpaceBetween>
                            </Alert>
                        )}
                        {status?.kind === "success" && (
                            <Alert
                                type="success"
                                header={`${Synonyms.Asset} uploaded successfully`}
                            >
                                <SpaceBetween size="xxs">
                                    <Box>
                                        <strong>Database Id:</strong> {status.asset.databaseId}
                                    </Box>
                                    <Box>
                                        <strong>{Synonyms.Asset} Id:</strong> {status.asset.assetId}
                                    </Box>
                                    <Box>
                                        <strong>{Synonyms.Asset} Name:</strong>{" "}
                                        {status.asset.assetName}
                                    </Box>
                                    {status.asset.message && (
                                        <Box>
                                            <strong>Message:</strong> {status.asset.message}
                                        </Box>
                                    )}
                                    {status.asset.largeFileAsynchronousHandling && (
                                        <Box>
                                            Large files are still being processed and appear in the{" "}
                                            {Synonyms.asset} shortly.
                                        </Box>
                                    )}
                                </SpaceBetween>
                            </Alert>
                        )}
                    </div>
                </SpaceBetween>
            </Container>
            <div style={{ paddingBottom: "20px" }} />
        </Box>
    );
}
