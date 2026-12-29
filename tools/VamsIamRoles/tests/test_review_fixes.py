"""Regression tests for the static review findings D1 to D9 of PR #2628."""

from __future__ import annotations

import copy
import importlib.util
import json
import unittest

from fakeaws import World
from helpers import approve_plan, load, run_cli
from test_aws_commands import ACCOUNT, PLACEHOLDER_ROLE, POOL, AwsCase
from vams_iam_roles.canon import canonical, doc_hash
from vams_iam_roles.trust import PLACEHOLDER_POOL_ID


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
        approve_plan(self.write_plan(new_path, new))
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


class D15IntermediatePlan(AwsCase):
    """base plan, additive pre-deploy plan, finalized post-deploy plan: one diff from the base misses the middle plan."""

    def three_plans(self):
        base_path, base = self.make_plan()
        world = World()
        self.assertEqual(self.apply_all(world, base_path)[0], 0)
        middle = copy.deepcopy(base)
        role = next(r for r in middle["roles"] if r["inline"])
        policy = next(iter(role["inline"]))
        statements = role["inline"][policy]["Statement"]
        broad = dict(copy.deepcopy(statements[0]), Action=["s3:GetBucketLocation"], Resource="*", Sid="BroadPre")
        statements.append(broad)
        role["statements"] = copy.deepcopy(statements)
        middle_path = self.tmp / "middle.json"
        approve_plan(self.write_plan(middle_path, middle))
        self.assertEqual(self.apply_all(world, middle_path)[0], 0)
        final = copy.deepcopy(middle)
        frole = next(r for r in final["roles"] if r["name"] == role["name"])
        fstatements = frole["inline"][policy]["Statement"]
        fstatements[-1] = dict(broad, Resource="arn:aws:s3:::exact-bucket", Sid="NarrowPost")
        frole["statements"] = copy.deepcopy(fstatements)
        final_path = self.tmp / "final.json"
        approve_plan(self.write_plan(final_path, final))
        return base_path, middle_path, final_path, world

    def test_a_diff_from_the_base_alone_leaves_the_removal_blocked(self):
        base_path, _middle_path, final_path, world = self.three_plans()
        removal_path = self.tmp / "removal.json"
        run_cli("diff", str(base_path), str(final_path), "--removal-plan", str(removal_path))
        self.apply_all(world, removal_path, "--allow-removal")
        self.assertEqual(self.audit_code(world, final_path), 7)
        code, out, _err = self.aws(world, "audit", str(final_path))
        self.assertEqual(code, 7)
        self.assertIn("add the earlier plans that were applied since the last removal pass", out)

    def test_every_old_plan_applied_since_the_last_removal_pass_clears_the_removals(self):
        base_path, middle_path, final_path, world = self.three_plans()
        removal_path = self.tmp / "removal.json"
        run_cli("diff", str(base_path), str(final_path), "--old", str(middle_path), "--removal-plan", str(removal_path))
        code, out, _err = self.apply_all(world, removal_path, "--allow-removal")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.audit_code(world, final_path), 0)

    def audit_code(self, world, plan_path):
        return self.aws(world, "audit", str(plan_path), "--json")[0]


class D2RemovalBinding(AwsCase):
    def removal_setup(self):
        old_path, old = self.make_plan()
        world = World()
        self.assertEqual(self.apply_all(world, old_path)[0], 0)
        new = copy.deepcopy(old)
        gone = new["roles"].pop()
        new_path = self.tmp / "new.json"
        approve_plan(self.write_plan(new_path, new))
        removal_path = self.tmp / "removal.json"
        self.assertEqual(run_cli("diff", str(old_path), str(new_path), "--removal-plan", str(removal_path))[0], 11)
        return old, new, gone, world, removal_path

    def test_allow_removal_runs_only_the_removals_the_diff_listed(self):
        old, _new, gone, world, removal_path = self.removal_setup()
        planned = old["roles"][0]["name"]
        world.iam.roles[planned]["attached"].add("arn:aws:iam::aws:policy/ReadOnlyAccess")  # attached by a person, not in any plan
        world.iam.roles[planned]["inline"]["by-hand"] = {"Version": "2012-10-17", "Statement": [{"Effect": "Allow", "Action": "s3:GetObject", "Resource": "*"}]}
        code, out, _err = self.apply_all(world, removal_path, "--allow-removal")
        result = json.loads(out)
        self.assertEqual(code, 7)  # the unlisted removals stay blocked
        self.assertNotIn(gone["name"], world.iam.roles)
        self.assertIn("arn:aws:iam::aws:policy/ReadOnlyAccess", world.iam.roles[planned]["attached"])
        self.assertIn("by-hand", world.iam.roles[planned]["inline"])
        self.assertEqual({b["kind"] for b in result["blocked"]}, {"detach", "delete-inline"})

    def test_the_removal_list_is_bound_to_the_plan_body(self):
        _old, _new, _gone, world, removal_path = self.removal_setup()
        plan = load(removal_path)
        plan["options"]["tags"] = {"edited": "later"}  # any edit after diff
        self.write_plan(removal_path, plan)
        code, _out, err = self.apply_all(world, removal_path, "--allow-removal")
        self.assertEqual(code, 2)
        self.assertIn("edited after", err)
        self.assertEqual(world.iam.removals(), [])

    def test_a_self_written_marker_is_not_a_removal_plan(self):
        old_path, old = self.make_plan()
        world = World()
        self.assertEqual(self.apply_all(world, old_path)[0], 0)
        forged = dict(copy.deepcopy(old), mode="removal", removal={"removals": [{"role": old["roles"][0]["name"], "kind": "delete-role", "detail": ""}], "planBodySha256": "0" * 64})
        forged_path = self.tmp / "forged.json"
        self.write_plan(forged_path, forged)
        code, _out, _err = self.apply_all(world, forged_path, "--allow-removal")
        self.assertEqual(code, 2)
        self.assertIn(old["roles"][0]["name"], world.iam.roles)


class D3PlanIntegrity(AwsCase):
    def run_apply(self, world, plan_path, *extra):
        return self.aws(world, "apply", str(plan_path), "--apply", "--json", *extra)

    def test_a_plan_edited_after_it_was_written_is_refused_until_it_is_re_validated(self):
        plan_path, plan = self.make_plan()
        world = World()
        self.assertEqual(self.run_apply(world, plan_path)[0], 0)  # unedited: the manifest matches
        plan["options"]["tags"] = {"team": "iam"}
        self.write_plan(plan_path, plan)
        world = World()
        code, _out, err = self.run_apply(world, plan_path)
        self.assertEqual(code, 4)
        self.assertIn("edited", err)
        self.assertEqual(world.iam.calls, [])
        self.assertEqual(self.run_apply(world, plan_path, "--plan-sha256", "0" * 64)[0], 4)
        self.assertEqual(run_cli("validate", str(plan_path), "--offline", "--approve", "--json")[0], 0)
        self.assertEqual(self.run_apply(world, plan_path)[0], 0)
        self.assertEqual(next(iter(world.iam.roles.values()))["tags"]["team"], "iam")

    def test_a_plan_that_cannot_be_validated_cannot_be_approved(self):
        plan_path, plan = self.make_plan()
        plan["roles"][0]["managedPolicyArns"].append("arn:aws:iam::aws:policy/AdministratorAccess")
        self.write_plan(plan_path, plan)
        code, out, _err = run_cli("validate", str(plan_path), "--offline", "--approve", "--json")
        self.assertEqual(code, 4)
        self.assertNotIn("approved", json.loads(out))
        world = World()
        self.assertEqual(self.run_apply(world, plan_path)[0], 4)
        self.assertEqual(world.iam.calls, [])

    def edited(self, edit):
        plan_path, plan = self.make_plan()
        edit(plan)
        self.write_plan(plan_path, plan)
        world = World()
        return self.apply_all(world, plan_path), world, plan_path

    def test_unplanned_managed_policies_are_refused_before_any_aws_call(self):
        for arn in ("arn:aws:iam::aws:policy/AdministratorAccess", "arn:aws:iam::aws:policy/ReadOnlyAccess", "arn:aws:iam::aws:policy/service-role/AmazonSageMakerFullAccess", "arn:aws:iam::999999999999:policy/other"):
            (code, _out, err), world, _path = self.edited(lambda p, a=arn: p["roles"][0]["managedPolicyArns"].append(a))
            self.assertIn(code, (2, 4), arn)  # 2: outside the account or partition, 4: refused by the allow rule
            self.assertEqual(world.iam.calls, [], arn)

    def test_the_policies_a_plan_already_attaches_pass_the_allow_rule(self):
        for cell in ("commercial", "commercial-all-pipelines", "govcloud", "eusovereign"):
            plan_path, _plan = self.make_plan(cell)
            self.assertEqual(run_cli("validate", str(plan_path), "--offline", "--json")[0], 0, cell)

    def test_wildcard_and_privilege_escalation_statements_are_refused(self):
        bad = [
            {"Effect": "Allow", "Action": "*", "Resource": "*"},
            {"Effect": "Allow", "Action": ["s3:GetObject", "iam:*"], "Resource": "*"},
            {"Effect": "Allow", "Action": "iam:AttachRolePolicy", "Resource": "*"},
            {"Effect": "Allow", "NotAction": "iam:DeleteUser", "Resource": "*"},
        ]
        for statement in bad:
            def edit(plan, st=statement):
                role = next(r for r in plan["roles"] if r["inline"])
                name = next(iter(role["inline"]))
                role["inline"][name]["Statement"].append(st)
                role["statements"].append(st)

            (code, _out, _err), world, _path = self.edited(edit)
            self.assertEqual(code, 4, statement)
            self.assertEqual(world.iam.calls, [], statement)


class D4Quotas(AwsCase):
    def long_trust_plan(self, count: int):
        plan_path, plan = self.make_plan()
        role = plan["roles"][-1]  # the last role, so earlier roles would already exist when it fails
        arns = [f"arn:aws:lambda:us-east-1:{ACCOUNT}:function:vams-core-example-us-east-1-{n:04d}-function-name-*" for n in range(count)]
        condition = role["trust"]["Statement"][0].setdefault("Condition", {})
        condition["ArnLike"] = {"aws:SourceArn": arns}
        condition["StringEquals"] = {"aws:SourceAccount": ACCOUNT}
        self.write_plan(plan_path, plan)
        return plan_path, plan, role

    def test_a_trust_document_over_the_account_limit_fails_before_the_first_write(self):
        plan_path, _plan, role = self.long_trust_plan(38)  # about 3,500 characters
        world = World()
        code, out, _err = self.apply_all(world, plan_path)
        self.assertEqual(code, 6)
        self.assertIn("trust document", json.loads(out)["error"]["message"])
        self.assertEqual(world.iam.written(), [])
        self.assertEqual(world.iam.roles, {})

    def test_the_limit_is_the_one_the_account_reports(self):
        plan_path, _plan, role = self.long_trust_plan(38)
        world = World()
        world.iam.trust_quota = 4096  # an account whose quota was raised
        self.assertEqual(self.apply_all(world, plan_path)[0], 0)
        world = World()
        world.iam.trust_quota = 1024
        code, _out, _err = self.apply_all(world, plan_path)
        self.assertEqual((code, world.iam.roles), (6, {}))
        plan_path, _plan, _role = self.long_trust_plan(80)  # more than 4,096 characters: over even a raised quota
        world = World()
        world.iam.trust_quota = 4096
        self.assertEqual(self.apply_all(world, plan_path)[0], 6)

    def test_a_missing_summary_key_falls_back_to_the_documented_limit_and_says_so(self):
        plan_path, _plan, _role = self.long_trust_plan(38)
        world = World()
        original = world.iam.get_account_summary

        def without_trust_quota():
            summary = original()
            del summary["SummaryMap"]["AssumeRolePolicySizeQuota"]
            return summary

        world.iam.get_account_summary = without_trust_quota
        code, out, _err = self.apply_all(world, plan_path)
        self.assertEqual(code, 6)
        self.assertIn("2048", json.loads(out)["error"]["message"])


class D5Boto3InCi(unittest.TestCase):
    """CI sets VAMS_IAM_ROLES_EXPECT_BOTO3: 1 where the boto3 tests must run, 0 where the offline claim is proved."""

    def test_boto3_is_present_or_absent_as_the_job_expects(self):
        import importlib.util
        import os

        expected = os.environ.get("VAMS_IAM_ROLES_EXPECT_BOTO3")
        if expected is None:
            self.skipTest("not a CI job that pins boto3")
        self.assertEqual(importlib.util.find_spec("boto3") is not None, expected == "1")


class D6Boto3Floor(unittest.TestCase):
    def test_the_floor_is_not_older_than_the_release_that_knows_eu_sovereign(self):
        import re
        from pathlib import Path

        text = (Path(__file__).parent.parent / "pyproject.toml").read_text(encoding="utf-8")
        found = re.search(r'aws = \["boto3>=([\d.]+)"\]', text)
        floor = tuple(int(n) for n in found.group(1).split("."))
        self.assertGreaterEqual(floor, (1, 37, 30))

    def test_an_old_boto3_that_resolves_the_wrong_endpoint_is_refused(self):
        from vams_iam_roles.aws import AwsError, check_endpoint

        with self.assertRaises(AwsError):
            check_endpoint("aws-eusc", "iam", "https://iam.amazonaws.com")
        with self.assertRaises(AwsError):
            check_endpoint("aws-us-gov", "sts", "https://sts.amazonaws.com")
        check_endpoint("aws-eusc", "iam", "https://iam.eusc-de-east-1.amazonaws.eu")
        check_endpoint("aws", "iam", "https://iam.amazonaws.com")

    @unittest.skipUnless(importlib.util.find_spec("boto3"), "boto3 is not installed")
    def test_the_installed_boto3_resolves_each_partition_endpoint(self):
        from vams_iam_roles.aws import Aws

        for partition, marker in (("aws-eusc", ".amazonaws.eu"), ("aws-us-gov", "us-gov"), ("aws", "amazonaws.com")):
            for service in ("iam", "sts"):
                self.assertIn(marker, Aws(partition, None).client(service).meta.endpoint_url)


class D7AccountPrincipals(AwsCase):
    def test_an_own_account_role_principal_is_idempotent(self):
        for principal in (f"arn:aws:iam::{ACCOUNT}:role/vams-peer",):
            plan_path, plan = self.make_plan()
            role = plan["roles"][0]
            role["trust"]["Statement"].append({"Effect": "Allow", "Action": "sts:AssumeRole", "Principal": {"AWS": principal}})
            self.write_plan(plan_path, plan)
            world = World()
            self.assertEqual(self.apply_all(world, plan_path)[0], 0)
            stored = world.iam.roles[role["name"]]["trust"]["Statement"][-1]["Principal"]["AWS"]
            self.assertEqual(stored, principal)  # what IAM returns
            world.iam.calls.clear()
            code, out, _err = self.apply_all(world, plan_path)
            self.assertEqual((code, json.loads(out)["changes"], world.iam.written()), (0, [], []), principal)
            code, out, _err = self.aws(world, "audit", str(plan_path), "--json")
            self.assertEqual((code, json.loads(out)["drift"]), (0, []), principal)


class D8TwoNarrowingsOnOneRole(AwsCase):
    def test_two_narrowings_on_one_role_are_both_in_the_one_document_that_is_written(self):
        pool_two = "us-east-1:7a1b2c3d-1111-4222-8333-444455556666"
        plan_path, plan = self.make_plan()
        role = next(r for r in plan["roles"] if r["name"] == PLACEHOLDER_ROLE)
        first = role["trust"]["Statement"][0]
        placeholder = first["Condition"]["StringEquals"]["cognito-identity.amazonaws.com:aud"]
        # a second statement on the same host with its own placeholder: both are this deployment's pools
        second_placeholder = f"us-west-2:{PLACEHOLDER_POOL_ID}"
        second = copy.deepcopy(first)
        second["Condition"] = copy.deepcopy(first["Condition"])
        second["Condition"]["StringEquals"]["cognito-identity.amazonaws.com:aud"] = second_placeholder
        role["trust"]["Statement"].append(second)
        plan["narrowing"] = [
            {"role": role["path"], "roleName": PLACEHOLDER_ROLE, "key": "cognito-identity.amazonaws.com:aud", "operator": "StringEquals", "from": placeholder, "to": POOL},
            {"role": role["path"], "roleName": PLACEHOLDER_ROLE, "key": "cognito-identity.amazonaws.com:aud", "operator": "StringEquals", "from": second_placeholder, "to": pool_two},
        ]
        approve_plan(self.write_plan(plan_path, plan))
        stack = plan["generatedFrom"]["stacks"][0]["name"]
        world = World(pools=(POOL, pool_two), cfn={stack: [("AWS::Cognito::IdentityPool", "PoolOne", POOL), ("AWS::Cognito::IdentityPool", "PoolTwo", pool_two)]})
        self.assertEqual(self.apply_all(world, plan_path)[0], 0)
        world.iam.calls.clear()
        narrowed_path = self.tmp / "narrowed.json"
        code, out, err = self.aws(world, "narrow", str(plan_path), "--apply", "--confirm", POOL, "--confirm", pool_two, "--out", str(narrowed_path), "--json")
        self.assertEqual(code, 0, err + out)
        live = json.dumps(world.iam.roles[PLACEHOLDER_ROLE]["trust"])
        self.assertIn(POOL, live)
        self.assertIn(pool_two, live)
        self.assertNotIn(PLACEHOLDER_POOL_ID, live)
        self.assertEqual(len([c for c in world.iam.calls if c[0] == "update_assume_role_policy"]), 1)
        self.assertEqual(self.aws(world, "audit", str(narrowed_path), "--json")[0], 0)


class D9SmallPoints(AwsCase):
    def test_a_failed_post_audit_still_reports_the_writes_that_were_made(self):
        plan_path, plan = self.make_plan()
        world = World()
        create = world.iam.create_role

        def create_then_widen(RoleName, **kwargs):
            create(RoleName=RoleName, **kwargs)
            if RoleName == plan["roles"][-1]["name"]:  # the live trust is changed behind the tool's back
                world.iam.roles[RoleName]["trust"] = {"Version": "2012-10-17", "Statement": [{"Effect": "Allow", "Action": "sts:AssumeRole", "Principal": {"AWS": "*"}}]}

        world.iam.create_role = create_then_widen
        code, out, _err = self.apply_all(world, plan_path)
        self.assertEqual(code, 5)
        message = json.loads(out)["error"]["message"]
        self.assertIn("change(s) written before it were", message)
        self.assertIn(f'"create-role": {len(plan["roles"])}', message)

    def test_deleting_a_role_removes_only_the_policies_made_for_it(self):
        from vams_iam_roles.apply import _delete_role

        world = World()
        name = "vams-pcr-abc"
        own, foreign = f"arn:aws:iam::{ACCOUNT}:policy/{name}-p1", f"arn:aws:iam::{ACCOUNT}:policy/{name}-pipeline"
        for arn in (own, foreign):
            world.iam.policies[arn] = {"versions": [("v1", {"Version": "2012-10-17", "Statement": []})], "default": "v1"}
        world.iam.roles[name] = {"trust": {}, "tags": {}, "boundary": "", "attached": {own, foreign}, "inline": {}}
        _delete_role(world.iam, name, ACCOUNT, "aws")
        self.assertNotIn(own, world.iam.policies)
        self.assertIn(foreign, world.iam.policies)
        self.assertNotIn(name, world.iam.roles)

    def test_the_prefix_means_the_same_in_removal_and_audit(self):
        old_path, old = self.make_plan()
        world = World()
        self.assertEqual(self.apply_all(world, old_path)[0], 0)
        other = {"trust": old["roles"][0]["trust"], "tags": {}, "boundary": "", "attached": set(), "inline": {}}
        world.iam.roles["vams-pcrfoo-1"] = other  # starts with the prefix text but not with `<prefix>-`
        code, out, _err = self.aws(world, "audit", str(old_path), "--json")
        self.assertEqual((code, json.loads(out)["unplannedRoles"]), (0, []))
        new = copy.deepcopy(old)
        new_path = self.tmp / "new.json"
        approve_plan(self.write_plan(new_path, new))
        removal_path = self.tmp / "removal.json"
        run_cli("diff", str(old_path), str(new_path), "--removal-plan", str(removal_path))
        plan = load(removal_path)
        plan["removal"]["removals"].append({"role": "vams-pcrfoo-1", "kind": "delete-role", "detail": ""})
        from vams_iam_roles.removal import body_hash

        plan["removal"]["planBodySha256"] = body_hash(plan)
        self.write_plan(removal_path, plan)
        code, _out, _err = self.apply_all(world, removal_path, "--allow-removal")
        self.assertEqual(code, 2)
        self.assertIn("vams-pcrfoo-1", world.iam.roles)

    def test_a_denied_access_analyzer_call_is_an_error_not_a_notice(self):
        from fakeaws import FakeAnalyzer

        plan_path, _plan = self.make_plan()
        code, out, _err = self.aws(World(analyzer=FakeAnalyzer(error="AccessDeniedException")), "validate", str(plan_path), "--json")
        self.assertEqual(code, 6)
        self.assertIn("access-analyzer:ValidatePolicy", json.loads(out)["error"]["message"])

    def test_patterns_use_only_star_and_question_mark_and_anchors_refuse_a_trailing_newline(self):
        from vams_iam_roles.aws import POOL_ID_RE
        from vams_iam_roles.finalize import iam_glob, narrow_resource
        from vams_iam_roles.trust import PLACEHOLDER_RE

        self.assertTrue(iam_glob("a*c?", "abbbcd"))
        self.assertFalse(iam_glob("secret:[ab]*", "secret:a1"))
        self.assertTrue(iam_glob("secret:[ab]*", "secret:[ab]1"))
        arn = f"arn:aws:secretsmanager:us-east-1:{ACCOUNT}:secret:ThingSecretX-abc"
        self.assertIsNone(narrow_resource(f"arn:aws:secretsmanager:us-east-1:{ACCOUNT}:secret:ThingSecret[X]*", [(arn, "ThingSecret")]))
        self.assertIsNone(PLACEHOLDER_RE.match(f"us-east-1:{PLACEHOLDER_POOL_ID}\n"))
        self.assertIsNotNone(PLACEHOLDER_RE.match(f"us-east-1:{PLACEHOLDER_POOL_ID}"))
        self.assertIsNone(POOL_ID_RE.match(POOL + "\n"))
        self.assertIsNotNone(POOL_ID_RE.match(POOL))


class D10UnionSize(AwsCase):
    @staticmethod
    def big_statement(tag: str, size: int = 4400) -> dict:
        resources = [f"arn:aws:s3:::example-{tag}-{n:04d}-bucket-name-padding/*" for n in range(size // 56)]
        return {"Effect": "Allow", "Action": "s3:GetObject", "Resource": resources, "Sid": f"S{tag}"}

    def policy(self, tag: str) -> dict:
        return {"Version": "2012-10-17", "Statement": [self.big_statement(tag)]}

    def customer_plan(self, tag: str):
        plan_path, plan = self.make_plan()
        role = next(r for r in plan["roles"] if r["inline"])
        name = role["name"]
        role["inline"] = {}
        role["customerPolicies"] = {f"{name}-p1": self.policy(tag)}
        role["statements"] = copy.deepcopy(role["customerPolicies"][f"{name}-p1"]["Statement"])
        approve_plan(self.write_plan(plan_path, plan))
        return plan_path, plan, role

    def test_a_customer_managed_union_over_the_limit_is_refused_before_any_write(self):
        old_path, old, role = self.customer_plan("aaaa")
        world = World()
        self.assertEqual(self.apply_all(world, old_path)[0], 0)
        new = copy.deepcopy(old)
        new_role = next(r for r in new["roles"] if r["name"] == role["name"])
        policy_name = f"{role['name']}-p1"
        new_role["customerPolicies"] = {policy_name: self.policy("bbbb")}  # a different statement: gains one, loses one
        new_role["statements"] = copy.deepcopy(new_role["customerPolicies"][policy_name]["Statement"])
        new_path = self.tmp / "new.json"
        approve_plan(self.write_plan(new_path, new))
        world.iam.calls.clear()
        code, out, _err = self.apply_all(world, new_path)
        message = json.loads(out)["error"]["message"]
        self.assertEqual(code, 6)
        self.assertEqual(world.iam.written(), [])
        self.assertIn(role["name"], message)
        self.assertIn("limit 6144", message)
        self.assertIn("removal step", message)
        # the removal plan writes the planned document, which fits, and skips the oversized union
        removal_path = self.tmp / "removal.json"
        self.assertEqual(run_cli("diff", str(old_path), str(new_path), "--removal-plan", str(removal_path))[0], 11)
        code, out, _err = self.apply_all(world, removal_path, "--allow-removal")
        self.assertEqual(code, 0, out)
        arn = f"arn:aws:iam::{ACCOUNT}:policy/{policy_name}"
        self.assertEqual(doc_hash(world.iam.policies[arn]["versions"][-1][1]), doc_hash(new_role["customerPolicies"][policy_name]))

    def test_an_inline_union_that_pushes_the_role_over_the_aggregate_limit_is_refused(self):
        plan_path, plan = self.make_plan()
        role = next(r for r in plan["roles"] if r["inline"])
        name = next(iter(role["inline"]))
        role["inline"] = {name: self.policy("aaaa"), "extra": self.policy("cccc")}  # about 9,000 characters together
        role["statements"] = [s for doc in role["inline"].values() for s in doc["Statement"]]
        self.write_plan(plan_path, plan)
        world = World()
        self.assertEqual(self.apply_all(world, plan_path)[0], 0)
        new = copy.deepcopy(plan)
        new_role = next(r for r in new["roles"] if r["name"] == role["name"])
        new_role["inline"][name] = self.policy("bbbb")
        new_path = self.tmp / "new.json"
        self.write_plan(new_path, new)
        world.iam.calls.clear()
        code, out, _err = self.apply_all(world, new_path)
        message = json.loads(out)["error"]["message"]
        self.assertEqual(code, 6)
        self.assertEqual(world.iam.written(), [])
        self.assertIn("limit 10240", message)
        self.assertIn(role["name"], message)

    def test_a_union_that_fits_is_still_written(self):
        old_path, old = self.make_plan()
        world = World()
        self.assertEqual(self.apply_all(world, old_path)[0], 0)
        new = copy.deepcopy(old)
        role = next(r for r in new["roles"] if r["inline"] and len(next(iter(r["inline"].values()))["Statement"]) > 1)
        policy = next(iter(role["inline"]))
        role["inline"][policy]["Statement"][0] = dict(role["inline"][policy]["Statement"][0], Action=["s3:GetBucketLocation"], Resource="*")
        role["statements"] = copy.deepcopy(role["inline"][policy]["Statement"])
        new_path = self.tmp / "new.json"
        self.write_plan(new_path, new)
        code, out, _err = self.apply_all(world, new_path)
        self.assertEqual(code, 7, out)
        self.assertTrue(any(c["kind"] == "put-inline" for c in json.loads(out)["changes"]))


class D11WildcardOnEverything(AwsCase):
    def with_statement(self, statement, reviewed=None):
        plan_path, plan = self.make_plan()
        role = next(r for r in plan["roles"] if r["inline"])
        name = next(iter(role["inline"]))
        role["inline"][name]["Statement"].append(statement)
        role["statements"].append(statement)
        if reviewed is not None:
            plan["reviewedAllow"] = reviewed
        self.write_plan(plan_path, plan)
        return plan_path

    def test_a_service_wildcard_on_every_resource_is_refused_until_a_person_lists_its_hash(self):
        from vams_iam_roles.permissions import statement_hash

        statement = {"Effect": "Allow", "Action": ["s3:*", "iam:PassRole"], "Resource": "*"}
        world = World()
        for action in (["s3:*"], "s3:Get*"):
            statement = {"Effect": "Allow", "Action": action, "Resource": "*"}
            plan_path = self.with_statement(statement)
            code, out, err = self.apply_all(world, plan_path)
            self.assertEqual(code, 4, action)
            self.assertEqual(world.iam.calls, [], action)
            self.assertIn(statement_hash(statement), err)
            self.assertEqual(run_cli("validate", str(plan_path), "--offline", "--json")[0], 4)
            reviewed = self.with_statement(statement, [statement_hash(statement)])
            self.assertEqual(run_cli("validate", str(reviewed), "--offline", "--json")[0], 0)
            self.assertEqual(self.apply_all(World(), reviewed)[0], 0)

    def test_pass_role_on_every_resource_is_always_refused(self):
        from vams_iam_roles.permissions import statement_hash

        for action in ("iam:PassRole", ["s3:GetObject", "iam:PassRole"]):
            statement = {"Effect": "Allow", "Action": action, "Resource": "*"}
            plan_path = self.with_statement(statement, [statement_hash(statement)])  # even a listed hash does not allow it
            world = World()
            self.assertEqual(self.apply_all(world, plan_path)[0], 4, action)
            self.assertEqual(world.iam.calls, [])

    def test_a_wildcard_action_on_a_scoped_resource_is_not_a_finding(self):
        statement = {"Effect": "Allow", "Action": "aoss:*", "Resource": f"arn:aws:aoss:us-east-1:{ACCOUNT}:collection/*"}
        plan_path = self.with_statement(statement)
        self.assertEqual(run_cli("validate", str(plan_path), "--offline", "--json")[0], 0)
        self.assertEqual(self.apply_all(World(), plan_path)[0], 0)


class D12DocsAndOfflineTrustSize(AwsCase):
    def test_no_document_calls_1_37_30_the_first_release(self):
        from pathlib import Path

        root = Path(__file__).resolve().parents[3]
        for relative in ("tools/VamsIamRoles/README.md", "tools/VamsIamRoles/CLAUDE.md", "tools/VamsIamRoles/pyproject.toml", ".kiro/steering/IAM_ROLES_TOOL.md"):
            for line in (root / relative).read_text(encoding="utf-8").splitlines():
                if "1.37.30" in line:
                    self.assertNotRegex(line, r"(?i)\bfirst (botocore |boto3 )?release\b", f"{relative}: {line}")

    def trust_of_length(self, length: int):
        plan_path, plan = self.make_plan()
        role = plan["roles"][-1]
        statement = role["trust"]["Statement"][0]
        statement["Sid"] = ""
        base = len(json.dumps(role["trust"], separators=(",", ":")))
        statement["Sid"] = "x" * (length - base)
        self.assertEqual(len(json.dumps(role["trust"], separators=(",", ":"))), length)
        self.write_plan(plan_path, plan)
        return plan_path

    def test_validate_offline_refuses_a_trust_document_over_the_iam_maximum(self):
        refused = self.trust_of_length(4097)
        code, out, _err = run_cli("validate", str(refused), "--offline", "--json")
        self.assertEqual(code, 4)
        problem = json.loads(out)["offlineProblems"][0]
        self.assertEqual((problem["check"], "4097" in problem["problem"]), ("size", True))
        self.assertEqual(self.apply_all(World(), refused)[0], 6)  # apply refuses it too, from the account limit
        accepted = self.trust_of_length(4096)
        self.assertEqual(run_cli("validate", str(accepted), "--offline", "--json")[0], 0)  # the account limit stays an apply-time check


if __name__ == "__main__":
    unittest.main()
