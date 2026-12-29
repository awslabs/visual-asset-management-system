"""EFS references in the container job roles (issue #2758).

The statements below are the ones a synth of the every-pipeline configuration writes for the Isaac Lab, NVIDIA Cosmos
and Image to 3D container job roles. `Ref` of `AWS::EFS::FileSystem` is the id (`fs-<hex>`), `Ref` of
`AWS::EFS::AccessPoint` the id (`fsap-<hex>`), and `Fn::GetAtt Arn` of a file system is
`arn:<partition>:elasticfilesystem:<region>:<account>:file-system/<id>` (CloudFormation return values of both types;
resource types of the Service Authorization Reference for Amazon Elastic File System).
"""

from __future__ import annotations

from helpers import ACCOUNT, TempDirCase, load, role, run_cli, write_bundle
from vams_iam_roles.finalize import exact_for_ref, iam_glob

STACK = "vams-core-example-us-east-1"
FS = f"{STACK}/PipelineBuilder/IsaacLabTrainingNestedStack/IsaacLabTrainingConstruct/TrainingEfs"
AP = f"{STACK}/PipelineBuilder/IsaacLabTrainingNestedStack/IsaacLabTrainingConstruct/TrainingEfsAccessPoint"
COSMOS_FS = f"{STACK}/PipelineBuilder/CosmosBuilderNestedStack/CosmosCommon/CosmosModelEfs"
FS_ID = "fs-0123456789abcdef2"  # the documented example of `Ref`
AP_ID = "fsap-0123456789abcdef0"
FS_ARN = f"arn:aws:elasticfilesystem:us-east-1:{ACCOUNT}:file-system/{FS_ID}"
AP_ARN = f"arn:aws:elasticfilesystem:us-east-1:{ACCOUNT}:access-point/{AP_ID}"

ISAAC = {  # a report writes the account and Region of the synth environment as literals
    "Action": ["elasticfilesystem:ClientMount", "elasticfilesystem:ClientWrite"],
    "Condition": {"StringEquals": {"elasticfilesystem:AccessPointArn": f"arn:(PARTITION):elasticfilesystem:us-east-1:{ACCOUNT}:access-point/({AP}/Resource.Ref)"}},
    "Effect": "Allow",
    "Resource": f"arn:(PARTITION):elasticfilesystem:us-east-1:{ACCOUNT}:file-system/({FS}/Resource.Ref)",
}
COSMOS = {
    "Action": ["elasticfilesystem:ClientMount", "elasticfilesystem:ClientWrite", "elasticfilesystem:ClientRootAccess"],
    "Effect": "Allow",
    "Resource": f"({COSMOS_FS}/Resource.Arn)",
}
RESOURCES = {
    f"{FS}/Resource": {"Type": "AWS::EFS::FileSystem", "id": "TrainingEfs1"},
    f"{AP}/Resource": {"Type": "AWS::EFS::AccessPoint", "id": "TrainingEfsAccessPoint1"},
    f"{COSMOS_FS}/Resource": {"Type": "AWS::EFS::FileSystem", "id": "CosmosModelEfs1"},
}


class EfsPlanTests(TempDirCase):
    def plan(self, statements: list, resources: dict | None = None, **bundle) -> tuple[int, str, dict | None]:
        write_bundle(self.tmp / "b", [role(f"{STACK}/Role", statements)], RESOURCES if resources is None else resources, **bundle)
        out = self.tmp / "plan.json"
        code, _o, err = run_cli("plan", str(self.tmp / "b"), "--out", str(out))
        return code, err, (load(out) if code == 0 else None)

    def statements(self, plan: dict) -> list:
        return plan["roles"][0]["statements"]

    def test_the_isaac_lab_mount_resolves_to_the_file_system_and_access_point_id_patterns(self):
        code, err, plan = self.plan([ISAAC])
        self.assertEqual(code, 0, err)
        (statement,) = self.statements(plan)
        self.assertEqual(statement["Resource"], f"arn:aws:elasticfilesystem:us-east-1:{ACCOUNT}:file-system/fs-*")
        # the exact operator would never match a pattern: the tool writes the Like form
        self.assertEqual(statement["Condition"], {"StringLike": {"elasticfilesystem:AccessPointArn": f"arn:aws:elasticfilesystem:us-east-1:{ACCOUNT}:access-point/fsap-*"}})

    def test_the_cosmos_arn_resolves_to_the_file_system_arn_pattern(self):
        code, err, plan = self.plan([COSMOS])
        self.assertEqual(code, 0, err)
        (statement,) = self.statements(plan)
        self.assertEqual(statement["Resource"], f"arn:aws:elasticfilesystem:us-east-1:{ACCOUNT}:file-system/fs-*")

    def test_the_patterns_match_real_ids_and_nothing_else_in_the_deployment(self):
        _code, _err, plan = self.plan([ISAAC, COSMOS])
        found = [r for s in self.statements(plan) for r in ([s["Resource"]] if isinstance(s["Resource"], str) else s["Resource"])]
        pattern = f"arn:aws:elasticfilesystem:us-east-1:{ACCOUNT}:file-system/fs-*"
        self.assertEqual(set(found), {pattern})
        (conditioned,) = [s for s in self.statements(plan) if "Condition" in s]
        access_pattern = conditioned["Condition"]["StringLike"]["elasticfilesystem:AccessPointArn"]
        self.assertTrue(iam_glob(pattern, FS_ARN))
        self.assertTrue(iam_glob(pattern, f"arn:aws:elasticfilesystem:us-east-1:{ACCOUNT}:file-system/fs-0123456789abcdef2abcdef0123456789abcdef0"))
        self.assertTrue(iam_glob(access_pattern, AP_ARN))
        near_misses = {
            "another account": FS_ARN.replace(ACCOUNT, "222222222222"),
            "another partition": FS_ARN.replace("arn:aws:", "arn:aws-us-gov:"),
            "another Region": FS_ARN.replace("us-east-1", "eu-west-1"),
            "another service": FS_ARN.replace("elasticfilesystem", "efs"),
            "an access point where a file system is meant": f"arn:aws:elasticfilesystem:us-east-1:{ACCOUNT}:access-point/{AP_ID}",
            "an access point id in the file system slot": f"arn:aws:elasticfilesystem:us-east-1:{ACCOUNT}:file-system/{AP_ID}",
            "a wildcard id": f"arn:aws:elasticfilesystem:us-east-1:{ACCOUNT}:file-system/*",
            "no id": f"arn:aws:elasticfilesystem:us-east-1:{ACCOUNT}:file-system/",
            "another resource type": f"arn:aws:elasticfilesystem:us-east-1:{ACCOUNT}:mount-target/fsmt-0123456789abcdef0",
        }
        for label, arn in near_misses.items():
            self.assertFalse(iam_glob(pattern, arn), label)
        for label, arn in {
            "another account": AP_ARN.replace(ACCOUNT, "222222222222"),
            "another partition": AP_ARN.replace("arn:aws:", "arn:aws-us-gov:"),
            "another Region": AP_ARN.replace("us-east-1", "eu-west-1"),
            "a file system id": f"arn:aws:elasticfilesystem:us-east-1:{ACCOUNT}:access-point/{FS_ID}",
            "a file system arn": FS_ARN,
        }.items():
            self.assertFalse(iam_glob(access_pattern, arn), label)

    def test_the_plan_records_the_file_system_scopes_as_type_wide_and_lists_them_as_review_findings(self):
        _code, _err, plan = self.plan([ISAAC, COSMOS])
        entries = plan["roles"][0]["typeWideRefs"]
        self.assertEqual({(e["type"], e["attribute"]) for e in entries}, {("AWS::EFS::FileSystem", "Ref"), ("AWS::EFS::FileSystem", "Arn")})
        self.assertTrue(plan["roles"][0]["findings"])
        self.assertEqual({f["kind"] for f in plan["roles"][0]["findings"]}, {"type-wide"})

    def test_finalize_puts_the_deployed_ids_in_place_and_refuses_ids_of_another_kind(self):
        _code, _err, plan = self.plan([ISAAC, COSMOS])
        by_type = {(e["type"], e["attribute"]): e for e in plan["roles"][0]["typeWideRefs"]}

        def index(cfn_type: str, logical: str, physical: str) -> dict:
            return {(cfn_type, logical): [{"type": cfn_type, "logical": logical, "physical": physical, "region": "us-east-1", "root": STACK}]}

        file_system = by_type[("AWS::EFS::FileSystem", "Ref")]
        arn_entry = by_type[("AWS::EFS::FileSystem", "Arn")]
        self.assertEqual(exact_for_ref(file_system, index("AWS::EFS::FileSystem", file_system["logicalId"], FS_ID), ACCOUNT, "aws"), f"arn:aws:elasticfilesystem:us-east-1:{ACCOUNT}:file-system/{FS_ID}")
        self.assertEqual(exact_for_ref(arn_entry, index("AWS::EFS::FileSystem", arn_entry["logicalId"], FS_ID), ACCOUNT, "aws-us-gov"), f"arn:aws-us-gov:elasticfilesystem:us-east-1:{ACCOUNT}:file-system/{FS_ID}")
        for bad in (AP_ID, "fs-*", "*", FS_ARN, "fs-xyz", ""):
            self.assertIsNone(exact_for_ref(file_system, index("AWS::EFS::FileSystem", file_system["logicalId"], bad), ACCOUNT, "aws"), bad)

    def test_a_reference_to_another_efs_type_or_attribute_is_still_refused(self):
        for resource_type, attribute in (("AWS::EFS::MountTarget", "Ref"), ("AWS::EFS::AccessPoint", "Arn"), ("AWS::EFS::FileSystem", "FileSystemId")):
            statement = {"Action": "elasticfilesystem:ClientMount", "Effect": "Allow", "Resource": f"({FS}/Resource.{attribute})"}
            code, err, _plan = self.plan([statement], {f"{FS}/Resource": {"Type": resource_type, "id": "X1"}})
            self.assertEqual(code, 3, (resource_type, attribute))
            self.assertIn(f"no rule for {resource_type} attribute {attribute}", err)

    def test_the_account_and_partition_come_from_the_stack_not_from_the_reference(self):
        for partition_name, account in (("aws-us-gov", "333333333333"), ("aws-eusc", "444444444444")):
            write_bundle(self.tmp / partition_name, [role(f"{STACK}/Role", [COSMOS])], RESOURCES, account=account, region="us-gov-west-1" if "gov" in partition_name else "eusc-de-east-1")
            out = self.tmp / f"{partition_name}.json"
            code, _o, err = run_cli("plan", str(self.tmp / partition_name), "--out", str(out), "--partition", partition_name)
            self.assertEqual(code, 0, err)
            (statement,) = load(out)["roles"][0]["statements"]
            region = "us-gov-west-1" if "gov" in partition_name else "eusc-de-east-1"
            self.assertEqual(statement["Resource"], f"arn:{partition_name}:elasticfilesystem:{region}:{account}:file-system/fs-*")

    def test_finalize_does_not_repeat_the_id_prefix_of_the_pattern(self):
        _code, _err, plan = self.plan([ISAAC])
        (entry,) = plan["roles"][0]["typeWideRefs"]
        self.assertTrue(entry["idInFragment"])
        found = exact_for_ref(entry, {("AWS::EFS::FileSystem", entry["logicalId"]): [{"physical": FS_ID, "region": "us-east-1", "root": STACK}]}, ACCOUNT, "aws")
        self.assertEqual(found, FS_ARN)  # not `file-system/fs-fs-0123...`
        subnet = {"type": "AWS::EC2::Subnet", "logicalId": "S1", "idInFragment": True, "stack": STACK, "fragment": f"arn:aws:ec2:us-east-1:{ACCOUNT}:subnet/subnet-*"}
        found = exact_for_ref(subnet, {("AWS::EC2::Subnet", "S1"): [{"physical": "subnet-0abc123", "region": "us-east-1", "root": STACK}]}, ACCOUNT, "aws")
        self.assertEqual(found, f"arn:aws:ec2:us-east-1:{ACCOUNT}:subnet/subnet-0abc123")
