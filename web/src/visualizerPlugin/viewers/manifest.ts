/*
 * Copyright 2023 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

// Viewer manifest - clean constants for webpack static analysis
// This file tells webpack which components to include in the build

// Viewer component paths - add new viewers here
export const VIEWER_COMPONENTS = {
    "./viewers/ImageViewerPlugin/ImageViewerComponent": "ImageViewerPlugin/ImageViewerComponent",
    "./viewers/RasterImageViewerPlugin/RasterImageViewerComponent":
        "RasterImageViewerPlugin/RasterImageViewerComponent",
    "./viewers/Online3dViewerPlugin/Online3dViewerComponent":
        "Online3dViewerPlugin/Online3dViewerComponent",
    "./viewers/VideoViewerPlugin/VideoViewerComponent": "VideoViewerPlugin/VideoViewerComponent",
    "./viewers/AudioViewerPlugin/AudioViewerComponent": "AudioViewerPlugin/AudioViewerComponent",
    "./viewers/HTMLViewerPlugin/HTMLViewerComponent": "HTMLViewerPlugin/HTMLViewerComponent",
    "./viewers/PotreeViewerPlugin/PotreeViewerComponent":
        "PotreeViewerPlugin/PotreeViewerComponent",
    "./viewers/PointCloudLabelsViewerPlugin/PointCloudLabelsViewerComponent":
        "PointCloudLabelsViewerPlugin/PointCloudLabelsViewerComponent",
    "./viewers/ColumnarViewerPlugin/ColumnarViewerComponent":
        "ColumnarViewerPlugin/ColumnarViewerComponent",
    "./viewers/PDFViewerPlugin/PDFViewerComponent": "PDFViewerPlugin/PDFViewerComponent",
    "./viewers/CesiumViewerPlugin/CesiumViewerComponent":
        "CesiumViewerPlugin/CesiumViewerComponent",
    "./viewers/TextViewerPlugin/TextViewerComponent": "TextViewerPlugin/TextViewerComponent",
    "./viewers/TextDiffViewerPlugin/TextDiffViewerComponent":
        "TextDiffViewerPlugin/TextDiffViewerComponent",
    "./viewers/BabylonJSGaussianSplatViewerPlugin/BabylonJSGaussianSplatViewerComponent":
        "BabylonJSGaussianSplatViewerPlugin/BabylonJSGaussianSplatViewerComponent",
    "./viewers/PlayCanvasGaussianSplatViewerPlugin/PlayCanvasGaussianSplatViewerComponent":
        "PlayCanvasGaussianSplatViewerPlugin/PlayCanvasGaussianSplatViewerComponent",
    "./viewers/NeedleUSDViewerPlugin/NeedleUSDViewerComponent":
        "NeedleUSDViewerPlugin/NeedleUSDViewerComponent",
    "./viewers/ThreeJSViewerPlugin/ThreeJSViewerComponent":
        "ThreeJSViewerPlugin/ThreeJSViewerComponent",
    "./viewers/ThatOpenWebIfcViewerPlugin/ThatOpenWebIfcViewerComponent":
        "ThatOpenWebIfcViewerPlugin/ThatOpenWebIfcViewerComponent",
    "./viewers/SuperSplatViewerPlugin/SuperSplatViewerComponent":
        "SuperSplatViewerPlugin/SuperSplatViewerComponent",
    "./viewers/RoboticsDataViewerPlugin/RoboticsDataViewerComponent":
        "RoboticsDataViewerPlugin/RoboticsDataViewerComponent",
    "./viewers/CogMapViewerPlugin/CogMapViewerComponent":
        "CogMapViewerPlugin/CogMapViewerComponent",
} as const;

// Dependency manager paths - add new dependency managers here
export const DEPENDENCY_MANAGERS = {
    "./viewers/RasterImageViewerPlugin/dependencies": "RasterImageViewerPlugin/dependencies",
    "./viewers/PotreeViewerPlugin/dependencies": "PotreeViewerPlugin/dependencies",
    "./viewers/CesiumViewerPlugin/dependencies": "CesiumViewerPlugin/dependencies",
    "./viewers/Online3dViewerPlugin/dependencies": "Online3dViewerPlugin/dependencies",
    "./viewers/BabylonJSGaussianSplatViewerPlugin/dependencies":
        "BabylonJSGaussianSplatViewerPlugin/dependencies",
    "./viewers/PlayCanvasGaussianSplatViewerPlugin/dependencies":
        "PlayCanvasGaussianSplatViewerPlugin/dependencies",
    "./viewers/NeedleUSDViewerPlugin/dependencies": "NeedleUSDViewerPlugin/dependencies",
    "./viewers/ThreeJSViewerPlugin/dependencies": "ThreeJSViewerPlugin/dependencies",
    "./viewers/ThatOpenWebIfcViewerPlugin/dependencies": "ThatOpenWebIfcViewerPlugin/dependencies",
    "./viewers/TextDiffViewerPlugin/dependencies": "TextDiffViewerPlugin/dependencies",
    "./viewers/CogMapViewerPlugin/dependencies": "CogMapViewerPlugin/dependencies",
    // Add new dependency managers here as needed:
    // './viewers/MyViewerPlugin/dependencies': 'MyViewerPlugin/dependencies',
} as const;

// Instructions for adding new viewers:
// 1. Create the component file: MyViewerPlugin/MyViewerComponent.tsx
// 2. Add entry to VIEWER_COMPONENTS above
// 3. Add entry to DEPENDENCY_MANAGERS above (if needed)
// 4. Add configuration to viewerConfig.json
// 5. No changes needed to PluginRegistry.ts!
// An add-on's viewer, or a licensed viewer that ships disabled, is registered in addonManifest.ts and
// config/addonViewerConfig.json instead.
