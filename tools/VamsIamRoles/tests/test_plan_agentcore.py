"""AgentCore runtime references in the CAD STEP agent invoke role (issue #2758).

The statement is the one a synth of the every-pipeline configuration writes. `Fn::GetAtt AgentRuntimeArn` is
`arn:<partition>:bedrock-agentcore:<region>:<account>:runtime/<agentRuntimeId>` and the id is `<AgentRuntimeName>-` plus
10 alphanumeric characters (the `agentRuntimeArn` and `agentRuntimeId` patterns of GetAgentRuntime; the `runtime` and
`runtime-endpoint` resource types of the Service Authorization Reference for Amazon Bedrock AgentCore; the CloudFormation
`Ref` example `MyRuntime-a1b2c3d4e5`). VAMS sets the name as a literal, so the pattern keeps it.
"""

from __future__ import annotations

from helpers import ACCOUNT, TempDirCase, load, role, run_cli, write_bundle
from vams_iam_roles.finalize import iam_glob

STACK = "vams-core-example-us-east-1"
RUNTIME = f"{STACK}/PipelineBuilder/CadStepAgentBuilderNestedStack/CadStepAgentPipeline/CadStepAgentAgentCore/Runtime"
NAME = "vams_cad_step_agent_e6d5f9d445"
RUNTIME_ID = f"{NAME}-aBc123dEf4"
STATEMENT = {
    "Action": "bedrock-agentcore:InvokeAgentRuntime",
    "Effect": "Allow",
    "Resource": [f"({RUNTIME}.AgentRuntimeArn)", f"({RUNTIME}.AgentRuntimeArn)/runtime-endpoint/*"],
}
BASE = f"arn:aws:bedrock-agentcore:us-east-1:{ACCOUNT}:runtime/"


class AgentCorePlanTests(TempDirCase):
    def plan(self, properties: dict | None = None, resource_type: str = "AWS::BedrockAgentCore::Runtime") -> tuple[int, str, dict | None]:
        resources = {RUNTIME: {"Type": resource_type, "id": "Runtime1", "Properties": {"AgentRuntimeName": NAME} if properties is None else properties}}
        write_bundle(self.tmp / "b", [role(f"{STACK}/Role", [STATEMENT])], resources)
        out = self.tmp / "plan.json"
        code, _o, err = run_cli("plan", str(self.tmp / "b"), "--out", str(out))
        return code, err, (load(out) if code == 0 else None)

    def test_the_invoke_resources_resolve_to_the_runtime_and_its_endpoints(self):
        code, err, plan = self.plan()
        self.assertEqual(code, 0, err)
        (statement,) = plan["roles"][0]["statements"]
        self.assertEqual(statement["Resource"], [f"{BASE}{NAME}-??????????", f"{BASE}{NAME}-??????????/runtime-endpoint/*"])

    def test_the_pattern_matches_the_real_runtime_arn_and_nothing_outside_it(self):
        _code, _err, plan = self.plan()
        runtime_pattern, endpoint_pattern = plan["roles"][0]["statements"][0]["Resource"]
        self.assertTrue(iam_glob(runtime_pattern, f"{BASE}{RUNTIME_ID}"))
        self.assertTrue(iam_glob(endpoint_pattern, f"{BASE}{RUNTIME_ID}/runtime-endpoint/DEFAULT"))
        real = f"{BASE}{RUNTIME_ID}"
        near_misses = {
            "another account": real.replace(ACCOUNT, "222222222222"),
            "another partition": real.replace("arn:aws:", "arn:aws-us-gov:"),
            "another Region": real.replace("us-east-1", "eu-west-1"),
            "another service": real.replace("bedrock-agentcore", "bedrock"),
            "another runtime name": f"{BASE}other_agent-aBc123dEf4",
            "a longer name with the same start": f"{BASE}{NAME}x-aBc123dEf4",
            "an id of the wrong length": f"{BASE}{NAME}-aBc123dEf45",
            "a short id": f"{BASE}{NAME}-aBc123dEf",
            "a wildcard": f"{BASE}*",
            "another resource type": f"arn:aws:bedrock-agentcore:us-east-1:{ACCOUNT}:memory/{RUNTIME_ID}",
            "a gateway": f"arn:aws:bedrock-agentcore:us-east-1:{ACCOUNT}:gateway/{RUNTIME_ID}",
        }
        for label, arn in near_misses.items():
            self.assertFalse(iam_glob(runtime_pattern, arn), label)
        for label, arn in {
            "another account": f"{BASE}{RUNTIME_ID}/runtime-endpoint/DEFAULT".replace(ACCOUNT, "222222222222"),
            "another partition": f"{BASE}{RUNTIME_ID}/runtime-endpoint/DEFAULT".replace("arn:aws:", "arn:aws-us-gov:"),
            "another Region": f"{BASE}{RUNTIME_ID}/runtime-endpoint/DEFAULT".replace("us-east-1", "eu-west-1"),
            "another runtime": f"{BASE}other_agent-aBc123dEf4/runtime-endpoint/DEFAULT",
            "the runtime itself": real,
        }.items():
            self.assertFalse(iam_glob(endpoint_pattern, arn), label)

    def test_a_runtime_without_a_literal_name_is_refused(self):
        for properties in ({}, {"AgentRuntimeName": "${Token[TOKEN.12]}"}, {"AgentRuntimeName": "name*"}, {"AgentRuntimeName": "bad-name"}, {"AgentRuntimeName": "1starts_with_digit"}, {"AgentRuntimeName": "a" * 49}):
            code, err, _plan = self.plan(properties)
            self.assertEqual(code, 3, properties)
            self.assertIn("needs a literal name in the template", err)

    def test_another_agentcore_type_or_attribute_is_still_refused(self):
        code, err, _plan = self.plan(resource_type="AWS::BedrockAgentCore::Gateway")
        self.assertEqual(code, 3)
        self.assertIn("no rule for AWS::BedrockAgentCore::Gateway attribute AgentRuntimeArn", err)
        statement = {"Action": "bedrock-agentcore:InvokeAgentRuntime", "Effect": "Allow", "Resource": f"({RUNTIME}.AgentRuntimeId)"}
        write_bundle(self.tmp / "c", [role(f"{STACK}/Role", [statement])], {RUNTIME: {"Type": "AWS::BedrockAgentCore::Runtime", "id": "Runtime1", "Properties": {"AgentRuntimeName": NAME}}})
        code, _o, err = run_cli("plan", str(self.tmp / "c"), "--out", str(self.tmp / "c.json"))
        self.assertEqual(code, 3)
        self.assertIn("no rule for AWS::BedrockAgentCore::Runtime attribute AgentRuntimeId", err)

    def test_the_partition_account_and_region_come_from_the_stack(self):
        resources = {RUNTIME: {"Type": "AWS::BedrockAgentCore::Runtime", "id": "Runtime1", "Properties": {"AgentRuntimeName": NAME}}}
        write_bundle(self.tmp / "g", [role(f"{STACK}/Role", [STATEMENT])], resources, account="333333333333", region="us-gov-west-1")
        out = self.tmp / "g.json"
        code, _o, err = run_cli("plan", str(self.tmp / "g"), "--out", str(out), "--partition", "aws-us-gov")
        self.assertEqual(code, 0, err)
        (statement,) = load(out)["roles"][0]["statements"]
        self.assertEqual(statement["Resource"][0], f"arn:aws-us-gov:bedrock-agentcore:us-gov-west-1:333333333333:runtime/{NAME}-??????????")
