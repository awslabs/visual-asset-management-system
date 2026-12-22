# PowerShell script to run the VAMS v2.6 to v2.7 migration (asset location folder keys, asset location file
# to folder, orphaned trigger cleanup, vector index backfill, system-pipeline retirement report, asset
# location index backfill)
# Usage: .\run_migration.ps1 [-ConfigFile <path>] [-Execute] [-Resume] [-ClearVectors] [-ReanalyzeAll] [-Async]
#                            [-GenerateMetadataForExistingFiles] [-ReportOrphanFolders]
#                            [-Steps <step>] [-Limit <n>] [-Profile <name>] [-Region <name>]
#                            [-LogLevel <level>] [-ConfirmAccount <id>]
#
# Without -Execute the migration is a DRY RUN. A real run that deletes rows or launches
# Bedrock-billed executions asks for the resolved AWS account id (or checks -ConfirmAccount).
#
# The per-step, per-profile and per-region parameters let a Windows operator run a single step or
# target a specific deployment without bypassing this wrapper; bypassing it also loses the timestamped
# log file under logs\, which is the record of what a migration did.

param(
    [string]$ConfigFile = "v2.6_to_v2.7_migration_config.json",
    [switch]$Execute,
    [switch]$Resume,
    [switch]$ClearVectors,
    [switch]$ReanalyzeAll,
    [switch]$Async,
    [switch]$GenerateMetadataForExistingFiles,
    [switch]$ReportOrphanFolders,
    [ValidateSet("all", "assetLocationFolderKeys", "assetLocationFileToFolder", "fileVersionHistoryBackfill", "orphanedTriggers", "searchValueCopies", "vectorBackfill", "metadataBackfill", "systemPipelineRetirement", "commentSubscriptionKeys", "assetLocationIndex", "bucketRegistrationLayouts", "bucketReadConstraints", "archiveRouteConstraints", "workflowStateMachineLogging", "bucketsAndAssetLifecycleReport", "auxBaseCollisionsReport")]
    [string]$Steps,
    [int]$Limit,
    [string]$Profile,
    [string]$Region,
    [ValidateSet("DEBUG", "INFO", "WARNING", "ERROR")]
    [string]$LogLevel,
    [string]$ConfirmAccount
)

$ErrorActionPreference = "Stop"

if (-not (Test-Path $ConfigFile)) {
    Write-Error "Config file '$ConfigFile' not found."
    exit 1
}

try {
    $null = & python --version 2>&1
    $PythonCmd = "python"
} catch {
    try {
        $null = & python3 --version 2>&1
        $PythonCmd = "python3"
    } catch {
        Write-Error "Python is not installed or not in PATH. Install Python 3.9+ and try again."
        exit 1
    }
}

try {
    & $PythonCmd -c "import boto3" 2>&1 | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "boto3 not found" }
} catch {
    Write-Error "boto3 is not installed. Please run: pip install boto3"
    exit 1
}

$LogsDir = "logs"
if (-not (Test-Path $LogsDir)) {
    New-Item -ItemType Directory -Path $LogsDir -Force | Out-Null
}
$Timestamp = Get-Date -Format "yyyyMMdd_HHmmss"
$LogFile = "$LogsDir\migration_$Timestamp.log"

Write-Host "Starting VAMS v2.6 to v2.7 migration..."
Write-Host "Using config file: $ConfigFile"
Write-Host "Logs will be saved to: $LogFile"
Write-Host ""

$ExtraArgs = @()
# The config's "dry_run": true keeps a run dry even with -Execute, as the migration script does.
$ConfigDryRun = $false
try { $ConfigDryRun = ((Get-Content -Raw -Path $ConfigFile | ConvertFrom-Json).dry_run -eq $true) } catch { $ConfigDryRun = $false }
$RealRun = $Execute -and -not $ConfigDryRun
if ($Execute) { $ExtraArgs += "--execute" }
if ($RealRun) {
    Write-Host "Mode: EXECUTE (rows may be deleted and Bedrock-billed executions launched; the account id is confirmed first)" -ForegroundColor Yellow
} elseif ($Execute) {
    Write-Host "Mode: DRY RUN (`"dry_run`" is true in $ConfigFile, so -Execute applies nothing; set it to false for a real run)" -ForegroundColor Yellow
} else {
    Write-Host "Mode: DRY RUN (no changes will be made; pass -Execute for a real run)" -ForegroundColor Yellow
}
if ($Resume)       { $ExtraArgs += "--resume";        Write-Host "Mode: RESUME (assetLocationFolderKeys and assetLocationFileToFolder continue from their saved checkpoints)" -ForegroundColor Yellow }
if ($ClearVectors) { $ExtraArgs += "--clear-vectors"; Write-Host "Mode: CLEAR VECTORS (every stored vector is deleted before re-embedding)" -ForegroundColor Yellow }
if ($Async)        { $ExtraArgs += "--async";         Write-Host "Mode: ASYNCHRONOUS (reindexer results in CloudWatch Logs)" -ForegroundColor Yellow }
if ($GenerateMetadataForExistingFiles) { $ExtraArgs += "--generate-metadata-for-existing-files"; Write-Host "Mode: GENERATE METADATA FOR EXISTING FILES (metadataBackfill, vector search off)" -ForegroundColor Yellow }
if ($ReanalyzeAll) { $ExtraArgs += "--reanalyze-all"; Write-Host "Mode: REANALYZE ALL (vectorBackfill analyzes every file again, Bedrock-billed)" -ForegroundColor Yellow }
if ($ReportOrphanFolders) { $ExtraArgs += "--report-orphan-folders" }
# Valued parameters. PSBoundParameters rather than a truthiness test, so -Limit 0 is passed through
# instead of being dropped as if it had not been given.
if ($PSBoundParameters.ContainsKey("Steps"))          { $ExtraArgs += @("--steps", $Steps) }
if ($PSBoundParameters.ContainsKey("Limit"))          { $ExtraArgs += @("--limit", $Limit) }
if ($PSBoundParameters.ContainsKey("Profile"))        { $ExtraArgs += @("--profile", $Profile) }
if ($PSBoundParameters.ContainsKey("Region"))         { $ExtraArgs += @("--region", $Region) }
if ($PSBoundParameters.ContainsKey("LogLevel"))       { $ExtraArgs += @("--log-level", $LogLevel) }
if ($PSBoundParameters.ContainsKey("ConfirmAccount")) { $ExtraArgs += @("--confirm-account", $ConfirmAccount) }
if ($ExtraArgs.Count -gt 0) { Write-Host "Extra arguments: $($ExtraArgs -join ' ')" }

try {
    & $PythonCmd v2.6_to_v2.7_migration.py --config $ConfigFile @ExtraArgs 2>&1 | Tee-Object -FilePath $LogFile
    # The migration's own exit code, passed through on failure.
    $MigrationStatus = $LASTEXITCODE
    # Exit 2 with the lifecycle report's summary line: no step failed, and the report lists assets located under
    # temp-uploads/, whose files 2.8.0 deletes. Any other exit 2 (an invalid limit or any other command-line error)
    # is a failure.
    $StagingListed = ($MigrationStatus -eq 2) -and (Select-String -Path $LogFile -SimpleMatch -Quiet -Pattern "bucketsAndAssetLifecycleReport: completed; it lists assets located under temp-uploads/")

    if (($MigrationStatus -eq 0) -or $StagingListed) {
        Write-Host ""
        if ($StagingListed) {
            Write-Host "Migration completed, and the bucketsAndAssetLifecycleReport step lists assets located under temp-uploads/" -ForegroundColor Yellow
            Write-Host "(exit 2). Move each listed asset's files out before deploying 2.8.0: see the stagingPrefixAsset lines of" -ForegroundColor Yellow
            Write-Host "its report." -ForegroundColor Yellow
        } else {
            Write-Host "Migration completed successfully." -ForegroundColor Green
        }
        Write-Host ""
        if ($RealRun) {
            Write-Host "Next steps:" -ForegroundColor Yellow
            Write-Host "  1. Read the system-pipeline retirement report above; abort what it lists as in flight and re-point"
            Write-Host "     the workflows it lists as referencing a retired pipeline"
            # The migration's closing summary says when vectorBackfill was skipped on purpose.
            if (Select-String -Path $LogFile -SimpleMatch -Quiet -Pattern "vectorBackfill: skipped: vector search is not enabled") {
                if (Select-String -Path $LogFile -SimpleMatch -Quiet -Pattern "metadataBackfill: completed") {
                    Write-Host "  2. Watch the metadata backfill: vamscli execution list --workflow-database-id GLOBAL"
                    Write-Host "       --workflow-id system-genai-metadata --trigger-type System-Reindex --status RUNNING"
                } else {
                    Write-Host "  2. The vector backfill was skipped: vector search is not enabled on this deployment, so there"
                    Write-Host "     is nothing to watch"
                }
            } else {
                Write-Host "  2. Watch the vector backfill: vamscli execution list --workflow-database-id GLOBAL"
                Write-Host "       --workflow-id system-genai-metadata --trigger-type System-Reindex --status RUNNING"
            }
            Write-Host "  3. Confirm the trigger cleanup took effect: re-run with -Steps orphanedTriggers (without -Execute)"
            Write-Host "     and check the summary reads 'Rows that would be deleted' = 0 with 'Trigger rows examined' > 0"
            Write-Host "     (the live workflows' triggers, e.g. the system workflow's own fileUpload trigger)"
            Write-Host "  4. Read the asset location index report (asset_location_index_report.json) and check the summary"
            Write-Host "     says 'Completion marker written'; if not, run -Steps assetLocationIndex -Execute again"
            Write-Host "  5. Read the comment and subscription keys summary: for each id listed as 'ambiguous', name its database in"
            Write-Host "     comment_subscription_resolution_file and run -Steps commentSubscriptionKeys -Execute again"
            Write-Host "  6. Read the assetLocationFileToFolder report: decide a move or include-siblings for each refused asset"
            Write-Host "     in a resolutions file (asset_location_file_to_folder_resolutions), then run"
            Write-Host "     -Steps assetLocationFileToFolder -Execute again"
            Write-Host "  7. Read the bucketReadConstraints report: add a bucket constraint by hand for each role listed 'unreadable'"
            Write-Host "     that lists buckets or creates or updates databases, and for each user listed 'userGrantNotChanged'"
            Write-Host "     that needs one"
            Write-Host "  8. Read the bucketRegistrationLayouts report: each registration is listed with its layout; a row listed"
            Write-Host "     'unknownLayout' stores a value this release does not write and is read as {assetId}"
            Write-Host "  9. Read the workflowStateMachineLogging report: a workflow listed 'failed' or 'deferred' needs the step run again"
            Write-Host "  10. Read the auxBaseCollisionsReport report: each pair lists two assets of one database in different buckets"
            Write-Host "     that share preview and viewer data; archive one or give it a location the other does not overlap"
            Write-Host "  11. Read the archiveRouteConstraints report: for each item listed 'reviewByHand' or 'unreadable', edit the"
            Write-Host "     constraint by hand so that it matches routes by whole path segments; re-run the step after a 'failed' line"
        } else {
            Write-Host "This was a dry run: no rows were deleted and no executions were launched." -ForegroundColor Yellow
            Write-Host "Review the summaries above, then set `"dry_run`": false in the config and re-run with -Execute to apply them."
        }
    } else {
        Write-Host "Migration failed. Check the logs for details." -ForegroundColor Red
        Write-Host "Log file: $LogFile"
        exit $MigrationStatus
    }
} catch {
    Write-Error "Error running migration: $_"
    exit 1
}

Write-Host ""
Write-Host "Log file: $LogFile"
if ($StagingListed) { exit $MigrationStatus }
