"""What `Ref` returns, per resource type (issue #2615, live proof D13).

`Ref` of `AWS::CodeBuild::Project` is the project NAME, not its ARN. The tool wrote an ARN into the log group and
report group statements of the CodeBuild roles, so every CodeBuild image build of a tool-created role failed.
"""

from __future__ import annotations

import re

from helpers import TempDirCase, load, role, run_cli, write_bundle
from vams_iam_roles.finalize import exact_arns, iam_glob, rewrite_statements
from vams_iam_roles.resolver import CODEBUILD_LOGICAL_KEEP, REF_TABLE, WHOLE_VALUE_REF, _Ctx, codebuild_name_pattern

STACK = "vams-core-example-us-east-1"
ACCOUNT = "111111111111"
# What CloudFormation documents `Ref` to return for every type the table has a `Ref` rule for.
REF_RETURNS = {
    "AWS::DynamoDB::Table": "name",
    "AWS::S3::Bucket": "name",
    "AWS::Lambda::Function": "name",
    "AWS::SNS::Topic": "arn",
    "AWS::StepFunctions::StateMachine": "arn",
    "AWS::EC2::Subnet": "id",
    "AWS::SecretsManager::Secret": "arn",
    "AWS::CloudFormation::Stack": "arn",
    "AWS::CodeBuild::Project": "name",
    "AWS::Batch::JobQueue": "arn",
    "AWS::CloudFront::Distribution": "id",
    "AWS::EFS::FileSystem": "id",  # fs-0123456789abcdef2
    "AWS::EFS::AccessPoint": "id",  # fsap-0123456789abcdef0
}
LOGICAL = "SplatToolboxCodeBuildCodeBuildsplattoolbox3E4F5A6B"
PHYSICAL = "SplatToolboxCodeBuildCodeBu-ysaPFxVWywfy"  # seen on the demo64 stack
PROJECT = f"{STACK}/PipelineBuilder/SplatToolbox/CodeBuild-splat-toolbox"
PARTITION_ARN = "arn:aws:"


def ctx(logical: str = LOGICAL, literal: str | None = None) -> _Ctx:
    return _Ctx("aws", "us-east-1", ACCOUNT, f"{STACK}-*", f"{STACK}-*", literal, logical, STACK)


class RefReturnTableTests(TempDirCase):
    def test_every_ref_rule_returns_what_cloudformation_documents(self):
        ref_types = {t for (t, a) in REF_TABLE if a == "Ref"}
        self.assertEqual(ref_types, set(REF_RETURNS), "a new Ref rule needs its documented return value in REF_RETURNS")
        for cfn_type, kind in REF_RETURNS.items():
            builder = WHOLE_VALUE_REF.get((cfn_type, "Ref")) or REF_TABLE[(cfn_type, "Ref")]
            value = builder(ctx())
            if kind == "arn":
                self.assertTrue(value.startswith(PARTITION_ARN), f"{cfn_type}: Ref returns an ARN, got {value}")
            elif kind == "name":
                self.assertFalse(value.startswith("arn:"), f"{cfn_type}: Ref returns a name, got {value}")
            else:
                self.assertFalse(value.startswith("arn:") and cfn_type != "AWS::CloudFront::Distribution", f"{cfn_type}: Ref returns an id, got {value}")

    def test_the_codebuild_name_pattern_matches_the_real_generated_name(self):
        pattern = codebuild_name_pattern(LOGICAL)
        self.assertTrue(iam_glob(pattern, PHYSICAL))
        self.assertEqual(len(pattern), CODEBUILD_LOGICAL_KEEP + 1)
        self.assertFalse(iam_glob(pattern, "OtherProject-ysaPFxVWywfy"))

    def plan_patterns(self, properties: dict | None = None) -> list[str]:
        statements = [
            {"Effect": "Allow", "Action": "logs:CreateLogStream", "Resource": [f"arn:(PARTITION):logs:us-east-1:{ACCOUNT}:log-group:/aws/codebuild/({PROJECT}/Resource.Ref)", f"arn:(PARTITION):logs:us-east-1:{ACCOUNT}:log-group:/aws/codebuild/({PROJECT}/Resource.Ref):*"]},
            {"Effect": "Allow", "Action": "codebuild:CreateReport", "Resource": f"arn:(PARTITION):codebuild:us-east-1:{ACCOUNT}:report-group/({PROJECT}/Resource.Ref)-*"},
        ]
        bundle = write_bundle(
            self.tmp / "b", [role(f"{STACK}/Role", statements)],
            {f"{PROJECT}/Resource": {"Type": "AWS::CodeBuild::Project", "id": LOGICAL, "Properties": properties or {}}},
        )
        out = self.tmp / "plan.json"
        code, _o, err = run_cli("plan", str(bundle), "--out", str(out))
        self.assertEqual(code, 0, err)
        found: list[str] = []
        for entry in load(out)["roles"]:
            for statement in entry["statements"]:
                resource = statement["Resource"]
                found += resource if isinstance(resource, list) else [resource]
        return found

    def test_the_plan_writes_the_project_name_pattern_never_an_arn_into_the_log_and_report_groups(self):
        patterns = self.plan_patterns()
        self.assertEqual(len(patterns), 3)
        for pattern in patterns:
            self.assertEqual(len(re.findall(r"arn:", pattern)), 1, pattern)
            self.assertNotIn("project/", pattern)
        name = codebuild_name_pattern(LOGICAL)
        self.assertIn(f"arn:aws:logs:us-east-1:{ACCOUNT}:log-group:/aws/codebuild/{name}", patterns)
        self.assertIn(f"arn:aws:logs:us-east-1:{ACCOUNT}:log-group:/aws/codebuild/{name}:*", patterns)
        self.assertIn(f"arn:aws:codebuild:us-east-1:{ACCOUNT}:report-group/{name}-*", patterns)
        denied = f"arn:aws:logs:us-east-1:{ACCOUNT}:log-group:/aws/codebuild/{PHYSICAL}"
        self.assertTrue(any(iam_glob(p, denied) for p in patterns), "the log group of the demo64 build must be allowed")

    def test_an_explicit_project_name_is_used_as_it_is(self):
        patterns = self.plan_patterns({"Name": "my-build"})
        self.assertIn(f"arn:aws:logs:us-east-1:{ACCOUNT}:log-group:/aws/codebuild/my-build", patterns)
        self.assertIn(f"arn:aws:codebuild:us-east-1:{ACCOUNT}:report-group/my-build-*", patterns)

    def test_finalize_narrows_the_name_patterns_to_the_deployed_project(self):
        resources = [{"type": "AWS::CodeBuild::Project", "logical": LOGICAL, "physical": PHYSICAL, "region": "us-east-1"}]
        candidates = exact_arns(resources, ACCOUNT, "aws")
        name = codebuild_name_pattern(LOGICAL)
        statements = [
            {"Effect": "Allow", "Action": "logs:CreateLogStream", "Resource": [f"arn:aws:logs:us-east-1:{ACCOUNT}:log-group:/aws/codebuild/{name}", f"arn:aws:logs:us-east-1:{ACCOUNT}:log-group:/aws/codebuild/{name}:*"]},
            {"Effect": "Allow", "Action": "codebuild:CreateReport", "Resource": f"arn:aws:codebuild:us-east-1:{ACCOUNT}:report-group/{name}-*"},
        ]
        new, count = rewrite_statements(statements, candidates)
        self.assertEqual(count, 3)
        self.assertEqual(
            new[0]["Resource"],
            [f"arn:aws:logs:us-east-1:{ACCOUNT}:log-group:/aws/codebuild/{PHYSICAL}", f"arn:aws:logs:us-east-1:{ACCOUNT}:log-group:/aws/codebuild/{PHYSICAL}:*"],
        )
        self.assertEqual(new[1]["Resource"], f"arn:aws:codebuild:us-east-1:{ACCOUNT}:report-group/{PHYSICAL}-*")
