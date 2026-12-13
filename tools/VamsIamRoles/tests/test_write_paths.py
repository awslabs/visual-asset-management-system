"""No refused trust reaches CreateRole or UpdateAssumeRolePolicy on any write path, and no permission reaches a role
whose live trust fails the guard.

Each case is checked on the path where it could be written: `validate`, `apply` (create, additive update and removal),
the commands that write a new plan (`diff --removal-plan`, `finalize`, `narrow`) and `audit`. The fake IAM checks every
trust document sent against its own statement of the rule (`fakeaws.rule_violations`), not against the tool's guard.
"""

from __future__ import annotations

import copy
import inspect
import json
import unittest

import fakeaws
from fakeaws import World
from helpers import CELLS, GOLDEN, approve_plan, load, run_cli
import test_aws_commands
from test_aws_commands import ACCOUNT, PLACEHOLDER_ROLE, POOL, AwsCase
from vams_iam_roles import plan as plan_module
from vams_iam_roles.errors import InputError
from vams_iam_roles.live import OWNER_TAG_KEY, deployment_stack, owner_tag_value
from vams_iam_roles.trust import PLACEHOLDER_POOL_ID, trust_problems

FOREIGN = "222222222222"
SECOND_POOL = "us-east-1:7a1b2c3d-1111-4222-8333-444455556666"

# Values under `Service` that are not a service principal name of the `aws` partition.
REFUSED_SERVICE_VALUES = {
    "another account's root": f"arn:aws:iam::{FOREIGN}:root",
    "the own account's root": f"arn:aws:iam::{ACCOUNT}:root",
    "a bare account id": FOREIGN,
    "another account's role": f"arn:aws:iam::{FOREIGN}:role/peer",
    "another domain": "service.example.com",
    "the China suffix in aws": "lambda.amazonaws.com.cn",
    "the suffix alone": "amazonaws.com",
    "a dot and the suffix": ".amazonaws.com",
    "a look-alike domain": "lambda.amazonaws.com.evil.example",
    "a trailing space": "lambda.amazonaws.com ",
    "a trailing newline": "lambda.amazonaws.com\n",
    "an empty string": "",
    "upper case": "Lambda.amazonaws.com",
    "a trailing dot": "lambda.amazonaws.com.",
    "an underscore": "lam_bda.amazonaws.com",
    "too many labels": "a.b.c.d.e.amazonaws.com",
    "a wildcard": "*",
    "a list with another domain": ["lambda.amazonaws.com", "evil.example.org"],
    "an empty list": [],
    "129 characters of valid labels": "a" * 63 + "." + "b" * 51 + ".amazonaws.com",
}


def service_trust(value) -> dict:
    return {"Version": "2012-10-17", "Statement": [{"Effect": "Allow", "Action": "sts:AssumeRole", "Principal": {"Service": value}}]}


def cognito_statement(host: str, audience: str, operator: str = "StringEquals") -> dict:
    return {
        "Effect": "Allow",
        "Action": "sts:AssumeRoleWithWebIdentity",
        "Principal": {"Federated": host},
        "Condition": {operator: {f"{host}:aud": audience}, "ForAnyValue:StringLike": {f"{host}:amr": "unauthenticated"}},
    }


PLACEHOLDER = f"us-east-1:{PLACEHOLDER_POOL_ID}"
REFUSED_TRUSTS = {
    **{f"Service: {label}": service_trust(value) for label, value in REFUSED_SERVICE_VALUES.items()},
    "an empty principal": {"Version": "2012-10-17", "Statement": [{"Effect": "Allow", "Action": "sts:AssumeRole", "Principal": {}}]},
    "an extra principal kind": {"Version": "2012-10-17", "Statement": [{"Effect": "Allow", "Action": "sts:AssumeRole", "Principal": {"Service": "lambda.amazonaws.com", "CanonicalUser": "a" * 64}}]},
    "an audience under ForAllValues": {"Version": "2012-10-17", "Statement": [cognito_statement("cognito-identity.amazonaws.com", PLACEHOLDER, "ForAllValues:StringEquals")]},
    "an audience under ForAnyValue": {"Version": "2012-10-17", "Statement": [cognito_statement("cognito-identity.amazonaws.com", PLACEHOLDER, "ForAnyValue:StringEquals")]},
    "another partition's Cognito host": {"Version": "2012-10-17", "Statement": [cognito_statement("cognito-identity-us-gov.amazonaws.com", PLACEHOLDER)]},
    **{
        f"the {label} Cognito host with this partition's audience key": {"Version": "2012-10-17", "Statement": [dict(
            cognito_statement("cognito-identity.amazonaws.com", PLACEHOLDER), Principal={"Federated": host},
        )]}
        for label, host in (("GovCloud", "cognito-identity-us-gov.amazonaws.com"), ("China", "cognito-identity.amazonaws.com.cn"))
    },
    "a role name with a non-ASCII letter": {"Version": "2012-10-17", "Statement": [{"Effect": "Allow", "Action": "sts:AssumeRole", "Principal": {"AWS": f"arn:aws:iam::{ACCOUNT}:role/\u0455vc"}}]},
    # IAM compares condition key names without regard to case: a second spelling of the audience key is the same key.
    "a second spelling of the audience key with another pool": {"Version": "2012-10-17", "Statement": [dict(
        cognito_statement("cognito-identity.amazonaws.com", PLACEHOLDER),
        Condition={"StringEquals": {"cognito-identity.amazonaws.com:aud": PLACEHOLDER, "Cognito-Identity.amazonaws.com:aud": SECOND_POOL}},
    )]},
    "an upper-case audience key with another pool": {"Version": "2012-10-17", "Statement": [dict(
        cognito_statement("cognito-identity.amazonaws.com", PLACEHOLDER),
        Condition={"StringEquals": {"cognito-identity.amazonaws.com:aud": PLACEHOLDER}, "StringLike": {"COGNITO-IDENTITY.AMAZONAWS.COM:AUD": SECOND_POOL}},
    )]},
    "a federated principal that is not the Cognito host, with the Cognito audience": {"Version": "2012-10-17", "Statement": [dict(
        cognito_statement("cognito-identity.amazonaws.com", PLACEHOLDER), Principal={"Federated": "accounts.example.test"},
    )]},
    "the Cognito host with another partition's audience key": {"Version": "2012-10-17", "Statement": [dict(
        cognito_statement("cognito-identity.amazonaws.com", PLACEHOLDER),
        Condition={"StringEquals": {"cognito-identity-us-gov.amazonaws.com:aud": PLACEHOLDER}},
    )]},
}


class ServicePrincipalNameTests(unittest.TestCase):
    def test_a_value_that_is_not_a_service_principal_name_is_refused(self):
        for label, value in REFUSED_SERVICE_VALUES.items():
            with self.subTest(label):
                self.assertTrue(trust_problems(service_trust(value), ACCOUNT, "aws"), value)

    def test_service_principal_names_of_the_partition_pass(self):
        for partition in ("aws", "aws-us-gov", "aws-eusc"):
            for value in ("lambda.amazonaws.com", "states.us-east-1.amazonaws.com", "vpc-flow-logs.amazonaws.com", ["lambda.amazonaws.com", "states.amazonaws.com"]):
                with self.subTest(partition=partition, value=value):
                    self.assertEqual(trust_problems(service_trust(value), ACCOUNT, partition), [])

    def test_the_china_suffix_passes_in_the_china_partition_only(self):
        self.assertEqual(trust_problems(service_trust("lambda.amazonaws.com.cn"), ACCOUNT, "aws-cn"), [])
        self.assertEqual(trust_problems(service_trust("lambda.amazonaws.com"), ACCOUNT, "aws-cn"), [])
        for partition in ("aws", "aws-us-gov", "aws-eusc"):
            with self.subTest(partition):
                self.assertTrue(trust_problems(service_trust("lambda.amazonaws.com.cn"), ACCOUNT, partition))

    def test_a_partition_without_a_known_suffix_accepts_no_service_principal(self):
        self.assertTrue(trust_problems(service_trust("lambda.amazonaws.com"), ACCOUNT, "aws-iso"))

    def test_a_service_principal_name_is_at_most_128_characters(self):
        longest = "a" * 63 + "." + "b" * 50 + ".amazonaws.com"
        self.assertEqual(len(longest), 128)
        self.assertEqual(trust_problems(service_trust(longest), ACCOUNT, "aws"), [])
        self.assertTrue(trust_problems(service_trust("a" * 63 + "." + "b" * 51 + ".amazonaws.com"), ACCOUNT, "aws"))

    def test_the_eu_dns_suffix_is_no_service_principal_suffix(self):
        # The EU Sovereign Cloud's DNS suffix is amazonaws.eu, but its service principals end in .amazonaws.com.
        for partition in ("aws", "aws-us-gov", "aws-eusc", "aws-cn"):
            with self.subTest(partition):
                self.assertTrue(trust_problems(service_trust("lambda.amazonaws.eu"), ACCOUNT, partition))

    def test_every_service_principal_of_the_golden_plans_passes(self):
        for cell in CELLS:
            plan = load(GOLDEN / cell / "expected" / "plan.json")
            partition = plan["generatedFrom"]["partition"]
            for role in plan["roles"]:
                with self.subTest(cell=cell, role=role["name"]):
                    self.assertEqual(trust_problems(role["trust"], ACCOUNT, partition, tuple(plan.get("knownAudiences") or ())), [])


class EdgeCaseTrustTests(unittest.TestCase):
    def test_each_refused_trust_is_refused_by_the_guard(self):
        for label, doc in REFUSED_TRUSTS.items():
            with self.subTest(label):
                self.assertTrue(trust_problems(doc, ACCOUNT, "aws"), label)

    def test_the_own_partitions_cognito_host_passes_in_each_partition(self):
        hosts = {"aws": "cognito-identity.amazonaws.com", "aws-us-gov": "cognito-identity-us-gov.amazonaws.com", "aws-eusc": "cognito-identity.amazonaws.com", "aws-cn": "cognito-identity.amazonaws.com.cn"}
        for partition, host in hosts.items():
            with self.subTest(partition):
                doc = {"Version": "2012-10-17", "Statement": [cognito_statement(host, PLACEHOLDER)]}
                self.assertEqual(trust_problems(doc, ACCOUNT, partition), [])
                for other in set(hosts.values()) - {host}:
                    self.assertTrue(trust_problems({"Version": "2012-10-17", "Statement": [cognito_statement(other, PLACEHOLDER)]}, ACCOUNT, partition), other)

    def test_a_plan_role_name_with_a_non_ascii_letter_is_refused(self):
        self.assertIsNone(plan_module.ROLE_NAME_RE.fullmatch("vams-pcr-\u0455vc"))
        self.assertIsNotNone(plan_module.ROLE_NAME_RE.fullmatch("vams-pcr-svc_1+=,.@"))


class WritePathCase(AwsCase):
    def hostile_plan(self, doc: dict, name: str = "hostile.json", approve: bool = True):
        """The commercial plan with the first role's trust replaced, recorded in its manifest as a reviewer would."""
        _base_path, plan = self.make_plan()
        plan = copy.deepcopy(plan)
        plan["roles"][0]["trust"] = copy.deepcopy(doc)
        path = self.write_plan(self.tmp / name, plan)
        if approve:
            approve_plan(path)
        return path, plan

    def assert_no_trust_violation(self, world: World):
        self.assertEqual(world.iam.violations, [])

    def stacks(self) -> dict:
        """The commercial core stack with its identity pool `POOL` and a nested stack, as CloudFormation lists them."""
        return test_aws_commands.FinalizeAndNarrowTests.cfn(self)


class ValidateAndCreateTests(WritePathCase):
    def test_validate_refuses_each_refused_trust(self):
        for label, doc in REFUSED_TRUSTS.items():
            with self.subTest(label):
                path, _plan = self.hostile_plan(doc, approve=False)
                code, out, _err = run_cli("validate", str(path), "--offline", "--json")
                self.assertEqual(code, 4, out)

    def test_apply_refuses_each_refused_trust_before_any_aws_call(self):
        for label, doc in REFUSED_TRUSTS.items():
            with self.subTest(label):
                path, _plan = self.hostile_plan(doc)
                world = World()
                code, _out, _err = self.apply_all(world, path)
                self.assertEqual(code, 5, label)
                self.assertEqual(world.iam.written(), [])
                self.assert_no_trust_violation(world)

    def test_an_additive_update_never_sends_a_refused_trust(self):
        good_path, _plan = self.make_plan()
        for label, doc in REFUSED_TRUSTS.items():
            with self.subTest(label):
                world = World()
                self.assertEqual(self.apply_all(world, good_path)[0], 0)
                world.iam.calls.clear()
                path, _plan = self.hostile_plan(doc)
                code, _out, _err = self.apply_all(world, path)
                self.assertEqual(code, 5, label)
                self.assertEqual(world.iam.written(), [])
                self.assert_no_trust_violation(world)


class DerivedPlanTests(WritePathCase):
    """A command that writes a new plan with a fresh manifest checks the plan it reads, and the plan it writes."""

    def test_an_edited_plan_is_not_turned_into_a_removal_plan(self):
        base_path, _plan = self.make_plan()
        edited_path, _edited = self.hostile_plan(service_trust("service.example.com"), approve=False)
        removal_path = self.tmp / "removal.json"
        routes = {
            "edited new plan": ("diff", str(base_path), str(edited_path)),
            "edited old plan": ("diff", str(edited_path), str(base_path)),
            "edited --old plan": ("diff", str(base_path), str(base_path), "--old", str(edited_path)),
        }
        for label, args in routes.items():
            with self.subTest(label):
                code, _out, err = run_cli(*args, "--removal-plan", str(removal_path))
                self.assertEqual(code, 4, err)
                self.assertFalse(removal_path.exists())

    def test_a_plain_diff_of_an_edited_plan_still_works(self):
        base_path, _plan = self.make_plan()
        edited_path, _edited = self.hostile_plan(service_trust("service.example.com"), approve=False)
        self.assertIn(run_cli("diff", str(base_path), str(edited_path))[0], (0, 10, 11))

    def test_a_reviewed_plan_with_a_refused_trust_is_not_turned_into_a_removal_plan(self):
        base_path, _plan = self.make_plan()
        for label in ("Service: another domain", "Service: another account's root", "an empty principal"):
            with self.subTest(label):
                hostile_path, _hostile = self.hostile_plan(REFUSED_TRUSTS[label])
                removal_path = self.tmp / "removal.json"
                code, _out, err = run_cli("diff", str(base_path), str(hostile_path), "--removal-plan", str(removal_path))
                self.assertEqual(code, 5, err)
                self.assertFalse(removal_path.exists())

    def test_an_edited_plan_is_not_finalized(self):
        edited_path, _edited = self.hostile_plan(service_trust("service.example.com"), approve=False)
        world = World(pools=(POOL,), cfn=self.stacks())
        out_path = self.tmp / "final.json"
        code, _out, err = self.aws(world, "finalize", str(edited_path), "--out", str(out_path), "--json")
        self.assertEqual(code, 4, err)
        self.assertFalse(out_path.exists())
        self.assertEqual(world.iam.calls, [])

    def test_a_reviewed_plan_with_a_refused_trust_is_not_finalized(self):
        hostile_path, _hostile = self.hostile_plan(service_trust("service.example.com"))
        world = World(pools=(POOL,), cfn=self.stacks())
        out_path = self.tmp / "final.json"
        code, _out, err = self.aws(world, "finalize", str(hostile_path), "--out", str(out_path), "--json")
        self.assertEqual(code, 5, err)
        self.assertFalse(out_path.exists())

    def test_the_reviewed_hash_is_accepted_by_finalize_and_narrow(self):
        plan_path, plan = self.make_plan()
        edited = dict(copy.deepcopy(plan), options=dict(plan["options"], tags={"team": "assets"}))
        edited_path = self.write_plan(self.tmp / "edited.json", edited)
        world = World(pools=(POOL,), cfn=self.stacks())
        out_path = self.tmp / "final.json"
        self.assertEqual(self.aws(world, "finalize", str(edited_path), "--out", str(out_path), "--json")[0], 4)
        sha = self.sha(edited_path)
        self.assertEqual(self.aws(world, "finalize", str(edited_path), "--out", str(out_path), "--json", "--plan-sha256", sha)[0], 0)
        final = load(out_path)
        final["options"]["tags"] = {"team": "assets-2"}
        final_edited = self.write_plan(self.tmp / "final-edited.json", final)
        self.assertEqual(self.aws(world, "narrow", str(final_edited), "--json")[0], 4)
        code, out, _err = self.aws(world, "narrow", str(final_edited), "--json", "--plan-sha256", self.sha(final_edited))
        self.assertEqual(code, 7, out)  # past the plan check: the roles of this world were never created
        self.assertIn("run `apply` first", out)
        del plan_path

    def test_narrow_refuses_a_plan_with_a_refused_trust_before_any_aws_call(self):
        hostile_path, _hostile = self.hostile_plan(service_trust("service.example.com"))
        world = World(pools=(POOL,), cfn=self.stacks())
        code, _out, err = self.aws(world, "narrow", str(hostile_path), "--json")
        self.assertEqual(code, 5, err)
        self.assertEqual(world.iam.calls, [])

    @staticmethod
    def sha(path) -> str:
        from vams_iam_roles.manifest import file_sha256

        return file_sha256(path)


class RemovalPassTests(WritePathCase):
    def test_a_removal_pass_never_sends_a_refused_trust(self):
        old_path, old = self.make_plan()
        world = World()
        self.assertEqual(self.apply_all(world, old_path)[0], 0)
        new = copy.deepcopy(old)
        new["roles"].pop()
        new["roles"][0]["trust"] = service_trust("lambda.amazonaws.com.evil.example")
        new_path = approve_plan(self.write_plan(self.tmp / "new.json", new))
        removal_path = self.tmp / "removal.json"
        code, _out, err = run_cli("diff", str(old_path), str(new_path), "--removal-plan", str(removal_path))
        self.assertEqual(code, 5, err)
        self.assertFalse(removal_path.exists())
        world.iam.calls.clear()
        self.assertEqual(self.apply_all(world, new_path)[0], 5)
        self.assertEqual(world.iam.written(), [])
        # a removal plan whose trust was changed after `diff`, with its removal list re-bound and its hash passed
        clean = copy.deepcopy(old)
        clean["roles"].pop()
        clean_path = approve_plan(self.write_plan(self.tmp / "clean.json", clean))
        self.assertEqual(run_cli("diff", str(old_path), str(clean_path), "--removal-plan", str(removal_path))[0], 11)
        from vams_iam_roles.removal import body_hash

        forged = load(removal_path)
        forged["roles"][0]["trust"] = service_trust("lambda.amazonaws.com.evil.example")
        forged["removal"]["planBodySha256"] = body_hash(forged)
        self.write_plan(removal_path, forged)
        code, out, _err = self.apply_all(world, removal_path, "--allow-removal")
        self.assertEqual(code, 5, out)
        self.assertEqual(world.iam.written(), [])
        self.assert_no_trust_violation(world)


class LiveTrustBeforePermissionsTests(WritePathCase):
    """An existing role gets no write while its live trust fails the guard, unless this run's first write replaces it."""

    def deployed(self):
        plan_path, plan = self.make_plan()
        world = World()
        self.assertEqual(self.apply_all(world, plan_path)[0], 0)
        role = next(r for r in plan["roles"] if r["inline"])
        live = world.iam.roles[role["name"]]
        live["inline"].pop(next(iter(live["inline"])))  # a permission the next apply puts back
        world.iam.calls.clear()
        return plan_path, plan, world, role["name"]

    WIDENINGS = {
        "another account's root": {"Effect": "Allow", "Action": "sts:AssumeRole", "Principal": {"AWS": f"arn:aws:iam::{FOREIGN}:root"}},
        "any principal": {"Effect": "Allow", "Action": "sts:AssumeRole", "Principal": {"AWS": "*"}},
        "the own account's root": {"Effect": "Allow", "Action": "sts:AssumeRole", "Principal": {"AWS": f"arn:aws:iam::{ACCOUNT}:root"}},
        "another domain under Service": {"Effect": "Allow", "Action": "sts:AssumeRole", "Principal": {"Service": "service.example.com"}},
    }

    def test_an_owned_role_whose_live_trust_was_widened_gets_no_write(self):
        for label, extra in self.WIDENINGS.items():
            with self.subTest(label):
                plan_path, _plan, world, name = self.deployed()
                world.iam.roles[name]["trust"]["Statement"].append(copy.deepcopy(extra))
                code, out, _err = self.apply_all(world, plan_path)
                self.assertEqual(code, 5, out)
                self.assertEqual(world.iam.written(), [])
                self.assertIn(name, json.loads(out)["error"]["message"])

    def test_a_role_created_by_someone_else_with_the_owner_tag_gets_no_write(self):
        for label, extra in self.WIDENINGS.items():
            with self.subTest(label):
                plan_path, plan, world, name = self.deployed()
                world.iam.roles[name] = {"trust": {"Version": "2012-10-17", "Statement": [copy.deepcopy(extra)]}, "tags": {OWNER_TAG_KEY: owner_tag_value(plan)}, "boundary": "", "attached": set(), "inline": {}}
                code, out, _err = self.apply_all(world, plan_path)
                self.assertEqual(code, 5, out)
                self.assertEqual(world.iam.written(), [])
                self.assertIn(name, world.iam.roles)

    def test_allow_removal_without_a_listed_trust_change_still_gives_the_role_no_write(self):
        plan_path, plan, world, name = self.deployed()
        world.iam.roles[name]["trust"]["Statement"].append(copy.deepcopy(self.WIDENINGS["another account's root"]))
        new = copy.deepcopy(plan)
        dropped = next(r for r in reversed(new["roles"]) if r["name"] != name)
        new["roles"].remove(dropped)
        new_path = approve_plan(self.write_plan(self.tmp / "new.json", new))
        removal_path = self.tmp / "removal.json"
        self.assertEqual(run_cli("diff", str(plan_path), str(new_path), "--removal-plan", str(removal_path))[0], 11)
        world.iam.calls.clear()
        code, out, _err = self.apply_all(world, removal_path, "--allow-removal")  # the trust replacement is a removal the diff did not list
        self.assertEqual(code, 5, out)
        self.assertEqual(world.iam.written(), [])
        self.assertIn(dropped["name"], world.iam.roles)

    def test_a_trust_that_the_run_replaces_first_is_replaced_before_the_permissions(self):
        plan_path, plan, world, name = self.deployed()
        world.iam.roles[name]["trust"] = {"Version": "2012-10-17", "Statement": []}  # fails the guard, and nothing is removed by replacing it
        code, out, _err = self.apply_all(world, plan_path)
        self.assertEqual(code, 0, out)
        writes = [c for c in world.iam.written() if c[1].get("RoleName") == name]
        self.assertEqual(writes[0][0], "update_assume_role_policy")
        self.assertIn("put_role_policy", [c[0] for c in writes])
        self.assertEqual(world.iam.roles[name]["trust"], next(r for r in plan["roles"] if r["name"] == name)["trust"])
        self.assert_no_trust_violation(world)


class AuditTests(WritePathCase):
    def test_audit_reports_a_live_trust_the_guard_refuses(self):
        plan_path, plan = self.make_plan()
        for label in ("Service: another domain", "Service: the China suffix in aws", "Service: a look-alike domain", "Service: the own account's root", "an empty principal"):
            with self.subTest(label):
                world = World()
                self.assertEqual(self.apply_all(world, plan_path)[0], 0)
                world.iam.roles[plan["roles"][0]["name"]]["trust"] = copy.deepcopy(REFUSED_TRUSTS[label])
                code, out, _err = self.aws(world, "audit", str(plan_path), "--json")
                self.assertEqual(code, 5, out)


class OwnPoolTests(WritePathCase):
    """A Cognito audience must be an identity pool of the plan's own stacks, not any pool of the account."""

    def finalized(self):
        plan_path, _plan = self.make_plan()
        world = World(pools=(POOL, SECOND_POOL), cfn=self.stacks())
        final_path = self.tmp / "final.json"
        self.assertEqual(self.aws(world, "finalize", str(plan_path), "--out", str(final_path), "--stack", "vams-core-example-us-east-1", "--json")[0], 0)
        self.assertEqual(self.apply_all(world, final_path)[0], 0)
        world.iam.calls.clear()
        return final_path, world

    def test_narrow_refuses_another_pool_of_the_account(self):
        final_path, world = self.finalized()
        plan = load(final_path)
        plan["narrowing"][0]["to"] = SECOND_POOL
        edited = approve_plan(self.write_plan(self.tmp / "edited.json", plan))
        code, out, _err = self.aws(world, "narrow", str(edited), "--apply", "--confirm", SECOND_POOL, "--out", str(self.tmp / "n.json"), "--json")
        self.assertEqual(code, 6, out)
        self.assertEqual(world.iam.written(), [])
        self.assertIn(PLACEHOLDER_POOL_ID, json.dumps(world.iam.roles[PLACEHOLDER_ROLE]["trust"]))

    def test_narrow_accepts_the_stacks_own_pool(self):
        final_path, world = self.finalized()
        code, out, _err = self.aws(world, "narrow", str(final_path), "--apply", "--confirm", POOL, "--out", str(self.tmp / "n.json"), "--json")
        self.assertEqual(code, 0, out)
        self.assertIn(POOL, json.dumps(world.iam.roles[PLACEHOLDER_ROLE]["trust"]))
        self.assert_no_trust_violation(world)

    def test_apply_refuses_a_known_audience_that_is_another_pool_of_the_account(self):
        final_path, world = self.finalized()
        plan = load(final_path)
        role = next(r for r in plan["roles"] if r["name"] == PLACEHOLDER_ROLE)
        text = json.dumps(role["trust"]).replace(f"us-east-1:{PLACEHOLDER_POOL_ID}", SECOND_POOL)
        role["trust"] = json.loads(text)
        plan["knownAudiences"] = [SECOND_POOL]
        plan["narrowing"] = []
        edited = approve_plan(self.write_plan(self.tmp / "edited.json", plan))
        code, out, _err = self.apply_all(world, edited)
        self.assertEqual(code, 5, out)
        self.assertEqual(world.iam.written(), [])
        self.assert_no_trust_violation(world)

    def test_audit_refuses_a_live_audience_that_is_another_pool_of_the_account(self):
        final_path, world = self.finalized()
        self.assertEqual(self.aws(world, "narrow", str(final_path), "--apply", "--confirm", POOL, "--out", str(self.tmp / "n.json"), "--json")[0], 0)
        narrowed = self.tmp / "n.json"
        live = world.iam.roles[PLACEHOLDER_ROLE]
        live["trust"] = json.loads(json.dumps(live["trust"]).replace(POOL, SECOND_POOL))
        code, out, _err = self.aws(world, "audit", str(narrowed), "--json")
        self.assertEqual(code, 5, out)


class OtherDeploymentPoolTests(WritePathCase):
    """A plan that lists another deployment's stack does not make that deployment's identity pool its own: a listed core
    stack of another deployment refuses the plan (exit 2), and a pool of any other listed stack is not this deployment's."""

    CORE = "vams-core-example-us-east-1"
    OTHERS = (("vams-core-other-us-east-1", 2), ("vams-waf-other-us-east-1", None))

    def two_deployments(self, other: str) -> World:
        cfn = dict(self.stacks(), **{other: [("AWS::Cognito::IdentityPool", "CognitoIdentityPool2E2E339F", SECOND_POOL)]})
        return World(pools=(POOL, SECOND_POOL), cfn=cfn, own_stacks=set(self.stacks()))

    def with_other_stack(self, plan: dict, other: str) -> dict:
        plan = copy.deepcopy(plan)
        plan["generatedFrom"]["stacks"].append({"name": other, "region": "us-east-1"})
        return plan

    def test_create_refuses_the_other_deployments_pool(self):
        for other, refused in self.OTHERS:
            with self.subTest(other=other):
                _path, plan = self.make_plan()
                role = next(r for r in plan["roles"] if r["name"] == PLACEHOLDER_ROLE)
                role["trust"] = json.loads(json.dumps(role["trust"]).replace(f"us-east-1:{PLACEHOLDER_POOL_ID}", SECOND_POOL))
                plan["knownAudiences"] = [SECOND_POOL]
                edited = approve_plan(self.write_plan(self.tmp / "edited.json", self.with_other_stack(plan, other)))
                world = self.two_deployments(other)
                code, out, _err = self.apply_all(world, edited)
                self.assertEqual(code, refused or 5, out)
                self.assertEqual(world.iam.written(), [])
                self.assert_no_trust_violation(world)

    def test_narrow_refuses_the_other_deployments_pool(self):
        for other, refused in self.OTHERS:
            with self.subTest(other=other):
                plan_path, _plan = self.make_plan()
                world = self.two_deployments(other)
                final_path = self.tmp / "final.json"
                self.assertEqual(self.aws(world, "finalize", str(plan_path), "--out", str(final_path), "--stack", self.CORE, "--json")[0], 0)
                self.assertEqual(self.apply_all(world, final_path)[0], 0)
                world.iam.calls.clear()
                final = load(final_path)
                final["narrowing"][0]["to"] = SECOND_POOL
                edited = approve_plan(self.write_plan(self.tmp / "edited.json", self.with_other_stack(final, other)))
                code, out, _err = self.aws(world, "narrow", str(edited), "--apply", "--confirm", SECOND_POOL, "--out", str(self.tmp / "n.json"), "--json")
                self.assertEqual(code, refused or 6, out)
                self.assertEqual(world.iam.written(), [])
                self.assert_no_trust_violation(world)

    def test_narrow_refuses_a_role_without_this_deployments_owner_tag(self):
        plan_path, _plan = self.make_plan()
        world = self.two_deployments(self.OTHERS[0][0])
        final_path = self.tmp / "final.json"
        self.assertEqual(self.aws(world, "finalize", str(plan_path), "--out", str(final_path), "--stack", self.CORE, "--json")[0], 0)
        self.assertEqual(self.apply_all(world, final_path)[0], 0)
        for tags in ({}, {OWNER_TAG_KEY: "0" * 32}):
            with self.subTest(tags=tags):
                world.iam.roles[PLACEHOLDER_ROLE]["tags"] = dict(tags)
                world.iam.calls.clear()
                code, out, _err = self.aws(world, "narrow", str(final_path), "--apply", "--confirm", POOL, "--out", str(self.tmp / "n.json"), "--json")
                self.assertEqual(code, 7, out)
                self.assertEqual(world.iam.written(), [])


class SharedPolicyTests(WritePathCase):
    """A customer-managed policy gets a new version only while no other principal has it attached."""

    def test_a_policy_attached_to_another_role_is_not_changed(self):
        plan_path, plan = self.make_plan()
        world = World()
        self.assertEqual(self.apply_all(world, plan_path)[0], 0)
        arn = f"arn:aws:iam::{ACCOUNT}:policy/PartnerAuditPolicy"
        before = {"Version": "2012-10-17", "Statement": [{"Effect": "Allow", "Action": "cloudtrail:LookupEvents", "Resource": "*"}]}
        world.iam.policies[arn] = {"versions": [("v1", before)], "default": "v1"}
        world.iam.roles["partner-audit"] = {"trust": service_trust("lambda.amazonaws.com"), "tags": {}, "boundary": "", "attached": {arn}, "inline": {}}
        role = next(r for r in plan["roles"] if r["inline"] and r["name"] != PLACEHOLDER_ROLE)
        role["customerPolicies"] = {"PartnerAuditPolicy": {"Version": "2012-10-17", "Statement": [{"Effect": "Allow", "Action": "s3:GetObject", "Resource": "arn:aws:s3:::example-bucket/*"}]}}
        edited = approve_plan(self.write_plan(self.tmp / "edited.json", plan))
        world.iam.calls.clear()
        code, out, _err = self.apply_all(world, edited)
        self.assertEqual(code, 4, out)
        self.assertEqual(world.iam.written(), [])
        self.assertEqual(world.iam.policies[arn]["default"], "v1")
        self.assertIn("partner-audit", json.loads(out)["error"]["message"])

    def test_a_policy_attached_to_an_iam_user_or_group_is_not_changed(self):
        for kind, attribute in (("user", "policy_users"), ("group", "policy_groups")):
            with self.subTest(kind):
                plan_path, plan = self.make_plan()
                role = next(r for r in plan["roles"] if r["inline"] and r["name"] != PLACEHOLDER_ROLE)
                name = f"{role['name']}-p1"
                role["customerPolicies"] = {name: {"Version": "2012-10-17", "Statement": [{"Effect": "Allow", "Action": "s3:GetObject", "Resource": "arn:aws:s3:::example-bucket/*"}]}}
                first = approve_plan(self.write_plan(self.tmp / f"first-{kind}.json", plan))
                world = World()
                self.assertEqual(self.apply_all(world, first)[0], 0)
                arn = f"arn:aws:iam::{ACCOUNT}:policy/{name}"
                self.assertIn(arn, world.iam.policies)
                getattr(world.iam, attribute)[arn] = [f"partner-{kind}"]
                role["customerPolicies"][name]["Statement"].append({"Effect": "Allow", "Action": "s3:ListBucket", "Resource": "arn:aws:s3:::example-bucket"})
                second = approve_plan(self.write_plan(self.tmp / f"second-{kind}.json", plan))
                world.iam.calls.clear()
                code, out, _err = self.apply_all(world, second)
                self.assertEqual(code, 4, out)
                self.assertEqual(world.iam.written(), [])
                self.assertIn(f"{kind} partner-{kind}", json.loads(out)["error"]["message"])
                del plan_path

    def test_a_policy_held_by_its_planned_role_only_is_updated(self):
        plan_path, plan = self.make_plan()
        role = next(r for r in plan["roles"] if r["inline"] and r["name"] != PLACEHOLDER_ROLE)
        name = f"{role['name']}-p1"
        role["customerPolicies"] = {name: {"Version": "2012-10-17", "Statement": [{"Effect": "Allow", "Action": "s3:GetObject", "Resource": "arn:aws:s3:::example-bucket/*"}]}}
        first = approve_plan(self.write_plan(self.tmp / "first.json", plan))
        world = World()
        self.assertEqual(self.apply_all(world, first)[0], 0)
        role["customerPolicies"][name]["Statement"].append({"Effect": "Allow", "Action": "s3:ListBucket", "Resource": "arn:aws:s3:::example-bucket"})
        second = approve_plan(self.write_plan(self.tmp / "second.json", plan))
        world.iam.calls.clear()
        code, out, _err = self.apply_all(world, second)
        self.assertEqual(code, 0, out)
        self.assertIn("create_policy_version", [c[0] for c in world.iam.written()])
        del plan_path


def other_deployment(plan: dict) -> dict:
    """The same plan as the deployment `example2` would have it: its stacks and its role paths renamed."""
    other = copy.deepcopy(plan)
    other["generatedFrom"]["stacks"] = [dict(s, name=s["name"].replace("-example-", "-example2-")) for s in plan["generatedFrom"]["stacks"]]
    for role in other["roles"]:
        role["path"] = role["path"].replace("-example-", "-example2-", 1)
        if "stack" in role:
            role["stack"] = role["stack"].replace("-example-", "-example2-")
    return other


class OwnerTagTests(WritePathCase):
    def test_the_owner_tag_names_the_core_stack(self):
        _path, plan = self.make_plan()
        self.assertNotEqual(owner_tag_value(plan), owner_tag_value(other_deployment(plan)))

    def test_the_owner_tag_is_the_same_for_every_plan_of_one_deployment(self):
        plan_path, plan = self.make_plan()
        all_pipelines = self.make_plan("commercial-all-pipelines")[1]
        fewer = copy.deepcopy(plan)
        fewer["generatedFrom"]["stacks"] = [s for s in plan["generatedFrom"]["stacks"] if "-core-" in s["name"]]
        world = World(pools=(POOL,), cfn=self.stacks())
        final_path = self.tmp / "final.json"
        self.assertEqual(self.aws(world, "finalize", str(plan_path), "--out", str(final_path), "--json")[0], 0)
        values = {owner_tag_value(p) for p in (plan, all_pipelines, fewer, load(final_path))}
        self.assertEqual(len(values), 1)

    @staticmethod
    def stacks_plan(*names) -> dict:
        return {"generatedFrom": {"stacks": [{"name": n, "region": "us-east-1"} for n in names]}}

    def test_the_deployment_stack_is_the_core_stack_wherever_it_sorts(self):
        cases = {
            ("aaa-tools-example-us-east-1", "vams-core-example-us-east-1"): "vams-core-example-us-east-1",
            ("vams-core-example-us-east-1", "vams-origin-verify-example-us-east-1", "vams-waf-example-us-east-1", "vams-waf-regional-example-us-east-1"): "vams-core-example-us-east-1",
            # `-core-` also inside the configured name or the base stack name: the other stacks are named after one core stack
            ("vams-core-core-us-east-1", "vams-waf-core-us-east-1", "vams-origin-verify-core-us-east-1", "vams-xregion-core-us-east-1-eu-west-1"): "vams-core-core-us-east-1",
            ("my-core-core-prod-us-east-1", "my-core-waf-prod-us-east-1"): "my-core-core-prod-us-east-1",
            ("vams-core-x-core-y-us-east-1", "vams-waf-x-core-y-us-east-1", "vams-waf-regional-x-core-y-us-east-1"): "vams-core-x-core-y-us-east-1",
            ("a-core-core-b", "a-core-waf-b", "a-core-xregion-b-eu-west-1"): "a-core-core-b",
            ("stack-b", "stack-a"): "stack-a",
        }
        for names, expected in cases.items():
            with self.subTest(names=names):
                self.assertEqual(deployment_stack(self.stacks_plan(*names)), expected)

    def test_a_plan_that_lists_more_than_one_core_stack_is_refused(self):
        cases = (
            ("vams-core-example-us-east-1", "vams-waf-example-us-east-1", "vams-core-aaa-us-east-1"),
            ("vams-core-example-us-east-1", "vams-core-other-us-east-1"),
            # a base stack name that ends another deployment's base stack name
            ("vams-core-team-prod-us-east-1", "vams-waf-team-prod-us-east-1", "vams-core-prod-us-east-1"),
            # a configured name that starts with another deployment's configured name
            ("vams-team-core-prod-us-east-1", "vams-team-waf-prod-us-east-1", "vams-core-prod-us-east-1"),
            ("vams-core-example-us-east-1", "vams-core-x-example-us-east-1"),
            # a cross-Region stack name has a Region after `<name>-xregion-<base>-`; one with nothing there is no such stack
            ("a-core-core-b", "a-core-waf-b", "a-core-xregion-b-"),
        )
        for names in cases:
            with self.subTest(names=names):
                with self.assertRaises(InputError) as raised:
                    deployment_stack(self.stacks_plan(*names))
                self.assertIn("more than one core stack", str(raised.exception))

    def test_the_core_stack_must_hold_the_plans_roles(self):
        def plan_of(names, role_stack):
            return dict(self.stacks_plan(*names), roles=[{"path": f"{role_stack}/A/Fn/ServiceRole"}])

        # Name `vams`, base `core-x`, with a WAF stack: the core stack holds the roles.
        legit = ("vams-core-core-x-us-east-1", "vams-waf-core-x-us-east-1")
        self.assertEqual(deployment_stack(plan_of(legit, "vams-core-core-x-us-east-1")), "vams-core-core-x-us-east-1")
        # The same two names as two deployments without WAF (name `vams-waf`, base `x`, and name `vams`, base `core-x`):
        # the roles are in `vams-waf-core-x-us-east-1`, so the other one is not taken as this deployment's core stack.
        with self.assertRaises(InputError) as raised:
            deployment_stack(plan_of(legit, "vams-waf-core-x-us-east-1"))
        self.assertIn("holds none of its roles", str(raised.exception))
        # One core stack listed, the roles in another stack: refused the same way.
        with self.assertRaises(InputError):
            deployment_stack(plan_of(("vams-core-example-us-east-1", "vams-waf-example-us-east-1"), "vams-waf-example-us-east-1"))

    def test_a_plan_whose_roles_are_in_a_stack_it_does_not_list_is_refused(self):
        _path, plan = self.make_plan()
        plan["generatedFrom"]["stacks"] = [{"name": "vams-core-other-us-east-1", "region": "us-east-1"}]
        with self.assertRaises(InputError) as raised:
            deployment_stack(plan)
        self.assertIn("vams-core-example-us-east-1", str(raised.exception))
        edited = self.write_plan(self.tmp / "edited.json", plan)
        code, out, _err = run_cli("validate", str(edited), "--offline", "--json")
        self.assertEqual(code, 2, out)
        approve_plan(edited)
        world = World()
        code, out, _err = self.apply_all(world, edited)
        self.assertEqual(code, 2, out)
        self.assertEqual(world.iam.written(), [])

    def test_validate_and_apply_refuse_a_plan_that_lists_another_core_stack(self):
        _path, plan = self.make_plan()
        plan["generatedFrom"]["stacks"].insert(0, {"name": "vams-core-aaa-us-east-1", "region": "us-east-1"})
        edited = self.write_plan(self.tmp / "edited.json", plan)
        code, out, _err = run_cli("validate", str(edited), "--offline", "--json")
        self.assertEqual(code, 2, out)
        approve_plan(edited)
        world = World()
        code, out, _err = self.apply_all(world, edited)
        self.assertEqual(code, 2, out)
        self.assertEqual(world.iam.written(), [])

    def test_a_role_of_another_deployment_with_the_same_prefix_is_refused(self):
        plan_path, plan = self.make_plan()
        world = World()
        self.assertEqual(self.apply_all(world, plan_path)[0], 0)
        other_path = approve_plan(self.write_plan(self.tmp / "other.json", other_deployment(plan)))
        world.iam.calls.clear()
        for extra in ((), ("--adopt",)):
            with self.subTest(extra):
                self.assertEqual(self.apply_all(world, other_path, *extra)[0], 4)
                self.assertEqual(world.iam.written(), [])


class FakeOracleTests(WritePathCase):
    def test_the_fake_does_not_use_the_tools_trust_guard(self):
        source = inspect.getsource(fakeaws)
        self.assertNotIn("vams_iam_roles", source)

    def test_the_golden_plans_send_no_trust_the_fakes_rule_refuses(self):
        for cell in CELLS:
            with self.subTest(cell):
                plan_path, plan = self.make_plan(cell)
                world = World(partition=plan["generatedFrom"]["partition"])
                self.assertEqual(self.apply_all(world, plan_path)[0], 0)
                self.assertTrue(world.iam.sent_trust)
                self.assert_no_trust_violation(world)

    def test_the_fakes_rule_refuses_what_the_guard_refuses(self):
        for label, doc in REFUSED_TRUSTS.items():
            with self.subTest(label):
                self.assertTrue(fakeaws.rule_violations(doc, ACCOUNT, "aws", set()), label)


if __name__ == "__main__":
    unittest.main()
