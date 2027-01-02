"""Per-role tags of pre-created roles (#1735): the run-time bucket access tags and vams:stackname that a synth lists
in the bundle sidecar, carried into the plan, set by `apply` on a new role and added to an existing one, exported and
compared by `diff`."""

from __future__ import annotations

import json
import unittest

from fakeaws import World
from helpers import GOLDEN, load, role, run_cli, write_bundle
from test_aws_commands import AwsCase
from vams_iam_roles.live import OWNER_TAG_KEY, deployment_stack

STACK = "vams-core-example-us-east-1"
READER = f"{STACK}/A/Reader/ServiceRole"
WRITER = f"{STACK}/A/Writer/ServiceRole"
OTHER = f"{STACK}/A/Other/ServiceRole"
READ = {"vams:assetBucketsRead": "true", "vams:stackname": STACK}
WRITE = {"vams:assetBucketsRead": "true", "vams:assetBucketsWrite": "true", "vams:stackname": STACK}


def sidecar(**over) -> dict:
    document = {
        "schemaVersion": 1,
        "vamsVersion": "2.7.0",
        "status": "complete",
        "mode": "discovery",
        "passedRoles": [],
        "roles": [
            {"path": READER, "status": "to-create", "mappedName": None, "tags": dict(READ)},
            {"path": WRITER, "status": "to-create", "mappedName": None, "tags": dict(WRITE)},
            {"path": OTHER, "status": "to-create", "mappedName": None},
        ],
    }
    document.update(over)
    return document


class PlanTagTests(AwsCase):
    def bundle(self, name: str, document: dict | None):
        directory = write_bundle(self.tmp / name, [role(READER), role(WRITER), role(OTHER)], {})
        if document is not None:
            (directory / "vams-iam-role-bundle.json").write_text(json.dumps(document))
        return directory

    def plan(self, directory, *extra):
        out = self.tmp / f"plan-{directory.name}.json"
        code, o, e = run_cli("plan", str(directory), "--out", str(out), *extra)
        return code, o + e, (json.loads(out.read_text()) if code == 0 else None), out

    def test_the_plan_carries_each_role_s_tags_from_the_sidecar(self):
        code, err, plan, _out = self.plan(self.bundle("b", sidecar()))
        self.assertEqual(code, 0, err)
        roles = {r["path"]: r for r in plan["roles"]}
        self.assertEqual(roles[READER]["tags"], READ)
        self.assertEqual(roles[WRITER]["tags"], WRITE)
        self.assertNotIn("tags", roles[OTHER])

    def test_a_partial_sidecar_still_gives_the_tags(self):
        code, err, plan, _out = self.plan(self.bundle("partial", sidecar(status="partial")))
        self.assertEqual(code, 0, err)
        self.assertEqual({r["path"]: r.get("tags") for r in plan["roles"]}[WRITER], WRITE)

    def test_without_a_sidecar_no_role_carries_tags(self):
        code, err, plan, _out = self.plan(self.bundle("none", None))
        self.assertEqual(code, 0, err)
        self.assertEqual([r["path"] for r in plan["roles"] if "tags" in r], [])

    def test_a_sidecar_that_lists_tags_and_cannot_be_used_is_refused(self):
        for label, document in {
            "other version": sidecar(vamsVersion="2.6.0"),
            "other schema": sidecar(schemaVersion=2),
        }.items():
            with self.subTest(label):
                code, err, _plan, _out = self.plan(self.bundle(label.replace(" ", "-"), document))
                self.assertEqual(code, 2, err)
                self.assertIn("lists the tags of pre-created roles but cannot be used", err)

    def test_an_add_on_run_time_bucket_tag_is_planned_with_the_core_tags(self):
        document = sidecar()
        document["roles"][0]["tags"] = {**READ, "vams:assetBucketsExample": "write"}
        code, err, plan, _out = self.plan(self.bundle("addon-tag", document))
        self.assertEqual(code, 0, err)
        tagged = next(r for r in plan["roles"] if r["path"] == document["roles"][0]["path"])
        self.assertEqual(tagged["tags"]["vams:assetBucketsExample"], "write")

    def test_a_vams_tag_outside_the_add_on_run_time_bucket_form_is_refused(self):
        for key in ("vams:other", "vams:assetBucketsexample", "vams:assetBuckets", "aws:assetBucketsExample"):
            with self.subTest(key=key):
                document = sidecar()
                document["roles"][0]["tags"] = {**READ, key: "write"}
                code, err, _plan, _out = self.plan(self.bundle("bad-addon-tag", document))
                self.assertEqual(code, 2, err)
                self.assertIn("carries a tag this tool does not set", err)

    def test_a_tag_the_tool_does_not_set_is_refused(self):
        document = sidecar()
        document["roles"][0]["tags"] = {**READ, "Owner": "someone"}
        code, err, _plan, _out = self.plan(self.bundle("unknown", document))
        self.assertEqual(code, 2, err)
        self.assertIn("carries a tag this tool does not set", err)

    def test_a_stack_tag_of_another_stack_is_refused(self):
        document = sidecar()
        document["roles"][1]["tags"] = {**WRITE, "vams:stackname": "vams-core-other-us-east-1"}
        code, err, _plan, _out = self.plan(self.bundle("other-stack", document))
        self.assertEqual(code, 2, err)
        self.assertIn("but the role is in stack", err)

    def test_a_vams_tag_cannot_be_a_plan_wide_option(self):
        code, err, _plan, _out = self.plan(self.bundle("opt", sidecar()), "--tag", "vams:assetBucketsWrite=true")
        self.assertNotEqual(code, 0, err)
        self.assertIn("set per role from the synth", err)

    def test_export_writes_the_role_s_tags_with_the_plan_s(self):
        code, err, plan, out = self.plan(self.bundle("exp", sidecar()), "--tag", "CostCenter=assets")
        self.assertEqual(code, 0, err)
        export_dir = self.tmp / "export"
        self.assertEqual(run_cli("export", str(out), "--out", str(export_dir))[0], 0)
        writer = next(r for r in plan["roles"] if r["path"] == WRITER)
        document = json.loads((export_dir / "roles" / f"{writer['name']}.json").read_text())
        self.assertEqual(
            {t["Key"]: t["Value"] for t in document["Tags"]},
            {"CostCenter": "assets", **WRITE},
        )

    def test_diff_reports_a_role_whose_tags_changed(self):
        _c, _e, old, _o = self.plan(self.bundle("old", sidecar()))
        document = sidecar()
        document["roles"][1]["tags"] = dict(READ)
        _c, _e, new, _o = self.plan(self.bundle("new", document))
        old_path, new_path = self.write_plan(self.tmp / "o.json", old), self.write_plan(self.tmp / "n.json", new)
        code, out, err = run_cli("diff", str(old_path), str(new_path), "--json")
        changed = {c["path"]: c["changes"] for c in json.loads(out)["changed"]}
        self.assertEqual(changed[WRITER]["tags"], {"added": [], "removed": ["vams:assetBucketsWrite=true"]}, err)


RUNTIME_CELL = "commercial-runtime-buckets"
ACCESS_TAGS = ("vams:assetBucketsRead", "vams:assetBucketsWrite", "vams:stackname")


class GoldenTagTests(unittest.TestCase):
    """The golden cell reduced from a real synth with app.assetBuckets.runtimeRegistration on and pre-created roles
    (discovery): its plan pins the tags the sidecar lists, role by role, and the switch-off cells pin that no role
    gets one. A run-time bucket's generated policy admits a role by exactly these tags
    (backend/tests/common/test_bucketAccessPolicyPrecreatedGolden.py checks the plan against the generator)."""

    @classmethod
    def setUpClass(cls):
        cls.plan = load(GOLDEN / RUNTIME_CELL / "expected" / "plan.json")
        cls.sidecar = load(GOLDEN / RUNTIME_CELL / "vams-iam-role-bundle.json")
        cls.roles = {r["path"]: r for r in cls.plan["roles"]}
        cls.stack = deployment_stack(cls.plan)

    def one(self, suffix: str) -> dict:
        found = [r for path, r in self.roles.items() if path.endswith(suffix)]
        self.assertEqual(len(found), 1, suffix)
        return found[0]

    def test_control_the_cell_is_a_complete_discovery_sidecar_of_its_synth(self):
        self.assertEqual((self.sidecar["schemaVersion"], self.sidecar["status"], self.sidecar["mode"]), (1, "complete", "discovery"))
        self.assertEqual(self.plan["generatedFrom"]["partition"], "aws")
        self.assertGreaterEqual(len([r for r in self.plan["roles"] if r.get("tags")]), 6)

    def test_the_plan_carries_the_sidecar_s_tags_on_the_same_roles_and_no_other(self):
        listed = {r["path"]: r["tags"] for r in self.sidecar["roles"] if "tags" in r}
        planned = {path: r["tags"] for path, r in self.roles.items() if "tags" in r}
        self.assertEqual(planned, listed)

    def test_each_tagged_role_carries_its_core_stack_and_the_read_tag(self):
        for path, r in self.roles.items():
            if "tags" not in r:
                continue
            with self.subTest(path):
                self.assertLessEqual(set(r["tags"]), set(ACCESS_TAGS))
                self.assertEqual(r["tags"]["vams:stackname"], self.stack)
                self.assertEqual(path.split("/", 1)[0], self.stack)
                self.assertEqual(r["tags"]["vams:assetBucketsRead"], "true")
                self.assertIn(r["tags"].get("vams:assetBucketsWrite"), (None, "true"))

    def test_pins_writers_readers_and_untagged_roles(self):
        for suffix in ("/createAsset/ServiceRole", "/bucketValidation/ServiceRole"):
            self.assertEqual(self.one(suffix)["tags"].get("vams:assetBucketsWrite"), "true", suffix)
        reader = self.one("/downloadAsset/ServiceRole")["tags"]
        self.assertEqual((reader.get("vams:assetBucketsRead"), reader.get("vams:assetBucketsWrite")), ("true", None))
        for suffix in ("/bucketValidationCanaryRole", "/runtimeBucketRules/ServiceRole", "/bucketService/ServiceRole"):
            self.assertNotIn("tags", self.one(suffix), suffix)

    def test_the_canary_trusts_the_validation_role_s_planned_arn_exactly(self):
        validation = self.one("/bucketValidation/ServiceRole")
        principals = [s["Principal"] for s in self.one("/bucketValidationCanaryRole")["trust"]["Statement"]]
        self.assertEqual(principals, [{"AWS": f"arn:aws:iam::{self.plan['generatedFrom']['account']}:role/{validation['name']}"}])

    def test_the_switch_off_cells_carry_no_tag(self):
        for cell in ("commercial", "commercial-all-pipelines", "govcloud", "eusovereign"):
            with self.subTest(cell):
                plan = load(GOLDEN / cell / "expected" / "plan.json")
                self.assertTrue(plan["roles"])
                self.assertEqual([r["path"] for r in plan["roles"] if "tags" in r], [])


class ApplyTagTests(AwsCase):
    """`apply` on the commercial golden plan with the access tags added to two roles, as a synth with the switch on lists
    them."""

    def tagged_plan(self, tags: bool = True):
        plan_path, plan = self.make_plan()
        self.reader, self.writer = plan["roles"][0], plan["roles"][1]
        core = self.writer["path"].split("/", 1)[0]
        self.assertEqual(self.reader["path"].split("/", 1)[0], core)
        self.assertEqual(core, deployment_stack(plan))
        if tags:
            self.reader["tags"] = {"vams:assetBucketsRead": "true", "vams:stackname": core}
            self.writer["tags"] = {"vams:assetBucketsRead": "true", "vams:assetBucketsWrite": "true", "vams:stackname": core}
        self.write_plan(plan_path, plan)
        self.core = core
        return plan_path

    def test_a_new_role_is_created_with_its_tags_and_a_second_apply_changes_nothing(self):
        world = World()
        plan_path = self.tagged_plan()
        code, out, err = self.apply_all(world, plan_path)
        self.assertEqual(code, 0, out + err)
        tags = world.iam.roles[self.writer["name"]]["tags"]
        self.assertEqual(tags["vams:assetBucketsWrite"], "true")
        self.assertEqual(tags["vams:stackname"], self.core)
        self.assertIn(OWNER_TAG_KEY, tags)
        self.assertNotIn("vams:assetBucketsWrite", world.iam.roles[self.reader["name"]]["tags"])
        third = json.loads(plan_path.read_text())["roles"][2]["name"]
        self.assertNotIn("vams:assetBucketsRead", world.iam.roles[third]["tags"])
        code, out, err = self.apply_all(world, plan_path)
        self.assertEqual(code, 0, out + err)
        self.assertEqual(json.loads(out)["counts"].get("tag", 0), 0, out)

    def test_an_existing_role_gets_the_tags_once(self):
        world = World()
        untagged = self.tagged_plan(tags=False)
        self.assertEqual(self.apply_all(world, untagged)[0], 0)
        self.assertNotIn("vams:assetBucketsRead", world.iam.roles[self.writer["name"]]["tags"])
        plan_path = self.tagged_plan()
        code, out, err = self.apply_all(world, plan_path)
        self.assertEqual(code, 0, out + err)
        result = json.loads(out)
        self.assertEqual(result["counts"].get("tag"), 5, out)  # 2 on the reader, 3 on the writer
        self.assertEqual(world.iam.roles[self.writer["name"]]["tags"]["vams:assetBucketsWrite"], "true")
        code, out, err = self.apply_all(world, plan_path)
        self.assertEqual(json.loads(out)["counts"].get("tag", 0), 0, out)

    def test_a_tag_the_synth_does_not_set_is_refused_before_any_write(self):
        world = World()
        plan_path = self.tagged_plan()
        plan = json.loads(plan_path.read_text())
        plan["roles"][0]["tags"]["Owner"] = "someone"
        self.write_plan(plan_path, plan)
        code, out, err = self.apply_all(world, plan_path)
        self.assertEqual(code, 2, out + err)
        self.assertEqual(world.iam.written(), [])


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
