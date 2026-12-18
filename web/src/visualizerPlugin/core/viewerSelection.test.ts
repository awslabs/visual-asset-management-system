/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The Text Diff Viewer shipped with `supportsMultiFile: true`, so the VISUALIZE path offered it for
 * any two text files ("Visualize Selected Files" / search "View Selected (2)") even though it only
 * renders `compareFiles`, which visualize never passes — the user got an immediate "needs exactly two
 * files" error. A compare-only viewer declares `compareMode.compareOnly` and is never a visualize
 * option, while compare mode keeps offering it exactly as before.
 */

import {
    admitsCompareSelection,
    admitsDatasetSelection,
    admitsVisualizeSelection,
    datasetRefusalMessage,
    availableViewerModes,
    compareContextForSelection,
    hasCompareViewer,
    hasVisualizeViewer,
    isCompareOnlyViewer,
    LONE_FILE_COMPARE_CONTEXT,
} from "./viewerSelection";
import { CompareContext } from "./compareShape";
import { NO_EXTENSION } from "./extensionMatching";
import { CompareModeConfig, ViewerConfig, ViewerPluginConfig } from "./types";
import shippedConfig from "../config/viewerConfig.json";
import shippedAddonConfig from "../config/addonViewerConfig.json";

const viewer = (overrides: Partial<ViewerPluginConfig> = {}): ViewerPluginConfig => ({
    id: "test-viewer",
    name: "Test Viewer",
    description: "",
    componentPath: "./viewers/Test/TestComponent",
    supportedExtensions: [".txt", ".md"],
    supportsMultiFile: false,
    canFullscreen: true,
    priority: 1,
    dependencies: [],
    loadStrategy: "lazy",
    category: "document",
    ...overrides,
});

const compare = (overrides: Partial<CompareModeConfig> = {}): CompareModeConfig => ({
    enabled: true,
    minFiles: 2,
    maxFiles: 2,
    allowSameFileDifferentVersions: true,
    allowDifferentFiles: true,
    allowCrossAsset: true,
    ...overrides,
});

/** Mirrors the shipped text-diff-viewer: compare-only, two files. */
const compareOnlyViewer = viewer({
    id: "text-diff-viewer",
    compareMode: compare({ compareOnly: true }),
});

/** A viewer that visualizes single files AND can compare two — compare is orthogonal here. */
const visualizeAndCompareViewer = viewer({
    id: "dual-viewer",
    compareMode: compare(),
});

const twoDistinctFiles: CompareContext = { fileCount: 2, shape: "different-files" };
const twoVersions: CompareContext = { fileCount: 2, shape: "same-file-versions" };

describe("isCompareOnlyViewer", () => {
    it("is true only when compareMode.compareOnly is set", () => {
        expect(isCompareOnlyViewer(compareOnlyViewer)).toBe(true);
        expect(isCompareOnlyViewer(visualizeAndCompareViewer)).toBe(false);
        expect(isCompareOnlyViewer(viewer())).toBe(false);
    });
});

describe("admitsVisualizeSelection", () => {
    it("never offers a compare-only viewer for two matching files", () => {
        expect(admitsVisualizeSelection(compareOnlyViewer, [".txt"], true)).toBe(false);
        expect(admitsVisualizeSelection(compareOnlyViewer, [".txt", ".md"], true)).toBe(false);
    });

    it("never offers a compare-only viewer for a single matching file either", () => {
        // Same defect, one file: the viewer would render "needs exactly two files".
        expect(admitsVisualizeSelection(compareOnlyViewer, [".txt"], false)).toBe(false);
    });

    it("ignores supportsMultiFile on a compare-only viewer", () => {
        // The regression shipped with supportsMultiFile: true; the flag must not re-admit it.
        const misdeclared = viewer({
            supportsMultiFile: true,
            compareMode: compare({ compareOnly: true }),
        });
        expect(admitsVisualizeSelection(misdeclared, [".txt"], true)).toBe(false);
        expect(admitsVisualizeSelection(misdeclared, [".txt"], false)).toBe(false);
    });

    it("keeps compare capability orthogonal when compareOnly is not set", () => {
        expect(admitsVisualizeSelection(visualizeAndCompareViewer, [".txt"], false)).toBe(true);
        // Multi-file visualize still needs supportsMultiFile, as for any viewer.
        expect(admitsVisualizeSelection(visualizeAndCompareViewer, [".txt"], true)).toBe(false);
        expect(
            admitsVisualizeSelection(
                viewer({ supportsMultiFile: true, compareMode: compare() }),
                [".txt"],
                true
            )
        ).toBe(true);
    });

    it("applies the pre-existing multi-file and extension gates", () => {
        const single = viewer();
        expect(admitsVisualizeSelection(single, [".txt"], false)).toBe(true);
        expect(admitsVisualizeSelection(single, [".txt"], true)).toBe(false);
        expect(admitsVisualizeSelection(viewer({ supportsMultiFile: true }), [".txt"], true)).toBe(
            true
        );
        expect(admitsVisualizeSelection(single, [".ply"], false)).toBe(false);
        expect(
            admitsVisualizeSelection(viewer({ supportsMultiFile: true }), [".txt", ".ply"], true)
        ).toBe(false);
    });
});

describe("admitsCompareSelection", () => {
    it("still offers a compare-only viewer for two files in compare mode", () => {
        expect(admitsCompareSelection(compareOnlyViewer, [".txt"], twoDistinctFiles)).toBe(true);
        expect(admitsCompareSelection(compareOnlyViewer, [".txt"], twoVersions)).toBe(true);
        expect(
            admitsCompareSelection(compareOnlyViewer, [".txt"], {
                ...twoDistinctFiles,
                crossAsset: true,
            })
        ).toBe(true);
    });

    it("offers a compare-capable visualize viewer too — compareOnly is not required", () => {
        expect(admitsCompareSelection(visualizeAndCompareViewer, [".txt"], twoDistinctFiles)).toBe(
            true
        );
    });

    it("never offers a viewer without an enabled compareMode block", () => {
        expect(
            admitsCompareSelection(viewer({ supportsMultiFile: true }), [".txt"], twoDistinctFiles)
        ).toBe(false);
        expect(
            admitsCompareSelection(
                viewer({ compareMode: compare({ enabled: false }) }),
                [".txt"],
                twoDistinctFiles
            )
        ).toBe(false);
    });

    it("enforces the file-count window and extension support", () => {
        expect(
            admitsCompareSelection(compareOnlyViewer, [".txt"], {
                fileCount: 3,
                shape: "different-files",
            })
        ).toBe(false);
        expect(
            admitsCompareSelection(compareOnlyViewer, [".txt"], {
                fileCount: 1,
                shape: "same-file-versions",
            })
        ).toBe(false);
        expect(admitsCompareSelection(compareOnlyViewer, [".txt", ".ply"], twoDistinctFiles)).toBe(
            false
        );
        // Without a context the count falls back to the extension list.
        expect(admitsCompareSelection(compareOnlyViewer, [".txt", ".md"])).toBe(true);
        expect(admitsCompareSelection(compareOnlyViewer, [".txt"])).toBe(false);
    });

    it("applies the selection-shape gates from compareShape", () => {
        const versionsOnly = viewer({
            compareMode: compare({ allowDifferentFiles: false, allowCrossAsset: false }),
        });
        expect(admitsCompareSelection(versionsOnly, [".txt"], twoVersions)).toBe(true);
        expect(admitsCompareSelection(versionsOnly, [".txt"], twoDistinctFiles)).toBe(false);
        expect(
            admitsCompareSelection(versionsOnly, [".txt"], { ...twoVersions, crossAsset: true })
        ).toBe(false);
    });
});

// ---------------------------------------------------------------------------------------------
// Selection-level helpers: the inputs for the Visualize/Compare toggle and the "View / Compare
// Selected" gates (FileViewerModal, SearchPageListView, FileDetailsPanel, version lists).
// ---------------------------------------------------------------------------------------------

/** A regular single-file text viewer, like the shipped text-viewer. */
const singleTextViewer = viewer({ id: "text-viewer" });
/** A regular multi-file viewer for point clouds (nothing to do with text). */
const multiCloudViewer = viewer({
    id: "potree",
    supportedExtensions: [".las", ".laz"],
    supportsMultiFile: true,
});
/** The preview viewer is never a candidate on either path. */
const previewViewer = viewer({
    id: "preview-viewer",
    isPreviewViewer: true,
    supportedExtensions: [".txt", ".png", ".las"],
    supportsMultiFile: true,
    compareMode: compare(),
});
const registry = [singleTextViewer, multiCloudViewer, compareOnlyViewer, previewViewer];

describe("hasVisualizeViewer / hasCompareViewer", () => {
    it("counts only regular viewers towards visualize", () => {
        expect(hasVisualizeViewer(registry, [".txt"], false)).toBe(true);
        // Two text files: the only multi-file text-capable viewer is the compare-only differ.
        expect(hasVisualizeViewer(registry, [".txt"], true)).toBe(false);
        expect(hasVisualizeViewer(registry, [".las", ".laz"], true)).toBe(true);
        expect(hasVisualizeViewer([compareOnlyViewer], [".txt"], false)).toBe(false);
    });

    it("counts only compare-capable viewers towards compare", () => {
        expect(hasCompareViewer(registry, [".txt"], twoDistinctFiles)).toBe(true);
        expect(hasCompareViewer(registry, [".txt"], twoVersions)).toBe(true);
        expect(hasCompareViewer(registry, [".las"], twoDistinctFiles)).toBe(false);
        expect(
            hasCompareViewer(registry, [".txt"], { fileCount: 1, shape: "same-file-versions" })
        ).toBe(false);
        expect(
            hasCompareViewer(registry, [".txt"], { fileCount: 3, shape: "different-files" })
        ).toBe(false);
    });

    it("never lets the preview viewer answer either question", () => {
        expect(hasVisualizeViewer([previewViewer], [".png"], false)).toBe(false);
        expect(hasCompareViewer([previewViewer], [".png"], twoDistinctFiles)).toBe(false);
    });
});

describe("compareContextForSelection", () => {
    it("judges a lone file as two versions of itself", () => {
        expect(compareContextForSelection([".txt"], false)).toEqual(LONE_FILE_COMPARE_CONTEXT);
        expect(
            compareContextForSelection([".txt"], false, {
                fileCount: 1,
                shape: "same-file-versions",
                crossAsset: false,
            })
        ).toEqual(LONE_FILE_COMPARE_CONTEXT);
        expect(LONE_FILE_COMPARE_CONTEXT).toEqual({
            fileCount: 2,
            shape: "same-file-versions",
            crossAsset: false,
        });
    });

    it("passes a multi-file selection through untouched", () => {
        expect(compareContextForSelection([".txt"], true, twoDistinctFiles)).toBe(twoDistinctFiles);
        expect(compareContextForSelection([".txt", ".md"], true)).toBeUndefined();
        // One extension but flagged multi-file (two files of one type): not a lone file.
        expect(compareContextForSelection([".txt"], true, twoVersions)).toBe(twoVersions);
    });
});

describe("availableViewerModes", () => {
    it("offers BOTH modes for one text file: a differ diffs it against another version of itself", () => {
        // The single-file Visualize ↔ Compare toggle. The host seeds [this version, latest].
        expect(availableViewerModes(registry, [".txt"], false)).toEqual({
            visualize: true,
            compare: true,
        });
        // The same answer whether or not the caller resolved the (one-file) context.
        expect(
            availableViewerModes(registry, [".txt"], false, {
                fileCount: 1,
                shape: "same-file-versions",
            })
        ).toEqual({ visualize: true, compare: true });
    });

    it("offers Visualize only for one file no differ handles — admission, not an extension list", () => {
        expect(availableViewerModes(registry, [".las"], false)).toEqual({
            visualize: true,
            compare: false,
        });
        // A differ that only diffs DISTINCT files cannot diff one file against its own versions.
        const distinctOnly = [
            singleTextViewer,
            viewer({
                id: "distinct-differ",
                compareMode: compare({ compareOnly: true, allowSameFileDifferentVersions: false }),
            }),
        ];
        expect(availableViewerModes(distinctOnly, [".txt"], false)).toEqual({
            visualize: true,
            compare: false,
        });
    });

    it("never lets the lone-file rule put a compare-only viewer on the visualize path", () => {
        expect(availableViewerModes([compareOnlyViewer], [".txt"], false)).toEqual({
            visualize: false,
            compare: true,
        });
    });

    it("offers only Compare for two text files (no multi-file text visualizer)", () => {
        expect(availableViewerModes(registry, [".txt"], true, twoDistinctFiles)).toEqual({
            visualize: false,
            compare: true,
        });
        expect(availableViewerModes(registry, [".txt"], true, twoVersions)).toEqual({
            visualize: false,
            compare: true,
        });
    });

    it("offers only Visualize for two point clouds (no differ for them)", () => {
        expect(availableViewerModes(registry, [".las", ".laz"], true, twoDistinctFiles)).toEqual({
            visualize: true,
            compare: false,
        });
    });

    it("offers neither for a type nothing handles, or a mixed selection", () => {
        expect(availableViewerModes(registry, [".png"], false)).toEqual({
            visualize: false,
            compare: false,
        });
        expect(availableViewerModes(registry, [".txt", ".las"], true, twoDistinctFiles)).toEqual({
            visualize: false,
            compare: false,
        });
    });

    it("offers both when a hybrid viewer admits the selection on both paths", () => {
        const both = [viewer({ id: "dual", supportsMultiFile: true, compareMode: compare() })];
        expect(availableViewerModes(both, [".txt"], true, twoDistinctFiles)).toEqual({
            visualize: true,
            compare: true,
        });
    });
});

// ---------------------------------------------------------------------------------------------
// Config guard over the SHIPPED viewerConfig.json. The design rule is: a viewer is EITHER a
// compare-differ (compareMode.compareOnly) OR a regular viewer — no hybrid. These assertions fail
// the build if someone adds a compare block without compareOnly, or a compare-only viewer that the
// visualize path would offer for any file count.
// ---------------------------------------------------------------------------------------------

describe("shipped viewerConfig.json compare contract", () => {
    const shipped = [
        ...(shippedConfig as ViewerConfig).viewers,
        ...(shippedAddonConfig as ViewerConfig).viewers,
    ];
    const compareCapable = shipped.filter((v) => v.compareMode?.enabled);
    const compareOnly = shipped.filter(isCompareOnlyViewer);

    it("ships at least one compare-only viewer (the text differ)", () => {
        expect(compareOnly.map((v) => v.id)).toContain("text-diff-viewer");
    });

    it("has no hybrid: every compare-capable viewer is compare-only", () => {
        const hybrids = compareCapable.filter((v) => !isCompareOnlyViewer(v)).map((v) => v.id);
        expect(hybrids).toEqual([]);
    });

    it("keeps compare-only viewers off the visualize path for ANY file count", () => {
        for (const v of compareOnly) {
            for (const ext of v.supportedExtensions) {
                expect(admitsVisualizeSelection(v, [ext], false)).toBe(false); // one file
                expect(admitsVisualizeSelection(v, [ext], true)).toBe(false); // N files
            }
            // ... and regardless of the (visualize-only) multi-file flag.
            expect(v.supportsMultiFile).toBe(false);
        }
    });

    it("still offers each compare-only viewer inside its own file-count window", () => {
        for (const v of compareOnly) {
            const { minFiles, maxFiles } = v.compareMode!;
            const ext = v.supportedExtensions[0];
            expect(
                admitsCompareSelection(v, [ext], { fileCount: minFiles, shape: "different-files" })
            ).toBe(true);
            expect(
                admitsCompareSelection(v, [ext], {
                    fileCount: minFiles,
                    shape: "same-file-versions",
                })
            ).toBe(true);
            expect(
                admitsCompareSelection(v, [ext], {
                    fileCount: minFiles - 1,
                    shape: "different-files",
                })
            ).toBe(false);
            expect(
                admitsCompareSelection(v, [ext], {
                    fileCount: maxFiles + 1,
                    shape: "different-files",
                })
            ).toBe(false);
        }
    });

    it("offers a differ, and only a differ, for two shipped text files", () => {
        const modes = availableViewerModes(shipped, [".txt"], true, twoDistinctFiles);
        expect(modes.compare).toBe(true);
        expect(modes.visualize).toBe(false);
        // A binary type no differ handles gets no compare mode.
        expect(availableViewerModes(shipped, [".png"], true, twoDistinctFiles).compare).toBe(false);
    });

    it("offers the single-file Visualize/Compare toggle for a shipped text type only", () => {
        expect(availableViewerModes(shipped, [".txt"], false)).toEqual({
            visualize: true,
            compare: true,
        });
        expect(availableViewerModes(shipped, [".json"], false).compare).toBe(true);
        // A lone image or mesh keeps Visualize only: no shipped differ admits its type.
        expect(availableViewerModes(shipped, [".png"], false)).toEqual({
            visualize: true,
            compare: false,
        });
        expect(availableViewerModes(shipped, [".glb"], false).compare).toBe(false);
    });
});

describe("shipped viewerConfig.json: files without an extension (#1198)", () => {
    const shipped = [
        ...(shippedConfig as ViewerConfig).viewers,
        ...(shippedAddonConfig as ViewerConfig).viewers,
    ];
    const regular = shipped.filter((v) => !v.isPreviewViewer && v.enabled !== false);
    const idsAdmitting = (exts: string[], isMultiFile: boolean) =>
        regular.filter((v) => admitsVisualizeSelection(v, exts, isMultiFile)).map((v) => v.id);

    it("offers exactly the Text Viewer for one extensionless file, so it auto-opens", () => {
        expect(idsAdmitting([NO_EXTENSION], false)).toEqual(["text-viewer"]);
    });

    it("offers both modes for one extensionless file (the differ diffs its versions)", () => {
        expect(availableViewerModes(shipped, [NO_EXTENSION], false)).toEqual({
            visualize: true,
            compare: true,
        });
        expect(
            regular
                .filter((v) => admitsCompareSelection(v, [NO_EXTENSION], LONE_FILE_COMPARE_CONTEXT))
                .map((v) => v.id)
        ).toEqual(["text-diff-viewer"]);
    });

    it("compares an extensionless file with a text file (LICENSE vs LICENSE.txt) in the differ only", () => {
        const ctx: CompareContext = { fileCount: 2, shape: "different-files", crossAsset: false };
        expect(availableViewerModes(shipped, [NO_EXTENSION, ".txt"], true, ctx)).toEqual({
            visualize: false,
            compare: true,
        });
    });

    it("keeps an extensionless file out of every multi-file 3D viewer", () => {
        // Before #1198 the extensionless file was dropped from the set, so README + x.3dm was judged
        // as [".3dm"] and the multi-file Online 3D Viewer took a file it never checked.
        expect(idsAdmitting([NO_EXTENSION, ".3dm"], true)).toEqual([]);
        expect(idsAdmitting([NO_EXTENSION, ".glb"], true)).toEqual([]);
        expect(
            availableViewerModes(shipped, [NO_EXTENSION, ".glb"], true, {
                fileCount: 2,
                shape: "different-files",
            })
        ).toEqual({ visualize: false, compare: false });
    });

    it("lists the token only on the two text viewers", () => {
        expect(
            shipped
                .filter((v) => v.supportedExtensions.includes(NO_EXTENSION))
                .map((v) => v.id)
                .sort()
        ).toEqual(["text-diff-viewer", "text-viewer"]);
    });

    it("leaves files with an extension exactly as before", () => {
        expect(idsAdmitting([".txt"], false)).toEqual(["text-viewer"]);
        expect(idsAdmitting([".json"], false).sort()).toEqual(["cesium-viewer", "text-viewer"]);
    });
});

describe("dataset mode selection", () => {
    const dataset = (overrides: Partial<ViewerPluginConfig> = {}) =>
        viewer({
            supportedExtensions: [".mp4"],
            datasetMode: { enabled: true, maxFiles: 3 },
            ...overrides,
        });
    const all: ViewerPluginConfig[] = [
        ...(shippedConfig as unknown as ViewerConfig).viewers,
        ...(shippedAddonConfig as unknown as ViewerConfig).viewers,
    ];

    it("admits one to maxFiles files of a listed type", () => {
        expect(admitsDatasetSelection(dataset(), [".mp4"], 1)).toBe(true);
        expect(admitsDatasetSelection(dataset(), [".mp4"], 3)).toBe(true);
        expect(admitsDatasetSelection(dataset(), [".mp4"], 0)).toBe(false);
        expect(admitsDatasetSelection(dataset(), [".mp4"], 4)).toBe(false);
    });

    it("refuses an unlisted type, a disabled block and a missing block", () => {
        expect(admitsDatasetSelection(dataset(), [".mp4", ".png"], 2)).toBe(false);
        expect(
            admitsDatasetSelection(
                dataset({ datasetMode: { enabled: false, maxFiles: 3 } }),
                [".mp4"],
                1
            )
        ).toBe(false);
        expect(admitsDatasetSelection(dataset({ datasetMode: undefined }), [".mp4"], 1)).toBe(
            false
        );
    });

    it("an extensionless set is admitted by a viewer that lists the token", () => {
        const config = viewer({
            supportedExtensions: [".txt", NO_EXTENSION],
            datasetMode: { enabled: true, maxFiles: 3 },
        });
        expect(admitsDatasetSelection(config, [NO_EXTENSION], 2)).toBe(true);
    });

    it("an entry without the block is never offered", () => {
        all.filter((c) => !c.datasetMode).forEach((c) =>
            expect(admitsDatasetSelection(c, c.supportedExtensions.slice(0, 1), 1)).toBe(false)
        );
    });

    it("adding a datasetMode block leaves the visualize and compare admissions unchanged", () => {
        all.forEach((c) => {
            const withBlock = { ...c, datasetMode: { enabled: true, maxFiles: 5 } };
            const ext = c.supportedExtensions.slice(0, 1);
            expect(admitsVisualizeSelection(withBlock, ext, false)).toBe(
                admitsVisualizeSelection(c, ext, false)
            );
            expect(admitsCompareSelection(withBlock, ext, twoDistinctFiles)).toBe(
                admitsCompareSelection(c, ext, twoDistinctFiles)
            );
        });
    });

    it("names the cap when the set is too large", () => {
        expect(datasetRefusalMessage([dataset()], [".mp4"], 1501)).toBe(
            "This selection has 1501 files (.mp4); the viewers for these files open at most 3. Select fewer files."
        );
        const big = dataset({ datasetMode: { enabled: true, maxFiles: 1500 } });
        expect(datasetRefusalMessage([big], [".mp4"], 1501)).toBe(
            "This selection has 1501 files (.mp4); the viewers for these files open at most 1500. Select fewer files."
        );
        expect(datasetRefusalMessage([big], [".mp4"], 1500)).toBeNull();
        expect(datasetRefusalMessage([big], [".png"], 2000)).toBeNull();
    });

    it("names the extensionless token in words", () => {
        const config = viewer({
            supportedExtensions: [NO_EXTENSION],
            datasetMode: { enabled: true, maxFiles: 2 },
        });
        expect(datasetRefusalMessage([config], [NO_EXTENSION], 3)).toContain("(no extension)");
    });
});
