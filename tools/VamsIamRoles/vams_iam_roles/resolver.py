"""Resolves the references and CDK tokens of the IAM policy report into ARNs.

The report writes a resource as a construct reference `(<construct path>.<attribute>)` and leaves some
values as CDK tokens `${Token[TOKEN.n]}`. Neither is valid IAM, and the token numbers change on every
synth. The resolver turns each reference into an ARN from a table keyed by CloudFormation resource type
and attribute (REF_TABLE), reads names from the synthesized templates, and resolves the three token
kinds the VAMS constructs produce from the statement around them, and the `AWS::StackId` pseudo parameter
token from the stack that holds the role. Anything else is a hard error: there
is no `*<name>*` fallback. An unknown type and attribute pair is an error too, so a new construct
type is added to the table together with a golden test.
"""

from __future__ import annotations

import copy
import json
import re
from dataclasses import dataclass
from typing import Any, Callable

from .bundle import Bundle, ReportRole
from .errors import UnresolvedError
from .trust import COGNITO_AUDIENCE_KEYS, placeholder_audience

TOKEN_RE = re.compile(r"\$\{Token\[[^\]]+\]\}")
# A pseudo parameter the report leaves as a token: it renders AWS::AccountId, AWS::Partition and AWS::Region as
# (ACCOUNT), (PARTITION) and (REGION), and any other (AWS::StackId, AWS::StackName, AWS::URLSuffix) as its token.
PSEUDO_TOKEN_RE = re.compile(r"\$\{Token\[AWS\.([A-Za-z]+)\.[0-9]+\]\}")
# Every token in the `AWS.` namespace, whatever follows the name: each one goes to `_pseudo_resource`, so a pseudo
# parameter is never resolved by the rules for other CDK tokens; only the exact form above can resolve there.
PSEUDO_TOKEN_ANY_RE = re.compile(r"\$\{Token\[AWS\.([A-Za-z0-9]*)[^\]]*\]\}")
# The pseudo parameter tokens the resolver turns into ARNs (infra/test/security/iamRoleBundleSynth.test.ts reads it).
RESOLVED_PSEUDO_TOKENS = ("StackId",)
# The actions `AWS::StackId` is resolved for: CloudFormation reads, named in full (no wildcard).
STACK_ID_READ_ACTION_RE = re.compile(r"cloudformation:(?:describe|list|get)[a-z]+", re.ASCII)
REF_RE = re.compile(r"\(([^()\s\"]+)\.([A-Za-z:]+)\)")
# A DynamoDB table ARN built from the table's name (`Table.fromTableAttributes({ tableName })`): partition, Region
# and account as the report writes them (a literal or a placeholder), then `table/(<construct path>.Ref)`.
TABLE_ARN_FROM_NAME_RE = re.compile(r"arn:[^:\s]+:dynamodb:[^:\s]*:[^:\s]*:table/\(([^()\s\"]+)\.Ref\)")
# (service, ARN resource type) pairs whose name token may be replaced by `*` (see Resolver._token_resource).
POSITIONAL_TOKEN_TYPES = frozenset({("batch", "job-queue"), ("batch", "job-definition")})
# `arn:<partition>:ecs:<region>:<account>:task-definition/<family>:*` as the Step Functions ECS task writes it: every part but
# the literals is a token (partition, service, Region, account, resource type, family).
ECS_RUN_TASK_TOKEN_RE = re.compile(r"arn:(?:\$\{Token\[[^\]]+\]\}:){4}\$\{Token\[[^\]]+\]\}/\$\{Token\[[^\]]+\]\}:\*")
# An ECS task definition family: letters, digits, hyphens and underscores, at most 255 characters.
ECS_FAMILY_RE = re.compile(r"[A-Za-z0-9_-]{1,255}")
OBJECT_PLACEHOLDER = "[object Object]"
# What a finished plan must not hold: a CDK token, a construct reference, a pseudo placeholder or a JS object.
UNRESOLVED_RE = re.compile(r"\$\{Token\[|\((?:PARTITION|ACCOUNT|REGION)\)|\([^()\s\"]+\.[A-Za-z:]+\)|\[object Object\]")
PSEUDO = ("AWS::Partition", "AWS::Region", "AWS::AccountId")
MAX_REPORTED_ERRORS = 20

# Actions that have no resource-level permissions: `Resource: "*"` is the only valid form, so an Allow
# on them is not a finding. Any other Allow with `Resource: "*"` is listed as REVIEW in the review file.
# The `logs:` entries were checked against the AWS Service Authorization Reference (CloudWatch Logs);
# the rest are listed there without resource types as well. Actions that take resource types are NOT
# on the list even when VAMS grants them on `*` (for example the `ec2:*NetworkInterface` and
# `ec2:*PrivateIpAddresses` actions, `iam:CreateServiceLinkedRole`, `logs:CreateLogStream`).
NO_RESOURCE_LEVEL_ACTIONS = frozenset(
    action.lower()
    for action in (
        "batch:DescribeJobs",
        "cloudwatch:PutMetricData",
        "dynamodb:ListStreams",
        "ec2:DescribeNetworkInterfaces",
        "ec2:DescribeSecurityGroups",
        "ec2:DescribeSubnets",
        "ec2:DescribeVpcs",
        "logs:CreateLogDelivery",
        "logs:DeleteLogDelivery",
        "logs:DeleteResourcePolicy",
        "logs:DescribeLogGroups",
        "logs:DescribeQueries",
        "logs:DescribeResourcePolicies",
        "logs:GetLogDelivery",
        "logs:GetQueryResults",
        "logs:ListLogDeliveries",
        "logs:PutResourcePolicy",
        "logs:StopQuery",
        "logs:UpdateLogDelivery",
        "secretsmanager:GetRandomPassword",
        "xray:GetSamplingRules",
        "xray:GetSamplingTargets",
        "xray:PutTelemetryRecords",
        "xray:PutTraceSegments",
    )
)

NAME_PROPERTY = {
    "AWS::Logs::LogGroup": "LogGroupName",
    "AWS::StepFunctions::StateMachine": "StateMachineName",
    "AWS::DynamoDB::Table": "TableName",
    "AWS::S3::Bucket": "BucketName",
    "AWS::Lambda::Function": "FunctionName",
    "AWS::SQS::Queue": "QueueName",
    "AWS::SNS::Topic": "TopicName",
    "AWS::Events::EventBus": "Name",
    "AWS::CodeBuild::Project": "Name",
    "AWS::BedrockAgentCore::Runtime": "AgentRuntimeName",
    "AWS::SecretsManager::Secret": "Name",
}


# How CloudFormation builds a generated physical name (no explicit name in the template):
# `<stack name part>-<logical id part>-<12 random characters>`, cut to the type's length limit. The logical id
# part gets at most half of what is left after the fixed characters; the stack name part keeps the rest, so it is
# never shorter than ceil((limit - 14) / 2). The stack part is a prefix of the name of the stack that holds the
# resource (a nested stack's name starts with the root stack name plus `-`). The floors below are checked against
# 125 Lambda functions, 27 SQS queues and 6 S3 buckets of a deployed stack tree (the test corpus): every name
# starts with the first FLOOR characters of the root stack name when that name is longer than FLOOR, and with
# `<root stack name>-` otherwise. DynamoDB tables, SNS topics and log groups (limits 255, 256 and 512) keep the
# whole stack name part, so `<root stack name>-*` holds for them. State machines carry no stack part at all.
GENERATED_NAME_FLOOR = {"lambda": 25, "sqs": 33, "s3": 25}
# CloudFormation names a state machine `<logical id>-<random>` (limit 80); an id longer than this is cut.
STATE_MACHINE_LOGICAL_LIMIT = 67
STATE_MACHINE_LOGICAL_KEEP = 33


def generated_prefix(stack: str, floor: int) -> str:
    """The name pattern every generated name of a resource of this stack matches (shortened stack part)."""
    if len(stack) <= floor:
        return f"{stack}-*"
    return f"{stack[:floor]}*"


@dataclass
class Finding:
    kind: str
    severity: str  # info | review | error
    detail: str
    statement: int | None = None

    def as_dict(self) -> dict:
        out = {"kind": self.kind, "severity": self.severity, "detail": self.detail}
        if self.statement is not None:
            out["statement"] = self.statement
        return out


@dataclass
class _Ctx:
    """What one reference needs to become an ARN."""

    partition: str
    region: str
    account: str
    anchor: str  # name pattern for generated names, e.g. `<stack>-*`
    anchor_lower: str  # the same for S3 buckets, whose generated names are lower case
    literal: str | None
    logical_id: str | None
    stack: str
    anchor_lambda: str = ""  # Lambda names: CloudFormation shortens the stack name part (see GENERATED_NAME_FLOOR)
    anchor_sqs: str = ""  # SQS names: the same, with the 80 character limit
    anchor_bucket: str = ""  # S3 names: shortened and lower case (63 character limit)
    name_given: bool = False  # the template sets the name property, as a literal or not


def _arn(c: _Ctx, service: str, rest: str, *, region: bool = True, account: bool = True) -> str:
    return f"arn:{c.partition}:{service}:{c.region if region else ''}:{c.account if account else ''}:{rest}"


def _name(c: _Ctx) -> str:
    return c.literal if c.literal is not None else c.anchor


def _lambda_name(c: _Ctx) -> str:
    return c.literal if c.literal is not None else (c.anchor_lambda or c.anchor)


def _sqs_name(c: _Ctx) -> str:
    return c.literal if c.literal is not None else (c.anchor_sqs or c.anchor)


def _bucket(c: _Ctx) -> str:
    return c.literal if c.literal is not None else (c.anchor_bucket or c.anchor_lower)


# CloudFormation names a CodeBuild project `<logical id, cut>-<12 random characters>` (no stack name part; seen on a
# live stack: `SplatToolboxCodeBuildCodeBu-ysaPFxVWywfy` for a 27 character cut). `Ref` returns that NAME, never an
# ARN, so the name pattern keeps only the first characters of the logical id, short enough to survive the cut.
CODEBUILD_LOGICAL_KEEP = 20


def codebuild_name_pattern(logical_id: str | None) -> str:
    """The pattern every generated name of the CodeBuild project with this logical id matches."""
    return (logical_id or "")[:CODEBUILD_LOGICAL_KEEP] + "*"


def _codebuild_name(c: _Ctx) -> str:
    return c.literal if c.literal is not None else codebuild_name_pattern(c.logical_id)


def _state_machine_pattern(logical_id: str) -> str:
    if len(logical_id) > STATE_MACHINE_LOGICAL_LIMIT:
        return logical_id[:STATE_MACHINE_LOGICAL_KEEP] + "*"
    return logical_id + "-*"


# An AgentCore runtime id is `<AgentRuntimeName>-<10 alphanumeric characters>` and the ARN is
# `arn:<partition>:bedrock-agentcore:<region>:<account>:runtime/<id>` (GetAgentRuntime: agentRuntimeArn and agentRuntimeId
# patterns; Service Authorization Reference: resource type `runtime`). The name is a CloudFormation property that VAMS
# sets to a literal; without a literal that fits the name pattern there is nothing to scope the ARN to, so no rule applies.
AGENT_RUNTIME_NAME_RE = re.compile(r"[a-zA-Z][a-zA-Z0-9_]{0,47}")


def _agent_runtime_arn(c: _Ctx) -> str | None:
    if c.literal is None or not AGENT_RUNTIME_NAME_RE.fullmatch(c.literal):
        return None
    return _arn(c, "bedrock-agentcore", f"runtime/{c.literal}-" + "?" * 10)


# CloudFormation names a generated secret `<logical id cut to 27 characters>-<12 random characters>` (seen on a live
# stack: `ImageTo3dPipelineImageTo3dH-C63izihcTS2K` for a longer logical id), and Secrets Manager appends `-` and 6
# characters to the name inside the ARN. The pattern keeps at most the first SECRET_LOGICAL_KEEP characters of the
# logical id (without the 8 character CDK hash, which may be cut away); a shorter id stays whole. A literal `Name`
# property is kept as is, followed by the 6 character suffix, when it uses only the characters Secrets Manager allows
# in a name (CreateSecret `Name`: 1 to 512 of `A-Za-z0-9/_+=.@-`), so it never carries a wildcard. A `Name` that is a
# token or an intrinsic (`Ref`, `Fn::Join`) gives nothing certain to scope to: no rule applies.
SECRET_LOGICAL_KEEP = 27
SECRET_NAME_RE = re.compile(r"[A-Za-z0-9/_+=.@-]{1,512}")


def secret_name_pattern(logical_id: str | None) -> str:
    """The pattern every generated name of the secret with this logical id matches."""
    return re.sub(r"[0-9A-F]{8}$", "", logical_id or "")[:SECRET_LOGICAL_KEEP] + "*"


def _secret_arn(c: _Ctx) -> str | None:
    if c.literal is not None:
        return _arn(c, "secretsmanager", f"secret:{c.literal}-??????") if SECRET_NAME_RE.fullmatch(c.literal) else None
    if c.name_given:
        return None
    return _arn(c, "secretsmanager", f"secret:{secret_name_pattern(c.logical_id)}")


# (CloudFormation type, attribute) -> builder. A builder returns the ARN (or bare name or id), or None when the
# template does not give it what it needs (the reference is then an error).
REF_TABLE: dict[tuple[str, str], Callable[[_Ctx], str | None]] = {
    ("AWS::DynamoDB::Table", "Arn"): lambda c: _arn(c, "dynamodb", f"table/{_name(c)}"),
    ("AWS::DynamoDB::Table", "StreamArn"): lambda c: _arn(c, "dynamodb", f"table/{_name(c)}/stream/*"),
    # `Ref` of a table is its name: an ARN built from it (`Table.fromTableAttributes({ tableName })`,
    # `arn:<partition>:dynamodb:<region>:<account>:table/(<path>.Ref)`) resolves to the same name as `Arn`.
    ("AWS::DynamoDB::Table", "Ref"): lambda c: _name(c),
    ("AWS::S3::Bucket", "Arn"): lambda c: f"arn:{c.partition}:s3:::{_bucket(c)}",
    ("AWS::S3::Bucket", "Ref"): lambda c: _bucket(c),
    ("AWS::Logs::LogGroup", "Arn"): lambda c: _arn(c, "logs", f"log-group:{_name(c)}:*"),
    ("AWS::Lambda::Function", "Arn"): lambda c: _arn(c, "lambda", f"function:{_lambda_name(c)}"),
    ("AWS::Lambda::Function", "Ref"): lambda c: _lambda_name(c),
    ("AWS::SQS::Queue", "Arn"): lambda c: _arn(c, "sqs", _sqs_name(c)),
    ("AWS::SNS::Topic", "Ref"): lambda c: _arn(c, "sns", _name(c)),
    ("AWS::Events::EventBus", "Arn"): lambda c: _arn(c, "events", f"event-bus/{_name(c)}"),
    ("AWS::StepFunctions::StateMachine", "Ref"): lambda c: _arn(
        c, "states", f"stateMachine:{c.literal if c.literal is not None else _state_machine_pattern(c.logical_id or '')}"
    ),
    ("AWS::OpenSearchServerless::Collection", "Arn"): lambda c: _arn(c, "aoss", "collection/*"),
    ("AWS::Bedrock::Guardrail", "GuardrailArn"): lambda c: _arn(c, "bedrock", "guardrail/*"),
    ("AWS::OpenSearchService::Domain", "Arn"): lambda c: _arn(c, "es", "domain/*"),
    ("AWS::KMS::Key", "Arn"): lambda c: _arn(c, "kms", "key/*"),
    ("AWS::Cognito::UserPool", "Arn"): lambda c: _arn(c, "cognito-idp", f"userpool/{c.region}_*"),
    ("AWS::EC2::Subnet", "Ref"): lambda c: "subnet-*",
    ("AWS::ECR::Repository", "Arn"): lambda c: _arn(c, "ecr", "repository/*"),
    ("AWS::SecretsManager::Secret", "Ref"): _secret_arn,  # `Ref` is the full secret ARN
    ("AWS::WAFv2::WebACL", "Arn"): lambda c: _arn(c, "wafv2", "*/webacl/*"),
    ("AWS::CloudFormation::Stack", "Ref"): lambda c: _arn(c, "cloudformation", f"stack/{c.anchor}/*"),
    ("AWS::CodeBuild::Project", "Ref"): _codebuild_name,  # the project NAME, not an ARN
    ("AWS::CodeBuild::Project", "Arn"): lambda c: _arn(c, "codebuild", "project/*"),
    ("AWS::Batch::JobQueue", "Ref"): lambda c: _arn(c, "batch", "job-queue/*"),
    ("AWS::Batch::JobQueue", "JobQueueArn"): lambda c: _arn(c, "batch", "job-queue/*"),
    ("AWS::CloudFront::Distribution", "Ref"): lambda c: "*",  # an id inside a larger string; see WHOLE_VALUE_REF
    # EFS: `Ref` is the id (`fs-<hex>`, `fsap-<hex>`), `Arn` of a file system is `...:file-system/<id>`. CloudFormation
    # generates every id, so the pattern is the id prefix. `finalize` puts the exact id of a file system in its place
    # (TYPE_WIDE_REFS); an access point id sits in a Condition value, which `finalize` does not rewrite, so it stays `fsap-*`.
    ("AWS::BedrockAgentCore::Runtime", "AgentRuntimeArn"): _agent_runtime_arn,
    ("AWS::EFS::FileSystem", "Arn"): lambda c: _arn(c, "elasticfilesystem", "file-system/fs-*"),
    ("AWS::EFS::FileSystem", "Ref"): lambda c: "fs-*",  # an id inside a larger string
    ("AWS::EFS::AccessPoint", "Ref"): lambda c: "fsap-*",  # an id inside a larger string
}

# A reference that is the whole value stands for the resource itself, not a part of an ARN.
WHOLE_VALUE_REF: dict[tuple[str, str], Callable[[_Ctx], str]] = {
    ("AWS::CloudFront::Distribution", "Ref"): lambda c: f"arn:{c.partition}:cloudfront::{c.account}:distribution/*",
}


# References whose ARN or id is unknown before the deploy. The resolver writes a pattern for each and records which
# construct it stands for (`Resolver.type_wide`), so `finalize` can put the exact ARN in its place after the deploy.
TYPE_WIDE_REFS = frozenset(
    {
        ("AWS::KMS::Key", "Arn"),
        ("AWS::Cognito::UserPool", "Arn"),
        ("AWS::OpenSearchService::Domain", "Arn"),
        ("AWS::OpenSearchServerless::Collection", "Arn"),
        ("AWS::ECR::Repository", "Arn"),
        ("AWS::Bedrock::Guardrail", "GuardrailArn"),
        ("AWS::CloudFront::Distribution", "Ref"),
        ("AWS::WAFv2::WebACL", "Arn"),
        ("AWS::CodeBuild::Project", "Arn"),
        ("AWS::Batch::JobQueue", "Ref"),
        ("AWS::Batch::JobQueue", "JobQueueArn"),
        ("AWS::EC2::Subnet", "Ref"),
        ("AWS::EFS::FileSystem", "Arn"),
        ("AWS::EFS::FileSystem", "Ref"),
    }
)


class Resolver:
    def __init__(self, bundle: Bundle, partition: str, scope_match: str = "prefix"):
        self.bundle = bundle
        self.partition = partition
        self.scope_match = scope_match
        self._errors: list[str] = []
        self.notes: list[tuple] = []  # (role path, statement index, kind, detail) resolved with a rule worth a reviewer's eye
        self.type_wide: dict[str, dict] = {}  # role path -> {(fragment, construct path): record}: the construct behind each type-wide fragment

    # ---- helpers -------------------------------------------------------------------------------------

    def _anchor(self, stack: str) -> tuple[str, str]:
        if self.scope_match == "contains":
            return f"*{stack}*", f"*{stack.lower()}*"
        return f"{stack}-*", f"{stack.lower()}-*"

    def _resource(self, path: str):
        return self.bundle.resources.get(path + "/Resource") or self.bundle.resources.get(path)

    def cfn_type(self, path: str) -> str | None:
        found = self._resource(path)
        return found.type if found else None

    def _ctx(self, path: str) -> _Ctx:
        stack = self.bundle.stack_for(path)
        found = self._resource(path)
        literal = None
        name_given = False
        if found and found.type in NAME_PROPERTY:
            name_given = NAME_PROPERTY[found.type] in found.properties
            value = found.properties.get(NAME_PROPERTY[found.type])
            if isinstance(value, str) and value and not TOKEN_RE.search(value):
                literal = value
        anchor, anchor_lower = self._anchor(stack.name)
        if self.scope_match == "contains":
            def short(floor: int, lower: bool = False) -> str:
                return f"*{(stack.name.lower() if lower else stack.name)[:floor]}*"
        else:
            def short(floor: int, lower: bool = False) -> str:
                return generated_prefix(stack.name.lower() if lower else stack.name, floor)
        return _Ctx(
            self.partition, stack.region, stack.account, anchor, anchor_lower, literal, found.logical_id if found else None, stack.name,
            anchor_lambda=short(GENERATED_NAME_FLOOR["lambda"]),
            anchor_sqs=short(GENERATED_NAME_FLOOR["sqs"]),
            anchor_bucket=short(GENERATED_NAME_FLOOR["s3"], True),
            name_given=name_given,
        )

    def _record_type_wide(self, role_path: str, path: str, attribute: str, fragment: str) -> None:
        found = self._resource(path)
        if found is None or (found.type, attribute) not in TYPE_WIDE_REFS:
            return
        record = {"fragment": fragment, "type": found.type, "attribute": attribute, "constructPath": path, "logicalId": found.logical_id, "stack": self.bundle.stack_for(path).name}
        self.type_wide.setdefault(role_path, {})[(fragment, path)] = record

    def type_wide_refs(self, role_path: str) -> list[dict]:
        return [record for _key, record in sorted(self.type_wide.get(role_path, {}).items())]

    def resolve_ref(self, path: str, attribute: str, where: str) -> str | None:
        if attribute == "AWS::StackId":
            stack = self.bundle.stacks.get(path)
            c = self._ctx(path)
            target = stack.name if stack else c.anchor
            return _arn(c, "cloudformation", f"stack/{target}/*")
        found = self._resource(path)
        if found is None:
            self._errors.append(f"construct path {path!r} is in no template (first seen at {where})")
            return None
        builder = REF_TABLE.get((found.type, attribute))
        if builder is None:
            self._errors.append(f"no rule for {found.type} attribute {attribute} (first seen at {where})")
            return None
        built = builder(self._ctx(path))
        if built is None:
            self._errors.append(f"{found.type} attribute {attribute} needs a literal name in the template, which {path!r} does not have (first seen at {where})")
        return built

    # ---- strings and intrinsics ----------------------------------------------------------------------

    def string(self, value: str, role_path: str, where: str) -> str:
        stack = self.bundle.stack_for(role_path)
        value = (
            value.replace("(PARTITION)", self.partition)
            .replace("${AWS::Partition}", self.partition)
            .replace("(ACCOUNT)", stack.account)
            .replace("(REGION)", stack.region)
        )

        short: list = []  # a reference that stands for a bare `*` (an id inside a larger string)

        def sub(match: re.Match) -> str:
            if match.group(0) == value:
                found = self._resource(match.group(1))
                whole = WHOLE_VALUE_REF.get((found.type, match.group(2))) if found else None
                if whole is not None:
                    fragment = whole(self._ctx(match.group(1)))
                    self._record_type_wide(role_path, match.group(1), match.group(2), fragment)
                    return fragment
            resolved = self.resolve_ref(match.group(1), match.group(2), where)
            if resolved is not None:
                if len(resolved) < 8:
                    short.append((match.group(1), match.group(2)))
                else:
                    self._record_type_wide(role_path, match.group(1), match.group(2), resolved)
            return resolved if resolved is not None else match.group(0)

        result = REF_RE.sub(sub, value)
        if len(short) == 1 and result.count("*") == 1:
            # the id is the `*`: the fragment is the whole value, and `finalize` puts the id in place of the `*`
            self._record_type_wide(role_path, short[0][0], short[0][1], result)
            record = self.type_wide.get(role_path, {}).get((result, short[0][0]))
            if record is not None:  # a type that is not in TYPE_WIDE_REFS (an access point id) records nothing
                record["idInFragment"] = True
        return result

    def _intrinsic(self, value: Any, role_path: str) -> Any:
        if isinstance(value, dict) and len(value) == 1:
            stack = self.bundle.stack_for(role_path)
            (key, inner), = value.items()
            if key == "Ref" and inner in PSEUDO:
                return {"AWS::Partition": self.partition, "AWS::Region": stack.region, "AWS::AccountId": stack.account}[inner]
            if key == "Fn::Join" and isinstance(inner, list) and len(inner) == 2 and isinstance(inner[1], list):
                parts = [self._intrinsic(p, role_path) for p in inner[1]]
                separator = "" if inner[0] in ("", []) else inner[0]  # CDK writes an empty separator as []
                if all(isinstance(p, str) for p in parts) and isinstance(separator, str):
                    return separator.join(parts)
        return value

    def _walk(self, value: Any, role_path: str, where: str) -> Any:
        value = self._intrinsic(value, role_path)
        if isinstance(value, str):
            return self.string(value, role_path, where)
        if isinstance(value, list):
            return [self._walk(item, role_path, where) for item in value]
        if isinstance(value, dict):
            return {key: self._walk(item, role_path, where) for key, item in value.items()}
        return value

    # ---- tokens --------------------------------------------------------------------------------------

    def _token_resource(self, role_path: str, value: str, resources: list, actions: list, siblings: list, where: str, named_actions: bool) -> str | None:
        """Resolve one Resource value that carries a token; None drops the value.

        Rules 1, 2, 3 and 5 tell what the token stands for from the statement's actions, so they apply only when the
        statement lists them in `Action` (and has no `NotAction`): a `NotAction` list names what the statement does not
        allow, which says nothing about the resource. A `NotAction` statement with such a token is an error (exit 3).
        """
        lowered = [a.lower() for a in actions]
        # 1. DynamoDB grant: [tableArn, Lazy(hasIndex ? tableArn/index/* : NO_VALUE)]
        if named_actions and TOKEN_RE.fullmatch(value) and all(a.startswith("dynamodb:") for a in lowered):
            tables = []  # (construct path, the table ARN as the statement writes it)
            for other in resources:
                m = isinstance(other, str) and (
                    re.fullmatch(r"\(([^()\s]+)\.Arn\)", other)
                    or TABLE_ARN_FROM_NAME_RE.fullmatch(other)
                )
                if m and self.cfn_type(m.group(1)) == "AWS::DynamoDB::Table":
                    tables.append((m.group(1), other))
            if len(tables) != 1:
                self._errors.append(f"{where}: DynamoDB index token beside {len(tables)} tables")
                return None
            props = (self._resource(tables[0][0]).properties if self._resource(tables[0][0]) else {})
            if props.get("GlobalSecondaryIndexes") or props.get("LocalSecondaryIndexes"):
                return f"{tables[0][1]}/index/*"
            return None  # an index-less table: the grant adds no index resource
        # 2. SNS publish to the asset topics: an ARN built from a token
        if named_actions and TOKEN_RE.fullmatch(value) and all(a.startswith("sns:") for a in lowered):
            stack = self.bundle.stack_for(role_path)
            self.notes.append((role_path, -1, "sns-asset-topic", "an sns resource that is a CDK token was scoped to the AssetTopic* topics of this account and Region: check that the role publishes to nothing else"))
            return f"arn:{self.partition}:sns:{stack.region}:{stack.account}:AssetTopic*"
        # 3. Step Functions .sync child: execution:<child state machine name>*
        if named_actions and ":states:" in value and ":execution:" in value and all(a.startswith("states:") for a in lowered):
            names = []
            for other in siblings:
                other_actions = other.get("Action", [])
                other_actions = other_actions if isinstance(other_actions, list) else [other_actions]
                if "states:startexecution" not in [a.lower() for a in other_actions]:
                    continue
                other_res = other.get("Resource", [])
                for ref in other_res if isinstance(other_res, list) else [other_res]:
                    m = isinstance(ref, str) and re.fullmatch(r"\(([^()\s]+)\.Ref\)", ref)
                    found = self._resource(m.group(1)) if m else None
                    if found and found.type == "AWS::StepFunctions::StateMachine":
                        literal = found.properties.get("StateMachineName")
                        names.append(literal if isinstance(literal, str) else (_state_machine_pattern(found.logical_id)[:-1] if len(found.logical_id) <= STATE_MACHINE_LOGICAL_LIMIT else found.logical_id[:STATE_MACHINE_LOGICAL_KEEP]))
            if len(set(names)) == 1:
                return TOKEN_RE.sub(lambda _m: names[0], value)
        # 4. A token that is only the name of a resource whose type the ARN states: scoped to every resource
        # of that type in this account and Region until `finalize` reads the real name from CloudFormation.
        positional = re.fullmatch(r"(arn:[\w-]+:([\w-]+):[\w-]*:\d*:([\w-]+)/)(\$\{Token\[[^\]]+\]\})(\*?)", value)
        if positional and (positional.group(2), positional.group(3)) in POSITIONAL_TOKEN_TYPES:
            named = self._batch_literal_name(role_path, positional.group(3))
            if named is not None:
                return positional.group(1) + named + positional.group(5)
            self.notes.append((role_path, -1, "token-by-position", f"{positional.group(2)} {positional.group(3)} name is a CDK token: scoped to every {positional.group(3)} of the account and Region"))
            return positional.group(1) + "*"
        # 5. Step Functions `ecs:RunTask` on the task definition: CDK builds `arn:<partition>:ecs:<region>:<account>:
        # task-definition/<family>:*` from six tokens. The task definition is the one built next to the role
        # (the pipeline's own); its family is a literal in the template and the revision is the wildcard.
        if named_actions and ECS_RUN_TASK_TOKEN_RE.fullmatch(value) and lowered == ["ecs:runtask"]:
            family = self._nearest_literal(role_path, "AWS::ECS::TaskDefinition", "Family")
            if family is not None and ECS_FAMILY_RE.fullmatch(family):
                stack = self.bundle.stack_for(role_path)
                self.notes.append((role_path, -1, "ecs-run-task-definition", f"an ecs:RunTask resource that is a CDK token was scoped to the task definition family {family} of this account and Region (every revision)"))
                return f"arn:{self.partition}:ecs:{stack.region}:{stack.account}:task-definition/{family}:*"
            self._errors.append(f"{where}: the ecs:RunTask task definition is a CDK token and the task definition built next to the role has no literal family (or there is more than one)")
            return None
        self._errors.append(f"{where}: unresolved CDK token in a resource of {actions[0] if actions else '?'}")
        return None

    def _pseudo_resource(self, role_path: str, value: str, actions: list, named_actions: bool, managed: bool, where: str) -> str | None:
        """Resolve a Resource value that carries a pseudo parameter token; None drops the value.

        `AWS::StackId` alone, in a statement of the role's own policy whose `Action` (and no `NotAction`) names only
        CloudFormation read actions (`Describe*`, `List*`, `Get*`, each in full), is the ID of the stack whose template
        holds the role: the top-level stack itself, or a nested stack of it (`<stack name>-*`). Anything else, or a role
        whose stack is not certain, is an error.
        """
        name = PSEUDO_TOKEN_ANY_RE.search(value).group(1)
        stack_id_form = (
            name in RESOLVED_PSEUDO_TOKENS
            and PSEUDO_TOKEN_RE.fullmatch(value) is not None
            and not managed
            and named_actions
            and bool(actions)
            and all(isinstance(a, str) and a.lower().startswith("cloudformation:") for a in actions)
        )
        if stack_id_form and all(STACK_ID_READ_ACTION_RE.fullmatch(a.lower()) for a in actions):
            holding = self.bundle.holding_stack(role_path)
            if holding is not None:
                c = self._ctx(role_path)
                return _arn(c, "cloudformation", f"stack/{c.stack if holding == 'top' else c.anchor}/*")
            self._errors.append(f"{where}: the stack that holds the role is not certain from the templates and the construct tree, so AWS::StackId is not resolved")
            return None
        if stack_id_form:
            self._errors.append(f"{where}: AWS::{name} is resolved only for CloudFormation read actions named in full (Describe*, List*, Get*)")
            return None
        self._errors.append(f"{where}: unresolved AWS::{name} pseudo parameter in a resource of {actions[0] if actions else '?'}")
        return None

    def _batch_literal_name(self, role_path: str, kind: str) -> str | None:
        """The literal name of the one Batch job definition or queue built next to this role, else None.

        The token stands for a resource of the same pipeline construct as the role. The closest resource of
        the type (longest shared construct path, at least three segments) is used only when it is the only one
        at that depth and the template gives it a literal name.
        """
        cfn_type, name_property = {
            "job-definition": ("AWS::Batch::JobDefinition", "JobDefinitionName"),
            "job-queue": ("AWS::Batch::JobQueue", "JobQueueName"),
        }[kind]
        return self._nearest_literal(role_path, cfn_type, name_property)

    def _nearest_literal(self, role_path: str, cfn_type: str, name_property: str) -> str | None:
        """The literal `name_property` of the one `cfn_type` resource closest to the role in the construct tree, else None."""
        mine = role_path.split("/")
        best, found = 0, []
        for path, resource in self.bundle.resources.items():
            if resource.type != cfn_type:
                continue
            shared = 0
            for a, b in zip(mine, path.split("/")):
                if a != b:
                    break
                shared += 1
            if shared > best:
                best, found = shared, [resource]
            elif shared == best:
                found.append(resource)
        if best < 3 or len(found) != 1:
            return None
        name = found[0].properties.get(name_property)
        return name if isinstance(name, str) and name and not TOKEN_RE.search(name) else None

    # ---- statements ----------------------------------------------------------------------------------

    def _statement(self, role_path: str, index: int, stmt: dict, siblings: list, managed: bool = False) -> dict | None:
        where = f"{role_path} statement {index}"
        stmt = copy.deepcopy(stmt)
        actions = stmt.get("Action", stmt.get("NotAction", []))
        actions = actions if isinstance(actions, list) else [actions]
        named_actions = "Action" in stmt and "NotAction" not in stmt
        if "Resource" in stmt:
            resources = stmt["Resource"] if isinstance(stmt["Resource"], list) else [stmt["Resource"]]
            kept = []
            for value in resources:
                if (
                    value == OBJECT_PLACEHOLDER
                    and "Action" in stmt
                    and "NotAction" not in stmt
                    and actions
                    and all(isinstance(a, str) and STACK_ID_READ_ACTION_RE.fullmatch(a.lower()) for a in actions)
                ):
                    # The report prints the id of a nested stack as a JavaScript object. It stands for
                    # a stack of this deployment: the generated nested stack names start with the root stack name.
                    # Only for CloudFormation reads named in full, as for the AWS::StackId token; any other
                    # statement keeps the object text and is refused below.
                    stack = self.bundle.stack_for(role_path)
                    anchor, _lower = self._anchor(stack.name)
                    kept.append(f"arn:{self.partition}:cloudformation:{stack.region}:{stack.account}:stack/{anchor}/*")
                    self.notes.append((role_path, index, "object-placeholder", "a nested stack id that the report prints as an object was scoped to the stacks of this deployment"))
                elif isinstance(value, str) and PSEUDO_TOKEN_ANY_RE.search(value):
                    replaced = self._pseudo_resource(role_path, value, actions, named_actions, managed, where)
                    if replaced is not None:
                        kept.append(replaced)
                elif isinstance(value, str) and TOKEN_RE.search(value):
                    replaced = self._token_resource(role_path, value, resources, actions, siblings, where, named_actions)
                    if replaced is not None:
                        kept.append(replaced)
                else:
                    kept.append(value)
            if not kept:
                return None
            stmt["Resource"] = kept
        original_condition = copy.deepcopy(stmt.get("Condition"))
        stmt = self._walk(stmt, role_path, where)
        stmt = self._condition_operators(stmt, original_condition)
        if OBJECT_PLACEHOLDER in json.dumps(stmt):
            self._errors.append(f"{where}: the report holds an unresolved object value")
        if TOKEN_RE.search(json.dumps(stmt)):
            self._errors.append(f"{where}: unresolved CDK token outside a resource of {actions[0] if actions else '?'}")
        return stmt

    @staticmethod
    def _condition_operators(stmt: dict, original: dict | None) -> dict:
        """A reference that resolved to a pattern under an exact operator would never match: use the Like form."""
        condition = stmt.get("Condition")
        if not condition or not original:
            return stmt
        pattern = re.compile(r"((?:ForAnyValue|ForAllValues):)?(StringEquals|ArnEquals)(IfExists)?")
        for operator in list(condition):
            match = pattern.fullmatch(operator)
            if not match:
                continue
            like = (match.group(1) or "") + ("StringLike" if match.group(2) == "StringEquals" else "ArnLike") + (match.group(3) or "")
            for key in list(condition[operator]):
                values = condition[operator][key]
                values = values if isinstance(values, list) else [values]
                before = original.get(operator, {}).get(key)
                before = before if isinstance(before, list) else [before]
                from_reference = any(isinstance(v, str) and (REF_RE.search(v) or TOKEN_RE.search(v)) for v in before)
                if from_reference and any(isinstance(v, str) and ("*" in v or "?" in v) for v in values):
                    unique = sorted(set(values))
                    condition.setdefault(like, {})[key] = unique[0] if len(unique) == 1 else unique
                    del condition[operator][key]
            if not condition[operator]:
                del condition[operator]
        return stmt

    def resolve_statements(self, role: ReportRole) -> list[dict]:
        raw = role.identity_statements + role.managed_statements
        out = []
        for index, stmt in enumerate(raw):
            resolved = self._statement(role.path, index, stmt, raw, managed=index >= len(role.identity_statements))
            if resolved is not None:
                out.append(resolved)
        return merge_statements(out)

    # ---- trust ---------------------------------------------------------------------------------------

    def resolve_trust(self, role: ReportRole, placeholders: list) -> list:
        stack = self.bundle.stack_for(role.path)
        statements = []
        for index, stmt in enumerate(role.trust):
            stmt = copy.deepcopy(stmt)
            for operator, pairs in (stmt.get("Condition") or {}).items():
                for key, value in list(pairs.items()):
                    pairs[key] = self._intrinsic(value, role.path)
                    if isinstance(pairs[key], dict):
                        if key in COGNITO_AUDIENCE_KEYS and list(pairs[key]) == ["Ref"]:
                            # The identity pool does not exist before the first deploy: a never-matching
                            # placeholder under the report's own operator; `finalize` sets the real id.
                            placeholders.append(
                                {
                                    "kind": "cognito-identity-pool-id",
                                    "role": role.path,
                                    "operator": operator,
                                    "key": key,
                                    "reference": pairs[key]["Ref"],
                                }
                            )
                            pairs[key] = placeholder_audience(stack.region)
                        else:
                            self._errors.append(f"{role.path} trust statement {index}: unresolved value for {key}")
            statements.append(self._walk(stmt, role.path, f"{role.path} trust statement {index}"))
        return statements

    def check_resolved(self, role_path: str, label: str, value: Any) -> None:
        """R8: nothing unresolved may reach the plan, whichever field it sits in."""
        if UNRESOLVED_RE.search(json.dumps(value)):
            self._errors.append(f"{role_path} {label}: an unresolved reference or CDK token is left")

    def take_errors(self) -> list[str]:
        errors, self._errors = self._errors, []
        return errors

    def raise_if_errors(self) -> None:
        errors = self.take_errors()
        if errors:
            # one line per rule gap, not per statement: the first location is enough to find it
            first: dict[str, str] = {}
            for error in errors:
                first.setdefault(re.sub(r" \(first seen at .*\)$", "", error) if "(first seen at" in error else error, error)
            unique = sorted(first.values())
            shown = unique[:MAX_REPORTED_ERRORS]
            more = f" (+{len(unique) - len(shown)} more)" if len(unique) > len(shown) else ""
            raise UnresolvedError(f"{len(unique)} unresolved reference(s): " + "; ".join(shown) + more)


# ---- merging and findings ------------------------------------------------------------------------------


def _as_list(value: Any) -> list:
    return value if isinstance(value, list) else [value]


def merge_statements(statements: list[dict]) -> list[dict]:
    """Union Resource of statements that differ only in it, then Action of those with equal Resource.

    The result grants exactly what the input granted. Output is sorted, so it does not depend on the
    order of the report.
    """
    first: dict[str, dict] = {}
    for stmt in statements:
        key = json.dumps({k: v for k, v in stmt.items() if k != "Resource"}, sort_keys=True)
        entry = first.setdefault(key, {"stmt": stmt, "resources": set(), "plain": "Resource" in stmt})
        if "Resource" in stmt:
            entry["resources"].update(json.dumps(r, sort_keys=True) for r in _as_list(stmt["Resource"]))
    merged = []
    for entry in first.values():
        stmt = dict(entry["stmt"])
        if entry["plain"]:
            stmt["Resource"] = [json.loads(r) for r in sorted(entry["resources"])]
        merged.append(stmt)
    second: dict[str, dict] = {}
    out: list[dict] = []
    for stmt in merged:
        if "Action" in stmt and "Resource" in stmt and "Condition" not in stmt and stmt.get("Effect") == "Allow" and "Sid" not in stmt:
            key = json.dumps({"Effect": stmt["Effect"], "Resource": stmt["Resource"]}, sort_keys=True)
            if key in second:
                second[key]["Action"] = sorted(set(second[key]["Action"]) | set(_as_list(stmt["Action"])))
                continue
            stmt = dict(stmt, Action=sorted(set(_as_list(stmt["Action"]))))
            second[key] = stmt
        out.append(stmt)
    for stmt in out:
        if "Action" in stmt:
            stmt["Action"] = sorted(set(_as_list(stmt["Action"])))
        if isinstance(stmt.get("Resource"), list) and len(stmt["Resource"]) == 1:
            stmt["Resource"] = stmt["Resource"][0]
        if isinstance(stmt.get("Action"), list) and len(stmt["Action"]) == 1:
            stmt["Action"] = stmt["Action"][0]
    return sorted(out, key=lambda s: json.dumps(s, sort_keys=True))


_RESOURCE_PART = re.compile(r"^arn:[^:]*:[^:]*:[^:]*:[^:]*:(.*)$")
# The part of an ARN after the account that covers every resource of a type: `collection/*`, `*`,
# `*/webacl/*`, `userpool/<region>_*`, `subnet/subnet-*`, `pipeline/*/execution/*`.
_TYPE_WIDE = re.compile(r"^(?:[\w.-]+[:/]\*|\*|\*/[\w-]+/\*|userpool/[a-z0-9-]+_\*|subnet/subnet-\*|file-system/fs-\*|access-point/fsap-\*|[\w-]+/\*/[\w-]+/\*)$")


def statement_findings(statements: list[dict]) -> list[Finding]:
    findings: list[Finding] = []
    for index, stmt in enumerate(statements):
        if stmt.get("Effect") == "Deny":
            continue  # a Deny on a wide resource narrows nothing and grants nothing
        actions = [a for a in _as_list(stmt.get("Action", [])) if isinstance(a, str)]
        resources = [r for r in _as_list(stmt.get("Resource", [])) if isinstance(r, str)]
        for value in resources:
            if value == "*":
                if actions and all(a.lower() in NO_RESOURCE_LEVEL_ACTIONS for a in actions):
                    findings.append(Finding("wildcard-resource-allowed", "info", "Resource * on actions without resource-level permissions", index))
                else:
                    findings.append(Finding("wildcard-resource-review", "review", "Resource * on: " + ", ".join(actions), index))
            elif "*" in value or "?" in value:
                part = _RESOURCE_PART.match(value)
                tail = part.group(1) if part else value
                fixed_fields = value.split(":")[3:5] if value.startswith("arn:") else []
                if any("*" in field or "?" in field for field in fixed_fields) or (
                    not _TYPE_WIDE.match(tail) and re.match(r"^(?:[\w.-]+[:/])?\*", tail)
                ):
                    findings.append(Finding("leading-wildcard", "review", value + " on: " + ", ".join(actions), index))
                elif _TYPE_WIDE.match(tail):
                    findings.append(Finding("type-wide", "review", value + " on: " + ", ".join(actions), index))
                else:
                    findings.append(Finding("pattern", "info", value, index))
        if "NotAction" in stmt or "NotResource" in stmt:
            findings.append(Finding("not-element", "review", "NotAction or NotResource statement", index))
        for value in resources:
            if re.fullmatch(r"arn:[\w-]+:iam::\d{12}:role", value):
                findings.append(Finding("nameless-role-arn", "review", "role ARN without a role name (discovery report)", index))
    return findings
