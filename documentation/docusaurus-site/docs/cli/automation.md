# Automation and Scripting

VamsCLI is designed for programmatic use in scripts, CI/CD pipelines, and bulk operations. This page covers JSON output mode, scripting patterns, CI/CD integration, pagination, and error handling.

## JSON Output Mode

Every VamsCLI command that produces output supports the `--json-output` flag. When enabled, the command outputs a single JSON object to stdout with no formatting, status messages, or color codes -- making it safe to parse with tools like `jq`.

```bash
vamscli database list --json-output
```

:::note[Behavior Differences in JSON Mode]
When `--json-output` is enabled:

-   Status messages and progress indicators are suppressed
-   Interactive confirmation prompts are skipped (use `--confirm` flags instead)
-   Errors are returned as JSON objects to stdout with exit code `1` (see [JSON Error Format](#json-error-format))
-   Password prompts are disabled (provide `--password` explicitly)
    :::

## Scripting Patterns

### List All Assets in a Database

Iterate over all assets and process each one:

```bash
#!/bin/bash
DATABASE_ID="my-database"

# Fetch all assets as JSON and extract asset IDs
ASSET_IDS=$(vamscli assets list -d "$DATABASE_ID" --auto-paginate --json-output | \
    jq -r '.Items[].assetId')

for ASSET_ID in $ASSET_IDS; do
    echo "Processing asset: $ASSET_ID"
    vamscli assets get "$ASSET_ID" -d "$DATABASE_ID" --json-output | jq '.assetName'
done
```

### Bulk Upload Files from a Directory

Upload all files in a local directory to an existing asset:

```bash
#!/bin/bash
DATABASE_ID="my-database"
ASSET_ID="my-asset"

# Upload entire directory recursively
vamscli file upload ./data/ -d "$DATABASE_ID" -a "$ASSET_ID" --recursive

# Or upload specific file types
for FILE in ./models/*.gltf; do
    echo "Uploading: $FILE"
    vamscli file upload "$FILE" -d "$DATABASE_ID" -a "$ASSET_ID"
done
```

### Export All Metadata to JSON

Export metadata for every asset in a database:

```bash
#!/bin/bash
DATABASE_ID="my-database"
OUTPUT_DIR="./metadata-export"
mkdir -p "$OUTPUT_DIR"

ASSET_IDS=$(vamscli assets list -d "$DATABASE_ID" --auto-paginate --json-output | \
    jq -r '.Items[].assetId')

for ASSET_ID in $ASSET_IDS; do
    echo "Exporting metadata for: $ASSET_ID"
    vamscli metadata asset list -d "$DATABASE_ID" -a "$ASSET_ID" --json-output \
        > "$OUTPUT_DIR/${ASSET_ID}.json"
done
```

### Search and Filter Results with jq

Use OpenSearch to find assets and filter the results:

```bash
# Search for assets matching a query and extract specific fields
vamscli search assets -q "training" --json-output | \
    jq '[.hits.hits[]._source | {id: .str_assetid, name: .str_assetname, database: .str_databaseid}]'

# Find all GLTF files and export as CSV
vamscli search files --filters 'str_fileext:"gltf"' --output-format csv > gltf-files.csv

# Count assets by database
vamscli assets list --auto-paginate --json-output | \
    jq '[.Items[].databaseId] | group_by(.) | map({database: .[0], count: length})'
```

### Create Assets from a CSV File

```bash
#!/bin/bash
DATABASE_ID="my-database"

# CSV format: name,description,distributable
while IFS=',' read -r NAME DESCRIPTION DISTRIBUTABLE; do
    DIST_FLAG=""
    if [ "$DISTRIBUTABLE" = "true" ]; then
        DIST_FLAG="--distributable"
    else
        DIST_FLAG="--no-distributable"
    fi

    echo "Creating asset: $NAME"
    vamscli assets create -d "$DATABASE_ID" \
        --name "$NAME" \
        --description "$DESCRIPTION" \
        $DIST_FLAG \
        --json-output
done < assets.csv
```

### PowerShell

On Windows, parse `--json-output` with `ConvertFrom-Json`:

```powershell
$assets = vamscli assets list -d my-database --auto-paginate --json-output | ConvertFrom-Json
foreach ($asset in $assets.Items) {
    Write-Host "Asset: $($asset.assetName)"
}
```

### Python (subprocess)

Wrap VamsCLI from Python by invoking it as a subprocess and parsing JSON output:

```python
import json
import subprocess

def run_vamscli(args):
    """Run a VamsCLI command with --json-output and return parsed JSON."""
    result = subprocess.run(
        ["vamscli", *args, "--json-output"],
        capture_output=True, text=True,
    )
    if result.returncode != 0:
        try:
            error = json.loads(result.stdout).get("error")
        except ValueError:
            error = None  # a usage error (exit code 2) writes text to stderr only
        raise RuntimeError(error or result.stderr)
    return json.loads(result.stdout)

assets = run_vamscli(["assets", "list", "-d", "my-database", "--auto-paginate"])
print(f"Found {len(assets['Items'])} assets")
```

## CI/CD Integration

### Authentication in CI/CD

For automated environments, use one of the following authentication approaches.

#### API Keys (Recommended for CI/CD)

Create an API key through the VAMS web interface or CLI, then use it as a token override:

```bash
printenv VAMS_API_KEY | vamscli auth login --user-id ci-bot@example.com --token-override-stdin
```

#### Token Override with Service Tokens

If your organization uses a service token system, pipe the token in:

```bash
printenv VAMS_SERVICE_TOKEN | vamscli auth login --user-id "$VAMS_SERVICE_USER" \
    --token-override-stdin \
    --expires-at "+3600"
```

#### Saved Credentials (Development Only)

For development environments where security requirements are lower:

```bash
printenv VAMS_PASSWORD | vamscli auth login -u "$VAMS_USERNAME" --password-stdin --save-credentials
```

:::warning[Credential Security]
Never store passwords in CI/CD pipeline definitions or version control. Use your CI/CD platform's secrets management to inject credentials as environment variables.
:::

### Destructive Commands in Scripts

A destructive command, such as `assets delete`, `database delete` or `role delete`, refuses to run without `--confirm`. In text mode it then asks "Are you sure you want to proceed?", but only when stdin is an interactive terminal. In a script, a pipe or a CI job, `--confirm` is the confirmation and the command proceeds without asking. With `--json-output` it never asks.

:::note
The CLI asks only when Python sees stdin as a terminal. Some Windows terminals, such as Git Bash (mintty) running a native Windows Python without `winpty`, do not present stdin as a terminal, so the question is skipped there as well. `--confirm` is still required.
:::

### Profile-Based Multi-Environment Configuration

Configure profiles for each environment during your pipeline setup stage:

```bash
# Setup stage
vamscli --profile staging setup https://staging-vams.example.com --skip-version-check
printenv STAGING_TOKEN | vamscli --profile staging auth login --user-id ci-bot@example.com --token-override-stdin

# Deployment stage
vamscli --profile staging assets create -d release-db \
    --name "Build $BUILD_NUMBER" \
    --description "Automated build artifacts" \
    --distributable \
    --json-output

vamscli --profile staging file upload ./dist/ \
    -d release-db -a "build-$BUILD_NUMBER" \
    --recursive --json-output
```

### Example GitHub Actions Workflow

```yaml
name: Upload Assets to VAMS
on:
    push:
        branches: [main]

jobs:
    upload:
        runs-on: ubuntu-latest
        steps:
            - uses: actions/checkout@v4

            - name: Set up Python
              uses: actions/setup-python@v5
              with:
                  python-version: "3.13"

            - name: Install VamsCLI
              run: |
                  cd tools/VamsCLI
                  pip install -e .

            - name: Configure VamsCLI
              env:
                  VAMS_TOKEN: ${{ secrets.VAMS_TOKEN }}
              run: |
                  vamscli setup ${{ secrets.VAMS_URL }} --skip-version-check
                  printenv VAMS_TOKEN | vamscli auth login \
                    --user-id ${{ secrets.VAMS_USER }} \
                    --token-override-stdin

            - name: Upload Build Artifacts
              run: |
                  ASSET_RESULT=$(vamscli assets create \
                    -d "${{ vars.VAMS_DATABASE }}" \
                    --name "Release ${{ github.sha }}" \
                    --description "Build from commit ${{ github.sha }}" \
                    --distributable \
                    --json-output)

                  ASSET_ID=$(echo "$ASSET_RESULT" | jq -r '.assetId')

                  vamscli file upload ./dist/ \
                    -d "${{ vars.VAMS_DATABASE }}" \
                    -a "$ASSET_ID" \
                    --recursive --json-output
```

### Example GitLab CI Pipeline

```yaml
stages:
    - upload

upload-to-vams:
    stage: upload
    image: python:3.13
    script:
        - cd tools/VamsCLI && pip install -e . && cd ../..
        - vamscli setup "$VAMS_URL" --skip-version-check
        - printenv VAMS_TOKEN | vamscli auth login --user-id "$VAMS_USER" --token-override-stdin
        - |
            ASSET_ID=$(vamscli assets create \
              -d "$VAMS_DATABASE" \
              --name "Pipeline $CI_PIPELINE_ID" \
              --description "GitLab pipeline build" \
              --distributable \
              --json-output | jq -r '.assetId')
        - vamscli file upload ./artifacts/ -d "$VAMS_DATABASE" -a "$ASSET_ID" --recursive --json-output
    variables:
        VAMS_URL: $VAMS_PROD_URL
        VAMS_USER: $VAMS_CI_USER
        VAMS_TOKEN: $VAMS_CI_TOKEN
        VAMS_DATABASE: $VAMS_PROD_DATABASE
```

## Retry Configuration

VamsCLI automatically retries requests that receive HTTP 429 (Too Many Requests) responses using exponential backoff with jitter. Customize retry behavior through environment variables:

| Environment Variable           | Default | Description                                 |
| ------------------------------ | ------- | ------------------------------------------- |
| `VAMS_CLI_MAX_RETRY_ATTEMPTS`  | `5`     | Maximum retry attempts per request          |
| `VAMS_CLI_INITIAL_RETRY_DELAY` | `1.0`   | Initial delay in seconds before first retry |
| `VAMS_CLI_MAX_RETRY_DELAY`     | `60.0`  | Maximum delay in seconds between retries    |

For bulk operations that may trigger throttling, increase retry limits:

```bash
export VAMS_CLI_MAX_RETRY_ATTEMPTS=10
export VAMS_CLI_INITIAL_RETRY_DELAY=2.0
vamscli assets list --auto-paginate --json-output
```

## Pagination

### Auto-Pagination

Use `--auto-paginate` to automatically fetch all pages of results. This is the recommended approach for scripts that need complete data sets.

```bash
vamscli assets list -d my-database --auto-paginate --json-output
```

By default, auto-pagination fetches up to 10,000 items. Override this limit with `--max-items`:

```bash
vamscli assets list -d my-database --auto-paginate --max-items 50000 --json-output
```

Control page sizes to manage memory usage and API throttling:

```bash
vamscli file list -d my-db -a my-asset --auto-paginate --page-size 500 --json-output
```

### Manual Pagination

For finer control, use `--starting-token` to manually advance through pages:

```bash
# First page
RESULT=$(vamscli assets list -d my-db --page-size 100 --json-output)
echo "$RESULT" | jq '.Items | length'

# Get next token
NEXT_TOKEN=$(echo "$RESULT" | jq -r '.NextToken // empty')

# Subsequent pages
if [ -n "$NEXT_TOKEN" ]; then
    vamscli assets list -d my-db --page-size 100 --starting-token "$NEXT_TOKEN" --json-output
fi
```

:::info[Pagination Constraints]
`--auto-paginate` and `--starting-token` are mutually exclusive. Use one or the other, not both.
:::

On the listings that seal their token (see [Pagination](../api/overview.md#pagination)), a `NextToken` is opaque and works only for the profile's user, on the same command with the same filter options, for 24 hours. Such a token from before an upgrade to v2.7.0 is refused with `Invalid pagination token`; run the command again without `--starting-token`.

## JSON Input Files

Several commands accept complex input through `--json-input`. This parameter accepts either an inline JSON string or a file path.

### Inline JSON

```bash
vamscli assets create -d my-db \
    --json-input '{"assetName":"test","description":"Test asset","isDistributable":true}'
```

### File Reference

For the `metadata` commands, prefix file paths with `@`:

```bash
vamscli metadata asset update -d my-db -a my-asset --json-input @metadata.json
```

For other commands, provide the file path directly:

```bash
vamscli assets create -d my-db --json-input create-asset.json
```

:::tip[Complex Operations]
JSON input is particularly useful for:

-   Creating assets with tags and complex metadata
-   Bulk metadata updates with many fields
-   Importing permission constraint templates
-   Specifying exact file versions for asset version creation
    :::

## Error Handling

### Exit Codes

VamsCLI uses standard exit codes:

| Exit Code | Meaning                                                            |
| --------- | ------------------------------------------------------------------ |
| `0`       | Command completed successfully                                     |
| `1`       | Command failed (business logic error, invalid input, API error)    |
| `2`       | Invalid command usage (missing required options, unknown commands) |

### Partial Transfers Exit Non-Zero

The bulk transfer commands — `file upload`, `assets download`, `assets export --download-files`,
`sync file push`, and `sync file pull` — exit `1` when any individual file failed, not only when the
whole operation failed. A partial transfer would otherwise be indistinguishable from a complete one at
the shell level, and a `set -e` script or a `&&` chain would continue against an asset that is missing
files.

The response payload is still written to stdout first, so a `--json-output` consumer keeps the detail:
`overall_success`, `successful_files` / `failed_files`, and the per-file `failed_files` /
`failed_downloads` lists. For an upload, each `sequence_results` entry also lists the reason each file
failed under `failed_file_errors` (`relative_key` and `error`), as `failed_downloads` does for a
download, and the plain output prints each failed file with its reason.

An upload that meets a global error at the initialize or complete step, such as an AWS WAF block, a
permission denial or an expired or invalid sign-in, stops with that error: the command exits
non-zero with the error's heading, `error_type` and fields (`blockedBy` and `requestId` for a block),
cancels the upload sequences that have not reached their complete call (complete calls already sent finish), and with `--json-output` prints that error document in
place of the transfer report. The document adds `files_stored_before_error`, the number of files
stored before the run stopped, counting those complete calls. A connection failure during an upload is not a global error and is still reported per sequence. `file upload` and `sync file push` behave this way. An ordinary
per-file error, and any error while a file's parts go to Amazon S3, is recorded against the file or
upload sequence it struck as before, with its message and no heading. A download records a block or a
denial against the file it struck. `sync file push` also stops with the global error when archiving or
deleting a file or creating the asset version fails that way (see
[sync file push](commands/sync.md#sync-file-push)).

```bash
if ! RESULT=$(vamscli sync file push ./models -d my-db -a my-asset --allow-modify --json-output); then
    echo "$RESULT" | jq -r '.execution.uploads.failed_files'
    exit 1
fi
```

### JSON Error Format

When `--json-output` is enabled, a failed command writes one JSON error document to stdout and exits with code `1`. The document has one of two shapes.

A **command error**, raised by the command itself (an asset that does not exist, a rejected value), carries `error`, the message, and `error_type`, the exception's class name:

```json
{
    "error": "Asset 'my-asset' not found in database 'my-db'",
    "error_type": "AssetNotFoundError"
}
```

A **global error**, raised on any command for setup, authentication, permission, throttling, version and AWS WAF problems, carries `error` as `<Heading>: <message>`, `error_type`, and `additional_info`, a list of follow-up lines, when the CLI has one:

```json
{
    "error": "Request Blocked: The deployment's AWS WAF web ACL blocked this request before it reached VAMS (HTTP 403). A managed rule matched something in the request, most often a value in the request body. Signing in again does not change the result.",
    "error_type": "RequestBlockedError",
    "blockedBy": "waf",
    "requestId": "E7BBKGcCvHcEXAMPLE=",
    "additional_info": [
        "Ask the VAMS administrator to find the request in the web ACL's sampled requests, or in its aws-waf-logs-vams-* log group, which names the rule that matched. Request ID: E7BBKGcCvHcEXAMPLE=."
    ]
}
```

Both shapes add the machine-readable fields the error carries, beside `error` and `error_type`:

| Field       | Carried by                                                                                                                                                                                                  |
| ----------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `blockedBy` | `RequestBlockedError`: `waf` when the response names the deployment's AWS WAF web ACL, `waf-or-stage` for a bare `403 Forbidden`, which a web ACL block and a base URL naming no deployed stage both return |
| `requestId` | `RequestBlockedError`, when the response carries one: API Gateway's extended request ID from the body, else the `x-amz-apigw-id`, `x-amz-cf-id` or `x-amzn-RequestId` header, in that order                 |

Add-on command groups can add fields of their own; each group's page lists them.

Global errors are kept through every `APIClient` method, so a web ACL block, a permission denial or an expired token keeps its heading and fields wherever a command lets it through to the global handler; file downloads, and the per-file errors of an upload, record one per file or upload sequence instead (see [Partial Transfers Exit Non-Zero](#partial-transfers-exit-non-zero)). An error the CLI did not expect reports `error` as `Unexpected error: <message>`, with `traceback` under `--debug`.

In text mode, a global error's `✗ <Heading>: <message>` line goes to stderr and its follow-up lines to stdout, and a command error writes its `✗` line and any hint to stderr; the exit code is `1` in both cases.

### Error Handling in Scripts

Use exit codes to handle errors in bash scripts:

```bash
#!/bin/bash
set -e  # Exit on any error

# Attempt to get an asset, handle not-found gracefully
if RESULT=$(vamscli assets get my-asset -d my-db --json-output 2>/dev/null); then
    echo "Asset found: $(echo "$RESULT" | jq -r '.assetName')"
else
    echo "Asset not found, creating..."
    vamscli assets create -d my-db \
        --name "my-asset" \
        --description "Auto-created" \
        --distributable \
        --json-output
fi
```

### Handling Authentication Expiry

For long-running scripts, check authentication status and refresh tokens as needed:

```bash
#!/bin/bash

# Check if authenticated
AUTH_STATUS=$(vamscli auth status --json-output 2>/dev/null || echo '{"authenticated":false}')
IS_AUTH=$(echo "$AUTH_STATUS" | jq -r '.authenticated')

if [ "$IS_AUTH" != "true" ]; then
    echo "Re-authenticating..."
    printenv VAMS_PASSWORD | vamscli auth login -u "$VAMS_USER" --password-stdin --json-output
fi

# Alternatively, attempt token refresh
vamscli auth refresh --json-output 2>/dev/null || \
    printenv VAMS_PASSWORD | vamscli auth login -u "$VAMS_USER" --password-stdin --json-output
```

### Resumable Uploads

On a deployment with upload sessions, `file upload` and `sync file push` run in a session that can be resumed. A script reads three additive fields of the `--json-output` result (or error document) when an upload stops: `failure_class` (`auth`, `network`, `expired` or `changed_file`), `resumable`, and `resume_command`. Every earlier key is unchanged.

```bash
RESULT=$(vamscli file upload ./data/ -d my-db -a my-asset --recursive --json-output) || {
    if [ "$(echo "$RESULT" | jq -r '.resumable')" = "true" ]; then
        SESSION=$(echo "$RESULT" | jq -r '.upload_session_id')
        # An expired sign-in needs `vamscli auth login` first; a network failure can be resumed as it is.
        vamscli upload-session resume "$SESSION" --json-output
    fi
}
```

An expired sign-in saves the session state and exits 1 with `failure_class` `auth`. The default for `file upload` is always a new upload and it never prompts; resuming is explicit. A connector or CI job that stops a command on a timeout leaves the session open, so the next run can resume it. See [Upload Session Commands](commands/upload-sessions.md).

## Verbose Mode

Enable `--verbose` for debugging scripts and troubleshooting API issues. Verbose mode outputs detailed information including:

-   API request URLs and headers
-   Response status codes and timing
-   Token validation details
-   Retry attempt logs

```bash
vamscli --verbose assets list -d my-database
```

Verbose output masks credentials such as passwords, tokens, API keys, and the signatures of presigned URLs. See [Verbose Output](troubleshooting/general.md#verbose-output) for what it masks.

:::tip[Combining Verbose and JSON Output]
Verbose log messages are written to a rotating log file and do not interfere with `--json-output`. You can safely use both flags together in scripts where you need clean JSON output but also want log files for debugging.
:::

## Additional Resources

-   [Getting Started](getting-started.md) -- First-time setup and authentication
-   [Installation and Profile Management](installation.md) -- Profiles and configuration files
-   [Command Reference](command-reference.md) -- Complete reference for all commands
