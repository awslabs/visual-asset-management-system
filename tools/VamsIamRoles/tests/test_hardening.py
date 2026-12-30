"""Hardening of the plan checks: permission rules, plan integrity, role ownership, removal source, trust diff."""

from __future__ import annotations

import copy
import json
import unittest

from fakeaws import World
from helpers import approve_plan, run_cli
from test_aws_commands import ACCOUNT, AwsCase
from vams_iam_roles.diff import _mask_pools, _same_trust
from vams_iam_roles.live import OWNER_TAG_KEY
from vams_iam_roles.manifest import file_sha256
from vams_iam_roles.permissions import statement_problems


def allow(action, resource="*"):
    return {"Effect": "Allow", "Action": action, "Resource": resource}


class PermissionRuleTests(unittest.TestCase):
    def test_role_and_boundary_changes_are_refused_on_any_resource(self):
        for action in ("iam:CreateRole", "iam:PutRolePermissionsBoundary", "iam:DeleteRolePermissionsBoundary", "iam:CreateUser", "iam:UpdateRole", "iam:CreatePolicy"):
            for resource in ("*", f"arn:aws:iam::{ACCOUNT}:role/vams-x"):
                self.assertTrue(statement_problems([allow(action, resource)]), (action, resource))

    def test_a_wildcard_action_that_covers_an_escalation_action_is_refused_on_a_scoped_resource(self):
        for action in ("iam:Attach*", "iam:Put*", "iam:Create*", "iam:*Role*", "iam:Delete*Boundary"):
            found = statement_problems([allow(action, f"arn:aws:iam::{ACCOUNT}:role/vams-x")])
            self.assertTrue(any("changes who can do what" in p for p in found), (action, found))

    def test_a_harmless_iam_action_is_not_refused(self):
        self.assertEqual(statement_problems([allow("iam:GetRole", f"arn:aws:iam::{ACCOUNT}:role/vams-x")]), [])
        self.assertEqual(statement_problems([allow("iam:CreateServiceLinkedRole")]), [])

    def test_assume_role_and_pass_role_on_every_role_are_refused(self):
        for resource in ("*", f"arn:aws:iam::{ACCOUNT}:role/*", f"arn:aws:iam::{ACCOUNT}:role/team/*", "arn:aws:iam::*:role/x"):
            self.assertTrue(statement_problems([allow("sts:AssumeRole", resource)]), resource)
            self.assertTrue(statement_problems([allow("iam:PassRole", resource)]), resource)
        self.assertTrue(statement_problems([allow("sts:Assume*", "*")]))

    def test_pass_role_on_a_pattern_that_matches_roles_outside_the_plan_is_refused(self):
        acct = f"arn:aws:iam::{ACCOUNT}"
        for resource in (f"{acct}:*", f"{acct}:role*", f"{acct}:r*", f"{acct}:role/?*", "arn:aws:*", [f"{acct}:role/vams-x", f"{acct}:*"]):
            for action in ("iam:PassRole", "sts:AssumeRole"):
                self.assertTrue(statement_problems([allow(action, resource)]), (action, resource))

    def test_assume_role_and_pass_role_on_a_named_or_prefixed_role_pass(self):
        for resource in (f"arn:aws:iam::{ACCOUNT}:role/vams-x", f"arn:aws:iam::{ACCOUNT}:role/vams-*"):
            self.assertEqual(statement_problems([allow("sts:AssumeRole", resource)]), [])
            self.assertEqual(statement_problems([allow("iam:PassRole", resource)]), [])

    def test_role_patterns_other_than_a_literal_or_a_prefix_with_one_trailing_star_are_refused_in_every_partition(self):
        for partition in ("aws", "aws-us-gov", "aws-eusc", "aws-cn"):
            acct = f"arn:{partition}:iam::{ACCOUNT}"
            refused = (f"{acct}:role/*Admin", f"{acct}:role/?dmin", f"{acct}:role/*/vams", f"{acct}:role/a*b", f"{acct}:role/vams-?", f"{acct}:role/vams-*-prod",
                       f"{acct}:role/svc/*Admin", f"{acct}:ro?e/x", f"{acct}:role/**", f"{acct}:role/a**", [f"{acct}:role/vams-x", f"{acct}:role/*Admin"])
            for resource in refused:
                for action in ("iam:PassRole", "sts:AssumeRole"):
                    self.assertTrue(statement_problems([allow(action, resource)]), (partition, action, resource))
            for resource in (f"{acct}:role/vams-prod-*", f"{acct}:role/vams-prod", f"{acct}:role/svc/vams-prod-*", f"{acct}:role/svc/vams-prod", [f"{acct}:role/a", f"{acct}:role/b-*"]):
                for action in ("iam:PassRole", "sts:AssumeRole"):
                    self.assertEqual(statement_problems([allow(action, resource)]), [], (partition, action, resource))

    def test_a_policy_variable_in_the_resource_of_an_allow_statement_is_refused_for_every_service(self):
        for resource in (
            f"arn:aws:iam::{ACCOUNT}:role/${{aws:username}}",
            f"arn:aws:iam::{ACCOUNT}:role/${{aws:PrincipalTag/x}}",
            "arn:aws:s3:::${aws:username}-bucket/*",
            f"arn:aws:secretsmanager:us-east-1:{ACCOUNT}:secret:${{aws:PrincipalTag/x}}-*",
            f"arn:aws:kms:us-east-1:{ACCOUNT}:key/${{aws:username}}",
            ["arn:aws:s3:::fixed-bucket", "arn:aws:s3:::${aws:userid}"],
        ):
            for action in ("s3:GetObject", "iam:PassRole", "kms:Decrypt"):
                found = statement_problems([allow(action, resource)])
                self.assertTrue(any("policy variable" in p for p in found), (action, resource, found))

    def test_a_policy_variable_is_checked_only_in_allow_resources(self):
        self.assertEqual(statement_problems([{"Effect": "Deny", "Action": "s3:*", "Resource": "arn:aws:s3:::${aws:username}-bucket/*"}]), [])
        self.assertEqual(statement_problems([allow("s3:GetObject", "arn:aws:s3:::fixed-bucket/*")]), [])


class PlanIntegrityTests(AwsCase):
    def test_apply_hashes_and_parses_the_same_read(self):
        from vams_iam_roles import manifest

        plan_path, _plan = self.make_plan()
        self.assertEqual(run_cli("validate", str(plan_path), "--offline", "--approve", "--json")[0], 0)
        reads = []
        original = type(plan_path).read_bytes

        def counting(self):
            reads.append(str(self))
            return original(self)

        type(plan_path).read_bytes = counting
        try:
            manifest.read_verified_plan(plan_path, None)
        finally:
            type(plan_path).read_bytes = original
        self.assertEqual(reads.count(str(plan_path)), 1)

    def test_a_plan_whose_bytes_changed_is_refused_with_the_explicit_digest(self):
        plan_path, plan = self.make_plan()
        digest = file_sha256(plan_path)
        plan["roles"][0]["description"] = "edited"
        self.write_plan(plan_path, plan)
        code, _out, err = self.aws(World(), "apply", str(plan_path), "--plan-sha256", digest)
        self.assertEqual(code, 4)
        self.assertIn("edited", err)

    def test_validate_approve_reports_the_digest_for_the_person_who_applies(self):
        plan_path, _plan = self.make_plan()
        code, out, _err = run_cli("validate", str(plan_path), "--offline", "--approve", "--json")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["planSha256"], file_sha256(plan_path))


class OwnershipTests(AwsCase):
    def squatted(self, tags=None):
        plan_path, plan = self.make_plan()
        world = World()
        self.assertEqual(self.apply_all(world, plan_path)[0], 0)
        name = plan["roles"][0]["name"]
        world.iam.roles[name]["tags"] = dict(tags or {})
        return plan_path, plan, world, name

    def test_created_roles_carry_the_owner_tag(self):
        plan_path, plan = self.make_plan()
        world = World()
        self.assertEqual(self.apply_all(world, plan_path)[0], 0)
        self.assertTrue(all(OWNER_TAG_KEY in r["tags"] for r in world.iam.roles.values()))

    def test_an_existing_role_without_the_owner_tag_is_refused_until_adopt(self):
        plan_path, _plan, world, name = self.squatted()
        world.iam.calls.clear()
        code, _out, err = self.apply_all(world, plan_path)
        self.assertEqual(code, 4, err)
        self.assertIn(name, err)
        self.assertEqual(world.iam.written(), [])
        code, _out, _err = self.apply_all(world, plan_path, "--adopt")
        self.assertEqual(code, 0)
        self.assertIn(OWNER_TAG_KEY, world.iam.roles[name]["tags"])

    def test_a_role_tagged_for_another_deployment_is_never_adopted(self):
        plan_path, _plan, world, _name = self.squatted({OWNER_TAG_KEY: "0" * 32})
        code, _out, _err = self.apply_all(world, plan_path, "--adopt")
        self.assertEqual(code, 4)

    def test_a_removal_plan_does_not_delete_an_untagged_role(self):
        old_path, old = self.make_plan()
        world = World()
        self.assertEqual(self.apply_all(world, old_path)[0], 0)
        new = copy.deepcopy(old)
        gone = new["roles"].pop()
        new_path = self.tmp / "new.json"
        new_path.write_text(json.dumps(new))
        approve_plan(new_path)
        removal_path = self.tmp / "removal.json"
        self.assertEqual(run_cli("diff", str(old_path), str(new_path), "--removal-plan", str(removal_path))[0], 11)
        world.iam.roles[gone["name"]]["tags"].clear()
        code, _out, err = self.apply_all(world, removal_path, "--allow-removal")
        self.assertEqual(code, 4, err)
        self.assertIn(gone["name"], world.iam.roles)
        code, _out, _err = self.apply_all(world, removal_path, "--allow-removal", "--adopt")
        self.assertEqual(code, 0)
        self.assertNotIn(gone["name"], world.iam.roles)


class RemovalSourceTests(AwsCase):
    def test_a_removal_plan_from_another_stack_is_refused(self):
        old_path, old = self.make_plan()
        new = copy.deepcopy(old)
        other = copy.deepcopy(old)
        other["generatedFrom"]["stacks"] = [{"name": "another-stack", "region": "us-east-1"}]
        for label, changed in (("stacks", other), ("prefix", dict(copy.deepcopy(old), options=dict(old["options"], namePrefix="other")))):
            other_path = self.tmp / f"other-{label}.json"
            other_path.write_text(json.dumps(changed))
            approve_plan(other_path)
            new_path = self.tmp / "new.json"
            new_path.write_text(json.dumps(new))
            approve_plan(new_path)
            removal_path = self.tmp / f"removal-{label}.json"
            code, _out, err = run_cli("diff", str(other_path), str(new_path), "--removal-plan", str(removal_path))
            self.assertEqual(code, 4, (label, err))
            self.assertFalse(removal_path.exists())

    def test_the_same_deployment_still_writes_a_removal_plan(self):
        old_path, old = self.make_plan()
        new = copy.deepcopy(old)
        new["roles"].pop()
        new_path = self.tmp / "new.json"
        new_path.write_text(json.dumps(new))
        approve_plan(new_path)
        self.assertEqual(run_cli("diff", str(old_path), str(new_path), "--removal-plan", str(self.tmp / "r.json"))[0], 11)


class TrustPoolDiffTests(unittest.TestCase):
    PLACEHOLDER = "us-east-1:00000000-0000-0000-0000-000000000000"
    POOL_A = "us-east-1:7a1b2c3d-1111-4222-8333-444455556666"
    POOL_B = "us-east-1:7a1b2c3d-9999-4222-8333-444455556666"

    def trust(self, pool):
        return {"Statement": [{"Condition": {"StringEquals": {"cognito-identity.amazonaws.com:aud": pool}}}]}

    def same(self, old_pool, new_pool, known=()):
        known = set(known)
        return _same_trust(_mask_pools(self.trust(old_pool), known), _mask_pools(self.trust(new_pool), known))

    def test_a_placeholder_and_its_narrowed_pool_are_the_same_trust(self):
        self.assertTrue(self.same(self.PLACEHOLDER, self.POOL_A, {self.POOL_A}))
        self.assertTrue(self.same(self.POOL_A, self.PLACEHOLDER, {self.POOL_A}))
        self.assertTrue(self.same(self.POOL_A, self.POOL_A, {self.POOL_A}))

    def test_a_different_narrowed_pool_is_a_trust_change(self):
        self.assertFalse(self.same(self.POOL_A, self.POOL_B, {self.POOL_A, self.POOL_B}))


if __name__ == "__main__":
    unittest.main()
