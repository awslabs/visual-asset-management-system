"""The `ecs:RunTask` resource token in the ModelOps state machine role (issue #2758).

CDK's Step Functions ECS task writes the resource as `arn:<partition>:ecs:<region>:<account>:task-definition/<family>:*`
with six tokens (partition, service, Region, account, resource type, family) and nothing else; the statement below is the
one a synth writes. The task definition ARN form is `arn:<partition>:ecs:<region>:<account>:task-definition/<family>:<revision>`
(resource type `task-definition` of the Service Authorization Reference for Amazon Elastic Container Service). The tool
takes the family from the literal `Family` of the one task definition built next to the role.
"""

from __future__ import annotations

from helpers import ACCOUNT, TempDirCase, load, role, run_cli, write_bundle
from vams_iam_roles.finalize import iam_glob

STACK = "vams-core-example-us-east-1"
ROLE = f"{STACK}/PipelineBuilder/ModelOpsNestedStack/ModelOps/ModelOpsProcessing-StateMachine/Role"
TASK_DEFINITION = f"{STACK}/PipelineBuilder/ModelOpsNestedStack/ModelOps/ModelOpsTaskDefinition/Resource"
OTHER_PIPELINE = f"{STACK}/PipelineBuilder/OtherNestedStack/Other/OtherTaskDefinition/Resource"
FAMILY = "vamst1commercialPipelineBuilderModelOpsNestedStackModelOpsModelOpsTaskDefinition46C60F12"
TOKENS = "arn:${Token[TOKEN.7543]}:${Token[TOKEN.7544]}:${Token[TOKEN.7545]}:${Token[TOKEN.7546]}:${Token[TOKEN.7549]}/${Token[TOKEN.7550]}:*"
RUN_TASK = {"Action": "ecs:RunTask", "Effect": "Allow", "Resource": TOKENS}
EXPECTED = f"arn:aws:ecs:us-east-1:{ACCOUNT}:task-definition/{FAMILY}:*"


def task_definition(properties: dict | None = None, resource_id: str = "ModelOpsTaskDefinition1") -> dict:
    return {"Type": "AWS::ECS::TaskDefinition", "id": resource_id, "Properties": {"Family": FAMILY} if properties is None else properties}


class EcsRunTaskPlanTests(TempDirCase):
    def plan(self, statements: list, resources: dict | None = None) -> tuple[int, str, dict | None]:
        write_bundle(self.tmp / "b", [role(ROLE, statements)], {TASK_DEFINITION: task_definition()} if resources is None else resources)
        out = self.tmp / "plan.json"
        code, _o, err = run_cli("plan", str(self.tmp / "b"), "--out", str(out))
        return code, err, (load(out) if code == 0 else None)

    def test_the_run_task_resource_resolves_to_the_task_definition_family_of_the_pipeline(self):
        code, err, plan = self.plan([RUN_TASK])
        self.assertEqual(code, 0, err)
        (statement,) = plan["roles"][0]["statements"]
        self.assertEqual(statement["Resource"], EXPECTED)
        self.assertNotIn("Token[", str(plan))
        self.assertTrue(any(f["kind"] == "ecs-run-task-definition" for f in plan["roles"][0]["findings"]))

    def test_the_pattern_matches_every_revision_of_the_family_and_nothing_else(self):
        _code, _err, plan = self.plan([RUN_TASK])
        pattern = plan["roles"][0]["statements"][0]["Resource"]
        real = f"arn:aws:ecs:us-east-1:{ACCOUNT}:task-definition/{FAMILY}:17"
        self.assertTrue(iam_glob(pattern, real))
        self.assertTrue(iam_glob(pattern, f"arn:aws:ecs:us-east-1:{ACCOUNT}:task-definition/{FAMILY}:1"))
        near_misses = {
            "another account": real.replace(ACCOUNT, "222222222222"),
            "another partition": real.replace("arn:aws:", "arn:aws-us-gov:"),
            "another Region": real.replace("us-east-1", "eu-west-1"),
            "another service": real.replace(":ecs:", ":batch:"),
            "another family": f"arn:aws:ecs:us-east-1:{ACCOUNT}:task-definition/other-family:17",
            "a longer family with the same start": f"arn:aws:ecs:us-east-1:{ACCOUNT}:task-definition/{FAMILY}x:17",
            "a wildcard family": f"arn:aws:ecs:us-east-1:{ACCOUNT}:task-definition/*",
            "a task, not a task definition": f"arn:aws:ecs:us-east-1:{ACCOUNT}:task/cluster/0123456789abcdef",
            "a cluster": f"arn:aws:ecs:us-east-1:{ACCOUNT}:cluster/{FAMILY}",
            "no revision": f"arn:aws:ecs:us-east-1:{ACCOUNT}:task-definition/{FAMILY}",
        }
        for label, arn in near_misses.items():
            self.assertFalse(iam_glob(pattern, arn), label)

    def test_only_the_run_task_action_alone_is_resolved(self):
        for actions in (["ecs:StopTask"], ["ecs:RunTask", "ecs:StopTask"], ["ecs:*"], ["*"], ["ecs:Run*"], ["iam:PassRole"], ["ecs:RegisterTaskDefinition"]):
            code, err, _plan = self.plan([{"Action": actions if len(actions) > 1 else actions[0], "Effect": "Allow", "Resource": TOKENS}])
            self.assertEqual(code, 3, actions)
            self.assertIn("unresolved CDK token in a resource of", err)

    def test_a_not_action_statement_is_refused(self):
        """`NotAction` names what the statement does not allow, so it says nothing about the resource: never resolved."""
        cases = {
            "NotAction": {"NotAction": "ecs:RunTask", "Effect": "Allow", "Resource": TOKENS},
            "NotAction as a list": {"NotAction": ["ecs:RunTask"], "Effect": "Allow", "Resource": TOKENS},
            "Action and NotAction": {"Action": "ecs:RunTask", "NotAction": "ecs:StopTask", "Effect": "Allow", "Resource": TOKENS},
        }
        for label, statement in cases.items():
            code, err, plan = self.plan([statement])
            self.assertEqual(code, 3, label)
            self.assertIsNone(plan, label)
            self.assertIn("unresolved CDK token in a resource of", err, label)
            self.assertNotIn("task-definition/", err, label)

    def test_only_the_exact_six_token_shape_is_resolved(self):
        shapes = {
            "five tokens": "arn:${Token[TOKEN.1]}:${Token[TOKEN.2]}:${Token[TOKEN.3]}:${Token[TOKEN.4]}:task-definition/${Token[TOKEN.5]}:*",
            "a literal region": "arn:${Token[TOKEN.1]}:${Token[TOKEN.2]}:us-east-1:${Token[TOKEN.4]}:${Token[TOKEN.5]}/${Token[TOKEN.6]}:*",
            "a literal account": f"arn:${{Token[TOKEN.1]}}:${{Token[TOKEN.2]}}:${{Token[TOKEN.3]}}:{ACCOUNT}:${{Token[TOKEN.5]}}/${{Token[TOKEN.6]}}:*",
            "a literal service": "arn:${Token[TOKEN.1]}:ecs:${Token[TOKEN.3]}:${Token[TOKEN.4]}:${Token[TOKEN.5]}/${Token[TOKEN.6]}:*",
            "a fixed revision": "arn:${Token[TOKEN.1]}:${Token[TOKEN.2]}:${Token[TOKEN.3]}:${Token[TOKEN.4]}:${Token[TOKEN.5]}/${Token[TOKEN.6]}:7",
            "a trailing part": TOKENS + "/extra",
            "no revision part": "arn:${Token[TOKEN.1]}:${Token[TOKEN.2]}:${Token[TOKEN.3]}:${Token[TOKEN.4]}:${Token[TOKEN.5]}/${Token[TOKEN.6]}",
            "a token that is the whole value": "${Token[TOKEN.1]}",
            "a wildcard": "*",
        }
        for label, resource in shapes.items():
            code, _err, _plan = self.plan([{"Action": "ecs:RunTask", "Effect": "Allow", "Resource": resource}])
            self.assertEqual(code, 3 if "Token" in resource else 0, label)

    def test_a_task_definition_that_is_not_certain_refuses_the_statement(self):
        cases = {
            "no task definition": {},
            "a token family": {TASK_DEFINITION: task_definition({"Family": "${Token[TOKEN.9]}"})},
            "no family": {TASK_DEFINITION: task_definition({})},
            "a wildcard family": {TASK_DEFINITION: task_definition({"Family": "family*"})},
            "a family with a colon": {TASK_DEFINITION: task_definition({"Family": "family:1"})},
            "two task definitions of the pipeline": {
                TASK_DEFINITION: task_definition(),
                f"{STACK}/PipelineBuilder/ModelOpsNestedStack/ModelOps/SecondTaskDefinition/Resource": task_definition({"Family": "second"}, "Second1"),
            },
            "only a task definition of another pipeline": {OTHER_PIPELINE: task_definition({"Family": "other"}, "Other1")},
        }
        for label, resources in cases.items():
            code, err, _plan = self.plan([RUN_TASK], resources)
            self.assertEqual(code, 3, label)
            self.assertIn("ecs:RunTask task definition is a CDK token", err, label)

    def test_a_task_definition_of_another_pipeline_is_not_used_when_the_own_one_exists(self):
        resources = {TASK_DEFINITION: task_definition(), OTHER_PIPELINE: task_definition({"Family": "other"}, "Other1")}
        code, err, plan = self.plan([RUN_TASK], resources)
        self.assertEqual(code, 0, err)
        self.assertEqual(plan["roles"][0]["statements"][0]["Resource"], EXPECTED)

    def test_the_partition_account_and_region_come_from_the_stack(self):
        write_bundle(self.tmp / "g", [role(ROLE, [RUN_TASK])], {TASK_DEFINITION: task_definition()}, account="333333333333", region="us-gov-west-1")
        out = self.tmp / "g.json"
        code, _o, err = run_cli("plan", str(self.tmp / "g"), "--out", str(out), "--partition", "aws-us-gov")
        self.assertEqual(code, 0, err)
        self.assertEqual(load(out)["roles"][0]["statements"][0]["Resource"], f"arn:aws-us-gov:ecs:us-gov-west-1:333333333333:task-definition/{FAMILY}:*")
