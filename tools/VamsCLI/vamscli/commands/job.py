"""Job commands for VamsCLI.

A job is a unit of asynchronous work of a registered kind, run by the VAMS core job framework:

    job kinds
    job list [--kind K] [--state S] [-d DB -a ASSET [--all-users]] [--page-size N] [--starting-token T]
    job get -j JOB_ID
    job create --kind K [--params-file F] [--param KEY=VALUE ...]
    job cancel -j JOB_ID --confirm
    job output-url JOB_ID OUTPUT_ID

The API decides what the caller may see, create and cancel; these commands never filter, derive or
infer a permission on their own. A job of another user is never readable by id: the answer is the
same `not found` as for an unknown id.
"""

from builtins import list as builtin_list  # Avoid namespace collision with the 'list' command
from typing import Optional, Tuple

import click

from ..constants import JOB_PAGE_SIZE_MAX, JOB_STATES
from ..utils.api_client import APIClient
from ..utils.confirmation import confirm_destructive_action
from ..utils.decorators import get_profile_manager_from_context, requires_setup_and_auth
from ..utils.exceptions import (
    APIError,
    InvalidJobRequestError,
    JobError,
    JobKindNotFoundError,
    JobLimitError,
    JobNotCancellableError,
    JobNotFoundError,
)
from ..utils.jobs import build_params, format_job, format_job_list, format_kind_list, format_output_url
from ..utils.json_output import output_error, output_result, output_status, output_warning

# The domain errors every command reports, most specific first: (class, heading, hint).
_ERROR_PRESENTATION = (
    (JobNotFoundError, "Job Not Found",
     "Use 'vamscli job list' to see your jobs. A job is removed after its kind's retention period."),
    (JobKindNotFoundError, "Job Kind Not Found",
     "Use 'vamscli job kinds' to see the kinds you may use."),
    (JobLimitError, "Job Limit Reached",
     "Wait for one of your open jobs of this kind to finish, or cancel one with 'vamscli job cancel'."),
    (JobNotCancellableError, "Job Not Cancellable", None),
    (InvalidJobRequestError, "Invalid Job Request", None),
    (JobError, "Job Error", None),
    (APIError, "API Error", None),
)

_HANDLED_ERRORS = (JobError, APIError)


def _report(error: Exception, json_output: bool) -> None:
    """Print a handled business error (JSON mode exits 1 here) and fail the command."""
    for error_class, heading, hint in _ERROR_PRESENTATION:
        if isinstance(error, error_class):
            output_error(error, json_output, error_type=heading, helpful_message=hint)
            break
    else:
        output_error(error, json_output)
    raise click.ClickException(str(error))


def _api_client(ctx: click.Context) -> APIClient:
    profile_manager = get_profile_manager_from_context(ctx)
    config = profile_manager.load_config()
    return APIClient(config['api_gateway_url'], profile_manager)


@click.group(name='job')
def job():
    """Jobs: list the job kinds, start a job, follow it and cancel it.

    A job belongs to the user who created it and is removed after its kind's retention period.
    'job list' shows your own jobs; with -d (and -a) it can also show every user's jobs for one database or asset
    (--all-users) when your role allows it.
    """
    pass


@job.command()
@click.option('--json-output', is_flag=True, help='Output raw JSON response')
@click.pass_context
@requires_setup_and_auth
def kinds(ctx: click.Context, json_output: bool):
    """List the job kinds you may use, with each kind's params JSON schema.

    Examples:
        vamscli job kinds
        vamscli job kinds --json-output
    """
    # Setup/auth already validated by decorator
    api_client = _api_client(ctx)

    output_status("Retrieving job kinds...", json_output)
    try:
        result = api_client.list_job_kinds()
        items = builtin_list(result.get('Items') or []) if isinstance(result, dict) else []
        output_result(result, json_output,
                      success_message=f"Found {len(items)} job kind(s)",
                      cli_formatter=format_kind_list)
        return result
    except _HANDLED_ERRORS as e:
        _report(e, json_output)


@job.command()
@click.option('--kind', default=None, help='Only jobs of this kind')
@click.option('--state', type=click.Choice(JOB_STATES), default=None, help='Only jobs in this state')
@click.option('-d', '--database-id', default=None, help='Database ID (alone: that database\'s jobs; with -a: one asset)')
@click.option('-a', '--asset-id', default=None, help='Asset ID (needs -d: one asset only)')
@click.option('--all-users', is_flag=True,
              help="List every user's jobs for the database (-d) or asset (-d and -a), with a role the API allows "
                   "that list for)")
@click.option('--page-size', type=click.IntRange(1, JOB_PAGE_SIZE_MAX), default=None,
              help=f'Jobs per page (1-{JOB_PAGE_SIZE_MAX})')
@click.option('--starting-token', default=None, help='Token for pagination')
@click.option('--json-output', is_flag=True, help='Output raw JSON response')
@click.pass_context
@requires_setup_and_auth
def list(ctx: click.Context, kind: Optional[str], state: Optional[str], database_id: Optional[str],
         asset_id: Optional[str], all_users: bool, page_size: Optional[int],
         starting_token: Optional[str], json_output: bool):
    """List jobs, newest first: yours, yours for one database or asset, or (--all-users) every user's for one.

    A page can hold fewer jobs than the page size and still carry a next-page token.

    Examples:
        vamscli job list
        vamscli job list --kind core.Example --state RUNNING
        vamscli job list -d my-db -a my-asset
        vamscli job list -d my-db -a my-asset --all-users
        vamscli job list --page-size 50 --starting-token <token>
    """
    # Setup/auth already validated by decorator
    api_client = _api_client(ctx)

    output_status("Retrieving jobs...", json_output)
    try:
        result = api_client.list_jobs(
            kind=kind, state=state, database_id=database_id, asset_id=asset_id,
            page_size=page_size, starting_token=starting_token, all_users=all_users)
        items = builtin_list(result.get('Items') or []) if isinstance(result, dict) else []
        more = isinstance(result, dict) and result.get('NextToken')
        output_result(result, json_output,
                      success_message=f"Found {len(items)} job(s)" + (" on this page (more follow)" if more else ""),
                      cli_formatter=format_job_list)
        return result
    except _HANDLED_ERRORS as e:
        _report(e, json_output)


@job.command()
@click.option('-j', '--job-id', required=True, help='[REQUIRED] Job ID')
@click.option('--json-output', is_flag=True, help='Output raw JSON response')
@click.pass_context
@requires_setup_and_auth
def get(ctx: click.Context, job_id: str, json_output: bool):
    """Show one of your jobs, with its state, progress and outputs.

    Examples:
        vamscli job get -j <job-id>
        vamscli job get -j <job-id> --json-output
    """
    # Setup/auth already validated by decorator
    api_client = _api_client(ctx)

    output_status(f"Retrieving job '{job_id}'...", json_output)
    try:
        result = api_client.get_job(job_id)
        output_result(result, json_output, cli_formatter=format_job)
        return result
    except _HANDLED_ERRORS as e:
        _report(e, json_output)


@job.command()
@click.option('--kind', required=True, help='[REQUIRED] Job kind ID (see "job kinds")')
@click.option('--params-file', default=None,
              type=click.Path(exists=True, dir_okay=False, readable=True),
              help='JSON file holding the params object (the kind sets the size limit)')
@click.option('--param', 'param_options', multiple=True,
              help='One param as KEY=VALUE (repeat for several). VALUE is read as JSON when it is '
                   'valid JSON (5, true, ["a"]), otherwise as text. Overrides the same key in '
                   '--params-file.')
@click.option('--json-output', is_flag=True, help='Output raw JSON response')
@click.pass_context
@requires_setup_and_auth
def create(ctx: click.Context, kind: str, params_file: Optional[str],
           param_options: Tuple[str, ...], json_output: bool):
    """Create a job of a registered kind.

    The kind's params schema is in 'job kinds --json-output'. The job is owned by you; a client-sent
    owner is not accepted. Follow it with 'job get'.

    Examples:
        vamscli job create --kind core.Example --param databaseId=my-db --param assetId=my-asset
        vamscli job create --kind core.Example --params-file params.json
        vamscli job create --kind core.Example --params-file params.json --param limit=10
    """
    # Setup/auth already validated by decorator
    api_client = _api_client(ctx)

    try:
        params = build_params(params_file, param_options)
        output_status(f"Creating a job of kind '{kind}'...", json_output)
        result = api_client.create_job(kind, params)
        output_result(result, json_output, success_message="✓ Job created!",
                      cli_formatter=format_job)
        return result
    except _HANDLED_ERRORS as e:
        _report(e, json_output)


@job.command()
@click.option('-j', '--job-id', required=True, help='[REQUIRED] Job ID')
@click.option('--confirm', is_flag=True, help='Confirm cancelling the job')
@click.option('--json-output', is_flag=True, help='Output raw JSON response')
@click.pass_context
@requires_setup_and_auth
def cancel(ctx: click.Context, job_id: str, confirm: bool, json_output: bool):
    """Cancel one of your jobs.

    A kind that cancels at once ends CANCELLED. For the others the job stays open with a cancel
    requested until its backend confirms the end; follow it with 'job get'. A job that already ended,
    or whose kind cannot be cancelled, is refused. The --confirm flag is required.

    Examples:
        vamscli job cancel -j <job-id> --confirm
    """
    # Setup/auth already validated by decorator
    api_client = _api_client(ctx)

    try:
        if not confirm:
            output_warning("⚠  Cancelling a job requires explicit confirmation! Use the --confirm flag.",
                           json_output)
            raise InvalidJobRequestError("Cancelling a job requires the --confirm flag")
        if not json_output and not confirm_destructive_action():
            output_status("Cancellation aborted.", json_output)
            return None
        output_status(f"Cancelling job '{job_id}'...", json_output)
        result = api_client.cancel_job(job_id)
        output_result(result, json_output, success_message="✓ Job cancel accepted!",
                      cli_formatter=format_job)
        return result
    except _HANDLED_ERRORS as e:
        _report(e, json_output)


@job.command(name='output-url')
@click.argument('job_id')
@click.argument('output_id')
@click.option('--json-output', is_flag=True, help='Output raw JSON response')
@click.pass_context
@requires_setup_and_auth
def output_url(ctx: click.Context, job_id: str, output_id: str, json_output: bool):
    """Get a short-lived download link for one output of a job.

    The output ids are in the job's 'outputs' (see 'job get --json-output'). The API decides who may
    ask, and the job's kind checks the output again when the link is requested. The link is a bearer
    credential: anyone holding it can download the output until it expires, so do not share it or
    paste it into a ticket or log.

    Examples:
        vamscli job output-url <job-id> <output-id>
        vamscli job output-url <job-id> <output-id> --json-output
    """
    # Setup/auth already validated by decorator
    api_client = _api_client(ctx)

    output_status(f"Requesting the link for output '{output_id}' of job '{job_id}'...", json_output)
    try:
        result = api_client.get_job_output_url(job_id, output_id)
        output_result(result, json_output, success_message="✓ Output link ready!",
                      cli_formatter=format_output_url)
        return result
    except _HANDLED_ERRORS as e:
        _report(e, json_output)
