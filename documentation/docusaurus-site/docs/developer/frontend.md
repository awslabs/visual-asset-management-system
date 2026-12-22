# Frontend Development

This guide covers development patterns for the VAMS React frontend, including project structure, API integration, authentication, theming, and component conventions.

## Technology Stack

| Technology                  | Version | Purpose                          |
| --------------------------- | ------- | -------------------------------- |
| React                       | 18.x    | UI framework                     |
| TypeScript                  | 5.x     | Type system                      |
| Vite                        | 8.x     | Build tooling                    |
| Cloudscape Design System    | 3.x     | AWS UI component library         |
| AWS Amplify                 | v6      | Authentication integration       |
| React Router                | v7      | Client-side routing (HashRouter) |
| `@badgateway/oauth2-client` | 2.x     | External OAuth2 PKCE flow        |

Exact dependency ranges are declared in `web/package.json`.

:::info[React 18]
The app mounts with `createRoot` from `react-dom/client`, so React 18 APIs such as `useId`, `useSyncExternalStore`, `useTransition`, and `useDeferredValue` are available.
:::

## Project Structure

```
web/src/
  App.tsx                 # Root shell, HashRouter, TopNavigation (Settings menu, profile menu)
  routes.tsx              # Centralized route table with lazyWithRetry (core + add-on + custom)
  config.ts               # Static config (APP_TITLE, APP_TITLE_PREFIX, DEV_API_ENDPOINT)
  synonyms.tsx            # Customizable display names (Asset, Database, Comment)
  index.tsx               # Entry point (createRoot)

  FedAuth/Auth.tsx        # Dual-mode authentication orchestrator

  addons/                 # Add-on web routes and navigation (addonRoutes.tsx, addonNavigation.ts)
  custom/                 # FORK EXTENSION POINT: a fork's routes, navigation, pages and services

  services/               # API and data services (ONLY place to import apiClient)
    APIService.ts         # Main API service (~40+ exports)
    addons/               # Add-on API calls (physnaAPIService.ts and the other add-ons')
    apiClient.ts          # Custom fetch wrapper (internal only)
    appCache.ts           # localStorage cache (replaces Amplify Cache)
    AssetUploadService.ts
    AssetVersionService.ts
    FileOperationsService.ts
    MetadataService.ts
    MetadataSchemaService.ts

  context/                # React Context providers
    AssetContext.ts        # Asset list state
    AssetDetailContext.ts  # Single asset detail with useReducer
    WorkflowContext.ts     # Workflow state

  pages/                  # Thin page wrappers (lazy-loaded)
  components/             # Domain/feature components
  visualizerPlugin/       # 3D/media viewer plugin system (viewers)
  layout/navigationRegistry.ts  # The one navigation registry: core + add-on + custom entries, placements
  layout/Navigation.tsx   # Left sidebar navigation (side entries)
  layout/useProfileMenuItems.ts # Top-bar profile menu items (profile entries, current page checked, then Sign out)
  styles/theme.css        # CSS custom properties for dark/light theme
  utils/authTokenUtils.ts # Dual-mode token utilities

  common/constants/       # Shared constants
    fileFormats.ts        # Preview file formats and .previewFile. pattern
    featuresEnabled.ts    # Feature flag name constants
    actions.ts            # Action name constants
  constants/
    uploadLimits.ts       # Upload limits (part sizes, file counts, preview size)
```

## Critical Rules

### Rule 1: All API Calls Through Service Layer

All API calls must go through service-layer files in `src/services/`. Components and pages must never import `apiClient` directly.

```typescript
// CORRECT -- import from a service file
import { fetchAssets, deleteAsset } from "../../services/APIService";
const result = await fetchAssets({ databaseId });

// WRONG -- never import apiClient in components or pages
import { apiClient } from "../../services/apiClient";

// WRONG -- never use fetch or axios directly
const response = await fetch("/api/databases");
```

The following service files are the only files that may import `apiClient`:

| Service File               | Responsibility                                  |
| -------------------------- | ----------------------------------------------- |
| `APIService.ts`            | General CRUD, auth, search, subscriptions, tags |
| `AssetUploadService.ts`    | Amazon S3 multipart upload operations           |
| `AssetVersionService.ts`   | Version management                              |
| `FileOperationsService.ts` | File operations                                 |
| `MetadataService.ts`       | Metadata CRUD                                   |
| `MetadataSchemaService.ts` | Schema management                               |

### Rule 2: Cloudscape Individual Imports

Always import Cloudscape components from their individual subpaths. Barrel imports cause the entire library to be bundled.

This applies to new imports. A new file, or a Cloudscape component newly imported into an existing file, uses a subpath import, even in a file that already imports from the barrel. Existing barrel imports stay as they are; do not convert them.

```typescript
// CORRECT -- tree-shakeable individual imports
import Button from "@cloudscape-design/components/button";
import Table from "@cloudscape-design/components/table";
import Header from "@cloudscape-design/components/header";

// WRONG -- imports entire library
import { Button, Table, Header } from "@cloudscape-design/components";
```

### Rule 3: HashRouter for Routing

VAMS uses `HashRouter`, meaning all URLs use the `/#/path` format. This is required for Amazon CloudFront and Application Load Balancer compatibility where all paths serve the same `index.html`.

```typescript
// CORRECT -- use React Router navigation
import { useNavigate } from "react-router-dom";
navigate("/databases/mydb/assets");

// WRONG -- do not use BrowserRouter
import { BrowserRouter } from "react-router-dom";
```

**Deep link URL patterns** (defined in `routes.tsx`):

| Route                                           | Component   | Deep Link Format                                          |
| ----------------------------------------------- | ----------- | --------------------------------------------------------- |
| `/databases/`                                   | `Databases` | `/#/databases/`                                           |
| `/databases/:databaseId/assets/:assetId`        | `ViewAsset` | `/#/databases/<dbId>/assets/<assetId>`                    |
| `/databases/:databaseId/assets/:assetId/file/*` | `ViewFile`  | `/#/databases/<dbId>/assets/<assetId>/file/<encodedPath>` |

File paths must be URL-encoded (`encodeURIComponent`). Version parameters: `?version=<fileVersionId>` or `?assetVersion=<assetVersionId>` (asset version takes priority). See [Web Interface - Deep Linking](../user-guide/web-interface.md#hash-based-urls-and-deep-linking) for the full reference.

### Rule 4: Lazy Load All Pages

Every page component in `routes.tsx` must be lazy-loaded for route-level code splitting, through `lazyWithRetry` from `src/utils/chunkLoadRecovery.ts`. It retries a page chunk that failed to download, then reloads the page once; if the chunk still cannot be downloaded, the page shows "This page could not be downloaded" with a Reload button.

```typescript
// CORRECT
const MyPage = lazyWithRetry(() => import("./pages/MyPage"));

// WRONG -- defeats code splitting
import MyPage from "./pages/MyPage";
```

### Rule 5: No Global State Library

VAMS uses React Context API with `useReducer` for shared state. Do not introduce Redux, Zustand, MobX, or any other global state library.

```typescript
// CORRECT
const MyContext = createContext<MyContextType | undefined>(undefined);

// WRONG
import { createStore } from "redux";
import create from "zustand";
```

## API Integration Pattern

### API Request Routing (base domain vs. direct API Gateway)

VAMS clients (both the web application and the VAMS CLI) reach the backend through **two distinct paths**, and understanding the split matters for deployment fronting and CORS:

-   **Bootstrap only — the base (static-website) domain `/api/*`:** The web app makes two requests to its own origin, both fetched from `window.location.origin` (the Amazon CloudFront distribution or ALB domain) with no `Authorization` header: `GET /api/amplify-config` at startup, and `GET /api/version`, which the signed-in shell's page footer reads to show the backend version. These are the endpoints that must be reachable through the web front. The amplify-config response includes the `api` field — the API Gateway invoke URL (stage-inclusive).
-   **Everything else — directly to Amazon API Gateway:** After bootstrap, `apiClient` sets its base URL to that `api` value (`config.api`, stored in `localStorage.api_path`) and sends **all** subsequent calls straight to the API Gateway endpoint — including `secure-config`, `auth/*`, `database/*`, and every data operation. These never traverse the web front.

The **VAMS CLI works the same way**: `vamscli setup` fetches `/api/amplify-config` from the base URL you provide, extracts the API Gateway URL, and issues all later commands directly against API Gateway.

```mermaid
graph LR
    subgraph "Base domain (CloudFront / ALB)"
        AC["GET /api/amplify-config<br/>GET /api/version<br/>(bootstrap only)"]
    end
    subgraph "Amazon API Gateway (execute-api)"
        REST["secure-config, auth/*,<br/>database/*, all data APIs"]
    end
    APP["Web app / VAMS CLI"] -->|"1. once, at startup"| AC
    APP -->|"2. everything else"| REST
```

:::info[Why this matters for ALB deployments and CORS]
Under an ALB deployment the front does **not** proxy `/api/*` — it issues an HTTP redirect to the API Gateway host. Because only the `amplify-config` and `version` requests use the front, only those two endpoints are fetched cross-origin (front origin → API Gateway host) and need an `Access-Control-Allow-Origin` header on their responses. All other calls go directly to API Gateway from the start, where the REST API's CORS (the OPTIONS preflight MOCK method and per-response CORS headers) applies uniformly. This keeps the fronting layer thin and avoids routing bulk API traffic (and CORS preflights) through the ALB redirect.
:::

### The Return Tuple Pattern

Most `APIService.ts` functions return `[boolean, data/errorMessage]` tuples. Failure is decided by the backend's `success` flag or by the request throwing (a non-2xx status), never by searching the response message for words such as "error": a success message can echo caller-chosen text, such as an asset ID.

```typescript
export const fetchSomething = async ({ databaseId }: { databaseId: string }) => {
    try {
        const response = await apiClient.get(`database/${databaseId}/something`);
        if (response?.success === false) {
            return [false, response?.message ?? response];
        }
        return [true, response?.message ?? response];
    } catch (error: any) {
        console.log(error);
        return [false, error?.message];
    }
};
```

### Consuming API Results

Always check the boolean flag before using the data:

```typescript
const result = await fetchAssets({ databaseId });
if (result === false || result[0] === false) {
    setError(result ? result[1] : "Unknown error");
    return;
}
const data = result[1];
```

:::warning[Never Assume Success]
The API service functions can return `false`, `[false, errorMessage]`, or `[true, data]`. Always check the result before processing.
:::

### Pagination

The backend uses `NextToken`-based pagination:

```typescript
let allItems: any[] = [];
let nextToken: string | null = null;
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

## Authentication System

VAMS supports two authentication modes, determined at runtime from the `/api/amplify-config` endpoint.

### Dual Auth Architecture

```mermaid
graph TD
    A["/api/amplify-config"] --> B["Auth.tsx decides mode"]
    B --> C["Cognito Mode"]
    B --> D["External OAuth2 Mode"]
    C --> E["Amplify v6 Auth"]
    D --> F["Custom TokenProvider + PKCE"]
    E --> G["getDualValidAccessToken()"]
    F --> G
    G --> H["apiClient injects auth header"]
```

The auth orchestrator in `src/FedAuth/Auth.tsx` selects the mode based on runtime configuration:

-   `window.DISABLE_COGNITO === true` -- External OAuth2 mode
-   `window.COGNITO_FEDERATED === true` -- Federated Cognito mode
-   Otherwise -- Standard Amazon Cognito mode

### Token Utilities

Always use the dual-mode token utilities for authentication. Never access Amplify Auth directly.

```typescript
import { getDualValidAccessToken, getDualAuthorizationHeader } from "../utils/authTokenUtils";

// Gets valid access token from whichever auth mode is active
const token = await getDualValidAccessToken();

// Gets authorization header for manual requests
const header = await getDualAuthorizationHeader();
```

## State Management

### Context Pattern

Follow the existing `AssetDetailContext.ts` pattern for new contexts:

```typescript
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
    dispatch: any;
};

export const MyContext = createContext<MyContextType | undefined>(undefined);
```

### Existing Contexts

| Context              | File                            | Purpose             |
| -------------------- | ------------------------------- | ------------------- |
| `AssetContext`       | `context/AssetContext.ts`       | Asset list state    |
| `AssetDetailContext` | `context/AssetDetailContext.ts` | Single asset detail |
| `WorkflowContext`    | `context/WorkflowContext.ts`    | Workflow state      |

:::note[Intentional Typos]
The filenames `AssetContex.ts` and `WorkflowContex.ts` are intentional legacy names. Never rename them.
:::

## Theme System

VAMS supports dark and light themes. The default theme is dark mode.

### How Theming Works

-   **`src/styles/theme.css`** defines CSS custom properties with dark/light variants
-   The `.awsui-dark-mode` class on `<body>` activates dark mode values
-   Cloudscape's `applyMode()` toggles the Cloudscape component dark mode
-   Users switch themes via the Settings dropdown in the top navigation
-   Theme preference is persisted to `localStorage`

### Using Theme-Aware Styles

When adding new styles, use CSS custom properties from `theme.css` or Cloudscape design tokens:

```scss
@use "@cloudscape-design/design-tokens" as awsui;

.my-container {
    padding: awsui.$space-l;
    color: awsui.$color-text-body-default;
}
```

:::tip[Dark Mode Compatibility]
Never hardcode colors or spacing that Cloudscape provides as design tokens. Use CSS custom properties from `theme.css` or Cloudscape tokens to ensure dark mode compatibility.
:::

## Configuration System

### Static Configuration

`src/config.ts` defines build-time settings through the `VAMSConfig` interface. Organizations should modify this file to match their branding and environment.

```typescript
interface VAMSConfig {
    APP_TITLE: string; // Browser tab title
    APP_NAME: string; // Short name in footer and UI references
    FOOTER_COPYRIGHT: string; // Footer copyright text (empty string hides footer)
    CUSTOMER_LOGO?: string; // Optional custom logo URL for sidebar navigation
    APP_TITLE_PREFIX: string; // Short prefix for browser tab titles (e.g. "VAMS - Databases")
    DEV_API_ENDPOINT: string; // API endpoint for local development
}
```

| Field              | Default                                   | Description                                                                                                                                                    |
| ------------------ | ----------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `APP_TITLE`        | `"VAMS - Visual Asset Management System"` | Displayed in the browser tab and login pages                                                                                                                   |
| `APP_NAME`         | `"Visual Asset Management System"`        | Short name used in the footer and logo alt text                                                                                                                |
| `FOOTER_COPYRIGHT` | `"(c) 2026, Amazon Web Services..."`      | Copyright text in the page footer. Set to empty string to hide the footer entirely.                                                                            |
| `CUSTOMER_LOGO`    | `undefined`                               | URL to a custom logo for the sidebar navigation header. Supports relative paths or absolute URLs. Leave undefined for the default VAMS logo.                   |
| `APP_TITLE_PREFIX` | `"VAMS"`                                  | Short prefix used in browser tab titles (e.g. "VAMS - Databases", "VAMS - myDb - My Asset"). Used by the `usePageTitle` hook to set `document.title`.          |
| `DEV_API_ENDPOINT` | `""`                                      | API endpoint for local development. Empty string uses same origin (production default). Set to an API Gateway URL or `http://localhost:8002/` for development. |

**Example customization:**

```typescript
const config: VAMSConfig = {
    APP_TITLE: "My Company - Asset Manager",
    APP_NAME: "My Company Asset Manager",
    FOOTER_COPYRIGHT: "(c) 2026, My Company. All rights reserved.",
    CUSTOMER_LOGO: "/my-company-logo.png",
    APP_TITLE_PREFIX: "MyCompany",
    DEV_API_ENDPOINT: "",
};
```

### Runtime Configuration

Configuration is loaded at startup in two stages:

1. `GET /api/amplify-config` -- Cached in `appCache`, configures Amplify v6
2. `GET /api/secure-config` -- Additional config requiring authentication

Access runtime config through `appCache`:

```typescript
import { appCache } from "../services/appCache";

const config = appCache.getItem("config");
```

### Feature Flags

Feature flags are stored in `config.featuresEnabled` as an array of strings:

```typescript
const config = appCache.getItem("config");
if (config?.featuresEnabled?.includes("LOCATIONSERVICES")) {
    // Enable map features
}
```

Known feature flags:

| Flag               | Purpose                                                                                                         |
| ------------------ | --------------------------------------------------------------------------------------------------------------- |
| `LOCATIONSERVICES` | Map and geospatial features                                                                                     |
| `NOOPENSEARCH`     | Disable OpenSearch-dependent features                                                                           |
| `ALLOWUNSAFEEVAL`  | Required for certain 3D file visualizer viewers                                                                 |
| `VECTORSEARCH`     | Natural-language (vector) search mode                                                                           |
| `ZIPDOWNLOADS`     | Download as Zip and the Download Queue                                                                          |
| `AUDITLOGSEARCH`   | Audit Log Search page (present unless `app.auditLogging.search.enabled` is false)                               |
| `RUNTIMEBUCKETS`   | Asset buckets registered at run time (present only when `app.assetBuckets.runtimeRegistration.enabled` is true) |

### Display Name Customization (Synonyms)

VAMS uses a synonym system to make entity display names customizable. The file `src/synonyms.tsx` defines configurable display names for core entity types. Organizations can change these values to match their terminology (for example, renaming "Asset" to "Model" or "Database" to "Repository").

**Available synonyms:**

| Key         | Default       | Usage                                                   |
| ----------- | ------------- | ------------------------------------------------------- |
| `Asset`     | `"Asset"`     | Title case singular (headers, labels, modal titles)     |
| `Assets`    | `"Assets"`    | Title case plural (page titles, navigation, tab labels) |
| `asset`     | `"asset"`     | Lowercase singular (inline text, descriptions, errors)  |
| `assets`    | `"assets"`    | Lowercase plural (placeholders, descriptions)           |
| `Database`  | `"Database"`  | Title case singular                                     |
| `Databases` | `"Databases"` | Title case plural                                       |
| `database`  | `"database"`  | Lowercase singular                                      |
| `databases` | `"databases"` | Lowercase plural                                        |
| `Comment`   | `"Comment"`   | Title case singular (Comments tab feature only)         |
| `Comments`  | `"Comments"`  | Title case plural (Comments tab feature only)           |
| `comment`   | `"comment"`   | Lowercase singular (Comments tab feature only)          |
| `comments`  | `"comments"`  | Lowercase plural (Comments tab feature only)            |

:::info[Web UI Only]
Synonyms affect **only the web interface display text**. They do not change API request or response payloads, backend behavior, CLI output, or any data stored in Amazon DynamoDB. The backend API and CLI will continue to use the original terms ("Asset", "Database", "Comment") regardless of synonym configuration.
:::

**Usage rules:**

1. **All user-visible text** that mentions "Asset", "Database", or "Comment" (the Comments tab feature) must use the `Synonyms` import instead of hardcoded strings.
2. **Match the casing** of the original text to the correct synonym key (`Synonyms.Asset` for title case, `Synonyms.asset` for lowercase).
3. **Do not use Synonyms** for API body values, variable names, property names, type names, route paths, or internal identifiers -- only for display text.
4. **Comment synonyms** apply only to the Comments tab feature (adding/editing/deleting comments on assets). The word "Comment" in other contexts (like version comment fields) should remain hardcoded.

```typescript
import Synonyms from "../../synonyms";

// Headers and labels -- use title case synonyms
<Header>{Synonyms.Assets}</Header>
<FormField label={`${Synonyms.Asset} Name`}>

// Descriptions and inline text -- use lowercase synonyms
<p>{`Select the ${Synonyms.database} to continue`}</p>
placeholder={`Search ${Synonyms.assets} and files...`}

// Error messages
setError(`${Synonyms.Asset} not found`);

// Template literals for compound text
header={`Create New ${Synonyms.Asset} Version`}
description={`Please provide a reason for archiving this ${Synonyms.asset}.`}

// WRONG -- do not use Synonyms in API body values
const body = { entityName: "Asset" }; // Keep hardcoded for API
```

## Shared Constants

Shared literal values (file format lists, file-name patterns, upload limits) are defined once in dedicated constants files. Always import these constants instead of redefining the literal values in components or pages, so all usages can be found and changed in one place.

| File                                  | Defines                                                                      |
| ------------------------------------- | ---------------------------------------------------------------------------- |
| `common/constants/fileFormats.ts`     | `previewFileFormats` (allowed preview extensions), `PREVIEW_FILE_PATTERN`    |
| `constants/uploadLimits.ts`           | Upload part sizes, file counts, retry attempts, `MAX_PREVIEW_FILE_SIZE`      |
| `common/constants/featuresEnabled.ts` | Feature flag name constants                                                  |
| `common/constants/authRoutes.ts`      | Allowed-API-routes cache key/TTL, `isApiRouteAllowed()` helper               |
| `common/constants/apiKeys.ts`         | `USER_API_KEY_MAX_EXPIRATION_DAYS` (mirrors the backend `models/apiKeys.py`) |

### Preview File Constants

`common/constants/fileFormats.ts` is the single source of truth for the file-level preview file pattern and the allowed preview image extensions:

```typescript
import { previewFileFormats, PREVIEW_FILE_PATTERN } from "../../common/constants/fileFormats";

// Check whether a file is a preview file ({baseFile}.previewFile.{ext})
const isPreview = fileName.includes(PREVIEW_FILE_PATTERN);

// Validate a preview file extension
const isAllowed = previewFileFormats.includes(fileExt);
```

For a file-level preview file each extension is the text **after** a `.previewFile.` marker, up to the next marker, not the text after the last dot: `model.gltf.previewFile.p.png` has the extension `.p.png`, and `m.glb.previewFile.png.previewFile.webp` has `.png` and `.webp`. Every one must be an allowed preview extension, so the last one, which the file itself carries, always is. `utils/fileExtensionValidation.ts` exposes `getPreviewFileExtension()` and `isPreviewExtensionAllowed()` for this, and `validateFiles()` applies them to every preview file whether or not the database restricts extensions. Use those helpers rather than `getFileExtension()`, which reads the last dot and would accept a name the API rejects.

`constants/uploadLimits.ts` re-exports `previewFileFormats` as `ALLOWED_PREVIEW_EXTENSIONS` alongside the upload limit values, so upload code can import everything from one place.

:::note[Backend Mirror]
The preview file pattern and allowed preview extensions are mirrored in the backend at `backend/backend/common/s3PathPatterns.py` (`PREVIEW_FILE_PATTERN`, `ALLOWED_PREVIEW_FILE_EXTENSIONS`). Keep the two in sync when changing them.
:::

## Adding New Pages and Components

### Adding a New Page

1. Create the page component in `src/pages/`:

    ```tsx
    import React from "react";
    import MyComponent from "../components/myfeature/MyComponent";

    const MyPage: React.FC = () => <MyComponent />;
    export default MyPage;
    ```

2. Add the lazy import and route in `src/routes.tsx`:

    ```typescript
    const MyPage = lazyWithRetry(() => import("./pages/MyPage"));

    // In routeTable array:
    {
        path: "/myfeature",
        Page: MyPage,
        active: "#/myfeature/",
    },
    ```

3. Add a navigation entry in `src/layout/navigationRegistry.ts` if needed. An entry renders in the side navigation by default; `placement: "profile"` puts a page that belongs to the signed-in user (such as API Key Management) in the top-bar profile menu instead.

The route is automatically permission-filtered via the `webRoutes()` API call. The backend must also allow the route in the Casbin policy.

The route table and the navigation are composed in the order core, add-on, custom: `routes.tsx` appends `addonRouteTable` (`src/addons/addonRoutes.tsx`) and then `customRouteTable` (`src/custom/customRoutes.tsx`) to its core routes. `layout/navigationRegistry.ts` places the two add-on lists from `src/addons/addonNavigation.ts` among its core entries, `addonNavMainSections` in the main menu after **Orchestrate & Automate** and `addonNavAdminSections` in the admin area after the core **Admin - ...** sections, and `customNavSections` (`src/custom/customNavigation.ts`) after everything. Each placement keeps that order: the side navigation renders the `side` entries (the default) and the top-bar profile menu the `profile` entries, both filtered by the same batched `web`-route check. A link may also set `requiresApiRoute: { method, path }`, which shows it only when the API's allowed-routes listing allows that route; the link is hidden while the listing is unknown, and the API still enforces every call. See [Navigation placement](customizing-vams.md#navigation-placement). The custom lane ships empty. An add-on page is declared in the add-on files, and a fork's in the custom files ([Extending VAMS in a Fork](customizing-vams.md)), so neither edits the core files. Their routes and links pass through the same `web`-constraint filter as core ones, and a path that repeats an earlier route's path never replaces the core page, because the earlier route matches first. A route or navigation entry can carry `featuresEnabledRestriction`, the feature switches that must all be enabled for it to exist: `routeTableFor()` in `routes.tsx` keeps only the routes whose switches the deployment meets; `AppRoutes` mounts those, sends them to the web-route check, runs the check again when the switches arrive after sign-in or on Retry, and uses only the latest check's answer. The navigation registry drops entries the same way, and the side navigation and profile menu check again when the switches arrive. `useFeaturesEnabled()` (`src/context/RuntimeConfigContext.ts`) gives a component the deployment's switches and updates when they change.

### Component Template

```tsx
import React, { useState, useEffect, useCallback } from "react";
import { useParams } from "react-router-dom";
import Box from "@cloudscape-design/components/box";
import Header from "@cloudscape-design/components/header";
import SpaceBetween from "@cloudscape-design/components/space-between";
import Table from "@cloudscape-design/components/table";
import Synonyms from "../../synonyms";
import { fetchSomething } from "../../services/APIService";

const MyComponent: React.FC = () => {
    const { databaseId } = useParams();
    const [loading, setLoading] = useState(true);
    const [items, setItems] = useState<any[]>([]);

    const fetchData = useCallback(async () => {
        setLoading(true);
        try {
            const result = await fetchSomething({ databaseId });
            if (result === false || result[0] === false) {
                return;
            }
            setItems(result[1] || result);
        } finally {
            setLoading(false);
        }
    }, [databaseId]);

    useEffect(() => {
        fetchData();
    }, [fetchData]);

    return (
        <SpaceBetween size="l">
            <Header variant="h1">{Synonyms.Assets}</Header>
            <Table loading={loading} items={items} columnDefinitions={[]} />
        </SpaceBetween>
    );
};

export default MyComponent;
```

## Content Security Policy and Inline Scripts

The VAMS web app ships with a Content Security Policy generated at deploy time by `infra/lib/helper/security.ts` and embedded in the static-web nested stack's response headers. The policy allows the inline `<script>` blocks in `web/index.html` by SHA-256 hash and is restrictive elsewhere (`default-src 'none'`, `object-src 'none'`, `frame-ancestors 'self'` for same-origin framing only, HTTPS upgrades, etc.).

### `script-src` allows inline scripts by hash

`script-src` carries a SHA-256 hash for each inline `<script>` block in `web/index.html` and includes `'unsafe-inline'` in no configuration, so an injected inline script is blocked. A hash covers the exact text of its block, so editing or reformatting an inline block in `web/index.html` requires regenerating the hashes with `web/scripts/cspInlineScriptHashes.js` and updating `infra/lib/helper/cspInlineScriptHashes.ts` with its output; `infra/test/web/cspInlineScriptHashes.test.ts` fails on drift.

Browsers ignore `'unsafe-inline'` whenever a hash source is also present, so the keyword would permit nothing alongside the hashes, and a `scriptSrc` entry carrying it in `infra/config/csp/cspAdditionalConfig.json` is skipped with a warning at synth. An add-on viewer that frames a third-party origin, such as Physna's hosted viewer, loads under that origin's own policy and needs only the `frame-src` and `connect-src` entries described in [Add-on origins](#add-on-origins). See [Security Architecture](../architecture/security.md#content-security-policy-csp) for the full directive list.

### `app.webUi.allowUnsafeEvalFeatures`

Controls whether `'unsafe-eval'` is added to `script-src`. Some viewer plugins depend on WebAssembly runtimes that compile JavaScript at runtime and require this relaxation — notably the Needle USD WASM viewer, the SuperSplat Editor, the ThatOpen IFC BIM viewer, the Three.js CAD viewer for STEP/IGES/BREP files, and add-on viewers that need it (see the [Add-ons Overview](addons-overview.md)). When this flag is `false` (the default), those viewers will not initialize. Enable only if your security posture allows it.

### `worker-src` and viewer web workers

The base policy sets `worker-src 'self' blob: data:`. A viewer that decodes in a web worker ships the worker as a content-hashed file under the web app's own `assets/` path and creates it with `new Worker(new URL("./worker.ts", import.meta.url), { type: "module" })`, which `'self'` permits. The TIFF/TGA Image Viewer does this and needs no `cspAdditionalConfig.json` entry, no `blob:` script and no `allowUnsafeEvalFeatures`. See [Viewer Plugin Development](viewer-plugins.md#decoding-in-a-web-worker-optional).

### Add-on origins

When add-ons that embed external content are enabled, CSP is extended dynamically. For example, with the Physna add-on enabled the configured `apiBaseEndpoint` origin is added to both `frame-src` (so the Physna hosted viewer can be loaded in an iframe) and `connect-src` (so any auxiliary fetches to Physna succeed). Each other add-on lists the sources it adds on its own pages (see the [Add-ons Overview](addons-overview.md)). Add-on sources come from `addonCspSources()` in `infra/lib/nestedStacks/addon/addonCsp.ts`. See `generateContentSecurityPolicy()` in `infra/lib/helper/security.ts` for the full set of conditional rules.

## Anti-Patterns

| Anti-Pattern                                       | Correct Approach                                         |
| -------------------------------------------------- | -------------------------------------------------------- |
| Import `apiClient` in components                   | Import from `APIService.ts` or other service files       |
| Barrel import from `@cloudscape-design/components` | Use individual subpath imports                           |
| Use `BrowserRouter`                                | Use `HashRouter`                                         |
| Eagerly import page components                     | Use `lazyWithRetry()` in `routes.tsx`                    |
| Add Redux, Zustand, or MobX                        | Use React Context + `useReducer`                         |
| Use `Amplify Cache`                                | Use `appCache` from `src/services/appCache.ts`           |
| Access Amplify Auth directly                       | Use `getDualValidAccessToken()` from `authTokenUtils.ts` |
| Hardcode "Asset" or "Database" strings             | Use `Synonyms` from `src/synonyms.tsx`                   |
| Use `console.error` for logging                    | Use `console.log` (match existing convention)            |

## Next Steps

-   [Viewer Plugin Development](viewer-plugins.md) -- Building custom file viewers
-   [Backend Development](backend.md) -- API handler patterns
-   [CDK Infrastructure](cdk.md) -- Frontend deployment configuration
-   [Extending VAMS in a Fork](customizing-vams.md) -- Adding pages, routes and navigation in fork-owned files that upstream does not edit
