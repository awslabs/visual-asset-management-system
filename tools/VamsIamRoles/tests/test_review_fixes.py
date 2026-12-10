"""Regression tests for the static review findings D1 to D9 of PR #2628."""

from __future__ import annotations

import copy
import json
import unittest

from fakeaws import World
from helpers import load, run_cli
from test_aws_commands import ACCOUNT, POOL, AwsCase
from vams_iam_roles.canon import canonical, doc_hash


class D1GainAndLoss(AwsCase):
    def test_a_policy_that_gains_and_loses_a_statement_is_applied_additively(self):
        old_path, old = self.make_plan()
        world = World()
        self.assertEqual(self.apply_all(world, old_path)[0], 0)
        new = copy.deepcopy(old)
        role = next(r for r in new["roles"] if r["inline"] and len(next(iter(r["inline"].values()))["Statement"]) > 1)
        policy = next(iter(role["inline"]))
        statements = role["inline"][policy]["Statement"]
        lost = copy.deepcopy(statements[0])
        statements[0] = dict(statements[0], Action=["s3:GetBucketLocation"], Resource="*")  # replaces the first statement
        gained = copy.deepcopy(statements[0])
        role["statements"] = copy.deepcopy(statements)
        live_before = copy.deepcopy(world.iam.roles[role["name"]]["inline"][policy])
        new_path = self.tmp / "new.json"
        self.write_plan(new_path, new)
        code, out, _err = self.apply_all(world, new_path)
        result = json.loads(out)
        self.assertEqual(code, 7, out)  # the removal part is still blocked
        self.assertEqual([c["kind"] for c in result["changes"] if c["role"] == role["name"]], ["put-inline"])
        self.assertEqual([b["kind"] for b in result["blocked"] if b["role"] == role["name"]], ["put-inline"])
        live = world.iam.roles[role["name"]]["inline"][policy]
        statements_now = [json.dumps(s, sort_keys=True) for s in canonical(live)["Statement"]]
        self.assertIn(json.dumps(canonical({"Statement": [gained]})["Statement"][0], sort_keys=True), statements_now)  # the new statement is in
        for statement in live_before["Statement"]:  # every old statement stays until a removal plan
            self.assertIn(json.dumps(canonical({"Statement": [statement]})["Statement"][0], sort_keys=True), statements_now)
        self.assertEqual(world.iam.removals(), [])
        # the removal plan then drops the lost statement
        removal_path = self.tmp / "removal.json"
        self.assertEqual(run_cli("diff", str(old_path), str(new_path), "--removal-plan", str(removal_path))[0], 11)
        code, out, _err = self.apply_all(world, removal_path, "--allow-removal")
        self.assertEqual(code, 0, out)
        self.assertEqual(doc_hash(world.iam.roles[role["name"]]["inline"][policy]), doc_hash(role["inline"][policy]))
        self.assertNotIn(json.dumps(lost, sort_keys=True), json.dumps(world.iam.roles[role["name"]]["inline"][policy], sort_keys=True))


if __name__ == "__main__":
    unittest.main()
