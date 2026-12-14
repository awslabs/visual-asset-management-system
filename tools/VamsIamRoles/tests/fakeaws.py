"""An in-memory stand-in for the AWS services the tool calls. No network, no boto3, no credentials.

It stores documents the way IAM returns them (decoded), keeps a log of every call, and checks every trust document
that is written against its own statement of the IAM rule (`rule_violations`, which shares no code with the tool's
trust guard), so a test can prove that no wide or foreign trust was ever sent, not even temporarily.
"""

from __future__ import annotations

import datetime
import json
import re

# The service principals the VAMS roles and the tests use. Anything else under Service counts as a violation here,
# whatever the tool's own guard says about it.
ORACLE_SERVICES = {
    "lambda", "states", "apigateway", "cognito-idp", "cloudtrail", "codebuild", "ecs-tasks", "ec2", "vpc-flow-logs",
    "batch", "events", "scheduler", "sagemaker", "logs", "eks", "pipes", "firehose", "glue", "bedrock",
}
ORACLE_COGNITO = {"aws": "cognito-identity.amazonaws.com", "aws-us-gov": "cognito-identity-us-gov.amazonaws.com", "aws-eusc": "cognito-identity.amazonaws.com"}
ORACLE_ACTIONS = {"sts:assumerole", "sts:assumerolewithwebidentity", "sts:tagsession", "sts:setsourceidentity"}
ORACLE_ZERO_POOL = "00000000-0000-0000-0000-000000000000"


def rule_violations(doc, account: str, partition: str, own_pools) -> list:
    """The owner's rule for a role trust, written out on its own: a listed service principal of the partition, an exact
    role ARN of this account and partition, or the partition's Cognito identity host with StringEquals aud equal to the
    placeholder or a pool of the deployment's own stacks. Nothing else."""
    found = []
    statements = doc.get("Statement") if isinstance(doc, dict) else None
    if not isinstance(statements, list) or not statements:
        return ["no statement list"]
    role_arn = re.compile(r"arn:" + re.escape(partition) + r":iam::" + account + r":role/[A-Za-z0-9+=,.@_/-]+")
    for st in statements:
        if not isinstance(st, dict) or st.get("Effect") != "Allow" or "NotPrincipal" in st or "NotAction" in st:
            found.append(f"statement shape {st!r}")
            continue
        actions = st.get("Action") if isinstance(st.get("Action"), list) else [st.get("Action")]
        if not actions or any(not isinstance(a, str) or a.lower() not in ORACLE_ACTIONS for a in actions):
            found.append(f"action {actions!r}")
        principal = st.get("Principal")
        if not isinstance(principal, dict) or not principal or set(principal) - {"Service", "AWS", "Federated"}:
            found.append(f"principal {principal!r}")
            continue
        federated = False
        for kind, raw in principal.items():
            values = raw if isinstance(raw, list) else [raw]
            if not values:
                found.append(f"empty {kind}")
            for v in values:
                if kind == "Service":
                    ok = isinstance(v, str) and v.endswith(".amazonaws.com") and v[: -len(".amazonaws.com")] in ORACLE_SERVICES and partition in ORACLE_COGNITO
                elif kind == "AWS":
                    ok = isinstance(v, str) and role_arn.fullmatch(v) is not None and "*" not in v and "?" not in v
                else:
                    ok = isinstance(v, str) and v == ORACLE_COGNITO.get(partition)
                    federated = federated or ok
                if not ok:
                    found.append(f"{kind} {v!r}")
        condition = st.get("Condition") or {}
        if federated:
            # Condition key names are case-insensitive in IAM: every spelling of the aud key, under any operator, counts.
            key = f"{ORACLE_COGNITO[partition]}:aud"
            spelled = [(op, k, v) for op, pairs in (condition.items() if isinstance(condition, dict) else []) if isinstance(pairs, dict) for k, v in pairs.items() if k.lower() == key]
            auds = [a for _op, _k, v in spelled for a in (v if isinstance(v, list) else [v])]
            if not spelled or any(op != "StringEquals" for op, _k, _v in spelled) or any(not isinstance(a, str) or not (a.endswith(":" + ORACLE_ZERO_POOL) or a in own_pools) for a in auds):
                found.append(f"aud {spelled!r}")
        for op, pairs in (condition.items() if isinstance(condition, dict) else []):
            for key, raw in (pairs.items() if isinstance(pairs, dict) else []):
                for v in raw if isinstance(raw, list) else [raw]:
                    text = str(v)
                    if key.lower() in ("aws:sourceaccount", "aws:principalaccount") and text != account:
                        found.append(f"{key} {text}")
                    if text.startswith("arn:") and (text.split(":")[1:2] != [partition] or text.split(":")[4:5] != [account]):
                        found.append(f"{key} {text}")
                    if ("*" in text or "?" in text) and not (key.lower() == "aws:sourcearn" and op in ("ArnLike", "StringLike") and text.startswith(f"arn:{partition}:")):
                        found.append(f"{key} {text}")
    return found

WRITE_CALLS = {
    "create_role",
    "update_assume_role_policy",
    "tag_role",
    "put_role_permissions_boundary",
    "delete_role_permissions_boundary",
    "create_policy",
    "create_policy_version",
    "delete_policy_version",
    "delete_policy",
    "attach_role_policy",
    "detach_role_policy",
    "put_role_policy",
    "delete_role_policy",
    "delete_role",
}
REMOVAL_CALLS = {"delete_role_permissions_boundary", "delete_policy_version", "delete_policy", "detach_role_policy", "delete_role_policy", "delete_role"}


class FakeError(Exception):
    def __init__(self, code: str, operation: str = "Op"):
        super().__init__(code)
        self.response = {"Error": {"Code": code}}
        self.operation_name = operation


class Pager:
    def __init__(self, fn, key):
        self.fn, self.key = fn, key

    def paginate(self, **kwargs):
        items = self.fn(**kwargs)
        half = max(1, len(items) // 2)
        yield {self.key: items[:half]}  # two pages, so a missing paginator loop shows
        yield {self.key: items[half:]}


class EntitiesPager:
    """ListEntitiesForPolicy: the roles that have the policy attached, and the users and groups a test attached it to."""

    def __init__(self, iam):
        self.iam = iam

    def paginate(self, PolicyArn):
        self.iam._log("list_entities_for_policy", PolicyArn=PolicyArn)
        roles = [{"RoleName": n} for n, r in sorted(self.iam.roles.items()) if PolicyArn in r["attached"]]
        users = [{"UserName": n} for n in sorted(self.iam.policy_users.get(PolicyArn, ()))]
        groups = [{"GroupName": n} for n in sorted(self.iam.policy_groups.get(PolicyArn, ()))]
        yield {"PolicyRoles": roles, "PolicyUsers": [], "PolicyGroups": []}  # two pages, so a missing paginator loop shows
        yield {"PolicyRoles": [], "PolicyUsers": users, "PolicyGroups": groups}


class FakeIam:
    def __init__(self, account: str, partition: str, guard_trust: bool = True):
        self.account, self.partition = account, partition
        self.roles: dict = {}
        self.policies: dict = {}  # arn -> {"versions": [(id, doc)], "default": id}
        self.policy_users: dict = {}  # policy arn -> IAM user names it is attached to
        self.policy_groups: dict = {}  # policy arn -> IAM group names it is attached to
        self.calls: list = []
        self.sent_trust: list = []
        self.violations: list = []  # one entry per trust document sent that the oracle refuses
        self.guard_trust = guard_trust
        self.role_quota = 1000
        self.trust_quota = 2048
        self.extra_roles = 0
        self.clock = 0

    # ---- helpers ----
    def _log(self, name, **kwargs):
        self.calls.append((name, kwargs))

    def written(self) -> list:
        return [c for c in self.calls if c[0] in WRITE_CALLS]

    def removals(self) -> list:
        return [c for c in self.calls if c[0] in REMOVAL_CALLS]

    def _as_stored(self, doc):
        """IAM stores an AWS principal given as an account id as the root ARN of that account."""
        doc = json.loads(json.dumps(doc))
        for statement in doc.get("Statement", []):
            principal = statement.get("Principal")
            if isinstance(principal, dict) and "AWS" in principal:
                values = principal["AWS"] if isinstance(principal["AWS"], list) else [principal["AWS"]]
                values = [f"arn:{self.partition}:iam::{v}:root" if v.isdigit() and len(v) == 12 else v for v in values]
                principal["AWS"] = values if len(values) > 1 else values[0]
        return doc

    def _check_trust(self, doc):
        self.sent_trust.append(doc)
        problems = rule_violations(doc, self.account, self.partition, set(self.own_pools))
        if problems:
            self.violations.append(problems)
        if self.guard_trust:
            assert not problems, f"a trust document the IAM rule forbids was sent: {problems}"

    own_pools: tuple = ()  # the identity pools of the deployment's own stacks (the World sets them from its CloudFormation)

    def _arn(self, name):
        return f"arn:{self.partition}:iam::{self.account}:role/{name}"

    # ---- reads ----
    def get_account_summary(self):
        self._log("get_account_summary")
        return {"SummaryMap": {"Roles": len(self.roles) + self.extra_roles, "RolesQuota": self.role_quota, "AttachedPoliciesPerRoleQuota": 10, "Policies": len(self.policies), "PoliciesQuota": 1500, "AssumeRolePolicySizeQuota": self.trust_quota, "RolePolicySizeQuota": 10240, "PolicySizeQuota": 6144, "VersionsPerPolicyQuota": 5}}

    def get_role(self, RoleName):
        self._log("get_role", RoleName=RoleName)
        role = self.roles.get(RoleName)
        if role is None:
            raise FakeError("NoSuchEntity", "GetRole")
        out = {"RoleName": RoleName, "AssumeRolePolicyDocument": json.loads(json.dumps(role["trust"]))}
        if role["boundary"]:
            out["PermissionsBoundary"] = {"PermissionsBoundaryArn": role["boundary"]}
        return {"Role": out}

    def get_paginator(self, name):
        table = {
            "list_role_tags": (lambda RoleName: [{"Key": k, "Value": v} for k, v in sorted(self.roles[RoleName]["tags"].items())], "Tags"),
            "list_attached_role_policies": (lambda RoleName: [{"PolicyArn": a, "PolicyName": a.split("/")[-1]} for a in sorted(self.roles[RoleName]["attached"])], "AttachedPolicies"),
            "list_role_policies": (lambda RoleName: sorted(self.roles[RoleName]["inline"]), "PolicyNames"),
            "list_roles": (lambda: [{"RoleName": n, "AssumeRolePolicyDocument": r["trust"]} for n, r in sorted(self.roles.items())], "Roles"),
        }
        if name == "list_entities_for_policy":
            return EntitiesPager(self)
        fn, key = table[name]
        return Pager(lambda **kw: (self._log(name, **kw) or fn(**kw)), key)

    def get_role_policy(self, RoleName, PolicyName):
        self._log("get_role_policy", RoleName=RoleName, PolicyName=PolicyName)
        return {"PolicyDocument": json.loads(json.dumps(self.roles[RoleName]["inline"][PolicyName]))}

    def get_policy(self, PolicyArn):
        self._log("get_policy", PolicyArn=PolicyArn)
        if PolicyArn not in self.policies:
            raise FakeError("NoSuchEntity", "GetPolicy")
        return {"Policy": {"DefaultVersionId": self.policies[PolicyArn]["default"]}}

    def get_policy_version(self, PolicyArn, VersionId):
        self._log("get_policy_version", PolicyArn=PolicyArn)
        doc = dict(self.policies[PolicyArn]["versions"])[VersionId]
        return {"PolicyVersion": {"Document": json.loads(json.dumps(doc))}}

    def list_policy_versions(self, PolicyArn):
        self._log("list_policy_versions", PolicyArn=PolicyArn)
        p = self.policies[PolicyArn]
        base = datetime.datetime(2026, 1, 1)
        return {"Versions": [{"VersionId": v, "IsDefaultVersion": v == p["default"], "CreateDate": base + datetime.timedelta(minutes=i)} for i, (v, _d) in enumerate(p["versions"])]}

    # ---- writes ----
    def create_role(self, RoleName, Path, AssumeRolePolicyDocument, Tags, Description="", PermissionsBoundary=""):
        self._log("create_role", RoleName=RoleName)
        doc = json.loads(AssumeRolePolicyDocument)
        self._check_trust(doc)
        assert Path == "/"
        if RoleName in self.roles:
            raise FakeError("EntityAlreadyExists", "CreateRole")
        self.roles[RoleName] = {"trust": self._as_stored(doc), "tags": {t["Key"]: t["Value"] for t in Tags}, "boundary": PermissionsBoundary, "attached": set(), "inline": {}}

    def update_assume_role_policy(self, RoleName, PolicyDocument):
        self._log("update_assume_role_policy", RoleName=RoleName)
        doc = json.loads(PolicyDocument)
        self._check_trust(doc)
        self.roles[RoleName]["trust"] = self._as_stored(doc)

    def tag_role(self, RoleName, Tags):
        self._log("tag_role", RoleName=RoleName)
        self.roles[RoleName]["tags"].update({t["Key"]: t["Value"] for t in Tags})

    def put_role_permissions_boundary(self, RoleName, PermissionsBoundary):
        self._log("put_role_permissions_boundary", RoleName=RoleName)
        self.roles[RoleName]["boundary"] = PermissionsBoundary

    def delete_role_permissions_boundary(self, RoleName):
        self._log("delete_role_permissions_boundary", RoleName=RoleName)
        self.roles[RoleName]["boundary"] = ""

    def create_policy(self, PolicyName, Path, PolicyDocument):
        self._log("create_policy", PolicyName=PolicyName)
        arn = f"arn:{self.partition}:iam::{self.account}:policy/{PolicyName}"
        self.policies[arn] = {"versions": [("v1", json.loads(PolicyDocument))], "default": "v1"}

    def create_policy_version(self, PolicyArn, PolicyDocument, SetAsDefault):
        self._log("create_policy_version", PolicyArn=PolicyArn)
        p = self.policies[PolicyArn]
        assert len(p["versions"]) < 5
        vid = f"v{int(p['versions'][-1][0][1:]) + 1}"
        p["versions"].append((vid, json.loads(PolicyDocument)))
        p["default"] = vid

    def delete_policy_version(self, PolicyArn, VersionId):
        self._log("delete_policy_version", PolicyArn=PolicyArn)
        p = self.policies[PolicyArn]
        p["versions"] = [v for v in p["versions"] if v[0] != VersionId]

    def delete_policy(self, PolicyArn):
        self._log("delete_policy", PolicyArn=PolicyArn)
        del self.policies[PolicyArn]

    def attach_role_policy(self, RoleName, PolicyArn):
        self._log("attach_role_policy", RoleName=RoleName)
        self.roles[RoleName]["attached"].add(PolicyArn)

    def detach_role_policy(self, RoleName, PolicyArn):
        self._log("detach_role_policy", RoleName=RoleName)
        self.roles[RoleName]["attached"].discard(PolicyArn)

    def put_role_policy(self, RoleName, PolicyName, PolicyDocument):
        self._log("put_role_policy", RoleName=RoleName)
        self.roles[RoleName]["inline"][PolicyName] = json.loads(PolicyDocument)

    def delete_role_policy(self, RoleName, PolicyName):
        self._log("delete_role_policy", RoleName=RoleName)
        del self.roles[RoleName]["inline"][PolicyName]

    def delete_role(self, RoleName):
        self._log("delete_role", RoleName=RoleName)
        del self.roles[RoleName]


class FakeSts:
    def __init__(self, account, partition):
        self.account, self.partition = account, partition

    def get_caller_identity(self):
        return {"Account": self.account, "Arn": f"arn:{self.partition}:sts::{self.account}:assumed-role/Operator/session"}


class FakeCognito:
    def __init__(self, pools):
        self.pools = set(pools)

    def describe_identity_pool(self, IdentityPoolId):
        if IdentityPoolId not in self.pools:
            raise FakeError("ResourceNotFoundException", "DescribeIdentityPool")
        return {"IdentityPoolId": IdentityPoolId}


class FakeCfn:
    """resources: stack name -> list of (type, logical id, physical id)."""

    def __init__(self, resources):
        self.resources = resources

    def get_paginator(self, name):
        assert name == "list_stack_resources"

        def items(StackName):
            if StackName not in self.resources:
                raise FakeError("ValidationError", "ListStackResources")
            return [{"ResourceType": t, "LogicalResourceId": lid, "PhysicalResourceId": pid} for t, lid, pid in self.resources[StackName]]

        return Pager(items, "StackResourceSummaries")


class FakeAnalyzer:
    def __init__(self, findings=None, error=None):
        self.findings, self.error, self.requests = findings or [], error, []

    def get_paginator(self, name):
        assert name == "validate_policy"

        def items(**kwargs):
            if self.error:
                raise FakeError(self.error, "ValidatePolicy")
            self.requests.append(kwargs)
            return list(self.findings)

        return Pager(items, "findings")


class World:
    """All fake services of one account, and the factory the CLI uses."""

    def __init__(self, account="111111111111", partition="aws", pools=(), cfn=None, analyzer=None, own_stacks=None):
        """`own_stacks` names the stacks of the deployment under test when `cfn` also holds another deployment's stacks;
        by default every stack in `cfn` belongs to it."""
        self.iam = FakeIam(account, partition)
        self.sts = FakeSts(account, partition)
        self.cognito = FakeCognito(pools)
        self.cfn = FakeCfn(cfn or {})
        mine = {name: items for name, items in self.cfn.resources.items() if own_stacks is None or name in own_stacks}
        self.iam.own_pools = tuple(pid for items in mine.values() for t, _lid, pid in items if t == "AWS::Cognito::IdentityPool")
        self.analyzer = analyzer or FakeAnalyzer()
        self.regions: list = []

    def factory(self, service, region):
        self.regions.append((service, region))
        return {"iam": self.iam, "sts": self.sts, "cognito-identity": self.cognito, "cloudformation": self.cfn, "accessanalyzer": self.analyzer}[service]
