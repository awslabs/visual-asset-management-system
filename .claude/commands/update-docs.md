Update VAMS documentation based on recent code changes.

## Instructions

1. Run `git diff --name-only HEAD~5` (or appropriate range) to identify recently changed source files
2. For each changed file, determine which documentation pages need updating using the mapping in `documentation/CLAUDE.md`
3. Read the changed source files to understand what changed
4. Update the corresponding documentation pages in `documentation/docusaurus-site/docs/` following the writing style in `documentation/CLAUDE.md`
5. If a new feature was added, update `documentation/docusaurus-site/docs/overview/features.md`
6. If a new API endpoint was added, update **both** the relevant `documentation/docusaurus-site/docs/api/` page **and** `documentation/VAMS_API.yaml` — these are two independent sources of truth that must stay in sync
7. If a new CLI command was added, update `documentation/docusaurus-site/docs/cli/commands/<group>.md` (and `cli/command-reference.md` / `sidebars.ts` if it is a new command group)
8. If configuration options changed, update `documentation/docusaurus-site/docs/deployment/configuration-reference.md`
9. If a new page was added, update `documentation/docusaurus-site/sidebars.ts`
10. Build and verify: `cd documentation/docusaurus-site && npm run build`
11. Report what was updated and any pages that may need manual review (e.g., screenshots)

## Important writing-style notes:

-   Follow the writing style in `documentation/CLAUDE.md`: AWS-doc tone, fully qualified AWS service names, present-tense framing (describe current behavior — no "previously"/"now defaults to"/version-relative phrasing outside `deployment/update-the-solution.md` and `additional/revisions.md`)
-   Never hardcode version numbers; never reference other AWS solutions by name

## Important Docusaurus syntax notes:

-   Admonitions use `:::note` / `:::warning` / `:::tip` / `:::danger` / `:::info` (NOT MkDocs `!!!`)
-   Curly braces in text must be escaped as `\{variable\}` outside code blocks
-   Images reference `/img/` path (maps to `static/img/`)
-   New pages must be added to `sidebars.ts`
-   Architecture diagrams drawn in draw.io follow the convention in `documentation/CLAUDE.md` Writing Style item 10: an uncompressed draw.io source in `documentation/diagrams/source/drawio/<key>.drawio`, one PNG export with identical bytes in `documentation/diagrams/`, `documentation/docusaurus-site/static/img/` and `documentation/docusaurus-site/docs/assets/images/diagrams/`, embedded as `![Alt text](/img/<key>.png)` inside the section it illustrates, ahead of that section's subsections and of any Mermaid block in it (directly under the heading, or after the text that introduces the section). Detail diagrams carry numbered badges and a description panel; a feature's all-up overview diagram instead follows the main VAMS architecture diagram (large icons and labelled flows, no badges or panel) and is embedded where the feature is introduced, with its detail diagrams in the sections they illustrate. A feature diagram keeps only pre-existing resources in `AWS VAMS (Existing)`, draws what the feature adds outside it and an integrated external system in its own box, and labels each icon with the service's full AWS or Amazon name and a short functional name; a black-background variant, keyed `<key>_dark`, keeps the same cells, follows the same export convention and is not embedded. When the architecture a diagram shows changes, update the source and re-export all three copies

## Key source-to-doc mappings:

-   `backend/backend/handlers/` → `docs/api/` pages
-   `backend/backend/models/` → `docs/api/` pages (request/response models)
-   `infra/config/config.ts` → `docs/deployment/configuration-reference.md`
-   `infra/lib/nestedStacks/vpc/`, VPC-attached resources (interface endpoints, Lambda VPC placement, AWS Batch/Amazon ECS/Amazon EKS compute environments, Amazon EFS mount targets, load balancers, OpenSearch domains) and `app.useGlobalVpc` → the CIDR and IP planning in `docs/architecture/networking.md` and the IP-address column of the Subnet Requirements table in `docs/deployment/configuration-reference.md`; re-derive the figures and check whether the low-end and high-end VPC ranges still hold
-   `infra/lib/lambdaBuilder/` → `docs/architecture/aws-resources.md`
-   `infra/lib/nestedStacks/storage/` → `docs/architecture/data-model.md`
-   `web/src/visualizerPlugin/config/viewerConfig.json`, `addonViewerConfig.json` → `docs/additional/viewer-plugins.md`, `docs/developer/viewer-plugins.md`, `docs/concepts/viewers.md`
-   Add-on and custom lane files (`backend/backend/common/addon*.py`, `backend/backend/custom/`, `backend/backend/models/addon/`, `infra/common/addon*.ts`, `infra/common/custom*.ts`, `infra/lib/nestedStacks/addon/`, `infra/lib/nestedStacks/custom/`, `web/src/addons/`, `web/src/custom/`, `tools/VamsCLI/vamscli/addon_constants.py`, `custom_constants.py`) → `docs/developer/customizing-vams.md` (the lane table) and `docs/developer/addons-overview.md` (the add-on definition and table)
-   `backend/backend/common/constants.py` object types and constraint fields → `docs/concepts/permissions-model.md`, `docs/api/auth.md`, the `objectType` schemas in `documentation/VAMS_API.yaml`, `docs/architecture/security.md` (Tier 2 list and Constraint Fields table), `docs/developer/backend.md` and `.claude/commands/generate-permissions.md` (the full list is the "New permission object type or constraint field" row in `documentation/CLAUDE.md`)
-   `documentation/permissionsTemplates/` → the pages in the "New or changed permission template" row in `documentation/CLAUDE.md`
-   `tools/VamsCLI/vamscli/commands/` → `docs/cli/commands/<group>.md`, `docs/cli/command-reference.md`
-   `CHANGELOG.md` → `docs/additional/revisions.md`
-   `backendPipelines/`, `infra/lib/nestedStacks/pipelines/` → `docs/pipelines/` pages (+ `docs/deployment/configuration-reference.md` for pipeline config options)
-   `infra/lib/nestedStacks/storage/` (S3 buckets, DynamoDB tables, log groups) → also `docs/deployment/uninstall.md` (removal policy + custom-name collision flags)
-   `backend/backend/handlers/osVectorSearch/`, `backend/backend/common/vectorsearch/`, `infra/lib/nestedStacks/searchAndIndexing/` (vector indexing construct) → `docs/concepts/vector-search.md`, `docs/api/search.md`, `docs/architecture/details.md` (indexing flow)
-   `backendPipelines/system/`, `infra/lib/nestedStacks/pipelines/system/` → `docs/pipelines/system-pipelines.md`, `docs/pipelines/system-genai-metadata.md`
-   `infra/common/vamsAppFeatures.ts` → the feature-flag tables in `docs/overview/features.md` and `docs/architecture/details.md` (every enum member must appear in both)
-   The asset capability lane files (`backend/backend/common/assetCapabilities.py`, `backend/backend/common/addonAssetCapabilities.py`, `backend/backend/custom/customAssetCapabilities.py`, `infra/common/assetCapabilities.ts`, `infra/common/addonAssetCapabilities.ts`, `infra/common/customAssetCapabilities.ts`) and `infra/lib/helper/assetCapabilityAvailability.ts` → the "Asset capabilities" row of the lane table and the "Asset capabilities" section in `docs/developer/customizing-vams.md`, `docs/concepts/assets.md`, and the capability fields in `docs/api/assets.md`, `docs/api/authentication.md` (`GET /secure-config`) and `VAMS_API.yaml`
-   `backend/backend/common/workflows/systemRecords.py` → `docs/pipelines/system-pipelines.md`, `docs/concepts/pipelines-and-workflows.md`, `docs/api/pipelines.md`, `docs/api/workflows.md`
-   An add-on's own code (`backend/backend/handlers/addon/<addon>/`, `infra/lib/nestedStacks/addon/<addon>/`, `web/src/addons/<addon>/`, its CLI group under `tools/VamsCLI/vamscli/commands/addon/`) → the add-on's own pages in the sidebar's Add-ons category (`docs/developer/addon/<addon>.md`, or the `docs/developer/addon/<addon>/` folder), which document its web interface, resources, teardown, permissions, feature flags and CLI; core pages take only the registry and rule-mandated entries the "New or reclassified add-on" row of `documentation/CLAUDE.md` lists, and a core user guide never describes an add-on page, linking at most once, without naming an add-on, to `docs/developer/addons-overview.md`. The add-on's own `CLAUDE.md` files name its page set
