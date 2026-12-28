"""Asset bucket registration commands for VamsCLI.

`bucket list` reads GET /buckets, which every deployment has. The other commands use the registration
routes (POST /buckets/register, GET/PUT/DELETE /buckets/{bucketId}, POST /buckets/{bucketId}/validate,
GET /buckets/{bucketId}/accessPolicy),
which exist only when app.assetBuckets.runtimeRegistration.enabled is true (the RUNTIMEBUCKETS feature
switch). The API decides every permission: a role it refuses gets its 403 or 404 answer as sent.
"""

from typing import Any, Dict, Optional

import click

from ..constants import (
    BUCKET_DELETE_ACTION_DISCONNECTED,
    BUCKET_DELETE_ACTION_REMOVED,
    BUCKET_DELETE_ACTIVE_FRAGMENT,
    BUCKET_ENABLE_VALIDATION_RUNNING_FRAGMENT,
    BUCKET_NOT_VALIDATED_FRAGMENT,
    BUCKET_STATUS_ACTIVE,
    BUCKET_STATUS_DISABLED,
    BUCKET_STATUS_PENDING,
    DEFAULT_BUCKET_VALIDATION_WAIT_TIMEOUT,
    FEATURE_RUNTIMEBUCKETS,
    MAX_BUCKET_VALIDATION_WAIT_TIMEOUT,
)
from ..utils.api_client import APIClient
from ..utils.bucket_registrations import (
    bucket_lines,
    collect_bucket_listing,
    format_bucket_access_policy,
    format_bucket_detail,
    format_bucket_listing,
    listing_params,
    runtime_buckets_off_message,
    validation_lines,
    wait_for_bucket_validation,
)
from ..utils.confirmation import confirm_destructive_action
from ..utils.decorators import get_profile_manager_from_context, requires_feature, requires_setup_and_auth
from ..utils.exceptions import (
    BucketRegistrationConflictError,
    BucketRegistrationError,
    BucketRegistrationNotFoundError,
    BucketValidationFailedError,
    BucketValidationTimeoutError,
)
from ..utils.json_output import output_error, output_result, output_status

ASSET_LAYOUTS = ("{assetId}", "{databaseId}/{assetId}")

_BUCKET_ID_HELP = "The registration's bucketId (from 'vamscli bucket list --show-inactive')"
_NOT_FOUND_HINT = "Use 'vamscli bucket list --show-inactive' to see the registrations your role may read."
# The fallback database option's help (register and update): the rule the register and update routes apply.
_FALLBACK_DATABASE_HELP = ("The fallback database of direct writes whose folder names none bucket sync can use: a "
                           "database on this registration, or a name for the database bucket sync creates on it "
                           "(named <name>-<8 hex characters>). A new registration has no database yet, so the "
                           "name is the base of a new one; a database on another bucket is refused")


def _api_client(ctx: click.Context) -> APIClient:
    profile_manager = get_profile_manager_from_context(ctx)
    config = profile_manager.load_config()
    return APIClient(config['api_gateway_url'], profile_manager)


def _fail(error: BucketRegistrationError, json_output: bool, helpful_message: Optional[str] = None) -> None:
    """Report a bucket registration error and end the command with exit code 1."""
    if isinstance(error, BucketRegistrationNotFoundError):
        output_error(error, json_output, error_type="Bucket Not Found",
                     helpful_message=helpful_message or _NOT_FOUND_HINT)
    elif isinstance(error, BucketRegistrationConflictError):
        output_error(error, json_output, error_type="Bucket Registration Conflict", helpful_message=helpful_message)
    else:
        output_error(error, json_output, error_type="Bucket Registration Error", helpful_message=helpful_message)
    raise click.ClickException(str(error))


def _change_result(data: Dict[str, Any]) -> str:
    """The text view of a register or update answer: the API's message and the registration."""
    lines = [data.get('message', 'Done')]
    bucket = data.get('bucket') or {}
    if bucket:
        lines.extend(bucket_lines(bucket, indent="  ", detailed=True))
    return '\n'.join(lines)


@click.group()
def bucket():
    """Asset bucket registrations: list them, and register, change, validate and remove the buckets
    added at run time (when the deployment allows it)."""
    pass


@bucket.command('list')
@click.option('--page-size', type=int, help='Number of items per page')
@click.option('--max-items', type=int,
              help='Maximum total items to fetch (only with --auto-paginate, default: 10000)')
@click.option('--starting-token', help='Token for pagination (manual pagination)')
@click.option('--auto-paginate', is_flag=True, help='Automatically fetch all items')
@click.option('--show-inactive', is_flag=True,
              help='List every registration your role may read, whatever its status: also "pending", '
                   '"disabled" and "disconnected" ones')
@click.option('--json-output', is_flag=True, help='Output raw JSON response')
@click.pass_context
@requires_setup_and_auth
def list_registrations(ctx: click.Context, page_size: Optional[int], max_items: Optional[int],
                       starting_token: Optional[str], auto_paginate: bool, show_inactive: bool,
                       json_output: bool):
    """
    List the bucket registrations your role may read.

    Without --show-inactive only active registrations are listed (as with
    'vamscli database list-buckets'). Each row shows where it comes from
    (static: the deployment configuration; runtime: registered at run time)
    and its status.

    Examples:
        vamscli bucket list
        vamscli bucket list --show-inactive
        vamscli bucket list --auto-paginate --max-items 500
        vamscli bucket list --page-size 50 --starting-token "token123"
        vamscli bucket list --show-inactive --json-output
    """
    # Setup/auth already validated by decorator
    api_client = _api_client(ctx)

    if auto_paginate and starting_token:
        raise click.ClickException(
            "Cannot use --auto-paginate with --starting-token. "
            "Use --auto-paginate for automatic pagination, or --starting-token for manual pagination."
        )
    if max_items and not auto_paginate:
        output_status("Warning: --max-items only applies with --auto-paginate. Ignoring --max-items.", json_output)
        max_items = None

    result = collect_bucket_listing(api_client, listing_params(show_inactive=show_inactive), page_size,
                                    max_items, starting_token, auto_paginate, json_output)
    output_result(result, json_output, cli_formatter=lambda data: format_bucket_listing(data, detailed=True))
    return result


@bucket.command('get')
@click.option('-b', '--bucket-id', required=True, help=_BUCKET_ID_HELP)
@click.option('--json-output', is_flag=True, help='Output raw JSON response')
@click.pass_context
@requires_setup_and_auth
@requires_feature(FEATURE_RUNTIMEBUCKETS, runtime_buckets_off_message)
def get_registration(ctx: click.Context, bucket_id: str, json_output: bool):
    """
    Show one bucket registration with its latest validation run.

    Works for registrations of the deployment configuration and for those
    registered at run time.

    Examples:
        vamscli bucket get -b a1b2c3d4-e5f6-7890-abcd-ef1234567890
        vamscli bucket get -b a1b2c3d4-e5f6-7890-abcd-ef1234567890 --json-output
    """
    # Setup/auth already validated by decorator
    api_client = _api_client(ctx)
    output_status(f"Retrieving bucket registration '{bucket_id}'...", json_output)
    try:
        result = api_client.get_bucket(bucket_id)
    except BucketRegistrationError as e:
        _fail(e, json_output)
    output_result(result, json_output, cli_formatter=format_bucket_detail)
    return result


@bucket.command('access-policy')
@click.option('-b', '--bucket-id', required=True, help=_BUCKET_ID_HELP)
@click.option('--json-output', is_flag=True, help='Output raw JSON response')
@click.pass_context
@requires_setup_and_auth
@requires_feature(FEATURE_RUNTIMEBUCKETS, runtime_buckets_off_message)
def access_policy(ctx: click.Context, bucket_id: str, json_output: bool):
    """
    Show what a run-time registration's bucket needs so this deployment can use it.

    Prints the generated bucket policy statements (their ids start with
    Vams, so they can be merged into the bucket's policy), the key-policy
    statements for a customer managed key, the Amazon EventBridge step and
    the CORS rule, each with the commands that apply it. Apply them, then
    run 'vamscli bucket validate'. Needs permission to change the
    registration.

    Examples:
        vamscli bucket access-policy -b a1b2c3d4-e5f6-7890-abcd-ef1234567890
        vamscli bucket access-policy -b a1b2c3d4-e5f6-7890-abcd-ef1234567890 --json-output
    """
    # Setup/auth already validated by decorator
    api_client = _api_client(ctx)
    output_status(f"Retrieving the access policy of bucket registration '{bucket_id}'...", json_output)
    try:
        result = api_client.get_bucket_access_policy(bucket_id)
    except BucketRegistrationError as e:
        _fail(e, json_output)
    output_result(result, json_output, cli_formatter=format_bucket_access_policy)
    return result


# The direct-write settings, worded as the web's labels and information controls (web
# src/features/buckets/constants.ts SETTINGS_TEXT, SETTINGS_HELP): what bucket sync does with a file written
# straight to the bucket with the setting on and with it off.
_AUTO_CREATE_ASSETS_HELP = (
    "Create assets for new folders: a file written straight to the bucket into a folder no asset owns creates "
    "an asset named after the folder (survey/site-17/scan.e57 creates site-17); off, such a file is not added "
    "to VAMS. A file in an existing asset's folder is synced either way")
_AUTO_CREATE_DATABASES_HELP = (
    "Create a database when a folder names one that does not exist (only with the {databaseId}/{assetId} "
    "layout; turning it on needs permission to create databases): survey/site-17/scan.e57 with no database "
    "survey creates it, with no permission constraint of its own; off, the new asset goes in the fallback "
    "database")
_TAG_SYNCED_OBJECTS_HELP = (
    "Tag each synced file version with its database and asset (the object tags VAMS:databaseId and "
    "VAMS:assetId, for S3 Lifecycle and Replication rules); off, no tags are written and files are synced the "
    "same way")


@bucket.command('register')
@click.option('--bucket-name', required=True, help='The Amazon S3 bucket of the deployment account')
@click.option('--bucket-region', required=True,
              help='The bucket\'s AWS Region: the deployment Region or one the deployment allows')
@click.option('--default-sync-database-id', required=True, help=_FALLBACK_DATABASE_HELP)
@click.option('--base-assets-prefix', default=None,
              help='The prefix VAMS uses in the bucket (default: "/", the bucket root)')
@click.option('--bucket-kms-key-arn', default=None,
              help='The customer managed KMS key the bucket encrypts with (this account, the bucket\'s Region)')
@click.option('--asset-layout', type=click.Choice(ASSET_LAYOUTS), default=None,
              help='The folder layout of new assets (default for a new registration: {databaseId}/{assetId})')
@click.option('--auto-create-assets/--no-auto-create-assets', default=None,
              help=f"{_AUTO_CREATE_ASSETS_HELP} (default: yes)")
@click.option('--auto-create-databases/--no-auto-create-databases', default=None,
              help=f"{_AUTO_CREATE_DATABASES_HELP} (default: no)")
@click.option('--tag-synced-objects/--no-tag-synced-objects', default=None,
              help=f"{_TAG_SYNCED_OBJECTS_HELP} (default: yes)")
@click.option('--description', default=None, help='Text about the registration (at most 256 characters)')
@click.option('--json-output', is_flag=True, help='Output raw JSON response')
@click.pass_context
@requires_setup_and_auth
@requires_feature(FEATURE_RUNTIMEBUCKETS, runtime_buckets_off_message)
def register(ctx: click.Context, bucket_name: str, bucket_region: str, default_sync_database_id: str,
             base_assets_prefix: Optional[str], bucket_kms_key_arn: Optional[str], asset_layout: Optional[str],
             auto_create_assets: Optional[bool], auto_create_databases: Optional[bool],
             tag_synced_objects: Optional[bool], description: Optional[str], json_output: bool):
    """
    Register a bucket and prefix at run time.

    A new registration is "pending": no database can use it until it passes
    'vamscli bucket validate' and is turned on with 'vamscli bucket enable'.
    When the same bucket and prefix were registered before and left, the
    registration comes back with its bucketId, layout, databases and assets
    (also "pending"); the answer then says "revived".

    Examples:
        vamscli bucket register --bucket-name my-scans --bucket-region us-east-1 \\
            --default-sync-database-id scans
        vamscli bucket register --bucket-name my-scans --bucket-region us-east-1 \\
            --default-sync-database-id scans --base-assets-prefix projects/ \\
            --asset-layout "{assetId}" --description "Site scans" --json-output
    """
    # Setup/auth already validated by decorator
    api_client = _api_client(ctx)
    body: Dict[str, Any] = {
        'bucketName': bucket_name,
        'bucketRegion': bucket_region,
        'defaultSyncDatabaseId': default_sync_database_id,
    }
    optional = {
        'baseAssetsPrefix': base_assets_prefix,
        'bucketKmsKeyArn': bucket_kms_key_arn,
        'assetLayout': asset_layout,
        'autoCreateAssets': auto_create_assets,
        'autoCreateDatabases': auto_create_databases,
        'tagSyncedObjects': tag_synced_objects,
        'description': description,
    }
    # An option not given is not sent, so the API's default (or a revived registration's stored value) applies.
    body.update({key: value for key, value in optional.items() if value is not None})

    output_status(f"Registering bucket '{bucket_name}'...", json_output)
    try:
        result = api_client.register_bucket(body)
    except BucketRegistrationError as e:
        _fail(e, json_output)

    def format_register(data: Dict[str, Any]) -> str:
        lines = [_change_result(data)]
        if data.get('revived'):
            lines.append("This location was registered before; it keeps its ID, layout and assets.")
        # The CLI's own steps, in the order they are taken. The API's `nextSteps` name its routes and fields for
        # an API client; --json-output keeps them.
        bucket_id = (data.get('bucket') or {}).get('bucketId')
        if bucket_id:
            lines.append("Next steps:")
            lines.append(f"  1. Apply the bucket policy, key policy, EventBridge and CORS settings that "
                         f"'vamscli bucket access-policy -b {bucket_id}' prints.")
            lines.append(f"  2. Run 'vamscli bucket validate -b {bucket_id} --wait' and fix every failed check.")
            lines.append(f"  3. Turn the registration on with 'vamscli bucket enable -b {bucket_id}'.")
        return '\n'.join(lines)

    output_result(result, json_output, cli_formatter=format_register)
    return result


@bucket.command('update')
@click.option('-b', '--bucket-id', required=True, help=_BUCKET_ID_HELP)
@click.option('--default-sync-database-id', default=None, help=f"A new fallback database. {_FALLBACK_DATABASE_HELP}")
@click.option('--auto-create-assets/--no-auto-create-assets', default=None, help=_AUTO_CREATE_ASSETS_HELP)
@click.option('--auto-create-databases/--no-auto-create-databases', default=None,
              help=_AUTO_CREATE_DATABASES_HELP)
@click.option('--tag-synced-objects/--no-tag-synced-objects', default=None, help=_TAG_SYNCED_OBJECTS_HELP)
@click.option('--description', default=None, help='New text about the registration')
@click.option('--bucket-kms-key-arn', default=None,
              help='A new customer managed KMS key; the registration goes back to "pending" until validated again')
@click.option('--remove-bucket-kms-key', is_flag=True, help='Remove the registration\'s KMS key')
@click.option('--json-output', is_flag=True, help='Output raw JSON response')
@click.pass_context
@requires_setup_and_auth
@requires_feature(FEATURE_RUNTIMEBUCKETS, runtime_buckets_off_message)
def update(ctx: click.Context, bucket_id: str, default_sync_database_id: Optional[str],
           auto_create_assets: Optional[bool], auto_create_databases: Optional[bool],
           tag_synced_objects: Optional[bool], description: Optional[str], bucket_kms_key_arn: Optional[str],
           remove_bucket_kms_key: bool, json_output: bool):
    """
    Change the settings of a run-time bucket registration.

    The bucket name, prefix, Region and layout never change. To turn a
    registration on or off use 'vamscli bucket enable' and
    'vamscli bucket disable'.

    Examples:
        vamscli bucket update -b a1b2c3d4-e5f6-7890-abcd-ef1234567890 --default-sync-database-id other-db
        vamscli bucket update -b a1b2c3d4-e5f6-7890-abcd-ef1234567890 --no-auto-create-assets
        vamscli bucket update -b a1b2c3d4-e5f6-7890-abcd-ef1234567890 --remove-bucket-kms-key --json-output
    """
    # Setup/auth already validated by decorator
    if remove_bucket_kms_key and bucket_kms_key_arn is not None:
        raise click.ClickException("Use --bucket-kms-key-arn or --remove-bucket-kms-key, not both.")
    changes = {
        'defaultSyncDatabaseId': default_sync_database_id,
        'autoCreateAssets': auto_create_assets,
        'autoCreateDatabases': auto_create_databases,
        'tagSyncedObjects': tag_synced_objects,
        'description': description,
        # The API reads an empty string as "remove the key".
        'bucketKmsKeyArn': "" if remove_bucket_kms_key else bucket_kms_key_arn,
    }
    body = {key: value for key, value in changes.items() if value is not None}
    if not body:
        raise click.ClickException(
            "Nothing to change: give at least one setting. To turn the registration on or off use "
            "'vamscli bucket enable' or 'vamscli bucket disable'.")

    api_client = _api_client(ctx)
    output_status(f"Updating bucket registration '{bucket_id}'...", json_output)
    try:
        result = api_client.update_bucket(bucket_id, body)
    except BucketRegistrationError as e:
        _fail(e, json_output)
    output_result(result, json_output, cli_formatter=_change_result)
    return result


# What `bucket disable` says about the files written while a registration is disabled (the run-time ingest drops
# their events and counts them under the reason `disabled`; enabling again does not add them).
DISABLED_FILES_NOTE = ("Files written to the bucket while the registration is disabled are not added to VAMS "
                       "and stay in the bucket; enabling it again does not add them. A file written into an "
                       "existing asset's folder shows in that asset's file list once the registration is "
                       "enabled again, without metadata or a search entry.")


def _disabled_result(data: Dict[str, Any]) -> str:
    return _change_result(data) + "\n" + DISABLED_FILES_NOTE


def _set_status(ctx: click.Context, bucket_id: str, status: str, json_output: bool) -> Dict[str, Any]:
    api_client = _api_client(ctx)
    verb = "Enabling" if status == BUCKET_STATUS_ACTIVE else "Disabling"
    output_status(f"{verb} bucket registration '{bucket_id}'...", json_output)
    try:
        result = api_client.update_bucket(bucket_id, {'status': status})
    except BucketRegistrationError as e:
        hint = None
        # Only the two 409s of an enable that a validation decides get a hint: the one that asks for a
        # validation, and the one that says a run is still going (a new `validate` would be refused while
        # it runs). Every other refusal keeps the API's own reason alone.
        if status == BUCKET_STATUS_ACTIVE and isinstance(e, BucketRegistrationConflictError):
            reason = str(e).lower()
            if BUCKET_ENABLE_VALIDATION_RUNNING_FRAGMENT in reason:
                hint = (f"Follow the run with 'vamscli bucket get -b {bucket_id}' until it ends, then run "
                        f"'vamscli bucket enable -b {bucket_id}' again if every check passed.")
            elif BUCKET_NOT_VALIDATED_FRAGMENT in reason:
                hint = f"Run 'vamscli bucket validate -b {bucket_id} --wait' and fix every failed check first."
        _fail(e, json_output, helpful_message=hint)
    output_result(result, json_output,
                  cli_formatter=_disabled_result if status == BUCKET_STATUS_DISABLED else _change_result)
    return result


@bucket.command('enable')
@click.option('-b', '--bucket-id', required=True, help=_BUCKET_ID_HELP)
@click.option('--json-output', is_flag=True, help='Output raw JSON response')
@click.pass_context
@requires_setup_and_auth
@requires_feature(FEATURE_RUNTIMEBUCKETS, runtime_buckets_off_message)
def enable(ctx: click.Context, bucket_id: str, json_output: bool):
    """
    Turn a run-time bucket registration on (status "active").

    Needs a validation run that passed for the registration's current
    settings in the last 24 hours ('vamscli bucket validate --wait').

    Examples:
        vamscli bucket enable -b a1b2c3d4-e5f6-7890-abcd-ef1234567890
        vamscli bucket enable -b a1b2c3d4-e5f6-7890-abcd-ef1234567890 --json-output
    """
    # Setup/auth already validated by decorator
    return _set_status(ctx, bucket_id, BUCKET_STATUS_ACTIVE, json_output)


@bucket.command('disable')
@click.option('-b', '--bucket-id', required=True, help=_BUCKET_ID_HELP)
@click.option('--json-output', is_flag=True, help='Output raw JSON response')
@click.pass_context
@requires_setup_and_auth
@requires_feature(FEATURE_RUNTIMEBUCKETS, runtime_buckets_off_message)
def disable(ctx: click.Context, bucket_id: str, json_output: bool):
    """
    Turn a run-time bucket registration off (status "disabled").

    VAMS stops using the bucket: its databases and assets answer as
    disconnected until it is enabled again. Nothing in Amazon S3 changes.
    Files written to the bucket while it is disabled are not added to VAMS
    and stay in the bucket; enabling it again does not add them. A file
    written into an existing asset's folder shows in that asset's file list
    once the registration is enabled again, without metadata or a search
    entry.

    Examples:
        vamscli bucket disable -b a1b2c3d4-e5f6-7890-abcd-ef1234567890
        vamscli bucket disable -b a1b2c3d4-e5f6-7890-abcd-ef1234567890 --json-output
    """
    # Setup/auth already validated by decorator
    return _set_status(ctx, bucket_id, BUCKET_STATUS_DISABLED, json_output)


@bucket.command('validate')
@click.option('-b', '--bucket-id', required=True, help=_BUCKET_ID_HELP)
@click.option('--wait', is_flag=True, help='Wait until the validation run ends and show its checks')
@click.option('--timeout', type=click.IntRange(1, MAX_BUCKET_VALIDATION_WAIT_TIMEOUT), default=None,
              help=f'Seconds to wait with --wait (default {DEFAULT_BUCKET_VALIDATION_WAIT_TIMEOUT}, '
                   f'at most {MAX_BUCKET_VALIDATION_WAIT_TIMEOUT})')
@click.option('--json-output', is_flag=True, help='Output raw JSON response')
@click.pass_context
@requires_setup_and_auth
@requires_feature(FEATURE_RUNTIMEBUCKETS, runtime_buckets_off_message)
def validate(ctx: click.Context, bucket_id: str, wait: bool, timeout: Optional[int], json_output: bool):
    """
    Start a validation run of a registration's current settings.

    The run checks the bucket's owner and Region, versioning, encryption,
    public access, layout, a test write, prefix scope, events, CORS and the
    location, and takes up to about two minutes. With --wait the command
    reads the registration until the run ends, prints its checks, and exits
    1 when the run failed or the wait timed out (the run keeps going).

    Examples:
        vamscli bucket validate -b a1b2c3d4-e5f6-7890-abcd-ef1234567890
        vamscli bucket validate -b a1b2c3d4-e5f6-7890-abcd-ef1234567890 --wait
        vamscli bucket validate -b a1b2c3d4-e5f6-7890-abcd-ef1234567890 --wait --timeout 600 --json-output
    """
    # Setup/auth already validated by decorator
    if timeout is not None and not wait:
        raise click.ClickException("--timeout applies with --wait")
    api_client = _api_client(ctx)
    output_status(f"Starting a validation run of bucket registration '{bucket_id}'...", json_output)
    try:
        started = api_client.validate_bucket(bucket_id)
    except BucketRegistrationError as e:
        _fail(e, json_output)

    run_id = started.get('runId')
    if not wait or not run_id:
        def format_started(data: Dict[str, Any]) -> str:
            return '\n'.join([
                data.get('message', 'Validation started'),
                f"  Bucket ID: {data.get('bucketId', bucket_id)}",
                f"  Run ID: {data.get('runId', 'N/A')}",
                f"Check it with 'vamscli bucket get -b {bucket_id}', or start the next run with --wait.",
            ])

        output_result(started, json_output, cli_formatter=format_started)
        return started

    wait_seconds = timeout or DEFAULT_BUCKET_VALIDATION_WAIT_TIMEOUT
    output_status(f"Waiting up to {wait_seconds} seconds for validation run '{run_id}'...", json_output)

    def progress(state: Optional[str], elapsed: float) -> None:
        # One line per read while the run goes (a run takes up to about two minutes); none in JSON mode.
        output_status(f"  Still {state or 'starting'} after {int(elapsed)} seconds...", json_output)

    try:
        registration = wait_for_bucket_validation(api_client, bucket_id, run_id, wait_seconds,
                                                  on_progress=progress)
    except BucketValidationFailedError as e:
        if not json_output:
            # The checks show what to fix before the error line.
            output_status('\n'.join(["Validation:"] + validation_lines(
                {**e.json_fields, 'runId': run_id}, indent="  ")), False)
        _fail(e, json_output, helpful_message="Fix every failed check, then run 'vamscli bucket validate' again.")
    except BucketValidationTimeoutError as e:
        _fail(e, json_output)
    except BucketRegistrationError as e:
        _fail(e, json_output)

    result = {**started, 'validation': registration.get('validation')}
    # The registration the wait read last says whether there is anything to turn on: only a pending or
    # disabled one is enabled after a passed run (an active one already is).
    status = registration.get('status')

    def format_finished(data: Dict[str, Any]) -> str:
        lines = [f"Validation run '{run_id}' of bucket registration '{bucket_id}' passed."]
        lines.extend(validation_lines(data.get('validation'), indent="  "))
        if status in (BUCKET_STATUS_PENDING, BUCKET_STATUS_DISABLED):
            lines.append(f"Turn it on with 'vamscli bucket enable -b {bucket_id}'.")
        return '\n'.join(lines)

    output_result(result, json_output, cli_formatter=format_finished)
    return result


@bucket.command('delete')
@click.option('-b', '--bucket-id', required=True, help=_BUCKET_ID_HELP)
@click.option('--confirm', is_flag=True, help='Confirm the deletion of the registration')
@click.option('--json-output', is_flag=True, help='Output raw JSON response')
@click.pass_context
@requires_setup_and_auth
@requires_feature(FEATURE_RUNTIMEBUCKETS, runtime_buckets_off_message)
def delete(ctx: click.Context, bucket_id: str, confirm: bool, json_output: bool):
    """
    Delete a pending or disabled run-time bucket registration.

    A registration that was never active is removed. One that was active is
    disconnected: it stays, so its databases and assets still resolve (file
    actions answer 409) until the same bucket and prefix are registered
    again. Nothing in Amazon S3 changes. Disable an active registration
    first. The --confirm flag is required.

    Examples:
        vamscli bucket delete -b a1b2c3d4-e5f6-7890-abcd-ef1234567890 --confirm
        vamscli bucket delete -b a1b2c3d4-e5f6-7890-abcd-ef1234567890 --confirm --json-output
    """
    # Setup/auth already validated by decorator
    if not confirm:
        if json_output:
            output_result({
                "error": "Confirmation required",
                "message": "Deleting a bucket registration requires the --confirm flag",
                "bucketId": bucket_id,
            }, json_output=True)
        else:
            click.secho("⚠  Deleting a bucket registration requires explicit confirmation!", fg='yellow', bold=True)
            click.echo("A registration that was never active is removed; one that was active is disconnected.")
            click.echo()
            click.echo("Use --confirm flag to proceed with deletion.")
        raise click.ClickException("Confirmation required for bucket registration deletion")

    if not json_output:
        click.secho(f"⚠  You are about to delete bucket registration '{bucket_id}'", fg='red', bold=True)
        if not confirm_destructive_action():
            click.echo("Deletion cancelled.")
            return None

    api_client = _api_client(ctx)
    output_status(f"Deleting bucket registration '{bucket_id}'...", json_output)
    try:
        result = api_client.delete_bucket(bucket_id)
    except BucketRegistrationError as e:
        hint = None
        if isinstance(e, BucketRegistrationConflictError) and BUCKET_DELETE_ACTIVE_FRAGMENT in str(e).lower():
            hint = f"Run 'vamscli bucket disable -b {bucket_id}' first."
        _fail(e, json_output, helpful_message=hint)

    def format_delete(data: Dict[str, Any]) -> str:
        action = data.get('action')
        if action == BUCKET_DELETE_ACTION_REMOVED:
            outcome = "Removed: the registration was never active, so nothing named it and its record is gone."
        elif action == BUCKET_DELETE_ACTION_DISCONNECTED:
            outcome = ("Disconnected: the registration was active, so it is kept as disconnected. Its databases "
                       "and assets still resolve and refuse file actions until the bucket and prefix are "
                       "registered again.")
        else:
            outcome = f"Action: {action or 'not reported'}"
        return '\n'.join([
            data.get('message', 'Bucket registration deleted'),
            f"  Bucket ID: {data.get('bucketId', bucket_id)}",
            f"  {outcome}",
        ])

    output_result(result, json_output, cli_formatter=format_delete)
    return result
