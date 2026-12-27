"""What the review file and --fail-on-wildcard surface, and the rules that guess."""

import unittest

from helpers import GOLDEN, TempDirCase, load, role, run_cli, write_bundle
from vams_iam_roles.resolver import NO_RESOURCE_LEVEL_ACTIONS, statement_findings

STACK = "vams-core-example-us-east-1"
ACCOUNT_PREFIX = "arn:aws:{service}:us-east-1:111111111111:"


def kinds(statements):
    return sorted((f.kind, f.severity) for f in statement_findings(statements))


def stmt(resource, action="x:Y", effect="Allow"):
    return {"Effect": effect, "Action": action, "Resource": resource}


class FindingKindTests(unittest.TestCase):
    def test_a_leading_wildcard_is_a_review_finding(self):
        for value in (
            "arn:aws:lambda:us-east-1:111111111111:function:*vams*",
            "arn:aws:logs:us-east-1:111111111111:log-group:*vams*:*",
            "arn:aws:events:us-east-1:111111111111:event-bus/*vams*",
            "arn:aws:ssm:us-east-1:111111111111:parameter/*vams*",
            "arn:aws:states:us-east-1:111111111111:execution:*vams*",
            "arn:aws:sqs:us-east-1:111111111111:*vams*",
            "arn:aws:s3:::*example*",
        ):
            self.assertEqual(kinds([stmt(value)]), [("leading-wildcard", "review")], value)

    def test_a_wildcard_region_or_account_is_a_review_finding(self):
        self.assertEqual(kinds([stmt("arn:aws:bedrock:*::foundation-model/amazon.titan-embed-text-v2:0")]), [("leading-wildcard", "review")])

    def test_a_type_wide_scope_is_a_review_finding(self):
        for value in (
            "arn:aws:aoss:us-east-1:111111111111:collection/*",
            "arn:aws:kms:us-east-1:111111111111:key/*",
            "arn:aws:cloudfront::111111111111:distribution/*",
            "arn:aws:wafv2:us-east-1:111111111111:*/webacl/*",
            "arn:aws:ecr:us-east-1:111111111111:repository/*",
            "arn:aws:codebuild:us-east-1:111111111111:project/*",
            "arn:aws:batch:us-east-1:111111111111:job-queue/*",
            "arn:aws:cognito-idp:us-east-1:111111111111:userpool/us-east-1_*",
        ):
            self.assertEqual(kinds([stmt(value)]), [("type-wide", "review")], value)

    def test_an_anchored_name_is_only_a_pattern(self):
        for value in (
            f"arn:aws:dynamodb:us-east-1:111111111111:table/{STACK}-*",
            f"arn:aws:dynamodb:us-east-1:111111111111:table/{STACK}-*/index/*",
            f"arn:aws:s3:::{STACK}-*/*",
            "arn:aws:lambda:us-east-1:111111111111:function:vams-*",
        ):
            self.assertEqual(kinds([stmt(value)]), [("pattern", "info")], value)

    def test_a_deny_on_a_wildcard_is_no_finding(self):
        self.assertEqual(kinds([stmt("*", "ec2:CreateNetworkInterface", effect="Deny")]), [])

    def test_actions_that_take_resource_types_are_not_on_the_allowlist(self):
        for action in ("ec2:CreateNetworkInterface", "ec2:DeleteNetworkInterface", "ec2:AssignPrivateIpAddresses", "ec2:UnassignPrivateIpAddresses", "iam:CreateServiceLinkedRole", "logs:CreateLogStream", "logs:PutLogEvents"):
            self.assertNotIn(action.lower(), NO_RESOURCE_LEVEL_ACTIONS, action)
            self.assertEqual(kinds([stmt("*", action)]), [("wildcard-resource-review", "review")], action)
        self.assertEqual(kinds([stmt("*", "ec2:DescribeVpcs")]), [("wildcard-resource-allowed", "info")])
        self.assertEqual(kinds([stmt("*", ["xray:PutTraceSegments", "xray:PutTelemetryRecords"])]), [("wildcard-resource-allowed", "info")])


class FailOnWildcardTests(TempDirCase):
    def run_plan(self, statements, *extra, resources=None):
        bundle = write_bundle(self.tmp / "b", [role(f"{STACK}/A/R", statements)], resources or {})
        out = self.tmp / "p.json"
        code, _o, err = run_cli("plan", str(bundle), "--out", str(out), *extra)
        return code, err, out

    def test_each_review_kind_changes_the_exit_code(self):
        cases = {
            "leading": [stmt("arn:aws:lambda:us-east-1:111111111111:function:*vams*")],
            "type-wide": [stmt("arn:aws:kms:us-east-1:111111111111:key/*")],
            "nameless": [stmt("arn:(PARTITION):iam::111111111111:role", "iam:PassRole")],
            "object": [stmt(["[object Object]"], "cloudformation:DescribeStacks")],
            "batch token": [stmt("arn:aws:batch:us-east-1:111111111111:job-queue/${Token[TOKEN.9]}", "batch:SubmitJob")],
            "sns token": [stmt("${Token[TOKEN.3]}", "sns:Publish")],
        }
        for name, statements in cases.items():
            with self.subTest(name):
                code, err, out = self.run_plan(statements)
                self.assertEqual(code, 0, err)
                code, err, out = self.run_plan(statements, "--fail-on-wildcard")
                self.assertEqual(code, 4, err)
                self.assertTrue(out.exists(), "the files are written so the findings can be read")

    def test_an_anchored_pattern_and_the_placeholder_do_not_fail_the_gate(self):
        code, err, _out = self.run_plan([stmt(f"arn:aws:s3:::{STACK}-*/*", "s3:GetObject")], "--fail-on-wildcard")
        self.assertEqual(code, 0, err)

    def test_the_review_file_lists_every_review_kind(self):
        self.run_plan([stmt("arn:aws:lambda:us-east-1:111111111111:function:*vams*"), stmt("arn:aws:kms:us-east-1:111111111111:key/*", "kms:Decrypt")])
        review = (self.tmp / "p.review.md").read_text(encoding="utf-8")
        self.assertIn("function:*vams*", review)
        self.assertIn("key/*", review)
        self.assertIn("Resource that starts with a wildcard", review)
        self.assertIn("Every resource of a type", review)

    def test_a_contains_plan_says_so_in_the_review_file(self):
        self.run_plan([stmt(f"arn:aws:s3:::{STACK}-*/*", "s3:GetObject")], "--scope-match", "contains")
        self.assertIn("--scope-match contains", (self.tmp / "p.review.md").read_text(encoding="utf-8"))
        self.run_plan([stmt(f"arn:aws:s3:::{STACK}-*/*", "s3:GetObject")])
        self.assertNotIn("--scope-match contains", (self.tmp / "p.review.md").read_text(encoding="utf-8"))


class GuessingRuleTests(TempDirCase):
    def plan(self, statements, resources):
        bundle = write_bundle(self.tmp / "b", [role(f"{STACK}/PipelineBuilder/CogPipeline/executeBatchJob/ServiceRole", statements)], resources)
        out = self.tmp / "p.json"
        code, _o, err = run_cli("plan", str(bundle), "--out", str(out))
        return code, err, (load(out) if out.exists() else None)

    def test_the_sns_rule_leaves_a_review_finding(self):
        code, err, plan = self.plan([stmt("${Token[TOKEN.3]}", "sns:Publish")], {})
        self.assertEqual(code, 0, err)
        self.assertIn("sns-asset-topic", [f["kind"] for f in plan["roles"][0]["findings"]])
        self.assertEqual(plan["roles"][0]["statements"][0]["Resource"], "arn:aws:sns:us-east-1:111111111111:AssetTopic*")

    def test_a_rule_that_reads_the_actions_applies_only_to_an_action_statement(self):
        """The DynamoDB index, SNS topic and Step Functions execution rules tell what a token is from the actions; a
        `NotAction` list names what the statement does not allow, so the same statement with `NotAction` is refused."""
        table = f"{STACK}/S/Table"
        machine = f"{STACK}/S/Machine"
        start = {"Effect": "Allow", "Action": "states:StartExecution", "Resource": f"({machine}.Ref)"}
        cases = {
            "dynamodb index": (
                {"Effect": "Allow", "Action": "dynamodb:Query", "Resource": [f"({table}/Resource.Arn)", "${Token[TOKEN.5]}"]},
                {f"{table}/Resource": {"Type": "AWS::DynamoDB::Table", "Properties": {"GlobalSecondaryIndexes": [{"IndexName": "i"}]}}},
                [],
            ),
            "sns topic": ({"Effect": "Allow", "Action": "sns:Publish", "Resource": "${Token[TOKEN.3]}"}, {}, []),
            "states execution": (
                {"Effect": "Allow", "Action": "states:DescribeExecution", "Resource": "arn:aws:states:us-east-1:111111111111:execution:${Token[TOKEN.7]}*"},
                {f"{machine}/Resource": {"Type": "AWS::StepFunctions::StateMachine", "Properties": {"StateMachineName": "vams-child"}}},
                [start],
            ),
        }
        for label, (statement, resources, siblings) in cases.items():
            with self.subTest(case=label):
                code, err, _plan = self.plan([statement, *siblings], resources)
                self.assertEqual(code, 0, f"{label}: the Action form resolves ({err})")
                not_action = {k: v for k, v in statement.items() if k != "Action"} | {"NotAction": statement["Action"]}
                code, err, _plan = self.plan([not_action, *siblings], resources)
                self.assertEqual(code, 3, label)
                self.assertIn("unresolved CDK token in a resource of", err)

    def test_a_batch_job_definition_named_in_the_template_keeps_its_name(self):
        resources = {
            f"{STACK}/PipelineBuilder/CogPipeline/BatchPipeline/PipelineBatchJobDefinition": {"Type": "AWS::Batch::JobDefinition", "Properties": {"JobDefinitionName": "CogJob_example"}},
            f"{STACK}/PipelineBuilder/OtherPipeline/BatchPipeline/PipelineBatchJobDefinition": {"Type": "AWS::Batch::JobDefinition", "Properties": {"JobDefinitionName": "OtherJob_example"}},
        }
        statements = [stmt(["arn:aws:batch:us-east-1:111111111111:job-queue/${Token[TOKEN.1]}", "arn:aws:batch:us-east-1:111111111111:job-definition/${Token[TOKEN.2]}*"], "batch:SubmitJob")]
        code, err, plan = self.plan(statements, resources)
        self.assertEqual(code, 0, err)
        found = plan["roles"][0]["statements"][0]["Resource"]
        self.assertIn("arn:aws:batch:us-east-1:111111111111:job-definition/CogJob_example*", found)
        self.assertIn("arn:aws:batch:us-east-1:111111111111:job-queue/*", found, "a queue without a literal name stays wide, with a finding")
        self.assertEqual([f["kind"] for f in plan["roles"][0]["findings"] if f["kind"] == "token-by-position"], ["token-by-position"])

    def test_two_job_definitions_at_the_same_depth_are_not_guessed(self):
        resources = {
            f"{STACK}/PipelineBuilder/CogPipeline/BatchA/Def": {"Type": "AWS::Batch::JobDefinition", "Properties": {"JobDefinitionName": "A"}},
            f"{STACK}/PipelineBuilder/CogPipeline/BatchB/Def": {"Type": "AWS::Batch::JobDefinition", "Properties": {"JobDefinitionName": "B"}},
        }
        code, err, plan = self.plan([stmt("arn:aws:batch:us-east-1:111111111111:job-definition/${Token[TOKEN.2]}*", "batch:SubmitJob")], resources)
        self.assertEqual(plan["roles"][0]["statements"][0]["Resource"], "arn:aws:batch:us-east-1:111111111111:job-definition/*")

    def test_a_whole_cloudfront_reference_is_the_account_fixed_arn_and_an_embedded_one_a_pattern(self):
        path = f"{STACK}/StaticWeb/Distribution"
        resources = {path + "/Resource": {"Type": "AWS::CloudFront::Distribution"}}
        code, err, plan = self.plan([stmt(f"({path}/Resource.Ref)", "cloudfront:GetDistribution"), stmt(f"arn:(PARTITION):cloudfront::111111111111:distribution/({path}/Resource.Ref)", "cloudfront:UpdateDistribution")], resources)
        self.assertEqual(code, 0, err)
        resources_out = {r for s in plan["roles"][0]["statements"] for r in ([s["Resource"]] if isinstance(s["Resource"], str) else s["Resource"])}
        self.assertEqual(resources_out, {"arn:aws:cloudfront::111111111111:distribution/*"})
        self.assertNotIn("*", resources_out)


class GoldenFindingTests(unittest.TestCase):
    def test_no_golden_plan_reports_a_deny_wildcard_as_a_finding(self):
        for cell in ("govcloud", "eusovereign"):
            plan = load(GOLDEN / cell / "expected" / "plan.json")
            for entry in plan["roles"]:
                for f in entry["findings"]:
                    if "statement" in f and entry["statements"][f["statement"]].get("Effect") == "Deny":
                        self.fail(f"{cell}: {entry['path']} reports a Deny statement")


if __name__ == "__main__":
    unittest.main()
