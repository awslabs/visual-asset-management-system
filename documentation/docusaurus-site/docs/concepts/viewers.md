# File Viewers

VAMS includes a plugin-based viewer system that enables browser-based visualization of 3D models, point clouds, media files, documents, and data -- without requiring desktop software or specialized licenses. This page is the single source of truth for all built-in viewers and their supported file extensions.

VAMS ships **29 built-in viewer plugins** across five categories: 14 in 3D, 5 in Media, 4 in Document, 5 in Data and the Preview viewer. Sixteen are available in every deployment. The remaining thirteen are conditional:

-   **Two licensed viewers** — VNTANA and VEERUM, both [add-ons](../developer/addons-overview.md) — ship disabled and require both a vendor license and enabling them in the viewer configuration.
-   **Five viewers require `app.webUi.allowUnsafeEvalFeatures`** — Needle USD, the SuperSplat Editor, ThatOpen IFC BIM, the Robotics Data Viewer and the Online 3D Viewer for Rhinoceros 3D (`.3dm`). Their loaders use `eval`, so VAMS does not offer them at all when a deployment has not enabled that setting.
-   **Two add-on viewers** appear only when their add-on is enabled, and one of them also requires `app.webUi.allowUnsafeEvalFeatures`; [Add-on viewers](#add-on-viewers) names them.
-   **The GeoTIFF Map Viewer** appears only when the deployment enables location services (`LOCATIONSERVICES`).
-   **Three viewers** (the Time-Series Chart Viewer says above its chart that it reads the file itself, without the Data Catalog or a date filter) — the Parquet Table Viewer, the Time-Series Chart Viewer and the Image Set Viewer — appear only when the Asset Data Catalog add-on is enabled.

The [master viewer table](#master-viewer-table) lists all 29; any other page quoting a viewer count is checked against this one. The count is the number of entries in `viewerConfig.json` (22) and `addonViewerConfig.json` (7); the Online 3D Viewer appears twice, once for the formats that need no `eval` and once for `.3dm`.

## Viewer categories

Viewers are organized into five categories based on the type of content they render.

### 3D

Interactive 3D model, point cloud, CAD, BIM, USD, and Gaussian splat viewing. The viewers cover a wide range of spatial data formats, from mesh files (glTF, OBJ, FBX) to point clouds (E57, LAS) to Building Information Models (IFC) to Universal Scene Description (USD). Some 3D viewers support multi-file mode, allowing multiple files to be loaded into a single scene.

### Media

Image, video, and audio playback. The Image Viewer shows each image fitted to the viewer panel. The Video Player and Audio Player provide standard browser-native playback controls.

The TIFF/TGA Image Viewer opens `.tga`, `.tif` and `.tiff` files, which browsers cannot draw, by decoding them in the page; a multi-page TIFF has a page picker, and 16-bit, floating-point and CMYK data are converted for display. A TIFF's orientation tag is applied. The image is decoded in a background worker so the page stays responsive: that needs module worker support (Chrome 80, Edge 80, Firefox 114, Safari 15 or later). In an older browser, or when the worker script cannot be loaded, the viewer decodes on the page instead, which works the same but can pause the page while a large image decodes. A file above 256 MiB or 100 megapixels, one that is truncated, or one the decoder cannot read (BigTIFF, TIFF stored in separate colour planes) shows its generated preview with a notice when media previews are enabled, and a message otherwise; when the preview exists but could not be loaded, the message says why. A 100-megapixel image needs several hundred megabytes of browser memory to decode; if the browser runs out, the viewer shows the same notice.

![The TIFF/TGA Image Viewer showing a 3307 x 2480 TIFF scan](/img/tiff_tga_viewer_20261116_v2.7.png)

### Document

Rendering of PDF, HTML, and text-based files. The Text Viewer provides syntax highlighting for over 20 programming and configuration file types, and also opens files that have no extension, such as `README`, `LICENSE`, `Makefile` or `.gitignore`. The Text Viewer and Text Diff Viewer also open `.mdl` (NVIDIA Material Definition Language) files as text.

Before it shows a file, the Text Viewer reads the first 8 KiB and checks that it is text. When the file contains binary data, such as an image saved without an extension or a renamed archive, the viewer shows a **Binary file** notice instead of the content and does not download the rest of the file; download the file to open it in an application that supports its format. The Text Diff Viewer shows the same notice on the binary side of a comparison while the other side still renders. Text in UTF-8 (with or without a byte-order mark) and in UTF-16 with a byte-order mark is displayed. UTF-32, and UTF-16 without a byte-order mark, are not supported and show a notice that names the encoding. A text file larger than 20 MB is not downloaded or displayed: the Text Viewer shows a **File too large to display** notice, and the Text Diff Viewer shows **File too large** on that side; download the file to open it in a text editor. Above 1 MB the Text Viewer shows the text without syntax highlighting or line numbers, so a large log stays responsive. When the file's download link has expired or the file is no longer there, the viewer asks you to open the file again to refresh the link.

### Data

Tabular display of columnar data formats (CSV and FCS files), georeferenced rasters on the map (GeoTIFF Map Viewer), and playback of robotics logs (MCAP, ROS 1 and ROS 2 bags, PX4 ULog) in the Robotics Data Viewer. With the Asset Data Catalog add-on enabled, the Parquet Table Viewer opens `.parquet` files and the Time-Series Chart Viewer charts `.parquet` and `.csv` files. Other tabular formats, including R serialization (`.rds`), have no dedicated viewer; when such a file has a preview image, the file page's **Preview** option shows it in the Preview Viewer.

### Preview

Displays a file's preview image when you choose the **Preview** option on the file page, which offers that option only for a file that has a preview image. The Preview Viewer matches all file extensions as a wildcard (priority 10) but is used only for that option and is never listed among a file's viewers, so the file view of a file with no dedicated viewer reports that no compatible viewers were found.

---

## Master viewer table

This table is the definitive reference for all built-in viewer plugins. The [SYSTEM GenAI metadata pipeline](../pipelines/system-genai-metadata.md) does not take its input from this table: it analyzes every uploaded file, with dedicated extraction for the file types it recognizes and a generic probe that records at least the stored attributes of any other file.

| Viewer Name                            | Category | Supported Extensions                                                                                                                                                                                         | Priority | Multi-File | Notes                                                                                                                                                                                                                                                                                                                                                                                             |
| -------------------------------------- | -------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ | -------- | ---------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| **Three.js Viewer**                    | 3D       | `.gltf`, `.glb`, `.obj`, `.fbx`, `.stl`, `.ply`, `.dae`, `.3ds`, `.3mf`, `.usd`, `.usda`, `.usdc`, `.usdz`, `.stp`, `.step`, `.iges`, `.igs`, `.brep`                                                        | 1        | No         | Primary mesh, USD and CAD viewer. Scene graph, material editing, transform controls. Loads the files a model references from the same asset (see [Referenced files](#referenced-files-in-the-threejs-viewer)), but renders one selected file at a time. USD needs no `ALLOWUNSAFEEVAL`. CAD formats (`.stp`, `.step`, `.iges`, `.igs`, `.brep`) require WASM and `ALLOWUNSAFEEVAL`.               |
| **Potree Viewer**                      | 3D       | `.e57`, `.las`, `.laz`, `.ply`                                                                                                                                                                               | 1        | No         | Octree-based point cloud streaming. Requires the Potree preprocessing pipeline. Shows latest version only.                                                                                                                                                                                                                                                                                        |
| **Gaussian Splat Viewer (BabylonJS)**  | 3D       | `.ply`, `.spz`, `.splat`, `.sog`                                                                                                                                                                             | 1        | No         | Gaussian splat visualization with WebXR support. Opens SPZ versions 2 and 3 and bundled `.sog`. An SPZ version 4 file shows a message instead; where `ALLOWUNSAFEEVAL` is enabled, the message points to the SuperSplat Editor.                                                                                                                                                                   |
| **Needle USD Viewer (Experimental)**   | 3D       | `.usd`, `.usda`, `.usdc`, `.usdz`                                                                                                                                                                            | 1        | No         | Universal Scene Description via WebAssembly. Requires `ALLOWUNSAFEEVAL`. Experimental -- may not display all USD files correctly or load all dependencies.                                                                                                                                                                                                                                        |
| **ThatOpen IFC BIM Viewer**            | 3D       | `.ifc`, `.ifczip`                                                                                                                                                                                            | 1        | No         | Industry Foundation Classes (BIM) via the open-source That Open Engine (web-ifc, WebAssembly). Spatial model tree, element properties, hide/isolate, section planes, and measurements. Uses the multithreaded WASM build when cross-origin isolation is available and falls back to single-thread otherwise. Requires `ALLOWUNSAFEEVAL`.                                                          |
| **SuperSplat Editor (PlayCanvas)**     | 3D       | `.ksplat`, `.lcc`, `.ply`, `.sog`, `.splat`, `.spz`                                                                                                                                                          | 1        | No         | Full PlayCanvas SuperSplat Gaussian-splat **editor** UI embedded via iframe (scene panel, transform/selection tools, camera animation, export menus). Default viewer for splat formats. Sole viewer for `.lcc` (XGRIDS multi-LOD). Requires `ALLOWUNSAFEEVAL` and a WebGPU-capable browser. Editing/export is local-only (not saved back to VAMS). Use bundled `.sog` rather than unbundled SOGS. |
| **Online 3D Viewer**                   | 3D       | `.amf`, `.bim`, `.off`, `.wrl`                                                                                                                                                                               | 2        | Yes        | AMF, BIM, OFF, and VRML formats.                                                                                                                                                                                                                                                                                                                                                                  |
| **Online 3D Viewer (Rhinoceros 3D)**   | 3D       | `.3dm`                                                                                                                                                                                                       | 2        | Yes        | Rhinoceros 3D models through the same Online3DViewer bundle. Requires `ALLOWUNSAFEEVAL`: the rhino3dm library it loads for `.3dm` compiles with `eval`.                                                                                                                                                                                                                                           |
| **Cesium 3D Tileset Viewer**           | 3D       | `.json`                                                                                                                                                                                                      | 2        | No         | 3D Tileset viewing with geospatial capabilities via the CesiumJS engine (`@cesium/engine`) with VAMS custom scene controls.                                                                                                                                                                                                                                                                       |
| **Gaussian Splat Viewer (PlayCanvas)** | 3D       | `.ply`, `.sog`                                                                                                                                                                                               | 5        | No         | Gaussian splat visualization with orbit camera and auto-focus.                                                                                                                                                                                                                                                                                                                                    |
| **VNTANA 3D Viewer**                   | 3D       | `.glb`                                                                                                                                                                                                       | 2        | No         | Licensed viewer for high-quality GLB rendering. See [Licensed viewers](#licensed-viewers).                                                                                                                                                                                                                                                                                                        |
| **VEERUM 3D Viewer**                   | 3D       | `.e57`, `.las`, `.laz`, `.ply`, `.json`                                                                                                                                                                      | 2        | Yes        | Licensed viewer for point clouds and 3D tilesets. Requires Potree pipeline. Shows latest version only. See [Licensed viewers](#licensed-viewers).                                                                                                                                                                                                                                                 |
| **Physna Viewer**                      | 3D       | `.3ds`, `.asm`, `.catpart`, `.catproduct`, `.glb`, `.iam`, `.iges`, `.igs`, `.ipt`, `.jt`, `.obj`, `.par`, `.prt`, `.sldasm`, `.sldprt`, `.stl`, `.step`, `.stp`, `.x_b`, `.x_t`                             | 5        | No         | Embeds the Physna-hosted 3D/CAD viewer through a VAMS authorization proxy. Requires the Physna Sync add-on. See [Add-on viewers](#add-on-viewers).                                                                                                                                                                                                                                                |
| **Miris Spatial Streaming**            | 3D       | `.usd`, `.usda`, `.usdc`, `.usdz`                                                                                                                                                                            | 0        | No         | Streams the Miris asset recorded in the USD file's metadata. Opens automatically for USD files. See [Add-on viewers](#add-on-viewers).                                                                                                                                                                                                                                                            |
| **Image Viewer**                       | Media    | `.png`, `.jpg`, `.jpeg`, `.svg`, `.gif`, `.webp`, `.bmp`                                                                                                                                                     | 1        | No         | Image fitted to the viewer panel. Loads on first use, like every viewer.                                                                                                                                                                                                                                                                                                                          |
| **Image Set Viewer**                   | Media    | `.png`, `.jpg`, `.jpeg`, `.svg`, `.gif`, `.webp`, `.bmp`                                                                                                                                                     | 2        | Yes        | Shows several images together in a grid that loads each image when it scrolls into view, with a full-size lightbox. Can also open up to 1,500 images as one dataset. Requires the Asset Data Catalog add-on.                                                                                                                                                                                      |
| **TIFF/TGA Image Viewer**              | Media    | `.tga`, `.tif`, `.tiff`                                                                                                                                                                                      | 1        | No         | Decodes in the browser with pure-JavaScript libraries; multi-page TIFF page picker; falls back to the generated preview above the size or pixel cap.                                                                                                                                                                                                                                              |
| **Video Player**                       | Media    | `.mp4`, `.webm`, `.mov`, `.mkv`, `.m4v`                                                                                                                                                                      | 1        | No         | Standard browser-native playback controls. Can also open up to 1,500 video files as one dataset, one playing at a time with previous and next.                                                                                                                                                                                                                                                    |
| **Audio Player**                       | Media    | `.mp3`, `.wav`, `.ogg`, `.aac`, `.flac`, `.m4a`                                                                                                                                                              | 1        | No         | Standard browser-native playback controls.                                                                                                                                                                                                                                                                                                                                                        |
| **PDF Viewer**                         | Document | `.pdf`                                                                                                                                                                                                       | 1        | No         | Navigation, zoom, and page management controls.                                                                                                                                                                                                                                                                                                                                                   |
| **HTML Viewer**                        | Document | `.html`                                                                                                                                                                                                      | 1        | No         | Renders HTML presentations and documents.                                                                                                                                                                                                                                                                                                                                                         |
| **Text Viewer**                        | Document | `.txt`, `.json`, `.xml`, `.html`, `.htm`, `.yaml`, `.yml`, `.toml`, `.ini`, `.ipynb`, `.inf`, `.cfg`, `.md`, `.sh`, `.csv`, `.py`, `.log`, `.js`, `.ts`, `.sql`, `.ps1`, `.mdl`, and files with no extension | 1        | No         | Syntax highlighting for 20+ text file types. Shows a notice instead of binary content.                                                                                                                                                                                                                                                                                                            |
| **Text Diff Viewer**                   | Document | `.txt`, `.json`, `.xml`, `.html`, `.htm`, `.yaml`, `.yml`, `.toml`, `.ini`, `.ipynb`, `.inf`, `.cfg`, `.md`, `.sh`, `.csv`, `.py`, `.log`, `.js`, `.ts`, `.sql`, `.ps1`, `.mdl`, and files with no extension | 1        | No         | Compare-only: compares two text files, or two versions of one file, side by side or inline, including files from different assets. Offered only in compare mode, never in the visualize viewer list.                                                                                                                                                                                              |
| **Columnar Data Viewer**               | Data     | `.fcs`, `.csv`                                                                                                                                                                                               | 2        | No         | Tabular data display with column headers.                                                                                                                                                                                                                                                                                                                                                         |
| **GeoTIFF Map Viewer**                 | Data     | `.tif`, `.tiff`                                                                                                                                                                                              | 2        | Yes        | Shows georeferenced rasters on the Location Service map. Requires the `LOCATIONSERVICES` feature. See [GeoTIFF map viewer](#geotiff-map-viewer).                                                                                                                                                                                                                                                  |
| **Parquet Table Viewer**               | Data     | `.parquet`                                                                                                                                                                                                   | 1        | No         | Reads a Parquet file in byte ranges and shows its rows in a grid, a window at a time, with a column picker. Can also open up to 1,500 files as one dataset. Requires the Asset Data Catalog add-on.                                                                                                                                                                                               |
| **Time-Series Chart Viewer**           | Data     | `.parquet`, `.csv`                                                                                                                                                                                           | 3        | No         | Draws one numeric column against a time column, with at most 10,000 points per series. The Columnar Data Viewer stays first for `.csv`. Can also open up to 1,500 files as one dataset. Requires the Asset Data Catalog add-on.                                                                                                                                                                   |
| **Robotics Data Viewer (Lichtblick)**  | Data     | `.mcap`, `.bag`, `.db3`, `.ulg`, `.ulog`                                                                                                                                                                     | 1        | Yes        | Lichtblick web app embedded via iframe: plots, 3D scene, images and raw messages on one shared timeline. Several `.mcap` files open on one timeline, and the files of a ROS 2 split bag open together. Requires `ALLOWUNSAFEEVAL`. See [Robotics data viewer](#robotics-data-viewer).                                                                                                             |
| **Preview Viewer**                     | Preview  | `*` (all extensions)                                                                                                                                                                                         | 10       | No         | Displays a file's preview image when you choose the file page's **Preview** option, which appears only for a file that has one. Not offered in the **File** view.                                                                                                                                                                                                                                 |

Some viewers also open several files as one dataset (dataset mode). The viewer receives the whole ordered set, and VAMS requests the download links for the set in bulk and renews them before they expire. If a link is refused, the viewer shows that file as unavailable with the reason the service gave, and the other files stay usable. The Video Player, the Robotics Data Viewer, the Parquet Table Viewer, the Time-Series Chart Viewer and the Image Set Viewer support dataset mode.

---

## File extension to viewer mapping

This table provides a quick lookup from file extension to the viewer(s) that handle it. When more than one viewer is available for an extension, VAMS does not open the file automatically: the viewer dropdown lists the viewers with the lowest priority number first, and the file opens once you choose one. You can switch to any other listed viewer from the same dropdown. The exception is a viewer that sets `autoSelect`: as the only match at the lowest priority, it opens the file outside compare mode and the other matches stay in the dropdown. Of the shipped viewers, only an [add-on viewer](#add-on-viewers) sets it.

### 3D model extensions

| Extension        | Default Viewer                   | Other Available Viewers |
| ---------------- | -------------------------------- | ----------------------- |
| `.3dm`           | Online 3D Viewer (Rhinoceros 3D) | --                      |
| `.3ds`           | Three.js Viewer                  | --                      |
| `.3mf`           | Three.js Viewer                  | --                      |
| `.amf`           | Online 3D Viewer                 | --                      |
| `.bim`           | Online 3D Viewer                 | --                      |
| `.brep`          | Three.js Viewer                  | --                      |
| `.dae`           | Three.js Viewer                  | --                      |
| `.fbx`           | Three.js Viewer                  | --                      |
| `.glb`           | Three.js Viewer                  | VNTANA 3D Viewer        |
| `.gltf`          | Three.js Viewer                  | --                      |
| `.ifc`           | ThatOpen IFC BIM Viewer          | --                      |
| `.ifczip`        | ThatOpen IFC BIM Viewer          | --                      |
| `.iges`          | Three.js Viewer                  | --                      |
| `.igs`           | Three.js Viewer                  | --                      |
| `.obj`           | Three.js Viewer                  | --                      |
| `.off`           | Online 3D Viewer                 | --                      |
| `.step` / `.stp` | Three.js Viewer                  | --                      |
| `.stl`           | Three.js Viewer                  | --                      |
| `.wrl`           | Online 3D Viewer                 | --                      |

The tables in this section list every built-in viewer, not only those available in every deployment: the licensed VNTANA and VEERUM viewers ship disabled, the Needle USD, SuperSplat, ThatOpen IFC, Rhinoceros 3D and Robotics Data viewers need `ALLOWUNSAFEEVAL`, the GeoTIFF Map Viewer needs location services (`LOCATIONSERVICES`), and each add-on viewer needs its add-on. The Physna Viewer adds a further set of proprietary CAD formats -- `.asm`, `.catpart`, `.catproduct`, `.iam`, `.ipt`, `.jt`, `.par`, `.prt`, `.sldasm`, `.sldprt`, `.x_b`, `.x_t` -- and becomes an additional choice for several of the formats above, but only on a deployment with the Physna Sync add-on enabled. See [Add-on viewers](#add-on-viewers).

### Point cloud and Gaussian splat extensions

| Extension | Default Viewer                                                                                    | Other Available Viewers                              |
| --------- | ------------------------------------------------------------------------------------------------- | ---------------------------------------------------- |
| `.e57`    | Potree Viewer                                                                                     | VEERUM 3D Viewer                                     |
| `.las`    | Potree Viewer                                                                                     | VEERUM 3D Viewer                                     |
| `.laz`    | Potree Viewer                                                                                     | VEERUM 3D Viewer                                     |
| `.ksplat` | SuperSplat Editor (PlayCanvas)                                                                    | --                                                   |
| `.lcc`    | SuperSplat Editor (PlayCanvas)                                                                    | --                                                   |
| `.ply`    | Potree Viewer, Gaussian Splat Viewer (BabylonJS), Three.js Viewer, SuperSplat Editor (PlayCanvas) | Gaussian Splat Viewer (PlayCanvas), VEERUM 3D Viewer |
| `.sog`    | Gaussian Splat Viewer (BabylonJS), SuperSplat Editor (PlayCanvas)                                 | Gaussian Splat Viewer (PlayCanvas)                   |
| `.splat`  | Gaussian Splat Viewer (BabylonJS), SuperSplat Editor (PlayCanvas)                                 | --                                                   |
| `.spz`    | Gaussian Splat Viewer (BabylonJS) (SPZ v2, v3), SuperSplat Editor (PlayCanvas) (SPZ v2-v4)        | --                                                   |

:::info[PLY files and multiple viewers]
The `.ply` extension is used for both point cloud data and Gaussian splat data. Three viewers match at priority 1 (Potree Viewer, Gaussian Splat Viewer (BabylonJS), Three.js Viewer), and the SuperSplat Editor is a fourth when `ALLOWUNSAFEEVAL` is enabled. `.spz` likewise matches the Gaussian Splat Viewer (BabylonJS), which opens SPZ versions 2 and 3, and, when `ALLOWUNSAFEEVAL` is enabled, the SuperSplat Editor, which also opens SPZ version 4. VAMS presents all compatible viewers and you can select the appropriate one for your data type. The Three.js Viewer draws a `.ply` file with no faces as a point cloud, and uses the file's per-vertex colours for points and meshes when it has them; a `.ply` without colours is drawn in grey. A point cloud selected in its scene graph or 3D view is drawn in the highlight green, and the Controls tab's Wireframe Mode applies to meshes only.
:::

### Gaussian splat orientation

The PlayCanvas Gaussian Splat Viewer opens `.ply` and `.sog` files, which store their gaussians in PLY space, where +Y points down. It displays that space rotated 180 degrees about the Z axis, the same rotation the SuperSplat Editor applies, so the scene appears upright, and Reset Splat Transform returns a splat to that rotation. A splat whose data is already +Y up opens upside down in this viewer; Flip X with Flip Y shows it upright.

### USD extensions

| Extension | Default Viewer  | Other Available Viewers                                                                                       |
| --------- | --------------- | ------------------------------------------------------------------------------------------------------------- |
| `.usd`    | Three.js Viewer | Needle USD Viewer (Experimental), with `ALLOWUNSAFEEVAL`; the Miris Spatial Streaming viewer, with its add-on |
| `.usda`   | Three.js Viewer | Needle USD Viewer (Experimental), with `ALLOWUNSAFEEVAL`; the Miris Spatial Streaming viewer, with its add-on |
| `.usdc`   | Three.js Viewer | Needle USD Viewer (Experimental), with `ALLOWUNSAFEEVAL`; the Miris Spatial Streaming viewer, with its add-on |
| `.usdz`   | Three.js Viewer | Needle USD Viewer (Experimental), with `ALLOWUNSAFEEVAL`; the Miris Spatial Streaming viewer, with its add-on |

:::info[USD files and several viewers]
Without `ALLOWUNSAFEEVAL`, the Three.js Viewer is the only USD viewer and opens USD files directly. With `ALLOWUNSAFEEVAL` enabled, the Needle USD Viewer and the Three.js Viewer both match at priority 1, so VAMS lists both and you choose one. An operator who wants only Needle for USD removes the four USD extensions from the `threejs-viewer` entry in `viewerConfig.json`. An add-on viewer can match USD files ahead of these and open them automatically, with the other USD viewers still in the viewer selector; see [Add-on viewers](#add-on-viewers).
:::

:::warning[Needle USD Viewer -- Experimental]
The Needle USD Viewer is experimental. It may not display all USD files correctly or load all file dependencies, particularly with compressed USDC files or complex scene hierarchies with external references. The Three.js Viewer opens the same formats without `ALLOWUNSAFEEVAL`. For production workflows requiring full USD composition, consider using a desktop USD viewer such as NVIDIA Omniverse or Pixar's usdview.
:::

### Referenced files in the Three.js Viewer

Many 3D formats name other files. The Three.js Viewer downloads those files from the same asset, through the same authenticated route as the model, before it renders:

| Format             | Referenced files the viewer loads                                                                 |
| ------------------ | ------------------------------------------------------------------------------------------------- |
| glTF (`.gltf`)     | Buffers (`.bin`) and images                                                                       |
| OBJ                | `mtllib` material libraries (`.mtl`) and the textures they name (`map_*`, `bump`, `disp`, `norm`) |
| COLLADA (`.dae`)   | Images named in `<library_images>`                                                                |
| 3DS, FBX           | Textures the model requests (FBX textures embedded in the file need no download)                  |
| USD (all four)     | References, payloads and asset-valued attributes such as texture files, layer by layer            |
| GLB, STL, PLY, 3MF | None: these files are self-contained                                                              |

A name resolves relative to the folder of the file that names it, and the file must exist under exactly that key (keys are case-sensitive). A glTF file writes its names as percent-encoded URIs, so `my%20texture.png` there names the file `my texture.png`; the other formats name their files literally. The viewer does not download a name that points above the asset's top folder, an absolute path, or a URL with a scheme (`http:`, `https:`, `file:`, `omniverse:`, `//host`); those, and files that are not in the asset, render without their content, and a notice on the viewer lists them with the reason: not found in the asset, download refused (your role may not download it, or the file is blocked), or could not be downloaded (the service, the network or the storage refused or failed the read; reopen the file to try again). Limits for one model: 256 referenced files, 512 MiB in total, 256 MiB for one file, and 8 levels of references. A `.usdz` or `.3mf` package is checked before it is opened: it may hold at most 10,000 entries and expand to at most four times its size plus 64 MiB.

For USD, the viewer packages the root layer and every file it loaded into an in-memory `.usdz` and composes that. UDIM texture sets (`<UDIM>`), a `.usdz` referenced from another layer, and references written in a binary (`.usdc`) layer are not composed; a binary layer's textures are. three.js does not compose sublayers (`subLayers`), so the viewer does not download them and lists each one in the notice as not shown by this viewer. Scenes that place their geometry in sublayers or behind variant sets or payloads may compose only in part or not at all; when a scene opens but nothing in it can be drawn, the viewer says so instead of showing an empty view. Flattening such a scene into one layer (for example with `usdcat --flatten`) usually lets it display. Packaging a scene as one `.usdz` keeps every file it needs together.

A binary `.usdc` file that pulls its geometry in through references (for example an assembly of other files) shows an empty scene in the Three.js Viewer, because three.js does not yet read the references record of the binary format; the browser console logs `Unsupported scalar type 35`. The same scene saved as text (`.usda`) or packaged as `.usdz` composes its references. VAMS cannot change this short of patching three.js, and revisits it when three.js adds support.

### Media extensions

| Extension        | Default Viewer        | Other Available Viewers                     |
| ---------------- | --------------------- | ------------------------------------------- |
| `.aac`           | Audio Player          | --                                          |
| `.bmp`           | Image Viewer          | Image Set Viewer                            |
| `.flac`          | Audio Player          | --                                          |
| `.gif`           | Image Viewer          | Image Set Viewer                            |
| `.jpg` / `.jpeg` | Image Viewer          | Image Set Viewer                            |
| `.m4a`           | Audio Player          | --                                          |
| `.m4v`           | Video Player          | --                                          |
| `.mkv`           | Video Player          | --                                          |
| `.mov`           | Video Player          | --                                          |
| `.mp3`           | Audio Player          | --                                          |
| `.mp4`           | Video Player          | --                                          |
| `.ogg`           | Audio Player          | --                                          |
| `.png`           | Image Viewer          | Image Set Viewer                            |
| `.svg`           | Image Viewer          | Image Set Viewer                            |
| `.tga`           | TIFF/TGA Image Viewer | --                                          |
| `.tif` / `.tiff` | TIFF/TGA Image Viewer | GeoTIFF Map Viewer (with location services) |
| `.wav`           | Audio Player          | --                                          |
| `.webp`          | Image Viewer          | Image Set Viewer                            |
| `.webm`          | Video Player          | --                                          |

With the Asset Data Catalog add-on enabled, a selection of several images in the file manager is offered **View Asset Files**, because the Image Set Viewer opens them together.

:::info[Video formats and browser support]
The Video Player plays a file through the browser's built-in `<video>` element, so a file plays only when the browser can open its container and decode its codecs. `.mp4`, `.m4v`, and `.webm` are broadly supported. `.mov` and `.mkv` play in some browsers and not in others. When the browser cannot open a file, the player shows `Error: Failed to load video file`; a file whose video codec the browser cannot decode may play only its audio track. Chrome, Edge, Firefox, and Safari cannot open AVI (`.avi`), Flash Video (`.flv`), or Windows Media Video (`.wmv`) files, so VAMS offers no viewer for them. Download these files to play them in a desktop media player.
:::

### Document and data extensions

| Extension        | Default Viewer       | Other Available Viewers                        |
| ---------------- | -------------------- | ---------------------------------------------- |
| `.cfg`           | Text Viewer          | --                                             |
| `.csv`           | Text Viewer          | Columnar Data Viewer, Time-Series Chart Viewer |
| `.fcs`           | Columnar Data Viewer | --                                             |
| `.htm`           | Text Viewer          | --                                             |
| `.html`          | HTML Viewer          | Text Viewer                                    |
| `.inf`           | Text Viewer          | --                                             |
| `.ini`           | Text Viewer          | --                                             |
| `.ipynb`         | Text Viewer          | --                                             |
| `.js`            | Text Viewer          | --                                             |
| `.json`          | Text Viewer          | Cesium 3D Tileset Viewer, VEERUM 3D Viewer     |
| `.log`           | Text Viewer          | --                                             |
| `.md`            | Text Viewer          | --                                             |
| `.mdl`           | Text Viewer          | --                                             |
| `.parquet`       | Parquet Table Viewer | Time-Series Chart Viewer                       |
| `.pdf`           | PDF Viewer           | --                                             |
| `.ps1`           | Text Viewer          | --                                             |
| `.py`            | Text Viewer          | --                                             |
| `.sh`            | Text Viewer          | --                                             |
| `.sql`           | Text Viewer          | --                                             |
| `.toml`          | Text Viewer          | --                                             |
| `.ts`            | Text Viewer          | --                                             |
| `.txt`           | Text Viewer          | --                                             |
| `.xml`           | Text Viewer          | --                                             |
| `.yaml` / `.yml` | Text Viewer          | --                                             |
| (no extension)   | Text Viewer          | --                                             |

The Text Diff Viewer compares files of every extension in this table that the Text Viewer opens; it is offered only to compare, not in the Visualize picker. A file with no extension opens in the Text Viewer, and two versions of it, or the file and a text file such as `LICENSE` and `LICENSE.txt`, can be compared in the Text Diff Viewer. A selection that mixes a file with no extension and a file no text viewer reads, such as `README` and `model.glb`, has no viewer.

### Robotics log extensions

| Extension | Default Viewer                    | Other Available Viewers |
| --------- | --------------------------------- | ----------------------- |
| `.bag`    | Robotics Data Viewer (Lichtblick) | --                      |
| `.db3`    | Robotics Data Viewer (Lichtblick) | --                      |
| `.mcap`   | Robotics Data Viewer (Lichtblick) | --                      |
| `.ulg`    | Robotics Data Viewer (Lichtblick) | --                      |
| `.ulog`   | Robotics Data Viewer (Lichtblick) | --                      |

These extensions have a viewer only when `ALLOWUNSAFEEVAL` is enabled.

---

## Viewer screenshots

### USD file in the Three.js Viewer

![VAMS file viewer page displaying a USDZ 3D model rendered by the Three.js Viewer](/img/view_file_page_usdz_20261109_v2.7.png)

### VEERUM point cloud viewer

![VEERUM 3D Viewer rendering a point cloud dataset with multi-file support](/img/veerum_viewer_20260323_v2.5.png)

### VNTANA 3D viewer

![VNTANA 3D Viewer displaying a high-quality GLB model](/img/vntana_viewer__20260323_v2.5.png)

### Three.js 3D model viewer

![Three.js Viewer rendering a 3D model with scene controls](/img/model_view.png)

---

## WebAssembly requirements

Several viewers depend on WebAssembly (WASM) modules for rendering. WASM-based viewers require a Cross-Origin Isolation (COI) service worker to enable `SharedArrayBuffer` support in the browser. VAMS includes this service worker automatically in production deployments.

The following viewers use WASM:

| Viewer                             | WASM Library                                              | Required Feature Flag |
| ---------------------------------- | --------------------------------------------------------- | --------------------- |
| Needle USD Viewer (Experimental)   | `usd-wasm`                                                | `ALLOWUNSAFEEVAL`     |
| Cesium 3D Tileset Viewer           | `@cesium/engine` (draco/KTX2 decoding)                    | None                  |
| SuperSplat Editor (PlayCanvas)     | PlayCanvas engine (WebGL shader compilation)              | `ALLOWUNSAFEEVAL`     |
| Three.js Viewer (CAD formats only) | OpenCascade (`opencascade.js`)                            | `ALLOWUNSAFEEVAL`     |
| Three.js Viewer (Draco glTF)       | Draco decoder (`draco_decoder.wasm`)                      | None                  |
| ThatOpen IFC BIM Viewer            | `web-ifc` (That Open Engine)                              | `ALLOWUNSAFEEVAL`     |
| Robotics Data Viewer (Lichtblick)  | Lichtblick (SQLite for `.db3`, decompression for `.mcap`) | `ALLOWUNSAFEEVAL`     |
| Miris Spatial Streaming            | Miris web SDK                                             | `ALLOWUNSAFEEVAL`     |

:::warning[Content Security Policy]
Enabling `ALLOWUNSAFEEVAL` adds `unsafe-eval` to the Content Security Policy `script-src` directive. This is required by the SuperSplat Editor, by the Robotics Data Viewer, by add-on viewers that need it (see [Add-on viewers](#add-on-viewers)), and by WASM loaders for OpenCascade, Needle USD, web-ifc (the ThatOpen IFC BIM viewer), and rhino3dm (the Online 3D Viewer's `.3dm` support). Review this setting with your organization's security team before enabling. Set `app.webUi.allowUnsafeEvalFeatures` to `true` in the CDK `config.json` to enable.
:::

The Three.js Viewer works without `ALLOWUNSAFEEVAL` for standard mesh formats (`.gltf`, `.glb`, `.obj`, `.fbx`, `.stl`, `.ply`, `.dae`, `.3ds`, `.3mf`) and for USD (`.usd`, `.usda`, `.usdc`, `.usdz`), which it parses in JavaScript. The WASM requirement applies only to CAD formats (`.stp`, `.step`, `.iges`, `.igs`, `.brep`) which use the OpenCascade library. A `.gltf` or `.glb` file whose meshes use Draco compression is decoded with the Draco WebAssembly decoder, which the deployment serves from its own web origin (never a CDN); it needs neither `ALLOWUNSAFEEVAL` nor `SharedArrayBuffer`.

The ThatOpen IFC BIM Viewer uses the multithreaded `web-ifc-mt.wasm` build when cross-origin isolation is available (provided by the COI service worker) and transparently falls back to the single-threaded `web-ifc.wasm` otherwise. Both builds require `ALLOWUNSAFEEVAL`: the flag gates whether the viewer registers at all, so the thread mode does not affect it.

---

## Licensed viewers

Two viewer plugins are integrations with commercial products and require separate licenses to use.

| Viewer               | Vendor                            | Formats                                 | License Required |
| -------------------- | --------------------------------- | --------------------------------------- | ---------------- |
| **VNTANA 3D Viewer** | [VNTANA](https://www.vntana.com/) | `.glb`                                  | Yes              |
| **VEERUM 3D Viewer** | [Veerum](https://veerum.com/)     | `.e57`, `.las`, `.laz`, `.ply`, `.json` | Yes              |

Both licensed viewers ship disabled in the add-on viewer configuration (`web/src/visualizerPlugin/config/addonViewerConfig.json`), so neither appears in the viewer selector until its entry is set to `"enabled": true`. Enabling one also requires a valid license from the respective vendor: without a license the viewer will not render content. Contact the vendor directly for licensing details.

For more information on partner integrations, see [Partner Integrations](../additional/partner-integrations.md).

---

## Add-on viewers

Some viewers are provided by optional VAMS add-ons and are gated by a feature flag emitted from the backend. They only appear in the viewer selector when the corresponding add-on is enabled in the deployment configuration.

| Viewer                       | Vendor                            | Formats                                                                                                                                                                          | Feature flag               | Add-on                                             |
| ---------------------------- | --------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | -------------------------- | -------------------------------------------------- |
| **Physna Viewer**            | [Physna](https://www.physna.com/) | `.3ds`, `.asm`, `.catpart`, `.catproduct`, `.glb`, `.iam`, `.iges`, `.igs`, `.ipt`, `.jt`, `.obj`, `.par`, `.prt`, `.sldasm`, `.sldprt`, `.stl`, `.step`, `.stp`, `.x_b`, `.x_t` | `PHYSNA_ADDON`             | `app.addons.usePhysnaSync.enabled` is `true`       |
| **Parquet Table Viewer**     | VAMS                              | `.parquet`                                                                                                                                                                       | `ASSET_DATA_CATALOG_ADDON` | `app.addons.useAssetDataCatalog.enabled` is `true` |
| **Time-Series Chart Viewer** | VAMS                              | `.parquet`, `.csv`                                                                                                                                                               | `ASSET_DATA_CATALOG_ADDON` | `app.addons.useAssetDataCatalog.enabled` is `true` |
| **Image Set Viewer**         | VAMS                              | `.png`, `.jpg`, `.jpeg`, `.svg`, `.gif`, `.webp`, `.bmp`                                                                                                                         | `ASSET_DATA_CATALOG_ADDON` | `app.addons.useAssetDataCatalog.enabled` is `true` |
| **Miris Spatial Streaming**  | [Miris](https://miris.com/)       | `.usd`, `.usda`, `.usdc`, `.usdz`                                                                                                                                                | `MIRIS_ADDON`              | `app.addons.useMirisStreaming.enabled` is `true`   |

The Physna Viewer renders the Physna-hosted 3D/CAD viewer inside VAMS. A VAMS-authorized endpoint applies both authorization tiers and returns a Physna viewer token to the browser, which then loads the viewer directly from Physna; the Physna client credentials stay in AWS Secrets Manager and never reach the browser. That token carries no asset scope, so Physna-hosted viewer access is flat across every synced database. See the [Physna Integration](../developer/addon/physna-integration.md#physna-viewer) developer guide for architecture, configuration, and the side effects of that limitation.

The Miris Spatial Streaming viewer streams USD files from Miris instead of downloading them. It needs `ALLOWUNSAFEEVAL` as well, matches USD files at priority 0 and opens them automatically, with the other USD viewers still in the viewer selector. See the [Miris Spatial Streaming add-on](../developer/addon/miris-spatial-streaming/overview.md).

---

## SuperSplat editor

The SuperSplat Editor is VAMS's first iframe-embedded viewer. It hosts the complete PlayCanvas SuperSplat Gaussian-splat editor UI (https://github.com/playcanvas/supersplat, MIT license) as a self-hosted static build served from `/viewers/supersplat/`. The editor provides a full-featured interface with scene panel, transform and selection tools, camera animation controls, and render/export menus.

SuperSplat is the default viewer for all Gaussian splat formats it supports and the sole viewer for `.ksplat` files and `.lcc` files (XGRIDS proprietary multi-LOD Gaussian-splat format). When loading `.lcc` files, SuperSplat automatically selects the highest level-of-detail under 20 million Gaussians.

The viewer requires the `ALLOWUNSAFEEVAL` feature flag to be enabled in the deployment configuration. Without this flag, the SuperSplat Editor will not register in the viewer system. The editor renders through WebGPU and has no WebGL fallback: it runs in current Chrome and Edge, Safari 26 or later, and Firefox where WebGPU is enabled, and in any other browser it shows a startup message instead of the editor. Supported import formats are `.ksplat`, `.lcc`, `.ply` (including `.compressed.ply`), `.sog`, `.splat`, and `.spz`.

:::warning[Editing is not saved back to VAMS]
The SuperSplat editor's tools and export/download features operate in the browser. Edited or exported splats download to your local machine; VAMS does not currently persist edits back to the asset. Use a bundled single-file `.sog` for best results — unbundled SOGS (a `meta.json` with sibling `.webp` files) is not supported in the embedded editor.
:::

Files are delivered to the SuperSplat editor via presigned Amazon S3 URLs passed through a `?load=` query parameter. The presigned URLs enable direct range-request access to Amazon S3, supporting future streaming capabilities for large splat datasets.

:::note[The file URL is recorded in web logs]
Each SuperSplat view records its working presigned URL in the web access logs and, when `app.useWaf` is `true`, in the AWS WAF log group. See [SuperSplat Editor File URLs in Web Logs](../troubleshooting/known-limitations.md#supersplat-editor-file-urls-in-web-logs) for the log locations, how long they keep the URL, and the settings that limit it.
:::

---

## GeoTIFF map viewer

The GeoTIFF Map Viewer shows `.tif` and `.tiff` rasters on the Location Service basemap. It is offered only when the deployment enables location services (the `LOCATIONSERVICES` feature). Select several rasters to show them together. Each one gets a row in the **Raster layers** list, with an opacity slider, controls to move it up or down, **Zoom to layer** and a **Visible** switch, on while the raster is shown. Turning it off takes the raster off the map (and stops reading it) while its row stays in the list, greyed, with its opacity and place; turning it on puts the raster back. **Zoom to layer** is off for a hidden raster. A raster leaves the list when its file is deselected. Up to 8 rasters can be listed at once, hidden ones included.

A single `.tif` or `.tiff` file also has the **TIFF/TGA Image Viewer**, which is listed first and opens by default. The two viewers are separate entries in the viewer picker. Choose **GeoTIFF Map Viewer** to see the file on the map. The TIFF/TGA Image Viewer's size limit (100 megapixels) does not apply to the map viewer, so a large georeferenced tile that the image viewer refuses can still be opened on the map. When you select several TIFF files, only the GeoTIFF Map Viewer is offered, because the image viewer opens one file at a time.

How a file is drawn depends on its coordinate system and layout:

| File                                                                                             | How it is shown                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                            |
| ------------------------------------------------------------------------------------------------ | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Cloud Optimized GeoTIFF (COG) in Web Mercator (EPSG:3857)                                        | Streamed as map tiles: only the parts the map needs are read, so a file of any size works. The overlay is exact.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                           |
| Other georeferenced TIFF in a supported coordinate system, up to 128 MiB and about 100 km across | Read at up to 2048 pixels and placed on the map by its four corners. It is labelled **approximate placement (not reprojected)**, because the image is not reprojected and can be slightly off for a large or rotated extent. A Web Mercator file that is not a COG is placed exactly. The viewer reads the smallest overview of at least 2048 pixels; a file whose smallest usable image is over 100 megapixels (or would take over 256 MiB to decode) is not drawn, even when the file itself is small.                                                                                                                                                                                                                                                                                                                                                                                                                                                   |
| A file too large to place, with the reason named                                                 | Not drawn. The message says what the file is and why: **a COG or TIFF in another projection** ("This COG is in EPSG:32610 (UTM zone 10N). The map viewer draws EPSG:3857 COGs exactly and places only small files in another projection as an approximate image; this one is too large for that."), **a Web Mercator TIFF that is not cloud-optimized** (not tiled, or without the overviews a large file needs) and too large to place as one image, **a COG in a Web Mercator code the tile reader does not accept** (EPSG:900913, 3785 or 102100: re-save it with the EPSG:3857 code, since the COG Conversion pipeline leaves a COG already in Web Mercator unchanged; a 102100 COG can also be converted), **a Web Mercator TIFF whose layout could not be determined**, or **an image with too many pixels** to draw in the browser. Each says to convert it with the COG Conversion pipeline, which writes `<file>.cog.tif` beside it in EPSG:3857. |
| A file whose size cannot be confirmed                                                            | Not drawn: the viewer never reads a file in full to find out. A tiled or striped file whose header gives its byte counts is confirmed from those.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                          |
| No georeferencing, or a coordinate system the viewer does not support                            | Not drawn. A file with no georeferencing in its header is told so (nothing to convert); a file in an EPSG coordinate system the viewer does not bundle is named by that code and offered the COG Conversion pipeline; a file whose coordinate system has no EPSG code is told the viewer does not recognise it.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                            |

Only Web Mercator COGs take the tile path. The tile reader does not reproject, so convert other rasters to a Web Mercator COG to get an exact, streamed overlay. The viewer reads each file's header before it draws it, so a file whose attributes name a different coordinate system or layout is drawn as its header says. A raster that crosses longitude 180 (the antimeridian) is not drawn and cannot be converted either; the message asks you to split it at longitude 180 and upload each part. On a phone or tablet the layer list sits under the map and the map takes the full width. A streamed raster whose tiles cannot be read or decoded is marked in the layer list with the reason instead of being left blank. The viewer retries once on its own, and the row has a Retry button that asks for a fresh download link. When the API refuses the file (no permission, quarantined, archived, missing), the row shows the API's own reason and no Retry button. Two different versions of one file are listed as separate layers, the older one with its version in the name (a file opened through an asset version is named with that asset version); a file picked at its latest version and the same file picked without a version (for example a source and its converted COG selected together) are one layer.

The supported coordinate systems are built into the viewer, and nothing is looked up on the internet. They are WGS 84 (EPSG:4326), Web Mercator (EPSG:3857), NAD83 (EPSG:4269), ETRS89 (EPSG:4258), the UTM zones on WGS 84 (EPSG:32601-32660, 32701-32760), NAD83 (EPSG:26901-26923) and ETRS89 (EPSG:25828-25837), ETRS89 / LAEA Europe (EPSG:3035), NAD83 / Conus Albers (EPSG:5070), RGF93 / Lambert-93 (EPSG:2154), British National Grid (EPSG:27700), and the NSIDC north and Antarctic polar stereographic grids (EPSG:3413, 3031).

-   **Converted COGs.** When the file's attributes name a converted COG beside it (`cog_link_cogFile`, written by the COG Conversion pipeline), the viewer shows that COG instead. If the COG cannot be downloaded, the original file is shown. A COG whose `cog_link_cogOfVersionId` is not the source's latest version is shown with the warning "COG is from an earlier version of the source". When you open an older version of the file, or the file through an asset version, the viewer uses the COG only if it was made from that version. Otherwise it draws that version of the original, names the layer with its version, and shows the warning "COG is from another version of the source; this version is drawn from the source file". A large original that is not a Web Mercator COG may then be refused with the usual message.
-   **Footprints on the Search map.** A georeferenced TIFF's footprint box is its `location` metadata, written by the [SYSTEM GenAI metadata pipeline](../pipelines/system-genai-metadata.md#location) from the TIFF header (`sys_raster`, `sys_geo.footprint`), reprojected to WGS 84, when `EXTRACT_GEO_LOCATION` is on and the file has no `location` yet (a location entered by hand is kept). A file with no georeferencing, a user-defined or unrecognised coordinate system, or an extent that covers a pole gets no box (`sys_raster.footprintNote` says why). **Show raster** does not use that metadata: it draws the raster from the file's own georeferencing tags. The COG Conversion pipeline writes `<file>.cog.tif` beside the source in EPSG:3857; a converted COG whose source sits beside it gets no box of its own.
-   **Raster facts.** The viewer reads the file's `ext_crs`, `ext_is_cog` and `ext_georeferenced` attributes, which the [SYSTEM GenAI metadata pipeline](../pipelines/system-genai-metadata.md) writes, before it opens the file, and refuses a file with no georeference or an unsupported coordinate system without reading it. When an asset version is selected, the attributes recorded with that version are read; the attribute API has no per-file version, so a file opened at an older file version alone is checked with its current attributes and then by its header.
-   **Rendering.** Nodata and alpha are transparent. A single band is drawn in gray, stretched between its 2nd and 98th percentile. 16-bit and floating-point colour bands are stretched the same way. Palette files use their colour map.
-   **Access.** Each file is requested through the download API, which decides access. A refused file shows the API's reason. The presigned URL of a streamed COG is replaced before it expires and after a failed read. If it cannot be renewed after three tries, an increasing interval apart, the layer is marked with a message asking you to open the file again.
-   **Browser resources.** The tile reader decodes in a pool of web workers, one per CPU core, created on the first streamed tile and kept for the rest of the page's life (the library does not offer a way to release them). Its caches are bounded (16 files, 1,024 tiles, one hour). A placed raster's image is released when its layer is removed or the viewer closes.
-   **Search map.** On the search page's map, a TIFF file result with a footprint has a **Show raster** action in its popup. It draws the raster under the result shapes, in the same way and with the same layer list. Once the raster is shown, the button reads **Hide raster** and removes the layer; removing the layer from the list turns it back to **Show raster**. The **Show raster files** switch beside the results title (on by default) hides the TIFF results and any drawn rasters without removing them; turning it on restores them with their opacity and order.

---

## Robotics data viewer

The Robotics Data Viewer opens robotics logs in [Lichtblick](https://github.com/lichtblick-suite/lichtblick) (MPL-2.0), an open-source robotics visualization web app, embedded via iframe. VAMS builds Lichtblick v1.29.1 from source when the web application is installed and serves it from `/viewers/robotics/`. The app shows the recording on one shared timeline with its panels: plots, a 3D scene, images, raw messages, logs and the topic list. Layouts you arrange stay in your browser; VAMS does not store them.

The viewer opens with the **Topics** tab of its left sidebar, which lists each topic in the recording with its message type, rate and message count.

-   **Show a topic.** Drag the topic from the Topics list onto a panel that displays it, such as Raw Messages, Plot or 3D, or choose it in the panel's topic field or in the panel's settings. The gear icon in a panel's toolbar opens its settings in the sidebar's **Panel** tab.
-   **Add a panel.** The **Add panel** button in the app bar adds a panel, such as Plot, to the layout.
-   **ROS 2 bags.** Panels show the messages of a `.db3` recording during playback.

| Format             | Extensions      | How the file is read                                    | Several files at once                  |
| ------------------ | --------------- | ------------------------------------------------------- | -------------------------------------- |
| MCAP               | `.mcap`         | HTTP Range requests against the presigned Amazon S3 URL | Yes, merged on one timeline            |
| ROS 1 bag          | `.bag`          | HTTP Range requests                                     | No                                     |
| ROS 2 bag (SQLite) | `.db3`          | Downloaded whole, then opened in the browser            | Yes, the `.db3` files of one split bag |
| PX4 ULog           | `.ulg`, `.ulog` | Downloaded whole, then opened in the browser            | No                                     |

A selection opens in the viewer when all its files share one format, and its files may come from different assets: each file is authorized on its own asset, and a file you may not read, an archived version or a missing file is listed as that file's state while the other files open. A selection that mixes formats, or that has several `.bag` or `.ulg` files, is refused before any file is requested.

-   **Range-read formats.** An indexed `.mcap` opens after reading its summary at the end of the file, and seeking reads only the blocks the current time needs. The reader keeps up to 500 MiB of each file in memory; a file at or below that size is read in full in the background once it is open. An unindexed `.mcap` larger than 1 GiB cannot be opened (a Lichtblick limit).
-   **Whole-file formats.** `.db3` and `.ulg` files are downloaded in full before they open. The selection may total at most `customParameters.maxWholeFileBytes` (1 GiB by default, set on the `robotics-data-viewer` entry in `viewerConfig.json`); a larger selection is refused with a message naming each file, its size and the limit, before its contents are downloaded. When you select several files together, VAMS knows their sizes and refuses an oversized selection before it requests any download; for a single file, the viewer refuses it from the size Amazon S3 reports. A ROS 2 `.db3` carries no message definitions, so only messages of well-known ROS 2 types are decoded.
-   **Load errors.** An error the viewer meets while opening a file, including that size refusal, appears in the viewer's **Alerts** tab, next to its **Topics** tab.
-   **Presigned URL lifetime.** When you open a single file, the viewer reads it for as long as it is open. Once the presigned URL expires (`app.authProvider.presignedUrlTimeoutSeconds`, 24 hours by default), close and reopen the file. When you open a dataset of several files, the viewer renews the links itself: if the app reports that its links expired, VAMS requests new ones and reloads the viewer, and playback restarts from the beginning. In practice the links stop working when the credentials that signed them expire, about an hour after they were requested, so expect this reload roughly hourly even with the default 24-hour link lifetime.
-   **Dataset mode.** The viewer can open up to 100 files as one dataset, under the same per-format rules and the same total size limit as a selection of files.
-   **Extensions and User Scripts.** Lichtblick extensions are not available in VAMS: the viewer installs and loads none, and its Extensions settings say so. Dropping a `.foxe` extension file onto the viewer installs nothing and shows a message that extensions are not available. User Scripts are available: they are code you write in the viewer's User Scripts panel, and they run in your browser, in a web worker, which cannot read the page's local storage.
-   **Map panel base map.** The Map panel draws GPS fixes (`sensor_msgs/NavSatFix`, `foxglove.LocationFix`) and GeoJSON on a blank background. Its base map is made of tile images from a map server, and the Content Security Policy blocks them, so the browser requests no tile from a third-party server. To show a base map, allow a tile server that your organization operates or licenses: add its origin to `imgSrc` in `infra/config/csp/cspAdditionalConfig.json` (see [Content Security Policy](../deployment/configuration-reference.md#content-security-policy-infraconfigcspcspadditionalconfigjson)) and redeploy. Then, in the Map panel's settings, set **Tile layer** to **Custom** and enter the server's tile URL with the `{z}`, `{x}` and `{y}` placeholders. The panel's built-in **Map** and **Satellite** layers load from `tile.openstreetmap.org` and `server.arcgisonline.com`. The OpenStreetMap tile usage policy requires browser requests to carry a `Referer` header, and the viewer page sends none, so do not allow the OpenStreetMap tile servers; review any provider's terms before allowing its origin.

The viewer requires the `ALLOWUNSAFEEVAL` feature flag; without it, VAMS offers no viewer for these extensions. The build adds no source to the Content Security Policy: Lichtblick reads only from the VAMS web origin and the presigned Amazon S3 URLs, and from a tile server only when an operator allows one. An external asset bucket needs the CORS rule in [External Amazon S3 Setup](../deployment/external-s3-setup.md), which exposes the range headers the viewer reads.

Presigned URLs reach the embedded app only in the URL fragment of the viewer frame, which the browser never sends to a server, so they do not appear in the web access logs. The viewer page sends no `Referer`, and the app shows and stores file names instead of the URLs: in its title bar, in its data source name, and in the browser storage where it remembers recent sources.

---

## Related pages

-   [Viewer Plugin Development](../developer/viewer-plugins.md) -- How to create custom viewer plugins
-   [Web Interface Overview](../user-guide/web-interface.md) -- Using viewers in the web UI
-   [Viewer Plugins Reference](../additional/viewer-plugins.md) -- Detailed configuration field reference
-   [Files and Versions](files-and-versions.md) -- File concepts and operations
