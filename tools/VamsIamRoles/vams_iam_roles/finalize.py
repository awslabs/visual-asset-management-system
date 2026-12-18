"""`finalize` and `narrow`: replace what the first plan could only pattern-match or placeholder, after the first deploy.

`finalize` reads the physical ids of the deployed stack tree (CloudFormation, nested stacks included) and
rewrites a resource pattern to the exact ARNs it matches. A pattern is only ever replaced by ARNs that the
pattern itself matches, so a rewrite can never widen a statement. It also records, per role that holds a
placeholder Cognito identity pool id, the real pool id as a pending narrowing. It changes no live role.

`narrow` is the explicit, confirmed step that writes the real pool id into the live trust documents. The old
value must be the never-matching placeholder and the new one a pool that exists in this account; the operator
confirms each pool id on the command line.
"""

from __future__ import annotations

import copy
import re
from typing import Any

from .aws import POOL_ID_RE, Aws, AwsError, identity_pool_verifier, is_missing, is_placeholder_pool, paged
from .canon import same_doc
from .errors import EXIT_DRIFT, EXIT_OK, InputError, TrustGuardError, UsageError
from .layout import build_layout
from .live import OWNER_TAG_KEY, audiences, deployment_stack, guarded_trust, owner_tag_value, trust_audit
from .resolver import Finding, codebuild_name_pattern, secret_name_pattern, statement_findings
from .trust import COGNITO_AUDIENCE_KEYS, PLACEHOLDER_RE

MAX_EXACT_PER_PATTERN = 50
# Finding kinds that `statement_findings` produces; they are recomputed after a rewrite, the others are kept.
RECOMPUTED_KINDS = {"wildcard-resource-allowed", "wildcard-resource-review", "leading-wildcard", "type-wide", "pattern", "not-element", "nameless-role-arn", "layout"}


def _arn_physical(partition: str, region: str, account: str, physical: str) -> str | None:
    return physical if physical.startswith(f"arn:{partition}:") else None


ARN_BUILDERS = {
    "AWS::StepFunctions::StateMachine": _arn_physical,
    "AWS::SecretsManager::Secret": _arn_physical,
    "AWS::Batch::JobQueue": _arn_physical,
    "AWS::Batch::JobDefinition": _arn_physical,
    "AWS::CodeBuild::Project": lambda p, r, a, phys: f"arn:{p}:codebuild:{r}:{a}:project/{phys}",
    "AWS::EC2::Subnet": lambda p, r, a, phys: f"arn:{p}:ec2:{r}:{a}:subnet/{phys}",
    "AWS::Logs::LogGroup": lambda p, r, a, phys: f"arn:{p}:logs:{r}:{a}:log-group:{phys}:*",
}


def _partition_arn(service: str, rest: str, *, region: bool = True):
    return lambda p, r, a, x: f"arn:{p}:{service}:{r if region else ''}:{a}:{rest.format(x)}"


def _waf_arn(p: str, r: str, a: str, x: str) -> str | None:
    match = re.fullmatch(r"([\w-]+)\|([0-9a-f-]{36})\|(REGIONAL|CLOUDFRONT)", x)
    if not match:
        return None
    name, acl_id, scope = match.groups()
    if scope == "CLOUDFRONT":  # the global ACL lives in us-east-1 whatever Region the role is in
        return f"arn:{p}:wafv2:us-east-1:{a}:global/webacl/{name}/{acl_id}"
    return f"arn:{p}:wafv2:{r}:{a}:regional/webacl/{name}/{acl_id}"


def _guardrail_arn(p: str, r: str, a: str, x: str) -> str | None:
    if x.startswith("arn:"):
        return x if re.fullmatch(rf"arn:{re.escape(p)}:bedrock:{re.escape(r)}:{a}:guardrail/[a-z0-9]+", x) else None
    return f"arn:{p}:bedrock:{r}:{a}:guardrail/{x}" if re.fullmatch(r"[a-z0-9]+", x) else None


# CloudFormation type -> (pattern the physical id must match, builder of the exact ARN or id). `Ref` is the physical id
# (https://docs.aws.amazon.com/AWSCloudFormation/latest/TemplateReference/): KMS key id, Cognito user pool id,
# OpenSearch domain name, OpenSearch Serverless collection id, ECR repository name, CloudFront distribution id,
# WAFv2 `name|id|scope`, Bedrock guardrail ARN (the Ref section of that page is empty; an id is accepted as well).
# The Batch queue Ref is the ARN, the CodeBuild project Ref the name and the subnet Ref the subnet id.
TYPE_WIDE_EXACT = {
    "AWS::KMS::Key": (r"mrk-[0-9a-f]{32}|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", _partition_arn("kms", "key/{}")),
    "AWS::Cognito::UserPool": (r"[a-z0-9-]+_[A-Za-z0-9]+", _partition_arn("cognito-idp", "userpool/{}")),
    "AWS::OpenSearchService::Domain": (r"[a-z][a-z0-9-]{2,27}", _partition_arn("es", "domain/{}")),
    "AWS::OpenSearchServerless::Collection": (r"[a-z0-9]{3,40}", _partition_arn("aoss", "collection/{}")),
    "AWS::ECR::Repository": (r"[a-z0-9][a-z0-9._/-]*", _partition_arn("ecr", "repository/{}")),
    "AWS::Bedrock::Guardrail": (r".+", _guardrail_arn),
    "AWS::CloudFront::Distribution": (r"E[A-Z0-9]{5,20}", lambda p, r, a, x: f"arn:{p}:cloudfront::{a}:distribution/{x}"),
    "AWS::WAFv2::WebACL": (r".+", _waf_arn),
    "AWS::CodeBuild::Project": (r"[\w-]{1,255}", lambda p, r, a, x: f"arn:{p}:codebuild:{r}:{a}:project/{x}"),
    "AWS::Batch::JobQueue": (r".+", lambda p, r, a, x: _arn_physical(p, r, a, x)),
    "AWS::EC2::Subnet": (r"subnet-[0-9a-f]+", lambda p, r, a, x: x),  # the fragment is `subnet-*`, an id inside an ARN
    # EFS file system id: `fs-` and 8 to 40 hex digits (the CloudFormation property pattern); `Ref` is the id itself.
    "AWS::EFS::FileSystem": (r"fs-[0-9a-f]{8,40}", _partition_arn("elasticfilesystem", "file-system/{}")),
}


def exact_for_ref(entry: dict, index: dict, account: str, partition: str) -> str | None:
    """The exact ARN (or id) of the one deployed resource a type-wide fragment was made for, else None.

    None when the resource is not in the stack tree, appears more than once (the same logical id in two stacks), or its
    physical id does not look like the type's id: the wide scope then stays and is reported.
    """
    rule = TYPE_WIDE_EXACT.get(entry.get("type"))
    found = [r for r in index.get((entry.get("type"), entry.get("logicalId")), []) if entry.get("stack") in (None, r.get("root"))]
    if rule is None or len(found) != 1 or not found[0]["physical"]:
        return None
    pattern, build = rule
    physical = found[0]["physical"]
    if entry["type"] not in ("AWS::Batch::JobQueue", "AWS::Bedrock::Guardrail") and not re.fullmatch(pattern, physical):
        return None
    if entry.get("idInFragment"):  # the fragment is a whole value with the id as its one `*`
        fragment = entry["fragment"]
        if fragment.count("*") != 1 or not re.fullmatch(r"[\w-]+", physical):
            return None
        # the pattern keeps the id's own prefix before the `*` (`subnet-*`, `fs-*`): the physical id carries it already
        head, tail = fragment.split("*")
        prefix = re.search(r"[a-z]+-$", head)
        if prefix and physical.startswith(prefix.group(0)):
            head = head[: -len(prefix.group(0))]
        return head + physical + tail
    exact = build(partition, found[0]["region"], account, physical)
    return exact if exact and "*" not in exact and "?" not in exact else None


def rewrite_type_wide(role: dict, statements: list[dict], index: dict, account: str, partition: str) -> tuple[list[dict], int]:
    """Replace each recorded type-wide fragment by the exact ARN of its resource; never anything the old value does not match.

    Entries that share a fragment (three ECR repositories) are replaced together by the union of their exact ARNs, and
    not at all when one of them cannot be found: leaving the wide scope is the only way not to cut a role off.
    A value with two different fragments stays as it is.
    """
    groups: dict[str, list[dict]] = {}
    for entry in role.get("typeWideRefs") or []:
        groups.setdefault(entry["fragment"], []).append(entry)
    replacement: dict[str, list[str]] = {}
    for fragment, entries in groups.items():
        exacts = [exact_for_ref(e, index, account, partition) for e in entries]
        if all(exacts):
            replacement[fragment] = sorted(set(exacts))
    out = copy.deepcopy(statements)
    count = 0
    for statement in out:
        if statement.get("Effect") != "Allow" or "Resource" not in statement:
            continue
        resources = statement["Resource"] if isinstance(statement["Resource"], list) else [statement["Resource"]]
        new: list = []
        changed = False
        for value in resources:
            present = [f for f in groups if isinstance(value, str) and f in value]
            if len(present) == 1 and present[0] in replacement:
                candidates = [value.replace(present[0], exact) for exact in replacement[present[0]]]
                if len(candidates) <= MAX_EXACT_PER_PATTERN and all(iam_glob(value, c) for c in candidates):  # a rewrite never widens
                    new.extend(candidates)
                    count += 1
                    changed = True
                    continue
            new.append(value)
        if changed:
            unique = sorted(set(new))
            statement["Resource"] = unique if len(unique) > 1 else unique[0]
    left = [e for e in role.get("typeWideRefs") or [] if any(isinstance(v, str) and e["fragment"] in v for st in out for v in _resources(st))]
    if left:
        role["typeWideRefs"] = left
    else:
        role.pop("typeWideRefs", None)
    return out, count


def _resources(statement: dict) -> list:
    value = statement.get("Resource", [])
    return value if isinstance(value, list) else [value]


def stack_resources(aws: Aws, stacks: list[tuple[str, str]], explicit: bool) -> tuple[list[dict], list[str]]:
    """Every resource of the stack trees: [{type, logical, physical, region}], and the names of stacks not found."""
    out: list[dict] = []
    missing: list[str] = []
    seen: set = set()

    def walk(name: str, region: str, root: str) -> None:
        if name in seen:
            return
        seen.add(name)
        client = aws.client("cloudformation", region)
        for item in paged(client, "list_stack_resources", "StackResourceSummaries", StackName=name):
            physical = item.get("PhysicalResourceId") or ""
            out.append({"type": item["ResourceType"], "logical": item["LogicalResourceId"], "physical": physical, "region": region, "root": root})
            if item["ResourceType"] == "AWS::CloudFormation::Stack" and physical.startswith("arn:"):
                walk(physical, physical.split(":")[3], root)

    for name, region in stacks:
        try:
            walk(name, region, name)
        except Exception as error:
            if getattr(error, "response", {}).get("Error", {}).get("Code") == "ValidationError" and not explicit:
                missing.append(name)
                continue
            raise
    return out, missing


def own_pool_verifier(aws: Aws, plan: dict):
    """A callable that says whether an identity pool id is a pool of this plan's own deployment.

    The pool must be an `AWS::Cognito::IdentityPool` resource of the deployment's core stack, the one the owner tag
    names (`live.deployment_stack`; CloudFormation ListStackResources, nested stacks included, read once and only when a
    real pool id is first asked about), and must exist in the account (DescribeIdentityPool). A pool of another stack
    is refused, also when the plan lists that stack: naming another deployment's core stack changes the owner tag, so
    that plan cannot write to this deployment's roles. Read-only.
    """
    exists = identity_pool_verifier(aws, plan["generatedFrom"]["account"])
    own: dict = {}

    def verify(pool_id: str) -> bool:
        if not isinstance(pool_id, str) or not POOL_ID_RE.match(pool_id) or is_placeholder_pool(pool_id):
            return False
        if "pools" not in own:
            core = deployment_stack(plan)
            stacks = [(s["name"], s["region"]) for s in plan["generatedFrom"].get("stacks", []) if isinstance(s, dict) and s.get("name") == core and s.get("region")][:1]
            resources, _missing = stack_resources(aws, stacks, False) if stacks else ([], [])
            own["pools"] = {r["physical"] for r in resources if r["type"] == "AWS::Cognito::IdentityPool" and r["physical"]}
        return pool_id in own["pools"] and exists(pool_id)

    return verify


HASH_SUFFIX = re.compile(r"[0-9A-F]{8}$")


def logical_base(logical: str) -> str:
    """The logical id without the 8-character hash CDK appends: the part the planner copied into a pattern."""
    return HASH_SUFFIX.sub("", logical) if HASH_SUFFIX.search(logical) and len(logical) > 8 else logical


def exact_arns(resources: list[dict], account: str, partition: str) -> list[tuple[str, str]]:
    """(ARN, logical id base) of every deployed resource of a type whose pattern can be made exact."""
    arns = set()
    for r in resources:
        builder = ARN_BUILDERS.get(r["type"])
        if builder and r["physical"]:
            arn = builder(partition, r["region"], account, r["physical"])
            if arn:
                arns.add((arn, logical_base(r["logical"])))
        if r["type"] == "AWS::CodeBuild::Project" and r["physical"]:
            # `Ref` of a project is its name: the log group and report group statements carry the name pattern.
            base = codebuild_name_pattern(r["logical"])[:-1]
            name = r["physical"]
            for arn in (
                f"arn:{partition}:logs:{r['region']}:{account}:log-group:/aws/codebuild/{name}",
                f"arn:{partition}:logs:{r['region']}:{account}:log-group:/aws/codebuild/{name}:*",
                f"arn:{partition}:codebuild:{r['region']}:{account}:report-group/{name}-*",
            ):
                arns.add((arn, base))
        if r["type"] == "AWS::SecretsManager::Secret" and r["physical"]:
            # A generated secret name keeps only the first characters of the logical id: the pattern carries that cut,
            # not the whole logical id, so the cut is the base it is matched by.
            arn = _arn_physical(partition, r["region"], account, r["physical"])
            if arn:
                arns.add((arn, secret_name_pattern(r["logical"])[:-1]))
    return sorted(arns)


def iam_glob(pattern: str, text: str) -> bool:
    """IAM pattern match: `*` and `?` only (fnmatch would also read `[...]` as a character class)."""
    return re.fullmatch("".join(".*" if c == "*" else "." if c == "?" else re.escape(c) for c in pattern), text, re.DOTALL) is not None


def narrow_resource(pattern: str, candidates: list[tuple[str, str]]) -> list[str] | None:
    """The exact ARNs a pattern matches, or None when it stays as it is.

    A pattern is only rewritten when it carries the logical id of the resource it was made for (before its first
    wildcard), so a deliberately broad pattern such as `stateMachine:vams-*`, which also covers resources created
    at run time, is never narrowed. A rewrite never returns anything the pattern does not match.
    """
    if "*" not in pattern or pattern == "*":
        return None
    first = pattern.index("*")
    matches = sorted(
        arn
        for arn, base in candidates
        if len(base) >= 6 and arn != pattern and iam_glob(pattern, arn) and 0 <= pattern.find(base) and pattern.find(base) + len(base) <= first
    )
    if not matches or len(matches) > MAX_EXACT_PER_PATTERN:
        return None
    assert all(iam_glob(pattern, m) for m in matches)  # a rewrite never widens
    return matches


def rewrite_statements(statements: list[dict], candidates: list[tuple[str, str]]) -> tuple[list[dict], int]:
    out = copy.deepcopy(statements)
    rewritten = 0
    for statement in out:
        if statement.get("Effect") != "Allow" or "Resource" not in statement:
            continue
        resources = statement["Resource"] if isinstance(statement["Resource"], list) else [statement["Resource"]]
        new: list[str] = []
        changed = False
        for resource in resources:
            exact = narrow_resource(resource, candidates) if isinstance(resource, str) else None
            if exact:
                new.extend(exact)
                rewritten += 1
                changed = True
            else:
                new.append(resource)
        unique = sorted(set(new))
        if changed:
            statement["Resource"] = unique if len(unique) > 1 else unique[0]
    return out, rewritten


def _placeholder_values(trust: dict) -> list[tuple[str, str, str]]:
    found = []
    for statement in trust.get("Statement", []):
        for operator, pairs in (statement.get("Condition") or {}).items():
            for key, value in pairs.items():
                if key in COGNITO_AUDIENCE_KEYS:
                    for v in value if isinstance(value, list) else [value]:
                        if isinstance(v, str) and PLACEHOLDER_RE.match(v):
                            found.append((operator, key, v))
    return found


def run_finalize(plan: dict, aws: Aws, stack_names: list[str]) -> tuple[dict, dict]:
    generated = plan["generatedFrom"]
    account, partition = generated["account"], generated["partition"]
    caller, caller_partition = aws.identity()
    if caller != account or caller_partition != partition:
        raise AwsError("the AWS credentials belong to another account or partition than the plan")
    declared = {s["name"]: s["region"] for s in generated.get("stacks", [])}
    if stack_names:
        unknown = sorted(set(stack_names) - set(declared))
        if unknown:
            raise UsageError(f"stack not part of the plan: {unknown[0]}")
        wanted = [(n, declared[n]) for n in stack_names]
    else:
        wanted = sorted(declared.items())
    resources, missing = stack_resources(aws, wanted, bool(stack_names))
    if not resources:
        raise InputError("no stack resources were found: deploy the stacks first, or name them with --stack")
    candidates = exact_arns(resources, account, partition)
    pools = {r["logical"]: r["physical"] for r in resources if r["type"] == "AWS::Cognito::IdentityPool"}
    index: dict = {}
    for r in resources:
        index.setdefault((r["type"], r["logical"]), []).append(r)

    new_plan = copy.deepcopy(plan)
    rewritten_total = 0
    narrowing: list[dict] = []
    mapped = bool(generated.get("mappedReport"))
    prefix = plan["options"].get("namePrefix", "vams-pcr")
    unresolved_pools: list[str] = []
    type_wide_replaced = 0
    for role in new_plan["roles"]:
        statements, count = rewrite_statements(role["statements"], candidates)
        statements, wide_count = rewrite_type_wide(role, statements, index, account, partition)
        rewritten_total += count + wide_count
        type_wide_replaced += wide_count
        if count or wide_count:
            role["statements"] = statements
            layout = build_layout(role["name"], statements, f"{prefix}-inline", len(role["managedPolicyArns"]))
            role["inline"], role["customerPolicies"], role["compactSize"] = layout.inline, layout.customer_policies, layout.size
            kept = [Finding(k["kind"], k["severity"], k["detail"], k.get("statement")) for k in role["findings"] if k["kind"] not in RECOMPUTED_KINDS]
            fresh = statement_findings(statements)
            if mapped:
                fresh = [Finding(f.kind, "error", f.detail, f.statement) if f.kind == "nameless-role-arn" else f for f in fresh]
            fresh += [Finding("layout", "error", e) for e in layout.errors]
            ordered = sorted(kept + fresh, key=lambda f: (f.statement if f.statement is not None else -1, f.kind, f.detail))
            role["findings"] = [f.as_dict() for f in ordered]
        for operator, key, value in _placeholder_values(role["trust"]):
            reference = next((p["reference"] for p in plan.get("placeholders", []) if p["roleName"] == role["name"] and p["key"] == key), None)
            pool = pools.get(reference or "")
            if pool and POOL_ID_RE.match(pool) and not is_placeholder_pool(pool):
                narrowing.append({"role": role["path"], "roleName": role["name"], "key": key, "operator": operator, "from": value, "to": pool})
            else:
                unresolved_pools.append(role["name"])
    new_plan["stage"] = "finalized"
    new_plan["narrowing"] = sorted(narrowing, key=lambda n: (n["roleName"], n["key"]))
    errors = [f for r in new_plan["roles"] for f in r["findings"] if f["severity"] == "error"]
    new_plan["status"] = "error" if errors else new_plan.get("status", "ok")
    summary = {
        "ok": not errors,
        "command": "finalize",
        "exitCode": 4 if errors else EXIT_OK,
        "stacksRead": [n for n, _ in wanted if n not in missing],
        "stacksNotFound": sorted(missing),
        "resourcesRead": len(resources),
        "patternsReplaced": rewritten_total,
        "typeWideReplaced": type_wide_replaced,
        "typeWideLeft": sum(len(r.get("typeWideRefs") or []) for r in new_plan["roles"]),
        "pendingNarrowings": len(narrowing),
        "unresolvedPlaceholders": sorted(set(unresolved_pools)),
    }
    return new_plan, summary


def render_finalize(summary: dict) -> str:
    lines = [
        f"read {summary['resourcesRead']} resource(s) of {len(summary['stacksRead'])} stack(s)",
        f"replaced {summary['patternsReplaced']} resource pattern(s) by exact ARNs ({summary['typeWideReplaced']} of them a scope for every resource of a type)",
        f"{summary['pendingNarrowings']} placeholder(s) can be narrowed: run `narrow` to review and confirm",
    ]
    if summary["typeWideLeft"]:
        lines.append(f"note: {summary['typeWideLeft']} type-wide scope(s) stay wide (resource not found in the stacks read, found twice, or another physical id): `validate --approve` and `apply` need --accept-type-wide for the sensitive ones")
    lines += [f"note: stack {n} was not found" for n in summary["stacksNotFound"]]
    lines += [f"note: no identity pool found for {n}" for n in summary["unresolvedPlaceholders"]]
    return "\n".join(lines) + "\n"


def _replace_placeholder(trust: dict, key: str, old: str, new: str) -> dict:
    def walk(value: Any, k: str | None = None) -> Any:
        if isinstance(value, dict):
            return {name: walk(item, name) for name, item in value.items()}
        if isinstance(value, list):
            return [walk(item, k) for item in value]
        return new if k == key and value == old else value

    return walk(trust)


def run_narrow(plan: dict, aws: Aws, *, write: bool, confirmed: list[str]) -> tuple[dict | None, dict, int]:
    generated = plan["generatedFrom"]
    account, partition = generated["account"], generated["partition"]
    items = plan.get("narrowing") or []
    if not items:
        return None, {"ok": True, "command": "narrow", "exitCode": EXIT_OK, "changes": [], "message": "nothing to narrow"}, EXIT_OK
    pools = sorted({i["to"] for i in items})
    for item in items:
        if not PLACEHOLDER_RE.match(item["from"]) or not POOL_ID_RE.match(item["to"]) or is_placeholder_pool(item["to"]):
            raise InputError(f"{item['roleName']}: a narrowing must replace the placeholder by a real identity pool id")
    caller, caller_partition = aws.identity()
    if caller != account or caller_partition != partition:
        raise AwsError("the AWS credentials belong to another account or partition than the plan")
    verify = own_pool_verifier(aws, plan)
    for pool in pools:
        if not verify(pool):
            raise AwsError(f"identity pool {pool} is not an identity pool of this plan's core stack in account {account}; nothing was changed")
    if write and sorted(set(confirmed)) != pools:
        raise UsageError("confirm every pool with --confirm <identity pool id>: " + ", ".join(pools))
    iam = aws.client("iam")
    owner = owner_tag_value(plan)
    by_name = {r["name"]: r for r in plan["roles"]}
    changes: list[dict] = []
    blocked: list[dict] = []
    by_role: dict[str, list[dict]] = {}
    for item in items:
        by_role.setdefault(item["roleName"], []).append(item)
    for role_name, role_items in sorted(by_role.items()):
        role = by_name.get(role_name)
        if role is None:
            raise InputError(f"narrowing names a role that is not in the plan: {role_name}")
        # one document per role holds every narrowing of that role, so a second write cannot undo the first
        new_trust = role["trust"]
        for item in role_items:
            new_trust = _replace_placeholder(new_trust, item["key"], item["from"], item["to"])
        role_pools = {item["to"] for item in role_items}
        problems = trust_audit(new_trust, account, partition, lambda a, pools=role_pools: a in pools)
        if problems:
            raise TrustGuardError("trust guard refused the narrowed document: " + "; ".join(problems))
        try:
            live = iam.get_role(RoleName=role_name)["Role"]["AssumeRolePolicyDocument"]
        except Exception as error:
            if is_missing(error):
                blocked.append({"role": role_name, "reason": "the role does not exist: run `apply` first"})
                continue
            raise
        if {t["Key"]: t["Value"] for t in paged(iam, "list_role_tags", "Tags", RoleName=role_name)}.get(OWNER_TAG_KEY) != owner:
            blocked.append({"role": role_name, "reason": f"the role does not carry this deployment's {OWNER_TAG_KEY} tag: run `apply` with this plan first"})
            continue
        pool_text = ", ".join(sorted(role_pools))
        if same_doc(live, new_trust):
            changes.append({"role": role_name, "action": "already-narrowed", "pool": pool_text, "pools": sorted(role_pools)})
        elif same_doc(live, role["trust"]):
            changes.append({"role": role_name, "action": "narrow", "pool": pool_text, "pools": sorted(role_pools), "trust": new_trust})
        else:
            blocked.append({"role": role_name, "reason": "the live trust document is neither the planned one nor the narrowed one"})
    if write and not blocked:
        for change in changes:
            if change["action"] == "narrow":
                iam.update_assume_role_policy(RoleName=change["role"], PolicyDocument=guarded_trust(change["trust"], account, partition, lambda a, pools=set(change["pools"]): a in pools))
        for item in items:
            live = iam.get_role(RoleName=item["roleName"])["Role"]["AssumeRolePolicyDocument"]
            problems = trust_audit(live, account, partition, verify)
            if problems:
                raise TrustGuardError("live audit after narrowing found trust problem(s): " + "; ".join(problems))
    new_plan = None
    if write and not blocked:
        new_plan = copy.deepcopy(plan)
        for item in items:
            role = next(r for r in new_plan["roles"] if r["name"] == item["roleName"])
            role["trust"] = _replace_placeholder(role["trust"], item["key"], item["from"], item["to"])
            role["findings"] = [f for f in role["findings"] if f["kind"] != "trust-placeholder"]
        new_plan["placeholders"] = [p for p in new_plan.get("placeholders", []) if (p["roleName"], p["key"]) not in {(i["roleName"], i["key"]) for i in items}]
        new_plan["knownAudiences"] = sorted(set(new_plan.get("knownAudiences", [])) | set(pools))
        new_plan["narrowing"] = []
    exit_code = EXIT_DRIFT if blocked else EXIT_OK
    result = {
        "ok": not blocked,
        "command": "narrow",
        "exitCode": exit_code,
        "mode": "apply" if write else "dry-run",
        "pools": pools,
        "changes": [{k: v for k, v in c.items() if k != "trust"} for c in changes],
        "blocked": blocked,
    }
    return new_plan, result, exit_code


def render_narrow(result: dict) -> str:
    if result.get("message"):
        return result["message"] + "\n"
    lines = [f"{result['mode']}: pool(s) {', '.join(result['pools'])}"]
    lines += [f"  {c['role']}: {c['action']}" for c in result["changes"]]
    lines += [f"  blocked {b['role']}: {b['reason']}" for b in result["blocked"]]
    if result["mode"] == "dry-run":
        lines.append("dry run: nothing was written; pass --apply with --confirm <identity pool id> and --out <plan file>")
    return "\n".join(lines) + "\n"
