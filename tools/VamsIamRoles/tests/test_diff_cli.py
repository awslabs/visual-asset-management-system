"""diff exit codes, --json documents, log redaction, usage errors."""

import copy
import json
import subprocess
import sys
import unittest
from pathlib import Path

from helpers import GOLDEN, TempDirCase, load, role, run_cli, write_bundle

PACKAGE_ROOT = Path(__file__).resolve().parents[1]


def baseline() -> dict:
    return load(GOLDEN / "commercial" / "expected" / "plan.json")


class DiffTests(TempDirCase):
    def write(self, name: str, plan: dict) -> Path:
        path = self.tmp / name
        path.write_text(json.dumps(plan))
        return path

    def diff(self, old: dict, new: dict, *extra: str):
        return run_cli("diff", str(self.write("old.json", old)), str(self.write("new.json", new)), *extra)

    def test_identical_plans_exit_0(self):
        code, out, _e = self.diff(baseline(), baseline())
        self.assertEqual(code, 0)
        self.assertIn("new roles: 0, changed roles: 0, removed roles: 0", out)

    def test_a_new_role_or_a_new_statement_exits_10(self):
        added_role = baseline()
        extra = copy.deepcopy(added_role["roles"][0])
        extra["path"], extra["name"] = "example/New/Role", "example-new"
        added_role["roles"].append(extra)
        self.assertEqual(self.diff(baseline(), added_role)[0], 10)
        added_statement = baseline()
        added_statement["roles"][0]["statements"].append({"Effect": "Allow", "Action": "s3:ListAllMyBuckets", "Resource": "arn:aws:s3:::example-new"})
        code, out, _e = self.diff(baseline(), added_statement, "--json")
        self.assertEqual(code, 10)
        self.assertEqual(json.loads(out)["changed"][0]["changes"]["statements"]["removed"], [])

    def test_a_removed_role_or_permission_exits_11(self):
        removed_role = baseline()
        removed_role["roles"].pop()
        self.assertEqual(self.diff(baseline(), removed_role)[0], 11)
        removed_action = baseline()
        victim = next(r for r in removed_action["roles"] if r["statements"] and isinstance(r["statements"][0].get("Action"), list) and len(r["statements"][0]["Action"]) > 1)
        victim["statements"][0]["Action"] = victim["statements"][0]["Action"][:-1]
        self.assertEqual(self.diff(baseline(), removed_action)[0], 11)

    def test_removals_win_over_additions(self):
        mixed = baseline()
        mixed["roles"].pop()
        extra = copy.deepcopy(mixed["roles"][0])
        extra["path"], extra["name"] = "example/New/Role", "example-new"
        mixed["roles"].append(extra)
        self.assertEqual(self.diff(baseline(), mixed)[0], 11)

    def test_regrouping_the_same_permissions_is_no_change(self):
        regrouped = baseline()
        victim = next(r for r in regrouped["roles"] if len(r["statements"]) > 1)
        victim["statements"].reverse()
        self.assertEqual(self.diff(baseline(), regrouped)[0], 0)
        split = baseline()
        victim = next(r for r in split["roles"] if any(isinstance(s.get("Action"), list) and len(s["Action"]) > 1 for s in r["statements"]))
        index = next(i for i, s in enumerate(victim["statements"]) if isinstance(s.get("Action"), list) and len(s["Action"]) > 1)
        stmt = victim["statements"].pop(index)
        for action in stmt["Action"]:
            victim["statements"].append(dict(stmt, Action=action))
        self.assertEqual(self.diff(baseline(), split)[0], 0)

    def test_token_numbers_are_normalised(self):
        old, new = baseline(), baseline()
        old["roles"][0]["statements"].append({"Effect": "Allow", "Action": "x:Y", "Resource": "arn:aws:x:::${Token[TOKEN.1]}"})
        new["roles"][0]["statements"].append({"Effect": "Allow", "Action": "x:Y", "Resource": "arn:aws:x:::${Token[TOKEN.2]}"})
        self.assertEqual(self.diff(old, new)[0], 0)

    def test_asset_key_label_needs_the_same_actions_on_both_sides(self):
        bucket = "arn:aws:s3:::cdk-hnb659fds-assets-111111111111-us-east-1/"
        old, new = baseline(), baseline()
        old["roles"][0]["statements"].append({"Effect": "Allow", "Action": "s3:GetObject", "Resource": bucket + "a" * 64 + ".zip"})
        new["roles"][0]["statements"].append({"Effect": "Allow", "Action": ["s3:GetObject", "s3:PutObject", "s3:DeleteObject"], "Resource": bucket + "b" * 64 + ".zip"})
        code, out, _e = self.diff(old, new, "--json")
        self.assertEqual(code, 11)
        self.assertNotIn("label", json.loads(out)["changed"][0])
        # another bucket path with the same key shape is no asset-key change either
        other = baseline()
        other["roles"][0]["statements"].append({"Effect": "Allow", "Action": "s3:GetObject", "Resource": "arn:aws:s3:::cdk-hnb659fds-assets-111111111111-us-east-1/other/" + "b" * 64 + ".zip"})
        self.assertNotIn("label", json.loads(self.diff(old, other, "--json")[1])["changed"][0])

    def test_a_changed_cdk_asset_key_is_labelled_asset_key_only(self):
        old, new = baseline(), baseline()
        bucket = "arn:aws:s3:::cdk-hnb659fds-assets-111111111111-us-east-1/"
        old["roles"][0]["statements"].append({"Effect": "Allow", "Action": "s3:GetObject", "Resource": bucket + "a" * 64 + ".zip"})
        new["roles"][0]["statements"].append({"Effect": "Allow", "Action": "s3:GetObject", "Resource": bucket + "b" * 64 + ".zip"})
        code, out, _e = self.diff(old, new, "--json")
        self.assertEqual(code, 11)
        self.assertEqual(json.loads(out)["changed"][0]["label"], "asset-key-only")

    def test_a_trust_change_is_labelled(self):
        new = baseline()
        new["roles"][0]["trust"]["Statement"][0]["Principal"] = {"Service": "other.amazonaws.com"}
        code, out, _e = self.diff(baseline(), new, "--json")
        self.assertEqual(code, 11, "a trust change needs a person's review, so a pipeline must not treat it as additive")
        self.assertEqual(json.loads(out)["changed"][0]["label"], "trust-changed")

    def test_a_boundary_or_tag_change_is_not_exit_0(self):
        added = baseline()
        added["options"] = dict(added["options"], permissionsBoundary="arn:aws:iam::111111111111:policy/pb", tags={"team": "iam"})
        code, out, _e = self.diff(baseline(), added, "--json")
        self.assertEqual(code, 10)
        self.assertIn("permissions boundary differs between the plans", json.loads(out)["context"])
        self.assertIn("tags differ between the plans", json.loads(out)["context"])
        self.assertEqual(self.diff(added, baseline())[0], 11, "removing a boundary or a tag is a removal")

    def test_a_rename_is_a_new_role_and_a_removed_one(self):
        renamed = baseline()
        renamed["roles"][0]["name"] = "example-renamed"
        code, out, _e = self.diff(baseline(), renamed, "--json")
        document = json.loads(out)
        self.assertEqual(code, 11)
        self.assertEqual([r["name"] for r in document["new"]], ["example-renamed"])
        self.assertEqual(len(document["removed"]), 1)
        self.assertEqual(document["changed"], [])

    def test_a_name_prefix_change_between_plans_is_reported(self):
        a, b = self.tmp / "a" / "p.json", self.tmp / "b" / "p.json"
        run_cli("plan", str(GOLDEN / "commercial"), "--out", str(a))
        run_cli("plan", str(GOLDEN / "commercial"), "--out", str(b), "--name-prefix", "other")
        code, out, _e = run_cli("diff", str(a), str(b), "--json")
        self.assertEqual(code, 11)
        self.assertIn("name prefix differs between the plans", json.loads(out)["context"])

    def test_a_malformed_plan_is_exit_2_with_a_message_not_a_traceback(self):
        for mutate in (
            lambda p: p["roles"][0].pop("trust"),
            lambda p: p["roles"][0].pop("statements"),
            lambda p: p["roles"][0].pop("name"),
            lambda p: p.pop("options"),
            lambda p: p.pop("generatedFrom"),
            lambda p: p["roles"][0].__setitem__("statements", ["x"]),
            lambda p: p["roles"].__setitem__(0, 5),
        ):
            broken = baseline()
            mutate(broken)
            code, _out, err = self.diff(baseline(), broken)
            self.assertEqual(code, 2, err)
            self.assertNotIn("internal error", err)
            self.assertIn("new.json", err)

    def test_check_prints_the_summary_only(self):
        added = baseline()
        extra = copy.deepcopy(added["roles"][0])
        extra["path"], extra["name"] = "example/New/Role", "example-new"
        added["roles"].append(extra)
        code, out, _e = self.diff(baseline(), added, "--check")
        self.assertEqual(code, 10)
        self.assertEqual(out.strip().splitlines(), ["new roles: 1, changed roles: 0, removed roles: 0 (exit 10)"])

    def test_a_newer_schema_or_a_non_plan_is_exit_2(self):
        newer = baseline()
        newer["schemaVersion"] = 2
        self.assertEqual(self.diff(baseline(), newer)[0], 2)
        junk = self.tmp / "junk.json"
        junk.write_text("[]")
        self.assertEqual(run_cli("diff", str(junk), str(junk))[0], 2)

    def test_two_real_plans_of_different_cells_report_context(self):
        code, out, _e = self.diff(baseline(), load(GOLDEN / "govcloud" / "expected" / "plan.json"), "--json")
        self.assertIn("partition differs between the plans", json.loads(out)["context"])


class CliTests(TempDirCase):
    def test_usage_errors_are_exit_1(self):
        self.assertEqual(run_cli()[0], 1)
        self.assertEqual(run_cli("plan")[0], 1)
        self.assertEqual(run_cli("nope")[0], 1)
        self.assertEqual(run_cli("plan", str(GOLDEN / "commercial"), "--out", str(self.tmp / "p.json"), "--scope-match", "bogus")[0], 1)

    def test_inspect_json_document(self):
        code, out, err = run_cli("inspect", str(GOLDEN / "govcloud"), "--json")
        self.assertEqual(code, 0, err)
        document = json.loads(out)
        self.assertEqual((document["ok"], document["partition"], document["account"], document["cdkLibVersion"], document["assemblyVersion"]), (True, "aws-us-gov", "111111111111", "2.278.0", "55.0.0"))
        self.assertEqual(document["vamsVersion"], "2.7.0")
        self.assertGreater(document["unresolvedTokens"], 0)

    def test_plan_json_document_and_files(self):
        out = self.tmp / "p.json"
        code, stdout, _e = run_cli("plan", str(GOLDEN / "eusovereign"), "--out", str(out), "--json")
        self.assertEqual(code, 0)
        document = json.loads(stdout)
        self.assertEqual(set(document["files"]), {"plan", "mapping", "review", "manifest"})
        self.assertEqual(document["roles"], len(load(out)["roles"]))
        self.assertEqual(stdout.count("\n"), stdout.rstrip("\n").count("\n") + 1, "one document")

    def test_a_failure_with_json_prints_one_document_with_the_exit_code(self):
        code, out, err = run_cli("inspect", str(self.tmp / "missing"), "--json")
        self.assertEqual(code, 2)
        document = json.loads(out)
        self.assertEqual((document["ok"], document["exitCode"], document["error"]["kind"]), (False, 2, "input"))
        self.assertIn("error:", err)

    def test_logs_go_to_stderr_and_never_carry_a_policy_body_or_token(self):
        stmt = {"Effect": "Allow", "Action": "kms:Decrypt", "Resource": "${Token[TOKEN.424242]}"}
        bundle = write_bundle(self.tmp / "b", [role("vams-core-example-us-east-1/A/R", [stmt])], {})
        for flags in ((), ("-v",)):
            code, out, err = run_cli("plan", str(bundle), "--out", str(self.tmp / "p.json"), *flags)
            self.assertEqual(code, 3)
            self.assertNotIn("424242", out + err)
            self.assertNotIn("kms:Decrypt\"", out + err)
            self.assertNotIn('"Effect"', out + err)
        code, out, err = run_cli("plan", str(GOLDEN / "commercial"), "--out", str(self.tmp / "q.json"), "-v")
        self.assertEqual(code, 0)
        self.assertNotIn('"Statement"', out + err)
        self.assertNotIn('"Effect"', out + err)

    def test_the_installed_entry_point_module_runs_as_a_subprocess(self):
        done = subprocess.run([sys.executable, "-m", "vams_iam_roles", "inspect", str(GOLDEN / "commercial"), "--json"], cwd=PACKAGE_ROOT, capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertTrue(json.loads(done.stdout)["ok"])
        failed = subprocess.run([sys.executable, "-m", "vams_iam_roles", "inspect", str(self.tmp / "nothing")], cwd=PACKAGE_ROOT, capture_output=True, text=True, timeout=60)
        self.assertEqual(failed.returncode, 2)

    def test_version_option_matches_the_package(self):
        from vams_iam_roles import __version__

        done = subprocess.run([sys.executable, "-m", "vams_iam_roles", "--version"], cwd=PACKAGE_ROOT, capture_output=True, text=True, timeout=60)
        self.assertIn(__version__, done.stdout)

    def test_output_files_use_unix_newlines_on_every_platform(self):
        out = self.tmp / "p.json"
        run_cli("plan", str(GOLDEN / "commercial"), "--out", str(out))
        self.assertNotIn(b"\r\n", out.read_bytes())

    def test_the_package_uses_the_standard_library_only_except_for_boto_inside_aws_py(self):
        import ast

        stdlib = set(sys.stdlib_module_names)
        for source in (PACKAGE_ROOT / "vams_iam_roles").glob("*.py"):
            for node in ast.walk(ast.parse(source.read_text(encoding="utf-8"))):
                names = []
                if isinstance(node, ast.Import):
                    names = [a.name.split(".")[0] for a in node.names]
                elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                    names = [node.module.split(".")[0]]
                for name in names:
                    if name in ("boto3", "botocore"):
                        # only aws.py, and only inside a function: the offline commands never import it
                        self.assertEqual(source.name, "aws.py", f"{source.name} imports {name}")
                        self.assertGreater(node.col_offset, 0, f"{source.name} imports {name} at module level")
                        continue
                    self.assertIn(name, stdlib, f"{source.name} imports {name}")


if __name__ == "__main__":
    unittest.main()


class OsNeutralTests(TempDirCase):
    """The tool runs on Windows, macOS and Linux: output bytes and path handling must not depend on the system."""

    def test_output_is_written_with_lf_and_utf8_whatever_the_platform_newline(self):
        out = self.tmp / "nested" / "dir" / "p.json"
        self.assertEqual(run_cli("plan", str(GOLDEN / "commercial"), "--out", str(out))[0], 0)
        for name in ("p.json", "p.mapping.json", "p.review.md", "p.manifest.json"):
            raw = (out.parent / name).read_bytes()
            self.assertNotIn(b"\r", raw, name)
            self.assertTrue(raw.endswith(b"\n"), name)
            raw.decode("utf-8")

    def test_paths_with_spaces_and_a_trailing_separator_work(self):
        spaced = self.tmp / "a folder with spaces"
        spaced.mkdir()
        bundle = self.copy_golden("govcloud", "cdk out")
        code, out, err = run_cli("plan", str(bundle) + "/", "--out", str(spaced / "plan.json"))
        self.assertEqual(code, 0, err)
        self.assertTrue((spaced / "plan.review.md").exists())

    def test_the_plan_holds_no_absolute_or_platform_specific_path(self):
        text = (self.tmp / "q.json")
        run_cli("plan", str(GOLDEN / "commercial"), "--out", str(text))
        body = text.read_text(encoding="utf-8")
        self.assertNotIn(str(GOLDEN), body)
        self.assertNotIn("\\\\", body.replace("\\\\n", ""))
