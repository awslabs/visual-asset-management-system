#!/bin/bash
# Script to run the VAMS v2.6 to v2.7 migration (asset location folder keys, asset location file to folder,
# orphaned trigger cleanup, vector index backfill, system-pipeline retirement report, asset location index
# backfill)
# Usage: ./run_migration.sh [config_file] [--execute] [--resume] [--clear-vectors] [--reanalyze-all] [--async]
#                           [--generate-metadata-for-existing-files] [--report-orphan-folders]
#                           [--steps STEP] [--limit N] [--profile NAME] [--region NAME]
#                           [--log-level LEVEL] [--confirm-account ID]
#
# Without --execute the migration is a DRY RUN. A real run that deletes rows or launches
# Bedrock-billed executions asks for the resolved AWS account id (or checks --confirm-account).

set -e

CONFIG_FILE="v2.6_to_v2.7_migration_config.json"
# An ARRAY, not a string: a value containing a space would otherwise be re-split when the command is
# expanded.
EXTRA_ARGS=()
EXECUTE=0

# A shift-based loop: a `for arg in "$@"` classifies every non-flag token as the config path, so
# `--steps vectorBackfill` would set CONFIG_FILE='vectorBackfill'.
while [ $# -gt 0 ]; do
    case "$1" in
        --steps|--limit|--profile|--region|--log-level|--confirm-account)
            if [ $# -lt 2 ]; then
                echo "Error: $1 requires a value."
                exit 1
            fi
            EXTRA_ARGS+=("$1" "$2")
            shift 2
            ;;
        --execute)
            EXECUTE=1
            EXTRA_ARGS+=("$1")
            shift
            ;;
        --resume|--clear-vectors|--reanalyze-all|--async|--generate-metadata-for-existing-files|--report-orphan-folders)
            EXTRA_ARGS+=("$1")
            shift
            ;;
        --*=*)
            EXTRA_ARGS+=("$1")
            shift
            ;;
        --*)
            echo "Error: unknown flag '$1'. Supported: --execute --resume --clear-vectors --reanalyze-all --async"
            echo "       --generate-metadata-for-existing-files --report-orphan-folders"
            echo "       --steps --limit --profile --region --log-level --confirm-account"
            exit 1
            ;;
        *)
            CONFIG_FILE="$1"
            shift
            ;;
    esac
done

if [ ! -f "$CONFIG_FILE" ]; then
    echo "Error: Config file '$CONFIG_FILE' not found."
    exit 1
fi

if ! command -v python &> /dev/null; then
    if command -v python3 &> /dev/null; then
        PYTHON_CMD="python3"
    else
        echo "Error: Python is not installed or not in PATH."
        exit 1
    fi
else
    PYTHON_CMD="python"
fi

# Tested inside the `if`, not after it: under `set -e` a bare failing command exits the script
# immediately and the message below would be unreachable.
if ! $PYTHON_CMD -c "import boto3" 2>/dev/null; then
    echo "Error: boto3 is not installed. Please run: pip install boto3"
    exit 1
fi

LOGS_DIR="logs"
mkdir -p "$LOGS_DIR"
TIMESTAMP=$(date +"%Y%m%d_%H%M%S")
LOG_FILE="$LOGS_DIR/migration_$TIMESTAMP.log"

echo "Starting VAMS v2.6 to v2.7 migration..."
echo "Using config file: $CONFIG_FILE"
echo "Extra arguments: ${EXTRA_ARGS[*]}"
# The config's "dry_run": true keeps a run dry even with --execute, as the migration script does.
CONFIG_DRY_RUN=0
if grep -Eq '"dry_run"[[:space:]]*:[[:space:]]*true' "$CONFIG_FILE"; then
    CONFIG_DRY_RUN=1
fi
REAL_RUN=0
if [ "$EXECUTE" -eq 1 ] && [ "$CONFIG_DRY_RUN" -eq 0 ]; then
    REAL_RUN=1
fi
if [ "$REAL_RUN" -eq 1 ]; then
    echo "Mode: EXECUTE (rows may be deleted and Bedrock-billed executions launched; the account id is confirmed first)"
elif [ "$EXECUTE" -eq 1 ]; then
    echo "Mode: DRY RUN (\"dry_run\" is true in $CONFIG_FILE, so --execute applies nothing; set it to false for a real run)"
else
    echo "Mode: DRY RUN (no changes will be made; pass --execute for a real run)"
fi
echo "Logs will be saved to: $LOG_FILE"
echo ""

$PYTHON_CMD v2.6_to_v2.7_migration.py --config "$CONFIG_FILE" "${EXTRA_ARGS[@]}" 2>&1 | tee -a "$LOG_FILE"
# The pipeline's own status is tee's, so read the migration's status from PIPESTATUS.
MIGRATION_STATUS=${PIPESTATUS[0]}

# Exit 2 with the lifecycle report's summary line: no step failed, and the report lists assets located under
# temp-uploads/, whose files 2.8.0 deletes. Any other exit 2 (an invalid limit or any other command-line error) is a
# failure.
STAGING_LISTED=0
if [ "$MIGRATION_STATUS" -eq 2 ] && grep -qF "bucketsAndAssetLifecycleReport: completed; it lists assets located under temp-uploads/" "$LOG_FILE"; then
    STAGING_LISTED=1
fi

if [ "$MIGRATION_STATUS" -eq 0 ] || [ "$STAGING_LISTED" -eq 1 ]; then
    echo ""
    if [ "$STAGING_LISTED" -eq 1 ]; then
        echo "Migration completed, and the bucketsAndAssetLifecycleReport step lists assets located under temp-uploads/"
        echo "(exit 2). Move each listed asset's files out before deploying 2.8.0: see the stagingPrefixAsset lines of"
        echo "its report."
    else
        echo "Migration completed successfully."
    fi
    echo ""
    if [ "$REAL_RUN" -eq 1 ]; then
        echo "Next steps:"
        echo "  1. Read the system-pipeline retirement report above; abort what it lists as in flight and re-point"
        echo "     the workflows it lists as referencing a retired pipeline"
        # The migration's closing summary says when vectorBackfill was skipped on purpose.
        if grep -q "vectorBackfill: skipped: vector search is not enabled" "$LOG_FILE"; then
            if grep -q "metadataBackfill: completed" "$LOG_FILE"; then
                echo "  2. Watch the metadata backfill: vamscli execution list --workflow-database-id GLOBAL \\"
                echo "       --workflow-id system-genai-metadata --trigger-type System-Reindex --status RUNNING"
            else
                echo "  2. The vector backfill was skipped: vector search is not enabled on this deployment, so there"
                echo "     is nothing to watch"
            fi
        else
            echo "  2. Watch the vector backfill: vamscli execution list --workflow-database-id GLOBAL \\"
            echo "       --workflow-id system-genai-metadata --trigger-type System-Reindex --status RUNNING"
        fi
        echo "  3. Confirm the trigger cleanup took effect: re-run with --steps orphanedTriggers (without --execute)"
        echo "     and check the summary reads 'Rows that would be deleted' = 0 with 'Trigger rows examined' > 0"
        echo "     (the live workflows' triggers, e.g. the system workflow's own fileUpload trigger)"
        echo "  4. Read the asset location index report (asset_location_index_report.json) and check the summary"
        echo "     says 'Completion marker written'; if not, run --steps assetLocationIndex --execute again"
        echo "  5. Read the comment and subscription keys summary: for each id listed as 'ambiguous', name its database in"
        echo "     comment_subscription_resolution_file and run --steps commentSubscriptionKeys --execute again"
        echo "  6. Read the assetLocationFileToFolder report: decide a move or include-siblings for each refused asset"
        echo "     in a resolutions file (asset_location_file_to_folder_resolutions), then run"
        echo "     --steps assetLocationFileToFolder --execute again"
        echo "  7. Read the bucketReadConstraints report: add a bucket constraint by hand for each role listed 'unreadable'"
        echo "     that lists buckets or creates or updates databases, and for each user listed 'userGrantNotChanged'"
        echo "     that needs one"
        echo "  8. Read the bucketRegistrationLayouts report: each registration is listed with its layout; a row listed"
        echo "     'unknownLayout' stores a value this release does not write and is read as {assetId}"
        echo "  9. Read the workflowStateMachineLogging report: a workflow listed 'failed' or 'deferred' needs the step run again"
        echo "  10. Read the auxBaseCollisionsReport report: each pair lists two assets of one database in different buckets"
        echo "     that share preview and viewer data; archive one or give it a location the other does not overlap"
        echo "  11. Read the archiveRouteConstraints report: for each item listed 'reviewByHand' or 'unreadable', edit the"
        echo "     constraint by hand so that it matches routes by whole path segments; re-run the step after a 'failed' line"
    else
        echo "This was a dry run: no rows were deleted and no executions were launched."
        echo "Review the summaries above, then set \"dry_run\": false in the config and re-run with --execute to apply them."
    fi
else
    echo "Migration failed. Check the logs for details."
    echo "Log file: $LOG_FILE"
    exit "$MIGRATION_STATUS"
fi

echo ""
echo "Log file: $LOG_FILE"
if [ "$STAGING_LISTED" -eq 1 ]; then
    exit "$MIGRATION_STATUS"
fi
