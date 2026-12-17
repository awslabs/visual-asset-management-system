"""Fixes from the live proof (issue #2615): managed policy allow rule, passed roles of a discovery plan, offline document syntax, resume, trust pair."""

from __future__ import annotations

import json
import re
from pathlib import Path

from fakeaws import FakeError, World
from helpers import ACCOUNT, CELLS, GOLDEN, role, run_cli, write_bundle
from test_aws_commands import AwsCase
from vams_iam_roles.manifest import file_sha256
from vams_iam_roles.permissions import ALLOWED_AWS_MANAGED, managed_policy_problem
from vams_iam_roles.iamsyntax import identity_document_problems, trust_document_problems

XRAY = "arn:aws:iam::aws:policy/AWSXrayWriteOnlyAccess"
INFRA_LIB = Path(__file__).resolve().parents[3] / "infra" / "lib"
STACK = "vams-core-example-us-east-1"


def passrole(resource="arn:(PARTITION):iam::111111111111:role"):
    return {"Effect": "Allow", "Action": "iam:PassRole", "Resource": resource}


class ManagedPolicyRuleTests(AwsCase):
    def attach(self, arn: str):
        plan_path, plan = self.make_plan()
        plan["roles"][0]["managedPolicyArns"] = sorted(plan["roles"][0]["managedPolicyArns"] + [arn])
        self.write_plan(plan_path, plan)
        return plan_path, plan

    def test_every_managed_policy_of_the_golden_bundles_is_accepted(self):
        for cell in CELLS:
            plan_path = self.tmp / f"{cell}.json"
            self.assertEqual(run_cli("plan", str(GOLDEN / cell), "--out", str(plan_path))[0], 0)
            plan = json.loads(plan_path.read_text())
            partition = plan["generatedFrom"]["partition"]
            for entry in plan["roles"]:
                for arn in entry["managedPolicyArns"]:
                    self.assertIsNone(managed_policy_problem(arn, ACCOUNT, partition), arn)

    def test_the_allow_table_covers_every_aws_managed_policy_the_constructs_attach(self):
        if not INFRA_LIB.is_dir():
            self.skipTest("the infra sources are not beside the tool (a standalone checkout)")
        attached = set()
        for path in INFRA_LIB.rglob("*.ts"):
            attached |= set(re.findall(r"fromAwsManagedPolicyName\(\s*[\"']([^\"']+)[\"']", path.read_text(encoding="utf-8")))
        outside = {name for name in attached if not name.startswith("service-role/")}
        self.assertTrue(outside, "the scan found no managed policy: the pattern is stale")
        self.assertEqual(outside - set(ALLOWED_AWS_MANAGED), set(), "a construct attaches an AWS-managed policy the tool would refuse")
        for name in ALLOWED_AWS_MANAGED:
            self.assertIsNone(managed_policy_problem(f"arn:aws:iam::aws:policy/{name}", ACCOUNT, "aws"))

    def test_the_table_has_the_documented_size(self):
        self.assertEqual(len(ALLOWED_AWS_MANAGED), 8)

    def test_an_unedited_plan_that_attaches_the_x_ray_policy_is_approved(self):
        plan_path, _plan = self.attach(XRAY)
        code, out, err = run_cli("validate", str(plan_path), "--offline", "--approve", "--json")
        self.assertEqual(code, 0, out + err)
        self.assertTrue(json.loads(out)["approved"])

    def test_a_policy_outside_the_list_is_refused_naming_the_role_the_arn_and_the_flag(self):
        arn = "arn:aws:iam::aws:policy/AmazonS3ReadOnlyAccess"
        plan_path, plan = self.attach(arn)
        code, out, err = run_cli("validate", str(plan_path), "--offline", "--approve", "--json")
        self.assertEqual(code, 4, out + err)
        text = out + err
        self.assertIn(arn, text)
        self.assertIn(plan["roles"][0]["name"], text)
        self.assertIn("--allow-managed-policy", text)

    def test_the_flag_records_the_exception_in_the_plan_and_the_manifest_and_apply_accepts_it(self):
        arn = "arn:aws:iam::aws:policy/AmazonS3ReadOnlyAccess"
        plan_path, plan = self.attach(arn)
        code, out, err = run_cli("validate", str(plan_path), "--offline", "--approve", "--allow-managed-policy", arn, "--json")
        self.assertEqual(code, 0, out + err)
        recorded = json.loads(plan_path.read_text())
        self.assertEqual(recorded["allowedManagedPolicies"], [arn])
        manifest = json.loads(plan_path.with_name(plan_path.stem + ".manifest.json").read_text())
        self.assertEqual((manifest["allowedManagedPolicies"], manifest["planSha256"]), ([arn], file_sha256(plan_path)))
        world = World()
        code, out, err = self.aws(world, "apply", str(plan_path), "--apply", "--json")
        self.assertEqual(code, 0, out + err)
        self.assertIn(arn, world.iam.roles[plan["roles"][0]["name"]]["attached"])

    def test_the_exception_does_not_survive_an_edit_of_the_plan(self):
        arn = "arn:aws:iam::aws:policy/AmazonS3ReadOnlyAccess"
        plan_path, _plan = self.attach(arn)
        run_cli("validate", str(plan_path), "--offline", "--approve", "--allow-managed-policy", arn)
        recorded = json.loads(plan_path.read_text())
        recorded["roles"][1]["managedPolicyArns"] = sorted(recorded["roles"][1]["managedPolicyArns"] + ["arn:aws:iam::aws:policy/AmazonSQSReadOnlyAccess"])
        self.write_plan(plan_path, recorded)
        code, out, err = self.aws(World(), "apply", str(plan_path), "--apply", "--json")
        self.assertEqual(code, 4, out + err)
        self.assertIn("differs from its manifest", out + err)

    def test_the_flag_refuses_administrator_equivalent_policies_and_a_plan_that_lists_one(self):
        for name in ("AdministratorAccess", "PowerUserAccess", "IAMFullAccess", "AWSOrganizationsFullAccess", "AdministratorAccess-Amplify"):
            arn = f"arn:aws:iam::aws:policy/{name}"
            plan_path, plan = self.attach(arn)
            code, out, err = run_cli("validate", str(plan_path), "--offline", "--approve", "--allow-managed-policy", arn, "--json")
            self.assertEqual(code, 1, (name, out, err))
            plan["allowedManagedPolicies"] = [arn]  # a hand-edited list does not help either
            self.write_plan(plan_path, plan)
            code, out, err = run_cli("validate", str(plan_path), "--offline", "--approve", "--json")
            self.assertEqual(code, 4, (name, out, err))

    def test_the_flag_needs_approve_and_an_attached_aws_managed_arn(self):
        arn = "arn:aws:iam::aws:policy/AmazonS3ReadOnlyAccess"
        plan_path, _plan = self.attach(arn)
        self.assertEqual(run_cli("validate", str(plan_path), "--offline", "--allow-managed-policy", arn)[0], 1)
        self.assertEqual(run_cli("validate", str(plan_path), "--offline", "--approve", "--allow-managed-policy", "arn:aws:iam::aws:policy/AmazonSQSReadOnlyAccess")[0], 1)
        self.assertEqual(run_cli("validate", str(plan_path), "--offline", "--approve", "--allow-managed-policy", "arn:aws:iam::111111111111:policy/mine")[0], 1)


class PassedRoleTests(AwsCase):
    PASSER = f"{STACK}/A/Svc/ServiceRole"
    PASSED = f"{STACK}/A/PassedRole"

    def bundle(self, name: str, sidecar: dict | None = None):
        roles = [role(self.PASSER, [passrole()]), role(self.PASSED, [])]
        directory = write_bundle(self.tmp / name, roles, {})
        if sidecar is not None:
            (directory / "vams-iam-role-bundle.json").write_text(json.dumps(sidecar))
        return directory

    def sidecar(self, **over):
        document = {
            "schemaVersion": 1,
            "vamsVersion": "2.7.0",
            "status": "complete",
            "mode": "discovery",
            "passedRoles": [{"passedBy": self.PASSER, "statementIndex": 0, "passedRolePath": self.PASSED, "mappedName": None}],
        }
        document.update(over)
        return document

    def plan(self, directory, *extra):
        out = self.tmp / "plan.json"
        code, _o, err = run_cli("plan", str(directory), "--out", str(out), *extra)
        err = _o + err
        self.assertEqual(code, 0, err)
        return json.loads(out.read_text()), out, err

    def roles_by_path(self, plan):
        return {r["path"]: r for r in plan["roles"]}

    def test_the_sidecar_names_the_passed_role_with_the_planned_name(self):
        plan, _out, _err = self.plan(self.bundle("b", self.sidecar()))
        roles = self.roles_by_path(plan)
        passer, passed = roles[self.PASSER], roles[self.PASSED]
        self.assertEqual(passer["statements"][0]["Resource"], f"arn:aws:iam::{ACCOUNT}:role/{passed['name']}")
        self.assertNotIn("pending", passer)
        self.assertEqual(identity_document_problems(next(iter(passer["inline"].values())), "aws"), [])

    def test_without_a_usable_sidecar_the_statement_is_pending_and_not_in_the_policy(self):
        variants = {
            "absent": None,
            "other version": self.sidecar(vamsVersion="2.6.0"),
            "other schema": self.sidecar(schemaVersion=2),
            "partial": self.sidecar(status="partial"),
            "not named": self.sidecar(passedRoles=[{"passedBy": self.PASSER, "statementIndex": 0, "passedRolePath": None}]),
            "unknown role": self.sidecar(passedRoles=[{"passedBy": self.PASSER, "statementIndex": 0, "passedRolePath": f"{STACK}/A/Other"}]),
        }
        for label, sidecar in variants.items():
            with self.subTest(label):
                plan, _out, err = self.plan(self.bundle(f"b-{label.replace(' ', '-')}", sidecar))
                passer = self.roles_by_path(plan)[self.PASSER]
                self.assertEqual(passer["statements"], [])
                self.assertEqual(passer["inline"], {})
                self.assertEqual([p["reason"] for p in passer["pending"]], ["needs-mapped-report"])
                self.assertIn("needs-mapped-report", [f["kind"] for f in passer["findings"]])
                self.assertIn("mapped report", err)

    def test_one_pending_resource_does_not_hold_back_the_others_of_its_statement(self):
        stmt = {"Effect": "Allow", "Action": "iam:PassRole", "Resource": ["arn:(PARTITION):iam::111111111111:role", f"arn:(PARTITION):iam::111111111111:role/fixed-role"]}
        directory = write_bundle(self.tmp / "m", [role(self.PASSER, [stmt])], {})
        plan, _out, _err = self.plan(directory)
        passer = plan["roles"][0]
        self.assertEqual(passer["statements"][0]["Resource"], f"arn:aws:iam::{ACCOUNT}:role/fixed-role")
        self.assertEqual(passer["pending"][0]["statement"]["Resource"], [f"arn:aws:iam::{ACCOUNT}:role"])

    def test_validate_approves_a_discovery_plan_with_pending_statements_and_says_what_waits(self):
        plan, out, _err = self.plan(self.bundle("b"))
        code, stdout, err = run_cli("validate", str(out), "--offline", "--approve", "--json")
        self.assertEqual(code, 0, stdout + err)
        result = json.loads(stdout)
        self.assertEqual(result["pendingStatements"], [{"role": self.roles_by_path(plan)[self.PASSER]["name"], "index": 0, "reason": "needs-mapped-report"}])
        self.assertTrue(any("mapped report" in n for n in result["notes"]))
        code, stdout, err = self.aws(World(), "apply", str(out), "--json")
        self.assertEqual(code, 0, stdout + err)
        self.assertTrue(any("mapped report" in n for n in json.loads(stdout)["notes"]))

    def test_a_mapped_report_plan_is_unchanged_by_the_pending_logic(self):
        stmt = passrole("arn:(PARTITION):iam::111111111111:role/example-passed")
        directory = write_bundle(self.tmp / "mapped", [role(self.PASSER, [stmt], name="example-passer"), role(self.PASSED, [], name="example-passed")], {})
        plan, _out, _err = self.plan(directory, "--mapped-report")
        passer = self.roles_by_path(plan)[self.PASSER]
        self.assertNotIn("pending", passer)
        self.assertEqual(passer["statements"][0]["Resource"], f"arn:aws:iam::{ACCOUNT}:role/example-passed")


class SyntaxCheckTests(AwsCase):
    def plan_with_nameless(self):
        plan_path, plan = self.make_plan()
        target = next(r for r in plan["roles"] if r["inline"])
        policy_name = sorted(target["inline"])[0]
        target["inline"][policy_name]["Statement"].append(passrole(f"arn:aws:iam::{ACCOUNT}:role"))
        self.write_plan(plan_path, plan)
        return plan_path, target, policy_name

    def test_validate_refuses_a_nameless_role_arn_offline_naming_the_role(self):
        plan_path, target, _policy = self.plan_with_nameless()
        code, out, err = run_cli("validate", str(plan_path), "--offline", "--json")
        self.assertEqual(code, 4, out + err)
        self.assertIn(target["name"], out + err)
        self.assertIn("role/<name>", out + err)

    def test_apply_refuses_before_the_first_write(self):
        plan_path, target, _policy = self.plan_with_nameless()
        world = World()
        code, out, err = self.apply_all(world, plan_path)
        self.assertEqual(code, 4, out + err)
        self.assertIn(target["name"], out + err)
        self.assertEqual(world.iam.written(), [])
        self.assertEqual(world.iam.roles, {})

    def test_the_golden_plans_pass_the_syntax_check(self):
        for cell in CELLS:
            plan_path = self.tmp / f"{cell}.json"
            run_cli("plan", str(GOLDEN / cell), "--out", str(plan_path))
            code, out, err = run_cli("validate", str(plan_path), "--offline", "--json")
            self.assertEqual(code, 0, (cell, out, err))

    def test_the_rules(self):
        good = {"Version": "2012-10-17", "Statement": [{"Effect": "Allow", "Action": ["s3:GetObject", "logs:*"], "Resource": ["arn:aws:s3:::bucket/*", "*", "arn:aws:iam::111111111111:role/x"]}]}
        self.assertEqual(identity_document_problems(good, "aws"), [])
        cases = {
            "version": {"Version": "2020-01-01", "Statement": good["Statement"]},
            "effect": {"Statement": [{"Effect": "allow", "Action": "s3:Get*", "Resource": "*"}]},
            "action name": {"Statement": [{"Effect": "Allow", "Action": "GetObject", "Resource": "*"}]},
            "both action elements": {"Statement": [{"Effect": "Allow", "Action": "s3:Get*", "NotAction": "s3:Put*", "Resource": "*"}]},
            "no resource": {"Statement": [{"Effect": "Allow", "Action": "s3:Get*"}]},
            "other partition": {"Statement": [{"Effect": "Allow", "Action": "s3:Get*", "Resource": "arn:aws-us-gov:s3:::b"}]},
            "not an arn": {"Statement": [{"Effect": "Allow", "Action": "s3:Get*", "Resource": "bucket"}]},
            "nameless role": {"Statement": [{"Effect": "Allow", "Action": "iam:PassRole", "Resource": "arn:aws:iam::111111111111:role"}]},
            "duplicate sid": {"Statement": [{"Sid": "A", "Effect": "Allow", "Action": "s3:Get*", "Resource": "*"}, {"Sid": "A", "Effect": "Allow", "Action": "s3:Get*", "Resource": "*"}]},
            "no statement": {"Statement": []},
        }
        for label, doc in cases.items():
            with self.subTest(label):
                self.assertTrue(identity_document_problems(doc, "aws"), label)
        self.assertEqual(trust_document_problems({"Version": "2012-10-17", "Statement": [{"Effect": "Allow", "Action": "sts:AssumeRole", "Principal": {"Service": "lambda.amazonaws.com"}}]}), [])
        self.assertTrue(trust_document_problems({"Statement": [{"Effect": "Allow", "Action": "sts:AssumeRole", "Principal": {"Service": "x"}, "Resource": "*"}]}))
        self.assertTrue(trust_document_problems({"Statement": [{"Effect": "Allow", "Action": "s3:GetObject", "Principal": {"Service": "x"}}]}))


class ResumeTests(AwsCase):
    def test_a_failure_in_the_middle_is_resumable_and_the_message_says_so(self):
        plan_path, plan = self.make_plan()
        world = World()
        original = world.iam.put_role_policy
        calls = {"n": 0}

        def failing(RoleName, PolicyName, PolicyDocument):
            calls["n"] += 1
            if calls["n"] == 3:
                raise FakeError("MalformedPolicyDocument", "PutRolePolicy")
            return original(RoleName, PolicyName, PolicyDocument)

        world.iam.put_role_policy = failing
        code, out, err = self.apply_all(world, plan_path)
        self.assertEqual(code, 6, out + err)
        message = json.loads(out)["error"]["message"]
        self.assertIn("run the same command again", message)
        self.assertIn("resumes", message)
        self.assertGreater(len(world.iam.roles), 0)
        world.iam.put_role_policy = original
        code, out, err = self.apply_all(world, plan_path)
        self.assertEqual(code, 0, out + err)
        self.assertEqual(len(world.iam.roles), len(plan["roles"]))
        code, out, _err = self.apply_all(world, plan_path)
        self.assertEqual(json.loads(out)["changes"], [])
