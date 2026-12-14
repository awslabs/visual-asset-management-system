"""Builds a small golden `cdk.out` bundle from a real synth of tests/fixtures/example-config.json.

A full synth is several hundred megabytes. The golden keeps what the tool reads and nothing else:

- the report, reduced to the roles that together cover every trust document shape, every reference
  kind, every CDK token kind, a `Resource: *` statement, a condition and a service-linked role;
- the manifest reduced to its stack artifacts, a tree reduced to the aws-cdk-lib version and the stack and
  nested stack nodes;
- the templates reduced to the resources the report refers to (type, path, the name properties and
  whether a table has indexes), plus a stub for every selected role.

Usage:
  python build_golden.py <real cdk.out> <golden dir> [<golden dir whose features are already covered>]

The expected plan, mapping and review files are written by running the tool on the golden
(`python -m vams_iam_roles plan <golden dir> --out <golden dir>/expected/plan.json`).
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

NAME_PROPERTIES = ("LogGroupName", "StateMachineName", "TableName", "BucketName", "FunctionName", "QueueName", "TopicName", "Name")
REF_RE = re.compile(r"\(([^()\s\"]+)\.([A-Za-z:]+)\)")
TOKEN_RE = re.compile(r"\$\{Token\[[^\]]+\]\}")
MAX_ROLES = 60

# checkov reads every `*.template.json` as a CloudFormation template. The reduced resources here keep only
# the keys the tool reads, so checkov reports the checks below for them. The suppression sits at each
# resource (`Metadata.checkov.skip`) with this reason; no check is disabled for any real template and no
# path is excluded. A new resource type that checkov reports shows up in the next scan: add it here.
CHECKOV_SKIP_REASON = "Reduced test fixture of tools/VamsIamRoles: only the keys the tool reads are kept; this is not a deployable template."
CHECKOV_SKIP = {
    "AWS::CloudFront::Distribution": ["CKV_AWS_174", "CKV_AWS_68", "CKV_AWS_86"],
    "AWS::DynamoDB::Table": ["CKV_AWS_119", "CKV_AWS_28"],
    "AWS::ECR::Repository": ["CKV_AWS_136", "CKV_AWS_163", "CKV_AWS_51"],
    "AWS::KMS::Key": ["CKV_AWS_7"],
    "AWS::Lambda::Function": ["CKV_AWS_115", "CKV_AWS_116", "CKV_AWS_117"],
    "AWS::Logs::LogGroup": ["CKV_AWS_158", "CKV_AWS_66"],
    "AWS::OpenSearchService::Domain": ["CKV_AWS_317", "CKV_AWS_84"],
    "AWS::S3::Bucket": ["CKV_AWS_18", "CKV_AWS_21", "CKV_AWS_53", "CKV_AWS_54", "CKV_AWS_55", "CKV_AWS_56"],
    "AWS::SNS::Topic": ["CKV_AWS_26"],
    "AWS::SQS::Queue": ["CKV_AWS_27"],
    "AWS::SecretsManager::Secret": ["CKV_AWS_149"],
    "AWS::WAFv2::WebACL": ["CKV_AWS_192"],
}


def _all_templates(source: Path) -> dict:
    out = {}
    for file in sorted(source.glob("*.template.json")):
        data = json.loads(file.read_text())
        for logical_id, resource in data.get("Resources", {}).items():
            path = (resource.get("Metadata") or {}).get("aws:cdk:path")
            if path:
                out[path] = (file.name, data.get("Description"), logical_id, resource)
    return out


def _features(role: dict, templates: dict) -> set:
    text = json.dumps(role)
    features = set()
    for path, attribute in REF_RE.findall(text):
        found = templates.get(path + "/Resource") or templates.get(path)
        features.add(("ref", found[3]["Type"] if found else None, attribute))
    if TOKEN_RE.search(text):
        for stmt in role["identityPolicyStatements"] + role["managedPolicyStatements"]:
            action = stmt["Action"] if isinstance(stmt["Action"], str) else stmt["Action"][0]
            if TOKEN_RE.search(json.dumps(stmt.get("Resource"))):
                features.add(("token", action.split(":")[0]))
    features.add(("trust", re.sub(r"[0-9A-Fa-f]{8}", "H", TOKEN_RE.sub("T", json.dumps(role["assumeRolePolicy"], sort_keys=True)))[:300]))
    for stmt in role["identityPolicyStatements"] + role["managedPolicyStatements"]:
        resources = stmt.get("Resource")
        resources = resources if isinstance(resources, list) else [resources]
        if "*" in resources:
            features.add(("star", json.dumps(stmt["Action"], sort_keys=True)))
        if "Condition" in stmt:
            features.add(("condition", json.dumps(sorted(stmt["Condition"]))))
        if "[object Object]" in resources:
            features.add(("object",))
        if any(isinstance(r, str) and re.fullmatch(r"arn:\(PARTITION\):iam::\d+:role", r) for r in resources):
            features.add(("nameless",))
    if role["roleName"] != "missing role":
        features.add(("linked",))
    if not role["identityPolicyStatements"] and not role["managedPolicyStatements"]:
        features.add(("empty",))
    return features


def build(source: Path, target: Path, known: Path | None = None) -> None:
    report = json.loads((source / "iam-policy-report.json").read_text())["roles"]
    templates = _all_templates(source)
    seen: set = set()
    if known is not None:  # features another golden covers already: this one keeps what is new
        for old in json.loads((known / "iam-policy-report.json").read_text())["roles"]:
            seen |= _features(old, templates)
    chosen = []
    for role in sorted(report, key=lambda r: r["roleConstructPath"]):
        new = _features(role, templates) - seen
        if new and len(chosen) < MAX_ROLES:
            chosen.append(role)
            seen |= new
    needed = {role["roleConstructPath"] for role in chosen}
    for role in chosen:
        for path, _attribute in REF_RE.findall(json.dumps(role)):
            needed.add(path + "/Resource" if (path + "/Resource") in templates else path)
    target.mkdir(parents=True, exist_ok=True)
    (target / "iam-policy-report.json").write_text(json.dumps({"roles": chosen}, indent=2, sort_keys=True) + "\n")

    manifest = json.loads((source / "manifest.json").read_text())
    stacks = {
        key: {"type": value["type"], "environment": value["environment"], "displayName": key}
        for key, value in manifest["artifacts"].items()
        if value.get("type") == "aws:cloudformation:stack"
    }
    (target / "manifest.json").write_text(json.dumps({"version": manifest["version"], "artifacts": stacks}, indent=2, sort_keys=True) + "\n")
    tree = json.loads((source / "tree.json").read_text())
    version = None
    stack = [tree["tree"]]
    while stack and version is None:
        node = stack.pop()
        info = node.get("constructInfo") or {}
        if str(info.get("fqn", "")).startswith("aws-cdk-lib"):
            version = info["version"]
        stack.extend((node.get("children") or {}).values())
    # The stack and nested stack nodes, flattened under the App: the tool reads which stack holds a role from them.
    children = {}
    stack = [tree["tree"]]
    while stack:
        node = stack.pop()
        fqn = (node.get("constructInfo") or {}).get("fqn")
        if fqn in ("aws-cdk-lib.Stack", "aws-cdk-lib.NestedStack"):
            children[node["path"]] = {"id": node["id"], "path": node["path"], "constructInfo": {"fqn": fqn, "version": version}}
        stack.extend((node.get("children") or {}).values())
    app = {"id": "App", "path": "", "constructInfo": {"fqn": "aws-cdk-lib.App", "version": version}, "children": dict(sorted(children.items()))}
    (target / "tree.json").write_text(json.dumps({"version": "tree-0.1", "tree": app}, indent=2) + "\n")

    by_file: dict = {}
    for path, (file, desc, logical_id, resource) in sorted(templates.items()):
        if path not in needed:
            continue
        keep = {"Type": resource["Type"], "Metadata": {"aws:cdk:path": path}}
        if resource["Type"] in CHECKOV_SKIP:
            keep["Metadata"]["checkov"] = {"skip": [{"id": check, "comment": CHECKOV_SKIP_REASON} for check in CHECKOV_SKIP[resource["Type"]]]}
        properties = {}
        for name in NAME_PROPERTIES:
            if isinstance(resource.get("Properties", {}).get(name), str):
                properties[name] = resource["Properties"][name]
        for index_key in ("GlobalSecondaryIndexes", "LocalSecondaryIndexes"):
            if resource.get("Properties", {}).get(index_key):
                properties[index_key] = [{"IndexName": "example"}]
        if properties:
            keep["Properties"] = properties
        by_file.setdefault(file, {})[logical_id] = keep
    for file in sorted({f"{key}.template.json" for key in stacks} | set(by_file)):
        body = {"Resources": by_file.get(file, {})}
        full = source / file
        if full.name in {f"{key}.template.json" for key in stacks}:
            body["Description"] = json.loads(full.read_text()).get("Description", "")  # the VAMS version is read from it
        (target / file).write_text(json.dumps(body, indent=2, sort_keys=True) + "\n")
    print(f"{target}: {len(chosen)} of {len(report)} roles, {len(needed)} template resources")


if __name__ == "__main__":
    build(Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3]) if len(sys.argv) > 3 else None)
