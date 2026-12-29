"""A role whose trust names another VAMS role (#1735): the bucket validation canary trusts the validation function's
role. In a discovery report the trusted role has no name yet, so its ARN is `arn:<partition>:iam::<account>:role`. The
sidecar's `trustedRoles` names the trusted role and the plan writes that role's planned name into the trust; without the
entry the trust guard refuses the nameless principal, as before."""

from __future__ import annotations

import json

from helpers import ACCOUNT, role, run_cli, write_bundle
from test_aws_commands import AwsCase

STACK = "vams-core-example-us-east-1"
VALIDATION = f"{STACK}/A/bucketValidation/ServiceRole"
CANARY = f"{STACK}/A/bucketValidationCanaryRole"
NAMELESS = f"arn:aws:iam::{ACCOUNT}:role"


def canary_trust(principal=NAMELESS) -> list:
    return [{"Action": "sts:AssumeRole", "Effect": "Allow", "Principal": {"AWS": principal}}]


def sidecar(**over) -> dict:
    document = {
        "schemaVersion": 1,
        "vamsVersion": "2.7.0",
        "status": "complete",
        "mode": "discovery",
        "passedRoles": [],
        "roles": [
            {"path": CANARY, "status": "to-create", "mappedName": None},
            {"path": VALIDATION, "status": "to-create", "mappedName": None},
        ],
        "trustedRoles": [{"trustingRolePath": CANARY, "trustedRolePath": VALIDATION, "mappedName": None}],
    }
    document.update(over)
    return document


class TrustedRoleTests(AwsCase):
    def bundle(self, name: str, document: dict | None, principal: str = NAMELESS):
        directory = write_bundle(self.tmp / name, [role(CANARY, trust=canary_trust(principal)), role(VALIDATION)], {})
        if document is not None:
            (directory / "vams-iam-role-bundle.json").write_text(json.dumps(document))
        return directory

    def plan(self, directory):
        out = self.tmp / f"plan-{directory.name}.json"
        code, o, e = run_cli("plan", str(directory), "--out", str(out))
        return code, o + e, (json.loads(out.read_text()) if code == 0 else None)

    def test_the_canary_trust_names_the_validation_role_s_planned_name(self):
        code, err, plan = self.plan(self.bundle("named", sidecar()))
        self.assertEqual(code, 0, err)
        roles = {r["path"]: r for r in plan["roles"]}
        principal = roles[CANARY]["trust"]["Statement"][0]["Principal"]["AWS"]
        self.assertEqual(principal, f"arn:aws:iam::{ACCOUNT}:role/{roles[VALIDATION]['name']}")

    def test_without_the_entry_the_trust_guard_refuses_the_nameless_principal(self):
        for label, document in {"no sidecar": None, "no entry": sidecar(trustedRoles=[])}.items():
            with self.subTest(label):
                code, err, _plan = self.plan(self.bundle(label.replace(" ", "-"), document))
                self.assertEqual(code, 5, err)
                self.assertIn(CANARY, err)

    def test_a_partial_sidecar_is_not_used_for_the_trust(self):
        code, err, _plan = self.plan(self.bundle("partial", sidecar(status="partial")))
        self.assertEqual(code, 5, err)

    def test_an_entry_naming_a_role_the_plan_does_not_create_is_left_to_the_guard(self):
        document = sidecar(trustedRoles=[{"trustingRolePath": CANARY, "trustedRolePath": f"{STACK}/A/Gone/ServiceRole", "mappedName": None}])
        code, err, _plan = self.plan(self.bundle("gone", document))
        self.assertEqual(code, 5, err)

    def test_the_report_s_intrinsic_form_is_named_too(self):
        # A real discovery report writes the principal as a Join with the partition reference.
        joined = {"Fn::Join": ["", ["arn:", {"Ref": "AWS::Partition"}, f":iam::{ACCOUNT}:role"]]}
        code, err, plan = self.plan(self.bundle("joined", sidecar(), principal=joined))
        self.assertEqual(code, 0, err)
        roles = {r["path"]: r for r in plan["roles"]}
        self.assertEqual(roles[CANARY]["trust"]["Statement"][0]["Principal"]["AWS"],
                         f"arn:aws:iam::{ACCOUNT}:role/{roles[VALIDATION]['name']}")

    def test_a_named_principal_is_kept(self):
        # [control] a trust that already names a role of the account is not rewritten.
        named = f"arn:aws:iam::{ACCOUNT}:role/existing-validation-role"
        code, err, plan = self.plan(self.bundle("kept", sidecar(), principal=named))
        self.assertEqual(code, 0, err)
        canary = next(r for r in plan["roles"] if r["path"] == CANARY)
        self.assertEqual(canary["trust"]["Statement"][0]["Principal"]["AWS"], named)
