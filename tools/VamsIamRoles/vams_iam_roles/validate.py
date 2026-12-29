"""`validate`: offline checks of a plan and, where the partition offers it, IAM Access Analyzer ValidatePolicy.

Identity policies (inline and customer-managed documents) are validated with policy type IDENTITY_POLICY. Trust
documents are validated with policy type RESOURCE_POLICY and resource type AWS::IAM::AssumeRolePolicyDocument,
the values the AWS CLI reference lists for `aws accessanalyzer validate-policy`. When Access Analyzer cannot be
reached in a partition or Region, the command says so and the offline checks still decide the exit code (unless
`--require-access-analyzer` asks for exit 6 in that case).
"""

from __future__ import annotations

from typing import Any

from .apply import check_plan
from .aws import Aws, AwsError, paged, translate
from .canon import compact_json
from .errors import EXIT_AWS, EXIT_OK, EXIT_POLICY
from .layout import INLINE_LIMIT, MANAGED_LIMIT, MANAGED_POLICIES_PER_ROLE, compact_size
from .iamsyntax import plan_syntax_problems
from .permissions import allowed_managed, reviewed_allow, role_permission_problems
from .trust import trust_problems
from .typewide import describe, unaccepted_type_wide

# The service or its endpoint does not exist in this partition or Region; any other error is a real failure.
UNAVAILABLE_CODES = frozenset({"UnrecognizedClientException", "UnknownOperationException", "UnknownServiceError", "InvalidClientTokenId", "OptInRequired"})
# The most any account can raise the trust document limit to (default 2,048): https://docs.aws.amazon.com/IAM/latest/UserGuide/reference_iam-quotas.html
TRUST_SIZE_MAXIMUM = 4_096
FAIL_LEVELS = {
    "error": ("ERROR",),
    "security-warning": ("ERROR", "SECURITY_WARNING"),
    "warning": ("ERROR", "SECURITY_WARNING", "WARNING"),
}


def offline_checks(plan: dict, known_audiences: tuple = ()) -> list[dict]:
    generated = plan["generatedFrom"]
    account, partition = generated["account"], generated["partition"]
    problems: list[dict] = []
    for role in plan["roles"]:
        name = role["name"]
        for text in trust_problems(role["trust"], account, partition, known_audiences):
            problems.append({"role": name, "check": "trust", "problem": text})
        trust_size = len(compact_json(role["trust"]))
        if trust_size > TRUST_SIZE_MAXIMUM:
            problems.append({"role": name, "check": "size", "problem": f"the trust document has {trust_size} characters, above the IAM maximum of {TRUST_SIZE_MAXIMUM} (the account's own limit is checked by `apply`)"})
        inline = role.get("inline") or {}
        customer = role.get("customerPolicies") or {}
        if inline and compact_size([s for doc in inline.values() for s in doc["Statement"]]) > INLINE_LIMIT:
            problems.append({"role": name, "check": "size", "problem": f"inline policies exceed {INLINE_LIMIT} characters"})
        for policy_name, doc in sorted(customer.items()):
            if compact_size(doc["Statement"]) > MANAGED_LIMIT:
                problems.append({"role": name, "check": "size", "problem": f"customer-managed policy {policy_name} exceeds {MANAGED_LIMIT} characters"})
        if len(role["managedPolicyArns"]) + len(customer) > MANAGED_POLICIES_PER_ROLE:
            problems.append({"role": name, "check": "quota", "problem": f"more than {MANAGED_POLICIES_PER_ROLE} attached policies (the default quota)"})
        for role_name, text in plan_syntax_problems({"generatedFrom": generated, "roles": [role]}):
            problems.append({"role": role_name, "check": "syntax", "problem": text})
        for text in role_permission_problems(role, account, partition, reviewed_allow(plan), allowed_managed(plan)):
            problems.append({"role": name, "check": "permissions", "problem": text.split(": ", 1)[1]})
        for finding in role.get("findings", []):
            if finding.get("severity") == "error":
                problems.append({"role": name, "check": "plan-finding", "problem": f"{finding.get('kind')}"})
    return problems


def pending_statements(plan: dict) -> list[dict]:
    """The statements set aside until the mapped report exists: a warning, never an error (the rest of the plan is approved)."""
    return [{"role": r["name"], "index": p["index"], "reason": p["reason"]} for r in plan["roles"] for p in r.get("pending", [])]


def pending_note(pending: list[dict]) -> str:
    roles = len({p["role"] for p in pending})
    return (
        f"{len(pending)} statement(s) of {roles} role(s) pass a role that has no name yet and are not in the policies checked here. "
        "They are written by the plan made from the mapped report: synthesize with the mapping, run `plan --mapped-report`, then validate and apply that plan"
    )


def _documents(plan: dict) -> list[tuple[str, str, str, Any]]:
    """(role name, label, kind, document): kind is identity or trust."""
    out = []
    for role in plan["roles"]:
        out.append((role["name"], "trust", "trust", role["trust"]))
        for policy_name, doc in sorted((role.get("inline") or {}).items()):
            out.append((role["name"], policy_name, "identity", doc))
        for policy_name, doc in sorted((role.get("customerPolicies") or {}).items()):
            out.append((role["name"], policy_name, "identity", doc))
    return out


def access_analyzer(aws: Aws, plan: dict) -> dict:
    client = aws.client("accessanalyzer", plan["generatedFrom"].get("region") or aws.region)
    findings: list[dict] = []
    checked = 0
    try:
        for role, label, kind, doc in _documents(plan):
            args = {"policyDocument": compact_json(doc), "locale": "EN"}
            if kind == "trust":
                args.update(policyType="RESOURCE_POLICY", validatePolicyResourceType="AWS::IAM::AssumeRolePolicyDocument")
            else:
                args.update(policyType="IDENTITY_POLICY")
            for item in paged(client, "validate_policy", "findings", **args):
                locations = item.get("locations") or []
                path = ""
                if locations:
                    path = "/".join(str(p.get("value")) for p in locations[0].get("path", []))
                findings.append({"role": role, "document": label, "type": item.get("findingType"), "issueCode": item.get("issueCode"), "path": path})
            checked += 1
    except Exception as error:
        code = str(getattr(error, "response", {}).get("Error", {}).get("Code", "")) or error.__class__.__name__
        missing = code in UNAVAILABLE_CODES or "EndpointConnection" in error.__class__.__name__ or "UnknownService" in error.__class__.__name__
        if not missing:
            if translate(error) is None and not hasattr(error, "response"):
                raise
            raise AwsError(f"IAM Access Analyzer refused the call ({code}); grant access-analyzer:ValidatePolicy or use --offline")
        return {"status": "unavailable", "reason": code, "checked": checked, "findings": findings}
    return {"status": "ok", "checked": checked, "findings": findings}


WILDCARD_FINDINGS = ("wildcard-resource-review", "leading-wildcard", "type-wide")


def run_validate(plan: dict, aws: Aws | None, *, offline: bool, fail_on: str, require_aa: bool, approving: bool = False, fail_on_wildcard: bool = False) -> tuple[dict, int]:
    generated = plan["generatedFrom"]
    account, partition = generated["account"], generated["partition"]
    check_plan(plan, account, partition, require_type_wide_accepted=False)
    known = tuple(plan.get("knownAudiences") or ())
    notes: list[str] = []
    if known:
        notes.append(f"{len(known)} identity pool id(s) in the plan are not looked up by `validate`; `apply` and `audit` verify them in the account")
    problems = offline_checks(plan, known)
    unaccepted = unaccepted_type_wide(plan)
    if unaccepted and approving:
        problems += [{"role": i["role"], "check": "type-wide", "problem": describe(i) + "; run again with --accept-type-wide after reading it"} for i in unaccepted]
    elif unaccepted:
        notes.append(f"{len(unaccepted)} statement(s) give a sensitive action a scope for every resource of a type; `validate --approve` and `apply` refuse them until they are accepted with --accept-type-wide (`finalize` narrows most of them after the first deploy)")
    if fail_on_wildcard:
        problems += [
            {"role": role["name"], "check": "wildcard", "problem": f"{f['kind']}: {f['detail']}"}
            for role in plan["roles"]
            for f in role.get("findings", [])
            if f.get("kind") in WILDCARD_FINDINGS and f.get("severity") == "review"
        ]
    pending = pending_statements(plan)
    if pending:
        notes.append(pending_note(pending))
    if offline or aws is None:
        analyzer = {"status": "skipped", "reason": "offline", "checked": 0, "findings": []}
        notes.append("IAM Access Analyzer was not called (--offline)")
    else:
        analyzer = access_analyzer(aws, plan)
        if analyzer["status"] == "unavailable":
            notes.append(f"IAM Access Analyzer is not available here ({analyzer['reason']}); only the offline checks ran. Review the policies another way for this partition.")
    levels = FAIL_LEVELS[fail_on]
    failing = [f for f in analyzer["findings"] if f["type"] in levels]
    exit_code = EXIT_OK
    if problems or failing:
        exit_code = EXIT_POLICY
    if require_aa and analyzer["status"] != "ok":
        exit_code = EXIT_AWS
    counts: dict = {}
    for f in analyzer["findings"]:
        counts[f["type"]] = counts.get(f["type"], 0) + 1
    result = {
        "ok": exit_code == EXIT_OK,
        "command": "validate",
        "exitCode": exit_code,
        "roles": len(plan["roles"]),
        "offlineProblems": problems,
        "accessAnalyzer": {"status": analyzer["status"], "reason": analyzer.get("reason"), "documentsChecked": analyzer["checked"], "counts": dict(sorted(counts.items())), "findings": analyzer["findings"]},
        "failOn": fail_on,
        "pendingStatements": pending,
        "notes": notes,
    }
    return result, exit_code


def render_validate(result: dict) -> str:
    aa = result["accessAnalyzer"]
    lines = [f"validated {result['roles']} role(s): {len(result['offlineProblems'])} offline problem(s)"]
    lines += [f"  {p['role']}: {p['check']}: {p['problem']}" for p in result["offlineProblems"]]
    lines.append(f"Access Analyzer: {aa['status']}, {aa['documentsChecked']} document(s), findings {aa['counts'] or 'none'}")
    lines += [f"  {f['role']} {f['document']}: {f['type']} {f['issueCode']} {f['path']}".rstrip() for f in aa["findings"] if f["type"] in FAIL_LEVELS[result["failOn"]]]
    lines += [f"note: {n}" for n in result["notes"]]
    return "\n".join(lines) + "\n"

