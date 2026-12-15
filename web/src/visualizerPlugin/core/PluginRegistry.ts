/*
 * Copyright 2023 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { ViewerPluginConfig, ViewerConfig, ViewerPluginProps } from "./types";
import { CompareContext } from "./compareShape";
import { extensionToken, filenameExtension } from "./extensionMatching";
import {
    admitsCompareSelection,
    admitsVisualizeSelection,
    admitsDatasetSelection,
    availableViewerModes,
    ViewerModeAvailability,
} from "./viewerSelection";
import {
    ALL_DEPENDENCY_MANAGERS,
    ALL_VIEWER_COMPONENTS,
    ALL_VIEWER_CONFIGS,
} from "./viewerSources";
import { appCache } from "../../services/appCache";
import { StylesheetManager } from "./StylesheetManager";
import React from "react";

// Compare classification lives in ./compareShape and the per-viewer admission predicates for both
// selection paths in ./viewerSelection (pure, unit-testable); re-exported here so existing callers
// keep importing them from the registry.
export {
    deriveCompareShape,
    deriveCrossAsset,
    deriveCompareContext,
    admitsCompareShape,
    seedCompareFromSingleFile,
} from "./compareShape";
export type { CompareShape, CompareContext } from "./compareShape";
export {
    admitsCompareSelection,
    admitsVisualizeSelection,
    admitsDatasetSelection,
    datasetRefusalMessage,
    isCompareOnlyViewer,
    hasVisualizeViewer,
    hasCompareViewer,
    availableViewerModes,
    compareContextForSelection,
    LONE_FILE_COMPARE_CONTEXT,
} from "./viewerSelection";
export type { ViewerModeAvailability } from "./viewerSelection";

export interface ViewerPlugin {
    config: ViewerPluginConfig;
    component: React.ComponentType<ViewerPluginProps>;
    dependencyManager?: any;
    isLoaded?: boolean;
}

export interface ViewerPluginMetadata {
    config: ViewerPluginConfig;
    isLoaded: boolean;
}

/** Which surface is asking for viewers. "visualize" is the default single/multi-file render path;
 *  "compare" surfaces only compare-capable viewers. */
export type ViewerMode = "visualize" | "compare" | "dataset";

/** The modes a file selection toggles between (a dataset is opened by its producer, never toggled). */
export type SelectionViewerMode = Exclude<ViewerMode, "dataset">;

export class PluginRegistry {
    private static instance: PluginRegistry;
    private plugins: Map<string, ViewerPlugin> = new Map();
    private pluginMetadata: Map<string, ViewerPluginMetadata> = new Map();
    private config!: ViewerConfig;
    private initialized = false;
    private currentlyLoadedPlugin: string | null = null;

    static getInstance(): PluginRegistry {
        if (!PluginRegistry.instance) {
            PluginRegistry.instance = new PluginRegistry();
        }
        return PluginRegistry.instance;
    }

    // Lazy-loaded viewer component modules (Vite creates chunks for each at build time)
    private static viewerModules = import.meta.glob<{
        default: React.ComponentType<ViewerPluginProps>;
    }>("../viewers/**/*Component.tsx");

    // Lazy-loaded dependency manager modules
    private static depModules = import.meta.glob<any>("../viewers/**/dependencies.ts");

    // Dynamic component loader using manifest constants
    private async loadViewerComponent(
        componentPath: string
    ): Promise<React.ComponentType<ViewerPluginProps>> {
        const relativePath = ALL_VIEWER_COMPONENTS[componentPath];

        if (!relativePath) {
            throw new Error(
                `Component path not found in manifest: ${componentPath}. Please add it to VIEWER_COMPONENTS in manifest.ts`
            );
        }

        // Find the matching glob entry — glob keys are relative paths like "../viewers/XPlugin/XComponent.tsx"
        const globKey = `../viewers/${relativePath}.tsx`;
        const loader = PluginRegistry.viewerModules[globKey];

        if (!loader) {
            // Fallback: try without extension or with different patterns
            const matchingKey = Object.keys(PluginRegistry.viewerModules).find((key) =>
                key.includes(relativePath)
            );
            if (matchingKey) {
                const module = await PluginRegistry.viewerModules[matchingKey]();
                return module.default;
            }
            throw new Error(
                `Viewer module not found for: ${relativePath}. Available: ${Object.keys(
                    PluginRegistry.viewerModules
                ).join(", ")}`
            );
        }

        const module = await loader();
        return module.default;
    }

    // Dynamic dependency manager loader using manifest constants
    private async loadDependencyManager(dependencyPath: string): Promise<any> {
        const relativePath = ALL_DEPENDENCY_MANAGERS[dependencyPath];

        if (!relativePath) {
            console.warn(
                `Dependency manager not found in manifest: ${dependencyPath}. Add it to DEPENDENCY_MANAGERS in manifest.ts if needed.`
            );
            return null;
        }

        // Find the matching glob entry
        const globKey = `../viewers/${relativePath}.ts`;
        const loader = PluginRegistry.depModules[globKey];

        if (!loader) {
            const matchingKey = Object.keys(PluginRegistry.depModules).find((key) =>
                key.includes(relativePath)
            );
            if (matchingKey) {
                return await PluginRegistry.depModules[matchingKey]();
            }
            console.warn(`Dependency module not found for: ${relativePath}`);
            return null;
        }

        return await loader();
    }

    async initialize(): Promise<void> {
        if (this.initialized) return;

        try {
            // Load configuration: core, add-on and custom viewers (./viewerSources)
            this.config = { viewers: ALL_VIEWER_CONFIGS };

            // Register plugin metadata only (no component loading)
            for (const viewerConfig of this.config.viewers) {
                await this.registerPluginMetadata(viewerConfig);
            }

            this.initialized = true;
            console.log(
                `PluginRegistry initialized with ${this.pluginMetadata.size} plugin metadata entries`
            );
        } catch (error) {
            console.error("Failed to initialize PluginRegistry:", error);
            throw error;
        }
    }

    // Check if plugin's feature requirements are met
    private checkFeatureRestrictions(config: ViewerPluginConfig): boolean {
        // If no feature restrictions are defined, plugin is always available
        if (!config.featuresEnabledRestriction || config.featuresEnabledRestriction.length === 0) {
            return true;
        }

        try {
            // Get the current configuration from cache (same pattern as ViewAsset.tsx)
            const appConfig = appCache.getItem("config");

            if (!appConfig || !appConfig.featuresEnabled) {
                console.warn(
                    `Plugin ${config.id} requires features but no featuresEnabled config found`
                );
                return false;
            }

            // Check if ALL required features are enabled
            const allFeaturesEnabled = config.featuresEnabledRestriction.every((requiredFeature) =>
                appConfig.featuresEnabled.includes(requiredFeature)
            );

            if (!allFeaturesEnabled) {
                const missingFeatures = config.featuresEnabledRestriction.filter(
                    (feature) => !appConfig.featuresEnabled.includes(feature)
                );
                console.log(
                    `Plugin ${config.id} (${
                        config.name
                    }) excluded due to missing features: ${missingFeatures.join(", ")}`
                );
            }

            return allFeaturesEnabled;
        } catch (error) {
            // Console logging only: a % specifier in the interpolated value can at most garble this
            // one log line; nothing is executed, stored or returned from it.
            // nosemgrep: javascript.lang.security.audit.unsafe-formatstring.unsafe-formatstring
            console.error(`Error checking feature restrictions for plugin ${config.id}:`, error);
            return false;
        }
    }

    async registerPluginMetadata(config: ViewerPluginConfig): Promise<void> {
        try {
            // Check if viewer is explicitly disabled
            if (config.enabled === false) {
                console.log(`Skipping disabled plugin: ${config.name} (${config.id})`);
                return;
            }

            // Check feature restrictions before registering metadata
            if (!this.checkFeatureRestrictions(config)) {
                console.log(
                    `Skipping plugin ${config.id} (${config.name}) due to unmet feature requirements`
                );
                return;
            }

            // Create metadata object (no component loading)
            const metadata: ViewerPluginMetadata = {
                config,
                isLoaded: false,
            };

            this.pluginMetadata.set(config.id, metadata);
            console.log(`Registered plugin metadata: ${config.name} (${config.id})`);
        } catch (error) {
            // Console logging only: a % specifier in the interpolated value can at most garble this
            // one log line; nothing is executed, stored or returned from it.
            // nosemgrep: javascript.lang.security.audit.unsafe-formatstring.unsafe-formatstring
            console.error(`Failed to register plugin metadata ${config.id}:`, error);
            // Don't throw here - continue with other plugins
        }
    }

    async loadPlugin(pluginId: string): Promise<ViewerPlugin> {
        // Check if already loaded
        const existingPlugin = this.plugins.get(pluginId);
        if (existingPlugin && existingPlugin.isLoaded) {
            return existingPlugin;
        }

        // Get metadata
        const metadata = this.pluginMetadata.get(pluginId);
        if (!metadata) {
            throw new Error(`Plugin metadata not found: ${pluginId}`);
        }

        const config = metadata.config;

        try {
            console.log(`Loading plugin component: ${config.name} (${pluginId})`);

            // Load component
            const Component = await this.loadViewerComponent(config.componentPath);
            if (!Component) {
                throw new Error(
                    `Component at ${config.componentPath} does not have a default export`
                );
            }

            // Load dependency manager if specified
            let dependencyManager = null;
            if (config.dependencyManager) {
                console.log(`Loading dependency manager: ${config.dependencyManager}`);
                try {
                    dependencyManager = await this.loadDependencyManager(config.dependencyManager);
                } catch (error) {
                    // Console logging only: a % specifier in the interpolated value can at most
                    // garble this one log line; nothing is executed, stored or returned from it.
                    // nosemgrep: javascript.lang.security.audit.unsafe-formatstring.unsafe-formatstring
                    console.warn(`Failed to load dependency manager for ${config.id}:`, error);
                }
            }

            // Create plugin object
            const plugin: ViewerPlugin = {
                config,
                component: Component,
                dependencyManager,
                isLoaded: true,
            };

            this.plugins.set(pluginId, plugin);
            metadata.isLoaded = true;

            console.log(`Successfully loaded plugin: ${config.name} (${pluginId})`);
            return plugin;
        } catch (error) {
            // Console logging only: a % specifier in the interpolated value can at most garble this
            // one log line; nothing is executed, stored or returned from it.
            // nosemgrep: javascript.lang.security.audit.unsafe-formatstring.unsafe-formatstring
            console.error(`Failed to load plugin ${pluginId}:`, error);
            throw error;
        }
    }

    async unloadPlugin(pluginId: string): Promise<void> {
        const plugin = this.plugins.get(pluginId);
        if (!plugin || !plugin.isLoaded) {
            return; // Already unloaded or never loaded
        }

        try {
            console.log(`Unloading plugin: ${plugin.config.name} (${pluginId})`);

            // Clean up dependencies
            if (plugin.dependencyManager) {
                if (plugin.config.dependencyManagerClass && plugin.config.dependencyCleanupMethod) {
                    const depClass = plugin.dependencyManager[plugin.config.dependencyManagerClass];
                    if (depClass && depClass[plugin.config.dependencyCleanupMethod]) {
                        await depClass[plugin.config.dependencyCleanupMethod]();
                    }
                } else if (plugin.dependencyManager.cleanup) {
                    await plugin.dependencyManager.cleanup();
                }
            }

            // Remove plugin stylesheets
            StylesheetManager.removePluginStylesheets(pluginId);

            // Remove from loaded plugins but keep metadata
            this.plugins.delete(pluginId);
            const metadata = this.pluginMetadata.get(pluginId);
            if (metadata) {
                metadata.isLoaded = false;
            }

            console.log(`Successfully unloaded plugin: ${pluginId}`);
        } catch (error) {
            // Console logging only: a % specifier in the interpolated value can at most garble this
            // one log line; nothing is executed, stored or returned from it.
            // nosemgrep: javascript.lang.security.audit.unsafe-formatstring.unsafe-formatstring
            console.error(`Error unloading plugin ${pluginId}:`, error);
            throw error;
        }
    }

    getCompatibleViewers(
        fileExtensions: string[],
        isMultiFile: boolean,
        isPreview = false,
        mode: ViewerMode = "visualize",
        compareContext?: CompareContext,
        datasetFileCount?: number
    ): ViewerPluginMetadata[] {
        if (!this.initialized) {
            console.warn("PluginRegistry not initialized. Call initialize() first.");
            return [];
        }

        // For preview mode, ONLY return the preview viewer metadata
        if (isPreview) {
            return Array.from(this.pluginMetadata.values())
                .filter((metadata) => metadata.config.isPreviewViewer)
                .sort((a, b) => a.config.priority - b.config.priority);
        }

        // Compare mode: surface only viewers that opt in via compareMode.enabled and admit the
        // current selection (file count window + same-key-versions vs distinct-keys gating). The
        // visualize path below is untouched.
        if (mode === "compare") {
            return Array.from(this.pluginMetadata.values())
                .filter((metadata) => {
                    if (metadata.config.isPreviewViewer) {
                        return false;
                    }
                    return admitsCompareSelection(metadata.config, fileExtensions, compareContext);
                })
                .sort((a, b) => a.config.priority - b.config.priority);
        }

        // Dataset mode: surface only viewers that opt in via datasetMode.enabled and admit the
        // file count and types.
        if (mode === "dataset") {
            return Array.from(this.pluginMetadata.values())
                .filter(
                    (metadata) =>
                        !metadata.config.isPreviewViewer &&
                        admitsDatasetSelection(
                            metadata.config,
                            fileExtensions,
                            datasetFileCount ?? 0
                        )
                )
                .sort((a, b) => a.config.priority - b.config.priority);
        }

        // For non-preview mode, return all compatible viewer metadata EXCEPT preview viewers and
        // compare-only viewers (see admitsVisualizeSelection).
        return Array.from(this.pluginMetadata.values())
            .filter((metadata) => {
                // Skip preview viewer for non-preview files
                if (metadata.config.isPreviewViewer) {
                    return false;
                }

                return admitsVisualizeSelection(metadata.config, fileExtensions, isMultiFile);
            })
            .sort((a, b) => a.config.priority - b.config.priority);
    }

    getViewer(id: string): ViewerPlugin | undefined {
        return this.plugins.get(id);
    }

    /**
     * Which of the two host surfaces can open a selection, over the REGISTERED (enabled, feature-
     * gated) viewers. This is what a Visualize/Compare toggle and the "View/Compare Selected"
     * actions consult; it never offers a mode for which `getCompatibleViewers` would return nothing.
     * A lone file is judged for compare as two versions of itself (see `availableViewerModes`), so
     * a single text file offers both modes and the host seeds the pair.
     * Reports both modes unavailable until `initialize()` has run.
     */
    getAvailableModes(
        fileExtensions: string[],
        isMultiFile: boolean,
        compareContext?: CompareContext
    ): ViewerModeAvailability {
        if (!this.initialized) {
            return { visualize: false, compare: false };
        }
        const configs = Array.from(this.pluginMetadata.values()).map((m) => m.config);
        return availableViewerModes(configs, fileExtensions, isMultiFile, compareContext);
    }

    getViewerMetadata(id: string): ViewerPluginMetadata | undefined {
        return this.pluginMetadata.get(id);
    }

    isPluginLoaded(id: string): boolean {
        const plugin = this.plugins.get(id);
        return plugin ? plugin.isLoaded === true : false;
    }

    // Get viewers by category (metadata only)
    getViewersByCategory(category: string): ViewerPluginMetadata[] {
        return Array.from(this.pluginMetadata.values()).filter(
            (metadata) => metadata.config.category === category
        );
    }

    // Get all available categories
    getCategories(): string[] {
        const categories = new Set<string>();
        this.pluginMetadata.forEach((metadata) => categories.add(metadata.config.category));
        return Array.from(categories);
    }

    // Get all registered plugin metadata
    getAllPluginMetadata(): ViewerPluginMetadata[] {
        return Array.from(this.pluginMetadata.values());
    }

    // Get all loaded plugins
    getAllLoadedPlugins(): ViewerPlugin[] {
        return Array.from(this.plugins.values()).filter((plugin) => plugin.isLoaded);
    }

    // Check if registry is initialized
    isInitialized(): boolean {
        return this.initialized;
    }

    // Load dependencies for a plugin using configuration
    async loadPluginDependencies(pluginId: string): Promise<void> {
        const plugin = this.plugins.get(pluginId);
        if (!plugin) {
            throw new Error(`Plugin ${pluginId} not found or not loaded`);
        }

        // If plugin has a dependency manager, use it generically
        if (
            plugin.dependencyManager &&
            plugin.config.dependencyManagerClass &&
            plugin.config.dependencyManagerMethod
        ) {
            const depClass = plugin.dependencyManager[plugin.config.dependencyManagerClass];
            if (depClass && depClass[plugin.config.dependencyManagerMethod]) {
                await depClass[plugin.config.dependencyManagerMethod]();
            }
        } else if (plugin.dependencyManager && plugin.dependencyManager.loadDependencies) {
            // Fallback for generic loadDependencies method
            await plugin.dependencyManager.loadDependencies();
        }

        console.log(`Dependencies loaded for plugin: ${pluginId}`);
    }

    // Switch to a different plugin (unload current, load new)
    async switchToPlugin(newPluginId: string): Promise<ViewerPlugin> {
        // Unload current plugin if different
        if (this.currentlyLoadedPlugin && this.currentlyLoadedPlugin !== newPluginId) {
            await this.unloadPlugin(this.currentlyLoadedPlugin);
        }

        // Load new plugin
        const plugin = await this.loadPlugin(newPluginId);
        this.currentlyLoadedPlugin = newPluginId;

        return plugin;
    }

    // Get currently loaded plugin ID
    getCurrentlyLoadedPlugin(): string | null {
        return this.currentlyLoadedPlugin;
    }

    // Cleanup all plugins using configuration
    cleanup(): void {
        const loadedPlugins = Array.from(this.plugins.values());
        loadedPlugins.forEach((plugin) => {
            try {
                if (plugin.isLoaded) {
                    // Use synchronous cleanup for immediate cleanup
                    this.unloadPluginSync(plugin.config.id);
                }
            } catch (error) {
                // Console logging only: a % specifier in the interpolated value can at most garble
                // this one log line; nothing is executed, stored or returned from it.
                // nosemgrep: javascript.lang.security.audit.unsafe-formatstring.unsafe-formatstring
                console.error(`Error cleaning up plugin ${plugin.config.id}:`, error);
            }
        });

        // Clean up all stylesheets
        StylesheetManager.cleanup();

        // Reset state
        this.currentlyLoadedPlugin = null;
        console.log("PluginRegistry: Complete cleanup performed");
    }

    // Synchronous version of unloadPlugin for cleanup scenarios
    private unloadPluginSync(pluginId: string): void {
        const plugin = this.plugins.get(pluginId);
        if (!plugin || !plugin.isLoaded) {
            return; // Already unloaded or never loaded
        }

        try {
            console.log(`Unloading plugin (sync): ${plugin.config.name} (${pluginId})`);

            // Clean up dependencies synchronously
            if (plugin.dependencyManager) {
                if (plugin.config.dependencyManagerClass && plugin.config.dependencyCleanupMethod) {
                    const depClass = plugin.dependencyManager[plugin.config.dependencyManagerClass];
                    if (depClass && depClass[plugin.config.dependencyCleanupMethod]) {
                        depClass[plugin.config.dependencyCleanupMethod]();
                    }
                } else if (plugin.dependencyManager.cleanup) {
                    plugin.dependencyManager.cleanup();
                }
            }

            // Remove plugin stylesheets
            StylesheetManager.removePluginStylesheets(pluginId);

            // Remove from loaded plugins but keep metadata
            this.plugins.delete(pluginId);
            const metadata = this.pluginMetadata.get(pluginId);
            if (metadata) {
                metadata.isLoaded = false;
            }

            console.log(`Successfully unloaded plugin (sync): ${pluginId}`);
        } catch (error) {
            // Console logging only: a % specifier in the interpolated value can at most garble this
            // one log line; nothing is executed, stored or returned from it.
            // nosemgrep: javascript.lang.security.audit.unsafe-formatstring.unsafe-formatstring
            console.error(`Error unloading plugin ${pluginId}:`, error);
        }
    }
}

/**
 * Lowercase extension of a filename, or "" when it has none. Leading dots do not start an extension
 * (`.gitignore` has none, `.eslintrc.json` has `.json`) and a trailing dot leaves none: the shared
 * rule in `filenameExtension`.
 */
export function getFileExtension(filename: string): string {
    return filenameExtension(filename).toLowerCase();
}

/**
 * The unique matching tokens of a selection: each file's lowercase extension, or `NO_EXTENSION` for
 * a file that has none, so a viewer that lists that token (the text viewers) can match an
 * extensionless file. Directories are skipped.
 */
export function getFileExtensions(
    files: Array<{ filename: string; isDirectory: boolean }>
): string[] {
    if (files.length === 0) return [];

    const extensions = new Set<string>();
    files
        .filter((f) => !f.isDirectory)
        .forEach((file) => {
            const matchToken = extensionToken(file.filename);
            if (matchToken) {
                extensions.add(matchToken);
            }
        });

    return Array.from(extensions);
}
