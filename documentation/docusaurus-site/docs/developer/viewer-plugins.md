# Viewer Plugin Development

This guide covers the VAMS Visualizer Plugin System, a modular architecture for file viewers that supports viewer plugins for 3D models, point clouds, media, documents, and data formats.

## Architecture Overview

The plugin system uses a configuration-driven approach with lazy loading. No core code changes are needed to add new viewers.

```mermaid
graph TD
    Config["viewerConfig.json"] --> Registry["PluginRegistry (singleton)"]
    Manifest["manifest.ts"] --> Registry
    Registry --> Meta["Plugin Metadata (registered at startup)"]
    Meta --> Load["On-Demand Component Loading"]
    Load --> Viewer["Active Viewer Component"]
    Viewer --> DM["DependencyManager (optional)"]
    Viewer --> SM["StylesheetManager"]
```

### Core Components

| Component         | File                            | Purpose                                                                                |
| ----------------- | ------------------------------- | -------------------------------------------------------------------------------------- |
| PluginRegistry    | `core/PluginRegistry.ts`        | Singleton that manages all viewer plugins                                              |
| viewerConfig.json | `config/viewerConfig.json`      | JSON configuration for the core plugins                                                |
| manifest.ts       | `viewers/manifest.ts`           | Vite static analysis paths for dynamic imports                                         |
| StylesheetManager | `core/StylesheetManager.ts`     | Per-plugin CSS lifecycle management                                                    |
| streamFailure     | `core/streamFailure.ts`         | Names why a streamed or downloaded file failed to load (permission, archived, missing) |
| extensionMatching | `core/extensionMatching.ts`     | The filename rule and the `(none)` token                                               |
| textContent       | `core/textContent.ts`           | Text-or-binary check and bounded text loader                                           |
| DynamicViewer     | `components/DynamicViewer.tsx`  | Main viewer component for rendering                                                    |
| ViewerSelector    | `components/ViewerSelector.tsx` | UI for choosing between compatible viewers                                             |

The add-on viewers (see the [Add-ons Overview](addons-overview.md); the licensed VNTANA and VEERUM viewers ship disabled) are configured in `config/addonViewerConfig.json` and listed in `viewers/addonManifest.ts`; a fork's viewers go in `config/customViewerConfig.json` and `viewers/custom/customManifest.ts` (see [Extending VAMS in a Fork](customizing-vams.md)). `core/viewerSources.ts` merges the three tiers in the order core, add-on, custom, so on a priority tie a core viewer is listed before an add-on viewer.

### How It Works

1. **Initialization** -- `PluginRegistry.initialize()` reads the merged configuration (core, add-on and custom) and registers metadata for all enabled plugins. No components are loaded at this stage.
2. **Extension Matching** -- `getCompatibleViewers(extensions, isMultiFile)` returns metadata for all plugins that support the given file extensions.
3. **On-Demand Loading** -- `loadPlugin(pluginId)` dynamically imports the React component and optional dependency manager when a viewer is selected.
4. **Cleanup** -- `unloadPlugin(pluginId)` removes the component, cleans up dependencies, and removes plugin stylesheets.

## Current Viewers

VAMS ships with viewer plugins across five categories: 3D, Media, Document, Data, and Preview.

For the complete list of all viewers, supported extensions, priority resolution, and extension-to-viewer mapping, see [File Viewers](../concepts/viewers.md).

:::info[Priority System]
When multiple viewers support the same file extension, `getCompatibleViewers()` returns them sorted by `priority`, lowest number first, and the viewer selector lists them in that order. In a default deployment, for example, a `.json` file matches the Text Viewer (priority 1) and the Cesium 3D Tileset Viewer (priority 2).
:::

:::info[Automatic selection]
When several viewers match, `DynamicViewer` waits for the user to choose one, unless the first viewer in priority order sets `autoSelect: true` and no other match shares its priority; that viewer then opens automatically in visualize mode. A viewer of any tier (core, add-on or custom) can set it; of the shipped viewers, only an add-on viewer does ([Add-on viewers](../concepts/viewers.md#add-on-viewers)).
:::

## Creating a New Viewer Plugin

Adding a new viewer requires three to five steps, with no changes to core system code.

### Step 1: Create the Viewer Component

Create a directory and component file under `src/visualizerPlugin/viewers/`:

```
viewers/MyViewerPlugin/
  MyViewerComponent.tsx     # React component (required)
  dependencies.ts           # Dependency loader (optional)
  MyViewer.module.css       # Scoped styles (optional)
```

Implement the `ViewerPluginProps` interface:

```tsx
import React, { useEffect, useRef, useState } from "react";
import { ViewerPluginProps } from "../../core/types";
import { downloadAsset } from "../../../services/APIService";

const MyViewerComponent: React.FC<ViewerPluginProps> = ({
    assetId,
    databaseId,
    assetKey,
    multiFileKeys,
    versionId,
    assetVersionId,
    viewerMode,
    onViewerModeChange,
    onDeletePreview,
    isPreviewFile,
    customParameters,
}) => {
    const containerRef = useRef<HTMLDivElement>(null);
    const [loading, setLoading] = useState(true);
    const [error, setError] = useState<string | null>(null);

    useEffect(() => {
        const loadFile = async () => {
            if (!assetKey) return;
            try {
                setLoading(true);
                const response = await downloadAsset({
                    assetId,
                    databaseId,
                    key: assetKey,
                    versionId: versionId || "",
                    assetVersionId,
                    downloadType: "assetFile",
                });
                if (response !== false && Array.isArray(response) && response[0] !== false) {
                    // Use response[1] as the presigned URL
                    initializeViewer(containerRef.current, response[1]);
                }
            } catch (err: any) {
                setError(err?.message || "Failed to load file");
            } finally {
                setLoading(false);
            }
        };
        loadFile();

        return () => {
            // Cleanup viewer resources on unmount
        };
    }, [assetId, assetKey, databaseId, versionId, assetVersionId]);

    if (loading) return <div>Loading...</div>;
    if (error) return <div>Error: {error}</div>;

    return <div ref={containerRef} style={{ width: "100%", height: "100%" }} />;
};

export default MyViewerComponent;
```

### Step 2: Add to the Manifest

Update `src/visualizerPlugin/viewers/manifest.ts` with the component path:

```typescript
export const VIEWER_COMPONENTS = {
    // ... existing entries
    "./viewers/MyViewerPlugin/MyViewerComponent": "MyViewerPlugin/MyViewerComponent",
} as const;
```

If your viewer has a dependency manager, also add it:

```typescript
export const DEPENDENCY_MANAGERS = {
    // ... existing entries
    "./viewers/MyViewerPlugin/dependencies": "MyViewerPlugin/dependencies",
} as const;
```

### Step 3: Add Configuration

Add an entry to `src/visualizerPlugin/config/viewerConfig.json`:

```json
{
    "id": "my-viewer",
    "name": "My Custom Viewer",
    "description": "Description of what this viewer does",
    "componentPath": "./viewers/MyViewerPlugin/MyViewerComponent",
    "supportedExtensions": [".xyz", ".custom"],
    "supportsMultiFile": false,
    "canFullscreen": true,
    "priority": 1,
    "dependencies": [],
    "loadStrategy": "lazy",
    "category": "3d",
    "enabled": true
}
```

### Step 4 (Optional): Create a Dependency Manager

If your viewer requires external libraries, create a dependency manager:

```typescript
// viewers/MyViewerPlugin/dependencies.ts
import { StylesheetManager } from "../../core/StylesheetManager";

export class MyDependencyManager {
    private static loaded = false;
    private static readonly PLUGIN_ID = "my-viewer";

    static async loadDependencies(): Promise<void> {
        if (this.loaded) return;

        // Load stylesheets
        await StylesheetManager.loadStylesheet(this.PLUGIN_ID, "/path/to/styles.css");

        // Load external libraries
        const MyLib = await import("my-library");
        (window as any).MyLib = MyLib;

        this.loaded = true;
    }

    static cleanup(): void {
        StylesheetManager.removePluginStylesheets(this.PLUGIN_ID);
        this.loaded = false;
    }
}
```

When using a dependency manager, add the configuration fields to `viewerConfig.json`:

```json
{
    "dependencyManager": "./viewers/MyViewerPlugin/dependencies",
    "dependencyManagerClass": "MyDependencyManager",
    "dependencyManagerMethod": "loadDependencies",
    "dependencyCleanupMethod": "cleanup"
}
```

### Decoding in a Web Worker (optional)

A viewer that decodes a large file in JavaScript can run the decoder in a worker so the page stays responsive. The TIFF/TGA Image Viewer (`viewers/RasterImageViewerPlugin/`) is the reference:

-   `rasterWorker.ts` imports the decoders statically and answers `open` and `decode` messages with the same `RasterEngine` that the page can run. It posts `{ type: "ready" }` as its last statement.
-   `createRasterWorker.ts` creates the worker with `new Worker(new URL("./rasterWorker.ts", import.meta.url), { type: "module" })`. Keep `import.meta.url` in a module of its own: jest's CommonJS transform cannot evaluate it, so unit tests replace the module with `jest.mock`.
-   `rasterSession.ts` waits for `ready` before it sends the file, and decodes on the page with the same engine and caps when the worker cannot be created, its script cannot be loaded (blocked, 404 after a redeploy, no module worker support) or it does not start within 15 s. Only a worker that dies after it started is reported as a failure. `dispose()` rejects any request still in flight and terminates the worker.
-   The worker is a same-origin file under `assets/`, so it runs under the existing `worker-src 'self' blob: data:` directive and needs no CSP change. A decoder that expects `require` (such as `utif2`, which looks up `pako` through `require` or `self.pako`) needs its dependency placed on the global first; `pakoGlobal.ts` does this and is imported before `utif2`.
-   A viewer that relies on a worker for a decoder the page cannot run must say so in its documentation; this one can, so module workers (Chrome and Edge 80, Firefox 114, Safari 15) only improve responsiveness.
-   Treat the file as untrusted input: check header sizes against pixel and byte caps before allocating, and refuse a variant the decoder draws wrongly rather than showing wrong pixels.

### Step 5 (Optional): Custom Install Script

If your viewer requires build-time dependency installation beyond standard npm packages, create a custom install script:

1. Create a directory: `web/customInstalls/myviewer/`
2. Add an install script (typically `install.js` or `install.sh`)
3. Add the script to the `postinstall` chain in `web/package.json`

:::tip[Existing Install Scripts]
Review existing custom install scripts in `web/customInstalls/` for patterns. Viewers like Three.js, CesiumJS, and Potree all have custom install directories. The VNTANA and VEERUM scripts install their packages only when the viewer's entry is enabled, using `web/customInstalls/utility/checkViewerEnabled.js`. An add-on viewer's script can also read the deployment configuration and install only when its add-on and its viewer entry are both enabled; the add-on's own pages describe it.
:::

## Plugin Configuration Fields

| Field                        | Type     | Required | Description                                                                                                                                                                                                                                                                                                                        |
| ---------------------------- | -------- | -------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `id`                         | string   | Yes      | Unique plugin identifier                                                                                                                                                                                                                                                                                                           |
| `name`                       | string   | Yes      | Display name in the viewer selector UI                                                                                                                                                                                                                                                                                             |
| `description`                | string   | Yes      | Description shown to users                                                                                                                                                                                                                                                                                                         |
| `componentPath`              | string   | Yes      | Path for manifest lookup (must match manifest.ts key)                                                                                                                                                                                                                                                                              |
| `supportedExtensions`        | string[] | Yes      | File types this viewer handles: lowercase extensions (e.g., `[".obj", ".fbx"]`), `"*"` for any file, or `"(none)"` for files with no extension (see [Files without an extension](#files-without-an-extension))                                                                                                                     |
| `supportsMultiFile`          | boolean  | Yes      | Whether the viewer can handle multiple files simultaneously                                                                                                                                                                                                                                                                        |
| `canFullscreen`              | boolean  | Yes      | Whether the viewer supports fullscreen mode                                                                                                                                                                                                                                                                                        |
| `priority`                   | number   | Yes      | Selection order (lower = listed first when multiple viewers match)                                                                                                                                                                                                                                                                 |
| `autoSelect`                 | boolean  | No       | Opens automatically when it is the sole lowest-priority match                                                                                                                                                                                                                                                                      |
| `dependencies`               | string[] | Yes      | Required library names (informational)                                                                                                                                                                                                                                                                                             |
| `loadStrategy`               | string   | Yes      | `"lazy"` or `"eager"`. Not read; every viewer loads on first use.                                                                                                                                                                                                                                                                  |
| `category`                   | string   | Yes      | Viewer category: `3d`, `media`, `document`, `data`, or `preview`                                                                                                                                                                                                                                                                   |
| `enabled`                    | boolean  | Yes      | Whether the plugin is active                                                                                                                                                                                                                                                                                                       |
| `dependencyManager`          | string   | No       | Path to the dependency manager module                                                                                                                                                                                                                                                                                              |
| `dependencyManagerClass`     | string   | No       | Class name exported by the dependency module                                                                                                                                                                                                                                                                                       |
| `dependencyManagerMethod`    | string   | No       | Static method to call for loading dependencies                                                                                                                                                                                                                                                                                     |
| `dependencyCleanupMethod`    | string   | No       | Static method to call for cleanup                                                                                                                                                                                                                                                                                                  |
| `featuresEnabledRestriction` | string[] | No       | Required feature flags (all must be enabled)                                                                                                                                                                                                                                                                                       |
| `isPreviewViewer`            | boolean  | No       | `true` for the preview-only viewer                                                                                                                                                                                                                                                                                                 |
| `requiresPreprocessing`      | boolean  | No       | `true` if the viewer needs a preprocessing pipeline                                                                                                                                                                                                                                                                                |
| `customParameters`           | object   | No       | Viewer-specific configuration passed to the component                                                                                                                                                                                                                                                                              |
| `compareMode`                | object   | No       | Compare capability: `enabled`, `minFiles` and `maxFiles` (the file-count window), `allowSameFileDifferentVersions`, `allowDifferentFiles`, `allowCrossAsset`, and `compareOnly` (offer the viewer only in compare mode). A compare-capable viewer receives the ordered files as `compareFiles`, index 0 being the left (base) file |
| `datasetMode`                | object   | No       | Dataset capability: `enabled` and `maxFiles` (1 to 1500). A dataset-capable viewer receives the ordered files as `datasetFiles` (see Dataset mode below)                                                                                                                                                                           |

### Files without an extension

A viewer accepts files that have no extension (`README`, `LICENSE`, `Makefile`, `.gitignore`) by listing the token `"(none)"` in `supportedExtensions`. The shipped Text Viewer and Text Diff Viewer list it. The registry reads the extension from the last part of the file name, the same way as Python's `os.path.splitext`: a leading dot does not start an extension and a trailing dot leaves none, so `.gitignore` and `file.` have no extension, `.eslintrc.json` has `.json`, and `.env.example` has `.example`. A dotfile name listed as an extension (`".gitignore"`) therefore never matches; list `"(none)"` instead.

Every file in a selection must still match, so a selection that mixes a file without an extension and other files is offered only by a viewer that lists `"(none)"` and every other extension in it. The `"*"` wildcard matches files without an extension too.

A text-style viewer is offered by file name, so it can be handed binary content. Load the file through `loadTextFile(url, signal)` from `core/textContent.ts`, as the text viewers do: it reads the first 8 KiB with an HTTP `Range` request, classifies it with `classifyTextSample`, and returns `binary` or `unsupported-encoding` without downloading the rest when it is not text, or the decoded text (UTF-8, or UTF-16 with a byte-order mark) otherwise.

## Dependency Chain Loading

The PluginRegistry loads dependencies using configuration-driven method calls:

```typescript
// 1. Registry reads config
const { dependencyManagerClass, dependencyManagerMethod } = plugin.config;

// 2. Imports the dependency module dynamically
const depModule = await import("../viewers/MyViewerPlugin/dependencies");

// 3. Calls the specified class method
const depClass = depModule[dependencyManagerClass];
await depClass[dependencyManagerMethod]();

// 4. On cleanup, calls the cleanup method
await depClass[dependencyCleanupMethod]();
```

This pattern means the PluginRegistry contains zero plugin-specific code. All behavior is driven by `viewerConfig.json`.

## StylesheetManager

The `StylesheetManager` manages CSS lifecycle for viewer plugins, preventing style conflicts and memory leaks.

```typescript
import { StylesheetManager } from "../../core/StylesheetManager";

// Load a stylesheet for a plugin
await StylesheetManager.loadStylesheet(pluginId, href);

// Load multiple stylesheets
await StylesheetManager.loadStylesheets(pluginId, [href1, href2]);

// Remove all stylesheets for a plugin
StylesheetManager.removePluginStylesheets(pluginId);

// Get statistics about loaded stylesheets
const stats = StylesheetManager.getStats();

// Complete cleanup of all managed stylesheets
StylesheetManager.cleanup();
```

Stylesheets are automatically removed when `unloadPlugin()` is called, preventing CSS accumulation over time.

## Feature Flag Restrictions

Viewer plugins can be restricted based on deployment feature flags using the `featuresEnabledRestriction` configuration field.

### How It Works

During plugin registration, the PluginRegistry checks each plugin's `featuresEnabledRestriction` against the application's enabled features (loaded from `/api/secure-config`). Plugins with unmet feature requirements are silently excluded.

### Example: Needle USD Viewer

The Needle USD viewer requires the `ALLOWUNSAFEEVAL` feature flag because its WASM loader uses dynamic code execution:

```json
{
    "id": "needletools-usd-viewer",
    "featuresEnabledRestriction": ["ALLOWUNSAFEEVAL"]
}
```

To enable this viewer, set `app.webUi.allowUnsafeEvalFeatures` to `true` in the CDK `config.json`.

### Available Feature Flags

| Flag                       | Effect on Viewers                                                                                                                                                                                        |
| -------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `ALLOWUNSAFEEVAL`          | Enables the Needle USD, SuperSplat Editor, ThatOpen IFC BIM, Robotics Data and Miris viewers, plus the Online 3D Viewer `.3dm` and Three.js CAD formats (all require the `unsafe-eval` CSP directive)    |
| `LOCATIONSERVICES`         | Enables the GeoTIFF Map Viewer; can also gate other geospatial viewers                                                                                                                                   |
| `ASSET_DATA_CATALOG_ADDON` | Enables the Parquet Table, Time-Series Chart and Image Set viewers. In dataset mode they re-mint a file's download link once when the browser or S3 refuses it, and show the reason when that fails too. |
| `MIRIS_ADDON`              | Enables the Miris Spatial Streaming viewer, together with `ALLOWUNSAFEEVAL`                                                                                                                              |
| `MIRIS_UPLOAD`             | Offers the Miris viewer's **Stream with Miris** button                                                                                                                                                   |

### Multiple Requirements

When multiple features are specified, all must be enabled:

```json
{
    "featuresEnabledRestriction": ["ALLOWUNSAFEEVAL", "LOCATIONSERVICES"]
}
```

## Dataset mode

Dataset mode (`mode="dataset"` on `DynamicViewer`) opens up to `datasetMode.maxFiles` files of one type as one dataset. A viewer opts in with a `datasetMode` block and reads `datasetFiles` (ordered, each entry carrying its own database and asset), `datasetContext` and `datasetMode` from its props; `fileInfo` is not set.

-   **Links.** Get presigned URLs from `useDatasetUrls(files)` in `core/useDatasetUrls.ts`, not from one `downloadAsset` call per file. It sends one bulk download request per asset and per 1,500 files, keeps the links in memory only and never logs them. A chunk is re-minted at 80% of `expiresIn`, at most 45 minutes after the mint and at least 30 seconds after it, and `getUrl` never returns a link past its `expiresIn`. Call `reportExpired(file, failedUrl)` when a link fails: the first 403 re-mints, and a second 403 within 30 seconds of that re-mint marks the file unavailable. A request the route refuses as too large is split in halves. A failed re-mint keeps the links that are still valid until they expire and is retried after 30 s, doubling to 5 minutes. Sign-out drops every link.
-   **Keys.** Each `datasetFiles` entry's `key` is the file's path in its asset with its leading `/`, sent to the bulk download route as given.
-   **Refusals.** The API decides. A refused mint shows the API's own message (for example a quarantine refusal), the shared 403 text, or the network failure message; the viewer renders a per-file unavailable state instead of failing the whole dataset.
-   **Video Player.** Plays one file at a time with previous and next. It mints links for the block of 25 files around the opened one. A decode error, or an error on a link that is not due for renewal, shows a file error; any other error on a link that is due saves the position, reports the link expired and resumes on the fresh link. With a time window in `datasetContext` it seeks to the window start inside each file and pauses at the end.

## Trajectory overlay (optional)

A viewer that draws 3D scenes can draw a recorded path over its scene. The contract lives in `web/src/visualizerPlugin/overlays/`, has no network access and derives no permission, and a viewer that never uses it is unchanged.

-   `trajectoryOverlay.ts` holds one published `TrajectoryPath`: `frameId` (one frame, never mixed), `upAxis` (`z` for ROS frames, `y`), `xyz` (metres, three numbers per point), `timesNs` (strictly ascending nanoseconds since the epoch, `BigInt64Array`), optional `quat` (x, y, z, w per point, NaN for unknown) and `breaks` (indexes where data is missing before the point). At most 5,000 points; `setTrajectory` refuses anything else and keeps the old path. A publisher (the Data Catalog add-on reads the path from authorized catalog queries) calls `setTrajectory`; a viewer calls `getTrajectory`, `isTrajectoryVisible` and `subscribeTrajectory`.
-   `trajectoryPlayhead.ts` is the one file that supplies the time cursor: the page's shared playhead when one is registered with `setSharedPlayhead` (current time in epoch nanoseconds plus subscribe), else the overlay's own cursor.
-   `trajectoryScene.ts` draws the path into a three.js scene: `attachTrajectoryOverlay(THREE, scene)` returns a handle whose `dispose()` removes everything it added. The Three.js scene viewer calls it once the scene is ready (`ThreeJSViewerComponent.tsx`) and shows `TrajectoryOverlayControl`, which renders nothing until a path is published. Every node it adds carries `userData.vamsOverlay`, which the viewer's material library and scene statistics skip.

To add the overlay to another viewer, call `attachTrajectoryOverlay` with that viewer's `THREE` and scene (or read the contract and draw with its own library), dispose it with the viewer, and render `TrajectoryOverlayControl` where the viewer shows its controls (it is Cloudscape components in a flow layout, a checkbox, a text summary and a slider, and only its place over the canvas is set by the viewer). Draw coordinates relative to the first point so a far map frame keeps its precision. ([#3190](https://github.com/awslabs/visual-asset-management-system/issues/3190))

## Shared playhead

Viewers that show data over time can follow one clock, so a page that hosts several of them (a time-series chart, an image set and a point cloud, for example) moves them together. The contract is optional: a viewer that ignores it works unchanged, and a page with no clock gives a viewer none.

-   **The clock.** `core/playheadClock.ts` exports `createPlayheadClock()`. Time is an epoch nanosecond count held as a `bigint`, because a nanosecond epoch count does not fit in a double. The state is `{ time, range, playing, speed }`; the speed is 0.25 to 8. The clock has `seek`, `setRange`, `setRangeIfUnset`, `play`, `pause`, `setSpeed`, `subscribe` (returns the function that unsubscribes) and `dispose`.
-   **In React.** A host wraps its panes in `PlayheadProvider` (`core/playheadContext.tsx`). A viewer calls `usePlayhead()`, which returns the clock or `null`, and `usePlayheadState()` to re-render on each change. Do heavy work from `subscribe` instead, throttled and cancellable, because a clock that plays ticks once per animation frame.
-   **Publishing.** Call `clock.seek(time, "<your id>")` and ignore events whose `source` is your own id.
-   **Looking up a frame.** Keep a sorted array of nanosecond times and call `indexAtOrBefore(times, state.time)`: it gives the last entry at or before the playhead, or -1 when every entry is later, which is when the pane shows its empty message.
-   **What the clock is not.** It carries no data and no permission, makes no network request and stores nothing. A pane loads its data through the routes it already uses, which decide who may see what, and says so when it has nothing for the time.

## ViewerPluginProps Interface

All viewer components receive these props:

```typescript
interface ViewerPluginProps {
    assetId: string; // Asset identifier
    databaseId: string; // Database identifier
    assetKey?: string; // Single file S3 key
    multiFileKeys?: string[]; // Multiple file S3 keys
    multiFiles?: FileInfo[]; // Owning asset and database of each file in multiFileKeys
    fileInfo?: FileInfo; // The one file of a single-file selection: size and generated preview key
    versionId?: string; // File version
    assetVersionId?: string; // Asset version to read files from
    viewerMode: string; // Display mode ("collapse", "wide", "fullscreen")
    onViewerModeChange: (mode: string) => void;
    onDeletePreview?: () => void; // Callback to delete preview
    isPreviewFile?: boolean; // Whether this is a preview file
    customParameters?: Record<string, any>; // The entry's customParameters from viewerConfig.json
    compareMode?: boolean; // True when the viewer is rendered in compare mode
    compareFiles?: FileInfo[]; // Ordered files to compare (compare mode only); index 0 is the base
    datasetMode?: boolean; // True when the viewer is rendered in dataset mode
    datasetFiles?: FileInfo[]; // Ordered dataset entries (dataset mode only)
    datasetContext?: DatasetContext; // Time window and per-file start times (dataset mode only)
}
```

`fileInfo` is set only for a single-file selection, and dataset mode leaves it unset. It carries the file's `size` and its generated preview key (`previewFile`), when the host listed them, so a viewer can check a size cap before it downloads the file and show the generated preview when it cannot open the file itself (the TIFF/TGA Image Viewer does both). A multi-file selection can span assets. Build each file's URL from its `multiFiles` entry's `assetId` and `databaseId`, and fall back to the top-level pair when the entry carries none.

### File Keys and Viewer Data

In dataset mode each `datasetFiles` entry's `key` is the file's path in its asset with its leading `/`, sent to the bulk download route as given.

`assetKey` and each `multiFileKeys` entry carry the key the host has for the file: the full Amazon S3 key the file list returns (the file manager, the file page) or the file's path in the asset (search results, with its leading `/`; the asset version views). Send it to the API as given, its leading `/` included; never strip or add a prefix to guess another form. The auxiliary preview stream reads the full key and the path in the asset, for assets on a folder and assets created from one object, and decides which file of the asset a path names: a path with a leading `/` is the path in the asset, and a path without one that starts with the asset's location key is the full key.

A viewer that reads data a pipeline wrote for the file, such as the octree of the Point Cloud Potree Viewer pipeline, builds the URL with `auxiliaryPreviewStreamUrl(config.api, databaseId, assetId, fileKey, dataPath)` from `core/viewerData.ts`. It requests `{file key}/preview/{dataPath}` on the auxiliary preview stream, keeps one leading `/` of a path in the asset, and URL-encodes each segment with the slashes kept, so a loader that resolves sibling files relative to `metadata.json` stays in the file's folder:

```typescript
import { auxiliaryPreviewStreamUrl, POTREE_VIEWER_METADATA } from "../../core/viewerData";

const url = auxiliaryPreviewStreamUrl(
    config.api,
    databaseId,
    assetId,
    assetKey,
    POTREE_VIEWER_METADATA
);
```

### Custom Parameters

Viewers can access custom parameters from their configuration:

```typescript
const MyViewer: React.FC<ViewerPluginProps> = ({ customParameters }) => {
    const apiKey = customParameters?.cesiumIonToken;
    const enableXR = customParameters?.enableXR ?? true;
    // Use parameters to configure the viewer
};
```

The TIFF/TGA Image Viewer reads two parameters, set on the `tiff-tga-viewer` entry in `viewerConfig.json`: `maxDecodeBytes` (default 268435456, the largest file it downloads to decode) and `maxDecodePixels` (default 100000000, the most pixels it decodes for one image or TIFF page). Both are checked from the file size or header before any pixel is decoded. They are build-time values in the shipped viewer configuration: there is no deployment configuration key for them, and a fork cannot override a shipped viewer's entry from `customViewerConfig.json` (a repeated `id` is skipped), so changing a cap means editing `viewerConfig.json` in the fork. A missing or invalid value keeps the default.

## DynamicViewer and ViewerErrorBoundary

The `DynamicViewer` component handles the full lifecycle of displaying a viewer:

```typescript
import { DynamicViewer } from "./visualizerPlugin";

<DynamicViewer
    files={files}
    assetId="asset-123"
    databaseId="db-456"
    viewerMode="wide"
    onViewerModeChange={setViewerMode}
/>;
```

`DynamicViewer` automatically:

-   Determines compatible viewers based on file extensions
-   Shows a `ViewerSelector` if multiple viewers are available
-   Loads the selected viewer's component on demand
-   Wraps the viewer in a `ViewerErrorBoundary` for graceful error handling
-   Cleans up resources when switching viewers or unmounting

## Troubleshooting

### Plugin Not Appearing

1. Check that `enabled` is `true` in the viewer's entry: `viewerConfig.json` for a core viewer, `addonViewerConfig.json` for an add-on or licensed viewer (VNTANA, VEERUM)
2. Verify the component path exists in `manifest.ts` (or `addonManifest.ts` for an add-on viewer)
3. Check the browser console for feature restriction messages
4. Confirm required feature flags are enabled in the deployment configuration

### Component Not Found Error

1. Ensure the `componentPath` in `viewerConfig.json` matches a key in `manifest.ts`
2. Verify the component file has a `export default` statement
3. Check for typos in the manifest constants

### Dependency Loading Issues

1. Verify the dependency manager path exists in `DEPENDENCY_MANAGERS` in `manifest.ts`
2. Confirm `dependencyManagerClass` and `dependencyManagerMethod` in the config match the actual export names
3. Check the browser console for import errors

## Next Steps

-   [Frontend Development](frontend.md) -- React component patterns used by viewer plugins
-   [CDK Infrastructure](cdk.md) -- Feature flag configuration for viewer restrictions
-   [Local Development Setup](setup.md) -- Running the dev server with viewer plugins
-   [Extending VAMS in a Fork](customizing-vams.md) -- Registering a fork's viewer in `customViewerConfig.json` and `viewers/custom/` instead of the core files
