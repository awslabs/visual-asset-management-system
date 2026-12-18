"""validate, apply, audit, finalize and narrow against an in-memory IAM (no AWS, no boto3 needed)."""

from __future__ import annotations

import copy
import importlib.util
import json
import unittest

from fakeaws import REMOVAL_CALLS, FakeAnalyzer, World
from helpers import GOLDEN, TempDirCase, approve_plan, load, run_cli
from vams_iam_roles import cli
from vams_iam_roles.aws import IAM_REGION
from vams_iam_roles.canon import doc_hash, same_doc
from vams_iam_roles.finalize import narrow_resource
from vams_iam_roles.live import OWNER_TAG_KEY, owner_tag_value
from vams_iam_roles.manifest import file_sha256
from vams_iam_roles.trust import PLACEHOLDER_POOL_ID, trust_problems

ACCOUNT = "111111111111"
POOL = "us-east-1:3f2a9c1e-7b6d-4c5a-9e8f-0a1b2c3d4e5f"
PLACEHOLDER_ROLE = "vams-pcr-55ba57f4f8a9"


class AwsCase(TempDirCase):
    def setUp(self) -> None:
        super().setUp()
        self.addCleanup(setattr, cli, "AWS_FACTORY", None)

    def make_plan(self, cell: str = "commercial", *extra: str) -> tuple:
        plan_path = self.tmp / f"plan-{cell}.json"
        code, _out, err = run_cli("plan", str(GOLDEN / cell), "--out", str(plan_path), *extra)
        self.assertEqual(code, 0, err)
        # the type-wide scopes of a first plan are accepted here; `typewide` tests start from the plan as `plan` wrote it
        code, _out, err = run_cli("validate", str(plan_path), "--offline", "--approve", "--accept-type-wide")
        self.assertEqual(code, 0, err)
        return plan_path, load(plan_path)

    def write_plan(self, path, plan: dict):
        path.write_text(json.dumps(plan, indent=2, sort_keys=True) + "\n")
        return path

    def aws(self, world: World, *args: str) -> tuple:
        cli.AWS_FACTORY = world.factory
        return run_cli(*args)

    def apply_all(self, world: World, plan_path, *extra: str) -> tuple:
        # the reviewed hash is passed explicitly: most tests edit the plan file after `plan` on purpose
        return self.aws(world, "apply", str(plan_path), "--apply", "--json", "--plan-sha256", file_sha256(plan_path), *extra)


class ApplyTests(AwsCase):
    def test_dry_run_is_the_default_and_writes_nothing(self):
        plan_path, plan = self.make_plan()
        world = World()
        code, out, _err = self.aws(world, "apply", str(plan_path), "--json", "--plan-sha256", file_sha256(plan_path))
        result = json.loads(out)
        self.assertEqual(code, 0)
        self.assertEqual(result["mode"], "dry-run")
        self.assertEqual(result["counts"]["create-role"], len(plan["roles"]))
        self.assertEqual(world.iam.written(), [])
        self.assertEqual(world.iam.roles, {})

    def test_apply_creates_every_role_and_a_second_apply_changes_nothing(self):
        plan_path, plan = self.make_plan()
        world = World()
        code, out, _err = self.apply_all(world, plan_path)
        self.assertEqual(code, 0, out)
        self.assertEqual(len(world.iam.roles), len(plan["roles"]))
        self.assertEqual(json.loads(out)["postAudit"], {"rolesChecked": len(plan["roles"]), "trustProblems": 0})
        for role in plan["roles"]:
            live = world.iam.roles[role["name"]]
            self.assertEqual(live["attached"], set(role["managedPolicyArns"]))
            self.assertEqual({n: doc_hash(d) for n, d in live["inline"].items()}, {n: doc_hash(d) for n, d in role["inline"].items()})
        before = len(world.iam.written())
        code, out, _err = self.apply_all(world, plan_path)
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["changes"], [])
        self.assertEqual(len(world.iam.written()), before)

    def test_no_wide_or_foreign_trust_is_ever_sent_and_the_cognito_role_gets_the_placeholder(self):
        plan_path, _plan = self.make_plan()
        world = World()  # the fake runs the guard on every trust document it receives
        code, _out, _err = self.apply_all(world, plan_path)
        self.assertEqual(code, 0)
        self.assertGreater(len(world.iam.sent_trust), 0)
        for doc in world.iam.sent_trust:
            self.assertEqual(trust_problems(doc, ACCOUNT, "aws"), [])
        audience = world.iam.roles[PLACEHOLDER_ROLE]["trust"]["Statement"][0]["Condition"]["StringEquals"]["cognito-identity.amazonaws.com:aud"]
        self.assertEqual(audience, f"us-east-1:{PLACEHOLDER_POOL_ID}")

    def test_a_wide_trust_in_the_plan_is_refused_before_any_aws_call(self):
        plan_path, plan = self.make_plan()
        plan["roles"][0]["trust"]["Statement"][0]["Principal"] = {"AWS": "*"}
        plan_path.write_text(json.dumps(plan))
        world = World()
        code, out, _err = self.apply_all(world, plan_path)
        self.assertEqual(code, 5)
        self.assertEqual(world.iam.calls, [])
        self.assertIn("trust", json.loads(out)["error"]["kind"])

    def test_a_wildcard_cognito_audience_in_the_plan_is_refused(self):
        plan_path, plan = self.make_plan()
        role = next(r for r in plan["roles"] if r["name"] == PLACEHOLDER_ROLE)
        role["trust"]["Statement"][0]["Condition"]["StringEquals"]["cognito-identity.amazonaws.com:aud"] = "us-east-1:*"
        plan_path.write_text(json.dumps(plan))
        world = World()
        code, _out, _err = self.apply_all(world, plan_path)
        self.assertEqual(code, 5)
        self.assertEqual(world.iam.written(), [])

    def test_a_plan_with_status_error_is_refused(self):
        plan_path, plan = self.make_plan()
        plan["status"] = "error"
        plan_path.write_text(json.dumps(plan))
        world = World()
        code, _out, _err = self.apply_all(world, plan_path)
        self.assertEqual(code, 4)
        self.assertEqual(world.iam.calls, [])

    def test_credentials_of_another_account_change_nothing(self):
        plan_path, _plan = self.make_plan()
        world = World(account="222222222222")
        code, _out, err = self.apply_all(world, plan_path)
        self.assertEqual(code, 6)
        self.assertEqual(world.iam.calls, [])
        self.assertIn("another account", err)

    def test_quota_shortfall_is_exit_6_and_writes_nothing(self):
        plan_path, _plan = self.make_plan()
        world = World()
        world.iam.extra_roles = 990
        code, out, _err = self.apply_all(world, plan_path)
        self.assertEqual(code, 6)
        self.assertIn("IAM roles", json.loads(out)["error"]["message"])
        self.assertEqual(world.iam.written(), [])

    def test_tags_and_boundary_are_set_on_create_and_added_later(self):
        plan_path, plan = self.make_plan("commercial", "--tag", "team=iam", "--permissions-boundary", f"arn:aws:iam::{ACCOUNT}:policy/boundary")
        world = World()
        self.assertEqual(self.apply_all(world, plan_path)[0], 0)
        live = world.iam.roles[plan["roles"][0]["name"]]
        self.assertEqual(live["tags"], {"team": "iam", OWNER_TAG_KEY: owner_tag_value(plan)})
        self.assertEqual(live["boundary"], f"arn:aws:iam::{ACCOUNT}:policy/boundary")
        # a role that exists without the tag and the boundary gets both, additively
        live["tags"].pop("team")
        live["boundary"] = ""
        code, out, _err = self.apply_all(world, plan_path)
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["counts"], {"boundary": 1, "tag": 1})
        self.assertEqual(world.iam.removals(), [])

    def test_apply_never_removes_and_reports_what_it_blocked(self):
        plan_path, plan = self.make_plan()
        world = World()
        self.assertEqual(self.apply_all(world, plan_path)[0], 0)
        name = plan["roles"][0]["name"]
        world.iam.roles[name]["attached"].add("arn:aws:iam::aws:policy/ReadOnlyAccess")
        world.iam.roles[name]["inline"]["extra"] = {"Version": "2012-10-17", "Statement": [{"Effect": "Allow", "Action": "s3:GetObject", "Resource": "*"}]}
        world.iam.calls.clear()
        code, out, _err = self.apply_all(world, plan_path)
        self.assertEqual(code, 7)
        result = json.loads(out)
        self.assertEqual({b["kind"] for b in result["blocked"]}, {"detach", "delete-inline"})
        self.assertEqual(world.iam.removals(), [])
        self.assertEqual(world.iam.written(), [])

    def test_allow_removal_needs_a_removal_plan(self):
        plan_path, _plan = self.make_plan()
        world = World()
        code, _out, err = self.apply_all(world, plan_path, "--allow-removal")
        self.assertEqual(code, 1)
        self.assertIn("removal plan", err)
        self.assertEqual(world.iam.calls, [])

    def test_a_removal_plan_with_allow_removal_removes_a_role_and_a_statement(self):
        old_path, old = self.make_plan()
        world = World()
        self.assertEqual(self.apply_all(world, old_path)[0], 0)
        new = copy.deepcopy(old)
        gone = new["roles"].pop()
        shrunk = next(r for r in new["roles"] if r["inline"] and len(next(iter(r["inline"].values()))["Statement"]) > 1)
        policy_name = next(iter(shrunk["inline"]))
        shrunk["inline"][policy_name]["Statement"] = shrunk["inline"][policy_name]["Statement"][:-1]
        shrunk["statements"] = shrunk["statements"][:-1]
        new_path = self.tmp / "new.json"
        new_path.write_text(json.dumps(new))
        approve_plan(new_path)
        removal_path = self.tmp / "removal.json"
        code, _out, _err = run_cli("diff", str(old_path), str(new_path), "--removal-plan", str(removal_path))
        self.assertEqual(code, 11)
        # without the flag the removals are reported and blocked
        world.iam.calls.clear()
        code, out, _err = self.apply_all(world, removal_path)
        self.assertEqual(code, 7)
        self.assertEqual(world.iam.removals(), [])
        self.assertIn("delete-role", {b["kind"] for b in json.loads(out)["blocked"]})
        # with it they run
        code, out, _err = self.apply_all(world, removal_path, "--allow-removal")
        self.assertEqual(code, 0, out)
        self.assertNotIn(gone["name"], world.iam.roles)
        self.assertTrue(same_doc(world.iam.roles[shrunk["name"]]["inline"][policy_name], shrunk["inline"][policy_name]))
        # idempotent
        world.iam.calls.clear()
        code, out, _err = self.apply_all(world, removal_path, "--allow-removal")
        self.assertEqual((code, json.loads(out)["changes"]), (0, []))

    def test_a_removal_list_cannot_name_a_role_outside_the_prefix(self):
        old_path, old = self.make_plan()
        world = World()
        self.assertEqual(self.apply_all(world, old_path)[0], 0)
        world.iam.roles["someone-elses-role"] = {"trust": old["roles"][0]["trust"], "tags": {}, "boundary": "", "attached": set(), "inline": {}}
        forged = dict(old, mode="removal", removal={"removedRoles": ["someone-elses-role"], "diffExitCode": 11, "basePlanSha256": ""})
        forged_path = self.tmp / "forged.json"
        forged_path.write_text(json.dumps(forged))
        code, _out, _err = self.apply_all(world, forged_path, "--allow-removal")
        self.assertEqual(code, 2)
        self.assertIn("someone-elses-role", world.iam.roles)

    def test_customer_managed_policies_are_created_attached_updated_and_versions_are_never_pruned_silently(self):
        plan_path, plan = self.make_plan()
        role = next(r for r in plan["roles"] if r["inline"])
        name = role["name"]
        role["customerPolicies"] = {f"{name}-p1": next(iter(role["inline"].values()))}
        role["inline"] = {}
        plan_path.write_text(json.dumps(plan))
        world = World()
        self.assertEqual(self.apply_all(world, plan_path)[0], 0)
        arn = f"arn:aws:iam::{ACCOUNT}:policy/{name}-p1"
        self.assertIn(arn, world.iam.roles[name]["attached"])
        self.assertEqual(self.apply_all(world, plan_path)[1] and json.loads(self.apply_all(world, plan_path)[1])["changes"], [])
        # a bigger document is a new default version
        role["customerPolicies"][f"{name}-p1"] = copy.deepcopy(role["customerPolicies"][f"{name}-p1"])
        role["customerPolicies"][f"{name}-p1"]["Statement"].append({"Effect": "Allow", "Action": "s3:ListAllMyBuckets", "Resource": "*"})
        plan_path.write_text(json.dumps(plan))
        code, out, _err = self.apply_all(world, plan_path)
        self.assertEqual((code, json.loads(out)["counts"]), (0, {"update-policy": 1}))
        # at five versions an update would delete one: blocked until a removal plan allows it
        policy = world.iam.policies[arn]
        while len(policy["versions"]) < 5:
            policy["versions"].append((f"v{len(policy['versions']) + 1}", policy["versions"][-1][1]))
        role["customerPolicies"][f"{name}-p1"]["Statement"].append({"Effect": "Allow", "Action": "s3:ListBucket", "Resource": "*"})
        plan_path.write_text(json.dumps(plan))
        world.iam.calls.clear()
        code, out, _err = self.apply_all(world, plan_path)
        self.assertEqual(code, 7)
        self.assertEqual(world.iam.removals(), [])

    def test_endpoints_follow_the_partition(self):
        for cell, partition, region in (("govcloud", "aws-us-gov", "us-gov-west-1"), ("eusovereign", "aws-eusc", "eusc-de-east-1"), ("commercial", "aws", "us-east-1")):
            plan_path, plan = self.make_plan(cell)
            self.assertEqual(plan["generatedFrom"]["partition"], partition)
            world = World(partition=partition)
            self.assertEqual(self.aws(world, "apply", str(plan_path), "--json", "--plan-sha256", file_sha256(plan_path))[0], 0)
            self.assertIn(("iam", IAM_REGION[partition]), world.regions)
            self.assertEqual(IAM_REGION[partition], region)

    def test_outputs_carry_no_policy_body_or_credential(self):
        plan_path, _plan = self.make_plan()
        world = World()
        code, out, err = self.apply_all(world, plan_path)
        self.assertEqual(code, 0)
        for text in (out, err):
            self.assertNotIn('"Statement"', text)
            self.assertNotIn("AKIA", text)


class AuditTests(AwsCase):
    def applied(self):
        plan_path, plan = self.make_plan()
        world = World()
        self.assertEqual(self.apply_all(world, plan_path)[0], 0)
        return plan_path, plan, world

    def test_a_clean_account_audits_ok(self):
        plan_path, _plan, world = self.applied()
        code, out, _err = self.aws(world, "audit", str(plan_path), "--json")
        self.assertEqual((code, json.loads(out)["drift"], json.loads(out)["trustProblems"]), (0, [], []))

    def test_drift_is_exit_7(self):
        plan_path, plan, world = self.applied()
        name = next(r["name"] for r in plan["roles"] if r["inline"])
        policy = next(iter(world.iam.roles[name]["inline"]))
        world.iam.roles[name]["inline"][policy] = {"Version": "2012-10-17", "Statement": [{"Effect": "Allow", "Action": "s3:GetObject", "Resource": "*"}]}
        world.iam.roles["vams-pcr-unplanned"] = {"trust": plan["roles"][0]["trust"], "tags": {}, "boundary": "", "attached": set(), "inline": {}}
        code, out, _err = self.aws(world, "audit", str(plan_path), "--json")
        result = json.loads(out)
        self.assertEqual(code, 7)
        self.assertEqual(result["unplannedRoles"], ["vams-pcr-unplanned"])
        self.assertIn("put-inline", result["counts"])

    def test_a_trust_problem_in_a_live_role_is_exit_5_and_wins_over_drift(self):
        plan_path, plan, world = self.applied()
        name = plan["roles"][0]["name"]
        world.iam.roles[name]["trust"] = {"Version": "2012-10-17", "Statement": [{"Effect": "Allow", "Action": "sts:AssumeRole", "Principal": {"AWS": "*"}}]}
        world.iam.roles[plan["roles"][1]["name"]]["inline"].clear()
        code, out, _err = self.aws(world, "audit", str(plan_path), "--json")
        self.assertEqual(code, 5)
        self.assertEqual({p["role"] for p in json.loads(out)["trustProblems"]}, {name})

    def test_a_live_role_with_a_wildcard_cognito_audience_is_found(self):
        plan_path, _plan, world = self.applied()
        world.iam.roles[PLACEHOLDER_ROLE]["trust"]["Statement"][0]["Condition"]["StringEquals"]["cognito-identity.amazonaws.com:aud"] = "us-east-1:*"
        code, out, _err = self.aws(world, "audit", str(plan_path), "--json")
        self.assertEqual(code, 5)
        self.assertIn("wildcard", json.loads(out)["trustProblems"][0]["problem"])

    def test_extra_tags_are_not_drift_and_a_missing_role_is(self):
        plan_path, plan, world = self.applied()
        world.iam.roles[plan["roles"][0]["name"]]["tags"]["owner"] = "someone"
        del world.iam.roles[plan["roles"][1]["name"]]
        code, out, _err = self.aws(world, "audit", str(plan_path), "--json")
        self.assertEqual((code, json.loads(out)["counts"].get("create-role")), (7, 1))
        self.assertNotIn("tag", json.loads(out)["counts"])


class ValidateTests(AwsCase):
    def test_offline_validation_passes_a_good_plan_without_aws(self):
        plan_path, _plan = self.make_plan()
        world = World()
        code, out, _err = self.aws(world, "validate", str(plan_path), "--offline", "--json")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["accessAnalyzer"]["status"], "skipped")
        self.assertEqual(world.iam.calls, [])

    def test_offline_validation_reports_a_bad_trust(self):
        plan_path, plan = self.make_plan()
        plan["roles"][0]["trust"]["Statement"][0]["Principal"] = {"AWS": "arn:aws:iam::999999999999:root"}
        plan_path.write_text(json.dumps(plan))
        code, out, _err = self.aws(World(), "validate", str(plan_path), "--offline", "--json")
        self.assertEqual(code, 4)
        self.assertEqual(json.loads(out)["offlineProblems"][0]["check"], "trust")

    def test_access_analyzer_findings_decide_the_exit_by_level(self):
        plan_path, plan = self.make_plan()
        analyzer = FakeAnalyzer([{"findingType": "SECURITY_WARNING", "issueCode": "PASS_ROLE_WITH_STAR_IN_RESOURCE", "locations": [{"path": [{"value": "Statement"}, {"index": 0}]}]}])
        code, out, _err = self.aws(World(analyzer=analyzer), "validate", str(plan_path), "--json")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["accessAnalyzer"]["counts"], {"SECURITY_WARNING": len(analyzer.requests)})
        code, _out, _err = self.aws(World(analyzer=analyzer), "validate", str(plan_path), "--fail-on", "security-warning", "--json")
        self.assertEqual(code, 4)
        errors = FakeAnalyzer([{"findingType": "ERROR", "issueCode": "INVALID_ACTION", "locations": []}])
        self.assertEqual(self.aws(World(analyzer=errors), "validate", str(plan_path), "--json")[0], 4)

    def test_trust_documents_use_the_assume_role_resource_type_and_identity_documents_the_identity_type(self):
        plan_path, plan = self.make_plan()
        analyzer = FakeAnalyzer()
        self.aws(World(analyzer=analyzer), "validate", str(plan_path), "--json")
        kinds = {(r["policyType"], r.get("validatePolicyResourceType")) for r in analyzer.requests}
        self.assertEqual(kinds, {("RESOURCE_POLICY", "AWS::IAM::AssumeRolePolicyDocument"), ("IDENTITY_POLICY", None)})
        self.assertEqual(len(analyzer.requests), len(plan["roles"]) + sum(len(r["inline"]) for r in plan["roles"]))

    def test_an_unavailable_analyzer_is_a_notice_unless_it_is_required(self):
        plan_path, _plan = self.make_plan()
        down = FakeAnalyzer(error="UnrecognizedClientException")
        code, out, _err = self.aws(World(analyzer=down), "validate", str(plan_path), "--json")
        result = json.loads(out)
        self.assertEqual((code, result["accessAnalyzer"]["status"]), (0, "unavailable"))
        self.assertTrue(any("not available" in n for n in result["notes"]))
        self.assertEqual(self.aws(World(analyzer=down), "validate", str(plan_path), "--require-access-analyzer", "--json")[0], 6)


class FinalizeAndNarrowTests(AwsCase):
    def cfn(self):
        return {
            "vams-core-example-us-east-1": [
                ("AWS::CloudFormation::Stack", "ApiBuilderAAAA1111", f"arn:aws:cloudformation:us-east-1:{ACCOUNT}:stack/nested-api/abc"),
                ("AWS::Cognito::IdentityPool", "CognitoIdentityPool2E2E339F", POOL),
            ],
            f"arn:aws:cloudformation:us-east-1:{ACCOUNT}:stack/nested-api/abc": [
                ("AWS::SecretsManager::Secret", "PagingTokenSecretABCD1234", f"arn:aws:secretsmanager:us-east-1:{ACCOUNT}:secret:PagingTokenSecretXyz-a1B2c3"),
                ("AWS::StepFunctions::StateMachine", "UnrelatedMachine0A1B2C3D", f"arn:aws:states:us-east-1:{ACCOUNT}:stateMachine:UnrelatedMachine-xyz"),
            ],
        }

    def test_finalize_replaces_a_pattern_by_the_exact_arn_and_never_a_broad_one(self):
        plan_path, plan = self.make_plan()
        before = json.dumps(plan)
        world = World(pools=(POOL,), cfn=self.cfn())
        out_path = self.tmp / "final.json"
        code, out, err = self.aws(world, "finalize", str(plan_path), "--out", str(out_path), "--stack", "vams-core-example-us-east-1", "--json")
        self.assertEqual(code, 0, err)
        result = json.loads(out)
        self.assertGreaterEqual(result["patternsReplaced"], 1)
        final = load(out_path)
        text = json.dumps(final)
        self.assertIn(f"arn:aws:secretsmanager:us-east-1:{ACCOUNT}:secret:PagingTokenSecretXyz-a1B2c3", text)
        self.assertNotIn("secret:PagingTokenSecret*", text)
        self.assertIn("stateMachine:vams-*", text)  # a deliberately broad pattern stays
        self.assertEqual(final["stage"], "finalized")
        self.assertEqual(final["narrowing"], [{"role": "vams-core-example-us-east-1/AuthBuilder/Cognito/DefaultUnauthenticatedRole", "roleName": PLACEHOLDER_ROLE, "key": "cognito-identity.amazonaws.com:aud", "operator": "StringEquals", "from": f"us-east-1:{PLACEHOLDER_POOL_ID}", "to": POOL}])
        self.assertEqual(json.dumps(plan), before)
        self.assertEqual(world.iam.calls, [])  # finalize reads CloudFormation only

    def test_a_rewrite_never_widens_a_pattern(self):
        arn = f"arn:aws:states:us-east-1:{ACCOUNT}:stateMachine:ThingMachine-abc"
        candidates = [(arn, "ThingMachine"), (f"arn:aws:states:us-east-1:{ACCOUNT}:stateMachine:OtherMachine-abc", "OtherMachine")]
        self.assertEqual(narrow_resource(f"arn:aws:states:us-east-1:{ACCOUNT}:stateMachine:ThingMachine-*", candidates), [arn])
        for pattern in ("*", f"arn:aws:states:us-east-1:{ACCOUNT}:stateMachine:*", f"arn:aws:states:us-east-1:{ACCOUNT}:stateMachine:*ThingMachine*", f"arn:aws:states:us-east-1:{ACCOUNT}:stateMachine:vams-*", arn):
            self.assertIsNone(narrow_resource(pattern, candidates), pattern)

    def test_a_missing_stack_is_a_note_and_an_explicit_missing_stack_is_an_error(self):
        plan_path, _plan = self.make_plan()
        world = World(pools=(POOL,), cfn=self.cfn())
        code, out, _err = self.aws(world, "finalize", str(plan_path), "--out", str(self.tmp / "f.json"), "--json")
        self.assertEqual(code, 0)
        self.assertIn("vams-waf-example-us-east-1", json.loads(out)["stacksNotFound"])
        code, _out, _err = self.aws(world, "finalize", str(plan_path), "--out", str(self.tmp / "f2.json"), "--stack", "vams-waf-example-us-east-1", "--json")
        self.assertEqual(code, 6)

    def finalized(self):
        plan_path, _plan = self.make_plan()
        world = World(pools=(POOL,), cfn=self.cfn())
        final_path = self.tmp / "final.json"
        self.assertEqual(self.aws(world, "finalize", str(plan_path), "--out", str(final_path), "--stack", "vams-core-example-us-east-1", "--json")[0], 0)
        self.assertEqual(self.apply_all(world, final_path)[0], 0)
        return final_path, world

    def test_narrow_is_a_dry_run_until_confirmed(self):
        final_path, world = self.finalized()
        world.iam.calls.clear()
        code, out, _err = self.aws(world, "narrow", str(final_path), "--json")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["changes"][0]["action"], "narrow")
        self.assertEqual(world.iam.written(), [])
        code, _out, err = self.aws(world, "narrow", str(final_path), "--apply", "--out", str(self.tmp / "n.json"), "--json")
        self.assertEqual(code, 1)
        self.assertEqual(world.iam.written(), [])
        code, _out, _err = self.aws(world, "narrow", str(final_path), "--apply", "--confirm", "us-east-1:00000000-1111-2222-3333-444444444444", "--out", str(self.tmp / "n.json"), "--json")
        self.assertEqual(code, 1)
        self.assertEqual(world.iam.written(), [])

    def test_narrow_writes_the_real_pool_then_audit_and_apply_accept_it(self):
        final_path, world = self.finalized()
        narrowed_path = self.tmp / "narrowed.json"
        code, out, err = self.aws(world, "narrow", str(final_path), "--apply", "--confirm", POOL, "--out", str(narrowed_path), "--json")
        self.assertEqual(code, 0, err)
        live = world.iam.roles[PLACEHOLDER_ROLE]["trust"]["Statement"][0]["Condition"]["StringEquals"]["cognito-identity.amazonaws.com:aud"]
        self.assertEqual(live, POOL)
        narrowed = load(narrowed_path)
        self.assertEqual((narrowed["narrowing"], narrowed["knownAudiences"], narrowed["placeholders"]), ([], [POOL], []))
        # the narrowed plan, the finalized plan and an older plan all audit clean: a narrowed role is not drift
        for path in (narrowed_path, final_path):
            code, out, _err = self.aws(world, "audit", str(path), "--json")
            self.assertEqual((code, json.loads(out)["drift"]), (0, []), path)
        world.iam.calls.clear()
        code, out, _err = self.apply_all(world, final_path)  # re-applying the placeholder plan must not widen back
        self.assertEqual((code, json.loads(out)["changes"]), (0, []))
        self.assertEqual(world.iam.written(), [])
        # narrowing again is a no-op
        code, out, _err = self.aws(world, "narrow", str(final_path), "--json")
        self.assertEqual(json.loads(out)["changes"][0]["action"], "already-narrowed")

    def test_a_no_change_upgrade_diffs_clean_only_after_finalize_and_narrow_and_the_tool_says_so(self):
        # D14: the old plan is the narrowed one; the new plan is the same target planned again from a fresh synth
        final_path, world = self.finalized()
        narrowed_path = self.tmp / "narrowed.json"
        self.assertEqual(self.aws(world, "narrow", str(final_path), "--apply", "--confirm", POOL, "--out", str(narrowed_path), "--json")[0], 0)
        fresh_path, _plan = self.make_plan()
        code, out, _err = run_cli("diff", str(narrowed_path), str(fresh_path), "--json")
        document = json.loads(out)
        self.assertEqual(code, 11)  # exit codes are unchanged
        self.assertEqual(len(document["hints"]), 1)
        self.assertIn("`finalize` and `narrow`", document["hints"][0])
        self.assertTrue(document["finalizeReversalOnly"])
        self.assertEqual([c for c in document["changed"] if c.get("label") == "trust-changed"], [])  # the narrowed pool id is not a trust change
        text = run_cli("diff", str(narrowed_path), str(fresh_path))[1]
        self.assertIn("hint: ", text)
        # the removal plan of that diff is refused by apply, and nothing is written
        removal_path = self.tmp / "removal.json"
        run_cli("diff", str(narrowed_path), str(fresh_path), "--removal-plan", str(removal_path))
        world.iam.calls.clear()
        code, _out, err = self.aws(world, "apply", str(removal_path), "--allow-removal", "--apply", "--json")
        self.assertEqual(code, 7, err)
        self.assertIn("only undoes `finalize`", err)
        self.assertEqual(world.iam.written(), [])
        # the documented order gives a clean diff: finalize and narrow the new plan first
        again_path, again_world = self.tmp / "again.json", World(pools=(POOL,), cfn=self.cfn())
        self.assertEqual(self.aws(again_world, "finalize", str(fresh_path), "--out", str(again_path), "--stack", "vams-core-example-us-east-1", "--json")[0], 0)
        code, out, _err = run_cli("diff", str(narrowed_path), str(again_path), "--json")
        self.assertEqual((code, json.loads(out)["hints"]), (0, []))

    def test_a_pattern_change_that_is_not_a_finalize_reversal_is_not_refused(self):
        final_path, _world = self.finalized()
        old = load(final_path)
        new = load(final_path)
        new["roles"].pop()
        removal_path = self.tmp / "removal2.json"
        code, out, _err = run_cli("diff", str(final_path), str(approve_plan(self.write_json("new.json", new))), "--json", "--removal-plan", str(removal_path))
        self.assertEqual(code, 11)
        self.assertFalse(json.loads(out)["finalizeReversalOnly"])
        del old

    def write_json(self, name: str, plan: dict):
        path = self.tmp / name
        path.write_text(json.dumps(plan))
        return path

    def test_a_pool_that_is_not_in_the_account_is_refused(self):
        final_path, world = self.finalized()
        world.cognito.pools.clear()
        code, _out, _err = self.aws(world, "narrow", str(final_path), "--apply", "--confirm", POOL, "--out", str(self.tmp / "n.json"), "--json")
        self.assertEqual(code, 6)
        self.assertEqual(world.iam.roles[PLACEHOLDER_ROLE]["trust"]["Statement"][0]["Condition"]["StringEquals"]["cognito-identity.amazonaws.com:aud"], f"us-east-1:{PLACEHOLDER_POOL_ID}")

    def test_a_narrowing_whose_target_is_not_a_pool_is_refused_and_the_placeholder_is_never_the_target(self):
        final_path, world = self.finalized()
        plan = load(final_path)
        for target in ("us-east-1:*", f"us-east-1:{PLACEHOLDER_POOL_ID}"):
            plan["narrowing"][0]["to"] = target
            forged = self.tmp / "forged.json"
            forged.write_text(json.dumps(plan))
            self.assertEqual(self.aws(world, "narrow", str(forged), "--json", "--plan-sha256", file_sha256(forged))[0], 2)

    def test_a_forged_known_audience_is_refused_by_apply(self):
        plan_path, plan = self.make_plan()
        role = next(r for r in plan["roles"] if r["name"] == PLACEHOLDER_ROLE)
        role["trust"]["Statement"][0]["Condition"]["StringEquals"]["cognito-identity.amazonaws.com:aud"] = "us-east-1:00000000-1111-2222-3333-444444444444"
        plan["knownAudiences"] = ["us-east-1:00000000-1111-2222-3333-444444444444"]
        plan_path.write_text(json.dumps(plan))
        world = World()  # the pool is not in this account
        code, _out, _err = self.apply_all(world, plan_path)
        self.assertEqual(code, 5)
        self.assertEqual(world.iam.written(), [])


class ErrorTests(AwsCase):
    @unittest.skipUnless(importlib.util.find_spec("botocore"), "botocore is not installed")
    def test_a_botocore_error_is_exit_6_with_the_code_only(self):
        import botocore.exceptions

        plan_path, _plan = self.make_plan()
        world = World()

        def boom():
            raise botocore.exceptions.ClientError({"Error": {"Code": "AccessDenied", "Message": "secret detail arn:aws:iam::1:role/x"}}, "GetAccountSummary")

        world.iam.get_account_summary = boom
        code, out, err = self.apply_all(world, plan_path)
        self.assertEqual(code, 6)
        self.assertIn("AccessDenied", err)
        self.assertNotIn("secret detail", err + out)

    @unittest.skipUnless(importlib.util.find_spec("botocore"), "botocore is not installed")
    def test_missing_credentials_are_exit_6(self):
        import botocore.exceptions

        plan_path, _plan = self.make_plan()
        world = World()

        def none():
            raise botocore.exceptions.NoCredentialsError()

        world.sts.get_caller_identity = none
        code, _out, err = self.apply_all(world, plan_path)
        self.assertEqual(code, 6)
        self.assertIn("credentials", err)

    @unittest.skipUnless(importlib.util.find_spec("boto3"), "boto3 is not installed")
    def test_the_real_clients_are_built_with_adaptive_retries_and_the_partition_endpoint(self):
        from vams_iam_roles.aws import Aws

        aws = Aws("aws-us-gov", "us-gov-west-1")
        iam = aws.client("iam")
        self.assertEqual(iam.meta.config.retries["mode"], "adaptive")
        self.assertIn("iam.us-gov.amazonaws.com", iam.meta.endpoint_url)

    @unittest.skipUnless(importlib.util.find_spec("boto3"), "boto3 is not installed")
    def test_access_analyzer_calls_match_the_service_model(self):
        import boto3
        from botocore.stub import Stubber

        client = boto3.client("accessanalyzer", region_name="us-east-1", aws_access_key_id="x", aws_secret_access_key="y")
        with Stubber(client) as stub:
            stub.add_response(
                "validate_policy",
                {"findings": []},
                {"policyDocument": "{}", "locale": "EN", "policyType": "RESOURCE_POLICY", "validatePolicyResourceType": "AWS::IAM::AssumeRolePolicyDocument"},
            )
            pages = list(client.get_paginator("validate_policy").paginate(policyDocument="{}", locale="EN", policyType="RESOURCE_POLICY", validatePolicyResourceType="AWS::IAM::AssumeRolePolicyDocument"))
        self.assertEqual(pages[0]["findings"], [])

    def test_without_boto3_the_offline_commands_still_work_and_the_aws_commands_say_how_to_install(self):
        import sys

        plan_path, _plan = self.make_plan()
        blocked = {"boto3": None, "botocore": None, "botocore.exceptions": None, "botocore.config": None}
        saved = {name: sys.modules.get(name) for name in blocked}
        sys.modules.update(blocked)
        try:
            self.assertEqual(run_cli("validate", str(plan_path), "--offline", "--json")[0], 0)
            self.assertEqual(run_cli("diff", str(plan_path), str(plan_path), "--check")[0], 0)
            code, out, err = run_cli("audit", str(plan_path), "--json")
            self.assertEqual(code, 6)
            self.assertIn("pip install", err)
        finally:
            for name, module in saved.items():
                if module is None:
                    sys.modules.pop(name, None)
                else:
                    sys.modules[name] = module


if __name__ == "__main__":
    unittest.main()
