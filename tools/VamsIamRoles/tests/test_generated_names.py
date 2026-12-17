"""Generated physical names (issue #2615, live proof D3).

CloudFormation shortens the stack name part of a generated name (Lambda functions of a nested stack are named
`vams-core-<base>-us-east--<logical id>-<random>`, the stack name cut to 25 characters). The plan must scope
generated names by the rule CloudFormation really uses. The corpus is the list of physical names of a real
deployed stack tree (125 Lambda functions, 27 SQS queues, 6 S3 buckets, 67 tables, 6 topics, 4 state machines;
account masked, base name replaced by `corpus`).
"""

from __future__ import annotations

import fnmatch
import json
import re

from fakeaws import World
from helpers import FIXTURES, TempDirCase, load, role, run_cli, write_bundle
from vams_iam_roles import cli
from vams_iam_roles.finalize import exact_arns, rewrite_statements
from vams_iam_roles.resolver import GENERATED_NAME_FLOOR, STATE_MACHINE_LOGICAL_LIMIT, generated_prefix, secret_name_pattern

CORPUS = json.loads((FIXTURES / "corpus" / "physical-names.json").read_text(encoding="utf-8"))
ROOT = "vams-core-corpus-us-east-1"
ACCOUNT = "111111111111"

# (CFN type, report attribute, ARN prefix, service) for the generated-name types.
TYPES = {
    "AWS::Lambda::Function": ("Arn", f"arn:aws:lambda:us-east-1:{ACCOUNT}:function:"),
    "AWS::SQS::Queue": ("Arn", f"arn:aws:sqs:us-east-1:{ACCOUNT}:"),
    "AWS::S3::Bucket": ("Arn", "arn:aws:s3:::"),
    "AWS::DynamoDB::Table": ("Arn", f"arn:aws:dynamodb:us-east-1:{ACCOUNT}:table/"),
    "AWS::SNS::Topic": ("Ref", f"arn:aws:sns:us-east-1:{ACCOUNT}:"),
}


def iam_match(pattern: str, value: str) -> bool:
    """IAM wildcard match: `*` and `?` only, case sensitive (fnmatch without character classes)."""
    regex = "".join(".*" if ch == "*" else "." if ch == "?" else re.escape(ch) for ch in pattern)
    return re.fullmatch(regex, value) is not None


def physical(entry: dict) -> str:
    return entry["physicalId"].rsplit("/", 1)[-1].rsplit(":", 1)[-1]  # a queue URL or a topic ARN ends with the name


def corpus_of(cfn_type: str, explicit: bool = False) -> list[dict]:
    """Corpus entries of a type whose name CloudFormation generated (the name starts with the stack name)."""
    out = []
    for entry in CORPUS:
        if entry["type"] != cfn_type:
            continue
        name = physical(entry)
        if name.lower().startswith(ROOT.lower()[:25]):
            out.append(entry)
    return out


class CorpusPlanCase(TempDirCase):
    def plan_for(self, stack: str, cfn_type: str, logical: str = "Thing1") -> list[str]:
        """The Resource patterns the tool writes for one generated-name resource of `cfn_type` in `stack`."""
        attribute, _prefix = TYPES[cfn_type]
        path = f"{stack}/Nested/{logical}"
        report_role = role(
            f"{stack}/Role",
            [{"Effect": "Allow", "Action": "x:Y", "Resource": f"({path}.{attribute})"}],
        )
        bundle = write_bundle(self.tmp / f"b-{abs(hash((stack, cfn_type)))}", [report_role], {f"{path}/Resource": {"Type": cfn_type, "id": logical}}, stack=stack)
        out = self.tmp / "plan.json"
        code, _o, err = run_cli("plan", str(bundle), "--out", str(out))
        self.assertEqual(code, 0, err)
        patterns = []
        for entry in load(out)["roles"]:
            for statement in entry["statements"]:
                resource = statement["Resource"]
                patterns += resource if isinstance(resource, list) else [resource]
        self.assertTrue(patterns, cfn_type)
        return patterns


class CorpusTests(CorpusPlanCase):
    def test_corpus_has_the_documented_shape(self):
        counts = {t: len([e for e in CORPUS if e["type"] == t]) for t in TYPES}
        self.assertEqual(counts["AWS::Lambda::Function"], 125)
        self.assertEqual(counts["AWS::SQS::Queue"], 27)
        self.assertEqual(counts["AWS::S3::Bucket"], 6)
        self.assertEqual(counts["AWS::DynamoDB::Table"], 67)
        self.assertEqual(counts["AWS::SNS::Topic"], 6)

    def test_every_generated_name_of_the_corpus_matches_the_pattern_the_tool_writes(self):
        for cfn_type, (_attribute, prefix) in TYPES.items():
            entries = corpus_of(cfn_type)
            self.assertGreater(len(entries), 5, cfn_type)
            patterns = self.plan_for(ROOT, cfn_type)
            for entry in entries:
                name = physical(entry)
                arn = prefix + (name.lower() if cfn_type == "AWS::S3::Bucket" else name)
                self.assertTrue(
                    any(iam_match(pattern, arn) for pattern in patterns),
                    f"{cfn_type} {name} is matched by none of {patterns}",
                )

    def test_the_lambda_pattern_matches_the_real_shortened_names(self):
        patterns = self.plan_for(ROOT, "AWS::Lambda::Function")
        self.assertIn(f"arn:aws:lambda:us-east-1:{ACCOUNT}:function:vams-core-corpus-us-east-*", patterns)
        shortened = f"arn:aws:lambda:us-east-1:{ACCOUNT}:function:vams-core-corpus-us-east--PopulateS3AssetBucketsTa-sq5S6my4FoCa"
        self.assertTrue(any(iam_match(p, shortened) for p in patterns))
        # the pattern the old code wrote (`<stack name>-*`) does not match it: the live proof failed here
        self.assertFalse(iam_match(f"arn:aws:lambda:us-east-1:{ACCOUNT}:function:{ROOT}-*", shortened))

    def test_every_pattern_stays_in_the_deployment_it_was_made_for(self):
        """A stack with another base name must not be matched, and must not match this one."""
        for other_base in ("corpus2", "corpu", "corpusx", "other"):
            other = f"vams-core-{other_base}-us-east-1"
            for cfn_type, (_attribute, prefix) in TYPES.items():
                mine = self.plan_for(ROOT, cfn_type)
                theirs = self.plan_for(other, cfn_type)
                for entry in corpus_of(cfn_type):
                    name = physical(entry)
                    foreign = re.sub(r"^vams-core-corpus-", f"vams-core-{other_base}-", name, flags=re.I)
                    for pattern in theirs:
                        self.assertFalse(iam_match(pattern, prefix + name.lower() if cfn_type.endswith("Bucket") else prefix + name), f"{other} pattern {pattern} matches {name}")
                    for pattern in mine:
                        self.assertFalse(iam_match(pattern, prefix + (foreign.lower() if cfn_type.endswith("Bucket") else foreign)), f"{ROOT} pattern {pattern} matches {foreign}")

    def test_the_state_machine_name_of_the_corpus_matches(self):
        generated = [e for e in CORPUS if e["type"] == "AWS::StepFunctions::StateMachine" and not physical(e).endswith(ROOT)]
        self.assertTrue(generated)
        for entry in generated:
            path = f"{ROOT}/Nested/{entry['logicalId']}"
            report_role = role(f"{ROOT}/Role", [{"Effect": "Allow", "Action": "states:StartExecution", "Resource": f"({path}.Ref)"}])
            bundle = write_bundle(self.tmp / f"sm-{entry['logicalId'][:20]}", [report_role], {f"{path}/Resource": {"Type": "AWS::StepFunctions::StateMachine", "id": entry["logicalId"]}}, stack=ROOT)
            out = self.tmp / "sm.json"
            self.assertEqual(run_cli("plan", str(bundle), "--out", str(out))[0], 0)
            resources = [r for e in load(out)["roles"] for s in e["statements"] for r in ([s["Resource"]] if isinstance(s["Resource"], str) else s["Resource"])]
            self.assertTrue(any(iam_match(r, entry["physicalId"]) for r in resources), (entry["physicalId"], resources))


class RuleTests(CorpusPlanCase):
    def test_prefix_rule(self):
        # a stack name up to the floor keeps `<stack>-*`; a longer one is cut to the floor
        self.assertEqual(generated_prefix("vams-core-a-us-east-1", 25), "vams-core-a-us-east-1-*")
        self.assertEqual(generated_prefix("x" * 25, 25), "x" * 25 + "-*")
        self.assertEqual(generated_prefix("x" * 26, 25), "x" * 25 + "*")
        self.assertEqual(GENERATED_NAME_FLOOR, {"lambda": 25, "sqs": 33, "s3": 25})

    def test_model_of_the_shortened_name_for_a_long_stack_name(self):
        """Model of the CloudFormation rule (stack part >= ceil((limit - 14) / 2)) for names the corpus cannot show:
        a long base name makes the SQS and S3 patterns shorter than the stack name."""
        base = "a-long-base-name-of-twenty"
        stack = f"vams-core-{base}-us-east-1"
        nested = stack + "-StorageResourcesBuilderNestedStackStorageResourcesBuilderNe-1RLZH1HXOYKK0"
        for cfn_type, limit in (("AWS::SQS::Queue", 80), ("AWS::Lambda::Function", 63), ("AWS::S3::Bucket", 63)):
            for logical in ("Q", "SomeQueueName" * 4, "X" * 90):
                kept = logical[: (limit - 14) // 2]  # the logical id gets at most half of what the fixed characters leave
                part = limit - 14 - len(kept)  # the stack part keeps the rest
                name = f"{nested[:part]}-{kept}-aB3dE5gH7jK9"
                self.assertLessEqual(len(name), limit)
                if cfn_type == "AWS::S3::Bucket":
                    name = name.lower()
                patterns = self.plan_for(stack, cfn_type)
                arn = TYPES[cfn_type][1] + name
                self.assertTrue(any(iam_match(p, arn) for p in patterns), (cfn_type, name, patterns))

    def test_a_tall_state_machine_logical_id_is_cut_not_widened(self):
        long_id = "S" * (STATE_MACHINE_LOGICAL_LIMIT + 5)
        path = f"{ROOT}/Nested/{long_id}"
        report_role = role(f"{ROOT}/Role", [{"Effect": "Allow", "Action": "states:StartExecution", "Resource": f"({path}.Ref)"}])
        bundle = write_bundle(self.tmp / "long", [report_role], {f"{path}/Resource": {"Type": "AWS::StepFunctions::StateMachine", "id": long_id}}, stack=ROOT)
        out = self.tmp / "long.json"
        self.assertEqual(run_cli("plan", str(bundle), "--out", str(out))[0], 0)
        text = json.dumps(load(out))
        self.assertIn(f"stateMachine:{'S' * 33}*", text)
        self.assertNotIn('stateMachine:*"', text)


NAMED_ENTRIES = [e for e in CORPUS if e["type"] == "AWS::SecretsManager::Secret"]


class SecretNameTests(CorpusPlanCase):
    """CloudFormation cuts a generated secret name to 27 logical id characters (issue #2773)."""

    def name_patterns(self, logical: str, properties: dict | None = None) -> list[str]:
        path = f"{ROOT}/Nested/{logical}"
        report_role = role(f"{ROOT}/Role", [{"Effect": "Allow", "Action": "secretsmanager:PutSecretValue", "Resource": f"({path}.Ref)"}])
        resource = {"Type": "AWS::SecretsManager::Secret", "id": logical}
        if properties:
            resource["Properties"] = properties
        bundle = write_bundle(self.tmp / f"sec-{abs(hash((logical, str(properties))))}", [report_role], {f"{path}/Resource": resource}, stack=ROOT)
        out = self.tmp / "sec.json"
        code, _o, err = run_cli("plan", str(bundle), "--out", str(out))
        self.assertEqual(code, 0, err)
        return [r for e in load(out)["roles"] for s in e["statements"] for r in ([s["Resource"]] if isinstance(s["Resource"], str) else s["Resource"])]

    def test_the_real_generated_secret_names_match(self):
        self.assertEqual(len(NAMED_ENTRIES), 2)
        for entry in NAMED_ENTRIES:
            patterns = self.name_patterns(entry["logicalId"])
            self.assertTrue(any(iam_match(p, entry["physicalId"]) for p in patterns), (entry["physicalId"], patterns))

    def test_the_whole_logical_id_pattern_of_the_old_tool_fails_on_them(self):
        for entry in NAMED_ENTRIES:
            old = f"arn:aws:secretsmanager:us-east-1:{ACCOUNT}:secret:" + re.sub(r"[0-9A-F]{8}$", "", entry["logicalId"]) + "*"
            self.assertFalse(iam_match(old, entry["physicalId"]), old)

    def test_the_pattern_keeps_27_characters_and_a_short_id_whole(self):
        self.assertEqual(self.name_patterns("ImageTo3dPipelineImageTo3dHfTokenSecret0F1E2D3C"), [f"arn:aws:secretsmanager:us-east-1:{ACCOUNT}:secret:ImageTo3dPipelineImageTo3dH*"])
        self.assertEqual(self.name_patterns("PagingTokenSecretABCD1234"), [f"arn:aws:secretsmanager:us-east-1:{ACCOUNT}:secret:PagingTokenSecret*"])
        self.assertEqual(self.name_patterns("A" * 27 + "0F1E2D3C"), [f"arn:aws:secretsmanager:us-east-1:{ACCOUNT}:secret:{'A' * 27}*"])

    def test_near_misses_stay_refused(self):
        entry = NAMED_ENTRIES[0]
        patterns = self.name_patterns(entry["logicalId"])
        name = entry["physicalId"].rsplit(":", 1)[-1]
        for other in (
            f"arn:aws:secretsmanager:us-east-1:222222222222:secret:{name}",  # another account
            f"arn:aws:secretsmanager:us-west-2:{ACCOUNT}:secret:{name}",  # another Region
            f"arn:aws-us-gov:secretsmanager:us-east-1:{ACCOUNT}:secret:{name}",  # another partition
            f"arn:aws:secretsmanager:us-east-1:{ACCOUNT}:secret:CosmosPredictPipelineCosmos-kehOnbNC5ngX-H81pZS",  # another secret
            f"arn:aws:secretsmanager:us-east-1:{ACCOUNT}:secret:ImageTo3dPipelineImageTo3-C63izihcTS2K-ap2puv",  # shorter prefix
            f"arn:aws:ssm:us-east-1:{ACCOUNT}:parameter/{name}",  # another service
        ):
            self.assertFalse(any(iam_match(p, other) for p in patterns), other)

    def test_a_literal_name_is_kept(self):
        patterns = self.name_patterns("TokenSecretABCD1234", {"Name": "vams/hf-token"})
        self.assertEqual(patterns, [f"arn:aws:secretsmanager:us-east-1:{ACCOUNT}:secret:vams/hf-token-??????"])
        self.assertTrue(iam_match(patterns[0], f"arn:aws:secretsmanager:us-east-1:{ACCOUNT}:secret:vams/hf-token-a1B2c3"))
        self.assertFalse(iam_match(patterns[0], f"arn:aws:secretsmanager:us-east-1:{ACCOUNT}:secret:vams/hf-token2-a1B2c3"))

    def test_every_secret_name_character_is_kept(self):
        name = "aZ09/_+=.@-" + "n" * 501  # every character Secrets Manager allows, 512 in all
        self.assertEqual(self.name_patterns("TokenSecretABCD1234", {"Name": name}), [f"arn:aws:secretsmanager:us-east-1:{ACCOUNT}:secret:{name}-??????"])

    def plan_code(self, properties: dict) -> tuple[int, str]:
        path = f"{ROOT}/Nested/TokenSecretABCD1234"
        report_role = role(f"{ROOT}/Role", [{"Effect": "Allow", "Action": "secretsmanager:GetSecretValue", "Resource": f"({path}.Ref)"}])
        bundle = write_bundle(self.tmp / f"bad-{abs(hash(json.dumps(properties, sort_keys=True)))}", [report_role], {f"{path}/Resource": {"Type": "AWS::SecretsManager::Secret", "id": "TokenSecretABCD1234", "Properties": properties}}, stack=ROOT)
        out = self.tmp / "bad.json"
        code, _o, err = run_cli("plan", str(bundle), "--out", str(out))
        return code, err

    def test_a_name_outside_the_secret_name_characters_or_not_literal_is_refused(self):
        """A literal `Name` with a wildcard would widen the scope, and a name that is a token or an intrinsic gives nothing
        certain to scope to: both are exit 3 (no rule applies)."""
        cases = {
            "a wildcard": {"Name": "vams/*"},
            "a question mark": {"Name": "vams/hf-?"},
            "a space": {"Name": "vams hf"},
            "a colon": {"Name": "vams:hf"},
            "513 characters": {"Name": "n" * 513},
            "an empty name": {"Name": ""},
            "a token": {"Name": "${Token[TOKEN.12]}"},
            "a token inside a literal": {"Name": "vams/${Token[TOKEN.12]}"},
            "a Ref": {"Name": {"Ref": "AWS::StackName"}},
            "a Fn::Join": {"Name": {"Fn::Join": ["", [{"Ref": "AWS::StackName"}, "-hf-token"]]}},
        }
        for label, properties in cases.items():
            with self.subTest(case=label):
                code, err = self.plan_code(properties)
                self.assertEqual(code, 3, label)
                self.assertIn("AWS::SecretsManager::Secret attribute Ref needs a literal name", err)
        self.assertEqual(self.plan_code({"Description": "no Name"})[0], 0, "a secret without a Name keeps the generated-name pattern")


class SecretFinalizeTests(TempDirCase):
    """`finalize` replaces the generated secret name pattern by the deployed secret's ARN (follow-up of #2773).

    The pattern keeps the logical id cut to 27 characters, so a logical id longer than that (the Hugging Face token
    secrets of the GPU pipelines are 47 characters) is not in the pattern: the cut is what `finalize` matches it by.
    """

    LOGICAL = "ImageTo3dPipelineImageTo3dHfTokenSecret0F1E2D3C"  # 47 characters, the corpus secret
    OWN = f"arn:aws:secretsmanager:us-east-1:{ACCOUNT}:secret:ImageTo3dPipelineImageTo3dH-C63izihcTS2K-ap2puv"
    OTHER_DEPLOYMENT = f"arn:aws:secretsmanager:us-east-1:{ACCOUNT}:secret:ImageTo3dPipelineImageTo3dH-Q9wErTyUiOpA-Zx81cV"

    def pattern(self) -> str:
        return f"arn:aws:secretsmanager:us-east-1:{ACCOUNT}:secret:{secret_name_pattern(self.LOGICAL)}"

    def test_the_logical_id_is_47_characters_and_the_pattern_matches_both_deployments(self):
        self.assertEqual(len(self.LOGICAL), 47)
        self.assertTrue(iam_match(self.pattern(), self.OWN))
        self.assertTrue(iam_match(self.pattern(), self.OTHER_DEPLOYMENT), "before finalize the pattern also reaches another deployment's secret")

    def test_finalize_replaces_the_pattern_by_the_deployed_secret_only(self):
        resources = [{"type": "AWS::SecretsManager::Secret", "logical": self.LOGICAL, "physical": self.OWN, "region": "us-east-1"}]
        statements = [{"Effect": "Allow", "Action": ["secretsmanager:DescribeSecret", "secretsmanager:GetSecretValue"], "Resource": self.pattern()}]
        new, count = rewrite_statements(statements, exact_arns(resources, ACCOUNT, "aws"))
        self.assertEqual(count, 1)
        self.assertEqual(new[0]["Resource"], self.OWN)
        self.assertFalse(iam_match(new[0]["Resource"], self.OTHER_DEPLOYMENT))

    def test_a_secret_whose_cut_differs_or_of_another_account_is_not_used(self):
        pattern = self.pattern()
        for label, resource in {
            "another logical id": {"type": "AWS::SecretsManager::Secret", "logical": "CosmosPredictPipelineCosmosHfTokenSecret4B5A6978", "physical": f"arn:aws:secretsmanager:us-east-1:{ACCOUNT}:secret:CosmosPredictPipelineCosmos-kehOnbNC5ngX-H81pZS", "region": "us-east-1"},
            "a physical id of another partition": {"type": "AWS::SecretsManager::Secret", "logical": self.LOGICAL, "physical": self.OWN.replace("arn:aws:", "arn:aws-us-gov:"), "region": "us-east-1"},
            "a physical id that is no ARN": {"type": "AWS::SecretsManager::Secret", "logical": self.LOGICAL, "physical": "ImageTo3dPipelineImageTo3dH-C63izihcTS2K", "region": "us-east-1"},
            "another type": {"type": "AWS::SSM::Parameter", "logical": self.LOGICAL, "physical": self.OWN, "region": "us-east-1"},
        }.items():
            with self.subTest(case=label):
                new, count = rewrite_statements([{"Effect": "Allow", "Action": "secretsmanager:GetSecretValue", "Resource": pattern}], exact_arns([resource], ACCOUNT, "aws"))
                self.assertEqual(count, 0, label)
                self.assertEqual(new[0]["Resource"], pattern)

    def test_finalize_narrows_the_secret_pattern_of_a_plan_end_to_end(self):
        stack = "vams-core-example-us-east-1"
        path = f"{stack}/PipelineBuilder/ImageTo3d/{self.LOGICAL[:-8]}"
        report_role = role(f"{stack}/PipelineBuilder/ImageTo3d/Task/Role", [{"Effect": "Allow", "Action": "secretsmanager:GetSecretValue", "Resource": f"({path}.Ref)"}])
        bundle = write_bundle(self.tmp / "b", [report_role], {f"{path}/Resource": {"Type": "AWS::SecretsManager::Secret", "id": self.LOGICAL}}, stack=stack)
        plan_path = self.tmp / "plan.json"
        code, _o, err = run_cli("plan", str(bundle), "--out", str(plan_path))
        self.assertEqual(code, 0, err)
        self.assertIn(self.pattern(), json.dumps(load(plan_path)))
        world = World(cfn={stack: [("AWS::SecretsManager::Secret", self.LOGICAL, self.OWN)]})
        cli.AWS_FACTORY = world.factory
        self.addCleanup(setattr, cli, "AWS_FACTORY", None)
        final_path = self.tmp / "final.json"
        code, out, err = run_cli("finalize", str(plan_path), "--out", str(final_path), "--stack", stack, "--json")
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["patternsReplaced"], 1)
        (statement,) = load(final_path)["roles"][0]["statements"]
        self.assertEqual(statement["Resource"], self.OWN)
        self.assertEqual(world.iam.calls, [])
