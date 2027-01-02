"""Plan generation: golden files, determinism, the six defects of a first manual role setup, options."""

import json
import re
import unittest

from helpers import ACCOUNT, CELLS, GOLDEN, PARTITION, TempDirCase, load, role, run_cli, write_bundle

TOKEN = re.compile(r"\$\{Token\[")


def plan_args(bundle, out, *extra):
    return ["plan", str(bundle), "--out", str(out), *extra]


class GoldenTests(TempDirCase):
    def test_each_cell_matches_its_expected_files(self):
        for cell in CELLS:
            with self.subTest(cell=cell):
                out = self.tmp / cell / "plan.json"
                code, _out, err = run_cli(*plan_args(GOLDEN / cell, out))
                self.assertEqual(code, 0, err)
                expected = GOLDEN / cell / "expected"
                for produced, name in (("plan.json", "plan.json"), ("plan.mapping.json", "plan.mapping.json"), ("plan.review.md", "plan.review.md")):
                    self.assertEqual((out.parent / produced).read_bytes(), (expected / name).read_bytes(), f"{cell}/{name} differs from the golden file")

    def test_same_input_gives_byte_identical_output(self):
        for cell in CELLS:
            first, second = self.tmp / cell / "a" / "plan.json", self.tmp / cell / "b" / "plan.json"
            run_cli(*plan_args(GOLDEN / cell, first))
            run_cli(*plan_args(GOLDEN / cell, second))
            for name in ("plan.json", "plan.mapping.json", "plan.review.md"):
                self.assertEqual((first.parent / name).read_bytes(), (second.parent / name).read_bytes(), name)

    def test_the_plan_body_has_no_timestamp_only_the_side_manifest_has(self):
        out = self.tmp / "plan.json"
        run_cli(*plan_args(GOLDEN / "commercial", out))
        self.assertNotIn("generatedAt", out.read_text(encoding="utf-8"))
        manifest = load(self.tmp / "plan.manifest.json")
        self.assertIn("generatedAt", manifest)

    def test_cells_use_their_partition_in_every_arn(self):
        for cell in CELLS:
            plan = load(GOLDEN / cell / "expected" / "plan.json")
            partition = PARTITION[cell]
            self.assertEqual(plan["generatedFrom"]["partition"], partition)
            text = json.dumps(plan)
            for other in set(PARTITION.values()) - {partition}:
                self.assertNotIn(f"arn:{other}:", text, f"{cell} holds an {other} ARN")
            self.assertIn(f"arn:{partition}:", text)

    def test_no_token_or_construct_reference_is_left(self):
        for cell in CELLS:
            text = (GOLDEN / cell / "expected" / "plan.json").read_text(encoding="utf-8")
            self.assertIsNone(TOKEN.search(text), cell)
            self.assertNotIn("(PARTITION)", text)
            self.assertIsNone(re.search(r"\(vams-[^)]*\.(Arn|Ref|StreamArn)\)", text), cell)
            self.assertNotIn("[object Object]", text)

    def test_every_resource_is_an_arn_or_an_allowed_star_or_a_reviewed_one(self):
        for cell in CELLS:
            plan = load(GOLDEN / cell / "expected" / "plan.json")
            for entry in plan["roles"]:
                reviewed = {f["statement"] for f in entry["findings"] if f["kind"] == "wildcard-resource-review"}
                for index, stmt in enumerate(entry["statements"]):
                    resources = stmt.get("Resource", [])
                    for value in resources if isinstance(resources, list) else [resources]:
                        if value == "*" and stmt.get("Effect") == "Deny":
                            continue  # a Deny on * grants nothing and is no finding
                        if value == "*":
                            labelled = {f["statement"] for f in entry["findings"] if f["kind"] in ("wildcard-resource-allowed", "wildcard-resource-review")}
                            self.assertIn(index, labelled, f"{entry['path']} statement {index}")
                        else:
                            self.assertTrue(value.startswith("arn:"), f"{entry['path']}: {value}")
                self.assertIsInstance(reviewed, set)

    def test_generated_names_are_anchored_on_the_stack_name_never_a_leading_wildcard(self):
        plan = load(GOLDEN / "commercial" / "expected" / "plan.json")
        tables = {r for e in plan["roles"] for s in e["statements"] for r in (s["Resource"] if isinstance(s["Resource"], list) else [s["Resource"]]) if ":dynamodb:" in r and r.endswith("*") and "/index/" not in r and "/stream/" not in r}
        self.assertIn("arn:aws:dynamodb:us-east-1:111111111111:table/vams-core-example-us-east-1-*", tables)
        buckets = [r for e in plan["roles"] for s in e["statements"] for r in (s["Resource"] if isinstance(s["Resource"], list) else [s["Resource"]]) if r.startswith("arn:aws:s3:::vams-core-example")]
        self.assertTrue(buckets)

    def test_scope_match_contains_restores_the_wider_pattern(self):
        out = self.tmp / "plan.json"
        run_cli(*plan_args(GOLDEN / "commercial", out, "--scope-match", "contains"))
        self.assertIn("table/*vams-core-example-us-east-1*", out.read_text(encoding="utf-8"))

    def test_names_derive_from_the_construct_path_and_options(self):
        out = self.tmp / "plan.json"
        run_cli(*plan_args(GOLDEN / "commercial", out, "--name-prefix", "acme", "--name-suffix", "prod"))
        for entry in load(out)["roles"]:
            self.assertRegex(entry["name"], r"^acme-[0-9a-f]{12}-prod$")
        again = self.tmp / "again" / "plan.json"
        run_cli(*plan_args(GOLDEN / "commercial", again, "--name-prefix", "acme", "--name-suffix", "prod"))
        self.assertEqual(out.read_bytes(), again.read_bytes())

    def test_tags_and_boundary_are_recorded_and_validated(self):
        out = self.tmp / "plan.json"
        boundary = f"arn:aws:iam::{ACCOUNT}:policy/example-boundary"
        code, _o, err = run_cli(*plan_args(GOLDEN / "commercial", out, "--tag", "team=iam", "--tag", "env=test", "--permissions-boundary", boundary))
        self.assertEqual(code, 0, err)
        options = load(out)["options"]
        self.assertEqual(options["tags"], {"env": "test", "team": "iam"})
        self.assertEqual(options["permissionsBoundary"], boundary)
        for bad in (["--permissions-boundary", "arn:aws:iam::999999999999:policy/x"], ["--permissions-boundary", "arn:aws-us-gov:iam::111111111111:policy/x"], ["--tag", "aws:x=1"], ["--tag", "novalue"]):
            code, _o, _e = run_cli(*plan_args(GOLDEN / "commercial", self.tmp / "bad.json", *bad))
            self.assertEqual(code, 1, bad)

    def test_a_role_path_other_than_root_is_refused(self):
        code, _o, err = run_cli(*plan_args(GOLDEN / "commercial", self.tmp / "p.json", "--role-path", "/team/"))
        self.assertEqual(code, 1)
        self.assertIn("role path", err.lower())
        self.assertFalse((self.tmp / "p.json").exists())


class FirstSetupDefectTests(TempDirCase):
    """One test per defect that a first manual role setup from the raw report had to correct by hand."""

    def plan(self, roles, resources, *extra):
        bundle = write_bundle(self.tmp / "bundle", roles, resources)
        out = self.tmp / "plan.json"
        code, stdout, err = run_cli(*plan_args(bundle, out, *extra))
        return code, (load(out) if out.exists() else None), err

    def test_1_tokens_are_resolved_from_context_and_numbers_do_not_matter(self):
        table = "vams-core-example-us-east-1/S/Table/Resource"
        resources = {table: {"Type": "AWS::DynamoDB::Table", "Properties": {"GlobalSecondaryIndexes": [{"IndexName": "i"}]}}}
        statements = [{"Effect": "Allow", "Action": "dynamodb:GetItem", "Resource": [f"({table[:-9]}/Resource.Arn)", "${Token[TOKEN.%d]}"]}]
        results = []
        for number in (101, 9999):
            statements[0]["Resource"][1] = "${Token[TOKEN.%d]}" % number
            code, plan, err = self.plan([role("vams-core-example-us-east-1/S/Fn/ServiceRole", [dict(statements[0])])], resources)
            self.assertEqual(code, 0, err)
            results.append(json.dumps(plan, sort_keys=True))
        self.assertEqual(results[0], results[1])
        resource = load(self.tmp / "plan.json")["roles"][0]["statements"][0]["Resource"]
        self.assertEqual(sorted(resource), ["arn:aws:dynamodb:us-east-1:111111111111:table/vams-core-example-us-east-1-*", "arn:aws:dynamodb:us-east-1:111111111111:table/vams-core-example-us-east-1-*/index/*"])

    def test_1_an_index_token_on_a_table_without_indexes_is_dropped(self):
        path = "vams-core-example-us-east-1/S/Table"
        resources = {path + "/Resource": {"Type": "AWS::DynamoDB::Table"}}
        stmt = {"Effect": "Allow", "Action": "dynamodb:Query", "Resource": [f"({path}/Resource.Arn)", "${Token[TOKEN.5]}"]}
        code, plan, err = self.plan([role("vams-core-example-us-east-1/S/F/ServiceRole", [stmt])], resources)
        self.assertEqual(code, 0, err)
        self.assertEqual(plan["roles"][0]["statements"][0]["Resource"], "arn:aws:dynamodb:us-east-1:111111111111:table/vams-core-example-us-east-1-*")

    def test_1_a_table_arn_built_from_the_table_name_resolves_like_its_arn(self):
        # Table.fromTableAttributes({ tableName }) in a sibling stack: the grant writes the ARN from the table's Ref.
        path = "vams-core-example-us-east-1/S/Table"
        built = f"arn:(PARTITION):dynamodb:us-east-1:111111111111:table/({path}/Resource.Ref)"
        for props, expected in (
            ({"GlobalSecondaryIndexes": [{"IndexName": "i"}]}, ["arn:aws:dynamodb:us-east-1:111111111111:table/vams-core-example-us-east-1-*", "arn:aws:dynamodb:us-east-1:111111111111:table/vams-core-example-us-east-1-*/index/*"]),
            ({}, ["arn:aws:dynamodb:us-east-1:111111111111:table/vams-core-example-us-east-1-*"]),
        ):
            with self.subTest(indexes=bool(props)):
                resources = {path + "/Resource": {"Type": "AWS::DynamoDB::Table", "Properties": props}}
                stmt = {"Effect": "Allow", "Action": "dynamodb:Query", "Resource": [built, "${Token[TOKEN.7]}"]}
                code, plan, err = self.plan([role("vams-core-example-us-east-1/S/F/ServiceRole", [stmt])], resources)
                self.assertEqual(code, 0, err)
                resource = plan["roles"][0]["statements"][0]["Resource"]
                self.assertEqual(sorted(resource) if isinstance(resource, list) else [resource], expected)

    def test_1_a_name_built_arn_of_another_type_is_not_taken_for_a_table(self):
        path = "vams-core-example-us-east-1/S/Queue"
        built = f"arn:(PARTITION):dynamodb:us-east-1:111111111111:table/({path}/Resource.Ref)"
        resources = {path + "/Resource": {"Type": "AWS::SQS::Queue"}}
        stmt = {"Effect": "Allow", "Action": "dynamodb:Query", "Resource": [built, "${Token[TOKEN.8]}"]}
        code, _plan, err = self.plan([role("vams-core-example-us-east-1/S/F/ServiceRole", [stmt])], resources)
        self.assertEqual(code, 3)
        self.assertIn("DynamoDB index token beside 0 tables", err)

    def test_1_an_unknown_token_is_exit_3_naming_role_statement_and_action_but_not_the_token(self):
        stmt = {"Effect": "Allow", "Action": "kms:Decrypt", "Resource": "${Token[TOKEN.31337]}"}
        code, plan, err = self.plan([role("vams-core-example-us-east-1/S/F/ServiceRole", [stmt])], {})
        self.assertEqual(code, 3)
        self.assertIn("vams-core-example-us-east-1/S/F/ServiceRole statement 0", err)
        self.assertIn("kms:Decrypt", err)
        self.assertNotIn("31337", err)
        self.assertFalse((self.tmp / "plan.json").exists(), "nothing is written when a token is left")

    def test_1_no_silent_fallback_for_an_unknown_type_attribute_pair(self):
        path = "vams-core-example-us-east-1/S/Thing"
        stmt = {"Effect": "Allow", "Action": "x:Y", "Resource": f"({path}/Resource.Arn)"}
        code, _plan, err = self.plan([role("vams-core-example-us-east-1/S/F/ServiceRole", [stmt])], {path + "/Resource": {"Type": "AWS::Unknown::Thing"}})
        self.assertEqual(code, 3)
        self.assertIn("AWS::Unknown::Thing", err)

    def test_2_references_become_arns(self):
        path = "vams-core-example-us-east-1/S/Bucket"
        stmt = {"Effect": "Allow", "Action": "s3:GetObject", "Resource": [f"({path}/Resource.Arn)", f"({path}/Resource.Arn)/*"]}
        code, plan, err = self.plan([role("vams-core-example-us-east-1/S/F/ServiceRole", [stmt])], {path + "/Resource": {"Type": "AWS::S3::Bucket"}})
        self.assertEqual(code, 0, err)
        self.assertEqual(plan["roles"][0]["statements"][0]["Resource"], ["arn:aws:s3:::vams-core-example-us-east*", "arn:aws:s3:::vams-core-example-us-east*/*"])

    def test_3_names_without_the_stack_name_use_the_template_name_or_the_logical_id(self):
        sm, log = "vams-core-example-us-east-1/A/Machine", "vams-core-example-us-east-1/A/Logs"
        resources = {
            sm + "/Resource": {"Type": "AWS::StepFunctions::StateMachine", "id": "ProcessingMachineAB12CD34"},
            log + "/Resource": {"Type": "AWS::Logs::LogGroup", "Properties": {"LogGroupName": "/aws/vendedlogs/example/audit"}},
        }
        stmts = [
            {"Effect": "Allow", "Action": "states:StartExecution", "Resource": f"({sm}/Resource.Ref)"},
            {"Effect": "Allow", "Action": "logs:PutLogEvents", "Resource": f"({log}/Resource.Arn)"},
        ]
        code, plan, err = self.plan([role("vams-core-example-us-east-1/A/F/ServiceRole", stmts)], resources)
        self.assertEqual(code, 0, err)
        found = json.dumps(plan["roles"][0]["statements"])
        self.assertIn("stateMachine:ProcessingMachineAB12CD34-*", found)
        self.assertIn("log-group:/aws/vendedlogs/example/audit:*", found)
        self.assertNotIn("*vams*", found)

    def test_3_a_name_inside_an_arn_uses_the_name(self):
        log = "vams-core-example-us-east-1/A/BuildLogs"
        stmt = {"Effect": "Allow", "Action": "logs:PutLogEvents", "Resource": f"arn:(PARTITION):logs:us-east-1:111111111111:log-group:({log}/Resource.Ref)"}
        code, _p, err = self.plan([role("vams-core-example-us-east-1/A/F/ServiceRole", [stmt])], {log + "/Resource": {"Type": "AWS::Logs::LogGroup"}})
        self.assertEqual(code, 3, "an attribute without a rule is refused, not guessed")
        self.assertIn("attribute Ref", err)

    def test_4_the_cognito_audience_is_a_placeholder_never_a_wildcard(self):
        trust = [
            {
                "Action": "sts:AssumeRoleWithWebIdentity",
                "Effect": "Allow",
                "Principal": {"Federated": "cognito-identity.amazonaws.com"},
                "Condition": {"StringEquals": {"cognito-identity.amazonaws.com:aud": {"Ref": "CognitoIdentityPoolABC"}}, "ForAnyValue:StringLike": {"cognito-identity.amazonaws.com:amr": "unauthenticated"}},
            }
        ]
        code, plan, err = self.plan([role("vams-core-example-us-east-1/Auth/Unauth", [], trust=trust)], {})
        self.assertEqual(code, 0, err)
        condition = plan["roles"][0]["trust"]["Statement"][0]["Condition"]
        self.assertEqual(condition["StringEquals"]["cognito-identity.amazonaws.com:aud"], "us-east-1:00000000-0000-0000-0000-000000000000")
        self.assertNotIn("*", json.dumps(plan["roles"][0]["trust"]))
        self.assertEqual(plan["placeholders"][0]["kind"], "cognito-identity-pool-id")

    def test_4_a_wildcard_audience_in_the_report_is_refused_with_exit_5_and_nothing_is_written(self):
        trust = [{"Action": "sts:AssumeRoleWithWebIdentity", "Effect": "Allow", "Principal": {"Federated": "cognito-identity.amazonaws.com"}, "Condition": {"StringEquals": {"cognito-identity.amazonaws.com:aud": "us-east-1:*"}}}]
        code, plan, err = self.plan([role("vams-core-example-us-east-1/Auth/Unauth", [], trust=trust)], {})
        self.assertEqual(code, 5)
        self.assertIn("trust guard refused", err)
        self.assertFalse((self.tmp / "plan.json").exists())

    def test_5_a_role_without_statements_gets_no_policy(self):
        code, plan, err = self.plan([role("vams-core-example-us-east-1/A/Empty/Role", [])], {})
        self.assertEqual(code, 0, err)
        entry = plan["roles"][0]
        self.assertEqual((entry["inline"], entry["customerPolicies"], entry["statements"]), ({}, {}, []))

    def test_5_a_nameless_role_arn_is_a_review_item_in_discovery_and_an_error_in_a_mapped_report(self):
        stmt = {"Effect": "Allow", "Action": "iam:PassRole", "Resource": "arn:(PARTITION):iam::111111111111:role"}
        code, plan, err = self.plan([role("vams-core-example-us-east-1/A/F/ServiceRole", [stmt])], {})
        self.assertEqual(code, 0, err)
        self.assertIn("needs-mapped-report", [f["kind"] for f in plan["roles"][0]["findings"]])
        self.assertEqual(plan["roles"][0]["statements"], [], "the statement is not in the policy until the mapped report names the role")
        self.assertEqual(plan["roles"][0]["pending"][0]["statement"]["Resource"], ["arn:aws:iam::111111111111:role"])
        mapped = write_bundle(self.tmp / "mapped", [role("vams-core-example-us-east-1/A/F/ServiceRole", [stmt], name="example-role-one")], {})
        out = self.tmp / "mapped-plan.json"
        code, _o, err = run_cli(*plan_args(mapped, out, "--mapped-report"))
        self.assertEqual(code, 4, err)
        self.assertTrue(out.exists(), "a plan with errors is written so it can be read, and refused by exit 4")
        self.assertEqual(load(out)["roles"][0]["name"], "example-role-one")

    def test_6_a_pattern_under_an_exact_operator_moves_to_the_like_operator(self):
        subnet = "vams-core-example-us-east-1/Vpc/Subnet"
        stmt = {"Effect": "Allow", "Action": "ec2:CreateNetworkInterface", "Resource": "*", "Condition": {"ArnEquals": {"ec2:Subnet": f"arn:(PARTITION):ec2:us-east-1:111111111111:subnet/({subnet}/Resource.Ref)"}, "StringEquals": {"ec2:AuthorizedService": "lambda.amazonaws.com"}}}
        code, plan, err = self.plan([role("vams-core-example-us-east-1/A/F/ServiceRole", [stmt])], {subnet + "/Resource": {"Type": "AWS::EC2::Subnet"}})
        self.assertEqual(code, 0, err)
        condition = plan["roles"][0]["statements"][0]["Condition"]
        self.assertEqual(condition["ArnLike"], {"ec2:Subnet": "arn:aws:ec2:us-east-1:111111111111:subnet/subnet-*"})
        self.assertEqual(condition["StringEquals"], {"ec2:AuthorizedService": "lambda.amazonaws.com"}, "an exact placeholder stays under the exact operator")
        self.assertNotIn("ArnEquals", condition)

    def test_6_a_wildcard_the_authors_wrote_under_an_exact_operator_is_not_widened(self):
        stmt = {"Effect": "Allow", "Action": "x:Y", "Resource": "arn:aws:x:::a", "Condition": {"StringEquals": {"x:key": "a*"}}}
        code, plan, _err = self.plan([role("vams-core-example-us-east-1/A/F/ServiceRole", [stmt])], {})
        self.assertEqual(code, 0)
        self.assertEqual(plan["roles"][0]["statements"][0]["Condition"], {"StringEquals": {"x:key": "a*"}})

    def test_6_a_role_over_the_inline_limit_is_split_into_customer_managed_policies(self):
        statements = [{"Effect": "Allow", "Action": f"s3:Get{i}", "Resource": f"arn:aws:s3:::example-bucket-{i}-" + "x" * 60} for i in range(180)]
        code, plan, err = self.plan([role("vams-core-example-us-east-1/A/Big/Role", statements)], {})
        self.assertEqual(code, 0, err)
        entry = plan["roles"][0]
        self.assertGreater(entry["compactSize"], 10_240)
        self.assertEqual(entry["inline"], {})
        self.assertGreaterEqual(len(entry["customerPolicies"]), 2)
        for name, document in entry["customerPolicies"].items():
            self.assertLessEqual(len(json.dumps(document, separators=(",", ":"))), 6_144, name)
        merged = {json.dumps(s, sort_keys=True) for d in entry["customerPolicies"].values() for s in d["Statement"]}
        self.assertEqual(merged, {json.dumps(s, sort_keys=True) for s in entry["statements"]}, "the split loses nothing")

    def test_the_managed_policy_quota_is_a_policy_error(self):
        statements = [{"Effect": "Allow", "Action": f"s3:Get{i}", "Resource": f"arn:aws:s3:::example-bucket-{i}-" + "x" * 200} for i in range(400)]
        code, plan, err = self.plan([role("vams-core-example-us-east-1/A/Huge/Role", statements, managed=["arn:(PARTITION):iam::aws:policy/service-role/AWSLambdaBasicExecutionRole"])], {})
        self.assertEqual(code, 4, err)
        self.assertIn("layout", [f["kind"] for f in plan["roles"][0]["findings"]])


class FormatAndInputTests(TempDirCase):
    def test_unknown_assembly_version_is_exit_2(self):
        bundle = write_bundle(self.tmp / "b", [role("vams-core-example-us-east-1/A/R")], {}, assembly="99.0.0")
        code, _o, err = run_cli("inspect", str(bundle))
        self.assertEqual(code, 2)
        self.assertIn("unsupported cloud assembly version", err)

    def test_unknown_cdk_lib_major_is_exit_2(self):
        bundle = write_bundle(self.tmp / "b", [role("vams-core-example-us-east-1/A/R")], {}, cdk_lib="3.1.0")
        self.assertEqual(run_cli("inspect", str(bundle))[0], 2)

    def test_a_report_missing_a_documented_key_is_exit_2(self):
        bundle = write_bundle(self.tmp / "b", [role("vams-core-example-us-east-1/A/R")], {})
        report = load(bundle / "iam-policy-report.json")
        del report["roles"][0]["managedPolicyArns"]
        (bundle / "iam-policy-report.json").write_text(json.dumps(report))
        code, _o, err = run_cli("plan", str(bundle), "--out", str(self.tmp / "p.json"))
        self.assertEqual(code, 2)
        self.assertIn("managedPolicyArns", err)

    def test_missing_files_and_non_directories_are_exit_2(self):
        self.assertEqual(run_cli("inspect", str(self.tmp / "nope"))[0], 2)
        empty = self.tmp / "empty"
        empty.mkdir()
        self.assertEqual(run_cli("inspect", str(empty))[0], 2)

    def test_a_discovery_plan_refuses_a_mapped_report_and_the_reverse(self):
        mapped = write_bundle(self.tmp / "m", [role("vams-core-example-us-east-1/A/R", name="example-one")], {})
        self.assertEqual(run_cli("plan", str(mapped), "--out", str(self.tmp / "p.json"))[0], 2)
        discovery = write_bundle(self.tmp / "d", [role("vams-core-example-us-east-1/A/R")], {})
        self.assertEqual(run_cli("plan", str(discovery), "--out", str(self.tmp / "p.json"), "--mapped-report")[0], 3)

    def test_the_mapped_report_path_reads_names_from_the_report_and_checks_a_mapping(self):
        bundle = write_bundle(self.tmp / "m", [role("vams-core-example-us-east-1/A/R", name="example-one")], {})
        mapping = self.tmp / "mapping.json"
        mapping.write_text(json.dumps({"vamsStacks": {"precreatedRoles": {"vams-core-example-us-east-1/A/R": "example-one"}}}))
        out = self.tmp / "p.json"
        self.assertEqual(run_cli("plan", str(bundle), "--out", str(out), "--mapped-report", "--mapping", str(mapping))[0], 0)
        self.assertEqual(load(out)["roles"][0]["name"], "example-one")
        mapping.write_text(json.dumps({"vams-core-example-us-east-1/A/R": "other-name"}))
        self.assertEqual(run_cli("plan", str(bundle), "--out", str(out), "--mapped-report", "--mapping", str(mapping))[0], 2)

    def test_the_mapping_fragment_is_ready_to_paste(self):
        out = self.tmp / "p.json"
        run_cli("plan", str(GOLDEN / "commercial"), "--out", str(out))
        mapping = load(self.tmp / "p.mapping.json")
        self.assertFalse(mapping["vamsStacks"]["generateReportOnly"])
        plan = load(out)
        self.assertEqual(mapping["vamsStacks"]["precreatedRoles"], {r["path"]: r["name"] for r in plan["roles"]})

    def test_fail_on_wildcard_exits_4_but_still_writes_the_files(self):
        out = self.tmp / "p.json"
        code, _o, err = run_cli("plan", str(GOLDEN / "commercial"), "--out", str(out), "--fail-on-wildcard")
        self.assertEqual(code, 4, err)
        self.assertTrue(out.exists())

    def test_a_credential_in_the_output_is_refused(self):
        stmt = {"Effect": "Allow", "Action": "s3:GetObject", "Resource": "arn:aws:s3:::" + "AKIA" + "A" * 16}
        bundle = write_bundle(self.tmp / "b", [role("vams-core-example-us-east-1/A/R", [stmt])], {})
        code, _o, err = run_cli("plan", str(bundle), "--out", str(self.tmp / "p.json"))
        self.assertEqual(code, 4)
        self.assertIn("looks like a credential", err)
        self.assertFalse((self.tmp / "p.json").exists())

    def test_service_linked_roles_are_counted_and_not_planned(self):
        linked = role("vams-core-example-us-east-1/A/Linked", name="AWSServiceRoleForApplicationAutoScaling_DynamoDBTable", trust=[])
        bundle = write_bundle(self.tmp / "b", [role("vams-core-example-us-east-1/A/R"), linked], {})
        code, out, _e = run_cli("inspect", str(bundle), "--json")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["roles"], {"toCreate": 1, "serviceLinked": 1, "named": 0})
        out_plan = self.tmp / "p.json"
        run_cli("plan", str(bundle), "--out", str(out_plan))
        self.assertEqual([r["path"] for r in load(out_plan)["roles"]], ["vams-core-example-us-east-1/A/R"])


class ObjectPlaceholderTests(TempDirCase):
    def test_a_nested_stack_id_printed_as_an_object_is_scoped_and_flagged(self):
        stmt = {"Effect": "Allow", "Action": "cloudformation:DescribeStacks", "Resource": ["[object Object]", "(vams-core-example-us-east-1.AWS::StackId)"]}
        bundle = write_bundle(self.tmp / "b", [role("vams-core-example-us-east-1/A/R", [stmt])], {})
        out = self.tmp / "p.json"
        self.assertEqual(run_cli("plan", str(bundle), "--out", str(out))[0], 0)
        entry = load(out)["roles"][0]
        self.assertEqual(entry["statements"][0]["Resource"], ["arn:aws:cloudformation:us-east-1:111111111111:stack/vams-core-example-us-east-1-*/*", "arn:aws:cloudformation:us-east-1:111111111111:stack/vams-core-example-us-east-1/*"])
        self.assertIn("object-placeholder", [f["kind"] for f in entry["findings"]])

    def test_an_object_value_anywhere_else_is_refused(self):
        stmt = {"Effect": "Allow", "Action": "s3:GetObject", "Resource": "[object Object]"}
        bundle = write_bundle(self.tmp / "b", [role("vams-core-example-us-east-1/A/R", [stmt])], {})
        self.assertEqual(run_cli("plan", str(bundle), "--out", str(self.tmp / "p.json"))[0], 3)

    def test_an_object_value_is_scoped_only_for_cloudformation_read_actions(self):
        refused = {
            "DeleteStack": {"Action": "cloudformation:DeleteStack"},
            "every CloudFormation action": {"Action": "cloudformation:*"},
            "a wildcard read": {"Action": "cloudformation:Describe*"},
            "a read and a write": {"Action": ["cloudformation:DescribeStacks", "cloudformation:UpdateStack"]},
            "NotAction": {"Action": "cloudformation:DescribeStacks", "NotAction": "s3:GetObject"},
        }
        for name, actions in refused.items():
            with self.subTest(case=name):
                stmt = {"Effect": "Allow", "Resource": "[object Object]", **actions}
                bundle = write_bundle(self.tmp / name.replace(" ", "-"), [role("vams-core-example-us-east-1/A/R", [stmt])], {})
                code, _out, err = run_cli("plan", str(bundle), "--out", str(self.tmp / "p.json"))
                self.assertEqual(code, 3, err)
                self.assertIn("unresolved object value", err)
        stmt = {"Effect": "Allow", "Action": ["cloudformation:DescribeStacks", "cloudformation:ListStackResources"], "Resource": "[object Object]"}
        bundle = write_bundle(self.tmp / "reads", [role("vams-core-example-us-east-1/A/R", [stmt])], {})
        out = self.tmp / "reads.json"
        code, _out, err = run_cli("plan", str(bundle), "--out", str(out))
        self.assertEqual(code, 0, err)
        self.assertEqual(load(out)["roles"][0]["statements"][0]["Resource"], "arn:aws:cloudformation:us-east-1:111111111111:stack/vams-core-example-us-east-1-*/*")


class StackIdTokenTests(TempDirCase):
    """The report prints `cdk.Aws.STACK_ID` as `${Token[AWS.StackId.n]}`: the stack that holds the role, in its own
    partition, Region and account, and never wider than the deployment's stacks."""

    NESTED = "StorageResourcesBuilder"

    def plan(self, path, stmt, *, region="us-east-1", nested_stacks=(), managed=False, role_in_template=False, tree_nodes=None):
        stack = f"vams-core-example-{region}"
        entry = role(f"{stack}/{path}", [] if managed else [stmt])
        if managed:
            entry["managedPolicyStatements"] = [stmt]
        work = self.tmp / f"run{len(list(self.tmp.iterdir()))}"
        resources = {f"{stack}/{path}/Resource": {"Type": "AWS::IAM::Role"}} if role_in_template else {}  # in the top-level template
        bundle = write_bundle(work / "b", [entry], resources, region=region, stack=stack,
                              nested_stacks=None if nested_stacks is None else tuple(f"{stack}/{n}" for n in nested_stacks),
                              tree_nodes={f"{stack}/{n}": extra for n, extra in (tree_nodes or {}).items()})
        out = work / "p.json"
        code, _out, err = run_cli("plan", str(bundle), "--out", str(out))
        return code, err, (load(out)["roles"][0]["statements"][0]["Resource"] if code == 0 else None)

    def test_a_nested_stack_role_gets_the_deployment_nested_stack_pattern(self):
        for region, partition in (("us-east-1", "aws"), ("us-gov-west-1", "aws-us-gov"), ("eusc-de-east-1", "aws-eusc")):
            with self.subTest(region=region):
                stack = f"vams-core-example-{region}"
                stmt = {"Effect": "Allow", "Action": "cloudformation:DescribeStacks", "Resource": ["${Token[AWS.StackId.11]}", f"({stack}.AWS::StackId)"]}
                code, err, resource = self.plan(f"{self.NESTED}/Fn/ServiceRole", stmt, region=region, nested_stacks=(self.NESTED, f"{self.NESTED}/Inner"))
                self.assertEqual(code, 0, err)
                prefix = f"arn:{partition}:cloudformation:{region}:111111111111:stack/"
                self.assertEqual(resource, [f"{prefix}{stack}-*/*", f"{prefix}{stack}/*"])

    def test_a_top_level_stack_role_gets_that_stack_only(self):
        stmt = {"Effect": "Allow", "Action": ["cloudformation:DescribeStacks"], "Resource": "${Token[AWS.StackId.3]}"}
        code, err, resource = self.plan("Decision/Handler/ServiceRole", stmt, nested_stacks=(self.NESTED,), role_in_template=True)
        self.assertEqual(code, 0, err)
        self.assertEqual(resource, "arn:aws:cloudformation:us-east-1:111111111111:stack/vams-core-example-us-east-1/*")

    def test_every_other_pseudo_parameter_token_is_refused(self):
        describe = {"Effect": "Allow", "Action": "cloudformation:DescribeStacks"}
        stack_id = dict(describe, Resource="${Token[AWS.StackId.3]}")
        uncertain = "is not certain"
        cases = {
            # The stack that holds the role is not certain:
            "no template and no tree": (stack_id, {"nested_stacks": None}, uncertain),
            "a NestedStack subclass the tree types otherwise": (stack_id, {"tree_nodes": {"Sub": {"constructInfo": {"fqn": "aws-cdk-lib.aws_eks.KubectlProvider"}}}, "path": "Sub/Fn/ServiceRole"}, uncertain),
            "a tree split into subtree files": (stack_id, {"tree_nodes": {"Other": {"fileName": "trees-1.json", "treeId": "x"}}}, uncertain),
            "a stack defined inside the stack": (stack_id, {"tree_nodes": {"Child": {"constructInfo": {"fqn": "aws-cdk-lib.Stack"}}}, "path": "Child/Fn/ServiceRole"}, uncertain),
            "templates and tree disagree": (stack_id, {"role_in_template": True}, uncertain),
            # The form is not resolved:
            "NotAction": ({"Effect": "Allow", "NotAction": "cloudformation:DescribeStacks", "Resource": "${Token[AWS.StackId.3]}"}, {}, "AWS::StackId pseudo parameter"),
            "managed policy": (stack_id, {"managed": True}, "AWS::StackId pseudo parameter"),
            "not CloudFormation": ({"Effect": "Allow", "Action": "sns:Publish", "Resource": "${Token[AWS.StackId.3]}"}, {}, "AWS::StackId pseudo parameter"),
            "inside a longer value": (dict(describe, Resource="${Token[AWS.StackId.3]}*"), {}, "AWS::StackId pseudo parameter"),
            "stack name": (dict(describe, Resource="arn:aws:cloudformation:us-east-1:111111111111:stack/${Token[AWS.StackName.4]}/*"), {}, "AWS::StackName pseudo parameter"),
            "URL suffix": ({"Effect": "Allow", "Action": "s3:GetObject", "Resource": "${Token[AWS.URLSuffix.5]}"}, {}, "AWS::URLSuffix pseudo parameter"),
        }
        for name, (stmt, options, message) in cases.items():
            with self.subTest(case=name):
                options = dict(options)
                path = options.pop("path", f"{self.NESTED}/Fn/ServiceRole")
                code, err, _resource = self.plan(path, stmt, **{"nested_stacks": (self.NESTED,), **options})
                self.assertEqual(code, 3, name)
                self.assertIn(message, err)
                self.assertNotIn("${Token", err)

    def test_the_stack_id_is_resolved_only_for_cloudformation_read_actions(self):
        stack_id = "${Token[AWS.StackId.3]}"
        read_only = "resolved only for CloudFormation read actions"
        cases = {
            "DeleteStack": ("cloudformation:DeleteStack", read_only),
            "UpdateStack": ("cloudformation:UpdateStack", read_only),
            "every CloudFormation action": ("cloudformation:*", read_only),
            "a wildcard read": ("cloudformation:Describe*", read_only),
            "a read and a write": (["cloudformation:DescribeStacks", "cloudformation:DeleteStack"], read_only),
            "a CloudFormation and an S3 action": (["cloudformation:DescribeStacks", "s3:GetObject"], "AWS::StackId pseudo parameter"),
            "no action name": ("cloudformation:", read_only),
        }
        for name, (action, message) in cases.items():
            with self.subTest(case=name):
                code, err, _resource = self.plan(f"{self.NESTED}/Fn/ServiceRole", {"Effect": "Allow", "Action": action, "Resource": stack_id}, nested_stacks=(self.NESTED,))
                self.assertEqual(code, 3, name)
                self.assertIn(message, err)
        for action in ("cloudformation:DescribeStacks", "cloudformation:ListStackResources", "cloudformation:GetTemplate", ["cloudformation:DescribeStacks", "cloudformation:DescribeStackResources"]):
            with self.subTest(read=action):
                code, err, resource = self.plan(f"{self.NESTED}/Fn/ServiceRole", {"Effect": "Allow", "Action": action, "Resource": stack_id}, nested_stacks=(self.NESTED,))
                self.assertEqual(code, 0, err)
                self.assertEqual(resource, "arn:aws:cloudformation:us-east-1:111111111111:stack/vams-core-example-us-east-1-*/*")

    def test_a_statement_with_both_action_and_not_action_is_not_resolved(self):
        stmt = {"Effect": "Allow", "Action": "cloudformation:DescribeStacks", "NotAction": "s3:GetObject", "Resource": "${Token[AWS.StackId.3]}"}
        code, err, _resource = self.plan(f"{self.NESTED}/Fn/ServiceRole", stmt, nested_stacks=(self.NESTED,))
        self.assertEqual(code, 3, err)
        self.assertIn("AWS::StackId pseudo parameter", err)

    def test_the_stack_id_number_takes_ascii_digits_only(self):
        for digits in ("\uff17", "\u0667", "1\uff12"):
            with self.subTest(digits=digits):
                stmt = {"Effect": "Allow", "Action": "cloudformation:DescribeStacks", "Resource": "${Token[AWS.StackId." + digits + "]}"}
                code, err, _resource = self.plan(f"{self.NESTED}/Fn/ServiceRole", stmt, nested_stacks=(self.NESTED,))
                self.assertEqual(code, 3, err)
                self.assertIn("AWS::StackId pseudo parameter", err)

    def test_a_pseudo_parameter_token_of_any_form_is_never_resolved_by_another_token_rule(self):
        """The rules for other CDK tokens (SNS asset topics, Batch names, DynamoDB indexes) scope by service; a token in
        the `AWS.` namespace never reaches them, whatever its number looks like."""
        cases = {
            "sns": {"Effect": "Allow", "Action": "sns:Publish", "Resource": "${Token[AWS.StackId.\u0667]}"},
            "batch": {"Effect": "Allow", "Action": "batch:SubmitJob", "Resource": "arn:aws:batch:us-east-1:111111111111:job-queue/${Token[AWS.StackName.\u0667]}"},
            "no number": {"Effect": "Allow", "Action": "sns:Publish", "Resource": "${Token[AWS.StackId]}"},
            "dynamodb": {"Effect": "Allow", "Action": "dynamodb:GetItem", "Resource": "${Token[AWS.StackId.\uff17]}"},
        }
        for name, stmt in cases.items():
            with self.subTest(case=name):
                code, err, _resource = self.plan(f"{self.NESTED}/Fn/ServiceRole", stmt, nested_stacks=(self.NESTED,))
                self.assertEqual(code, 3, err)
                self.assertIn("pseudo parameter", err)

    def test_each_holding_stack_rule_refuses_on_its_own(self):
        """Each rule of `Bundle.holding_stack` is the only thing that refuses its case."""
        stack = "vams-core-example-us-east-1"
        describe = {"Effect": "Allow", "Action": "cloudformation:DescribeStacks", "Resource": "${Token[AWS.StackId.3]}"}

        def run(name, path, *, templates, tree_nodes=None):
            work = self.tmp / name.replace(" ", "-").replace("'", "")
            bundle = write_bundle(work / "b", [role(path, [describe])], {}, stack=stack, nested_stacks=(f"{stack}/{self.NESTED}",),
                                  tree_nodes={f"{stack}/{n}": extra for n, extra in (tree_nodes or {}).items()})
            for file_name, paths in templates.items():
                body = {f"R{i}": {"Type": "AWS::IAM::Role" if p.endswith("Role/Resource") else "AWS::IAM::Policy", "Properties": {}, "Metadata": {"aws:cdk:path": p}} for i, p in enumerate(paths)}
                (bundle / file_name).write_text(json.dumps({"Description": "(version:2.7.0) test", "Resources": body}))
            code, _out, err = run_cli("plan", str(bundle), "--out", str(work / "p.json"))
            return code, err

        nested_role = f"{stack}/{self.NESTED}/Fn/ServiceRole"
        cases = {
            "the role's resources are in two templates": (nested_role, {
                f"{stack}AuthBuilderEFGH5678.nested.template.json": [f"{nested_role}/DefaultPolicy/Resource"],
                f"{stack}StorageResourcesBuilderABCD1234.nested.template.json": [f"{nested_role}/Resource"],
            }, None),
            "the role's resources are in the top-level template and a nested one": (f"{stack}/Decision/Fn/ServiceRole", {
                f"{stack}.template.json": [f"{stack}/Decision/Fn/ServiceRole/Resource"],
                f"{stack}StorageResourcesBuilderABCD1234.nested.template.json": [f"{stack}/Decision/Fn/ServiceRole/DefaultPolicy/Resource"],
            }, None),
            "the role's resources are in another top-level stack's template": (f"{stack}/Decision/Fn/ServiceRole", {
                "vams-waf-example-us-east-1.template.json": [f"{stack}/Decision/Fn/ServiceRole/Resource"],
            }, None),
            "the role path names no stack of the manifest": ("vams-other-example-us-east-1/Fn/ServiceRole", {
                "vams-other-example-us-east-1.template.json": ["vams-other-example-us-east-1/Fn/ServiceRole/Resource"],
            }, None),
            "a nested stack inside a stack defined inside the stack": (f"{stack}/Child/Inner/Fn/ServiceRole", {}, {
                "Child": {"constructInfo": {"fqn": "aws-cdk-lib.Stack"}},
                "Child/Inner": {"constructInfo": {"fqn": "aws-cdk-lib.NestedStack"}},
            }),
        }
        for name, (path, templates, tree_nodes) in cases.items():
            with self.subTest(case=name):
                code, err = run(name, path, templates=templates, tree_nodes=tree_nodes)
                self.assertEqual(code, 3, err)
                self.assertIn("is not certain", err)
        # The controls: the role in the stack's own template, and a nested stack the tree names, resolve.
        code, err = run("control top", f"{stack}/Decision/Fn/ServiceRole", templates={f"{stack}.template.json": [f"{stack}/Decision/Fn/ServiceRole/Resource"]})
        self.assertEqual(code, 0, err)
        code, err = run("control nested", f"{stack}/{self.NESTED}/Inner/Fn/ServiceRole", templates={}, tree_nodes={f"{self.NESTED}/Inner": {"constructInfo": {"fqn": "aws-cdk-lib.NestedStack"}}})
        self.assertEqual(code, 0, err)


class StackNameTests(TempDirCase):
    """The manifest key of a stack is its CloudFormation stack name, which the resolver builds name patterns from."""

    def test_a_manifest_stack_key_that_is_not_a_stack_name_is_refused(self):
        for key in ("*", "vams-*", "vams-?ore-example-us-east-1", "1vams-core", "vams core", "vams_core", "x" * 129, "vams-c\u043ere"):
            with self.subTest(key=key):
                bundle = write_bundle(self.tmp / f"b{len(list(self.tmp.iterdir()))}", [role(f"{key}/A/R")], {})
                manifest = load(bundle / "manifest.json")  # renamed in the manifest only: `*` and `?` are no file names on Windows
                manifest["artifacts"] = {key: artifact for artifact in manifest["artifacts"].values()}
                (bundle / "manifest.json").write_text(json.dumps(manifest))
                code, _out, err = run_cli("inspect", str(bundle))
                self.assertEqual(code, 2, err)
                self.assertIn("not a CloudFormation stack name", err)
                code, _out, err = run_cli(*plan_args(bundle, self.tmp / "p.json"))
                self.assertEqual(code, 2, err)
        bundle = write_bundle(self.tmp / "ok", [role(f"{'v' * 128}/A/R")], {})
        manifest = load(bundle / "manifest.json")
        manifest["artifacts"] = {"v" * 128: artifact for artifact in manifest["artifacts"].values()}
        (bundle / "manifest.json").write_text(json.dumps(manifest))
        code, _out, err = run_cli("inspect", str(bundle))
        self.assertEqual(code, 0, err)

    def test_a_bundle_with_two_core_stacks_is_refused(self):
        target = self.copy_golden("commercial")
        manifest = load(target / "manifest.json")
        manifest["artifacts"]["vams-core-aaa-us-east-1"] = dict(manifest["artifacts"]["vams-core-example-us-east-1"])
        (target / "manifest.json").write_text(json.dumps(manifest))
        out = self.tmp / "p.json"
        code, _out, err = run_cli(*plan_args(target, out))
        self.assertEqual(code, 2, err)
        self.assertIn("more than one core stack", err)
        self.assertFalse(out.exists())


class ReviewFileTests(TempDirCase):
    def review(self, cell):
        out = self.tmp / cell / "plan.json"
        code, _out, err = run_cli(*plan_args(GOLDEN / cell, out))
        self.assertEqual(code, 0, err)
        return (out.parent / "plan.review.md").read_text(encoding="utf-8"), load(out)

    def test_the_review_file_lists_the_stacks_of_the_plan(self):
        for cell in CELLS:
            with self.subTest(cell=cell):
                review, plan = self.review(cell)
                lines = [text for text in review.splitlines() if text.startswith("- Stacks: ")]
                self.assertEqual(len(lines), 1, review[:400])
                for stack in plan["generatedFrom"]["stacks"]:
                    self.assertIn(f"`{stack['name']}` ({stack['region']})", lines[0])

    def test_the_review_file_does_not_say_finalize_narrows_every_pattern(self):
        review, _plan = self.review("commercial")
        self.assertNotIn("`finalize` narrows them", review)
        self.assertIn("every other pattern, such as `<stack name>-*` and the CloudFormation stack patterns, stays as it is", review)


if __name__ == "__main__":
    unittest.main()


class UnresolvedEverywhereTests(TempDirCase):
    """R8: a token or reference left in any field of the plan is exit 3, never text in plan.json."""

    def plan(self, roles):
        bundle = write_bundle(self.tmp / "bundle", roles, {})
        out = self.tmp / "plan.json"
        code, _stdout, err = run_cli(*plan_args(bundle, out))
        return code, err, out

    def test_token_in_a_trust_principal_is_exit_3(self):
        trust = [{"Action": "sts:AssumeRole", "Effect": "Allow", "Principal": {"Service": "${Token[TOKEN.77]}"}}]
        code, err, out = self.plan([role("vams-core-example-us-east-1/A/R", [], trust=trust)])
        self.assertEqual(code, 3, err)
        self.assertNotIn("TOKEN.77", err)
        self.assertIn("vams-core-example-us-east-1/A/R trust", err)
        self.assertFalse(out.exists())

    def test_token_in_a_managed_policy_arn_is_exit_3(self):
        code, err, out = self.plan([role("vams-core-example-us-east-1/A/R", [], managed=["arn:(PARTITION):iam::aws:policy/${Token[TOKEN.12]}"])])
        self.assertEqual(code, 3, err)
        self.assertNotIn("TOKEN.12", err)
        self.assertFalse(out.exists())

    def test_construct_reference_in_a_managed_policy_arn_is_exit_3(self):
        code, _err, out = self.plan([role("vams-core-example-us-east-1/A/R", [], managed=["arn:aws:iam::aws:policy/(vams-core-example-us-east-1/A/B.Arn)"])])
        self.assertEqual(code, 3)
        self.assertFalse(out.exists())

    def test_token_in_a_trust_condition_value_is_exit_3(self):
        trust = [{"Action": "sts:AssumeRole", "Effect": "Allow", "Principal": {"Service": "lambda.amazonaws.com"}, "Condition": {"StringEquals": {"sts:ExternalId": "${Token[TOKEN.5]}"}}}]
        code, err, _out = self.plan([role("vams-core-example-us-east-1/A/R", [], trust=trust)])
        self.assertEqual(code, 3)
        self.assertNotIn("TOKEN.5", err)

    def test_the_golden_plans_hold_none(self):
        for cell in CELLS:
            self.assertNotRegex((GOLDEN / cell / "expected" / "plan.json").read_text(encoding="utf-8"), r"\$\{|\[object Object\]")

    def test_an_empty_trust_is_refused_with_exit_5(self):
        code, err, out = self.plan([role("vams-core-example-us-east-1/A/R", [], trust=[{"Action": "sts:AssumeRole", "Effect": "Allow", "Principal": {"Service": "lambda.amazonaws.com"}}][:0])])
        self.assertEqual(code, 5, err)
        self.assertFalse(out.exists())


class RobustnessTests(TempDirCase):
    def test_a_partition_override_must_match_the_region(self):
        out = self.tmp / "p.json"
        code, _o, err = run_cli(*plan_args(GOLDEN / "govcloud", out, "--partition", "aws"))
        self.assertEqual(code, 1)
        self.assertIn("does not match Region", err)
        self.assertFalse(out.exists())
        self.assertEqual(run_cli(*plan_args(GOLDEN / "govcloud", out, "--partition", "aws-us-gov"))[0], 0)
        self.assertEqual(run_cli(*plan_args(GOLDEN / "govcloud", out, "--partition", "bogus"))[0], 1)

    def test_an_unknown_region_is_an_error_not_aws(self):
        for region in ("us-isob-east-1", "xx-nowhere-1"):
            bundle = write_bundle(self.tmp / region, [role("vams-core-example-us-east-1/A/R")], {}, region=region)
            code, _o, err = run_cli("inspect", str(bundle))
            self.assertEqual(code, 2, err)
            self.assertIn("no partition this tool knows", err)
        # naming the partition is the way forward for a Region the tool does not know
        bundle = write_bundle(self.tmp / "iso", [role("vams-core-example-us-east-1/A/R")], {}, region="us-iso-east-1")
        self.assertEqual(run_cli(*plan_args(bundle, self.tmp / "iso.json", "--partition", "aws"))[0], 0)

    def test_a_mapped_role_name_is_checked(self):
        for bad in ("x" * 65, "has space", "bad/slash"):
            bundle = write_bundle(self.tmp / "b", [role("vams-core-example-us-east-1/A/R", name=bad)], {})
            code, _o, err = run_cli(*plan_args(bundle, self.tmp / "p.json", "--mapped-report"))
            self.assertEqual(code, 2, bad)
            self.assertIn("not a valid IAM role name", err)

    def test_a_plan_with_error_findings_is_marked(self):
        stmt = {"Effect": "Allow", "Action": "iam:PassRole", "Resource": "arn:(PARTITION):iam::111111111111:role"}
        bundle = write_bundle(self.tmp / "m", [role("vams-core-example-us-east-1/A/R", [stmt], name="example-one")], {})
        out = self.tmp / "p.json"
        self.assertEqual(run_cli(*plan_args(bundle, out, "--mapped-report"))[0], 4)
        self.assertEqual(load(out)["status"], "error")
        self.assertEqual(load(GOLDEN / "commercial" / "expected" / "plan.json")["status"], "ok")

    def test_a_usage_error_prints_json_under_json(self):
        code, out, err = run_cli("plan", "--json")
        self.assertEqual(code, 1)
        document = json.loads(out)
        self.assertEqual((document["ok"], document["exitCode"], document["error"]["kind"]), (False, 1, "usage"))
        self.assertIn("--out", document["error"]["message"])
        code, out, _e = run_cli("plan")
        self.assertEqual((code, out), (1, ""), "no JSON without --json")

    def test_an_internal_error_has_its_own_exit_code(self):
        from unittest import mock

        with mock.patch("vams_iam_roles.cli.read_bundle", side_effect=RuntimeError("boom")):
            code, out, err = run_cli("inspect", str(GOLDEN / "commercial"), "--json")
        self.assertEqual(code, 70)
        self.assertEqual(json.loads(out)["error"]["kind"], "internal")
        self.assertNotIn("boom", err + out)
