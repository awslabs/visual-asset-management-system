#!/usr/bin/env python3
# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""Optional v2.7 to v2.8 step: turn an asset capability on for the assets a deployment already holds.

No data migration is required to upgrade to v2.8: an asset row without ``assetCapabilities`` and a database
row without ``allowedAssetCapabilities`` or ``defaultAssetCapabilities`` read as empty lists. No database
allows a capability until an administrator adds it. This step is for an operator who turns a capability on
(an add-on's capability, for example) over assets that exist already, instead of
one asset at a time.

It works through the VAMS API with ``vamscli`` and never writes DynamoDB directly, so:

- the API runs every check it runs for a user: the capability is available in the deployment, the
  database allows it, the asset is eligible (bucket Region, versioning, location), and the caller's role
  may set it (the capability's governing route);
- the asset record gets exactly what an API update writes, and the asset table stream notifies search
  and any add-on as it does for any update;
- table names, Regions and partitions come from the deployment through the API; nothing is hardcoded.

Safe by default:

- dry run unless ``--execute`` is given; the dry run lists every change and writes nothing. It also checks what
  the asset read shows about eligibility (an asset with no stored folder location is listed as not eligible and
  left out, in a dry run and in a real run). The bucket Region, bucket versioning and the capability's own
  location checks are decided by the API when the update is made, so a dry run cannot prove them: an asset it
  lists can still be refused (and counted as failed) on ``--execute``;
- reads are paced as well as writes: ``--max-reads-per-minute`` (default 120) spaces the asset list pages and
  asset reads, so a dry run over a large database does not flood the API;
- idempotent: an asset that already holds the capability is skipped, and each asset's current list is
  read just before its update, so the capabilities it already holds are kept;
- archived assets are skipped (the asset list leaves them out);
- ``--max-per-minute`` (default 30) spaces the updates, so the runs a capability starts (the catalog
  pipeline, for example) enter the workflow queue gradually;
- ``--allow-on-database`` is off by default. With it, a database whose allowed list lacks the capability
  gets it added (the default list is not changed); without it such a database is reported and skipped.

Exit code 0 when every planned change succeeded (or the dry run finished), 1 when any failed, 2 on a usage
or listing error. Re-running after a partial run continues where it stopped.

Example (dry run, then the real run):

    python enable_asset_capability.py --capability <capabilityId> --database-id my-db
    python enable_asset_capability.py --capability <capabilityId> --database-id my-db --allow-on-database --execute
"""
import argparse
import json
import subprocess
import sys
import time
from typing import Callable, Dict, List, Optional, Tuple

VAMSCLI = ["vamscli"]
PAGE_SIZE = 100
DEFAULT_MAX_PER_MINUTE = 30
DEFAULT_MAX_READS_PER_MINUTE = 120


class ListingError(RuntimeError):
    """A read the plan depends on failed; nothing after it is attempted."""


def run_cli(args: List[str], profile: Optional[str] = None) -> Tuple[int, dict]:
    """Run one vamscli command with ``--json-output`` and return (exit code, parsed body)."""
    cmd = VAMSCLI + (["--profile", profile] if profile else []) + args + ["--json-output"]
    proc = subprocess.run(cmd, capture_output=True, text=True)
    try:
        body = json.loads(proc.stdout or "{}")
    except ValueError:
        body = {"error": (proc.stdout or proc.stderr or "")[:300]}
    if not isinstance(body, dict):
        body = {"value": body}
    return proc.returncode, body


def _message(body: dict) -> dict:
    """The API's payload whether or not the CLI wrapped it in ``message``."""
    inner = body.get("message")
    return inner if isinstance(inner, dict) else body


def _error_text(body: dict) -> str:
    return str(body.get("error") or body.get("message") or body)[:300]


def get_database(cli: Callable, database_id: str, profile: Optional[str]) -> dict:
    rc, body = cli(["database", "get", "-d", database_id], profile)
    if rc != 0:
        raise ListingError(f"database get {database_id} failed: {_error_text(body)}")
    return _message(body)


def list_asset_ids(cli: Callable, database_id: str, profile: Optional[str],
                   read_pacer: Optional["Pacer"] = None) -> List[str]:
    """Every live (not archived) asset id of the database, in API order."""
    ids, token = [], None
    while True:
        if read_pacer:
            read_pacer.wait()
        args = ["assets", "list", "-d", database_id, "--page-size", str(PAGE_SIZE)]
        if token:
            args += ["--starting-token", token]
        rc, body = cli(args, profile)
        if rc != 0:
            raise ListingError(f"assets list {database_id} failed: {_error_text(body)}")
        for item in body.get("Items") or []:
            if item.get("assetId"):
                ids.append(item["assetId"])
        token = body.get("NextToken")
        if not token:
            return ids


def get_asset(cli: Callable, database_id: str, asset_id: str, profile: Optional[str]) -> Optional[dict]:
    """The asset record, or None when it cannot be read."""
    rc, body = cli(["assets", "get", asset_id, "-d", database_id], profile)
    if rc != 0:
        return None
    return _message(body)


def not_eligible_reason(asset: dict) -> Optional[str]:
    """Why the asset can be told from its own record to fail the API's eligibility check, or None. Only a
    missing stored folder location is visible here; the bucket Region, bucket versioning and a capability's
    own location check are decided by the API on the update."""
    location = asset.get("assetLocation")
    if not isinstance(location, dict) or not location.get("Key"):
        return "the asset has no stored folder location"
    return None


def plan_asset(current: List[str], capability: str) -> Optional[List[str]]:
    """The list to write, or None when the asset holds the capability already. Existing ids are kept."""
    if capability in current:
        return None
    return sorted(set(current) | {capability})


class Pacer:
    """Spaces calls to at most ``per_minute`` a minute."""

    def __init__(self, per_minute: int, clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], None] = time.sleep):
        self.interval = 60.0 / per_minute
        self.clock, self.sleep, self.last = clock, sleep, None

    def wait(self) -> None:
        now = self.clock()
        if self.last is not None and now - self.last < self.interval:
            self.sleep(self.interval - (now - self.last))
            now = self.clock()
        self.last = now


def process_database(cli: Callable, database_id: str, args, pacer: Pacer, out=print,
                     read_pacer: Optional[Pacer] = None) -> Dict[str, int]:
    counts = {"changed": 0, "skipped": 0, "not_eligible": 0, "failed": 0}
    database = get_database(cli, database_id, args.profile)
    allowed = list(database.get("allowedAssetCapabilities") or [])
    if args.capability not in allowed:
        if not args.allow_on_database:
            out(f"{database_id}: does not allow '{args.capability}'; skipped "
                f"(pass --allow-on-database to add it to the allowed list)")
            counts["skipped"] += 1
            return counts
        new_allowed = sorted(set(allowed) | {args.capability})
        if not args.execute:
            out(f"{database_id}: would allow '{args.capability}' (allowed list {new_allowed})")
        else:
            cmd = ["database", "update", "-d", database_id]
            for capability_id in new_allowed:
                cmd += ["--allowed-capability", capability_id]
            rc, body = cli(cmd, args.profile)
            if rc != 0:
                out(f"{database_id}: FAILED to allow '{args.capability}': {_error_text(body)}")
                counts["failed"] += 1
                return counts
            out(f"{database_id}: allowed '{args.capability}'")

    for asset_id in list_asset_ids(cli, database_id, args.profile, read_pacer):
        if read_pacer:
            read_pacer.wait()
        asset = get_asset(cli, database_id, asset_id, args.profile)
        if asset is None:
            out(f"  FAILED {database_id}/{asset_id}: the asset could not be read")
            counts["failed"] += 1
            continue
        current = list(asset.get("assetCapabilities") or [])
        target = plan_asset(current, args.capability)
        if target is None:
            counts["skipped"] += 1
            continue
        reason = not_eligible_reason(asset)
        if reason:
            out(f"  not eligible {database_id}/{asset_id}: {reason}; left out")
            counts["not_eligible"] += 1
            continue
        if not args.execute:
            out(f"  would set {database_id}/{asset_id}: {target}")
            counts["changed"] += 1
            continue
        pacer.wait()
        cmd = ["assets", "update", asset_id, "-d", database_id]
        for capability_id in target:
            cmd += ["--capability", capability_id]
        rc, body = cli(cmd, args.profile)
        if rc == 0:
            out(f"  set {database_id}/{asset_id}: {target}")
            counts["changed"] += 1
        else:
            out(f"  FAILED {database_id}/{asset_id}: {_error_text(body)}")
            counts["failed"] += 1
    return counts


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--capability", required=True, help="capability id to turn on")
    parser.add_argument("--database-id", action="append", required=True, dest="database_ids",
                        help="database to process (repeat for more than one)")
    parser.add_argument("--allow-on-database", action="store_true",
                        help="add the capability to a database's allowed list when it is missing (off by default)")
    parser.add_argument("--max-per-minute", type=int, default=DEFAULT_MAX_PER_MINUTE,
                        help=f"asset updates per minute (default {DEFAULT_MAX_PER_MINUTE})")
    parser.add_argument("--max-reads-per-minute", type=int, default=DEFAULT_MAX_READS_PER_MINUTE,
                        help=f"asset list and asset reads per minute (default {DEFAULT_MAX_READS_PER_MINUTE})")
    parser.add_argument("--profile", default=None, help="vamscli profile")
    parser.add_argument("--execute", action="store_true", help="write; without it nothing is changed")
    args = parser.parse_args(argv)
    if args.max_per_minute < 1:
        parser.error("--max-per-minute must be at least 1")
    if args.max_reads_per_minute < 1:
        parser.error("--max-reads-per-minute must be at least 1")
    return args


def main(argv=None, cli: Callable = run_cli, pacer: Optional[Pacer] = None, out=print,
         read_pacer: Optional[Pacer] = None) -> int:
    args = parse_args(argv)
    pacer = pacer or Pacer(args.max_per_minute)
    read_pacer = read_pacer or Pacer(args.max_reads_per_minute)
    out(f"Capability '{args.capability}'" + ("" if args.execute else " (dry run: nothing is written)"))
    totals = {"changed": 0, "skipped": 0, "not_eligible": 0, "failed": 0}
    try:
        for database_id in args.database_ids:
            for key, value in process_database(cli, database_id, args, pacer, out, read_pacer).items():
                totals[key] += value
    except ListingError as err:
        out(f"Stopped: {err}")
        return 2
    verb = "changed" if args.execute else "to change"
    out(f"{totals['changed']} {verb}, {totals['skipped']} skipped, "
        f"{totals['not_eligible']} not eligible, {totals['failed']} failed")
    return 1 if totals["failed"] else 0


if __name__ == "__main__":
    sys.exit(main())
