# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The optional v2.7 to v2.8 ``enable_asset_capability`` step turns a capability on for existing assets through
vamscli. The migration tree carries no committed tests (infra Development Rule 6), so it is tested here with a
fake CLI that records every command and holds the asset and database state it would change.
"""

import importlib.util
import pathlib

import pytest

REPO_ROOT = pathlib.Path(__file__).resolve().parents[3]
STEP = REPO_ROOT / "infra" / "deploymentDataMigration" / "v2.7_to_v2.8" / "upgrade" / "enable_asset_capability.py"

_spec = importlib.util.spec_from_file_location("enable_asset_capability_under_test", STEP)
EAC = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(EAC)

CAP = "probeCap"


class FakeCli:
    """Answers vamscli commands from in-memory databases and assets, and applies updates to them."""

    def __init__(self, allowed=None, assets=None, page=2, fail_update=(), fail_get=(), no_location=()):
        self.allowed = {"db1": list(allowed if allowed is not None else [CAP])}
        self.assets = {"db1": {k: list(v) for k, v in (assets or {}).items()}}
        self.page, self.fail_update, self.fail_get = page, set(fail_update), set(fail_get)
        self.no_location = set(no_location)
        self.calls = []

    def writes(self):
        return [c for c in self.calls if c[1] == "update"]

    def __call__(self, args, profile=None):
        self.calls.append(list(args))
        kind, verb = args[0], args[1]
        db = args[args.index("-d") + 1]
        if kind == "database" and verb == "get":
            return 0, {"databaseId": db, "allowedAssetCapabilities": self.allowed[db]}
        if kind == "database" and verb == "update":
            self.allowed[db] = [args[i + 1] for i, a in enumerate(args) if a == "--allowed-capability"]
            return 0, {"success": True}
        if kind == "assets" and verb == "list":
            ids = sorted(self.assets[db])
            start = int(args[args.index("--starting-token") + 1]) if "--starting-token" in args else 0
            body = {"Items": [{"assetId": i} for i in ids[start:start + self.page]]}
            if start + self.page < len(ids):
                body["NextToken"] = str(start + self.page)
            return 0, body
        if kind == "assets" and verb == "get":
            if args[2] in self.fail_get:
                return 1, {"error": "not found"}
            location = {} if args[2] in self.no_location else {"assetLocation": {"Key": f"{db}/{args[2]}/"}}
            return 0, {"assetId": args[2], "assetCapabilities": self.assets[db][args[2]], **location}
        if kind == "assets" and verb == "update":
            if args[2] in self.fail_update:
                return 1, {"error": "Capability refused", "code": "CAPABILITY_NOT_AVAILABLE_FOR_ASSET"}
            self.assets[db][args[2]] = [args[i + 1] for i, a in enumerate(args) if a == "--capability"]
            return 0, {"success": True}
        raise AssertionError(f"unexpected command {args}")


class NoWaitPacer:
    def __init__(self):
        self.waits = 0

    def wait(self):
        self.waits += 1


def _run(cli, *extra, pacer=None, read_pacer=None):
    lines = []
    rc = EAC.main(["--capability", CAP, "--database-id", "db1", *extra], cli=cli, pacer=pacer or NoWaitPacer(),
                  out=lines.append, read_pacer=read_pacer or NoWaitPacer())
    return rc, lines


def test_dry_run_writes_nothing_and_lists_each_change():
    cli = FakeCli(assets={"a": [], "b": [CAP], "c": ["zeta"]})
    rc, lines = _run(cli)
    assert rc == 0
    assert cli.writes() == []
    assert "  would set db1/a: ['probeCap']" in lines
    assert "  would set db1/c: ['probeCap', 'zeta']" in lines
    assert lines[-1] == "2 to change, 1 skipped, 0 not eligible, 0 failed"


def test_execute_adds_the_capability_and_keeps_the_ids_an_asset_holds():
    cli = FakeCli(assets={"a": [], "b": [CAP], "c": ["zeta"]})
    rc, _ = _run(cli, "--execute")
    assert rc == 0
    assert cli.assets["db1"] == {"a": [CAP], "b": [CAP], "c": [CAP, "zeta"]}
    assert {c[2] for c in cli.writes()} == {"a", "c"}


def test_a_second_run_changes_nothing():
    cli = FakeCli(assets={"a": [], "c": ["zeta"]})
    _run(cli, "--execute")
    cli.calls.clear()
    rc, lines = _run(cli, "--execute")
    assert rc == 0
    assert cli.writes() == []
    assert lines[-1] == "0 changed, 2 skipped, 0 not eligible, 0 failed"


def test_every_page_of_the_asset_list_is_read():
    cli = FakeCli(assets={f"a{i}": [] for i in range(5)}, page=2)
    _run(cli, "--execute")
    assert all(v == [CAP] for v in cli.assets["db1"].values())


def test_a_database_that_does_not_allow_the_capability_is_skipped_by_default():
    cli = FakeCli(allowed=[], assets={"a": []})
    rc, lines = _run(cli, "--execute")
    assert rc == 0
    assert cli.writes() == []
    assert cli.allowed["db1"] == []
    assert any("does not allow 'probeCap'; skipped" in line for line in lines)


def test_allow_on_database_adds_it_to_the_allowed_list_keeping_the_others():
    cli = FakeCli(allowed=["other"], assets={"a": []})
    rc, _ = _run(cli, "--allow-on-database", "--execute")
    assert rc == 0
    assert cli.allowed["db1"] == ["other", CAP]
    assert cli.assets["db1"]["a"] == [CAP]


def test_allow_on_database_in_a_dry_run_changes_no_database():
    cli = FakeCli(allowed=[], assets={"a": []})
    rc, lines = _run(cli, "--allow-on-database")
    assert rc == 0
    assert cli.writes() == []
    assert any("would allow 'probeCap'" in line for line in lines)


def test_a_refused_or_unreadable_asset_fails_the_run_and_the_rest_continue():
    cli = FakeCli(assets={"a": [], "b": [], "c": []}, fail_update={"a"}, fail_get={"b"})
    rc, lines = _run(cli, "--execute")
    assert rc == 1
    assert cli.assets["db1"]["c"] == [CAP]
    assert lines[-1] == "1 changed, 0 skipped, 0 not eligible, 2 failed"


def test_each_update_waits_for_the_pacer():
    pacer = NoWaitPacer()
    cli = FakeCli(assets={"a": [], "b": [], "c": [CAP]})
    _run(cli, "--execute", pacer=pacer)
    assert pacer.waits == 2


def test_the_pacer_spaces_calls_to_the_rate():
    now = [0.0]
    slept = []

    def sleep(seconds):
        slept.append(seconds)
        now[0] += seconds

    pacer = EAC.Pacer(30, clock=lambda: now[0], sleep=sleep)
    pacer.wait()
    now[0] += 0.5
    pacer.wait()
    assert slept == [pytest.approx(1.5)]


def test_a_failed_listing_stops_with_exit_code_2():
    def cli(args, profile=None):
        return 1, {"error": "denied"}
    rc, lines = _run(cli, "--execute")
    assert rc == 2
    assert lines[-1].startswith("Stopped: database get db1 failed")


def test_max_per_minute_below_one_is_refused():
    with pytest.raises(SystemExit):
        EAC.parse_args(["--capability", CAP, "--database-id", "db1", "--max-per-minute", "0"])


def test_a_dry_run_lists_an_asset_without_a_folder_location_as_not_eligible():
    cli = FakeCli(assets={"a": [], "b": []}, no_location=["b"])
    rc, lines = _run(cli)
    assert rc == 0 and cli.writes() == []
    assert "  would set db1/a: ['probeCap']" in lines
    assert any(line.startswith("  not eligible db1/b:") for line in lines)
    assert lines[-1] == "1 to change, 0 skipped, 1 not eligible, 0 failed"


def test_execute_leaves_a_not_eligible_asset_out_and_does_not_fail_the_run():
    cli = FakeCli(assets={"a": [], "b": []}, no_location=["b"])
    rc, lines = _run(cli, "--execute")
    assert rc == 0
    assert {c[2] for c in cli.writes()} == {"a"}
    assert lines[-1] == "1 changed, 0 skipped, 1 not eligible, 0 failed"


def test_the_dry_run_paces_every_list_page_and_asset_read():
    cli = FakeCli(assets={f"a{i}": [] for i in range(5)}, page=2)
    reads, writes = NoWaitPacer(), NoWaitPacer()
    rc, _ = _run(cli, pacer=writes, read_pacer=reads)
    assert rc == 0 and cli.writes() == []
    assert reads.waits == 3 + 5  # three list pages, five asset reads
    assert writes.waits == 0


def test_max_reads_per_minute_below_one_is_refused():
    with pytest.raises(SystemExit):
        EAC.parse_args(["--capability", CAP, "--database-id", "db1", "--max-reads-per-minute", "0"])
