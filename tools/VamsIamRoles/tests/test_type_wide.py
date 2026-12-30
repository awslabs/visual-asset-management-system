"""Type-wide scopes: provenance in the plan, exact ARNs from `finalize`, and the acceptance gate of `validate --approve` and `apply`."""

from __future__ import annotations

import copy
import json
import unittest

from fakeaws import World
from helpers import GOLDEN, TempDirCase, load, run_cli
from test_aws_commands import ACCOUNT, AwsCase
from vams_iam_roles import cli
from vams_iam_roles.finalize import TYPE_WIDE_EXACT, exact_for_ref, iam_glob, rewrite_type_wide
from vams_iam_roles.manifest import file_sha256
from vams_iam_roles.typewide import accept_type_wide, all_type_wide, is_sensitive_action, unaccepted_type_wide

PHYSICAL = {
    "AWS::KMS::Key": "1234abcd-12ab-34cd-56ef-1234567890ab",
    "AWS::Cognito::UserPool": "us-east-1_AbCdEfGhI",
    "AWS::OpenSearchService::Domain": "vams-domain-abc",
    "AWS::OpenSearchServerless::Collection": "07tjusf2h91cunochc",
    "AWS::ECR::Repository": "vams-repo",
    "AWS::Bedrock::Guardrail": "arn:aws:bedrock:us-east-1:111111111111:guardrail/gr12345abc",
    "AWS::CloudFront::Distribution": "E27LVI50CSW06W",
    "AWS::WAFv2::WebACL": "vams-acl|1234a1a1-a1b1-12a1-abcd-a123b123456a|REGIONAL",
    "AWS::CodeBuild::Project": "SplatBuild-ysaPFxVWywfy",
    "AWS::Batch::JobQueue": "arn:aws:batch:us-east-1:111111111111:job-queue/queue-one",
    "AWS::EC2::Subnet": "subnet-0abc123",
    "AWS::EFS::FileSystem": "fs-0123456789abcdef2",
}
EXPECTED = {
    "AWS::KMS::Key": f"arn:aws:kms:us-east-1:{ACCOUNT}:key/1234abcd-12ab-34cd-56ef-1234567890ab",
    "AWS::Cognito::UserPool": f"arn:aws:cognito-idp:us-east-1:{ACCOUNT}:userpool/us-east-1_AbCdEfGhI",
    "AWS::OpenSearchService::Domain": f"arn:aws:es:us-east-1:{ACCOUNT}:domain/vams-domain-abc",
    "AWS::OpenSearchServerless::Collection": f"arn:aws:aoss:us-east-1:{ACCOUNT}:collection/07tjusf2h91cunochc",
    "AWS::ECR::Repository": f"arn:aws:ecr:us-east-1:{ACCOUNT}:repository/vams-repo",
    "AWS::Bedrock::Guardrail": f"arn:aws:bedrock:us-east-1:{ACCOUNT}:guardrail/gr12345abc",
    "AWS::CloudFront::Distribution": f"arn:aws:cloudfront::{ACCOUNT}:distribution/E27LVI50CSW06W",
    "AWS::WAFv2::WebACL": f"arn:aws:wafv2:us-east-1:{ACCOUNT}:regional/webacl/vams-acl/1234a1a1-a1b1-12a1-abcd-a123b123456a",
    "AWS::CodeBuild::Project": f"arn:aws:codebuild:us-east-1:{ACCOUNT}:project/SplatBuild-ysaPFxVWywfy",
    "AWS::Batch::JobQueue": f"arn:aws:batch:us-east-1:{ACCOUNT}:job-queue/queue-one",
    "AWS::EC2::Subnet": "subnet-0abc123",
    "AWS::EFS::FileSystem": f"arn:aws:elasticfilesystem:us-east-1:{ACCOUNT}:file-system/fs-0123456789abcdef2",
}


def index_of(*resources):
    out = {}
    for cfn_type, logical, physical, region in resources:
        out.setdefault((cfn_type, logical), []).append({"type": cfn_type, "logical": logical, "physical": physical, "region": region})
    return out


class ExactArnTests(unittest.TestCase):
    def test_every_type_the_resolver_records_has_a_builder_and_each_builds_the_documented_arn(self):
        from vams_iam_roles.resolver import TYPE_WIDE_REFS

        self.assertEqual({t for t, _a in TYPE_WIDE_REFS}, set(TYPE_WIDE_EXACT))
        for cfn_type, expected in EXPECTED.items():
            entry = {"type": cfn_type, "logicalId": "L1"}
            found = exact_for_ref(entry, index_of((cfn_type, "L1", PHYSICAL[cfn_type], "us-east-1")), ACCOUNT, "aws")
            self.assertEqual(found, expected, cfn_type)

    def test_a_physical_id_that_does_not_look_like_the_type_gives_no_arn(self):
        for cfn_type, bad in (
            ("AWS::KMS::Key", "alias/vams"),
            ("AWS::KMS::Key", "*"),
            ("AWS::Cognito::UserPool", "pool*"),
            ("AWS::OpenSearchService::Domain", "domain/x"),
            ("AWS::WAFv2::WebACL", "name-only"),
            ("AWS::CloudFront::Distribution", "d111111abcdef8.cloudfront.net"),
            ("AWS::Bedrock::Guardrail", "arn:aws:bedrock:eu-west-1:222222222222:guardrail/abc"),
            ("AWS::Batch::JobQueue", "arn:aws-us-gov:batch:us-east-1:111111111111:job-queue/q"),
            ("AWS::EFS::FileSystem", "fsap-0123456789abcdef0"),
            ("AWS::EFS::FileSystem", "fs-*"),
        ):
            self.assertIsNone(exact_for_ref({"type": cfn_type, "logicalId": "L1"}, index_of((cfn_type, "L1", bad, "us-east-1")), ACCOUNT, "aws"), (cfn_type, bad))

    def test_the_same_logical_id_in_two_stacks_or_none_gives_no_arn(self):
        entry = {"type": "AWS::KMS::Key", "logicalId": "Key1"}
        two = index_of(("AWS::KMS::Key", "Key1", PHYSICAL["AWS::KMS::Key"], "us-east-1"), ("AWS::KMS::Key", "Key1", "ffffffff-ffff-ffff-ffff-ffffffffffff", "us-east-1"))
        self.assertIsNone(exact_for_ref(entry, two, ACCOUNT, "aws"))
        self.assertIsNone(exact_for_ref(entry, {}, ACCOUNT, "aws"))

    def test_a_cloudfront_scope_acl_lives_in_us_east_1_and_partitions_are_kept(self):
        entry = {"type": "AWS::WAFv2::WebACL", "logicalId": "Acl"}
        physical = "vams-acl|1234a1a1-a1b1-12a1-abcd-a123b123456a|CLOUDFRONT"
        found = exact_for_ref(entry, index_of(("AWS::WAFv2::WebACL", "Acl", physical, "eu-west-1")), ACCOUNT, "aws")
        self.assertEqual(found, f"arn:aws:wafv2:us-east-1:{ACCOUNT}:global/webacl/vams-acl/1234a1a1-a1b1-12a1-abcd-a123b123456a")
        gov = exact_for_ref({"type": "AWS::KMS::Key", "logicalId": "K"}, index_of(("AWS::KMS::Key", "K", PHYSICAL["AWS::KMS::Key"], "us-gov-west-1")), ACCOUNT, "aws-us-gov")
        self.assertEqual(gov, f"arn:aws-us-gov:kms:us-gov-west-1:{ACCOUNT}:key/{PHYSICAL['AWS::KMS::Key']}")


class RewriteTests(unittest.TestCase):
    def role(self, fragment, cfn_type, logical, resource=None):
        stmt = {"Effect": "Allow", "Action": "kms:Decrypt", "Resource": resource or fragment}
        return {"name": "r", "statements": [stmt], "typeWideRefs": [{"fragment": fragment, "type": cfn_type, "logicalId": logical, "attribute": "Arn", "constructPath": "p"}]}

    def test_the_wide_scope_becomes_the_exact_arn_and_the_entry_is_dropped(self):
        wide = f"arn:aws:kms:us-east-1:{ACCOUNT}:key/*"
        role = self.role(wide, "AWS::KMS::Key", "Key1")
        out, count = rewrite_type_wide(role, role["statements"], index_of(("AWS::KMS::Key", "Key1", PHYSICAL["AWS::KMS::Key"], "us-east-1")), ACCOUNT, "aws")
        self.assertEqual((count, out[0]["Resource"]), (1, EXPECTED["AWS::KMS::Key"]))
        self.assertNotIn("typeWideRefs", role)
        self.assertTrue(iam_glob(wide, out[0]["Resource"]))

    def test_the_suffix_after_the_fragment_is_kept(self):
        wide = f"arn:aws:es:us-east-1:{ACCOUNT}:domain/*"
        role = self.role(wide, "AWS::OpenSearchService::Domain", "Dom", [wide, wide + "/*"])
        out, _count = rewrite_type_wide(role, role["statements"], index_of(("AWS::OpenSearchService::Domain", "Dom", "vams-domain-abc", "us-east-1")), ACCOUNT, "aws")
        self.assertEqual(out[0]["Resource"], [f"arn:aws:es:us-east-1:{ACCOUNT}:domain/vams-domain-abc", f"arn:aws:es:us-east-1:{ACCOUNT}:domain/vams-domain-abc/*"])

    def test_several_resources_of_one_type_each_get_their_own_arn_and_not_a_union_of_the_account(self):
        wide = f"arn:aws:ecr:us-east-1:{ACCOUNT}:repository/*"
        role = self.role(wide, "AWS::ECR::Repository", "RepoA")
        role["typeWideRefs"].append(dict(role["typeWideRefs"][0], logicalId="RepoB"))
        index = index_of(("AWS::ECR::Repository", "RepoA", "repo-a", "us-east-1"), ("AWS::ECR::Repository", "RepoB", "repo-b", "us-east-1"), ("AWS::ECR::Repository", "RepoC", "repo-c", "us-east-1"))
        out, _count = rewrite_type_wide(role, role["statements"], index, ACCOUNT, "aws")
        self.assertEqual(out[0]["Resource"], [f"arn:aws:ecr:us-east-1:{ACCOUNT}:repository/repo-a", f"arn:aws:ecr:us-east-1:{ACCOUNT}:repository/repo-b"])

    def test_when_one_of_several_resources_is_missing_the_wide_scope_stays(self):
        wide = f"arn:aws:ecr:us-east-1:{ACCOUNT}:repository/*"
        role = self.role(wide, "AWS::ECR::Repository", "RepoA")
        role["typeWideRefs"].append(dict(role["typeWideRefs"][0], logicalId="RepoB"))
        out, count = rewrite_type_wide(role, role["statements"], index_of(("AWS::ECR::Repository", "RepoA", "repo-a", "us-east-1")), ACCOUNT, "aws")
        self.assertEqual((count, out[0]["Resource"], len(role["typeWideRefs"])), (0, wide, 2))

    def test_a_rewrite_that_the_old_scope_does_not_match_is_not_made(self):
        wide = f"arn:aws:kms:us-east-1:{ACCOUNT}:key/*"
        role = self.role(wide, "AWS::KMS::Key", "Key1")
        # the stack read is in another Region: the exact ARN is outside the pattern, so the pattern stays
        out, count = rewrite_type_wide(role, role["statements"], index_of(("AWS::KMS::Key", "Key1", PHYSICAL["AWS::KMS::Key"], "eu-west-1")), ACCOUNT, "aws")
        self.assertEqual((count, out[0]["Resource"]), (0, wide))

    def test_a_value_with_two_different_fragments_is_left_alone(self):
        wide = f"arn:aws:kms:us-east-1:{ACCOUNT}:key/*"
        other = f"arn:aws:es:us-east-1:{ACCOUNT}:domain/*"
        role = self.role(wide, "AWS::KMS::Key", "Key1", wide + other)
        role["typeWideRefs"].append({"fragment": other, "type": "AWS::OpenSearchService::Domain", "logicalId": "D", "attribute": "Arn", "constructPath": "q"})
        index = index_of(("AWS::KMS::Key", "Key1", PHYSICAL["AWS::KMS::Key"], "us-east-1"), ("AWS::OpenSearchService::Domain", "D", "vams-domain-abc", "us-east-1"))
        _out, count = rewrite_type_wide(role, role["statements"], index, ACCOUNT, "aws")
        self.assertEqual(count, 0)


class GoldenFinalizeTests(AwsCase):
    def cfn_for(self, plan):
        region, partition = plan["generatedFrom"]["region"], plan["generatedFrom"]["partition"]
        stacks: dict = {s["name"]: {} for s in plan["generatedFrom"]["stacks"]}
        for role in plan["roles"]:
            for e in role.get("typeWideRefs", []):
                physical = PHYSICAL[e["type"]].replace("us-east-1", region).replace("arn:aws:", f"arn:{partition}:")
                stacks[e["stack"]][(e["type"], e["logicalId"])] = physical
        return {name: [(t, logical, physical) for (t, logical), physical in sorted(items.items())] for name, items in stacks.items()}

    def finalize(self, cell):
        plan_path, plan = self.make_plan(cell)
        world = World(partition=plan["generatedFrom"]["partition"], cfn=self.cfn_for(plan))
        out_path = self.tmp / f"final-{cell}.json"
        code, out, err = self.aws(world, "finalize", str(plan_path), "--out", str(out_path), "--json")
        self.assertEqual(code, 0, err + out)
        return plan, load(out_path), json.loads(out)

    def test_a_plan_records_the_construct_behind_each_type_wide_fragment(self):
        for cell in ("commercial", "govcloud", "eusovereign", "commercial-all-pipelines"):
            plan = load(GOLDEN / cell / "expected" / "plan.json")
            refs = [e for r in plan["roles"] for e in r.get("typeWideRefs", [])]
            self.assertTrue(refs, cell)
            for e in refs:
                self.assertEqual(sorted(set(e) - {"idInFragment"}), ["attribute", "constructPath", "fragment", "logicalId", "stack", "type"])
                self.assertIn("*", e["fragment"], (cell, e["fragment"]))

    def test_finalize_narrows_every_recorded_scope_and_nothing_widens(self):
        for cell in ("commercial", "govcloud", "eusovereign", "commercial-all-pipelines"):
            plan, final, summary = self.finalize(cell)
            before = len(all_type_wide(plan))
            self.assertGreater(before, 0, cell)
            self.assertGreater(summary["typeWideReplaced"], 0, cell)
            self.assertEqual(summary["typeWideLeft"], 0, cell)
            self.assertEqual(all_type_wide(final), [], cell)
            for old_role, new_role in zip(plan["roles"], final["roles"]):
                for old, new in zip(old_role["statements"], new_role["statements"]):
                    new_values = new["Resource"] if isinstance(new["Resource"], list) else [new["Resource"]]
                    old_values = old["Resource"] if isinstance(old["Resource"], list) else [old["Resource"]]
                    for value in new_values:
                        self.assertTrue(any(iam_glob(o, value) for o in old_values), (cell, value))

    def test_a_finalized_plan_of_the_wide_kinds_has_no_type_wide_finding_left_for_these_types(self):
        _plan, final, _summary = self.finalize("govcloud")
        kinds = [f["detail"] for r in final["roles"] for f in r["findings"] if f["kind"] == "type-wide"]
        self.assertFalse([k for k in kinds if ":kms:" in k or ":cognito-idp:" in k or ":es:" in k], kinds)

    def test_finalize_of_a_plan_from_before_the_provenance_field_changes_nothing_new_and_the_gate_still_works(self):
        plan_path, plan = self.make_plan("govcloud")
        for role in plan["roles"]:
            role.pop("typeWideRefs", None)
        old_path = self.write_plan(self.tmp / "old.json", plan)
        stack = plan["generatedFrom"]["stacks"][0]["name"]
        world = World(partition="aws-us-gov", cfn={stack: [("AWS::KMS::Key", "Key", PHYSICAL["AWS::KMS::Key"])]})
        code, out, _err = self.aws(world, "finalize", str(old_path), "--out", str(self.tmp / "o.json"), "--stack", stack, "--json", "--plan-sha256", file_sha256(old_path))
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["typeWideReplaced"], 0)
        self.assertTrue(unaccepted_type_wide(dict(plan, acceptedTypeWide=[])))


class GateTests(TempDirCase):
    def plan(self, cell="govcloud"):
        path = self.tmp / "plan.json"
        self.assertEqual(run_cli("plan", str(GOLDEN / cell), "--out", str(path))[0], 0)
        return path

    def test_validate_approve_refuses_until_the_type_wide_statements_are_accepted(self):
        path = self.plan()
        code, out, _err = run_cli("validate", str(path), "--offline", "--approve", "--json")
        self.assertEqual(code, 4, out)
        problems = [p for p in json.loads(out)["offlineProblems"] if p["check"] == "type-wide"]
        self.assertTrue(problems)
        self.assertIn("--accept-type-wide", problems[0]["problem"])
        self.assertFalse(load(path).get("acceptedTypeWide"))

    def test_plain_validate_only_notes_them(self):
        path = self.plan()
        code, out, _err = run_cli("validate", str(path), "--offline", "--json")
        result = json.loads(out)
        self.assertEqual(code, 0)
        self.assertTrue(any("scope for every resource of a type" in n for n in result["notes"]))

    def test_accepting_prints_the_list_records_the_hashes_and_lets_apply_pass_the_gate(self):
        path = self.plan()
        code, out, err = run_cli("validate", str(path), "--offline", "--approve", "--accept-type-wide", "--json")
        self.assertEqual(code, 0, err + out)
        result = json.loads(out)
        self.assertTrue(result["typeWideAccepted"])
        self.assertTrue(any(n.startswith("accepting: ") for n in result["notes"]))
        plan = load(path)
        self.assertEqual(sorted(plan["acceptedTypeWide"]), sorted({i["hash"] for i in result["typeWideAccepted"]}))
        self.assertEqual(unaccepted_type_wide(plan), [])
        self.assertEqual(run_cli("validate", str(path), "--offline", "--approve", "--json")[0], 0)

    def test_accept_type_wide_does_not_accept_a_policy_variable_in_a_resource(self):
        path = self.plan()
        plan = load(path)
        role = plan["roles"][0]
        statement = {"Effect": "Allow", "Action": "s3:GetObject", "Resource": "arn:aws-us-gov:s3:::${aws:username}-bucket/*"}
        role.setdefault("inline", {})["Variable"] = {"Version": "2012-10-17", "Statement": [statement]}
        path.write_text(json.dumps(plan, indent=2))
        code, out, _err = run_cli("validate", str(path), "--offline", "--approve", "--accept-type-wide", "--json")
        self.assertNotEqual(code, 0, out)
        self.assertIn("policy variable", out)
        self.assertFalse(load(path).get("acceptedTypeWide"))

    def test_accept_type_wide_needs_approve(self):
        path = self.plan()
        self.assertEqual(run_cli("validate", str(path), "--offline", "--accept-type-wide")[0], 1)

    def test_apply_refuses_an_unaccepted_plan_before_any_call(self):
        path = self.plan()
        world = World(partition="aws-us-gov")
        cli.AWS_FACTORY = world.factory
        code, _out, err = run_cli("apply", str(path), "--apply", "--plan-sha256", file_sha256(path))
        self.assertEqual(code, 4)
        self.assertIn("accept-type-wide", err)
        self.assertEqual(world.iam.calls, [])

    def test_an_edit_of_an_accepted_statement_makes_it_unaccepted_and_a_forged_entry_accepts_nothing(self):
        path = self.plan()
        self.assertEqual(run_cli("validate", str(path), "--offline", "--approve", "--accept-type-wide")[0], 0)
        plan = load(path)
        self.assertEqual(unaccepted_type_wide(plan), [])
        edited = copy.deepcopy(plan)
        role = next(r for r in edited["roles"] if all_type_wide({"roles": [r]}))
        statement = next(s for i, s in enumerate(role["statements"]) if any(i == w["statement"] for w in all_type_wide({"roles": [role]})))
        statement["Action"] = sorted(set(statement["Action"] if isinstance(statement["Action"], list) else [statement["Action"]]) | {"kms:ScheduleKeyDeletion"})
        self.assertTrue(unaccepted_type_wide(edited))
        forged = copy.deepcopy(plan)
        forged["acceptedTypeWide"] = ["not-a-hash", 7, None]
        self.assertEqual(len(unaccepted_type_wide(forged)), len(all_type_wide(forged)))

    def test_fail_on_wildcard_counts_type_wide_even_when_accepted(self):
        path = self.plan()
        self.assertEqual(run_cli("validate", str(path), "--offline", "--approve", "--accept-type-wide")[0], 0)
        code, out, _err = run_cli("validate", str(path), "--offline", "--fail-on-wildcard", "--json")
        self.assertEqual(code, 4)
        self.assertTrue(any(p["check"] == "wildcard" and "type-wide" in p["problem"] for p in json.loads(out)["offlineProblems"]))

    def test_read_only_actions_and_other_services_are_not_sensitive(self):
        for action in ("kms:DescribeKey", "kms:ListAliases", "es:DescribeDomain", "cognito-idp:GetUser", "ecr:GetAuthorizationToken", "sagemaker:CreateTrainingJob", "s3:GetObject", "states:StartExecution"):
            self.assertFalse(is_sensitive_action(action), action)
        for action in ("kms:Decrypt", "kms:CreateGrant", "cognito-idp:AdminCreateUser", "es:ESHttpPut", "aoss:*", "ecr:BatchGetImage", "ecr:GetDownloadUrlForLayer", "cloudfront:UpdateDistribution", "wafv2:UpdateWebACL", "bedrock:ApplyGuardrail"):
            self.assertTrue(is_sensitive_action(action), action)

    def test_a_pattern_that_names_no_resource_of_its_own_is_gated_whatever_its_shape(self):
        from vams_iam_roles.typewide import type_wide_statements

        wide = [
            ("kms:Decrypt", f"arn:aws:kms:*:{ACCOUNT}:key/*"),
            ("kms:Decrypt", "arn:aws:kms:us-east-1:*:key/*"),
            ("kms:Decrypt", f"arn:aws:kms:us-east-1:{ACCOUNT}:key/???"),
            ("*", f"arn:aws:kms:us-east-1:{ACCOUNT}:key/*"),
            ("es:ESHttpPut", f"arn:aws:es:us-east-1:{ACCOUNT}:domain/*/*"),
            ("secretsmanager:GetSecretValue", f"arn:aws:secretsmanager:us-east-1:{ACCOUNT}:secret:*"),
            ("s3:GetObject", "arn:aws:s3:::*"),
        ]
        for action, resource in wide:
            role = {"name": "r", "statements": [{"Effect": "Allow", "Action": action, "Resource": resource}]}
            self.assertEqual(len(type_wide_statements(role)), 1, (action, resource))

    def test_a_pattern_with_a_literal_name_is_not_gated(self):
        from vams_iam_roles.typewide import type_wide_statements

        for action, resource in (
            ("kms:Decrypt", f"arn:aws:kms:us-east-1:{ACCOUNT}:key/1234abcd"),
            ("es:ESHttpPut", f"arn:aws:es:us-east-1:{ACCOUNT}:domain/vams-domain/*"),
            ("s3:GetObject", "arn:aws:s3:::vams-bucket/*"),
            ("secretsmanager:GetSecretValue", f"arn:aws:secretsmanager:us-east-1:{ACCOUNT}:secret:vams-*"),
        ):
            role = {"name": "r", "statements": [{"Effect": "Allow", "Action": action, "Resource": resource}]}
            self.assertEqual(type_wide_statements(role), [], (action, resource))

    def test_accept_type_wide_function_covers_every_sensitive_statement_and_only_those(self):
        plan = load(self.plan())
        accepted = accept_type_wide(plan)
        self.assertEqual({i["hash"] for i in accepted}, set(plan["acceptedTypeWide"]))
        self.assertTrue(all(any(is_sensitive_action(a) for a in i["actions"]) for i in accepted))


if __name__ == "__main__":
    unittest.main()
