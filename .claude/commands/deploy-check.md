# Pre-Deployment Validation Check

Run a comprehensive set of validation checks before deploying VAMS. Reports results as a checklist with details on any failures.

## Instructions

You are running pre-deployment validation for the VAMS project. Execute each check in sequence and report results.

### Checks to Run

Run these validation checks. For each check, report PASS or FAIL with details.

#### 1. Config Validation

The configuration file is `infra/config/config.json` unless $ARGUMENTS names another one (for example `config.staging.json`), which is the value the deployment passes as CDK context `configFile`. A name or relative path resolves relative to `infra/config/`. Use that file for every check below and report its path in the results.

Read the configuration file and verify it contains all required fields:

**Required top-level fields:**

-   `name` (string, non-empty)
-   `env` with `coreStackName`, `account`, `region`
-   `app` with nested configuration objects

**Required app fields:**

-   `app.authProvider` with `useCognito`
-   `app.useGlobalVpc` with `enabled`
-   `app.govCloud` with `enabled`
-   `app.useKmsCmkEncryption` with `enabled`
-   `app.pipelines` (object with pipeline enablement flags)
-   `app.metadataSchema` with auto-load flags

Check for common config mistakes:

-   Empty `account` or `region` values
-   `coreStackName` containing spaces or special characters
-   `region` not matching a valid AWS region pattern

For each add-on enabled under `app.addons`, also run the checks in the "Deploy checks" section of that add-on's own `CLAUDE.md`, beside its nested stack under `infra/lib/nestedStacks/addon/<addon>/`, and report them under Config Validation.

#### 2. CDK Synth

```bash
cd infra && npx cdk synth --quiet -c configFile=<file> 2>&1
```

`<file>` is the configuration file from check 1 (`config.json` when none was named). This validates that all CDK TypeScript compiles and generates valid CloudFormation. Check exit code for success.

If it fails, report the error output focusing on:

-   TypeScript compilation errors
-   Missing imports or references
-   Invalid construct configurations
-   CloudFormation validation errors

#### 3. Lint Check

Always run lint from the **repo root** (the root `package.json` scripts target `web/src`, `infra/lib`, `infra/bin`, `infra/test`, and the release automation CDK app's `lib`, `bin` and `test` under `tools/VamsReleaseAutomation/cicd/pipeline/`):

```bash
npm run lint 2>&1
```

Report any ESLint errors. Warnings are acceptable but errors must be fixed.

#### 4. Prettier Check

Always run prettier from the **repo root**:

```bash
npm run prettier-check 2>&1
```

Report any formatting violations. These should be fixed with `npm run prettier-fix` (also from the repo root).

#### 5. Backend Python Tests

```bash
cd backend && python -m pytest --tb=short -q 2>&1
```

Report:

-   Total tests run
-   Tests passed
-   Tests failed (with short traceback)
-   Tests skipped

If pytest is not installed or fails to run, report the setup issue.

When the change touches a `pyproject.toml`, `uv.lock` or exported `requirements*.txt`, also run the CI dependency audit from the repository root with the uv version the projects require on `PATH` (`PIP_AUDIT_VERSION` is the value in `.github/workflows/ci.yml`):

```bash
PIP_AUDIT_VERSION=<version from ci.yml> python3 .github/scripts/python_dependency_audit.py
```

Report a stale lock, a stale export or an advisory as a FAIL.

#### 6. CLI Tests

```bash
cd tools/VamsCLI && python -m pytest --tb=short -q 2>&1
```

Report same metrics as backend tests.

#### 7. Frontend Build

```bash
cd web && npm run build 2>&1
```

This validates that the React/TypeScript frontend compiles (Vite build) without errors. Check for:

-   Missing imports
-   Build warnings (report but don't fail)

If the build runs out of memory, use `npm run build.lowmem`.

The Vite build transpiles TypeScript without type-checking it, so it does not report TypeScript type errors. After the build, run the type check:

```bash
cd web && npm run typecheck 2>&1
```

Report the number of TypeScript errors `npm run typecheck` (`tsc --noEmit`) prints, and the files they are in, but do not fail the check on them.

#### 8. Cross-Reference Validation

Perform these static checks without running commands:

**Handler-to-CDK mapping**: For each Python handler file in `backend/backend/handlers/`, verify there is a corresponding Lambda builder function in `infra/lib/lambdaBuilder/` that references it. Two lanes are built elsewhere: an add-on handler under `handlers/addon/` is built by its add-on nested stack under `infra/lib/nestedStacks/addon/`, and a fork handler under `handlers/custom/` by `infra/lib/nestedStacks/custom/customResources.ts` (empty upstream, so upstream has no `handlers/custom/` handler to map).

**API route completeness**: Verify that every route registered through an `attachFunctionToApi(` call under `infra/lib/` references a Lambda function that exists, and that each registered route has a matching `ApiRoute` constant in `backend/backend/common/apiRoutes.py` (in a category group array), in `common/addonApiRoutes.py` (`ADDON_ROUTES`) for an add-on route, or in `custom/customApiRoutes.py` (`CUSTOM_ROUTES`) for a route the custom stack registers. The calls are not confined to the two API builder stacks: the search stack and add-on stacks such as the Physna one register their own routes, and `rest-api-gateway-construct.ts` registers `/api/amplify-config` and `/api/version` with `registry.register(` directly. `infra/test/api/apiRouteBackendCdkParity.test.ts` asserts the same pairing against the synthesized REST API.

**Resource name resolution**: Spot-check that non-pipeline handlers resolve table/bucket/log-group names via `get_table_name(ResourceKeys.*)` (`AddonResourceKeys.*` from `common.addonResourceNames` for an add-on handler) / `get_bucket_name` / `get_log_group_name` from `common.resourceNames` (not hardcoded names), and that any handler-specific env vars set in CDK Lambda builders match the `os.environ` calls in the corresponding Python handlers.

**Config template consistency**: Verify any config fields present in the configuration file from check 1 also exist in all three templates (`config.template.commercial.json`, `config.template.govcloud.json`, `config.template.eusovereign.json`).

#### 9. Vector Search and Amazon Bedrock Prerequisites

Read `infra/config/config.json`. An absent `app.vectorSearch` or `app.vectorSearch.enabled` resolves to enabled only when `app.pipelines.useSystemGenAiMetadata.enabled` and `.autoRegisterAutoTriggerOnFileUpload` are `true`, `.autoRegisterWithVAMS` is not `false`, and `app.govCloud.enabled` is not `true`; otherwise it resolves to disabled with a warning. Report which way it resolves. When `app.vectorSearch.enabled` is `true`, set or resolved, verify:

-   `app.pipelines.useSystemGenAiMetadata.enabled`, `.autoRegisterWithVAMS`, and `.autoRegisterAutoTriggerOnFileUpload` are all `true` (configuration validation throws otherwise)
-   `app.pipelines.useSystemGenAiMetadata.bedrockModels.embeddingModelId` is non-empty and `bedrockModels.embeddingDimensions` is a positive integer the model supports; `app.vectorSearch.indexingConcurrency` is an integer from 2 to 1000 (checked while the SYSTEM GenAI metadata pipeline is on and registered)
-   When `app.pipelines.useSystemGenAiMetadata.useGenAiAnalysis` is `true` (the default), `bedrockModels.analysisModelId` is non-empty and its prefix matches the partition (`global.` only in `aws`; `us-gov.` only in `aws-us-gov`; `us.` is accepted in both — in `aws-us-gov` configuration validation emits a warning to verify the profile exists there, not a failure)
-   `app.pipelines.useSystemGenAiMetadata.bedrockGuardrail` has both `guardrailIdentifier` and `guardrailVersion` set, or both empty; `bedrockGuardrail.create.enabled` is not `true` while `guardrailIdentifier` is set; `create.promptAttackInputStrength` is `LOW`/`MEDIUM`/`HIGH` and `create.piiFilter` is `off`/`anonymize`/`block`. A guardrail is created (`create.enabled`) or named (`guardrailIdentifier`) whenever the pipeline calls Amazon Bedrock (`useGenAiAnalysis` or vector search on); configuration validation refuses the configuration otherwise, in every partition, also with vector search off
-   The Region is in the `aws` or `aws-us-gov` partition: configuration validation refuses vector search in every other partition (`VECTOR_SEARCH_PARTITIONS`; DynamoDB vector search is not offered in `aws-eusc`)
-   `app.pipelines.useSystemGenAiMetadata.useFargateRenderer` is `false` unless `app.useGlobalVpc.enabled` is `true`

Model access is account state that `cdk synth` cannot see. When AWS credentials for the target account are available, check both models:

```bash
aws bedrock get-foundation-model-availability --model-id <bedrockModels.analysisModelId-without-profile-prefix> --region <region>
aws bedrock get-foundation-model-availability --model-id <bedrockModels.embeddingModelId> --region <region>
```

Report `agreementAvailability.status`, `authorizationStatus`, and `entitlementAvailability`. An Anthropic analysis model whose use-case form has not been submitted reports it as not entitled; the first uploads would then fail with `BedrockAccessDenied` (attributes still written). Report PASS only when both models are available or the feature is disabled.

#### 10. Release Automation Checks

Run these when the change touches `tools/VamsReleaseAutomation/`, its documentation pages under `documentation/docusaurus-site/docs/deployment/release-automation/` and `productionizing/`, `.kiro/steering/RELEASE_AUTOMATION_WORKFLOW.md` or `.claude/commands/release-automation.md`. Both run offline, with no AWS calls.

```bash
cd tools/VamsReleaseAutomation && pip install -e '.[dev]' && make check 2>&1
cd tools/VamsReleaseAutomation/cicd/pipeline && npm ci --ignore-scripts && npm run typecheck && npm test 2>&1
```

`make check` runs the engine, guard, script, IAM and CI tests, then the parse, ledger-template, identical-copy, doc-command, agent-policy, FILES.md, link and neutrality checks; report each step that prints `FAILED`. The pipeline `npm test` includes the cdk-nag "no unsuppressed finding" test.

### Report Format

Present results as a markdown checklist:

```
## Pre-Deployment Validation Results

- [x] Config Validation - PASS
- [x] CDK Synth - PASS
- [ ] CDK Lint - FAIL: 3 errors found
  - `src/file.ts:42` - unused variable 'x'
  - `src/file.ts:88` - missing return type
  - `src/file.ts:120` - prefer const
- [x] CDK Prettier - PASS
- [x] Backend Tests - PASS (47 passed, 2 skipped)
- [ ] CLI Tests - FAIL (12 passed, 1 failed)
  - `test_constraint.py::test_validate_template` - AssertionError
- [x] Frontend Build - PASS (warnings: 3)
- [x] Cross-Reference Validation - PASS

### Summary
6/8 checks passed. 2 issues need attention before deployment.

### Failures Detail
[Detailed output of each failure]
```

### Handling Failures

For each failure:

1. Show the relevant error output
2. Suggest the likely fix
3. If the fix is straightforward (e.g., lint auto-fix), offer to run it

Common fixes:

-   **Lint errors**: `npm run lint-fix` (from repo root)
-   **Prettier errors**: `npm run prettier-fix` (from repo root)
-   **Type errors**: Show the file and line that needs fixing
-   **Test failures**: Show the failing test and traceback

### Running Checks

Execute checks sequentially since some depend on others (e.g., CDK synth will catch compile errors that lint might also catch). Run each check regardless of whether previous checks pass or fail, so the user gets a complete picture.

If a check cannot be run (e.g., tool not installed), report it as SKIP with instructions for setup:

-   Python: `pip install -r backend/requirements.txt` (plus `backend/requirements-dev.txt` for tests)
-   Node: `cd infra && npm install`
-   Frontend: `cd web && npm install`

## Workflow

1. Run all checks in order
2. Collect results
3. Present the checklist report
4. Offer to fix any auto-fixable issues
5. If $ARGUMENTS contains "fix", automatically apply auto-fixes for lint/prettier issues. Any other word in $ARGUMENTS that ends in `.json` is the configuration file for check 1

## User Request

$ARGUMENTS
