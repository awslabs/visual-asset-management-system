"""`export`, the export directory as an input, roles-applied.json, and the commands run without any cdk.out."""

from __future__ import annotations

import hashlib
import json
import shutil

from fakeaws import World
from helpers import run_cli
from test_aws_commands import AwsCase
from vams_iam_roles.manifest import file_sha256


def tree(directory) -> dict:
    return {str(p.relative_to(directory)): p.read_bytes() for p in sorted(directory.rglob("*")) if p.is_file()}


class ExportTests(AwsCase):
    def export(self, plan_path, name: str = "export"):
        out = self.tmp / name
        code, stdout, stderr = run_cli("export", str(plan_path), "--out", str(out), "--json")
        return code, out, stdout, stderr

    def test_writes_one_plain_file_per_role_an_index_and_the_plan_files_unchanged(self):
        plan_path, plan = self.make_plan()
        code, out, stdout, _err = self.export(plan_path)
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(stdout)["roles"], len(plan["roles"]))
        for name in ("plan.json", "plan.manifest.json", "plan.mapping.json", "plan.review.md"):
            source = plan_path.with_name(plan_path.name[:-5] + name[4:])
            self.assertEqual((out / name).read_bytes(), source.read_bytes())
        index = json.loads((out / "index.json").read_text())
        self.assertEqual(index["planSha256"], file_sha256(plan_path))
        self.assertEqual(len(index["roles"]), len(plan["roles"]))
        for entry in index["roles"]:
            data = (out / entry["file"]).read_bytes()
            self.assertEqual(hashlib.sha256(data).hexdigest(), entry["sha256"])
            doc = json.loads(data)
            self.assertEqual(set(doc) - {"PermissionsBoundary"}, {"RoleName", "Path", "AssumeRolePolicyDocument", "ManagedPolicyArns", "InlinePolicies", "CustomerManagedPolicies", "Tags"})
            self.assertEqual(doc["Path"], "/")
        self.assertNotIn("findings", (out / "roles" / f"{plan['roles'][0]['name']}.json").read_text())

    def test_options_reach_the_role_files(self):
        plan_path, _plan = self.make_plan("commercial", "--tag", "team=iam", "--permissions-boundary", "arn:aws:iam::111111111111:policy/boundary")
        code, out, _o, _e = self.export(plan_path)
        self.assertEqual(code, 0)
        doc = json.loads(next((out / "roles").iterdir()).read_text())
        self.assertEqual(doc["Tags"], [{"Key": "team", "Value": "iam"}])
        self.assertEqual(doc["PermissionsBoundary"], "arn:aws:iam::111111111111:policy/boundary")

    def test_a_rerun_is_idempotent_and_drops_a_role_the_plan_no_longer_holds(self):
        plan_path, plan = self.make_plan()
        _code, out, _o, _e = self.export(plan_path)
        first = tree(out)
        self.assertEqual(self.export(plan_path)[0], 0)
        self.assertEqual(tree(out), first)
        (out / "roles" / "vams-pcr-old.json").write_text("{}")  # not in the index: not ours, left alone
        smaller = json.loads(json.dumps(plan))
        dropped = smaller["roles"].pop()
        other = self.tmp / "smaller.json"
        self.write_plan(other, smaller)
        shutil.copy(plan_path.with_name(plan_path.name[:-5] + ".manifest.json"), other.with_name("smaller.manifest.json"))
        manifest = json.loads(other.with_name("smaller.manifest.json").read_text())
        manifest["planSha256"] = file_sha256(other)
        other.with_name("smaller.manifest.json").write_text(json.dumps(manifest))
        self.assertEqual(run_cli("export", str(other), "--out", str(out))[0], 0)
        self.assertFalse((out / "roles" / f"{dropped['name']}.json").exists())

    def test_the_same_plan_exports_the_same_bytes_in_two_places(self):
        plan_path, _plan = self.make_plan()
        _c, one, _o, _e = self.export(plan_path, "one")
        _c, two, _o, _e = self.export(plan_path, "two")
        self.assertEqual(tree(one), tree(two))

    def test_refuses_a_plan_that_differs_from_its_manifest_and_writes_nothing(self):
        plan_path, plan = self.make_plan()
        plan["options"]["tags"] = {"x": "y"}
        self.write_plan(plan_path, plan)
        code, out, _o, err = self.export(plan_path)
        self.assertEqual(code, 4)
        self.assertFalse(out.exists())

    def test_validates_every_document_before_the_first_file_is_written(self):
        plan_path, plan = self.make_plan()
        plan["roles"][-1]["trust"] = {"Version": "2012-10-17", "Statement": [{"Effect": "Allow", "Action": "sts:AssumeRole", "Principal": {"AWS": "*"}}]}
        self.write_plan(plan_path, plan)
        manifest_path = plan_path.with_name(plan_path.name[:-5] + ".manifest.json")
        manifest = json.loads(manifest_path.read_text())
        manifest["planSha256"] = file_sha256(plan_path)
        manifest_path.write_text(json.dumps(manifest))
        code, out, _o, _e = self.export(plan_path)
        self.assertNotEqual(code, 0)
        self.assertFalse(out.exists())

    def test_a_directory_that_is_not_an_export_is_not_overwritten(self):
        plan_path, _plan = self.make_plan()
        target = self.tmp / "other"
        target.mkdir()
        (target / "notes.txt").write_text("keep")
        code, _out, _o, _e = self.export(plan_path, "other")
        self.assertEqual(code, 1)
        self.assertEqual((target / "notes.txt").read_text(), "keep")

    def test_the_output_carries_no_credential(self):
        plan_path, _plan = self.make_plan()
        _c, out, stdout, _e = self.export(plan_path)
        for text in list(tree(out).values()) + [stdout.encode()]:
            self.assertNotIn(b"AKIA", text)
            self.assertNotIn(b"SecretAccessKey", text)


class ExportDirectoryInputTests(AwsCase):
    def setUp(self) -> None:
        super().setUp()
        self.plan_path, self.plan = self.make_plan()
        self.out = self.tmp / "export"
        self.assertEqual(run_cli("export", str(self.plan_path), "--out", str(self.out))[0], 0)

    def test_every_plan_command_gives_the_same_result_from_the_directory_as_from_plan_json(self):
        for argument in (self.out, self.out / "plan.json"):
            world_a, world_b = World(), World()
            file_input = self.aws(world_a, "apply", str(self.out / "plan.json"), "--json")
            dir_input = self.aws(world_b, "apply", str(argument), "--json")
            self.assertEqual(file_input[:2], dir_input[:2])
        code_a, out_a, _ = run_cli("validate", str(self.plan_path), "--offline", "--json")
        code_b, out_b, _ = run_cli("validate", str(self.out), "--offline", "--json")
        self.assertEqual((code_a, out_a), (code_b, out_b))
        code_a, out_a, _ = run_cli("diff", str(self.plan_path), str(self.plan_path), "--json")
        code_b, out_b, _ = run_cli("diff", str(self.out), str(self.out), "--json")
        self.assertEqual((code_a, out_a), (code_b, out_b))
        world = World()
        self.assertEqual(self.apply_all(world, self.out / "plan.json")[0], 0)
        self.assertEqual(self.aws(world, "audit", str(self.out), "--json")[0], 0)
        self.assertEqual(self.aws(world, "audit", str(self.plan_path), "--json")[0], 0)

    def test_a_hand_edited_plan_json_is_refused_by_every_command(self):
        edited = json.loads((self.out / "plan.json").read_text())
        edited["options"]["tags"] = {"x": "y"}
        self.write_plan(self.out / "plan.json", edited)
        for args in (("validate", "--offline"), ("apply",), ("audit",), ("finalize", "--out", str(self.tmp / "f.json")), ("narrow",), ("export", "--out", str(self.tmp / "e2"))):
            code, _o, _e = self.aws(World(), args[0], str(self.out), *args[1:])
            self.assertEqual(code, 4, args)
        self.assertEqual(run_cli("diff", str(self.out), str(self.plan_path))[0], 4)

    def test_a_hand_edited_per_role_file_is_refused(self):
        target = next((self.out / "roles").iterdir())
        doc = json.loads(target.read_text())
        doc["ManagedPolicyArns"].append("arn:aws:iam::aws:policy/AdministratorAccess")
        target.write_text(json.dumps(doc))
        code, _o, err = self.aws(World(), "apply", str(self.out), "--apply")
        self.assertEqual(code, 4)
        self.assertIn("edited", err)

    def test_an_edited_index_or_an_extra_role_file_is_refused(self):
        index = json.loads((self.out / "index.json").read_text())
        index["roles"][0]["sha256"] = "0" * 64
        (self.out / "index.json").write_text(json.dumps(index))
        self.assertEqual(run_cli("validate", str(self.out), "--offline")[0], 4)
        run_cli("export", str(self.plan_path), "--out", str(self.out))
        (self.out / "roles" / "extra.json").write_text("{}")
        self.assertEqual(run_cli("validate", str(self.out), "--offline")[0], 4)

    def test_a_directory_that_is_not_an_export_is_an_input_error(self):
        empty = self.tmp / "empty"
        empty.mkdir()
        self.assertEqual(run_cli("validate", str(empty), "--offline")[0], 2)

    def test_approve_and_allow_managed_policy_need_the_plan_file(self):
        self.assertEqual(run_cli("validate", str(self.out), "--offline", "--approve")[0], 1)

    def test_per_role_files_are_not_an_import_source(self):
        role_file = next((self.out / "roles").iterdir())
        code, _o, _e = run_cli("validate", str(role_file), "--offline")
        self.assertEqual(code, 2)


class OnlyThePlanFilesTests(AwsCase):
    """The IT team holds plan.json and its manifest, no cdk.out anywhere."""

    def test_validate_apply_audit_and_export_run_from_two_files(self):
        plan_path, _plan = self.make_plan()
        lonely = self.tmp / "it-team"
        lonely.mkdir()
        shutil.copy(plan_path, lonely / "plan.json")
        shutil.copy(plan_path.with_name(plan_path.name[:-5] + ".manifest.json"), lonely / "plan.manifest.json")
        self.assertEqual(sorted(p.name for p in lonely.iterdir()), ["plan.json", "plan.manifest.json"])
        plan_file = str(lonely / "plan.json")
        self.assertEqual(run_cli("validate", plan_file, "--offline")[0], 0)
        world = World()
        code, out, _e = self.aws(world, "apply", plan_file, "--json")
        self.assertEqual((code, json.loads(out)["mode"]), (0, "dry-run"))
        self.assertEqual(world.iam.written(), [])
        self.assertEqual(self.aws(world, "apply", plan_file, "--apply")[0], 0)
        self.assertEqual(self.aws(world, "audit", plan_file)[0], 0)
        code, _o, _e = run_cli("export", plan_file, "--out", str(lonely / "export"))
        self.assertEqual(code, 0)
        self.assertTrue((lonely / "export" / "index.json").is_file())
        self.assertFalse((lonely / "export" / "plan.mapping.json").exists())  # only what the plan directory held


class RolesAppliedTests(AwsCase):
    def test_apply_writes_roles_applied_and_audit_compares_it_with_the_mapping(self):
        plan_path, plan = self.make_plan()
        world = World()
        self.assertFalse((plan_path.parent / "roles-applied.json").exists())
        self.assertEqual(self.aws(world, "apply", str(plan_path), "--json", "--plan-sha256", file_sha256(plan_path))[0], 0)
        self.assertFalse((plan_path.parent / "roles-applied.json").exists())  # a dry run writes no file
        self.assertEqual(self.apply_all(world, plan_path)[0], 0)
        applied_file = plan_path.parent / "roles-applied.json"
        applied = json.loads(applied_file.read_text())
        mapping = json.loads(plan_path.with_name(plan_path.name[:-5] + ".mapping.json").read_text())["vamsStacks"]["precreatedRoles"]
        self.assertEqual({k: v["name"] for k, v in applied["roles"].items()}, mapping)
        self.assertTrue(all(v["arn"].startswith("arn:aws:iam::111111111111:role/") for v in applied["roles"].values()))
        self.assertEqual(sorted(applied), ["account", "partition", "roles"])  # no timestamp
        self.assertEqual(self.aws(world, "audit", str(plan_path), "--json")[0], 0)
        first = applied_file.read_bytes()
        self.assertEqual(self.apply_all(world, plan_path)[0], 0)
        self.assertEqual(applied_file.read_bytes(), first)
        applied["roles"][plan["roles"][0]["path"]]["name"] = "vams-pcr-other"
        applied_file.write_text(json.dumps(applied))
        code, out, _e = self.aws(world, "audit", str(plan_path), "--json")
        self.assertEqual(code, 7)
        self.assertIn("roles-applied-mismatch", [d["kind"] for d in json.loads(out)["drift"]])

    def test_a_plan_with_more_roles_than_the_last_apply_is_a_mismatch_until_it_is_applied(self):
        plan_path, plan = self.make_plan()
        world = World()
        self.apply_all(world, plan_path)
        applied_file = plan_path.parent / "roles-applied.json"
        applied = json.loads(applied_file.read_text())
        applied["roles"].pop(plan["roles"][0]["path"])
        applied_file.write_text(json.dumps(applied))
        code, out, _e = self.aws(world, "audit", str(plan_path), "--json")
        self.assertEqual(code, 7)
        self.assertIn("not applied", json.loads(out)["drift"][-1]["detail"])
