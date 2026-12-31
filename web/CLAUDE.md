# CLAUDE.md - VAMS Frontend (web/)

This is the frontend-specific Claude Code steering document for the VAMS (Visual Asset Management System) web application. It is auto-loaded when working within the `web/` directory.

---

## 1. Architecture Overview

VAMS frontend is a **React 18.3 + TypeScript ^5.0.0** single-page application built with Vite. All source files in `src/` are `.ts`/`.tsx` (only remaining `.js` files are Jest mocks in `src/__mocks__/`).

**Primary UI library:** AWS Cloudscape Design System (`@cloudscape-design/components ^3.0.196`).

**Package manager:** npm. NEVER use yarn in this project.

**Key design decisions:**

-   NO global state library (no Redux, no Zustand, no MobX)
-   React Context API + useReducer for shared state
-   Custom apiClient (fetch-based) for API calls, AWS Amplify v6 for authentication
-   HashRouter (`#/` URLs) for all routing
-   Plugin-based 3D viewer architecture (see `src/visualizerPlugin/CLAUDE.md`)
-   `lazyWithRetry` (React.lazy plus chunk-download retry) + Suspense for route-level code splitting
-   Every `React.lazy` uses `lazyWithRetry` and an inline error boundary with a retry, so a failed chunk or editor download does not replace the page (#1115)
-   `layout/HashLocationSync.tsx` (inside the `HashRouter`) re-reads the address bar hash after mount, so a route set during start-up renders (#1640)
-   A control gated on the API's route decision names the route it reads (`useAllowedRoutes` + `routeDisabledReason`): file metadata, file version Revert To and Download, each asset version row's Edit, Download, Archive and Unarchive (routes in `components/asset/versions/versionRoutes.ts`), Execute Workflow, workflow edit, asset Edit (PUT on `/database/{databaseId}/assets/{assetId}`, read in `AssetDetailsPane` from the listing scoped to the asset, so a `PUT` granted for one database is reported; a refused save still shows the API's reason in the Edit dialog)

---

## 2. Directory Structure

> **Maintenance note:** Update this tree when adding new components, pages, services, or viewer plugins. See root `CLAUDE.md` Rule 11.

```
web/
  package.json              # npm, React 18, Vite scripts
  customInstalls/           # Per-viewer custom install scripts (one dir per viewer)
  e2e/                      # Playwright specs against a deployed stack — see e2e/CLAUDE.md (11.5)
  src/
    App.tsx                 # Root app shell, HashRouter, TopNavigation (Settings menu, profile menu)
    routes.tsx              # Centralized route table (core + add-on + custom), lazyWithRetry, permission filtering
    config.ts               # Static config (VAMSConfig: APP_TITLE, DEV_API_ENDPOINT)
    synonyms.tsx            # Configurable display names (Asset, Database, Comment)
    index.tsx               # Entry point, createRoot
    setupTests.ts           # Jest setup

    features/buckets/       # Bucket Management (#1735, Tailwind + Radix kit): constants.ts (every value,
                            #   label and text), bucketRegistrations.ts (pure rules), useValidationRun.ts,
                            #   components/ (BucketManagementPage, BucketTable, BucketDialogs,
                            #   RegisterBucketWizard, AccessPolicyPanel, ValidationReport, BucketSettingsFields,
                            #   BucketParts, bucketStyles)
    features/orchestration/ # Pipeline/workflow/execution management (React 18, Tailwind, Radix)
      api/                  # Services + TanStack Query hooks + qk key factory
                            #   pipelines.ts workflows.ts executions.ts assets.ts databases.ts
                            #   client.ts queries.ts triggerCache.ts
      permissions/          # useAllowedRoutes.ts (Tier-1 gating), routeDisabledReason.ts (disabledReason text),
                            #   systemRecordReasons.ts (disabledReason text for system records)
      components/           # Cloudscape-free primitives (DataTable, StatusBadge, ContextMenu,
                            #   Stepper, Breadcrumb, SearchableSelect, ConfigEditor, Dialog (+DialogFooter),
                            #   Callout, VirtualList (fixed-row-height windowed list), ...)
                            #   DisabledReason.tsx — tooltip + button for a disabled control's reason (see 6.4)
                            #   InfoTooltip.tsx — the "(i)" control beside a field or report row: a toggletip
                            #     (Radix Popover, not Tooltip, which closes when an ancestor scrolls): Enter,
                            #     Space, click and tap toggle; Escape, a press or focus elsewhere close; focus
                            #     and hover preview; a live region reads the text; a press toggles no checkbox;
                            #     a text taller than its room is a named region (measured on every resize)
                            #     that the arrow, Page, Home and End keys scroll; an open one takes the side
                            #     a fresh open would on every resize (infoTooltipSide)
                            #   BusyControls.tsx — BusyButton, BusyInput, openWhileBusy: a control whose own
                            #     request is in flight keeps focus (aria-disabled, not disabled); Dialog `busy`
                            #     holds a dialog open while its footer's request runs
                            #   LoadMoreButton.tsx, useFocusHandOff.ts — focus moves on, not to the page body,
                            #     when the answer to a request removes the control that holds it
                            #   useReturnFocus.ts — a dialog returns focus to its opener as it closes (Dialog
                            #     and Drawer call it); rowActionsFor / rowActionsTrigger / controlNamed name
                            #     a row-menu dialog's target (see 6.4)
                            #   RowActionsButton.tsx — three-dot SVG trigger for a row's ContextMenu
                            #   ToastProvider.tsx — notifications for the whole module (see 6.5)
      pipelines/            # PipelinesPage.tsx, PipelineForm.tsx (wizard; execution-type fields
                            #   live under executionConfig.sqs / executionConfig.eventBridge),
                            #   TemplateEditor.tsx TemplateForm.tsx TagSchemaBuilder.tsx
                            #   TemplateOverridesEditor.tsx pipelineValidation.ts
                            #   templateBodyValidation.ts (tag placeholder quoting + the json
                            #   body shape check mirrored from the backend)
      workflows/            # WorkflowsPage.tsx WorkflowBuilder.tsx PipelineOrderList.tsx
                            #   TriggersEditor.tsx (live) TriggerDraftsEditor.tsx (create) over
                            #   TriggerList.tsx TriggerForm.tsx triggerDraft.ts triggerStyles.ts
                            #   (TriggerForm shows a stored default template the pipeline no longer has as a
                            #   'Missing template <id>' option; TriggersEditor toasts the save's `warnings`)
                            #   WorkflowSystemConfigFields.tsx DagPreview.tsx
                            #   WorkflowValidationPanel.tsx workflowValidation.ts
      executions/           # ExecutionsBoard.tsx ExecutionDetailPage.tsx ExecutionLogViewer.tsx
                            #   ExecutionQuickView.tsx ExecutionRowActions.tsx
                            #   ExecuteWorkflowButton.tsx ExecuteWorkflowModal.tsx logSearch.ts
                            #   SubProcessesSection.tsx StageTimeline.tsx (details Sub-processes + stages)
                            #   ExecutionOutputTypeBadges.tsx ExecutionResultSurface.tsx (Result modal)
                            #   ResultText.tsx (result text appended per page in bounded, memoized
                            #   chunks — never one re-rendered string) ResultDownloadButton.tsx
                            #   resourceTypeLabels.ts (sub-process type labels; unknown types render raw,
                            #   with a not-abortable note when abortable === false)
                            #   OutputIngestionProgress.tsx ("Ingesting outputs (n of m)" from the
                            #   details' executionPhase/outputIngestion; IngestedBadge for output
                            #   rows with ingestionStatus SUCCEEDED; display only)
                            #   SkippedLaunchPanel.tsx (details `skip` block of a SKIPPED record; the
                            #   blocking run is linked only when the API returned its id)
                            #   InputFilePath.tsx (an input file's path in its asset: the stored full
                            #   key read against the asset's stored location, useAssetLocationKey +
                            #   src/common/assetPaths storedKeyPathInAsset; never stripped by assetId)
      wizard/               # ExecuteWizard.tsx (ExecuteWizardBody) + WizardRail, RequirementsStrip,
                            #   WorkflowPicker, WizardPipelineStage/WizardInputStage/WizardReviewStage,
                            #   railSteps.ts reviewBlockers.ts InputFileSelector, MetadataSourceSelector,
                            #   SelectedInputFilesList + BulkFilePicker + selectedInputFiles.ts (the
                            #   multi-file selection: windowed list, bulk/paste picker, dedupe, 1000 cap),
                            #   RestrictionSummary, resolveRestrictions.ts (resolveStepConfig /
                            #   resolveCandidateFilters: until a step's template is chosen the file
                            #   filters are the union over every template of the pipeline; fed by
                            #   usePipelineTemplateOverrides in api/queries.ts, which gives null for a list that failed to load
                            #   and nothing for one still loading; WorkflowPicker.selectionErrorsFor, which gates
                            #   Continue for files already selected, uses the same resolver and reads the
                            #   template lists of the offered require-template pipelines and, for a null list, says it could not be read
                            #   and keeps Continue disabled) resolveTemplate.ts
      types.ts reservedTagKeys.ts

    FedAuth/Auth.tsx        # Dual-mode auth orchestrator (Cognito OR External OAuth2)
    FedAuth/oauthSignInState.ts  # External OAuth: opaque state, same-origin return page, one-time values
    FedAuth/allowedApiRoutesCache.ts  # Caches the API allowed-routes listing and tells the navigation
    authenticator/          # Cognito Authenticator UI components (Header, Footer, SignIn*)

    transfers/              # Upload transfer queue (#2930, #1528): framework-free store + engine. TransferPanel.tsx is the Tailwind panel (UI primitives in features/transfers/); sessionApi.ts has no apiClient, it wraps services/UploadSessionService.ts. Constants: common/constants/transfers.ts. The queue is the
                            #   tab's one scheduler for part PUTs, so surfaces hand files over and never PUT parts.
                            #   engine.ts (register, send, retry, pause, resume, finalize, re-select)  store.ts (snapshot
                            #   for useSyncExternalStore)  scheduler.ts (6 streams, AIMD 2-8)  retry.ts (full jitter 1-30 s,
                            #   retried for about 3 minutes per part)  partUpload.ts (XHR PUT, byte progress)  crossTab.ts (Web Lock per item,
                            #   BroadcastChannel stream ceiling)  persistence.ts (IndexedDB `vams-transfers`, per user,
                            #   state transitions only, no URLs or tokens, purged at expiry / user change / sign-out)
                            #   sessionApi.ts (/uploads/sessions calls with apiClient `pauseOnSignIn`)  handover.ts
                            #   (handOverToQueue for surfaces, sourcesForItem for re-select)  handleStore.ts + db.ts (saved file/folder
                            #   handles, Chromium)  copy.ts (state copy)
                            #   TransferPanel.tsx (top-bar Transfers button + overlay panel)  index.ts (singleton, hooks)  downloads.ts + DownloadRow.tsx + singleFileDownload.ts (browser downloads as queue items, #2938)

    services/               # API and data services (may import apiClient — Rule 3 lists the other directories that may)
      APIService.ts         # Main API service (~3,500 lines, 110+ exports)
      AssetUploadService.ts # S3 multipart upload logic
      AssetVersionService.ts  # updateAssetVersion, archiveAssetVersion, unarchiveAssetVersion
      FileOperationsService.ts
      MetadataService.ts
      MetadataSchemaService.ts
      ComplianceService.ts  # Compliance schemas, bindings, evaluations, quarantine, cascades, audit
      apiClient.ts          # Custom fetch-based client, injects auth headers
      networkFailure.ts     # NETWORK_FAILURE_MESSAGE, isNetworkFailure, requestFailureMessage (re-exported by apiClient); WRITE_OUTCOME_UNKNOWN_MESSAGE, writeFailureMessage for a write that got no reply
      appCache.ts           # Replaces Amplify Cache for runtime config
      webRoutesCheck.ts     # Batched + cached web-route (Tier-1) checks for routes.tsx, Navigation, profile menu
      addons/physnaAPIService.ts  # Add-on API calls (Physna viewer metadata)

    addons/                 # Add-on web lane: addonRoutes.tsx, addonNavigation.ts, addonFeatures.ts (add-on feature-switch names)
      edh/                  #   EDH Workstations add-on module (Tailwind + Radix, pages/ route shells) — see addons/edh/CLAUDE.md
    custom/                 # FORK EXTENSION POINT (shipped empty, never edited upstream)
      customRoutes.tsx      #   customRouteTable, appended to routeTable in routes.tsx
      customNavigation.ts   #   customNavSections, appended by layout/navigationRegistry.ts
      customFeatures.ts     #   names of the fork's feature switches
      services/             #   fork API calls (may import apiClient)
      pages/                #   fork pages

    context/                # React Context providers
      AssetContext.ts        # NOTE: typo is intentional, do NOT rename
      AssetDetailContext.ts  # useReducer-based context
      RuntimeConfigContext.ts # Live runtime config from Auth (useFeaturesEnabled); falls back to appCache outside the provider

    components/             # Domain/feature components (organized by domain)
      asset/                  # Asset viewing (ViewAsset.tsx is the main detail page)
        tabs/                 #   FileManager, Versions, AssetLinks, Comments, AssetExecutions,
                              #   Compliance tabs, ZipDownloadsTab ("Processed Download Queue", only with ZIPDOWNLOADS)
        versions/             # Asset version management (list, comparison, edit/archive modals)
      common/ createupdate/
      form/                   # DragDropFileUpload.tsx — the shared upload control (Add files, Add
                                #   folder, drop zone) of Create Asset and Add Files; reports
                                #   onAdd(roots: UploadRoot[]), never asset paths.
                                #   uploadPaths.ts — the ONE upload path rule (planUploadPaths,
                                #   normalizeDestination, root builders); see section 7.8.
                                #   UploadPreview.tsx — final-path preview, single-folder override,
                                #   referencing-format hint.
      compliance/             # ComplianceSchemaEditor.tsx (JSON + visual builder over vams-rules-v1
                              #   rules: "Add rule" for all six types, the pipeline-rule input-file
                              #   selector (mode / globs / explicit paths), the metadata-rule scope
                              #   form (scope select, include/exclude paths, link direction + type),
                              #   typed checks for fileStructure / versionCoverage / assetAttributes)
                              #   + complianceSchemaRules.ts (pure pipelineRef fields/validation,
                              #   rule-draft round-trip, example rule per type, metadata-scope
                              #   switching/validation and check validators carrying the API's messages);
                              #   ReasonModal.tsx (Cloudscape modal collecting a reason: mandatory to
                              #   grant a quarantine exception or release from quarantine, `optional`
                              #   to approve or reject a cascade); complianceStateBadge.tsx
                              #   (shared compliance-state -> StatusIndicator map + Badge color accessor;
                              #   `exception` renders as info/blue; schemaSourceLabel says a binding is
                              #   inherited or set on the asset; EvaluationErrorIndicator flags a
                              #   record whose lastEvaluationStatus is `error`);
                              #   EvaluationHistoryModal.tsx (one asset's paged evaluation history with schema
                              #   version and rule results, opened from the database overview);
                              #   ExecutionFailureReasons.tsx (a failed pipeline rule's execution failure
                              #   reason, under the rule result, the asset tab's state and the quarantine
                              #   reason; the API returns it only to a caller who may read the execution);
                              #   RevokeExceptionModal.tsx (the revoke confirmation shared by the asset tab
                              #   and the database overview); bindingConfirmations.ts (what the
                              #   confirmations of a database binding's Bind, Change and Remove say,
                              #   shared by the database overview and the database editor);
                              #   cascadeNodes.tsx (a cascade's node outcomes:
                              #   cascadeProgress counts only verdict nodes as evaluated and the skipped ones
                              #   by reason, CascadeNodeList / CascadeNodesModal list each node's outcome, the
                              #   nodes the API returns only, paged and sorted in the browser;
                              #   cascadeUnauthorizedNodes reads the API's
                              #   unauthorizedNodes count, shown as "N nodes you cannot access", never named);
                              #   rowActions.ts (ROW_ACTIONS_STICKY_COLUMNS: the
                              #   compliance tables pin their inline-link Actions column last and wrap the rest);
                              #   listingFilters.tsx (URL-backed filters, debounce, DatabaseFilter, and
                              #   useUrlFilters(keys, pageRoute): a page reads and writes only its own
                              #   route's URL, so a hash change to another page is not followed;
                              #   useLatestRequest: every compliance page/dialog load drops a response that
                              #   arrives after a later load began); listingStates.tsx (what an empty
                              #   page of a compliance listing says: nothing recorded, nothing matches the
                              #   filters, the page's rows not the reader's, or the end of the walk; and
                              #   ListingLoadFailed + loadFailureMessage for a load that failed; the
                              #   asset Compliance tab's state section shows loadFailureMessage in an
                              #   inline error with Retry and clears the state read before);
                              #   BreakableIdentifier.tsx (<wbr> at `_` and
                              #   camelCase; `userId` also after `@` and `.`, for the audit Actor column)
      filemanager/            # Asset file manager (Cloudscape)
                                #   EnhancedFileManager.tsx lazy-loads the orchestration execution
                                #   quick view for a file's "View execution" provenance link.
        components/             #   FileDetailsPanel toolbar: Export | Automation | operations.
                                #   AutomationActions.tsx lazy-loads the orchestration execute modal,
                                #   so this Cloudscape tree never bundles that module.
        utils/                  #   automationSelection.ts — maps a selection (whole asset / folder /
                                #   one file / many) to workflow input files
                                #   executionLinks.ts — workflow-execution provenance → execution
                                #   detail route + the Tier-1 route the link is gated on
      list/                   # TableList.tsx (the standard list page: search + refresh left, filters
                              #   right, collection-hooks filtering/sorting/paging); ListToolbar.tsx (that
                              #   toolbar for a page with its own Table, 7.7); tableSorting.ts (column
                              #   comparators byText/byDate/byNumber, useSortedItems for a page the server
                              #   returned, useBrowserPagedItems for a whole list, PAGE_SORTING_NOTE)
      loading/ metadata/ metadataSchema/ metadataV2/ modals/
      search/                 # ModernSearchContainer.tsx - unified keyword / natural-language search
                              #   (the body of the search page's "Search" view; see 8.1)
                              #   SearchLayout/lockedDatabase.ts — trigger text of the Database filter
                              #   a database route locks (names the database, not "All databases")
      searchSmall/ selectors/
      single/                 # Single-entity views (ViewFile, AssetIngestion, Metadata)
      table/
      auditLogs/              # Audit Log Search: filter bar, results table, detail panel, export dialog,
                              # URL state, validation, long-poll loop (see 'Audit Log Search' below)
      zipDownloads/           # Download as Zip (Cloudscape): zipDownloads.ts (types, route templates,
                                #   selection -> request entries, names, polling rule),
                                #   CreateZipDownloadModal.tsx, useZipDownloads.ts (the shared data, poll,
                                #   route decisions and actions), ZipDownloadsTable.tsx (asset tab +
                                #   global page; polls every 5 s only while a job is queued/running,
                                #   the surface is active and the browser tab is visible)

    pages/                  # Thin page wrappers composing components
      AssetDownload.tsx AssetUpload/
      ZipDownloadsPage.tsx    # #/zipdownloads: redirects to #/transfers?view=processed when allowed, else the "Processed Download Queue" page (profile-menu item only with ZIPDOWNLOADS)
      BucketManagement.tsx    # #/buckets "Bucket Management" route shell of features/buckets/ (Admin - Data; read-only without RUNTIMEBUCKETS)
      auth/                   # Constraints, Roles, UserRoles, CognitoUsers, ApiKeys (Create/Update),
                              # AuditLogSearch (audit-log search; components/auditLogs/)
      Databases.tsx LandingPage.tsx ListPage.tsx ListPageNoDatabase.tsx MetadataSchema.tsx
                            #   ListPage.tsx keys its body by the route's databaseId: the routes
                            #   that share one page component keep it mounted (#1228)
      search/                 # SearchPage.tsx — breadcrumbs + searchPlugin's SearchTabsHost (title row, views)
      Subscription/ Tag/

      # Compliance pages — permission-filtered via webRoutes() like every other page (no feature
      # flag); each deploys unconditionally and the nav/routes filter hides them without access.
      # DatabaseCompliance.tsx (`#/databases/<db>/compliance`) reads nothing and shows the no-access
      # panel when the API's route listing (useAllowedRoutes) lacks GET /compliance/state/{databaseId}, so a
      # role with /databases web routes and no compliance API routes opens no refused calls; when the
      # listing itself cannot be fetched the page loads and the API answers each call.
      # A record action on them or on the asset Compliance tab (release, exception grant/revoke,
      # Evaluate, bind/change/remove, cascade approve/reject) re-reads what the page shows after
      # its outcome, success OR refusal (`finishAction`), and keeps the refusal in its own alert
      # (`actionError`), apart from the load error each re-read clears (D162). A database binding
      # change answers 202 and is applied in the background (D161): DatabaseCompliance.tsx shows
      # the binding read's `apply` (short status label + ProgressBar), re-reads the binding with
      # `bindingApplyPollDelay` backoff while it is `applying`, disables Bind/Change/Remove and
      # Evaluate All while it is applying or stalled, and offers Resume (the same request) to a
      # caller with the route for a stalled one; the API decides each request. Its evaluations
      # phase (`evaluationStatus` queueing/stalled) shows its own line and holds no control.
      # Bind, Change and Remove each open a confirmation first (bindingConfirmations.ts). Each
      # page's toolbar is ListToolbar (7.7); every sortable column sorts, the server-paged lists
      # the page shown (useSortedItems), the schemas page its whole list (useBrowserPagedItems).
      ComplianceSchemas.tsx ComplianceQuarantine.tsx ComplianceCascades.tsx
      ComplianceAuditLog.tsx DatabaseCompliance.tsx

      # Orchestration route shells — each reads route params and renders the matching
      # features/orchestration component; keep the page logic in the feature module.
      PipelinesPage2.tsx PipelineBuilderPage.tsx
      TemplateListPage.tsx TemplateBuilderPage.tsx
      WorkflowsPage2.tsx WorkflowBuilderPage.tsx WorkflowTriggersPage.tsx
      ExecutionsPage.tsx ExecutionDetail.tsx

    visualizerPlugin/       # 3D/media viewer plugin system — see CLAUDE.md there
      index.ts README.md
      config/viewerConfig.json  # Plugin configuration (core); addonViewerConfig.json (add-on),
                                #   customViewerConfig.json (fork extension point)
      core/                     # PluginRegistry.ts, viewerSources.ts, StylesheetManager.ts, types.ts
      components/               # Shared viewer UI components
      viewers/                  # Individual viewer plugins + manifest.ts, addonManifest.ts,
                                #   custom/customManifest.ts

    searchPlugin/           # Search page provider host (title row + view switch) — see 8.1
      index.ts
      config/searchProviderConfig.json  # Provider catalog (searchProviderConfig.test.ts guards it)
      core/                     # SearchProviderRegistry.ts, providerAvailability.ts,
                                #   useSearchProvidersReady.ts, types.ts
      components/SearchTabsHost.tsx  # title row (h1, view switch, titleSlots) + active body
      providers/                # manifest.ts + AssetListProvider/, UnifiedSearchProvider/

    common/                 # Shared utilities and helpers
      GlobalHeader.tsx common-components.tsx
      assetPaths.ts           # A file's path in its asset, read against the asset's stored location (the
                              #   viewers and the workflow execution views; see visualizerPlugin/CLAUDE.md);
                              #   previewPathInAsset: a file preview's path from the full key the search index stores
      cogRaster/              # Shared GeoTIFF/COG raster code of the GeoTIFF Map Viewer and the Search map's Show raster
                              #   (rasterResolver.ts, cogProtocol.ts, placedImage.ts, RasterLayerManager.ts)
      constants/              # apiKeys.ts authRoutes.ts featuresEnabled.ts fileFormats.ts
      helpers/                # labels.ts tableCounterStrings.ts
      utils/                  # utils.ts fileSize.ts,
                              #   maplibreWorker.ts (setWorkerUrl() for maplibre-gl's bundled worker; import for side effect before a map mounts)

    constants/uploadLimits.ts
    hooks/                  # usePageTitle.ts, useThemeSettings.ts,
                            #   useAssetPageAccess.ts (may the caller open an assets/asset page),
                            #   useDatabaseUnreadable.ts (did GET /database/{databaseId} answer 403 or 404),
                            #   useWebRouteAllowed.ts (does the POST /auth/routes decision allow a path),
                            #   useToastFocusReturn.ts (focus back to the page as a focused toast leaves; see 6.5)
    layout/navigationRegistry.ts  # The one navigation registry: core + add-on + custom, side/profile placement
    layout/Navigation.tsx   # Left sidebar navigation (side entries)
    layout/useProfileMenuItems.ts # Top-bar profile menu items (profile entries, current page checked, then Sign out)

    utils/
      apiEndpoint.ts        # Resolves the API base URL
      chunkLoadRecovery.ts  # lazyWithRetry, chunk-failure detection, guarded one-time reload
      authTokenUtils.ts     # getDualValidAccessToken, getDualAuthorizationHeader, resolveExternalUserId
      sessionManager.ts     # Idle/expiry session handling
      queryRetry.ts         # createAppQueryClient, shouldRetryQuery: a final 4xx is never retried
      fileExtensionValidation.ts
      fileHandleCompat.ts
      localPathCollision.ts # fileFolderCollision: a file whose local path is another file's folder (the
                            #   Keep-paths folder download refuses it, as Download as Zip and the CLI do)

    styles/                 # Global styles
      theme.css             # CSS custom properties for dark/light theming
      tailwind.css          # Tailwind entry (scoped content glob; preflight disabled — see Rule 2)
      index.scss base.scss dashboard.scss form.scss header.scss landing-page.scss
      onboarding.scss wizard.scss table-date-filter.scss table-select.scss
      components/

    resources/              # Static assets (images, logos)
    @types/                 # Custom TypeScript declarations
    __mocks__/              # Jest module mocks (the only .js files in src/)
```

---

Every request the web makes for a file of an asset names the file by its path in the asset with its leading `/` (the file list's `relativePath`, a version snapshot's path through `versionFilePath`, the file page's `relativePath` from `fileInfo`), never by its full key (`keyPrefix` in the file manager tree, which stays the tree's identity only): the file details panel (file info, download, metadata, versions, thumbnail, preview, viewer, file page), the download page (single and bulk), shared links (presigned and stream) and the search file thumbnails (`previewPathInAsset`). The API reads such a path inside the asset whatever its location key holds; a full key that contains `..` (an asset ID an earlier release accepted, such as `..model`) is refused (#2210). An asset preview download (`downloadType: "assetPreview"`) sends no `key`: the API serves the preview the asset record stores, and `downloadAsset` drops a `key` passed with it.

`common/constants/fileFormats.ts` is the one definition of the formats and size the web shows as a file's own preview: `previewFileFormats` (mirrors the backend's `ALLOWED_PREVIEW_FILE_EXTENSIONS`; `.tga`, `.tif` and `.tiff` are never in it because browsers cannot display them), `PREVIEW_FILE_SIZE_LIMIT_BYTES` (5 MiB) and `isSelfPreviewable(fileName, size)` (extension in the list and size known and STRICTLY under the limit). The search thumbnail (`FilePreviewThumbnailCell.tsx`) and the file details panel call the helper instead of repeating the check, and the 3D thumbnail pipeline writes no preview for such a file. Drift tests pin the lists and the limit to the backend and the container.

The file page (`components/single/ViewFile.tsx`) builds the viewer's single-file entry with `buildSingleViewerEntry` (`components/single/singleViewerEntry.ts`). On the Preview tab the entry carries the preview file's key and NO version ID: a preview file is its own S3 object, the source file's S3 version ID does not exist for it, and an empty version ID asks for its current version. Every viewer takes the entry from that one place; never pass the source version ID with a preview key. The Preview / File choices (`viewerOptions`) are derived with `useMemo` from the file the page holds (`singleFileInfo.previewFile`, multi-file mode) once the asset details have loaded; never build them inside the asset-details effect, because the file read can answer after it. A choice the options no longer offer falls back to the default, and `FileVersionsTable` carries the page's `previewFile` in the navigation state of a version it opens. Because a preview is requested without a version, it is the preview of the file's latest version, so for an older file version the tab shows the `OLDER_VERSION_PREVIEW_NOTICE` alert (`previewIsOfLatestVersionOnly`, decided from the file's version list, reusing the versions the direct-path load already read and asking once otherwise; no notice for the latest version, an asset-version view, or a link that names no version; when the latest version cannot be read and the link names a file version, the notice shows, so a possibly older version's preview is never presented as that version's).

### Range download with resume (#2938)

-   `utils/rangeDownload.ts` (`rangeDownload`, `isRangeDownloadSupported`, `RangeDownloadUnsupportedError`) streams a presigned URL into a File System Access writable at its byte offset. `pages/AssetDownload.tsx` (`downloadSingleFile`) uses it when `isRangeDownloadSupported()` is true (feature detection, no UA sniffing) and keeps the axios whole-file download otherwise.
-   Before the first byte it sends one probe, `Range: bytes=0-0` with an `If-Match` no object has, once per bucket host. Any readable answer (S3 sends 412 with CORS headers) means the bucket allows both headers; a network error means the preflight was refused (an imported bucket), and `RangeDownloadUnsupportedError` sends the file to the whole-file path before anything is written. The client derives no permission from this: it only detects what the bucket answered.
-   A dropped connection resumes with `Range: bytes=<offset>-` and `If-Match: <etag>`; a 401/403 asks the download API for a new link (`requestUrl`); 412 or a changed ETag truncates and restarts from byte 0 (bounded by `maxRestarts`); resumes are bounded by `maxResumes`. A failed download aborts the writable so no partial file is committed.
-   The asset bucket's CORS rule (`allowedHeaders: ["*"]`, exposed `ETag`, `Accept-Ranges`, `Content-Range`, `Content-Length`) already allows this; `infra/test/storage/assetBucketRangeCors.test.ts` pins it. The transfer queue (#2930) tracks the downloads too (see below).
-   Downloads are items of the transfer queue (#2938): `transfers/downloads.ts` (`DownloadQueue`, `getDownloadQueue()`, `useDownloadSnapshot()`) tracks one item per file with the states queued, active, retrying, offline, interrupted, succeeded, failed and cancelled (`DOWNLOAD_STATE_COPY`). `AssetDownload.tsx` (`downloadSingleFile`) and `transfers/singleFileDownload.ts` (`streamSingleFile`, used by `downloadFile` in `FileManagerUtils.ts` for the single-file Download) call `begin()` and drive the handle (`acquire`, `progress`, `retrying`, `notResumable`, `succeed`, `fail`). `streamSingleFile` probes first and opens `showSaveFilePicker` only when the bucket allowed Range and If-Match, so a fallback never leaves an empty file; a fallback or a bucket that refuses them keeps the plain download. Every Download File and Download Folder creates a row, whatever path it takes: the plain link download (no File System Access API, or a bucket without Range) goes through `transfers/browserDownload.ts` (`startBrowserDownload`), which clicks the link and calls `DownloadQueue.recordHandoff()`: one `handedOff` item (pill "Handed to browser", its own sky pill style, not Complete) with `handoff: true`, `HANDOFF_COPY` (the browser's own download list shows its progress; the download cannot resume), no bar and no Cancel, Retry asks the API for a new link and replaces the row; when the API refuses (403, 404, quarantined file) the row stays and shows the refusal reason. Download Folder without `showDirectoryPicker` shows its message and records nothing. A ready archive of the Processed Download Queue goes the same way (owner 2026-12-31): `components/zipDownloads/archiveDownload.ts` `queueArchiveDownload()` calls `streamSingleFile` and falls back to `startBrowserDownload`, with `kind: "processed"` (the row reads "Processed download") and `requestUrl` that asks `getZipDownloadUrl` again for the same job; `useZipDownloads.download()` uses it, so the Transfers page and the asset tab both list the archive under Active downloads and in the panel.
-   An item takes one stream from the tab's one `StreamScheduler` (`getStreamScheduler()` in `transfers/index.ts`), the scheduler the upload engine uses, so uploads and downloads share the cap (at most `MAX_STREAMS`, 6 at the start). Cancel aborts the item's signal and gives the stream back; Retry runs the download again as a new item and is offered only while this tab still holds the way to run it.
-   Only row text and numbers are stored (`sessionStorage`, key `vams.transfers.downloads.<user>`, 50 rows): never a URL, a token or file bytes. A reload cannot resume a download (the writable commits on close), so a stored row that was unfinished loads as Interrupted with no Retry, and the user downloads the file again. Sign-out purges the rows. The panel and the Transfers button (`transferUtility(snapshot, open, onToggle, downloads)`) count downloads with uploads and weigh the percent by bytes; the button shows for downloads even when `UPLOADSESSIONS` is off.

### Transfer queue (#2930)

-   Gated by the `UPLOADSESSIONS` switch (`featuresEnabled.UPLOADSESSIONS`). Without it, or when `POST /uploads/sessions` answers 403 or 404, `handOverToQueue` answers `legacy` and the surface keeps its direct upload. The decision comes from the API's answer, never from role logic in the client.
-   `UploadManager` (the one caller of `useMultiSequenceUpload`, used by the Create Asset wizard and `ModifyAssetsUploads`) hands every file except the asset preview image to the queue at the transfer step. `AssetIngestion` stays on the direct upload in v2.8.0 (owner decision 2026-12-22): `/ingest-asset` creates the asset and its files in one call, so it cannot use a session on an existing asset. Resumable ingestion is follow-up issue #2998.
-   A file whose size changed between attempts, or whose size is the same but whose content fingerprint differs (SHA-256 of the first and last MiB, `fingerprint.ts`, recorded right before a file's first part is sent, one file at a time, and stored with the item; never file bytes), stays Failed with `changed: true` and the reason "This file changed since the upload started." A different modification time alone never marks a file changed; an item stored without fingerprints is compared by size only. It is never re-sent into its old session. A path is shown without its stored leading slash (`displayPath`). The row's **Upload again** (`engine.uploadAgain`) creates a new session for that one file (same asset, same relative path, the current copy) and drops the old copy from the first session; it is enabled only from the item's API-derived `canResume`, and a refused create is shown, never worked around.
-   Resume and Cancel are enabled only from the API's `canResume` and `canAbort`. A stale entry that gets a 403 or 404 shows the generic "no longer available" state and grants nothing.
-   Never store or log a presigned URL or token: persistence copies items through `toPersisted` (a fixed field list), and part errors carry no URL.
-   `apiClient` requests with `pauseOnSignIn: true` throw `SignInRequiredError` on a dead session instead of redirecting. The queue shows "Sign in required" and keeps its place.
-   The queue's IndexedDB store is emptied by a sign-out hook (`registerSignOutHook`) that runs after `revokeSession()` resolves.
-   Every API call of the queue goes through `pacing.ts` (`pacedCall`): calls are spaced at the server's `clientRequestsPerSecond` (from `uploadSessionLimits` in `/secure-config`, then the create answer; shared by the tabs), a 429 or 503 waits for Retry-After with jittered backoff and is never a part failure, and registration, part URLs (the several-files route for small files) and file completion are batched. A queue that still gets limited ends Failed and resumable, never silently open.
-   The panel takes every colour, border and shadow from `@cloudscape-design/design-tokens`; a CSS variable written by hand falls back to its literal and breaks the dark theme.
-   Add the engine's `beforeunload` guard with `addEventListener`; `window.onbeforeunload` stays with the upload page.
-   Saved file and folder handles (#2932, Chromium only): where `showDirectoryPicker` and `showOpenFilePicker` exist (feature detection in `handlesSupported()`, never the user agent), the pickers' files carry a `registerFileOrigin` entry (a `WeakMap` keyed by the `File`: the folder handle and path inside it, or the file handle). `handOverToQueue` passes the origins to `HandleStore.save`, which writes one record per transfer into the `handles` object store of `vams-transfers` (database version 2, opened by `db.ts` for both stores): one directory handle per chosen folder plus its relative paths as strings (never one handle per file of a folder; measured in Chromium, a folder of 10,000 files is stored as one directory handle plus its relative paths as text, about 240 KB (about 24 bytes a path; Chromium's storage estimate rose by about 40 KB); never one handle per file and never file contents), one handle per loose file up to `MAX_LOOSE_FILE_HANDLES`, scoped by `userId`, never file bytes, URLs or tokens. After a reload a `needsFiles` row offers "Allow access and continue" when a record exists; the click runs `reopenFiles` (`queryPermission`, then `requestPermission` from that gesture), reopens the files and calls `engine.reselect`, so the engine's path, size and fingerprint rules apply unchanged. A denied permission keeps the record and says so; a record where nothing can be reopened is removed and the row falls back to "Choose files". `TransferPersistence` removes handle records with their item, at expiry, for another user, as old orphans, and at sign-out. Other browsers keep re-choosing the files. `UploadPicker` uses `showOpenFilePicker` for Add files only when upload sessions are on and no `accept` list is set.
-   The transfer database connection (`db.ts`, #2932): one shared connection that closes itself on `versionchange` and reopens on the next use, so a tab never holds up a later version bump. When an older tab holds the version 2 upgrade back (`blocked`), `getTransfersDb` refuses with `TransferDbBlockedError` at once instead of waiting; the IndexedDB backends then keep this tab's transfers and saved handles in memory, uploads still run, and `StorageBlockedNotice` (`StorageNotice.tsx`, in the panel and on the Transfers page) asks the user to close the other VAMS tabs. Every new database version needs the same two handlers, so open the database only through `getTransfersDb` / `withTransfersDb`. `reopenFiles` starts every handle's `requestPermission` synchronously inside the click, so each prompt keeps the click's user activation.
-   `web/e2e/transfers.handle-resume.spec.ts` stands in for the folder picker with an origin private file system directory handle (an init script replaces `window.showDirectoryPicker`; the app carries no test hook), so the saved-handle cases run on a headless Chromium.
-   The Transfers page (#2931, `pages/TransfersPage.tsx`, route `#/transfers`, no profile-menu entry (owner 2026-12-31): the top-bar Transfers button, always present with UPLOADSESSIONS, and its panel's link are the way in) has two segments (Radix `SegmentTabs`). **Uploads** renders the queue's items with the panel's exported `TransferRow` (so Resume, Cancel and Upload again follow `canResume`/`canAbort` from the API) and a polite `LiveRegion` summary (`uploadsSummary`). **Downloads** has two titled parts: **Active downloads** lists the queue's download items with `DownloadRow` (state, progress, Cancel, Retry, Dismiss) and a polite `LiveRegion` summary (`downloadsSummary`), plus the reload note (#2938); below it the **Processed Download Queue** (owner 2026-12-31; `DOWNLOAD_QUEUE_PAGE_TITLE`) is a Tailwind list on the same primitives as Uploads (`features/transfers/components/ArchiveView.tsx`, `ArchiveRow.tsx`; search and refresh as in the orchestration `FilterBar`, the orchestration `Dialog` for the cancel and delete confirm) that is rendered only when `isZipDownloadsEnabled()` and `useAllowedRoutes().can("GET", ZIP_ROUTES.global)`; `?view=processed` (`TRANSFERS_VIEW_PARAM`/`TRANSFERS_VIEW_PROCESSED` in `common/constants/transfers.ts`) opens Downloads scrolled to it. Its data, 5 s poll, route decisions and actions come from the shared hook `components/zipDownloads/useZipDownloads.ts`, which the Cloudscape `ZipDownloadsTable` (asset tab and Processed Download Queue) also calls, so both views follow one set of rules; both decisions come from `/secure-config` and the API's route listing, never from role logic. The page text lives in `transfers/copy.ts` (`TRANSFERS_PAGE_COPY`). The `/transfers` web route is granted in the four shipped templates that grant `/zipdownloads`. The panel lists at most `TRANSFER_PANEL_MAX_ROWS` (50) rows (`panelItems`: running first, then the most recently finished); its footer reads "Show all N on the Transfers page" when rows are left out, or "Showing the 50 most recent of N" without the route, and the top-bar button still counts every upload. The panel's `OpenTransfersPageLink` shows only when `useWebRouteAllowed("/transfers")` (the API's web-route answer) allows it; the panel itself never depends on that route, so roles from older templates keep it. `#/zipdownloads` and the asset page's Processed Download Queue tab are unchanged.

## 3. Critical Rules

### Rule 1: Preserve Copyright Headers

Every source file MUST begin with the Apache-2.0 copyright header:

```typescript
/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */
```

NEVER remove or modify these headers. Use the `2026` year for new files.

### Rule 2: Use Cloudscape Components (with orchestration exception)

The EXISTING app uses AWS Cloudscape Design System. The NEW orchestration module (`src/features/orchestration/**`) is built with **Tailwind CSS + Radix UI** (the seed of the future design system) and is Cloudscape-free. This boundary is intentional:

-   **Existing pages** (Assets, Databases, Search, etc.) continue to use Cloudscape.
-   **`features/orchestration/**`\*\* (Pipelines, Workflows, Executions pages + wizard) uses Tailwind + Radix.
-   **`features/transfers/**` and the top-bar Transfers panel (`src/transfers/TransferPanel.tsx`) and the Transfers page (`src/pages/TransfersPage.tsx`)** (#1528) use Tailwind + Radix, inside `.orchestration-root`, and reuse the orchestration `Callout`, button styles and toast layer. The shared primitives (`TransferRow`, `StatePill`, `ProgressBar`, `TransferActions`(32 px icon buttons),`GroupHeader`, `UploadsList`, `DownloadsList`, `SegmentTabs`, `EmptyState`, `NoticeBanner`) live in `features/transfers/`; later transfers surfaces build on them. The design numbers are the TYPE and SPACING scales of the look-and-feel helper in e2e/support, and `e2e/transfers.lookandfeel.spec.ts` checks them. A failed upload row (`UploadRow`) shows Retry failed files and Submit with the failed files left out (from `canResume`), and Abort upload session (from `canAbort`) and Dismiss in its menu; Submit, Abort, Cancel and the failed row's Dismiss open `EndUploadDialog`, whose wording comes from `endingCopy`in`transfers/copy.ts`(session or not, completion mode, files already in the asset, what is discarded).`FailedFilesDialog`(with`ShowAllFailedButton`and the helpers in`features/transfers/failedFiles.ts`) is the full failed-file list (filter, Copy list, CSV and text download, windowed by `VirtualList`); an upload form passes it a `{path, reason}[]`. After the stored uploads load, `transfers/reloadResume.ts` (`continueAfterReload`, called from `initTransfers`) continues every needs-files upload whose saved handles answer `queryPermission`"granted" (no prompt), and records the rest;`ReloadResumeBanner` (panel and Transfers page) offers one **Allow access and continue** (`allowAccessAndContinue`, every `requestPermission`started inside the click) and tells uploads without handles to choose their files, and`App.tsx` opens the panel once when the prompt has something to ask.
-   **`features/buckets/**`\*\* (the Bucket Management page, its register wizard and dialogs) is built on the same kit: it composes the orchestration components (`DataTable`, `Dialog`, `Stepper`, `Callout`, `ContextMenu`, `useToast` and the rest) and adds only feature parts of its own.
-   **Never leak Tailwind's preflight** into Cloudscape pages (preflight is disabled; Tailwind's content glob covers `src/features/orchestration/**`, `src/features/buckets/**`, `src/features/transfers/**`, the files `src/transfers/TransferPanel.tsx` and `src/pages/TransfersPage.tsx`, each Tailwind add-on module under `src/addons/<addon>/**`, the nine orchestration route shells in `src/pages/` and the Bucket Management shell `src/pages/BucketManagement.tsx`, each named individually rather than as `src/pages/**` or `src/addons/**`). A new orchestration shell, Tailwind feature module or Tailwind add-on module must be added to that list in `web/tailwind.config.js` or its Tailwind classes are not emitted; a Cloudscape page must **not** be added, because scanning it is what makes the collision below possible.
-   **Tailwind's UTILITY CSS is global, even though its content glob is not.** The glob decides which files Tailwind _scans_ for class names; every utility it emits lands in one stylesheet loaded on every page. So a Cloudscape page that happens to use a class named like a Tailwind utility picks up Tailwind's rule. **Never name a plain layout div after a Tailwind utility** — `container`, `hidden`, `block`, `flex`, `grid`, `fixed` (verified present in the built CSS; the emitted set depends on what the orchestration module uses, so treat this as examples rather than a closed list). Outside the orchestration module, either use a VAMS-defined class or no class at all.
-   **An add-on module's glob widens that global sheet on every deployment.** The utilities a Tailwind add-on module under `src/addons/<addon>/**` uses are emitted into the same stylesheet whether or not the add-on is enabled (the EDH module adds about 25), so the naming rule above covers them too.

    This is not hypothetical: `<div className="container">` wrapped the asset-view comment editor, and because VAMS defines no `.container` rule, the only match was Tailwind's `.container` utility with its responsive max-widths (640/768/1024/1280/1536px). It capped the comment box on any wide viewport. Nothing in the source pointed at it — the editor was filling its parent correctly, the parent was the clamped element — so the cause was only visible by measuring the rendered DOM. When a width or spacing problem has no explanation in the component's own styles, walk the ancestors' computed `max-width` in the browser before changing the component.

Do NOT introduce Material UI, Ant Design, Chakra, or any other UI library outside this boundary.

```typescript
// CORRECT (Cloudscape pages)
import Button from "@cloudscape-design/components/button";
import Table from "@cloudscape-design/components/table";
import SpaceBetween from "@cloudscape-design/components/space-between";

// INCORRECT (barrel import — bundles entire library)
import { Button, Table } from "@cloudscape-design/components";

// CORRECT (orchestration module: Radix primitives styled with Tailwind, as in components/Dialog.tsx)
import * as RadixDialog from "@radix-ui/react-dialog";
<RadixDialog.Content className="rounded-md bg-white p-4 shadow-lg">...</RadixDialog.Content>;
```

**Always import individual Cloudscape components from their subpath**, not from the barrel export. This is critical for bundle size. In the orchestration module, use Tailwind utility classes and Radix primitives.

This applies to new imports. A new file, or a Cloudscape component newly imported into an existing file, uses a subpath import, even in a file that already imports from the barrel. Existing barrel imports stay as they are; do not convert them.

### Rule 3: All API Calls Go Through Service Layer Files

All API calls MUST go through service-layer files in `src/services/`. Components and pages MUST NEVER import `apiClient` directly.

```typescript
// CORRECT — import from a service file
import { fetchAssets, deleteAsset } from "../../services/APIService";
const result = await fetchAssets({ databaseId });

// INCORRECT — direct apiClient/fetch/axios in a component
import { apiClient } from "../../services/apiClient";
const response = await fetch(`/api/database/${databaseId}/assets`);
```

**Service files** (`src/services/`, `src/features/orchestration/api/`, an add-on module's own `api/` directory under `src/addons/<addon>/` and, in a fork, `src/custom/services/`) are the ONLY files that may import `apiClient`:

-   `APIService.ts` — main API service (general CRUD, auth, search, subscriptions, tags, etc.)
-   `AssetUploadService.ts` — S3 upload operations
-   `UploadSessionService.ts` — upload session calls (create, register, part URLs, complete, skip, cancel) with `[boolean, data, status?, cause?]` tuples; the transfer engine's pacing wrapper in `src/transfers/sessionApi.ts` calls it
-   `AssetVersionService.ts` — version management
-   `FileOperationsService.ts` — file operations
-   `MetadataService.ts` — metadata CRUD
-   `MetadataSchemaService.ts` — schema management
-   `ComplianceService.ts` — compliance schemas, bindings, evaluations, quarantine, cascades, audit trail (paged listings return `nextToken`)
-   `addons/*.ts` — add-on API calls (`addons/physnaAPIService.ts` for the Physna viewer, and one per add-on)
-   `features/orchestration/api/*.ts` — orchestration services (pipelines, workflows, executions, templates, triggers)
-   `addons/<addon>/api/*.ts` (under `src/`) — the services of an add-on that ships its own module, beside its types and query hooks
-   `custom/services/*.ts` — the fork extension point for a fork's own API calls (shipped empty)

When adding a new API endpoint, add the function to the appropriate service file (or `APIService.ts` if no specific service exists). Follow the `[boolean, data]` return tuple pattern. The orchestration services also use this tuple pattern (via a `toTuple` helper). An add-on's calls go in `services/addons/`, or in its module's `api/` directory when it ships a module of its own, never in `APIService.ts`.

### Rule 4: npm Only

**Package manager:** npm `>=11.10.0 <12`. Node 22.x ships with npm 10.9.x, which does **not** honor `min-release-age` (introduced in npm 11.10.0). npm 12 is **not** supported: it blocks dependency install scripts, among them those of `esbuild` and `@parcel/watcher` (locked in `web/` and `infra/`), unless an `allowScripts` entry approves them, and VAMS has not approved or tested any, so builds are supported on npm 11 only until that is done. `engines.npm` in the root, `web/`, `infra/` and `documentation/docusaurus-site/` `package.json` files caps the range, and `engine-strict` in their `.npmrc` files makes npm 10 and npm 12 stop with `EBADENGINE`; do not add `allowScripts` entries to make npm 12 work. npm 11.21 and later print an `install scripts not yet covered by allowScripts` warning for `esbuild` and `@parcel/watcher`; the warning is expected, and npm 11 still runs those scripts. Always pin npm before installing:

```bash
# Pin npm to the required version first
npm install -g npm@11.19.1

# CORRECT
npm install
npm run start
npm run build

# INCORRECT — NEVER use yarn
yarn install
```

The viewer installs the `postinstall` chain runs under `web/customInstalls/*` do not inherit `web/.npmrc`, because npm reads a project `.npmrc` only from the directory of the `package.json` it installs. Each viewer package directory therefore carries its own `.npmrc` (a copy of `web/.npmrc`), and an install inside a cloned upstream repository (SuperSplat, Potree, Needle USD) passes `--min-release-age=7` on the command line. `src/visualizerPlugin/config/customInstallsNpmIntake.test.ts` fails when a new viewer directory or clone install is not covered (#334).

A viewer bundle must not name a path on the build machine (#1165): webpack replaces `import.meta.url` with the file URL of the source module, so the PlayCanvas bundle carried the builder's user name and home path until `playcanvas/webpack.config.js` defined it (`DefinePlugin`). `customInstalls/utility/checkNoBuildPath.js` fails a build whose output holds a `file:///` URL followed by a path (a bare `file:///` and the Monaco editor's virtual `file:///node_modules/...` paths in the robotics viewer are allowed); `playcanvasInstall.js` runs it on its bundle, and `node customInstalls/utility/checkNoBuildPath.js public/viewers` checks every installed viewer. A new webpack-built viewer calls `assertNoBuildPath` on its output.

### Rule 5: Keep the Platform-Specific Native Bindings in `optionalDependencies`

`vite build` needs three compiled binaries for the machine running it: **rolldown's** binding (Vite's bundler), **esbuild** (imported directly by the `jsxInJs` plugin in `vite.config.ts`), and **lightningcss** (Vite's CSS minifier, used by `vite:css-post`). npm records only the binaries matching the platform that generated the lockfile ([npm/cli#4828](https://github.com/npm/cli/issues/4828)) — a lockfile written on Windows lists `@rolldown/binding-win32-x64-msvc` and nothing else, and a later `npm install` on Linux does **not** add the missing one. The build then dies with one of:

```
Error: Cannot find native binding.
  cause: Cannot find module '@rolldown/binding-linux-x64-gnu'

[plugin vite:css-post] [lightningcss minify] Cannot find module '../lightningcss.linux-x64-gnu.node'
```

`web/package.json` therefore declares the bindings for every platform VAMS is built on explicitly:

```json
"optionalDependencies": {
    "@esbuild/darwin-arm64": "^0.28.2",
    "@esbuild/darwin-x64": "^0.28.2",
    "@esbuild/linux-x64": "^0.28.2",
    "@rolldown/binding-darwin-arm64": "~1.2.18",
    "@rolldown/binding-darwin-x64": "~1.2.18",
    "@rolldown/binding-linux-x64-gnu": "~1.2.18",
    "lightningcss-darwin-arm64": "^1.33.0",
    "lightningcss-darwin-x64": "^1.33.0",
    "lightningcss-linux-x64-gnu": "^1.33.0"
}
```

Each package carries its own `os`/`cpu` constraints, so a developer only ever installs their own platform's binary — declaring them costs nothing on disk and keeps the Linux CI build working. The Windows bindings stay in the lockfile through the ordinary dependency graph.

**These versions are coupled to `vite` and `esbuild` and no test catches drift.** When bumping `vite`, `rolldown`, `esbuild`, or `lightningcss`:

1. Read the resolved versions: `npm ls rolldown esbuild lightningcss`.
2. Re-pin every entry above to match, then `npm install`.
3. Confirm all platforms are still recorded — a bump can silently prune them again:

    ```bash
    node -e "const l=require('./package-lock.json');Object.entries(l.packages).filter(([,v])=>v.os).forEach(([k,v])=>console.log(k,v.os))"
    ```

    Expect `darwin`, `linux`, **and** `win32` rows for `@rolldown/binding-*`, `@esbuild/*`, and `lightningcss-*`. If a platform is missing, `npm install --package-lock-only --save-optional <pkg>@<version>` adds it. Note `npm install --force` and `--os`/`--cpu` do **not** repair an already-pruned lockfile.

A mismatch between the pinned binding version and the version `vite` resolves is the failure mode to watch for: npm installs the stale binding, the tool asks for the new one, and the build fails exactly as above.

**Verify a Linux build without waiting for CI.** Guessing which binding breaks next costs a CI round trip each time; running the real thing does not:

```bash
# From web/. customInstalls is excluded by vite.config.ts, so the build does not need it.
B=/tmp/linuxbuild && rm -rf $B && mkdir -p $B
cp package.json package-lock.json index.html vite.config.ts tsconfig.json \
   tailwind.config.js postcss.config.js babel.config.js vite-env.d.ts logo_*.png $B/
cp -r src public $B/
# Drop the postinstall viewer clones (git + private registry); they are not build inputs.
node -e "const p=require('$B/package.json');delete p.scripts.postinstall;require('fs').writeFileSync('$B/package.json',JSON.stringify(p,null,4))"
docker run --rm -v "$B:/app" -w /app node:22 bash -c "npm install --no-audit --no-fund && npm run build.lowmem"
```

`node:22` matches the GitHub runner (Node 22, glibc). Omitting `logo_*.png` produces an `UNRESOLVED_IMPORT` for `../../logo_white.png` — a gap in the copied fixture, not a real defect.

`@napi-rs/canvas`, `@parcel/watcher`, and `@unrs/resolver-binding` are also Windows-only in the lockfile and are deliberately **not** pinned: the Linux build above succeeds without them (they back optional canvas rendering, Sass file watching, and the ESLint resolver, none of which the production build loads). `infra/` carries the same `@esbuild/*` entries for its own reason — see `infra/CLAUDE.md`.

### Rule 6: HashRouter URLs

All routing uses `HashRouter`, meaning URLs are `/#/path`. When constructing internal links or navigation:

```typescript
// CORRECT - use relative paths, HashRouter handles the #
<Link to="/databases/mydb/assets">Assets</Link>;
navigate("/databases/mydb/assets");

// INCORRECT - hand-built hash URL for React Router (only OK for full-page redirect)
window.location.href = "/#/databases/mydb/assets";
```

### Rule 7: Lazy Load All Pages

Every page component in `routes.tsx` MUST be lazy-loaded through `lazyWithRetry` (`src/utils/chunkLoadRecovery.ts`), which retries a chunk that failed to download and then reloads the page once. The route `ErrorBoundary` passes the caught error to `PageErrorPanel`, which shows "This page could not be downloaded" with Reload for a chunk failure:

```typescript
// CORRECT
const MyNewPage = lazyWithRetry(() => import("./pages/MyNewPage"));

// INCORRECT — eager import defeats route-level code splitting
import MyNewPage from "./pages/MyNewPage";
```

### Rule 8: TypeScript Codebase

-   All source files are TypeScript (`.ts`/`.tsx`) -- new files MUST also be TypeScript
-   Only `src/__mocks__/*.js` files remain as `.js` (Jest CommonJS requirement)
-   Use `any` sparingly but pragmatically (the codebase uses it extensively)

### Rule 9: Regenerate the CSP Hashes After Touching an Inline Script in `index.html`

`index.html` contains inline `<script>` blocks (the `__publicField` polyfill, the `SharedArrayBuffer`
probe, and the pre-render theme application). The CDK Content-Security-Policy allows them by
**SHA-256 hash**, not by `'unsafe-inline'`, so an injected inline script is still blocked.

A CSP hash covers the **exact text content** of the element -- every byte between the opening and
closing tag, indentation included. That makes the values sensitive to formatting: adding a line,
changing a variable name, or letting Prettier reindent the block invalidates its hash. The browser
then silently refuses to run that script and the app breaks at runtime with nothing failing at build
time.

**Any edit to an inline `<script>` block in `web/index.html` -- including a reformat -- requires
regenerating the hashes and updating the CDK constant in the same change:**

```bash
# 1. Build, so the hashes are taken from the HTML that is actually served
cd web && npm run build

# 2. Emit the TypeScript constant
node scripts/cspInlineScriptHashes.js --ts

# 3. Paste the output over INDEX_HTML_INLINE_SCRIPT_HASHES in
#    infra/lib/helper/cspInlineScriptHashes.ts

# 4. Confirm the drift guard passes
cd ../infra && npx jest test/web/cspInlineScriptHashes.test.ts
```

Run the generator with no `--ts` for a human-readable listing of each block and its hash.

| File                                           | Role                                                                     |
| ---------------------------------------------- | ------------------------------------------------------------------------ |
| `web/index.html`                               | The inline scripts being hashed                                          |
| `web/scripts/cspInlineScriptHashes.js`         | Generator -- hashes every inline block (skips any with `src`)            |
| `infra/lib/helper/cspInlineScriptHashes.ts`    | The generated constant. **Generated -- do not hand-edit**                |
| `infra/lib/helper/security.ts`                 | `generateContentSecurityPolicy()` spreads the constant into `script-src` |
| `infra/test/web/cspInlineScriptHashes.test.ts` | Recomputes from `index.html` and fails on drift                          |

:::danger[A hash and `'unsafe-inline'` are mutually exclusive]
A CSP may allow inline script by hash **or** by the `'unsafe-inline'` keyword, never both -- when a
hash source is present browsers ignore `'unsafe-inline'` entirely. So the two are not additive, and
`'unsafe-inline'` cannot be left in as a safety net.

Because of this, `generateContentSecurityPolicy()` adds `'unsafe-inline'` in **no** configuration,
the Physna add-on included. The add-on's viewer frames Physna's own HTTPS origin rather than a
`blob:` document, so that page loads under Physna's own CSP and its inline scripts are outside this
policy's reach; the keyword would also be ignored on a VAMS page, because the hash sources are
present. The add-on contributes `frame-src` and `connect-src` origins and no `script-src` source.

If a **new** viewer plugin needs inline script, hash that document's own inline blocks rather than
adding `'unsafe-inline'` to `script-src` -- with the hash sources present the keyword permits
nothing, and a `scriptSrc` entry carrying it in `infra/config/csp/cspAdditionalConfig.json` is
skipped with a warning at synth.
:::

Adding a `<script src="...">` (external) needs no hash; it is matched by host-source instead. It may
still need a `connect-src`/`script-src` origin added if it loads from a new host.

### Rule 10: A maplibre Map Needs the Worker Setup Module and react-map-gl >= 8.1.2

`maplibre-gl` 6 is ESM-only and ships its web worker as a separate module (`dist/maplibre-gl-worker.mjs`,
which imports `maplibre-gl-shared.mjs`). By default it resolves that worker as a sibling of the main
module's `import.meta.url`, a file the Vite bundle never emits, so the worker request fails and no map
renders. `src/common/utils/maplibreWorker.ts` registers a bundled copy through `setWorkerUrl()` using
Vite's `?worker&url` import (plain `?url` copies the worker without its shared chunk and breaks on its
first import). **Every module that imports `react-map-gl/maplibre` or a runtime value from `maplibre-gl`
imports that setup module for its side effect** before the map mounts.

maplibre-gl 6 also removed the public `map.transform` property; `react-map-gl` versions before 8.1.2 read
`transform.center` on every camera update and crash each map into the page error boundary. Keep
`react-map-gl` at 8.1.2 or later while `maplibre-gl` is on 6.x.

Both rules are held in place by `src/common/utils/maplibreWorker.test.ts`, which scans the source tree
for map consumers and checks the installed versions.

Under Jest neither import resolves: `maplibre-gl` has no `require` export condition and `?worker&url` is
Vite-only, so `jest.config.js` maps both to `src/__mocks__/emptyModule.js`, as it already does for the
Monaco worker imports. A suite that reaches a map component through a page import therefore loads a
no-op setup module rather than failing to resolve.

---

## 4. API Integration Patterns

### 4.1 The Return Tuple Pattern

Most `APIService.ts` functions return `[boolean, data/errorMessage]` tuples. The new orchestration services (`features/orchestration/api/*.ts`) also use this pattern, wrapping raw API responses via a `toTuple` helper. TanStack Query hooks consume these tuples and expose the data to components:

```typescript
// CORRECT - follow the established return pattern
export const fetchSomething = async ({ databaseId }) => {
    try {
        const response = await apiClient.get(`database/${databaseId}/something`);
        if (response?.success === false) {
            return [false, response?.message ?? response];
        }
        return [true, response?.message ?? response];
    } catch (error) {
        console.log(error);
        return [false, error?.message];
    }
};
```

Key patterns to follow:

1. Use `apiClient` for all API calls (auth headers injected automatically)
2. Failure is decided by `response.success === false` or a thrown request (non-2xx), never by searching the message for "error": a success message can echo caller-chosen text such as an asset ID
3. Return `[false, errorMessage]` on error and `[true, data]` on success
4. Always log errors with `console.log` (NOT `console.error` -- match existing convention)
5. A `403` the deployment's AWS WAF web ACL blocked is not a permission denial. `isRequestBlocked(error)` (in `apiClient.ts`, re-exported from `APIService.ts`, since components never import `apiClient`) recognizes its body (`blockedBy: "waf"`), and `parseErrorResponse` appends ` (request ID <id>)` to its message, so code that maps a `403` to a permission sentence checks `isRequestBlocked` first and shows the message (`fetchAssetWithStatus`, `fetchFileInfo`, `downloadAsset`, `deleteAssetLink`, `deleteComment`)
6. A request whose response the browser never saw (a network failure, or a cross-origin preflight a web ACL blocked) is not an API answer: `fetch` rejects with a `TypeError` whose text ("Failed to fetch") means nothing to a user. `isNetworkFailure(error)` recognizes it, and the service returns or throws `NETWORK_FAILURE_MESSAGE` in its place, with no status, so the page can say the service could not be reached and offer Retry rather than a "not found" or permission message (`fetchAssetWithStatus`, `fetchFileInfo`, `fetchFileVersions`, `fetchMetadata`, `downloadAsset`; the asset and file pages, and the viewers and previews through `downloadFailureMessage` and `downloadRefusalReason`). Both live in `services/networkFailure.ts`, re-exported by `apiClient.ts`, so a service whose tests mock `apiClient` still gets the real check; a `catch` that returns the thrown message uses `requestFailureMessage(error, fallback)` from the same file. The orchestration and EDH `toTuple`, the EDH mutations, the zip download service, `ComplianceService` and the asset page's comments, relationships and versions reads all word a no-response failure this way. A create or launch that got no reply may have reached the API, so it says the outcome is unknown and where to look before retrying (`LAUNCH_OUTCOME_UNKNOWN_MESSAGE` for an orchestration run and an EDH workstation, `ZIP_CREATE_OUTCOME_UNKNOWN_MESSAGE` for a zip download). Any other write (POST, PUT, PATCH or DELETE) that got no reply should say `WRITE_OUTCOME_UNKNOWN_MESSAGE` ("The request got no reply, so it may have been carried out. Refresh before you try again.") instead of `NETWORK_FAILURE_MESSAGE`, which stays the wording for reads: a `catch` in a write uses `writeFailureMessage(error, fallback)`, an orchestration write goes through `toWriteTuple` (or `toTupleWithWarnings(fn, siblings, true)`), the EDH mutations that keep a failure's status get it from `edhRequestError`, and the other EDH writes go through `toWriteTuple`. It covers `ingestAsset`, the file operations (move, copy, archive, permanent delete, unarchive, asset preview delete), the zip download cancel and delete, the compliance schema, evaluation, sweep, quarantine, exception, cascade and binding writes, the orchestration pipeline, template, workflow, trigger and execution writes and the EDH mutations (workstations and their renew, images, instances, admin settings, capacity reservations, AMI recipes and builds, container jobs). Many older writes (most of `APIService.ts`, and the asset version, upload and metadata services) still show the browser's own text; move a write to this rule when you change its error handling.
7. A TanStack Query hook never retries a final answer. The app's query client (`createAppQueryClient` in `utils/queryRetry.ts`) retries a failed query once, except when the error carries a 4xx status other than 408 or 429: a 403 is the API's authorization decision and a 404 says the object is not there, so the page shows the error at once. `toTuple` / `toTupleWithWarnings` tag a failed tuple with the call's status (`failureStatus(result)`, non-enumerable, so the tuple still destructures and compares as `[false, message]`), and the hooks in `features/orchestration/api/queries.ts` throw through `callService`, which raises a `ServiceCallError` carrying it. A hook that throws on a tuple itself goes through `callService` too, or its 403 is re-sent (#1270). A service that rebuilds its tuple drops the status and keeps the old retry-once behaviour. The core services that are not TanStack hooks return the status as a visible third entry instead, `[false, message, status?]` (the zip download calls, `downloadAsset`, `fetchFileInfo`, `ComplianceService.getDatabaseBindings`), so a caller reads `result[2]`.

### 4.2 Consuming API Results

```typescript
// CORRECT -- always check the boolean flag
const result = await fetchAssets({ databaseId });
if (result === false || result[0] === false) {
    setError(result ? result[1] : "Unknown error");
    return;
}
const data = result[1]; // or result for non-tuple responses

// INCORRECT — assumes success, crashes on error tuple
const data = await fetchAssets({ databaseId });
setAssets(data);
```

### 4.3 Pagination Pattern

Backend uses `NextToken`-based pagination:

```typescript
let allItems = [];
let nextToken = null;
do {
    const response = await apiClient.get(endpoint, {
        queryStringParameters: {
            ...(nextToken && { startingToken: nextToken }),
        },
    });
    allItems = [...allItems, ...(response.items || [])];
    nextToken = response.nextToken;
} while (nextToken);
```

### 4.4 API Endpoint Patterns

Backend API endpoints follow REST conventions:

```
GET    /database/{databaseId}/assets              # List assets
GET    /database/{databaseId}/assets/{assetId}     # Get single asset
POST   /assets                                      # Create asset
PUT    /database/{databaseId}/assets/{assetId}      # Update asset
DELETE /database/{databaseId}/assets/{assetId}/archiveAsset  # Archive asset
DELETE /database/{databaseId}/assets/{assetId}/deleteAsset   # Permanently delete asset
POST   /database/{databaseId}/assets/{assetId}/download  # Download
POST   /auth/routes                                 # Check allowed routes
GET    /secure-config                               # Get runtime config
```

**An id in a URL keeps every character it has (#1476).** An asset id may end in `#` or `%`. `apiClient.buildUrl` percent-encodes any `#` or `?` in a path before `new URL()`, which would read either as the start of a fragment or a query, and any `%` that does not start an escape (a `%` followed by two hex digits is kept, because callers pass segments they encoded themselves), so service paths interpolate ids as they are and pass query parameters in `queryStringParameters`, never inline. A URL built outside `apiClient` (a viewer's `${config.api}database/.../download/stream/...`) and every in-app link to an asset route wrap the asset id in `encodeURIComponent`; the router decodes route parameters, so the page receives the id as it is. `src/__tests__/assetIdInUrls.test.ts` fails on a raw asset id in either.

---

## 5. Authentication System

### 5.1 Dual Auth Architecture

The app supports two authentication modes, determined at runtime from `/api/amplify-config`:

1. **Cognito Mode** (default): Uses `@aws-amplify/ui-react` Authenticator component
2. **External OAuth2 Mode**: Uses `@badgateway/oauth2-client` with PKCE flow

The auth orchestrator is `src/FedAuth/Auth.tsx`. It decides which flow to use based on config:

-   `window.DISABLE_COGNITO === true` --> External OAuth2 mode
-   `window.COGNITO_FEDERATED === true` --> Federated Cognito mode
-   Otherwise --> Standard Cognito mode

### 5.2 Token Utilities

```typescript
import { getDualValidAccessToken, getDualAuthorizationHeader } from "../utils/authTokenUtils";

// Gets valid access token from whichever auth mode is active
const token = await getDualValidAccessToken();

// Gets authorization header for manual requests
const header = await getDualAuthorizationHeader();
```

### 5.3 Auth Data Flow

```
/api/amplify-config  -->  Amplify.configure() (v6)  -->  Auth.tsx decides mode
                                                           |
                     +-----------------+-----------------+
                     |                                   |
                Cognito Flow                    External OAuth2 Flow
        (aws-amplify/auth: fetchAuthSession,   (Custom TokenProvider +
         getCurrentUser, signInWithRedirect,    @badgateway/oauth2-client)
         signOut)
                     |                                   |
                     +-----------------+-----------------+
                                       |
                          getDualValidAccessToken()
                          getDualAuthorizationHeader()
                                       |
                      API calls via apiClient (auth header injected)
```

**Amplify v6 migration notes:**

-   Auth imports come from `aws-amplify/auth` (e.g., `fetchAuthSession`, `getCurrentUser`, `signOut`, `signInWithRedirect`)
-   Custom `TokenProvider` is used for external OAuth token integration
-   `appCache` replaces Amplify Cache for runtime config storage
-   Hub event names changed: `signIn` -> `signedIn`, `signOut` -> `signedOut`
-   Every sign-out path awaits `revokeSession()` (`utils/sessionManager.ts`; Amplify `signOut()`, bounded at 5 s) BEFORE `clearStoredSession()` and `clearLocalStore()`. Amplify reads the stored tokens to revoke the refresh token, so clearing localStorage first skips the revocation.
-   External OAuth sign-in (`FedAuth/oauthSignInState.ts`) sends an opaque random `state`, never the page URL: an IdP that returns `state` without percent-encoding would cut a URL at `#`. The page to return to is stored under `auth_return_to`, followed only when it is on `window.location.origin` (otherwise the app root), and `auth_state`, `auth_return_to` and `code_verifier` are removed once the callback succeeds or fails, or when the authorize step fails. A page load with those values stored but no `code`, `error` or `state` in the URL (`isOAuthCallback`) is a sign-in left at the IdP: the values are removed and the sign-in page shows, with no error. The callback is refused unless its `state` equals the stored one.

### 5.4 User State

```typescript
// User is stored in localStorage as JSON
const user = JSON.parse(localStorage.getItem("user"));
```

There is no separate `email` key. Nothing writes one and nothing reads one — the signed-in user's
identity comes from the `user` entry above. Storing it a second time under its own key put a user
identifier in `localStorage` for no consumer, and wrote the literal string `"undefined"` when there
was no signed-in user.

In external OAuth mode `user.username` is the user id the API authorizer resolves from the access
token (`resolveExternalUserId` in `src/utils/authTokenUtils.ts`). With amplify-config
`externalOAuthIdpUserIdClaim` set, a token without that claim opens no session: storing it throws
`MissingUserIdClaimError` (sign-in, refresh, page load, amplify-config refresh), the app signs out,
and the sign-in page names the claim from `MISSING_USER_ID_CLAIM_KEY`.

amplify-config also carries `externalOAuthIdpAudienceClaims` (the claim names the authorizer reads
the audience from). The web app does not read it: the API alone decides whether a token's audience
is accepted, and `vams-mcp setup-remote` is its consumer.

---

## 6. State Management

### 6.1 No Global Store

This codebase uses NO global state library. State is managed through:

1. **React Context + useReducer** for cross-component shared state
2. **Component-local useState/useReducer** for component state
3. **localStorage** for persistence across sessions
4. **appCache** (`src/services/appCache.ts`) for runtime config and preferences
5. **URL params** via React Router v7 `useParams()`
6. **TanStack Query** for server state in the Tailwind modules (`features/orchestration/` and the add-on modules under `addons/`) — caching, background refetch, smart polling (`computeRefetchInterval` keeps polling active only while non-terminal executions are visible); each module has its own `qk` key factory

### 6.2 Context Pattern

```typescript
// CORRECT -- follow the existing context pattern
import { createContext, useReducer } from "react";

export interface MyAction {
    type: string;
    payload: any;
}

export const myReducer = (state: MyState, action: MyAction): MyState => {
    switch (action.type) {
        case "SET_DATA":
            return action.payload;
        default:
            return state;
    }
};

export type MyContextType = {
    state: MyState;
    dispatch: any; // Match existing pattern -- don't over-type dispatch
};

export const MyContext = createContext<MyContextType | undefined>(undefined);
```

### 6.3 Existing Contexts

| Context                     | File                                   | Purpose                                                                                                                                                                                                                                                                                                                                                                                                                                              |
| --------------------------- | -------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `AssetContext`              | `context/AssetContext.ts`              | Asset list state                                                                                                                                                                                                                                                                                                                                                                                                                                     |
| `AssetDetailContext`        | `context/AssetDetailContext.ts`        | Single asset detail with reducer                                                                                                                                                                                                                                                                                                                                                                                                                     |
| `RuntimeConfigContext`      | `context/RuntimeConfigContext.ts`      | The live runtime config, provided by `FedAuth/Auth.tsx` around the logged-in app; `useFeaturesEnabled()` re-evaluates when the secure config lands, so a feature-gated surface (a feature-restricted navigation entry, an add-on page) appears on a first login without a reload. Outside the provider both hooks fall back to `appCache.getItem("config")`.                                                                                         |
| `BucketDisconnectedContext` | `context/BucketDisconnectedContext.ts` | True while the asset page shows an asset whose bucket registration was removed from the configuration (`bucketStatus: "disconnected"` in the API answer). The page hides file, upload, download, archive, delete and workflow actions and shows the reason; the API still answers 409 for each. A data state the API returned, never a permission derived in the client. `DatabaseSelector` takes `disableDisconnected` for the create-asset picker. |

The orchestration module (`features/orchestration/**`) holds its shared server state in TanStack Query (`features/orchestration/api/queries.ts`) rather than a React context, so a new pipeline/workflow/execution surface adds a query key there instead of a provider here.

### 6.4 Permission Graying (Orchestration Module)

The orchestration module (`features/orchestration/`) implements **Tier-1 permission graying** via `useAllowedRoutes()` (fetches and caches `GET /auth/routes/api/allowed`). Components call `can(method, pathTemplate)` to check if the current user may invoke an endpoint, and gray/hide actions accordingly:

```typescript
const { can } = useAllowedRoutes();
const canDelete = can("DELETE", "/workflows/executions/{executionId}/permanent");
<Button disabled={!canDelete}>Permanent Delete</Button>;
```

**Admin-only actions** (Logs, Permanent-Delete) are hidden in menus and action rows when the route is not allowed. The trigger list (`TriggersEditor`, on the Triggers page and the builder's Triggers step) offers **Add**, **Edit** and **Retry** only to a role that may call the trigger `PUT` route and **Delete** only to one that may call its `DELETE`; the create flow's Triggers step is gated on the `PUT` as a whole. **Tier-2 is not pre-checked client-side** — the backend filters lists to what the user can access, so inaccessible objects never appear. A per-object action that returns 403 surfaces a clean inline message.

**Scope the check to the page's database or asset.** A page or component that acts on one database or asset passes it: `useAllowedRoutes({ databaseId, assetId })` (asset page, its tabs and panels), `useAllowedRoutes({ databaseId })` (a database's assets list and compliance page, the Edit Database modal, the Create Asset form once a database is chosen, and the pipeline, template, workflow and trigger pages, with the record's own `databaseId`, `GLOBAL` included). The listing is then `GET /auth/routes/api/allowed?databaseId=&assetId=`, which decides each route with a `{databaseId}` segment for those ids, Tier 2 included (backend `common/auth/scopedListingChecks.py`), and `POST /assets` for the scope's database (the create's asset check; never for `GLOBAL`), so a role whose grants name that database or asset sees the actions it may take there, and a Tier 1 grant the object check refuses (`database-user` and pipeline, template and workflow `POST`, `database-user` and Create Asset on another database's page) is not offered. A list whose rows belong to different databases (Databases, the all-databases Pipelines and Workflows lists, Quarantine) uses `useAllowedRoutesByDatabase(rowDatabaseIds)` and decides each row action with `canFor(row.databaseId, method, path)`: one scoped listing per distinct database among the rows, at most `MAX_SCOPED_DATABASES_PER_VIEW` (25) per page view, rows past it answered from the unscoped listing; its `can` (unscoped) stays for page-level actions such as Create. Listings are cached per scope for the SPA session (`MAX_CACHED_SCOPES`, failures not cached). Navigation, global pages and `allowedApiRoutesCache` keep the unscoped listing. `{workflowDatabaseId}` and `{pipelineDatabaseId}` are not scoped (they name the workflow's or pipeline's own database), so Execute Workflow stays on the unscoped answer.

The core pages use the same check: the database list (Create, Edit, Delete Selected), the Users in Roles page (Create Users in Role on POST, Edit on PUT and Delete Selected on DELETE of `/user-roles`; `pages/auth/UserRoles.tsx`), the asset page (Edit, Delete, Upload Files, the metadata editor) and the search page's Search and Asset list views (Create Asset, on a database's page decided for that database and on the all-databases page from the unscoped listing, whose form chooses the database; Delete Selected; and Unarchive Selected, gated on `PUT /database/{databaseId}/assets/{assetId}/unarchiveAsset` as the asset page's Unarchive is: `database-admin` reaches it through `starts_with /database`, `database-user` denies it and `database-readonly` has no `PUT`; `pages/search/SearchPage.tsx` computes the three reasons). The delete dialog both open (`modals/AssetDeleteModal.tsx`) offers its permanent-delete toggle only with `canPermanentlyDelete` (the `deleteAsset` route), and the search list disables Delete Selected for a selection with an archived row without that route, since such a selection can only be permanently deleted. The metadata editor (`metadataV2/MetadataContainer.tsx`) is editable with POST or PUT on the asset metadata route: it offers Add Row only with `canAdd` (POST), and the value and type controls of a stored field, a schema field's Clear and Bulk Edit only with `canEdit` (PUT, the save those use), while a field added in the same edit stays editable; it offers row delete on a stored field only with `canDelete` (DELETE on that route); clearing a schema field (with `canEdit`) and removing a field added in the same edit stay available. With `canDelete` false a bulk-edit CSV import also keeps every stored field the file leaves out, since a `replace_all` that removes stored keys needs the route's DELETE. The file metadata editor (`metadata/FileMetadata.tsx`, both file tabs) also passes `canAdd` and `canEdit` from POST and PUT on `.../metadata/file`. It passes `canDelete` from DELETE on `.../metadata/file`. The asset-link metadata editor (`asset/tabs/components/AssetLinkMetadata.tsx`) passes `canAdd`, `canEdit` and `canDelete` from POST, PUT and DELETE on `/asset-links/{assetLinkId}/metadata`, and is read-only when none is allowed, so a role allowed only DELETE is offered row delete alone; a draft in the upload flow keeps every control. That route has no `{databaseId}` segment, so its listing is the role's and the API decides both linked assets when the change is saved. The database metadata editor is not gated: the `database-user` template grants DELETE on `/database/{databaseId}/metadata` for its own database only, which the listing does not report (see below). A Cloudscape button there is disabled with `disabledReason` from `routeDisabledReason(loading, failed, allowed, deniedReason)` (`permissions/routeDisabledReason.ts`), which also disables it, with "Checking your permissions.", while the check loads. `can()` sees only what the listing reports. An unscoped listing evaluates each `{param}` segment as a placeholder, so a grant written for a concrete value (`starts_with /database/<id>/`, as the `database-user` template grants `PUT`) is not listed there; a scoped listing (below) decides it for the page's database. Do not gate an action on an unscoped check of a route a shipped template grants only that way, or that role loses an action it may perform. `permissions/templateRoleRoutes.testdata.ts` holds the listing for the `database-readonly` and `database-user` templates, and `backend/tests/handlers/auth/test_permission_templates_web_action_routes.py` checks it against the templates. The file details panel (`filemanager/components/FileDetailsPanel.tsx`) offers **Delete preview file** under a file's preview only with DELETE on `/database/{databaseId}/assets/{assetId}/archiveFile` (the delete archives the preview file) and under the asset's preview only with DELETE on `.../deleteAssetPreview`, which the `database-admin` template grants and `database-user` does not; the control is a `link` button, which drops `disabledReason`, so it is hidden rather than greyed, also while the check loads, and a refused delete shows the API's reason in its dialog (#2259). Its **File Operations** menu greys **Rename File** (POST `.../moveFile`), **Move/Copy File** (POST `.../moveFile` or `.../copyFile`; `MoveFilesModal` takes `canMove` and `canCopy` and greys the refused operation) and **Delete File** (DELETE `.../archiveFile` or `.../deleteFile`: like **Delete Folder**, it is offered while either is allowed, and the delete dialog gets `forceDeleteMode` when only the permanent delete is) with `routeDisabledReason`, for one file and for a multi-file selection. **Set Primary Type** is not gated: it calls PUT `.../setPrimaryFile`, which `database-user` grants only for its own database.

The file details panel (`filemanager/components/FileDetailsPanel.tsx`) greys each of these actions on its own route with `routeDisabledReason`: **Create Sub-Folder** (POST `.../createFolder`, in the asset root's and a folder's menu), **Delete Folder** and **Unarchive File** / **Unarchive Files** (POST `.../unarchiveFile`). **Delete Folder** opens the delete dialog, whose archive mode calls DELETE `.../archiveFile` and whose permanent-delete mode calls DELETE `.../deleteFile`: the item is offered while either is allowed, and the dialog gets `forceDeleteMode` when only the permanent delete is. For an archived folder the item needs the permanent-delete route alone (the dialog offers nothing else), as an archived file's delete button does (#2473). The menus stay shown with every item greyed. The Versions view (`asset/versions/AssetVersionManager.tsx`) greys **Create New Version** on POST `.../createVersion`; a refused create shows the API's reason in its dialog, apart from the file-list error and its **Retry**.

`useAllowedRoutes()` also returns `userId`, the user ID the API read the listing for (undefined while it loads and after a failed fetch). Every subscription route acts only for the signed-in user, so the asset page's Subscribe toggle (`components/asset/AssetDetailsPane.tsx`) sends that `userId` as its one subscriber and in its check, never a value from `localStorage`. It asks about the subscription only once the listing has named the user, and it is disabled with a reason when the listing named no user or does not grant the route the toggle would call (`POST /subscriptions` to subscribe, `DELETE /unsubscribe` to unsubscribe). A refused unsubscribe shows an error and the toggle stays **Subscribed**. `pages/Subscription/` has no route and no menu entry; its files and the APIService functions only it calls are unreferenced.

A **navigational surface** is the exception: the execution detail page's Logs tab stays present whatever the permission, and its panel states that logs are not viewable rather than rendering an empty viewer. Removing a tab from a strip makes the capability undiscoverable and reads as though the deployment has no logs at all, whereas an unavailable menu entry simply narrows a list of actions. Gate the panel's contents, not the tab.

**System records** (`isSystem: true` on a pipeline or workflow, `types.ts`) are graded the same way, from the record rather than the route: the Pipelines and Workflows pages show a **System** badge and open them in a **View** page (`PipelineForm`, `WorkflowBuilder`, `TemplateForm`, `TriggersEditor`), where locked fields and steps are disabled and greyed, the pipeline drag handle is locked, a template allows only its config body, web form and tag schema, the trigger editor allows only Enabled, and a save sends only `{enabled}`. View replaces Edit in the actions menu and is open to any role that may read the record, so on a pipeline or workflow View page **Enabled** and **Update**/**Save** follow the record's `PUT` route: a role without it sees them disabled with `routeDisabledReason` ("Your role does not allow changing this pipeline." / "… this workflow."). Every other action the API would refuse stays listed, disabled with its reason from `permissions/systemRecordReasons.ts`: **Archive** in the Pipelines and Workflows menus (`ContextMenu` `disabledReason`), **Create Template** and **Delete** on the Templates board, and **Add** and **Delete** in the trigger list (`DisabledReasonButton`). A run a system feature started (its server `triggerType` starts with `System-`) lists **Rerun** in the executions row menu disabled with `SYSTEM_RECORD_REASONS.rerunSystemRun`, since the rerun route refuses it. The route check runs first: an action the role may not call stays hidden whatever the record. A disabled control with a reason stays focusable (`aria-disabled`, not `disabled`), is announced with its reason (`aria-description`), and shows the reason on hover and focus (`DisabledReasonTooltip`, which opens above the control, stays inside the viewport at any width, and Escape dismisses); choosing it does nothing. This is presentation only; the backend guards in `common/workflows/systemRecords.py` are what enforce it.

**System workflow runs** are hidden by the execution list APIs unless the request carries `includeSystem`. `ExecutionsBoard` (global page, workflow-scoped page and asset Executions tab) keeps the **Show system runs** choice in the URL query (`INCLUDE_SYSTEM_PARAM`, read and written with `useSearchParams`, other query keys preserved), sends it only when the user chose, and otherwise ticks the box from the response's `includeSystem` echo: the server alone decides the default (shown for a list scoped to one system workflow). Rows with `isSystem: true` carry the same **System** badge as system records.

**Busy controls and focus.** A control whose own request is in flight is a `BusyButton` or `BusyInput` (`components/BusyControls.tsx`: `aria-disabled` and the busy look, not `disabled`, which drops keyboard focus to the page body), a dialog whose footer sent the request passes `busy`, a control the answer removes hands focus on (`LoadMoreButton`, `useFocusHandOff`), and a dialog returns focus to the control that opened it as it closes (`Dialog` and `Drawer` do this through `useReturnFocus`; a dialog opened from a row's menu passes `returnFocusTo`, naming the row's actions button or, once the action removed the row, a control the list keeps).

---

### 6.5 Toast Notifications (Orchestration Module)

Every mutation in `features/orchestration/**` and `features/buckets/**` reports through `useToast()`
(`components/ToastProvider.tsx`) — a failure is always visible and a success is always confirmed.

**It renders through the same Cloudscape `Flashbar` the rest of the app notifies with**
(`components/search/SearchNotifications/ToastManager.tsx`), in the same fixed top-right position, with
the same durations (8s error / 5s otherwise) and the same shared `ToastNotification` shape from
`components/search/types`. A pipeline notification is indistinguishable from a search one. This is a
deliberate exception to the module's Cloudscape-free rule (Rule 2): that rule governs _page content_,
whereas the toast layer is a global overlay mounted from `App.tsx`, which already renders Cloudscape
(`TopNavigation`). Tailwind's preflight is disabled, so there is no style bleed either way.

```typescript
import { useToast, toastErrorMessage } from "../components/ToastProvider";

const toast = useToast();
try {
    await archiveMutation.mutateAsync({ databaseId, pipelineId });
    toast.success("Pipeline archived", { description: pipeline.pipelineName });
} catch (err) {
    toast.error("Archive failed", {
        description: `${pipeline.pipelineName}: ${toastErrorMessage(err)}`,
    });
}
```

Rules:

-   **Match the app's message convention**: a short header naming the outcome (`"Archive failed"`,
    `"Pipeline archived"` — mirroring `"Search failed"` / `"Search cleared"`), with the entity name
    and the backend's message in the `description`. Do not put the entity name in the header.
-   **Never leave a mutation's `catch` as `console.error` only.** A silent failure is
    indistinguishable from success.
-   **Never use `alert()`, `confirm()` or `prompt()` anywhere in `web/src`.** A native dialog is a
    blocking modal: report a failure with a toast, and keep an inline message too where it has
    context (a toast raised inside the asset page's full-screen viewer is not on screen). ESLint's
    built-in `no-alert` rule, an error for `web/src/**` in the root `eslint.config.mjs`, reports all
    three; the existing `confirm()` prompts in the orchestration pages carry a line-level
    `eslint-disable-next-line no-alert` comment that gives the reason; they are the only
    exceptions, and no new call is added.
-   **Always confirm success when the surface disappears.** A form that closes or a page that navigates
    away on save gives no other feedback.
-   **Keep an inline message too where it has context** — a dialog-scoped failure, or a validation
    summary next to the offending fields. The toast is additive.
-   **`toastErrorMessage(err)`** normalizes an `Error`, a raw string, or a `{message|error|detail}`
    object into displayable text instead of `[object Object]`.
-   Import Cloudscape from its **subpath** (`@cloudscape-design/components/flashbar`), never the barrel.

What the provider adds over the search hook is lifecycle safety and mutation ergonomics: timers are
cleared on unmount, identical repeats collapse instead of stacking (`notify()` then returns the id of
the toast on screen and starts no second timer, so a caller that dismisses by id still dismisses it),
and the stack is capped at four (a group abort over many executions would otherwise fill the viewport;
the dropped toasts' timers are cleared). Both renderers use z-index 4000, because the module's dialogs
sit at 3001 — a failure raised from inside a modal would otherwise paint underneath it. `useToast()`
outside a provider degrades to a logging no-op rather than throwing.

**Announcement and focus (both renderers).** `ToastViewport` and the search `ToastManager` set
`ariaRole` by type (`alert` for an error, `status` otherwise) and a `dismissLabel`. Cloudscape moves
focus to an `alert` added while other toasts show, so both wrap the `Flashbar` with
`hooks/useToastFocusReturn(ids)`, passing the ids they render. The hook notes the control
focused before focus entered the stack and the id of the focused toast (Cloudscape's `data-itemid`).
In the render where that id leaves `ids` (its timer, a caller's `dismiss`/`dismissAll`, the cap), it
returns focus to the control, also while other toasts stay and while Cloudscape's exit animation keeps
the node on the page; focus the user moved off the stack is left alone. A toast's own close button is
left to Cloudscape, which moves focus to the next toast (with none left, to the page's first `h1`,
which takes focus only if it is focusable); the control is kept, so focus returns to it when that next
toast leaves. A new toast renderer does the same.

The asset page's `StatusMessage` is a Cloudscape `Alert`, which is not a live region, so it wraps the
message in a `LiveRegion` (assertive for an error) and names its close button; a message that asks the
user to act is shown without `autoDismiss`.

---

## 7. Component Patterns

### 7.1 Component Organization

-   **Pages** (`src/pages/`) — thin wrappers composing components, lazy-loaded in routes
-   **Components** (`src/components/`) — organized by domain/feature
-   **Features** (`src/features/orchestration/`) — the pipelines/workflows/executions module, which
    owns its own pages, components, and API layer; its `src/pages/` entries are route shells only
-   **Layout** (`src/layout/`) — Navigation shell components
-   **Common** (`src/common/`) — shared utilities, helpers, labels, and feature-switch constants

### 7.2 Component Template (New Feature Component)

```tsx
/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React, { useState, useEffect, useCallback } from "react";
import { useParams } from "react-router-dom";
import Box from "@cloudscape-design/components/box";
import Button from "@cloudscape-design/components/button";
import Header from "@cloudscape-design/components/header";
import SpaceBetween from "@cloudscape-design/components/space-between";
import Table from "@cloudscape-design/components/table";
import Synonyms from "../../synonyms";

interface MyComponentProps {
    databaseId?: string;
}

const MyComponent: React.FC<MyComponentProps> = ({ databaseId }) => {
    const { databaseId: paramDbId } = useParams();
    const effectiveDbId = databaseId || paramDbId;

    const [loading, setLoading] = useState(true);
    const [items, setItems] = useState<any[]>([]);
    const [error, setError] = useState<string | null>(null);

    const fetchData = useCallback(async () => {
        setLoading(true);
        try {
            const result = await someApiCall({ databaseId: effectiveDbId });
            if (result === false || result[0] === false) {
                setError(result ? result[1] : "Failed to load data");
                return;
            }
            setItems(result[1] || result);
        } catch (err: any) {
            setError(err?.message || "Unknown error");
        } finally {
            setLoading(false);
        }
    }, [effectiveDbId]);

    useEffect(() => {
        fetchData();
    }, [fetchData]);

    return (
        <SpaceBetween size="l">
            <Header variant="h1">{Synonyms.Assets}</Header>
            <Table
                loading={loading}
                items={items}
                columnDefinitions={[]}
                empty={
                    <Box textAlign="center" color="inherit">
                        <b>No items</b>
                    </Box>
                }
            />
        </SpaceBetween>
    );
};

export default MyComponent;
```

### 7.3 Page Template (New Page Wrapper)

Every top-level page (a route in `src/routes.tsx`, `src/addons/addonRoutes.tsx` or `src/custom/customRoutes.tsx`) sets its own outer padding and heading. The `AppLayout` in `routes.tsx` runs with `disableContentPaddings` while the side navigation is open, so a page whose root is a bare `Table` or `Container` sits flush against the navigation and the header. A page opens with one of two page shells:

-   **Cloudscape pages:** the root is `<Box padding={{ top: "m", horizontal: "l" }}>`; inside it, the page `h1` in a `TextContent` in its own `Grid` row, then the content (a `variant="container"` `Table` or a `Container`) in the next `Grid` row, then `<div style={{ paddingBottom: "20px" }} />`. References: `src/pages/auth/ApiKeys.tsx` (a list opened from the profile menu, with search, refresh and Load more), `src/pages/ListPageNoDatabase.tsx` (Roles, Constraints, Tags) and `src/pages/ZipDownloadsPage.tsx`. A page that opens with a breadcrumb uses a smaller top (`"s"`, or `"xs"` as on the asset page) and keeps `horizontal: "l"`.
-   **Tailwind pages (orchestration module, `features/buckets/`, add-ons):** the root element carries `className="orchestration-root orchestration-page ..."` (`src/styles/tailwind.css`, matched to the Cloudscape shell). Reference: `src/features/orchestration/pipelines/PipelinesPage.tsx`.

The page also calls `usePageTitle`. A feature component that renders both as a page and inside an asset tab (such as `ZipDownloadsTable`) has no outer padding of its own; the page adds the shell around it. A list table searches like the other VAMS tables: a Cloudscape `TextFilter` in the table's `filter` slot with the refresh icon button beside it, not in the header actions (`ApiKeys.tsx`, `components/list/TableList.tsx`).

**Table filter row:** a table's filter row has the search on the left, the refresh icon button right beside the search, and any view toggle or select (a `Toggle`, `SegmentedControl` or `Select` that changes which rows are listed, such as "Show archived" or "My jobs / Show all users") right-aligned. Put the search and refresh in the table's `filter` slot inside `<SpaceBetween direction="horizontal" size="xs">`, and the toggles in the table's `pagination` slot (in the same `SpaceBetween` when there are several, followed by the `Pagination` when the table has one). Cloudscape draws that slot in the right-aligned group of the filter row. Do not put toggles in the `filter` slot or the header actions, and do not build the row with hand-rolled flex styles. A toggle that depends on a permission renders only when the API's route listing allows its route. References: `src/components/asset/versions/components/AssetVersionList.tsx` (the Versions tab: search and refresh left, "Show archived" right) and `src/components/zipDownloads/ZipDownloadsTable.tsx` (the Processed Download Queue tab: search and refresh left, "My jobs / Show all users" right).

**Table width:** a table fits its container at 1280 px without sideways scrolling. Give no column a `minWidth` to stop wrapping; keep a status on one line with `<StatusIndicator wrapText={false}>`, let names and IDs with no spaces break anywhere (`overflowWrap: "anywhere"`), and put several row actions in icon buttons (`variant="icon"` with an `ariaLabel`, which Cloudscape also shows as the tooltip). `inline-link` and `link` buttons drop `disabledReason`, so do not use them for an action that can be greyed with a reason. Reference: `components/zipDownloads/ZipDownloadsTable.tsx` (#1125 D30).

`src/pages/pageShell.test.ts` reads every routed page and the local modules it imports directly, and fails when none of them opens with a shell. Its `EXEMPT` map lists the pages with a layout of their own, each with its reason (the landing page); a list page never belongs there.

```tsx
/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import Box from "@cloudscape-design/components/box";
import Grid from "@cloudscape-design/components/grid";
import TextContent from "@cloudscape-design/components/text-content";
import MyComponent from "../components/myfeature/MyComponent";
import { usePageTitle } from "../hooks/usePageTitle";

const MyPage: React.FC = () => {
    usePageTitle("My Feature");
    return (
        <Box padding={{ top: "m", horizontal: "l" }}>
            <Grid gridDefinition={[{ colspan: 12 }]}>
                <div>
                    <TextContent>
                        <h1>My Feature</h1>
                    </TextContent>
                </div>
            </Grid>
            <Grid gridDefinition={[{ colspan: 12 }]}>
                <MyComponent />
            </Grid>
            <div style={{ paddingBottom: "20px" }} />
        </Box>
    );
};

export default MyPage;
```

### 7.4 Adding a New Route

1. Create the page component in `src/pages/`
2. Add the lazy import in `src/routes.tsx`
3. Add the route entry to `routeTable` array

```typescript
// In routes.tsx:
const MyPage = lazyWithRetry(() => import("./pages/MyPage"));

// In routeTable array:
{
    path: "/myfeature",
    Page: MyPage,
    active: "#/myfeature/",
},
{
    path: "/databases/:databaseId/myfeature",
    Page: MyPage,
    active: "#/myfeature/",
},
```

The route is automatically permission-filtered via `webRoutes()` API call. The backend must also allow the route.

### 7.5 Adding Pages in a Fork

An add-on is optional, upstream-maintained code enabled by configuration: it either integrates VAMS with an external solution deployed and run separately (Garnet Framework, Physna), supplying the VAMS-side components, or is a stand-alone non-core component that VAMS deploys in full when enabled (the licensed VNTANA and VEERUM viewers). Custom is fork code, which upstream ships empty. Upstream functionality goes in the add-on lane when it integrates an external solution, depends on an AWS service outside the tier-1 set, or implements a use-case lens for an industry; viewers and pipelines keep their own lanes, and a fork uses the custom lane. The tier-1 services, the exemptions and the toggle rule: root `CLAUDE.md` "Core, add-on and custom". Definition and current add-ons: `documentation/docusaurus-site/docs/developer/addons-overview.md`.

A fork adds pages without editing `routes.tsx` or `layout/navigationRegistry.ts`: both splice in fork-owned files under `src/custom/`, which upstream ships empty and never edits. The add-on lane sits between core and custom: `src/addons/addonRoutes.tsx` (`addonRouteTable`) and `src/addons/addonNavigation.ts` (`addonNavMainSections` for the main menu, placed after "Orchestrate & Automate"; `addonNavAdminSections` for the admin area, placed after the core "Admin - ..." sections), upstream-owned, hold an add-on's pages, and `src/addons/addonFeatures.ts` (`addonFeaturesEnabled`) names the add-ons' feature switches. An add-on route carries its add-on's switches in `featuresEnabledRestriction`, as its navigation entries do (see 7.6): without them `routeTableFor()` (`routes.tsx`) leaves it out, so its URL reaches the not-found panel, the web-route check is not sent it, and the Create Constraint editor does not offer it (`src/addons/addonFeatureRoutes.test.tsx`). `AppRoutes` runs the web-route check again when the switches change (they can land after the first check) and on Retry, and uses only the latest check's answer: an earlier check that answers or fails after it is ignored, and a successful latest check clears the could-not-check panel. The merge order is core, add-on, custom for the route table and, within each placement, for the navigation (`src/addons/addonLanes.test.tsx`), with the fork's entries after every core and add-on entry, so a path that repeats a core path never replaces the core page. The page goes in `src/custom/pages/`, its route in `customRouteTable` (`src/custom/customRoutes.tsx`, same `RouteOption` shape and `lazyWithRetry` rule), its navigation entry in `customNavSections` (`src/custom/customNavigation.ts`; side navigation by default, or `placement: "profile"` for the top-bar profile menu, see 7.6), its API calls in `src/custom/services/`, and its feature-switch names in `src/custom/customFeatures.ts`. Custom routes and nav links pass through the same `checkWebRoutesAllowed` filter as core ones. Paths under `/custom/` are recommended, not enforced. Full walkthrough: `documentation/docusaurus-site/docs/developer/customizing-vams.md`.

### 7.6 Navigation Placement

Every page link is declared in one registry, `src/layout/navigationRegistry.ts`, which `allNavEntries()` composes from the core entries (`coreNavEntries()`, a function because `window.DISABLE_COGNITO` is read at runtime), the two add-on lists and `customNavSections`. A top-level entry's optional `placement` decides where it renders: `side` (the default) in the side navigation (`layout/Navigation.tsx`), `profile` in the top-bar profile menu (`layout/useProfileMenuItems.ts`, rendered by `App.tsx` before Sign out, which is always last). The side navigation runs core main menu, `addonNavMainSections`, divider, core admin sections, `addonNavAdminSections`, then the fork's entries; the profile menu runs the core profile entries, then the add-on entries of both lists, then the fork's. A profile entry is a `link` or a `section` of links (a menu group headed by its `text`); other shapes are skipped with a console warning. Any entry may carry `featuresEnabledRestriction: string[]`, the deployment's feature switches (`useFeaturesEnabled()`) that must all be on: an entry whose switches are off is dropped and its route is not checked, and both placements check again when the switches arrive after mount (only the latest check's answer is used). `entriesFor(placement, enabledFeatures)` returns one placement in registry order and strips the registry-only fields (`placement`, `requiresApiRoute`, `featuresEnabledRestriction`) before Cloudscape sees them.

Both placements use the same `checkWebRoutesAllowed` check and share its one batched `auth/routes` call. They fail closed: the profile menu lists no page links while the check is loading or after it failed (it retries on the next `hashchange`, as the top bar sits outside the HashRouter and has no Retry), and Sign out always works. The page the user is on is shown as current: Cloudscape's public menu items have no current-page state or `aria-current`, so `toMenuItems(entries, currentHash)` keeps every page a link and gives the current one a `labelTag` of "Current page" and an accessible name ending ", current page" (not a checkbox item, which would be announced as a checked toggle). `isCurrentPage(href, hash)` matches the route path (`normaliseHref`, so a trailing slash does not matter) and every query parameter the entry's href sets, so `#/auth/api-keys/?mode=user` is current on the user view of the API keys page and not on its admin view; `pages/auth/ApiKeys.tsx` keeps `?mode=` on the view it resolved. The hook re-renders on every `hashchange`, so the mark follows navigation. It applies to every `placement: "profile"` entry (core, add-on and custom lanes). When the side navigation has no page beyond Home but profile pages are allowed, it says the pages are in the profile menu instead of "No Access". A link may also set `requiresApiRoute: { method, path }`: it is then shown only when the cached API allowed-routes listing (`isApiRouteAllowed`) allows that route, and hidden while the listing is unknown or failed. The auth flow fetches that listing on every load and renews it at half its TTL, and `cacheAllowedApiRoutes` (`FedAuth/allowedApiRoutesCache.ts`) dispatches `ALLOWED_API_ROUTES_CACHED_EVENT`, on which both placements render again, so such a link appears as soon as the listing lands. It is advisory; the API still enforces every call. Core uses it for Admin - Auth's "API Keys (all users)" (`#/auth/api-keys/?mode=admin`, needs `GET /auth/api-keys`), while the profile menu's "API Key Management" opens `?mode=user`; `pages/auth/ApiKeys.tsx` treats `?mode=` as a preference validated against the modes the listing allowed, so a URL never opens admin mode for a role the listing does not allow. `normaliseHref` drops a `?query` before the route check. A route's `active` href is static, so a page serving several views may override the highlighted side link with `useActiveNavHref(href)` (`layout/activeNavHref.tsx`; `null` keeps the route's value, `""` highlights nothing, cleared on unmount); `ApiKeys.tsx` passes the Admin - Auth href only when its resolved mode is admin.

### 7.7 List Toolbar: Search, Refresh and Filters

Every list page lays out the toolbar it passes as the Cloudscape Table's `filter` the same way: **the search field on the left with the refresh button right next to it, and the filter drop-downs aligned to the right of the table.** When the filters do not fit beside the search (on a narrow screen, or a page with many filters such as the compliance Audit Log), they wrap onto a line of their own and stay aligned to the right. The refresh is an icon button whose `ariaLabel` names what it reloads; it sits in the toolbar, not in the header actions, and a list without a search keeps it at the toolbar's left.

`components/list/TableList.tsx` lays out its own filter slot this way. A page with its own `Table` uses `components/list/ListToolbar.tsx`, which has the same layout and keeps a wrapped filter line at the right:

```tsx
<Table
    filter={
        <ListToolbar
            search={<TextFilterInput value={filters.text} onCommit={...} ariaLabel="Search ..." />}
            onRefresh={loadData}
            refreshing={loading}
            refreshLabel={`Refresh quarantined ${Synonyms.assets}`}
            filters={<DatabaseFilter value={filters.databaseId} onChange={...} />}
        />
    }
    items={sortedItems}
    {...sortingProps}
/>
```

**Column sorting.** A column that offers sorting must sort. Wire `sortingColumn`, `sortingDescending` and `onSortingChange` with `components/list/tableSorting.ts`, or remove the column's `sortingField`. Keep the `sortingField` (the table matches the sorted column by it) and give the column a `sortingComparator` from the same module, so a date sorts by its value (`byDate`), a status by the label it shows (`byText` over the label) and text with case ignored and its numbers by value (`byText`).

-   **A list the server pages** (token paging) sorts the page shown with `useSortedItems`. While more than one page exists, the table header's description says `PAGE_SORTING_NOTE` ("Column sorting applies to the page shown."). An order across the whole list is a server-side filter (the database compliance overview's **Sort by**), not a column header. Choosing such an order clears the column-header sort (`clearSorting` from `useSortedItems`), so the rows follow the order just chosen.
-   **A list the API returns whole** is filtered, sorted and paged in the browser with `useBrowserPagedItems` (15 rows to a page, as `TableList` pages), so its filters and sorting cover the whole list. Call `toFirstPage()` when a filter changes.

### 7.8 The Upload Control and the Upload Path Rule

The Create Asset wizard (`pages/AssetUpload/AssetUpload.tsx`, `AssetFileInfo`) and the Add Files page (`pages/AssetUpload/ModifyAssetsUploads.tsx`) share one upload control, `components/form/DragDropFileUpload.tsx`: **Add files** (a plain multi-file input), **Add folder** (a `webkitdirectory` input in every browser; `showDirectoryPicker` is only an enhancement and falls back to the input on any error other than a cancel) and one drop zone for files and folders together. Its contract is `onAdd(roots: UploadRoot[])`: it reports what the user added, never asset paths.

Every asset path comes from `components/form/uploadPaths.ts`. A page stores the roots (Create Asset in the wizard state, `UploadRoots` and `folderNameMode`, so they survive step changes) and derives the files with `planUploadPaths(roots, { flow, destination, folderNameMode })` over the whole selection each time, then maps them onto `FileUploadTableItem`s with `plannedToUploadItems` (`pages/AssetUpload/uploadSelection.ts`) right before the upload workflow. The rule (#1462, #1471): on Create Asset a single folder added on its own drops its name; on Add Files a single folder keeps it; either flow's single folder can be switched with the override; every other selection keeps every folder's name; loose files keep their file name; the destination (`normalizeDestination`, `/` or `/a/b/`) is joined with one slash. Duplicate final paths are errors on every affected row and block the upload; never skip or dedupe them. Pass the database's `restrictFileUploadsToExtensions` in the context: files it refuses, and preview files without a preview image extension, become row errors by the same rule as `validateFiles` (`extensionViolation`), so they count in the preview's errors, its Errors view and the blocking reason; do not add a separate invalid-files alert. Do not build, prefix or re-derive upload paths in a page, and do not add a second picker: extend the root builders in `uploadPaths.ts` so every way of adding items gives identical roots.

`components/form/UploadPreview.tsx` shows the preview (final path, size, status, counters, filters, removal), the single-folder override, the folder-rule info line and the hint for loose files in a referencing format (`referencingFileExtensions` / `referencingFileNames` in `common/constants/fileFormats.ts`). Add Files keeps its destination in `?folder=` and marks files at existing or archived paths from the list-files API (`fetchExistingPaths`, prefix-scoped, capped at 10,000 keys). That mark is advisory: a refusal or failure shows "Could not check all existing files" and marks nothing, and the API still enforces the upload.

---

## 8. Viewer Plugin System

The 3D/media viewer system is a plugin-based architecture under `src/visualizerPlugin/`:

-   **PluginRegistry** singleton at `visualizerPlugin/core/PluginRegistry.ts` manages all viewers
-   **Extension mapping** and per-viewer metadata (name, priority, category, `enabled`, `featuresEnabledRestriction`) live in `visualizerPlugin/config/viewerConfig.json` (core), `addonViewerConfig.json` (add-on viewers, and the licensed VNTANA and VEERUM viewers, which ship disabled) and `customViewerConfig.json` (fork extension point), merged by `core/viewerSources.ts` in that order
-   **`viewers/manifest.ts`** exposes componentPath -> import paths so Vite can statically analyze dynamic imports; `viewers/addonManifest.ts` and `viewers/custom/customManifest.ts` do the same for add-on and fork viewers
-   Some viewers require the `ALLOWUNSAFEEVAL` feature flag (Needle USD, SuperSplat Editor, ThatOpen IFC BIM, Robotics Data Viewer, Online 3D Viewer .3dm files, Three.js CAD formats, and an add-on viewer that sets it); the SuperSplat Editor and the Robotics Data Viewer are iframe-embedded under `public/viewers/supersplat/` and `public/viewers/robotics/`
-   Per-viewer install steps live in `web/customInstalls/` and run via the `postinstall` chain in `web/package.json`, which ends with the fork-owned `customInstalls/custom/customInstall.js`

For the current viewer catalog, plugin config field reference, and the step-by-step "adding a new viewer plugin" walkthrough, see `web/src/visualizerPlugin/CLAUDE.md` (auto-loaded when editing viewer-plugin code).

### 8.1 Search Provider Registry

The search page is a set of **search provider** views under `src/searchPlugin/`, built the same way as the viewer plugins: a JSON catalog (`config/searchProviderConfig.json`), a manifest (`providers/manifest.ts`) so Vite sees every provider chunk, a singleton `core/SearchProviderRegistry.ts` (lazy `import.meta.glob` loading; availability read from `appCache` config), a pure `core/providerAvailability.ts` Jest can import, `core/useSearchProvidersReady.ts`, and `components/SearchTabsHost.tsx`. The host renders the page title row, then the active provider's body, loaded through `lazyWithRetry` like a route page. The title row holds the one h1 ("Assets and Files", or "Assets for <databaseId>" on a database route, in the deployment's asset synonym; `searchPageTitle`) and, when more than one provider is available, the view switch on its right: a Cloudscape `SegmentedControl` labelled `Page view` (Cloudscape shows it as a select below 688 px). The active view is the `?tab=` hash query, written with `replace`; an unknown or absent value selects the default view. Only the active body is mounted, and it receives `databaseId`, `isActive`, `assetActionDisabledReasons` and `titleSlots`. A body renders no page heading of its own: it portals its title-row content into `titleSlots.info` (beside the h1, the Search view's result count) and `titleSlots.actions` (before the switch, **Clear all filters**), and the asset list passes `hidePageHeading` to `ListPage`. The switch sits outside the body, so the control the user pressed stays mounted and keeps focus across a switch. Availability is `{ "always": true }` or `{ "anyOf": [ { "featureEnabled": X } | { "featureDisabled": X } ] }` over `featuresEnabled`; the lowest priority number is the default view. There is no runtime registration API and no add-on or fork lane for providers: adding a provider is a source change in the three places `manifest.ts` lists, plus a row here. The catalog holds the core providers only, so the switch is always a segmented control.

| ID               | Name       | Priority | Availability                                |
| ---------------- | ---------- | -------- | ------------------------------------------- |
| `asset-list`     | Asset list | 100      | always                                      |
| `unified-search` | Search     | 10       | VECTORSEARCH enabled or NOOPENSEARCH absent |

`config/searchProviderConfig.test.ts` fails when this table and the catalog disagree. The Search provider offers a `Keyword | Natural language` mode toggle when both engines are enabled, a reduced filter sidebar (database, file type, archived, **Search inside files**) when `NOOPENSEARCH` is present, and relevance as a percentage with a modality popover on natural-language hits. A finished search's count is not toasted (the toast stack sits over the title row's controls): `ModernSearchContainer` puts `Found N results` in a hidden Cloudscape `LiveRegion` for screen readers, and toasts only failures, **Search cleared** and row-action confirmations. The rare natural-language warnings show in a dismissible **Search notice** Alert above the results, derived from the answer on screen, and the live region reads their text after the count; `truncated:window` and `segments:window_full` raise no notice and are stated under the results instead. A keyword answer shows only its own codes there (`KEYWORD_WARNING_CODES`: `truncated:time`, a page the search time bound cut short, #1590). Pipeline, workflow, and trigger records with `isSystem: true` show a **System** badge and open read-only except for their `enabled` switches and template `configBody`/`tagSchema`.

The Search view's answers follow these rules (`ModernSearchContainer.tsx`):

-   **Newest search wins.** Each search takes the next number (`latestSearchRef`, through `startSearch`), and only the newest applies its answer, its error and the end of the loading state, so a page change, refresh or auto-refresh still running never replaces a newer answer. **Clear all filters** takes a number too and clears `answeredMode`, so no count shows until the reloaded list answers. Pass the number to `runSearch`; do not call the search API from a view.
-   **Clear all filters only for a change from the defaults.** `hasActiveFilters({ databaseLocked })` asks `hasUserSearchCriteria` (`hooks/useSearchState.tsx`): a query, a metadata filter row, or a filter that narrows or changes the search. The record type, the result explanation preference and a database route's locked database never count, and **Keyword Search Scope** and **Search inside files** count only once cleared. `clearSearch(["str_databaseid"])` keeps the locked database.
-   **One result and one dispatch for every view.** The table and the Map view both get `displayedResult` and `handleListDispatch`, so in natural-language mode both page through the answer held in the browser and a page change runs no search; the map's paginator sizes itself from `getPagedResultCount`.
-   **The Map view scopes by request.** A keyword search on the map adds `HAS_LOCATION_FILTER` (`_exists_:geo_MD_location`, `hooks/searchRequestBuilders.ts`) through `executeSearch`'s `requireLocation` option. It never adds metadata filter rows or changes the metadata mode or operator, and entering or leaving the map runs the keyword search again from page 1; in natural-language mode a view switch runs no search. A natural-language asset hit's `MD_` holds only its asset's location keys (`hasLocationOnlyMetadata`, `utils/recordType.ts`), so neither the map popup nor the Metadata column lists them as metadata. Without OpenSearch (`NOOPENSEARCH` with `VECTORSEARCH`) natural-language search still answers each hit with its location (`location:unavailable` warning when a read fails), so the Map view is offered there whenever `LOCATIONSERVICES` is on and a search can run (`searchAvailable`); the reduced sidebar still hides `GeoFilterPanel`, because `geoSearch` is OpenSearch-only.
-   **A 503 is a failed search, not a feature-off state.** `POST /search/nlp` answers 503 when OpenSearch cannot apply a metadata, tag or location filter, when Amazon Bedrock or Amazon DynamoDB is throttled or times out, or while the vector index is built, and `POST /search` when OpenSearch is enabled but unreachable. The page reports each as a **Search failed** toast with the API's message and keeps its controls; `opensearch:enrichment_failed` (sent only for a request with no such filter) is a Search notice.
-   **A failed search with no answer on screen says so in the page (#1763).** When the newest search fails (any refusal, an API Gateway 504 timeout, a network failure) and the page holds no answer for the mode on screen (the first search of a page load, or the first in a mode), `ModernSearchContainer` shows a **Search did not finish** error alert above the results (`SEARCH_FAILED_NOTICE_HEADER` / `SEARCH_FAILED_NOTICE`, `data-testid="search-failed-notice"`) besides the toast, which closes after 8 s, and `SearchPageListView` (`state.searchFailed`) shows "No results to show" instead of "Loading.." or "No matches". An answer already on screen stays, with the toast only; the next search clears the alert.
-   **Controls only in the mode that uses them.** **Keyword Search Scope** (`includeMetadataInKeywordSearch`) and **Show result explanation** (`showResultExplanation`) are not rendered in natural-language mode, which never sends them.
-   **Filter panels.** The Database multiselect reads its selection through `selectedValues` (`hooks/searchRequestBuilders.ts`), because a database route locks the filter with `value` only, and the locked control names that database (`SearchLayout/lockedDatabase.ts`). Facet counts carry `+` when the count beside them is a minimum (`nlpCountsAreMinimums` in natural-language mode, `isTotalLowerBound` for a keyword answer). In a filtered search the type and tag lists keep the values of the last unfiltered search but show the current answer's counts, and none for a value it has no bucket for. A facet whose `sum_other_doc_count` is above 0 is cut (`isFacetCut`, `SearchLayout/BasicFiltersPanel.tsx`): the Database filter shows no count for a database without a bucket, and a type or tag list built from a cut facet (the answer's, or the cached unfiltered search's) shows `facetCutNote` under it.
-   **Breadcrumb.** `pages/search/SearchPage.tsx` ends the trail with `searchPageTitle(databaseId)` and adds only **Databases** before it on a database route; no step links to the page itself.
-   **"About this count".** The table header opens it from a Cloudscape `Button variant="inline-icon" iconName="status-info"` named "About this count", so the keyboard reaches and opens it.

---

## 9. Configuration System

### 9.1 Static Configuration

`src/config.ts` defines the `VAMSConfig` interface:

```typescript
interface VAMSConfig {
    APP_TITLE: string; // Display title
    CUSTOMER_LOGO?: string; // Optional custom logo URL
    DEV_API_ENDPOINT: string; // API endpoint (empty string = same origin)
}
```

### 9.2 Runtime Configuration

Configuration is loaded at startup in this order:

1. `GET /api/amplify-config` --> Cached in appCache, configures Amplify v6
2. `GET /secure-config` --> Additional config requiring auth
3. Both are stored in `appCache.setItem("config", ...)` for runtime access

When the cached config has no `featuresEnabled` (every sign-out clears it), `Auth.tsx` renders the deployment banner (`<GlobalHeader />`) and `<LoadingScreen />` instead of the app until secure-config has applied the feature switches, has given up after its last attempt, or has run past `SECURE_CONFIG_HOLD_MAX_MS` (10 seconds), because pages and the viewer registry read the switches once, when they mount.

**Note:** `appCache` (from `src/services/appCache.ts`) replaces Amplify Cache:

```typescript
import { appCache } from "../services/appCache";
const config = appCache.getItem("config");
```

### 9.3 Feature Flags

Feature flags are stored in `config.featuresEnabled` (array of strings):

```typescript
const config = appCache.getItem("config");
if (config?.featuresEnabled?.includes("LOCATIONSERVICES")) {
    // Enable map features
}
```

A surface that stays mounted across a login (the side navigation) or that gates whole pages reads the
flags through `useFeaturesEnabled()` from `context/RuntimeConfigContext.ts` instead: the cached config
carries no `featuresEnabled` until the secure config lands after the first login, and only the context
re-renders a mounted consumer when it does.

Any side-navigation entry (a section, link or group in the core, add-on or custom lists) may carry
`featuresEnabledRestriction: string[]`, the field name and all-of meaning the viewer config uses:
`layout/Navigation.tsx` drops the entry until every listed switch is enabled, re-runs the web-route
check when the switches arrive, and strips the field before the items reach `SideNavigation`. An
add-on's switch names live in `addons/addonFeatures.ts` (`addonFeaturesEnabled`), each one declared in
`infra/common/addonAppFeatures.ts` (`addons/addonFeatures.test.ts`); a fork's live in
`custom/customFeatures.ts`.

Known feature flags:

-   `LOCATIONSERVICES` -- Map/geospatial features
-   `NOOPENSEARCH` -- Disable OpenSearch-dependent features
-   `ALLOWUNSAFEEVAL` -- Required for Needle USD, SuperSplat Editor, ThatOpen IFC BIM, Robotics Data Viewer, Online 3D Viewer .3dm files, an add-on viewer that sets it, and Three.js CAD formats (WASM loaders use eval). The Three.js viewer opens USD (.usd/.usda/.usdc/.usdz) without it; with it, Needle and Three.js both match USD and the user picks, unless the Miris Spatial Streaming add-on is on, whose viewer matches USD at priority 0 and opens it automatically (`autoSelect`).
-   Three.js referenced files (textures, `.mtl`, USD layers) are fetched only through `ThreeJSViewerPlugin/utils/assetDependencyResolver.ts` (path rules, limits, URL modifier with placeholder); see "Three.js Referenced Files" in `web/src/visualizerPlugin/CLAUDE.md`.
-   `VECTORSEARCH` -- Natural-language (vector) search: enables the NLP mode of the search page's Search view and `POST /search/nlp`; with `NOOPENSEARCH` also present the view runs in its reduced (NLP-only) form. The Executions board offers its `System-Reindex` trigger filter only with it (only the vector reindexer starts such runs)
-   Add-on flags (`addons/addonFeatures.ts`) are described in each add-on module's own `CLAUDE.md`
-   `AUDITLOGSEARCH` -- Audit Log Search (`app.auditLogging.search.enabled`, default on, off in the EU Sovereign template). Read through `isAuditLogSearchEnabled()` (`components/auditLogs/auditSearchEnabled.ts`); without it the nav entry and the Compliance cross-link are hidden and a direct URL shows a short 'not enabled' state. See 'Audit Log Search' below
-   `RUNTIMEBUCKETS` -- Run-time bucket registration (`app.assetBuckets.runtimeRegistration.enabled`, default off). The Bucket Management page and its nav link exist without it and list buckets read-only; the page's actions carry `featuresEnabledRestriction: [RUNTIMEBUCKETS]`. See 'Bucket Management' below
-   `ZIPDOWNLOADS` -- Download as Zip (`app.pipelines.useZipDownloads.enabled`). Read through `isZipDownloadsEnabled()` (`components/zipDownloads/zipDownloads.ts`). Without it the file manager's Export menus have no **Download as Zip**, the asset page has no **Processed Download Queue** tab and the profile menu no **Processed Download Queue** link (the `navigationRegistry.ts` profile entry carries `featuresEnabledRestriction: [ZIPDOWNLOADS]` and takes its text from `DOWNLOAD_QUEUE_PAGE_TITLE`); `#/zipdownloads` states the feature is off, and the Executions board offers no `System-ZipDownload` trigger filter (only Download as Zip starts such runs). With it, the Export entry is still hidden when the asset is not distributable or archived (`transfersUnavailable`) and greyed with its reason when `useAllowedRoutes().can("POST", "/database/{databaseId}/assets/{assetId}/download/zip")` says no; Download, Cancel and Delete in the table are icon buttons (`variant="icon"`, named by `ariaLabel`, which is also their tooltip; the compact form that keeps `disabledReason`) greyed the same way from the URL and DELETE routes. No table column has a `minWidth`; long names and IDs break anywhere (`overflowWrap: anywhere`), so the table fits its container at 1280 px (#1125 D28, D30). A mixed file-and-folder selection, which has no other Export action, gets an Export menu with only this entry. Jobs belong to the signed-in user (the API keys them on the token), so no ownership rule lives in the client. The user-facing names (`DOWNLOAD_QUEUE_PAGE_TITLE` "Processed Download Queue", `DOWNLOAD_QUEUE_TAB_LABEL` "Processed Download Queue") do not say "zip", so other kinds of download job can join the queue later; the `#/zipdownloads` route, the `zipDownloads` tab id, the API routes and the CLI and MCP names keep `zip`. Both lists search the rows already loaded (`filterZipJobs`: asset ID, asset name, request ID, archive name) with the refresh button beside the search; the API pages the list, so **Load more** adds older jobs, which the search then covers. The asset tab offers **Show all users** (a `SegmentedControl` right-aligned in the table's filter row through the `pagination` slot, default **My jobs**) only when `useAllowedRoutes().can("GET", ZIP_ROUTES.allUsers)` allows the all-users route; that view lists `fetchAssetZipDownloadsAllUsers` and shows **Download** and **Cancel**/**Delete** only from the row flags the API returns (`canDownload`, `canRemove`), never from a role or ownership rule in the client. The My jobs views (the asset tab's default and the **Processed Download Queue** page) get the same flags on their rows: a finished job with `canDownload: false` (a quarantined asset) offers no **Download**, and `canRemove: false` greys **Cancel**/**Delete**; the role's route decisions still gate the controls, and a response without the flags is read as before (#1125 D37). A created job's success message links to the asset's own **Processed Download Queue** tab: `assetDownloadQueueLink()` sets the asset page's `?tab=zipDownloads` query (`ASSET_TAB_QUERY_PARAM`) and keeps its other parameters, and `ViewAsset` hands `?tab=` to `TabbedContainer` (`requestedTabId`), which switches tabs in place without remounting and reports a tab the user picks back to the query (`onTabChange`; File Manager drops it).
-   Additional flags may exist in deployed configurations

### 9.4 Synonyms (Display Name Customization)

`src/synonyms.tsx` defines configurable display names for core entity types. **All user-visible text** containing "Asset", "Database", or "Comment" (Comments tab only) must use Synonyms instead of hardcoded strings.

Available synonyms: `Asset/Assets/asset/assets`, `Database/Databases/database/databases`, `Comment/Comments/comment/comments`.

```typescript
import Synonyms from "../../synonyms";

// Headers, labels, placeholders, error messages — use Synonyms
<Header>{Synonyms.Assets}</Header>
<FormField label={`${Synonyms.Asset} Name`}>
placeholder={`Search ${Synonyms.assets} and files...`}
setError(`${Synonyms.Asset} not found`);
```

**Critical rules:**

-   **Use Synonyms for**: headers, labels, descriptions, placeholders, alt text, error messages, success messages, button text, modal titles, empty state text — any text the user sees.
-   **Do NOT use Synonyms for**: API request body values (`entityName: "Asset"`), variable names, property names, type names, route paths, CSS classes, or `console.log` messages. API payloads must remain hardcoded.
-   **Comment synonyms** apply only to the Comments tab feature. The word "Comment" on version records (version comment fields, labels) should remain hardcoded.
-   **Match casing**: Use `Synonyms.Asset` for title case, `Synonyms.asset` for lowercase.

---

## 10. Styling

### 10.1 Style Approaches (in order of preference)

1. **Cloudscape component props** -- Use Cloudscape's built-in styling props first
2. **SCSS** -- Global styles in `src/styles/`, uses 7-1 SCSS architecture
3. **CSS Modules** -- Scoped styles (e.g., `loginbox.module.css`)
4. **Inline styles** -- Acceptable for simple one-off styles

### 10.2 SCSS Structure

```
src/styles/
  index.scss          # Main entry, imports all partials
  abstracts/          # Variables, mixins, functions
  base/               # Reset, typography, base styles
  components/         # Component-specific SCSS
  layout/             # Layout-level styles
  pages/              # Page-specific styles
  utilities/          # Utility classes
  *.scss              # Page-specific top-level files
```

### 10.3 Theming System

VAMS supports dark/light theme modes (default: dark):

-   **`src/styles/theme.css`** -- CSS custom properties for theme-aware colors (`.awsui-dark-mode` class on `body` triggers dark mode values)
-   **`useThemeSettings` hook** -- Manages theme preference (dark/light only, no System/Density), persisted to localStorage
-   **Settings dropdown** in TopNavigation allows users to switch between Light and Dark themes
-   **Login page** includes a TopNavigation with theme toggle via the `LoginHeader` component in `Auth.tsx`
-   Cloudscape's `applyMode()` is used to toggle Cloudscape's own dark mode
-   Amplify Authenticator dark mode CSS overrides in `loginbox.module.css`
-   Jodit editor dark mode CSS overrides in `Comments.css`
-   ReactFlow workflow editor dark mode in `theme.css`

When adding new styles, use CSS custom properties from `theme.css` or Cloudscape design tokens to ensure dark mode compatibility.

### 10.4 Style Rules

```scss
// CORRECT -- use Cloudscape design tokens when possible
@use "@cloudscape-design/design-tokens" as awsui;

.my-container {
    padding: awsui.$space-l;
    color: awsui.$color-text-body-default;
}

// INCORRECT — hardcoded colors/spacing that Cloudscape provides
.my-container {
    padding: 20px;
    color: #16191f;
}
```

### 10.5 A Resizable Table Column's Width Is Seeded Once

With `resizableColumns`, Cloudscape stores column widths in state and seeds each column **once** — on
the render in which that column id first becomes visible. Its follow-up effect only seeds ids missing
from both the stored widths and the previous visible list, so once an id has been rendered with one
declared `width`, later changes to that declaration are **silently ignored**. The header keeps the
first-seeded width, and the first resize drag makes it jump to the value you expected.

Raising `width` in `columnDefinitions` therefore appears to do nothing. The symptom looks like CSS
compressing the column toward its `minWidth`, so the tempting fix is to raise `minWidth` — but that is
not the lever. Cloudscape applies `table-layout: fixed` with `width: 100%` and `overflow-x: auto` on
the wrapper, and the browser honors an over-budget column sum by widening the table and scrolling: a
declared 700px column measures 700px even when the declared widths total more than the viewport.

The practical rule: **the value that selects the visible column set and the value that selects a
column's declared width must come from one source, resolved in the same render.** A set chosen from
component state while the width branch reads a value written from a `useEffect` leaves one render in
which the column is visible under the wrong declaration, and that is the one that sticks. This is why
`SearchPageListView` derives `isFileMode` from the container's `recordType` rather than from the
`_rectype` filter.

---

## 11. Testing

### 11.1 Test Setup

-   **Framework:** Jest 30 (`jsdom` environment via `jest-environment-jsdom`), `@testing-library/react`
-   **Config:** `web/jest.config.js`; jest-dom matchers registered via `setupFilesAfterEnv` -> `src/setupTests.ts`
-   **Cloudscape preset:** `@cloudscape-design/jest-preset` (transforms Cloudscape CSS/JS)
-   **Coverage thresholds:** the suite's measured global coverage rounded down to a whole percent (statements, lines and branches 28%, functions 30%; set in `jest.config.js`). CI runs `npx jest --ci --coverage`, so a change that drops coverage below them fails the build — raise them as coverage grows
-   **Run tests:** `npm test` (with coverage) or `npx jest` for a faster run

### 11.2 Test File Conventions

-   Test files are colocated with source: `MyComponent.test.tsx` next to `MyComponent.tsx`
-   OR in `__tests__/` directories
-   `npx jest --listTests | wc -l` (from `web/`) prints the current test-file count -- adding tests is welcome

### 11.3 Test Template

```tsx
/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import MyComponent from "./MyComponent";

// Mock APIService
jest.mock("../../services/APIService", () => ({
    fetchSomething: jest.fn(),
}));

describe("MyComponent", () => {
    beforeEach(() => {
        jest.clearAllMocks();
    });

    it("renders loading state", () => {
        render(
            <MemoryRouter>
                <MyComponent />
            </MemoryRouter>
        );
        expect(screen.getByText(/loading/i)).toBeInTheDocument();
    });

    it("renders data after fetch", async () => {
        const { fetchSomething } = require("../../services/APIService");
        fetchSomething.mockResolvedValue([true, [{ id: "1", name: "Test" }]]);

        render(
            <MemoryRouter>
                <MyComponent />
            </MemoryRouter>
        );

        await waitFor(() => {
            expect(screen.getByText("Test")).toBeInTheDocument();
        });
    });
});
```

### 11.4 Jest Configuration Notes

-   Axios requires special mapping: `"^axios$": "axios/dist/browser/axios.cjs"` (the browser CommonJS build; `dist/axios.js` is not in axios's `exports` map, so Jest cannot resolve it)
-   Cloudscape components need custom transformers (configured in `jest.config.js`)
-   `transformIgnorePatterns` must stay a SINGLE pattern: a file matching ANY ignore pattern is excluded from transformation, so every ESM package that needs transforming (Cloudscape, d3-\*, internmap, react-leaflet, axios) must be exempted in one combined negative lookahead
-   Jest 30 removed deprecated matcher aliases (`toBeCalled`, `toBeCalledWith`, ...) — use the `toHaveBeenCalled*` forms

### 11.4.1 Label a Temporary Test with a `TEMPORARY-TEST` Comment

Jest has no marker system, so a test written to prove one specific change landed — a removed prop, a
deleted branch, a reworded string — carries a `TEMPORARY-TEST` token in a comment directly above its
`it(...)`, naming what it pins:

```ts
// TEMPORARY-TEST: pins the removal of the duplicate upload summary branch; drop once released.
it("no longer renders the second summary", () => {
```

Release cleanup finds them with `grep -rn "TEMPORARY-TEST" web/src web/e2e`. The token is needed because
a temporary test and a durable guardrail read identically afterwards — both may assert an absence and
both explain themselves.

Do **not** label a test whose forbidden construct is still writable: a CSP that must not gain
`'unsafe-inline'`, a component that must not import `apiClient` directly, a div that must not be named
after a Tailwind utility. Those must keep holding. Full criterion: root `CLAUDE.md` Rule 13.

### 11.5 End-to-End Tests (Playwright)

`web/e2e/` holds Playwright specs that drive the **deployed** application — the only layer that proves
a frontend change reached users. Jest proves a component behaves; Playwright proves the published
bundle behaves, so a fix living only in `src/` will still fail until the front end is rebuilt
(`npm run build`) and deployed.

Core specs (tracked) must pass against **any** sandbox — empty, freshly seeded, or long-lived — so
they derive their subject from whatever exists and skip when a precondition is absent. Per-change
specs stay untracked. Shared selector knowledge lives in `e2e/support/fixtures.ts`; `e2e/auth.setup.ts`
performs the one-time Cognito login and saves `storageState` for the rest of the suite.

The Bucket Management page (Admin - Data) has the core spec `e2e/buckets.spec.ts`, read-only (it opens row menus and dismisses them, and registers nothing). The Admin - Auth pages (API keys, roles, access control constraints, Cognito users) have core specs `e2e/auth.apikeys.spec.ts`, `auth.roles.spec.ts`, `auth.constraints.spec.ts` and `auth.cognitousers.spec.ts`; their limited-role cases need `E2E_READONLY_USERNAME` / `E2E_READONLY_PASSWORD`. <!-- pragma: allowlist secret - spec file names, not a credential -->

Compliance UI: `e2e/compliance.spec.ts` (the four admin pages and a database's overview; mutates nothing)
and `e2e/compliance.lifecycle.spec.ts` (create and edit a schema, bind, evaluate, quarantine, exception,
release, audit, unbind, and a limited role, on scratch data it removes itself), with helpers in
`e2e/support/complianceFixtures.ts`.

A tracked spec may also create its own data when it asks for the `scratch` fixture (`e2e/support/scratchData.ts`): a uniquely named database that holds the spec's assets, files, schemas and workflows and is removed after the test (metadata schemas, asset comments, subscription toggle, create and upload, file manager actions, workflow triggers, disconnected-bucket states). The data is created as the admin; role-gating cases sign in a second user from `E2E_READONLY_USERNAME` / `E2E_READONLY_PASSWORD`, and a leftover fails the test.

See `web/e2e/CLAUDE.md` for the full rules, the tracked-vs-ad-hoc boundary, and the selector reference.

---

## 12. Development Workflow

### 12.1 Local Development

```bash
cd web
npm install           # Install dependencies + runs postinstall (viewer installs)
npm run start         # Start dev server (port 3001)
```

The dev server has no API proxy: `web/vite.config.ts` sets only port 3001 and the COOP/COEP headers. Set `DEV_API_ENDPOINT` in `src/config.ts` to point the dev server at a remote API or a local backend.

### 12.2 Build

```bash
npm run build         # Production build (output: web/dist/)
npm run typecheck     # Type-check only (tsc --noEmit); the Vite build does not type-check
```

### 12.3 Important: Postinstall Script

The `postinstall` script runs custom viewer install scripts, ending with the fork-owned no-op `customInstalls/custom/customInstall.js` (a fork's own install steps go there, not in `package.json`). If `npm install` fails, check:

1. Individual viewer install scripts in `customInstalls/`
2. Node.js version compatibility

### 12.4 Pre-change Checklist

Before modifying any code:

-   [ ] Read the file(s) you intend to modify
-   [ ] Check for existing patterns in nearby files
-   [ ] Verify import paths (this project uses relative imports, NOT path aliases)
-   [ ] Ensure copyright header is present
-   [ ] Use Cloudscape components, not third-party UI
-   [ ] Follow existing code style (even if imperfect)

### 12.5 Post-change Checklist

After modifying code, verify: no new TypeScript errors (`npm run typecheck`; `npm run build` does not type-check), no broken imports, Cloudscape imported from subpaths (Rule 2), API calls go through `src/services/` (Rule 3), new routes are lazy-loaded in `routeTable` (Rule 7), and user-visible entity names use `Synonyms` (section 9.4).

---

## 13. Anti-Patterns

These extend the Critical Rules above. Where a rule already covers the anti-pattern in section 3, only the one-line reminder is repeated here.

-   **Cloudscape barrel imports** — see Rule 2. Always import from the subpath.
-   **Naming a div after a Tailwind utility outside the orchestration module** (`container`, `hidden`, `block`, `flex`, …) — see Rule 2. Tailwind's utility CSS is global even where its content glob is not, so the class silently applies its rule to a Cloudscape page.
-   **`apiClient` / raw `fetch` / `axios` in components or pages** — see Rule 3. Only files in `src/services/` may import `apiClient`.
-   **`BrowserRouter`** — see Rule 6. The app uses `HashRouter`.
-   **Eagerly importing page components in `routes.tsx`** — see Rule 7. All pages must be loaded with `lazyWithRetry`.
-   **yarn** — see Rule 4. npm only.

### 13.1 Do NOT Use Amplify Cache

```typescript
// INCORRECT — Amplify Cache is no longer used
import { Cache } from "aws-amplify";
Cache.setItem("config", data);

// CORRECT -- use appCache
import { appCache } from "../services/appCache";
appCache.setItem("config", data);
```

### 13.2 Do NOT Add Global State Libraries

No Redux, Zustand, MobX, Recoil, or Jotai. Use React Context + `useReducer` (see section 6.2) for shared state.

### 13.3 Do NOT Bypass the Auth Token Utilities

```typescript
// INCORRECT — manually getting tokens
const session = await AmplifyAuth.currentSession();
const token = session.getAccessToken().getJwtToken();

// CORRECT -- use the dual-mode token utility
import { getDualValidAccessToken } from "../utils/authTokenUtils";
const token = await getDualValidAccessToken();
```

### 13.4 Do NOT Hardcode Display Names

```typescript
// INCORRECT — hardcoded user-visible entity names
<Header>Assets</Header>

// CORRECT -- use Synonyms for customizable display names
import Synonyms from "../../synonyms";
<Header>{Synonyms.Assets}</Header>
<p>{`Select the ${Synonyms.database} to continue`}</p>
```

See section 9.4 for the full Synonyms rules.

---

## 14. Key Dependencies

| Package                         | Version              | Purpose                              |
| ------------------------------- | -------------------- | ------------------------------------ |
| `react`                         | 18.3                 | UI framework (upgraded from 17.0.2)  |
| `typescript`                    | ^5.0.0               | Type system (upgraded from 4.4.4)    |
| `vite`                          | ^8.0.16              | Build tooling (upgraded from ^6)     |
| `aws-amplify`                   | v6 (latest)          | Auth integration (v6)                |
| `@cloudscape-design/components` | ^3.0.196             | AWS Cloudscape UI (existing pages)   |
| `@tanstack/react-query`         | v5                   | Server-state (orchestration module)  |
| `@tanstack/react-table`         | v8                   | Headless tables (orchestration)      |
| `tailwindcss`                   | ^3.4.14              | Utility-first CSS (orchestration)    |
| `@radix-ui/*`                   | ^1.1.1 to ^2.2.2     | Headless primitives (orchestration)  |
| `@rjsf/core`                    | v5                   | Dynamic tag forms (orchestration)    |
| `@monaco-editor/react`          | ^4.6.0               | Config editor (lazy-loaded)          |
| `react-hook-form`               | v7                   | Form validation                      |
| `zod`                           | ^3.23.8              | Schema validation                    |
| `reactflow`                     | v11                  | DAG preview (replaced v9 EOL)        |
| `@badgateway/oauth2-client`     | 2.4.2                | External OAuth2 PKCE flow            |
| `react-router-dom`              | ^7.18.2              | Client-side routing                  |
| `three`                         | (via customInstalls) | 3D rendering engine                  |
| `maplibre-gl`                   | ^6.9.0               | Map rendering                        |
| `react-pdf`                     | ^10.1.0              | PDF viewing                          |
| `papaparse`                     | ^5.4.1               | CSV parsing                          |
| `dompurify`                     | ^3.4.11              | HTML sanitization                    |
| `sanitize-html`                 | ^2.11.0              | HTML sanitization                    |
| `@dnd-kit/core`                 | ^6.3.1               | Drag and drop                        |
| `@testing-library/react`        | 14                   | Testing utilities (upgraded from 11) |

### 14.1 Key Service Files

-   **`src/services/apiClient.ts`** -- Custom fetch-based API client, injects auth headers automatically via `getDualAuthorizationHeader()`; `isRequestBlocked(error)` recognizes a `403` the deployment's AWS WAF web ACL blocked, whose message `parseErrorResponse` extends with the request ID
-   **`src/services/appCache.ts`** -- Replaces Amplify Cache for runtime config and preference storage

---

## 15. Gold Standard Reference Files

When in doubt about patterns, reference these well-structured files:

| Purpose              | File                                              |
| -------------------- | ------------------------------------------------- |
| Route definitions    | `src/routes.tsx`                                  |
| Auth orchestrator    | `src/FedAuth/Auth.tsx`                            |
| API service patterns | `src/services/APIService.ts`                      |
| API client           | `src/services/apiClient.ts`                       |
| App cache            | `src/services/appCache.ts`                        |
| Context + Reducer    | `src/context/AssetDetailContext.ts`               |
| Plugin registry      | `src/visualizerPlugin/core/PluginRegistry.ts`     |
| Viewer config        | `src/visualizerPlugin/config/viewerConfig.json`   |
| Complex component    | `src/components/asset/ViewAsset.tsx`              |
| Search UI            | `src/components/search/ModernSearchContainer.tsx` |
| Search page views    | `src/searchPlugin/components/SearchTabsHost.tsx`  |
| Upload service       | `src/services/AssetUploadService.ts`              |
| File operations      | `src/services/FileOperationsService.ts`           |
| Token utilities      | `src/utils/authTokenUtils.ts`                     |
| Synonyms config      | `src/synonyms.tsx`                                |
| Navigation registry  | `src/layout/navigationRegistry.ts`                |
| Navigation           | `src/layout/Navigation.tsx`                       |
| App shell            | `src/App.tsx`                                     |
| List page and table  | `src/components/list/TableList.tsx`               |
| List toolbar         | `src/components/list/ListToolbar.tsx`             |
| Column sorting       | `src/components/list/tableSorting.ts`             |

---

## 16. New Service Function Template

When adding API service functions to `APIService.ts` or creating new service files:

```typescript
/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { apiClient } from "./apiClient";

/**
 * Description of what this function does.
 * @param {Object} params - Parameters
 * @param {string} params.databaseId - Database ID
 * @returns {Promise<[boolean, any]>}
 */
export const myServiceFunction = async ({ databaseId }) => {
    try {
        const response = await apiClient.get(`database/${databaseId}/myendpoint`);
        if (response?.success === false) {
            return [false, response?.message ?? response];
        }
        return [true, response?.message ?? response];
    } catch (error) {
        console.log(error);
        return [false, error?.message];
    }
};
```

---

## 17. Common Tasks Quick Reference

### Adding a new Cloudscape table page

1. Create component in `src/components/myfeature/MyFeatureTable.tsx`
2. Use `@cloudscape-design/collection-hooks` for filtering/sorting
3. Lay out the toolbar and wire the column sorting per section 7.7
4. Create page wrapper in `src/pages/MyFeaturePage.tsx`
5. Add lazy import + route in `src/routes.tsx`
6. Add a navigation entry in `src/layout/navigationRegistry.ts` (`placement: "profile"` for a page of the signed-in user)

### Adding a new API call

1. Add the function to `src/services/APIService.ts` following section 16 template
2. Use `apiClient` for API calls (auth headers injected automatically)
3. Return `[boolean, data]` tuple
4. Handle errors with `try/catch`, return `[false, error?.message]`

### Adding a new viewer plugin

See `src/visualizerPlugin/CLAUDE.md`.

### Adding a new context

1. Create context file in `src/context/` following the `AssetDetailContext.ts` pattern
2. Export context, reducer, action types
3. Wrap provider around the relevant component tree
4. Consume with `useContext()` in child components

### Modifying authentication flow

1. Read `src/FedAuth/Auth.tsx` thoroughly before changes
2. Token logic lives in `src/utils/authTokenUtils.ts`
3. Test BOTH Cognito and External OAuth2 modes
4. Be aware of `window.DISABLE_COGNITO` and `window.COGNITO_FEDERATED` globals

---

## 18. Environment and Build Notes

### 18.1 Build Output

Build output is `web/dist/` (not `web/build/`). Vite does not require the 8GB heap flags that CRA needed.

### 18.2 Environment Variables

Environment variables use the `VITE_*` prefix instead of `REACT_APP_*`. Access them via `import.meta.env.VITE_MY_VAR`.

### 18.3 Proxy

`vite.config.ts` defines no `server.proxy`. In local development the web app calls the API at `DEV_API_ENDPOINT` (`src/config.ts`) directly.

### 18.4 COI Service Worker

A Cross-Origin Isolation (COI) service worker is included for WASM-based viewers that require `SharedArrayBuffer`. This is loaded automatically in production.

### 18.5 Browser Support

Production targets: `>0.2%`, `not dead`, `not op_mini all`
Development targets: Latest Chrome, Firefox, Safari.

### 18.6 React Version

This project uses **React 18.3** (upgraded from 17.0.2). The entry point (`index.tsx`) uses `createRoot` (React 18 style). React 18 APIs (`useId`, `useTransition`, `useDeferredValue`, automatic batching) are allowed in the orchestration module (`features/orchestration/`) but should be used sparingly elsewhere to maintain consistency with the existing codebase conventions.

### Audit Log Search (`pages/auth/AuditLogSearch.tsx`, `components/auditLogs/`)

Core page at `#/auth/audit-log-search/` (Admin - Auth), behind the `AUDITLOGSEARCH` feature switch (`featuresEnabled.AUDITLOGSEARCH`, in the feature list unless `app.auditLogging.search.enabled` is false; `components/auditLogs/auditSearchEnabled.ts` `isAuditLogSearchEnabled()` reads it). With the switch off the nav entry (`featuresEnabledRestriction`) and the Compliance Audit Log cross-link are hidden, and a direct URL shows the short state 'Audit Log Search is not enabled on this deployment' without any `/audit` call. The switch only avoids a dead page and grants nothing. With it on, the nav entry and the page appear only from the `POST /auth/routes` decision (the registry link and `routes.tsx` entry; a denied user gets `NoAccessPanel`). The Compliance Audit Log page links to it through `hooks/useWebRouteAllowed.ts`, which is false until that decision says yes, and only while the switch is on. The page derives no permission: log groups, actions, entity types, outcomes and limits come only from `GET /audit/log-groups` (`fetchAuditLogGroups`), and a 403 or an empty list shows a panel that names no group.

-   **Request model.** `auditSearchUrl.ts` (filters <-> hash query, defensive reading, a link restores filters and never runs the search), `auditSearchValidation.ts` (the server's value classes and the `limits` object, advisory only), `auditSearchApiModel.ts` (`buildStartBody`, response readers for the contract: `logGroups`, `Items`, `NextToken`, `statistics`, `warnings`), `auditFilterQuery.ts` (filters <-> `PropertyFilter` tokens and the `DateRangePicker` value; the picker works in UTC), `auditPollLoop.ts` (the long-poll loop: sequential calls, floor between calls, stops at once on 400/403/404, retries a dropped connection, client deadline), `useAuditSearch.ts` (start, poll, stop, server paging by `NextToken`, order change re-reads page 1).
-   **Query text is never sent.** The body holds named filters only; the server builds the query.
-   **Record content is untrusted text.** Render it only as React text nodes through `visibleText` (control, bidi and zero-width characters shown as `\uXXXX`) or `AuditValueTree` (depth and node bounded). No HTML sink, no link from a record value except an asset link built from validated ids with `encodeURIComponent`. The API returns every record time as `2026-11-17T01:00:00.000Z` (UTC, one format for legacy and v1 records); a server may send `2026-11-17 01:00:00.000` (UTC, no zone), so read it with `auditTimeMs`, never `new Date(string)`.
-   **Counts.** The page shows only what the API returns for the groups the caller may search. There is no count of rows the server removed on its recheck, and no "matched" figure (CloudWatch's raw match count would be that count): the progress text shows only records scanned. A stopped search shows no records (the API returns none), so `stop` reads no page. A link that brings other filters while results show drops the results and any running search (`reset`). The table shows one line per row (`OneLine` cells with a tooltip, column widths set, Wrap lines preference off by default).
-   **Notices.** Warnings and errors are toasts through `useToast()` (`features/orchestration/components/ToastProvider.tsx`), raised once per search (a ref set cleared when a new search starts); incomplete-result warnings use a 10-minute backstop (`WARNING_TOAST_BACKSTOP_MS`) and the page dismisses them (by id) when a new search starts, the results are cleared (phase `idle`) and on unmount, since the toast stack is app-wide. Field validation (contains too short, group not allowed) stays an inline `FormField` error with Search disabled, deliberately not a toast: a toast would vanish while the problem stays. Control row: aligned to the filter input row (label row to label row), Stop is always present (disabled when idle) and Search has a fixed minimum width so the row never changes width when a search starts; the status sits on its own line (`width:0; min-width:100%`) under the controls inside a live region that exists before its text. A Log group token reads as the group label through the property's `format` operator. Information is an info icon (`AuditInfoPopover.tsx`: Cloudscape `Popover` with a `formAction="none"` icon button, because the icon sits inside the search form). Live progress and `Search stopped` are a `StatusIndicator` beside the Search button. The time range, order and Search sit right of the property filter (flex row, wraps below at narrow widths). Blocking states (no access, no groups) stay page content.
-   **Export** joins the server's chunks (`csv`, `ndjson`) and downloads the file; the page rewrites no cell.
-   **Tests.** Jest: `auditLogs/auditSearch.model.test.ts`, `pages/auth/AuditLogSearch.test.tsx`; e2e: `e2e/auth.auditlogsearch.spec.ts` with the scripted API in `e2e/support/auditSearchMocks.ts`.

### Bucket Management (`pages/BucketManagement.tsx`, `features/buckets/`)

Core page at `#/buckets/` ("Bucket Management", Admin - Data, #1735), built on the Tailwind + Radix kit of `features/orchestration/components/` (Rule 2), uniform with the Pipelines, Workflows and Executions pages. `pages/BucketManagement.tsx` is the route shell (the page title only); `features/buckets/components/BucketManagementPage.tsx` is the page: the `orchestration-root orchestration-page` shell, the list toolbar of the orchestration pages (`SearchInput` and `RefreshButton` on the left, the Source and Status `FilterFacets` and Clear filters on the right; `filterRowClasses` lays it out by the content width the list's band uses: below `BUCKET_CARD_LAYOUT_BELOW_PX` the search row and then the two filters in two equal halves, their edges on the cards', one row from it, by the viewport until measured), Register (while the route listing loads, the kit's route-wait skeleton, the size of the button, named `PERMISSIONS_LOADING_REASON`, so a slow answer does not read as a refusal; then the button, greyed with the listing's reason when it refuses), the kit's `DataTable` (`BucketTable.tsx`: the location with its prefix and duplicate note, Region, source ("Added at run time" on one line, so a run-time row is no taller than its Bucket cell for it; "Deployment configuration" may break at its space, which keeps the whole table within 1440 px), status pill, layout, fallback database, settings chips, history and the row's `ContextMenu` (a removed configuration row's note up to 24rem where the table has room, its least width 8rem as the other note's); the width bands read the page's content width with a ResizeObserver, because the side navigation narrows the content: from `BUCKET_COMPACT_TABLE_BELOW_PX` (1440 px; the nine columns need about 1,400 px at their narrowest, the layout on one line) every column, from `BUCKET_CARD_LAYOUT_BELOW_PX` (920 px; the compact table needs about 910 px, and a 1280 px laptop with the navigation open leaves about 960 px) the table without Source, Settings and History, whose values the Bucket cell shows under the location (`CompactDetail`), every other column sized to its content (`w-px` through the kit `DataTable`'s per-column `meta.cellClassName`) so the Bucket cell takes the rest of the width: the layout breaks after its `/` there, the fallback database wraps beyond 8rem, and a configuration row says its note in its Bucket cell, in place of its source, with a dash for its actions (`configurationNote`: "Defined in the deployment configuration", or, for a configuration row a deployment removed, Disconnected, `PAGE_TEXT.configurationRowRemoved`, which says how to bring it back as a deleted run-time row's reason does; the whole table shows a removed configuration row's note under its status, the compact table after the history in its Bucket cell, a card at its foot, and its Actions cell is a dash), and below it one card per registration with the same values, status pill and actions, so the list never scrolls sideways; a card lays its four values in four columns from `BUCKET_CARD_FOUR_COLUMNS_FROM_PX` (720 px of list width) and in two below, its labels on one line (truncated, the label as title), so the values of a row share a line; a card puts its status pill and actions on a row of their own and the name, prefix and duplicate note under them at the card's full width; a prefix, a layout, the duplicate note's location and the location in a row dialog's title break after a `/` (`PathValue`, and `TextWithLocation` for a text that names a location, both on `SlashBreaks` in `BucketParts.tsx`; assistive technology reads each break opportunity as a space, so `SlashBreaks` hides the broken text from it (`aria-hidden`) and puts the text as written beside it in the site's `sr-only` span, made `select-none` so a copy holds the value once, as shown; a dialog also passes the plain title as the kit `Dialog`'s `title`, its accessible name, and the broken one as `titleContent`: a `<wbr>`, each `/`-segment an inline block no wider than the line, so a folder name or a placeholder that fits a line never breaks at a hyphen; a segment longer than the line, measured in its font with an `OffscreenCanvas` against the width of its block and again on resize, flows as text and breaks at a hyphen), a name breaks only when it is longer than the line, and the table keeps the layout on one line; the duplicate note names the location it is a second record of, with the other registration's `bucketId` as its title; the history line (`historySteps`, rendered by `HistoryText` in every layout; `historyLine` is its text) runs oldest first (a configuration row a deployment created starts with "added by the deployment", `HISTORY_TEXT.addedByDeployment`, from the `transitions` entry `none` to `static:active` by `deployment` the table populator records; a run-time row's first step is "registered", `HISTORY_TEXT.registered`, because its source already says "Added at run time"; a configuration row the deployment adopted says "added at run time") and wraps between its words, each date kept on one line with the word before it ("on 2026-12-24", a `whitespace-nowrap` span), so a date never breaks at its hyphens. Each step comes from a `transitions` entry (`transitionStep`), so a location removed and added again, deleted and brought back more than once, or brought back and then adopted reads every time it happened: registered (`none` to run-time pending), brought back at run time (a disconnected state to run-time pending, `HISTORY_TEXT.revived`), enabled (the first pending to active after each registration or revive; a disable, a re-enable and an enable after a key change are not steps), adopted by the deployment (a run-time state to `static:active`), removed from the configuration or deleted (to a disconnected state), added again by the deployment (`static:disconnected` to `static:active`, `HISTORY_TEXT.addedAgainByDeployment`) and returned to run time by a rollback (`static:active` to a run-time state, `HISTORY_TEXT.adoptionRolledBack`). The API keeps at most 10 entries and drops first the ones the line does not name (the backend's `trimmed_transitions`, `transitionStep`'s rule), so `createdAt` (the first registration, which a revive keeps), `registeredAt` (the latest), `activatedAt`, `adoptedAt` and `retiredAt` add a step an entry no longer holds (never one an entry names at the same instant), and are the whole history of a row an earlier version wrote (a row enabled before it was registered was brought back). The table's column definitions depend only on the band and the read-only state, and the actions cell reads the route gate, the features and the handler from a context (`RowActionContext`): `DataTable` renders each cell function as a component, so new definitions on a re-render remount every cell and take away the row's actions button a closing dialog has just focused) and `LoadMoreButton`. Only the first load replaces the list with the loading panel; a reload keeps the rows on the page with the refresh button busy. The route and the nav link carry no feature switch (the read-only carve-out in root `CLAUDE.md` Rule 6): the web-route check decides who sees it (admin by seed). The table lists `GET /buckets?showInactive=true`, 100 rows a page, appended with Load more; the search, the filters and column sorting cover the rows loaded so far, and the page says so while more remain. The loaded rows start in the list's order (`sortBucketRows` with `compareLocations`: bucket name, then prefix, the bucket root first; the cards too), and the table starts sorted by its Bucket column, ascending (the kit `DataTable`'s optional `initialSorting`; the Bucket column sorts with `compareLocations`), so the header shows the order and the sort note shows while more remain; a column the user sorts by replaces it. The API's order is unchanged. Without `RUNTIMEBUCKETS` the page shows one read-only `Callout`, no Register button and no Actions column.

-   **Constants.** `features/buckets/constants.ts` holds every fixed value of the feature: the route and its `?register=1` parameter, the page size, the validation polling interval and bound, the 20 KB policy text, the status, source, layout, check and result values with their labels, the action labels and reasons, and every user-visible text, the toast headers included. A text that names an asset or a database is a function that reads `Synonyms` as the page renders. `bucketRegistrations.ts` holds the pure rules, `components/bucketStyles.ts` the class strings the surfaces share, and `components/BucketParts.tsx` the small parts (`TonePill`, `Field`, `ActionButton`, `CopyButton`, `CodeBlock`, `StepList`). `constants.test.ts` fails when a module file repeats one of these values as a literal, imports Cloudscape, calls the API outside `services/APIService.ts`, opens a native `alert`, `confirm` or `prompt`, or decides a permission from a role name.
-   **Actions.** `BUCKET_ROW_ACTIONS` and `REGISTER_ACTION` (`bucketRegistrations.ts`) each carry `featuresEnabledRestriction: [RUNTIMEBUCKETS]` (dropped when off) and `requiresApiRoute` (greyed through `routeDisabledReason` from `useAllowedRoutes`). A row's state as the API answered it greys what the API would refuse (`stateReason`: configuration rows, disconnected rows, enable of an active row, disable of one that is not, delete of an active row). The page derives no permission: `bucketRowAllows` is the strict per-row reader of the `permissions` object (`update`, `validate`, `accessPolicy`, `delete`) that `GET /buckets` and the `{bucketId}` routes answer per row from the routes' own Tier 2 decisions: only an explicit `true` allows, and a missing, malformed or partial object allows nothing, so an action is listed only where the API said it would accept it. A greyed menu item and the greyed Register button stay focusable and carry their reason (`ContextMenu` `disabledReason`, `DisabledReasonButton`). Each action opens a kit `Dialog` (`BucketDialogs.tsx`: Edit settings, Enable, Disable, Delete, Validate, Access policy) that passes `busy` while its request is in flight and `returnFocusTo` (the row's actions button, which stays on the page while the dialog's reload runs and after it answers, or the search box once a delete removed the row).
-   **Notices.** Every mutation is confirmed through `useToast()` with a short header and the location and the API's message in the description: register and revive, enable, disable, settings saved, removed and disconnected, the start of a validation run and the end of a run the page started (passed, or did not pass with the count of failed checks); leaving the wizard with a pending registration says it stays pending. A flow shows one toast at a time (`useToastFlow.ts`, on `useToast()`: each later toast of the flow dismisses the flow's earlier one through the provider's `dismiss(id)`, toasts other code raised stay): the register wizard is one flow from Register to Enable, and a Validate dialog's run is one, so a run's result replaces its start and a phone-width page keeps its title and step in view. A refusal shows the API's message inline in its dialog or step (`Callout tone="error" role="alert"`; the dialog stays open) and as an error toast. Information and warnings (read-only, notes, stale run, disable's files note, a policy over the size limit) are `Callout`s without a role. A copy button says Copied, or to select the text, in a polite live region beside it (copying changes nothing, so no toast). A list that cannot be loaded shows the API's message with Retry.
-   **Register wizard.** A page of its own at `#/buckets/?register=1` (`RegisterBucketWizard.tsx`: `Breadcrumb` back to the list, `Stepper`, `CollapsibleSection`s; the heading of each step takes focus as it opens). Details (bucket name, Region, prefix, the layout as three choice cards, then the settings: the fallback database typed with the databases the role may list as suggestions, the KMS key, the direct-write options, the description; the Region is a list of `GET /secure-config` `runtimeBucketRegions`, read with `allowedBucketRegions(useRuntimeConfig())`, the deployment Region preselected, and a typed Region with the format check only when the answer has none; the API refuses any other Region either way. Next registers the row as pending; the layout choice "Default" sends no `assetLayout`, so a revive keeps its stored one), Access setup (`AccessPolicyPanel`: the register answer's `accessPolicy`, or `GET /buckets/{bucketId}/accessPolicy` when it carries none: the bucket policy with a size meter against 20 KB, the key-policy statements, the EventBridge entry and the CORS rule, each a labelled scrollable block with a copy button and the API's steps, and every note the API answers, as it words them (`AccessPolicyNotes`; the page adds no note of its own); the page builds no policy text), Validate (`ValidationReport` with `useValidationRun`: polls `GET /buckets/{bucketId}` every 5 s for at most 4 minutes, stops when a newer run replaced it, and reports each ending to the report for its toast; a run going that the page did not start, found by the step's or the Validate dialog's read, a refresh, a start the API refused with 409 or as the newer run, is followed the same way and within the same bound, with Run validation greyed and `VALIDATION_TEXT.runGoing` as the reason and no toast; closing the dialog stops the reads), Enable. The stepper marks Validate done only when the registration's latest run passed; passed without one it shows "Not run" with the step's reason (the route listing's or the row's refusal, else "No validation has run for this bucket yet."), and a run that failed or is going shows its state (the `Stepper` step's `incomplete`). The steps' AWS CLI commands are set in the site's `<code>` element (`StepList`, `stepSegments` splits the API's text; no word changes). A completed step can be reopened from the stepper; once registered, Details shows the registered location, which no longer changes. Validate and Enable are greyed by `wizardActionReason`: the route listing, then the register answer's `bucket.permissions` (`validate`, `update`) through `bucketRowAllows`, with the action's `deniedReason`. A revive shows `WIZARD_TEXT.revive()`. A link to the wizard on a deployment without the switch, or for a role the route listing refuses Register, opens the list and drops the parameter.
-   **Access policy** (`policy` row action, `GET /buckets/{bucketId}/accessPolicy`, the row's `permissions.accessPolicy`) opens `AccessPolicyDialog`, the same `AccessPolicyPanel`; a refusal shows the API's message.
-   **Enable** opens a dialog that names the requirement (a passed validation run of the current settings in the last 24 hours) and sends `PUT /buckets/{bucketId}` `status: active` only on its confirm.
-   **Delete** asks for the bucket name and says whether it removes or disconnects from the row's `deleteAction` as the API answers it (`deleteOutcome`; with none it names both outcomes and infers nothing); the toast uses the API's `action`.
-   **Validation report.** `ValidationReport.tsx` shows each check with `checkResult` (`bucketRegistrations.ts`: the API's `notRun`, or `fail` with exactly `CHECK_NOT_RUN_REASON`, the form a server before `notRun` answers, reads as `CHECK_RESULT_NOT_RUN`) as a neutral **Not run** pill, never as a failure; a summary line above the checks (`data-testid="validation-summary"`) names the failed checks first (`failedChecks`, then `notRunChecks`), and a run's toast names only the failed checks. `CHECK_LABELS` names every check id the API answers, `run` (Validation run) and `start` (Run start) included; an unknown id shows as it is. Each check's name has the kit's `InfoTooltip` after it (`CheckHelp`), with the check's `CHECK_HELP` entry: what it verifies ("Checks:") and what the bucket needs to pass it ("To pass:"), read from what the backend's check does; the CLI prints the same `toPass` (`BUCKET_CHECK_TO_PASS`) and the external bucket guide's check table says both at more length. `ValidationReport.checkHelp.test.tsx` reads the check ids from the backend's `handlers/buckets/bucketValidation.py` (`CHECK_*`) and `bucketService.py` (`start`) and fails for an id without a label or a text; the backend's `tests/handlers/buckets/test_cli_check_texts.py` holds the CLI texts to the web's. `InfoTooltip` is a toggletip: Enter, Space, a click and a tap toggle the text, Escape and a press or focus elsewhere close it, keyboard focus and a resting mouse preview it, and a live region (`role="status"`) inside it reads the text. It is a Radix Popover, because a Radix Tooltip closes when an element that holds its trigger scrolls, and Tab to a control below a dialog's fold scrolls the dialog; it stays open while its control is in sight and closes once the control has scrolled out of it. Space and Enter on it do not scroll the page, and a press on it inside a label toggles no checkbox. An explanation taller than the room on its side scrolls, and is then a named region (`role="region"`, a tab stop only then); a `ResizeObserver` measures it again whenever its size changes, because the popover limits its height only after it mounted. The arrow, Page Up/Down, Home and End keys scroll it from the control or from the region and never scroll the page; Escape from the region gives focus back to the control. An open one takes the side a fresh open would whenever the window, the visual viewport or the room beside its control changes: `infoTooltipSide` chooses it from the whole text's height (above if it fits, else below if it fits, else the side with more room), because the popover alone flips from the cut-down height, which still fits above after a short window, so it stayed above and cut down when the window grew again. A focused region that stops scrolling gives focus back to the control.
-   **Register wizard rules.** The details step offers the two layouts as two cards. The direct-write settings read as sentences (`SETTINGS_TEXT`), and each of them, the layout legend and the fallback database field has an `InfoTooltip` with its `SETTINGS_HELP` text: what bucket sync (`sqsBucketSync.py`) does with a file written straight to the bucket with the setting on and off, with an example key in the registration's layout (`exampleKey`). Each control sits outside its checkbox's or field's label (`SettingRow`, `Field`'s `info`), so a press on it toggles and focuses nothing (`BucketSettingsFields.help.test.tsx`). The fallback database field states the API's rule: a database on this registration is used, any other name is the base of a new database `<name>-<8 hex characters>` bucket sync creates on it, and a readable database on another bucket is refused; the register form suggests no database (a new registration has none on it), and the edit dialog suggests only databases whose `defaultBucketId` is the registration and never sends back a fallback id the API answered as `null`: for a role that may not read the fallback database the field may stay empty, says why, and is not sent, so the stored database stays. The forms check inline what the API refuses (a new fallback name of at most 54 characters, no control character in the description); the API checks again and decides. **Next** with invalid fields moves focus to the first `aria-invalid` field and announces the count in a `role="alert"` summary (`WIZARD_TEXT.fixFields`). **Enable** is greyed in the wizard and in the row's Enable dialog until the API's latest run passed for the current settings (`enableValidationReason`); the dialog reads `GET /buckets/{bucketId}` for it, and a failed read greys nothing (the API still decides).
-   **Databases list.** `components/list/list-definitions/DatabaseListDefinition.tsx` (Cloudscape) shows Bucket Name, Base Bucket Prefix and Bucket Layout (the API's `bucketLayout`, shown with the feature's `PathValue`) by default. Seven default columns fit a 1280 px page beside the navigation, so the two upload-restriction columns start hidden (`hiddenColumns`; the column preferences show them); `e2e/databases.spec.ts` measures the fit.
-   **Pickers.** `CreateDatabase.tsx` (a Cloudscape page, which stays Cloudscape) `bucketOptionLabel` adds "(added at run time, layout <layout>)" for `source: runtime`; the list is `GET /buckets` as answered (active rows only), never filtered in the browser.
-   **Database form picker.** `fetchBuckets` (`services/APIService.ts`) follows `NextToken` (`startingToken`) up to `FETCH_BUCKETS_MAX_PAGES` (100) pages, never repeats a token and keeps the rows of earlier pages when a page fails; `CreateDatabase.tsx` sorts the options with `sortBucketOptions` (the VAMS default first, then `compareLocations`) and lets the user search them (`filteringType="auto"`).
-   **Tests.** Jest: `features/buckets/components/ValidationReport.test.tsx`, `features/buckets/components/ValidationReport.checkHelp.test.tsx`, `features/buckets/components/BucketSettingsFields.help.test.tsx`, `features/buckets/components/DeleteBucketDialog.test.tsx`, `features/buckets/bucketRegistrations.history.test.ts` (reads the backend's shared `backend/tests/fixtures/bucketHistoryLines.json` and holds `transitionStepKinds` to its steps), the access policy step cases (read from the backend's shared `backend/tests/fixtures/bucketAccessPolicySteps.json`, the steps the route answers and the AWS CLI commands the page sets as code), `components/createupdate/CreateDatabase.bucketPicker.test.tsx`, `features/buckets/bucketRegistrations.test.ts`, `features/buckets/useValidationRun.test.tsx`, `features/buckets/constants.test.ts`, `features/buckets/components/BucketPanels.test.tsx`, `features/buckets/components/BucketTable.test.tsx` (the width bands, path breaks, card labels, duplicate note), `features/buckets/useToastFlow.test.tsx`, `pages/BucketManagement.test.tsx` (list, row actions and dialogs), `pages/BucketManagement.wizard.test.tsx`, `pages/BucketManagement.synonyms.test.tsx` (custom synonyms, no hard-coded word), `pages/BucketManagement.registration.test.ts`, `components/createupdate/CreateDatabase.buckets.test.tsx`; the fixtures are in `features/buckets/bucketRegistrations.testdata.ts`. Playwright: the core spec `e2e/buckets.spec.ts` (read-only, any deployment and role: the list as the API answers it, the switch state, Register and each row's actions against the role's route listing and the rows' `permissions`, the width bands without a sideways scroll, light and dark; `E2E_READONLY_USERNAME` / `E2E_READONLY_PASSWORD` add the limited role). It opens one row dialog of the first run-time row with an action the role may take, checks its name and the Delete confirmation text, closes it with Escape and checks that focus returns to the row's actions button, and measures the layout (widths, wrapping) in the browser; the page size and the band thresholds come from `features/buckets/constants.ts`. A jest test pins a Tailwind class only where the class is the behaviour (`sr-only`, the `whitespace-nowrap` rules, the kit shell); width and wrapping are proved by the measured Playwright checks.
