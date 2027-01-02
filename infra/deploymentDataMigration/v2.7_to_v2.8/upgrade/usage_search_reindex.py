#!/usr/bin/env python3
# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""
v2.7 to v2.8 search reindex (#3103): the last step of the usage metrics migration. It writes every asset and file
document of the search indexes again, so the index carries the upload fields the upload backfill just wrote and
every counter the counter table holds at that time (``num_um_*`` counts and ``date_um_*`` times).

Run it AFTER ``usage_upload_backfill.py --apply`` (and after ``usage_metrics_reconcile.py``): a document is written
from the counter row as it is when the reindexer reads it, so a reindex that runs before the backfill leaves the
upload fields of every existing asset out of the index until the asset's next change.

It invokes the deployed OpenSearch reindexer (``crOsReindexer``, the function ``tools/reindex_utility.py`` invokes)
with the same payload and the same code the v2.6 to v2.7 ``searchValueCopies`` step uses, so it is idempotent: a
repeat writes the same documents again, and existing documents are overwritten in place, so search keeps answering
during the run. The asset and file indexers read each entity's counter row and put its fields in the document, and
never put the last actor in an index.

This tool writes no counter: it only reads the counter table through the reindexer. Download and viewer counts and
dates are not backfilled, so the index holds exactly what the counter table holds.

A dry run (the default) asks the reindexer to count and writes nothing. ``--apply`` needs ``--confirm-account``.
On a deployment without OpenSearch the reindexer is not published; the step is skipped with a message and exits 0.
"""

import argparse
import importlib.util
import logging
import os
import sys
from typing import Any, Optional

import boto3
from botocore.config import Config

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(_HERE, "..", "..", "tools"))
from ssm_resource_lookup import ResourceParamKeys, SsmResourceLookup  # noqa: E402

logger = logging.getLogger("usage_search_reindex")

STEP = "usageSearchReindex"
EXIT_OK = 0
EXIT_ERRORS = 1
EXIT_USAGE = 2
_COPIES_PATH = os.path.join(_HERE, "..", "..", "v2.6_to_v2.7", "upgrade", "search_value_copies.py")


def _load_value_copies() -> Any:
    """The v2.6 to v2.7 reindexer invocation, loaded by path (the migration folders are not packages)."""
    spec = importlib.util.spec_from_file_location("search_value_copies_for_usage", _COPIES_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Reindex the asset and file search indexes so they carry the usage fields (#3103). Run it after "
                    "the upload backfill. A dry run unless --apply is given.",
        formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--resource-prefix", dest="resource_prefix", default=None,
                        help="SSM resource-name prefix, the core stack output ResourceNamesSSMParamPrefixOutput. "
                             "Required unless --reindexer-function-name is given.")
    parser.add_argument("--reindexer-function-name", dest="reindexer_function_name", default=None,
                        help="override: the OpenSearch reindexer function name (the core stack output "
                             "OpenSearchReindexerFunctionNameOutput)")
    parser.add_argument("--profile", default=None, help="AWS profile name")
    parser.add_argument("--region", default=None, help="AWS region of the deployment")
    parser.add_argument("--apply", action="store_true",
                        help="write the documents. Without it the command is a dry run that counts and writes nothing.")
    parser.add_argument("--confirm-account", dest="confirm_account", default=None,
                        help="with --apply: the 12-digit account id the credentials must belong to")
    parser.add_argument("--async", dest="async_invoke", action="store_true",
                        help="submit the reindexer asynchronously and return at once (for a very large index)")
    parser.add_argument("--limit", type=int, default=None, help="a trial run: reindex about this many documents only")
    parser.add_argument("--log-level", choices=["DEBUG", "INFO", "WARNING", "ERROR"], default="INFO")
    return parser


def plan_for(args: argparse.Namespace, copies: Any, session: Any) -> Any:
    """The reindexer to invoke: the override, else the name the deployment publishes. None published: skip."""
    override = args.reindexer_function_name or None
    published: Optional[str] = None
    if override is None:
        if not args.resource_prefix:
            return copies.ValueCopiesPlan(
                "error", reason="Name the deployment with --resource-prefix, or give --reindexer-function-name.")
        try:
            lookup = SsmResourceLookup(args.resource_prefix, args.profile, args.region)
            published = lookup.resolve(ResourceParamKeys.CR_OS_REINDEXER_FUNCTION)
        except KeyError:
            published = None
        except Exception as error:  # the lookup raises many AWS error types
            return copies.ValueCopiesPlan(
                "error", reason=f"the SSM parameters under {args.resource_prefix} could not be read "
                                f"({type(error).__name__}).")
    return copies.plan_search_value_copies(published, override)


def run(args: argparse.Namespace, session: Any = None, lambda_client: Any = None) -> int:
    logging.basicConfig(level=getattr(logging, args.log_level), format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("botocore").setLevel(logging.WARNING)
    copies = _load_value_copies()
    kwargs = {}
    if args.profile:
        kwargs["profile_name"] = args.profile
    if args.region:
        kwargs["region_name"] = args.region
    session = session or boto3.Session(**kwargs)
    if args.apply:
        if not args.confirm_account or not (len(args.confirm_account) == 12 and args.confirm_account.isdigit()):
            print("--apply needs --confirm-account with the 12-digit id of the account you mean to change.",
                  file=sys.stderr)
            return EXIT_USAGE
        if session.client("sts").get_caller_identity()["Account"] != args.confirm_account:
            print("The credentials belong to another account than --confirm-account; nothing was changed.",
                  file=sys.stderr)
            return EXIT_USAGE
    if args.limit is not None and args.limit < 1:
        print("--limit must be a positive number.", file=sys.stderr)
        return EXIT_USAGE
    plan = plan_for(args, copies, session)
    if plan.action == "skip":
        print(f"{STEP}: {plan.reason}")
        return EXIT_OK
    if plan.action == "error":
        print(f"{STEP}: failed: {plan.reason}", file=sys.stderr)
        return EXIT_ERRORS
    # A read timeout is expected for a large index: the reindexer keeps running (see run_step).
    lambda_client = lambda_client or session.client(
        "lambda", config=Config(read_timeout=900, retries={"max_attempts": 2}))
    logger.info("%s: usage search reindex", "APPLY" if args.apply else "DRY RUN (nothing is written)")
    result = copies.run_step(lambda_client, plan, not args.apply, args.limit, args.async_invoke, logger)
    print(f"{STEP}: {result['outcome']}")
    return EXIT_OK if result["rc"] == 0 else EXIT_ERRORS


def main(argv: Optional[list] = None) -> int:
    return run(build_parser().parse_args(argv))


if __name__ == "__main__":
    sys.exit(main())
