/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React, { useEffect, useMemo, useState } from "react";
import Alert from "@cloudscape-design/components/alert";
import Box from "@cloudscape-design/components/box";
import FormField from "@cloudscape-design/components/form-field";
import SegmentedControl from "@cloudscape-design/components/segmented-control";
import Select, { SelectProps } from "@cloudscape-design/components/select";
import Spinner from "@cloudscape-design/components/spinner";
import Toggle from "@cloudscape-design/components/toggle";
import { Light as SyntaxHighlighter } from "react-syntax-highlighter";
import { docco, vs2015 } from "react-syntax-highlighter/dist/esm/styles/hljs";
import json from "react-syntax-highlighter/dist/esm/languages/hljs/json";
import xml from "react-syntax-highlighter/dist/esm/languages/hljs/xml";
import plaintext from "react-syntax-highlighter/dist/esm/languages/hljs/plaintext";
import htmlbars from "react-syntax-highlighter/dist/esm/languages/hljs/htmlbars";
import yaml from "react-syntax-highlighter/dist/esm/languages/hljs/yaml";
import ini from "react-syntax-highlighter/dist/esm/languages/hljs/ini";
import { downloadAsset } from "../../../services/APIService";
import { loadTextFile, textReadFailureMessage } from "../../core/textContent";
import { fetchFileVersions } from "../../../services/AssetVersionService";
import { ViewerPluginProps, FileInfo } from "../../core/types";
import { fileIdentity } from "../../core/fileIdentity";
import { deriveCrossAsset } from "../../core/compareShape";
import { TextDiffDependencyManager } from "./dependencies";
import {
    DOWNLOAD_ARCHIVED_MESSAGE,
    DOWNLOAD_FORBIDDEN_MESSAGE,
    DOWNLOAD_NOT_FOUND_MESSAGE,
    DOWNLOAD_UNAUTHENTICATED_MESSAGE,
} from "../../core/streamFailure";

// Register languages with the light build (mirrors TextViewerPlugin).
SyntaxHighlighter.registerLanguage("json", json);
SyntaxHighlighter.registerLanguage("xml", xml);
SyntaxHighlighter.registerLanguage("plaintext", plaintext);
SyntaxHighlighter.registerLanguage("htmlbars", htmlbars);
SyntaxHighlighter.registerLanguage("yaml", yaml);
SyntaxHighlighter.registerLanguage("ini", ini);

/** Map a filename extension to a react-syntax-highlighter language (mirrors TextViewerPlugin). */
const getLanguageFromExtension = (filename: string): string => {
    if (!filename) return "plaintext";
    const ext = filename.toLowerCase().split(".").pop();
    switch (ext) {
        case "json":
            return "json";
        case "xml":
            return "xml";
        case "html":
        case "htm":
            return "htmlbars";
        case "yaml":
        case "yml":
            return "yaml";
        case "toml":
            return "ini";
        default:
            return "plaintext";
    }
};

type Side = "left" | "right";
const SIDES: Side[] = ["left", "right"];

/** Sentinel option value for "latest" (no pinned versionId). */
const LATEST_VERSION = "__latest__";

/**
 * How finely changed lines are diffed. Maps onto `react-diff-viewer-continued`'s `DiffMethod`:
 * `lines` → LINES (whole-line changes only), `words` → WORDS, `chars` → CHARS (per-character marks,
 * useful for a one-letter typo inside a long line). `lines` additionally sets `disableWordDiff`: the
 * library keeps marking words inside a changed line under any `compareMethod` unless told not to.
 */
type DiffGranularity = "lines" | "words" | "chars";

/** Unchanged lines kept around each change when unchanged blocks are collapsed. */
const CONTEXT_LINE_OPTIONS: SelectProps.Option[] = [0, 1, 3, 5, 10].map((n) => ({
    label: `${n} ${n === 1 ? "line" : "lines"}`,
    value: String(n),
}));
const DEFAULT_CONTEXT_LINES = 3;

/**
 * Style overrides handed to `react-diff-viewer-continued` (`styles` prop). The library's `pre { margin:
 * 0 }` reset lives on the diff TABLE, so the `<pre>` it renders inside each fixed-height (2.4em,
 * overflow hidden) title block still carries the browser's default `1em 0` margin: the label was pushed
 * a line down and its lower half clipped — the "first row" of the diff surface sat too low and was cut
 * off. Neutralize the margin there. Hoisted to one object: the library memoizes `computeStyles` on the
 * `styles` reference, so a fresh literal per render would rebuild the emotion classes every time.
 */
const DIFF_STYLE_OVERRIDES = { titleBlock: { pre: { margin: 0 } } };

/**
 * Text alignment / line metrics reset for the whole viewer. `DynamicViewer` mounts every plugin inside
 * `.visualizer-container-canvases`, which `web/src/styles/index.scss` styles with `text-align: center`
 * and `line-height: 100%` for the 3D canvases. Left to inherit, the diff rows rendered centered in
 * their cells and long lines were clipped instead of wrapping. TextViewerPlugin resets the same two
 * properties on its highlighter; the diff resets them once at its root so the library's own metrics
 * (gutter `pre` 1.6em, content `div` normal) apply as designed.
 */
const HOST_TEXT_RESET: React.CSSProperties = { textAlign: "left", lineHeight: "normal" };

/**
 * Why one side could not be loaded. Each compare entry is fetched under its OWN asset and authorized
 * independently (Casbin, per asset), so a failure is a property of that side, not of the comparison.
 */
type SideErrorKind =
    | "unauthenticated"
    | "forbidden"
    | "archived"
    | "unavailable"
    | "failed"
    /** The side's first bytes are binary: never downloaded whole, never diffed. */
    | "binary"
    /** UTF-32, or UTF-16 without a byte-order mark. */
    | "encoding"
    /** Text larger than the text viewers read whole: read no further than its first bytes. */
    | "too-large";

interface SideError {
    kind: SideErrorKind;
    message: string;
}

/** One selectable version of a side's file, as returned by fetchFileVersions. */
interface FileVersionOption {
    versionId: string;
    lastModified?: string;
    isLatest?: boolean;
    isArchived?: boolean;
}

interface SideState {
    /** The entry as currently pinned: `versionId` undefined = latest. Replaced (new object) when the
     *  user picks a version, which is what re-triggers that side's fetch. */
    file: FileInfo;
    status: "loading" | "ready" | "error";
    content: string;
    error: SideError | null;
    versions: FileVersionOption[];
    versionsStatus: "loading" | "ready" | "error";
}

type Sides = Record<Side, SideState>;

/** A download that the API rejected, carrying the HTTP status so the side can be classified. */
class DownloadFailure extends Error {
    status?: number;
    constructor(message: string, status?: number) {
        super(message);
        this.name = "DownloadFailure";
        this.status = status;
    }
}

/** A side whose bytes were read but are not text the differ can show. */
class SideContentRefused extends Error {
    kind: "binary" | "encoding" | "too-large";
    constructor(kind: "binary" | "encoding" | "too-large") {
        super(
            kind === "binary"
                ? "binary content"
                : kind === "too-large"
                ? "text too large"
                : "unsupported text encoding"
        );
        this.name = "SideContentRefused";
        this.kind = kind;
    }
}

/** Translate a failed fetch into what the user should see for that side, in the wording every
 *  viewer uses (`core/streamFailure.ts`). Generic on purpose: the backend's denial reason is not
 *  echoed. */
const classifyFailure = (error: unknown): SideError => {
    if (error instanceof SideContentRefused) {
        if (error.kind === "too-large") {
            return {
                kind: "too-large",
                message:
                    "This file is larger than 20 MB, so the Text Diff Viewer does not compare it.",
            };
        }
        return error.kind === "binary"
            ? {
                  kind: "binary",
                  message:
                      "This file appears to contain binary data and cannot be compared as text.",
              }
            : {
                  kind: "encoding",
                  message:
                      "This file uses a text encoding the Text Diff Viewer cannot display (UTF-32 or UTF-16 without a byte-order mark).",
              };
    }
    const status = error instanceof DownloadFailure ? error.status : undefined;
    if (status === 401) {
        return { kind: "unauthenticated", message: DOWNLOAD_UNAUTHENTICATED_MESSAGE };
    }
    if (status === 403) {
        return { kind: "forbidden", message: DOWNLOAD_FORBIDDEN_MESSAGE };
    }
    if (status === 410) {
        return { kind: "archived", message: DOWNLOAD_ARCHIVED_MESSAGE };
    }
    if (status === 404) {
        return { kind: "unavailable", message: DOWNLOAD_NOT_FOUND_MESSAGE };
    }
    return {
        kind: "failed",
        message: error instanceof Error && error.message ? error.message : "Failed to load file.",
    };
};

/** Download one entry's text under ITS OWN database/asset (never a shared pair). */
const fetchSideText = async (file: FileInfo, signal: AbortSignal): Promise<string> => {
    const response = await downloadAsset({
        downloadContext: "viewer",
        assetId: file.assetId as string,
        databaseId: file.databaseId as string,
        key: file.key || "",
        versionId: file.versionId,
        downloadType: "assetFile",
    });
    if (response === false || !Array.isArray(response) || response[0] === false) {
        const message =
            Array.isArray(response) && typeof response[1] === "string"
                ? response[1]
                : `Failed to download file: ${file.filename || file.key}`;
        const status = Array.isArray(response) ? (response[2] as number | undefined) : undefined;
        throw new DownloadFailure(message, status);
    }
    let result;
    try {
        result = await loadTextFile(response[1], signal);
    } catch (error) {
        // The presigned URL is the storage's, not the API's: a 403 there is an expired link, not a
        // permission answer, so the side keeps no status and shows the read failure's own wording.
        const message = textReadFailureMessage(error);
        if (message) throw new DownloadFailure(message);
        throw error;
    }
    // A binary side (or one in an encoding the viewer cannot read) is that side's state: its first
    // bytes were read and nothing more, and the other side still renders.
    if (result.kind === "binary") throw new SideContentRefused("binary");
    if (result.kind === "unsupported-encoding") throw new SideContentRefused("encoding");
    if (result.kind === "too-large") throw new SideContentRefused("too-large");
    return result.text;
};

/** Short display form of an S3 versionId. */
const shortVersion = (versionId: string): string => versionId.substring(0, 8);

/**
 * True when a side shows the file's current version: nothing is pinned, or the pinned versionId is
 * the one the API's version list marks `isLatest`. Hosts hand a lone file over with the versionId
 * they listed it with (the File Manager's tree carries each file's current version), so a pinned id
 * alone does not mean an older version (#1202).
 */
const isLatestVersion = (file: FileInfo, versions: FileVersionOption[]): boolean =>
    !file.versionId ||
    versions.some((version) => version.isLatest === true && version.versionId === file.versionId);

/** Build a short human label for a compare side. Names the owning asset when the two sides live
 *  in different assets, so identical filenames are still distinguishable. A side pinned to the
 *  current version reads "@ <id> (latest)": the id is what is pinned, "(latest)" what it is. */
const sideLabel = (
    file: FileInfo,
    crossAsset: boolean,
    versions: FileVersionOption[] = []
): string => {
    const name = file.filename || file.key.split("/").pop() || file.key;
    const pinned = file.versionId ? `@ ${shortVersion(file.versionId)}` : "";
    const latest = isLatestVersion(file, versions) ? "(latest)" : "";
    const version = [pinned, latest].filter(Boolean).join(" ");
    const asset = crossAsset && file.assetId ? ` · ${file.assetId}` : "";
    return `${name} ${version}${asset}`;
};

const initialSide = (file: FileInfo): SideState => ({
    file,
    status: "loading",
    content: "",
    error: null,
    versions: [],
    versionsStatus: "loading",
});

type SetSides = React.Dispatch<React.SetStateAction<Sides | null>>;

/** Patch one side, leaving the other untouched. No-op when sides are not initialized. */
const patchSide = (setSides: SetSides, side: Side, patch: Partial<SideState>) =>
    setSides((prev) => (prev ? { ...prev, [side]: { ...prev[side], ...patch } } : prev));

/**
 * Per-side content load, keyed on that side's pinned entry. Only the side whose entry changed (version
 * picked, selection replaced) re-fetches; the other side's state is untouched. A failure lands on the
 * side that failed and never resets its counterpart.
 */
const useSideContent = (side: Side, file: FileInfo | undefined, setSides: SetSides) => {
    useEffect(() => {
        if (!file) return;
        const abortController = new AbortController();
        const { signal } = abortController;

        patchSide(setSides, side, { status: "loading", error: null });

        fetchSideText(file, signal)
            .then((content) => {
                if (signal.aborted) return;
                patchSide(setSides, side, { status: "ready", content, error: null });
            })
            .catch((error) => {
                if (signal.aborted) return;
                // A binary side is an expected state with its own notice, not a failure to log.
                if (!(error instanceof SideContentRefused)) {
                    console.error(`Error loading ${side} side of diff:`, error);
                }
                patchSide(setSides, side, {
                    status: "error",
                    content: "",
                    error: classifyFailure(error),
                });
            });

        return () => abortController.abort();
    }, [side, file, setSides]);
};

/**
 * Per-side version list for the picker, loaded once per file identity (db + asset + key) — picking a
 * version must not refetch the list, so the effect is keyed on the identity, not the entry object. A
 * failure here only degrades the picker to "Latest" (+ the pinned version); the diff still loads.
 */
const useSideVersions = (side: Side, file: FileInfo | undefined, setSides: SetSides) => {
    const identity = file ? fileIdentity(file) : undefined;
    const databaseId = file?.databaseId;
    const assetId = file?.assetId;
    const key = file?.key;
    useEffect(() => {
        if (!identity) return;
        let cancelled = false;

        patchSide(setSides, side, { versionsStatus: "loading" });

        fetchFileVersions({ databaseId, assetId, filePath: key })
            .then(([success, response]: any) => {
                if (cancelled) return;
                const versions: FileVersionOption[] =
                    success && Array.isArray(response?.versions) ? response.versions : [];
                patchSide(setSides, side, {
                    versions,
                    versionsStatus: success ? "ready" : "error",
                });
            })
            .catch((error: unknown) => {
                if (cancelled) return;
                console.error(`Error loading ${side} side versions:`, error);
                patchSide(setSides, side, { versionsStatus: "error" });
            });

        return () => {
            cancelled = true;
        };
    }, [side, identity, databaseId, assetId, key, setSides]);
};

const TextDiffViewerComponent: React.FC<ViewerPluginProps> = ({
    assetId,
    databaseId,
    compareFiles,
}) => {
    const [sides, setSides] = useState<Sides | null>(null);
    const [depsStatus, setDepsStatus] = useState<"loading" | "ready" | "error">("loading");
    const [depsError, setDepsError] = useState<string | null>(null);
    const [splitView, setSplitView] = useState(true); // true = side-by-side; false = inline
    const [granularity, setGranularity] = useState<DiffGranularity>("lines");
    const [showLineNumbers, setShowLineNumbers] = useState(true);
    // Collapse unchanged blocks (the library renders an "Expand N lines" control per block); the
    // context select picks how many unchanged lines stay visible around each change.
    const [collapseUnchanged, setCollapseUnchanged] = useState(true);
    const [contextLines, setContextLines] = useState(DEFAULT_CONTEXT_LINES);
    const [theme, setTheme] = useState<"light" | "dark">(() =>
        document.body.classList.contains("awsui-dark-mode") ? "dark" : "light"
    );

    // Sync with the global light/dark theme (mirrors TextViewerPlugin).
    useEffect(() => {
        const observer = new MutationObserver(() => {
            setTheme(document.body.classList.contains("awsui-dark-mode") ? "dark" : "light");
        });
        observer.observe(document.body, { attributes: true, attributeFilter: ["class"] });
        return () => observer.disconnect();
    }, []);

    // Load the diff library (own chunk) once; independent of either side's download.
    useEffect(() => {
        let cancelled = false;
        TextDiffDependencyManager.loadDiffViewer()
            .then(() => {
                if (!cancelled) setDepsStatus("ready");
            })
            .catch((error) => {
                if (cancelled) return;
                console.error("Error loading diff library:", error);
                setDepsStatus("error");
                setDepsError(
                    error instanceof Error ? error.message : "Failed to load diff library"
                );
            });
        return () => {
            cancelled = true;
        };
    }, []);

    // (Re)initialize both sides whenever the compare selection changes. Each entry is resolved to its
    // own database/asset here (DynamicViewer already does this; the fallback covers direct callers).
    useEffect(() => {
        const files = compareFiles || [];
        if (files.length < 2) {
            setSides(null);
            return;
        }
        const resolve = (file: FileInfo): FileInfo => ({
            ...file,
            assetId: file.assetId ?? assetId,
            databaseId: file.databaseId ?? databaseId,
        });
        setSides({ left: initialSide(resolve(files[0])), right: initialSide(resolve(files[1])) });
    }, [assetId, databaseId, compareFiles]);

    const leftFile = sides?.left.file;
    const rightFile = sides?.right.file;

    useSideContent("left", leftFile, setSides);
    useSideContent("right", rightFile, setSides);
    useSideVersions("left", leftFile, setSides);
    useSideVersions("right", rightFile, setSides);

    /** Pin one side to a version (undefined = latest). Replaces that side's entry, which re-fetches
     *  only that side. */
    const handleVersionChange = (side: Side, versionId: string | undefined) => {
        setSides((prev) => {
            if (!prev) return prev;
            const current = prev[side];
            if ((current.file.versionId ?? undefined) === versionId) return prev;
            return {
                ...prev,
                [side]: { ...current, file: { ...current.file, versionId } },
            };
        });
    };

    const crossAsset = useMemo(
        () => (leftFile && rightFile ? deriveCrossAsset([leftFile, rightFile]) : false),
        [leftFile, rightFile]
    );

    const isDark = theme === "dark";
    const language = getLanguageFromExtension(
        leftFile?.filename || leftFile?.key || rightFile?.filename || rightFile?.key || ""
    );

    // Syntax highlighting hook for the diff viewer: each line's text is highlighted with
    // react-syntax-highlighter (already a project dependency), keeping the highlighter out of the
    // base bundle via the same Light build TextViewerPlugin uses. The library lays each line out as
    // `<td overflow:hidden><div flex baseline><span line-body>{content}</span></div></td>`, so the
    // highlighter must flatten to an inline run that takes the row's metrics rather than bring its
    // own: PreTag/CodeTag as spans, `display: inline`, and every metric (font, size, line-height,
    // colour, wrapping) inherited from the cell. The `Light` build ships no default theme, so the
    // hljs theme is passed explicitly or the tokens carry no colour at all.
    const renderHighlightedContent = (source: string): React.ReactNode => (
        <SyntaxHighlighter
            language={language}
            style={isDark ? vs2015 : docco}
            // PreTag/CodeTag as spans so the diff viewer's own line layout is preserved.
            PreTag="span"
            CodeTag="span"
            customStyle={{
                display: "inline",
                background: "transparent",
                // The theme's `hljs` rule sets a text colour and `overflow-x: auto`; the row's
                // added/removed colour and the cell's clipping must stay in charge.
                color: "inherit",
                overflow: "visible",
                padding: 0,
                margin: 0,
                fontFamily: "inherit",
                fontSize: "inherit",
                lineHeight: "inherit",
                verticalAlign: "baseline",
            }}
            // The highlighter pins `white-space: pre` on its code tag, which stopped long lines from
            // wrapping with the row (`pre-wrap` + `line-break: anywhere`) and clipped them instead.
            codeTagProps={{
                style: {
                    display: "inline",
                    whiteSpace: "inherit",
                    background: "transparent",
                    fontFamily: "inherit",
                    fontSize: "inherit",
                    lineHeight: "inherit",
                },
            }}
        >
            {source}
        </SyntaxHighlighter>
    );

    /** Options for one side's version picker: "Latest" first, then each known version. A pinned
     *  version missing from the list (list failed, or archived and filtered upstream) is still
     *  offered so the control shows what is actually on screen. */
    const versionOptions = (side: SideState): SelectProps.Options => {
        const options: SelectProps.Option[] = [{ label: "Latest", value: LATEST_VERSION }];
        const seen = new Set<string>();
        side.versions.forEach((version) => {
            if (!version.versionId || seen.has(version.versionId)) return;
            seen.add(version.versionId);
            const details: string[] = [];
            if (version.lastModified) details.push(new Date(version.lastModified).toLocaleString());
            if (version.isLatest) details.push("latest");
            if (version.isArchived) details.push("archived");
            options.push({
                label: shortVersion(version.versionId),
                value: version.versionId,
                description: details.join(" · ") || undefined,
                disabled: version.isArchived === true,
            });
        });
        const pinned = side.file.versionId;
        if (pinned && !seen.has(pinned)) {
            options.push({ label: shortVersion(pinned), value: pinned });
        }
        return options;
    };

    const selectedVersionOption = (side: SideState): SelectProps.Option => {
        const pinned = side.file.versionId;
        if (!pinned) return { label: "Latest", value: LATEST_VERSION };
        return { label: shortVersion(pinned), value: pinned };
    };

    /**
     * The library renders `leftTitle`/`rightTitle` inside a fixed-height (2.4em) title block whose
     * `<pre>` wraps, so a long "name @ version · asset" label wrapped onto a second line and was cut
     * off. Handing it a non-wrapping block that truncates with an ellipsis keeps the whole label on
     * the one line the block has room for; the full text stays available as a tooltip.
     */
    const renderDiffTitle = (label: string, side: Side) => (
        <span
            data-testid={`text-diff-title-${side}`}
            title={label}
            style={{
                display: "block",
                overflow: "hidden",
                textOverflow: "ellipsis",
                whiteSpace: "nowrap",
            }}
        >
            {label}
        </span>
    );

    const renderSideHeader = (side: Side, state: SideState) => (
        <div
            key={side}
            data-side={side}
            data-testid={`text-diff-side-header-${side}`}
            style={{
                flex: "1 1 280px",
                minWidth: 0,
                display: "flex",
                alignItems: "flex-end",
                gap: "12px",
            }}
        >
            {/* The label is the flex item that shrinks: `flex: 1 1 auto` + `minWidth: 0` lets it take
                whatever the version picker leaves and truncate, instead of keeping its full nowrap
                width (a flex item's default min-width is its content) and being clipped by the
                viewer's overflow:hidden. */}
            <div style={{ flex: "1 1 auto", minWidth: 0 }}>
                <Box variant="div" fontWeight="bold">
                    <span
                        data-testid={`text-diff-side-label-${side}`}
                        style={{
                            display: "block",
                            overflow: "hidden",
                            textOverflow: "ellipsis",
                            whiteSpace: "nowrap",
                        }}
                        title={state.file.key}
                    >
                        {sideLabel(state.file, crossAsset, state.versions)}
                    </span>
                </Box>
            </div>
            <div style={{ flex: "0 0 220px" }}>
                <FormField label={`${side === "left" ? "Left" : "Right"} version`}>
                    <Select
                        selectedOption={selectedVersionOption(state)}
                        options={versionOptions(state)}
                        onChange={({ detail }) =>
                            handleVersionChange(
                                side,
                                detail.selectedOption.value === LATEST_VERSION
                                    ? undefined
                                    : detail.selectedOption.value
                            )
                        }
                        statusType={state.versionsStatus === "loading" ? "loading" : "finished"}
                        loadingText="Loading versions"
                        errorText="Could not load versions"
                        placeholder="Latest"
                        expandToViewport
                        ariaLabel={`${side === "left" ? "Left" : "Right"} file version`}
                    />
                </FormField>
            </div>
        </div>
    );

    /** One side on its own: used when the other side cannot be shown, so the readable side is still
     *  rendered instead of collapsing the whole comparison into one error. */
    const renderSidePane = (state: SideState) => {
        if (state.status === "loading") {
            return (
                <Box textAlign="center" padding="l">
                    <Spinner />
                    <Box variant="p" margin={{ top: "xs" }}>
                        Loading file...
                    </Box>
                </Box>
            );
        }
        if (state.status === "error" && state.error) {
            const header =
                state.error.kind === "unauthenticated"
                    ? "Signed out"
                    : state.error.kind === "forbidden"
                    ? "Not authorized"
                    : state.error.kind === "archived"
                    ? "Version archived"
                    : state.error.kind === "unavailable"
                    ? "File unavailable"
                    : state.error.kind === "binary"
                    ? "Binary file"
                    : state.error.kind === "encoding"
                    ? "Unsupported text encoding"
                    : state.error.kind === "too-large"
                    ? "File too large"
                    : "Could not load file";
            const informational =
                state.error.kind === "binary" ||
                state.error.kind === "encoding" ||
                state.error.kind === "too-large";
            return (
                <Box padding="m" data-testid={`text-diff-side-${state.error.kind}`}>
                    <Alert
                        type={
                            informational
                                ? "info"
                                : state.error.kind === "failed"
                                ? "error"
                                : "warning"
                        }
                        header={header}
                    >
                        {state.error.message}
                        {state.error.kind !== "forbidden" &&
                            state.error.kind !== "unauthenticated" &&
                            state.versions.length > 0 && (
                                // A block element (<p>), not variant="small" (an inline <small>),
                                // so the hint starts on its own line after the message (#1237).
                                <Box
                                    variant="p"
                                    fontSize="body-s"
                                    color="text-body-secondary"
                                    padding={{ top: "xs" }}
                                    data-testid="text-diff-side-version-hint"
                                >
                                    Pick another version above to compare it instead.
                                </Box>
                            )}
                    </Alert>
                </Box>
            );
        }
        return (
            <SyntaxHighlighter
                language={language}
                style={isDark ? vs2015 : docco}
                showLineNumbers
                customStyle={{
                    margin: 0,
                    background: "transparent",
                    fontFamily: 'Monaco, Menlo, "Ubuntu Mono", monospace',
                    fontSize: "12px",
                }}
            >
                {state.content}
            </SyntaxHighlighter>
        );
    };

    // ---- Render -----------------------------------------------------------------------------

    if (!sides) {
        return (
            <div
                style={{
                    display: "flex",
                    flexDirection: "column",
                    justifyContent: "center",
                    alignItems: "center",
                    height: "100%",
                    padding: "20px",
                    textAlign: "center",
                }}
            >
                <div style={{ color: "var(--vams-color-error)", fontSize: "16px" }}>
                    Error loading diff
                </div>
                <div style={{ color: "var(--vams-text-secondary)", fontSize: "14px" }}>
                    Text Diff needs exactly two files to compare.
                </div>
            </div>
        );
    }

    if (depsStatus === "error") {
        return (
            <div
                style={{
                    display: "flex",
                    flexDirection: "column",
                    justifyContent: "center",
                    alignItems: "center",
                    height: "100%",
                    padding: "20px",
                    textAlign: "center",
                }}
            >
                <div style={{ color: "var(--vams-color-error)", fontSize: "16px" }}>
                    Error loading diff
                </div>
                <div style={{ color: "var(--vams-text-secondary)", fontSize: "14px" }}>
                    {depsError || "Diff library could not be loaded."}
                </div>
            </div>
        );
    }

    const bothLoading = SIDES.every((side) => sides[side].status === "loading");
    if (depsStatus === "loading" || bothLoading) {
        return (
            <div
                style={{
                    display: "flex",
                    justifyContent: "center",
                    alignItems: "center",
                    height: "100%",
                }}
            >
                <Box textAlign="center">
                    <Spinner size="large" />
                    <Box variant="p" margin={{ top: "s" }}>
                        Loading diff...
                    </Box>
                </Box>
            </div>
        );
    }

    const bothReady = SIDES.every((side) => sides[side].status === "ready");
    // Identical text on both sides. With "Collapse unchanged" on, the library folds the whole file
    // into one "@@ -0,N +0,N @@" expander and the pane reads as empty; this is the seed a lone file
    // starts from (latest vs latest), so say so instead of leaving a blank diff.
    const identical = bothReady && sides.left.content === sides.right.content;
    const DiffViewer = TextDiffDependencyManager.getDiffViewer();
    const DiffMethod = TextDiffDependencyManager.getDiffMethod();
    const compareMethod =
        granularity === "chars"
            ? DiffMethod.CHARS
            : granularity === "words"
            ? DiffMethod.WORDS
            : DiffMethod.LINES;
    const leftLabel = sideLabel(sides.left.file, crossAsset, sides.left.versions);
    const rightLabel = sideLabel(sides.right.file, crossAsset, sides.right.versions);

    return (
        <div
            data-testid="text-diff-viewer"
            style={{
                display: "flex",
                flexDirection: "column",
                height: "100%",
                backgroundColor: "var(--vams-bg-secondary)",
                ...HOST_TEXT_RESET,
            }}
        >
            {/* Controls — compact, one row, wrapping on narrow hosts */}
            <div
                data-testid="text-diff-controls"
                style={{
                    padding: "8px 16px",
                    borderBottom: "1px solid var(--vams-border-default)",
                    backgroundColor: "var(--vams-bg-primary)",
                    display: "flex",
                    alignItems: "center",
                    gap: "16px",
                    flexWrap: "wrap",
                }}
            >
                <SegmentedControl
                    selectedId={splitView ? "split" : "inline"}
                    onChange={({ detail }) => setSplitView(detail.selectedId === "split")}
                    label="Diff layout"
                    options={[
                        { id: "split", text: "Side-by-side" },
                        { id: "inline", text: "Inline" },
                    ]}
                />
                <SegmentedControl
                    selectedId={granularity}
                    onChange={({ detail }) => setGranularity(detail.selectedId as DiffGranularity)}
                    label="Diff granularity"
                    options={[
                        { id: "lines", text: "Line" },
                        { id: "words", text: "Word" },
                        { id: "chars", text: "Character" },
                    ]}
                />
                <Toggle
                    checked={showLineNumbers}
                    onChange={({ detail }) => setShowLineNumbers(detail.checked)}
                >
                    Line numbers
                </Toggle>
                <Toggle
                    checked={collapseUnchanged}
                    onChange={({ detail }) => setCollapseUnchanged(detail.checked)}
                >
                    Collapse unchanged
                </Toggle>
                {collapseUnchanged && (
                    <div style={{ minWidth: "120px" }} data-testid="text-diff-context-lines">
                        <Select
                            selectedOption={
                                CONTEXT_LINE_OPTIONS.find(
                                    (option) => option.value === String(contextLines)
                                ) || CONTEXT_LINE_OPTIONS[0]
                            }
                            options={CONTEXT_LINE_OPTIONS}
                            onChange={({ detail }) =>
                                setContextLines(
                                    Number(detail.selectedOption.value ?? DEFAULT_CONTEXT_LINES)
                                )
                            }
                            expandToViewport
                            ariaLabel="Context lines around each change"
                        />
                    </div>
                )}
            </div>

            {/* Per-side identity + version pickers */}
            <div
                style={{
                    padding: "8px 16px",
                    borderBottom: "1px solid var(--vams-border-default)",
                    backgroundColor: "var(--vams-bg-primary)",
                    display: "flex",
                    gap: "24px",
                    flexWrap: "wrap",
                }}
            >
                {SIDES.map((side) => renderSideHeader(side, sides[side]))}
            </div>

            {/* Diff, or per-side panes when a side cannot be shown */}
            <div style={{ flex: 1, overflow: "auto" }}>
                {identical && (
                    <Box padding={{ horizontal: "m", top: "s" }}>
                        <Alert type="info" data-testid="text-diff-identical-notice">
                            No differences to show — the selected versions are identical. Pick
                            another version for one side to compare.
                        </Alert>
                    </Box>
                )}
                {bothReady ? (
                    <DiffViewer
                        oldValue={sides.left.content}
                        newValue={sides.right.content}
                        splitView={splitView}
                        useDarkTheme={isDark}
                        styles={DIFF_STYLE_OVERRIDES}
                        // Inline view renders only the LEFT title block, so it carries both names.
                        leftTitle={renderDiffTitle(
                            splitView ? leftLabel : `${leftLabel}  \u2192  ${rightLabel}`,
                            "left"
                        )}
                        rightTitle={renderDiffTitle(rightLabel, "right")}
                        compareMethod={compareMethod}
                        // `compareMethod` alone does not stop the library from marking words INSIDE a
                        // changed line — that is a separate switch. Line granularity means whole-line
                        // changes only, so turn the intra-line marks off there.
                        disableWordDiff={granularity === "lines"}
                        hideLineNumbers={!showLineNumbers}
                        showDiffOnly={collapseUnchanged}
                        extraLinesSurroundingDiff={contextLines}
                        renderContent={renderHighlightedContent}
                    />
                ) : (
                    <div style={{ display: "flex", height: "100%" }}>
                        {SIDES.map((side, index) => (
                            <div
                                key={side}
                                style={{
                                    flex: 1,
                                    minWidth: 0,
                                    overflow: "auto",
                                    borderLeft:
                                        index > 0
                                            ? "1px solid var(--vams-border-default)"
                                            : undefined,
                                }}
                            >
                                {renderSidePane(sides[side])}
                            </div>
                        ))}
                    </div>
                )}
            </div>
        </div>
    );
};

export default TextDiffViewerComponent;
