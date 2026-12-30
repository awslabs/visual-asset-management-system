"""`apply` and `audit`: reconcile live IAM roles with a plan, additively.

Dry run is the default. `apply` never deletes, detaches or removes: a change that would remove something is
reported as blocked (exit 7) unless the plan is a removal plan written by `diff --removal-plan` and the
operator passes `--allow-removal`. The trust guard runs on every plan trust document before the first write,
on the exact document of each trust write, and on the live trust of every role after the last write.
"""

from __future__ import annotations

import json
import re
from typing import Any

from .aws import Aws, AwsError, is_missing, paged, translate
from .finalize import own_pool_verifier
from .canon import compact_json
from .applied import roles_applied_document
from .errors import EXIT_DRIFT, EXIT_OK, InputError, PolicyError, ToolError, TrustGuardError, UsageError
from .layout import INLINE_LIMIT, MANAGED_LIMIT, MANAGED_POLICIES_PER_ROLE, compact_size
from .iamsyntax import plan_syntax_problems
from .permissions import allowed_managed, reviewed_allow, role_permission_problems
from .removal import is_listed, read_removal
from .live import OWNER_TAG_KEY, Change, Desired, compare, deployment_stack, owner_tag_value, desired_roles, execute, read_live, trust_audit, verified_audiences
from .bundle import ROLE_TAG_VALUE_RE, is_role_tag_key
from .plan import MAX_POLICY_NAME, MAX_ROLE_NAME, ROLE_NAME_RE, TAG_KEY_RE, TAG_VALUE_RE, check_no_secrets, dumps
from .trust import trust_problems
from .typewide import describe, unaccepted_type_wide

# Documented IAM limits, used only when the account summary does not report one (IAM GetAccountSummary does for each key):
# https://docs.aws.amazon.com/IAM/latest/UserGuide/reference_iam-quotas.html
# A trust document is limited to 2,048 characters unless the account's quota was raised (up to 4,096); the summary
# key AssumeRolePolicySizeQuota carries the account's value, and when it is missing 2,048 is the limit.
DEFAULT_QUOTAS = {
    "RolesQuota": 1_000,
    "PoliciesQuota": 1_500,
    "AttachedPoliciesPerRoleQuota": MANAGED_POLICIES_PER_ROLE,
    "AssumeRolePolicySizeQuota": 2_048,
    "RolePolicySizeQuota": INLINE_LIMIT,
    "PolicySizeQuota": MANAGED_LIMIT,
    "VersionsPerPolicyQuota": 5,
}


def check_plan(plan: dict, account: str, partition: str, *, require_type_wide_accepted: bool = True) -> None:
    """Structural and policy checks of a plan that is about to be written to IAM (no AWS call)."""
    if plan.get("status") == "error":
        raise PolicyError("the plan has status error: fix its findings of severity error and plan again")
    check_no_secrets(dumps(plan), "plan")
    if not re.fullmatch(r"\d{12}", account or ""):
        raise InputError("the plan holds no valid account id")
    deployment_stack(plan)  # refuses a plan that lists more than one core stack
    options = plan["options"]
    if options.get("rolePath", "/") != "/":
        raise InputError("only the root role path is supported")
    tags = options.get("tags") or {}
    for key, value in tags.items():
        if key == OWNER_TAG_KEY:
            raise InputError(f"tag {OWNER_TAG_KEY} is set by the tool and cannot be a plan option")
        if not TAG_KEY_RE.fullmatch(key) or key.lower().startswith("aws:") or not isinstance(value, str) or not TAG_VALUE_RE.fullmatch(value):
            raise InputError(f"invalid tag {key!r} in the plan")
    boundary = options.get("permissionsBoundary") or ""
    if boundary and not re.fullmatch(rf"arn:{re.escape(partition)}:iam::({account}|aws):policy/[\w+=,.@/-]+", boundary):
        raise InputError("the plan's permissions boundary is not a managed policy ARN of this partition and account")
    names: set = set()
    for role in plan["roles"]:
        name = role["name"]
        if not isinstance(name, str) or len(name) > MAX_ROLE_NAME or not ROLE_NAME_RE.fullmatch(name):
            raise InputError(f"role name {name!r} is not a valid IAM role name")
        if name in names:
            raise InputError(f"role name {name!r} appears twice in the plan")
        names.add(name)
        for arn in role["managedPolicyArns"]:
            if not isinstance(arn, str) or not re.fullmatch(rf"arn:{re.escape(partition)}:iam::({account}|aws):policy/[\w+=,.@/-]+", arn):
                raise InputError(f"{name}: managed policy ARN outside partition {partition} and account {account}: {arn!r}")
        role_tags = role.get("tags") or {}
        if not isinstance(role_tags, dict):
            raise InputError(f"{name}: tags must be an object")
        for key, value in role_tags.items():
            if not is_role_tag_key(key) or not isinstance(value, str) or not ROLE_TAG_VALUE_RE.fullmatch(value):
                raise InputError(f"{name}: tag {key!r} is not one the synth sets on a pre-created role")
        if "vams:stackname" in role_tags and role_tags["vams:stackname"] != str(role.get("path", "")).split("/", 1)[0]:
            raise InputError(f"{name}: its vams:stackname tag names another stack than the one that holds the role")
        if len(tags) + len(role_tags) + 1 > 50:
            raise InputError(f"{name}: more than 50 tags")
        for policy_name in list((role.get("inline") or {})) + list((role.get("customerPolicies") or {})):
            if not isinstance(policy_name, str) or len(policy_name) > MAX_POLICY_NAME or not re.fullmatch(r"[\w+=,.@-]+", policy_name):
                raise InputError(f"{name}: invalid policy name {policy_name!r}")
        for doc in list((role.get("inline") or {}).values()) + list((role.get("customerPolicies") or {}).values()):
            if not isinstance(doc, dict) or not doc.get("Statement"):
                raise InputError(f"{name}: a policy document has no statement")
    syntax = plan_syntax_problems(plan)
    if syntax:
        raise PolicyError(
            f"{len(syntax)} IAM document syntax problem(s) in the plan; nothing was changed: " + "; ".join(f"{role}: {text}" for role, text in syntax[:20])
        )
    problems = [p for role in plan["roles"] for p in role_permission_problems(role, account, partition, reviewed_allow(plan), allowed_managed(plan))]
    if problems:
        raise PolicyError(f"{len(problems)} permission problem(s) in the plan; nothing was changed: " + "; ".join(problems[:20]))
    unaccepted = unaccepted_type_wide(plan) if require_type_wide_accepted else []
    if unaccepted:
        raise PolicyError(
            f"{len(unaccepted)} statement(s) give a sensitive action a scope for every resource of a type, and nobody accepted them; nothing was changed: "
            + "; ".join(describe(i) for i in unaccepted[:20])
            + ". After the first deploy `finalize` replaces most of them by exact ARNs. To apply them as they are, read them and run `validate <plan> --approve --accept-type-wide`"
        )


def guard_plan(plan: dict, account: str, partition: str, known: tuple) -> None:
    problems = []
    for role in plan["roles"]:
        for problem in trust_problems(role["trust"], account, partition, known):
            problems.append(f"{role['name']}: {problem}")
    if problems:
        raise TrustGuardError(f"trust guard refused {len(problems)} problem(s) in the plan; no IAM call was made: " + "; ".join(problems[:20]))


def account_limits(summary: dict) -> dict:
    return {key: summary.get(key, default) for key, default in DEFAULT_QUOTAS.items()}


def check_unions(planned: list, lives: dict, summary: dict, info: dict | None, allow_removal: bool) -> tuple[list, list[str]]:
    """Size the documents of the additive pass that are not the planned ones (live plus planned statements).

    A union over the policy or role limit would fail at IAM after earlier roles were changed. It is refused before
    the first write; when a listed removal in a removal plan writes the planned document anyway, the union is skipped.
    """
    limit = account_limits(summary)
    problems: list[str] = []
    kept: list = []
    inline_docs: dict[str, dict] = {}
    for _d, change in planned:
        live = lives.get(change.role)
        if change.doc is not None and change.kind == "put-inline":
            inline_docs.setdefault(change.role, dict(live.inline if live else {}))[change.data] = change.doc
    for d, change in planned:
        if change.doc is None:
            kept.append((d, change))
            continue
        listed = allow_removal and info is not None and is_listed(info, change.role, change.kind, "")
        if change.kind == "update-policy":
            size, label, quota = compact_size(change.doc["Statement"]), f"customer-managed policy {change.detail}", limit["PolicySizeQuota"]
        else:
            docs = inline_docs[change.role]
            size = compact_size([s for doc in docs.values() for s in doc["Statement"]])
            label, quota = f"inline policies of the role (with {change.detail})", limit["RolePolicySizeQuota"]
        if size <= quota:
            kept.append((d, change))
        elif listed:
            continue  # the removal step writes the planned document, which fits
        else:
            problems.append(
                f"{change.role}: the additive step would write {label} with {size} characters (limit {quota}) because the live policy "
                "and the planned one differ in more than one statement. Split the plan's policies (the plan splitter), or run the "
                "removal step first: `diff OLD NEW --removal-plan FILE`, then `apply --allow-removal`"
            )
    return kept, problems


def quota_check(summary: dict, desired: list[Desired], lives: dict) -> tuple[list[str], list[str]]:
    """(shortfalls, notes): what the account limits would refuse, checked for every role before the first write."""
    limit = account_limits(summary)
    short: list[str] = []
    notes: list[str] = []
    for key in DEFAULT_QUOTAS:
        if key not in summary:
            notes.append(f"the account summary does not report {key}; the documented default {DEFAULT_QUOTAS[key]} is used")
    new_roles = sum(1 for d in desired if lives[d.name] is None)
    roles = summary.get("Roles")
    if roles is not None and roles + new_roles > limit["RolesQuota"]:
        short.append(f"IAM roles: {roles} used of {limit['RolesQuota']}, the plan creates {new_roles}")
    new_policies = 0
    for d in desired:
        if len(d.attached) > limit["AttachedPoliciesPerRoleQuota"]:
            short.append(f"{d.name}: {len(d.attached)} attached policies exceed the quota of {limit['AttachedPoliciesPerRoleQuota']} per role")
        statements = [s for doc in d.inline.values() for s in doc["Statement"]]
        if statements and compact_size(statements) > limit["RolePolicySizeQuota"]:
            short.append(f"{d.name}: inline policies exceed {limit['RolePolicySizeQuota']} characters")
        for policy_name, doc in d.customer.items():
            if compact_size(doc["Statement"]) > limit["PolicySizeQuota"]:
                short.append(f"{d.name}: customer-managed policy {policy_name} exceeds {limit['PolicySizeQuota']} characters")
            if lives[d.name] is None or policy_name not in lives[d.name].customer:
                new_policies += 1
        size = len(compact_json(d.trust))
        if size > limit["AssumeRolePolicySizeQuota"]:
            short.append(f"{d.name}: the trust document has {size} characters, above the account limit of {limit['AssumeRolePolicySizeQuota']}")
    policies = summary.get("Policies")
    if policies is not None and policies + new_policies > limit["PoliciesQuota"]:
        short.append(f"customer-managed policies: {policies} used of {limit['PoliciesQuota']}, the plan creates {new_policies}")
    return short, notes


def _delete_role(iam: Any, name: str, account: str, partition: str) -> None:
    for arn in [p["PolicyArn"] for p in paged(iam, "list_attached_role_policies", "AttachedPolicies", RoleName=name)]:
        iam.detach_role_policy(RoleName=name, PolicyArn=arn)
        if re.fullmatch(rf"arn:{re.escape(partition)}:iam::{account}:policy/{re.escape(name)}-p\d+", arn):
            for version in iam.list_policy_versions(PolicyArn=arn).get("Versions", []):
                if not version.get("IsDefaultVersion"):
                    iam.delete_policy_version(PolicyArn=arn, VersionId=version["VersionId"])
            iam.delete_policy(PolicyArn=arn)
    for policy_name in paged(iam, "list_role_policies", "PolicyNames", RoleName=name):
        iam.delete_role_policy(RoleName=name, PolicyName=policy_name)
    iam.delete_role(RoleName=name)


def live_trust_refusals(desired: list[Desired], lives: dict, planned: list, account: str, partition: str, verify, info: dict | None) -> list[str]:
    """Existing roles whose live trust fails the guard and whose first change in this run is not a trust write that replaces it.

    Such a role gets no write at all: not a tag, not a policy, not an attachment. When the first change is the trust
    update (guarded before it is sent), every later change of the role lands on a role whose trust passes.
    """
    out: list[str] = []
    for d in desired:
        live = lives.get(d.name)
        if live is None:
            continue
        problems = trust_audit(live.trust, account, partition, verify)
        if not problems:
            continue
        first = next((change for owner, change in planned if owner is d), None)
        replaced = first is not None and first.kind == "update-trust" and (not first.removal or (info is not None and is_listed(info, d.name, "update-trust", "")))
        if not replaced:
            out.append(f"{d.name}: {problems[0]}")
    return out


def shared_customer_policies(iam: Any, planned: list) -> list[str]:
    """Existing customer-managed policies this run would give a new version while another principal holds them.

    A new default version changes the permissions of every user, group and role the policy is attached to, so a policy
    is changed only while no principal but its planned role has it attached (IAM ListEntitiesForPolicy).
    """
    out: list[str] = []
    for owner, change in planned:
        if owner is None or change.kind != "update-policy":
            continue
        policy_name, arn = change.data
        others: list[str] = []
        for page in iam.get_paginator("list_entities_for_policy").paginate(PolicyArn=arn):
            others += [f"user {u.get('UserName')}" for u in page.get("PolicyUsers", [])]
            others += [f"group {g.get('GroupName')}" for g in page.get("PolicyGroups", [])]
            others += [f"role {r.get('RoleName')}" for r in page.get("PolicyRoles", []) if r.get("RoleName") != owner.name]
        entry = f"{policy_name} (also attached to {', '.join(sorted(set(others))[:5])})"
        if others and entry not in out:
            out.append(entry)
    return out


def _caller_check(aws: Aws, account: str, partition: str) -> None:
    caller, caller_partition = aws.identity()
    if caller != account or caller_partition != partition:
        raise AwsError("the AWS credentials belong to another account or partition than the plan; nothing was changed")


def _count(changes: list) -> dict:
    counts: dict = {}
    for change in changes:
        counts[change["kind"]] = counts.get(change["kind"], 0) + 1
    return dict(sorted(counts.items()))


def run_apply(plan: dict, aws: Aws, *, write: bool, allow_removal: bool, adopt: bool = False) -> tuple[dict, int]:
    generated = plan["generatedFrom"]
    account, partition = generated["account"], generated["partition"]
    check_plan(plan, account, partition)
    info = read_removal(plan)
    if allow_removal and info is None:
        raise UsageError("--allow-removal needs a removal plan: run `diff OLD NEW --removal-plan FILE` and apply that file")
    if allow_removal and info is not None and info.get("finalizeReversalOnly") and plan.get("stage") != "finalized":
        raise ToolError(
            EXIT_DRIFT,
            "refused: every removal in this plan only undoes `finalize` (exact ARNs back to patterns); run `finalize` and `narrow` on the new plan, then `diff` again",
            "drift",
        )
    known_pools = tuple(plan.get("knownAudiences") or ())
    if not known_pools:
        guard_plan(plan, account, partition, ())  # before any AWS call
    _caller_check(aws, account, partition)
    verify = own_pool_verifier(aws, plan)
    known = tuple(p for p in known_pools if verify(p))
    if known_pools:
        guard_plan(plan, account, partition, known)
    iam = aws.client("iam")
    desired = desired_roles(plan, account, partition)
    summary = iam.get_account_summary()["SummaryMap"]
    lives = {d.name: read_live(iam, d) for d in desired}
    owner = owner_tag_value(plan)
    strangers = sorted(
        d.name for d in desired if lives[d.name] is not None and lives[d.name].tags.get(OWNER_TAG_KEY) != owner and (lives[d.name].tags.get(OWNER_TAG_KEY) is not None or not adopt)
    )
    if strangers:
        raise PolicyError(
            f"{len(strangers)} role(s) already exist and were not created by this plan's deployment: {', '.join(strangers[:20])}. Nothing was changed. "
            f"A role without the {OWNER_TAG_KEY} tag can be taken over after you checked it: run again with --adopt. A role tagged for another deployment is never taken over"
        )
    shortfalls, notes = quota_check(summary, desired, lives)
    pending = [p for r in plan["roles"] for p in r.get("pending", [])]
    if pending:
        notes.append(f"{len(pending)} statement(s) pass a role that has no name yet and are not written; apply the plan made from the mapped report to add them")
    if shortfalls:
        raise AwsError("quota shortfall, nothing was changed: " + "; ".join(shortfalls))

    planned: list[tuple[Desired | None, Change]] = []
    for d in desired:
        for change in compare(d, lives[d.name], verify, int(summary.get("VersionsPerPolicyQuota", DEFAULT_QUOTAS["VersionsPerPolicyQuota"]))):
            planned.append((d, change))
    planned, union_problems = check_unions(planned, lives, summary, info, allow_removal)
    if union_problems:
        raise AwsError("quota shortfall, nothing was changed: " + "; ".join(union_problems))
    unsafe = live_trust_refusals(desired, lives, planned, account, partition, verify, info if allow_removal else None)
    if unsafe:
        raise TrustGuardError(
            f"{len(unsafe)} existing role(s) have a live trust that fails the guard, and this run would not replace it before writing to the role: "
            + "; ".join(unsafe[:20])
            + ". Nothing was changed. Replace the role's trust with the one in the plan, or remove the role, then run again"
        )
    shared = shared_customer_policies(iam, planned)
    if shared:
        raise PolicyError(
            f"{len(shared)} customer-managed policy(ies) that this run would change are also attached to another principal: "
            + "; ".join(shared[:20])
            + ". Nothing was changed. A new policy version changes every principal that holds the policy: detach it from the others, or rename the role, then run again"
        )
    names = {d.name for d in desired}
    prefix = plan["options"].get("namePrefix", "")
    listed_roles = sorted({e["role"] for e in info["removals"] if e["kind"] == "delete-role"} - names) if info else []
    for name in listed_roles:
        if not prefix or not name.startswith(prefix + "-") or not ROLE_NAME_RE.fullmatch(name):
            raise InputError(f"removal plan names a role outside the plan's name prefix: {name!r}")
        try:
            iam.get_role(RoleName=name)
        except Exception as error:
            if is_missing(error):
                continue
            raise
        marker = {t["Key"]: t["Value"] for t in paged(iam, "list_role_tags", "Tags", RoleName=name)}.get(OWNER_TAG_KEY)
        if marker != owner and (marker is not None or not adopt):
            raise PolicyError(f"removal plan names role {name!r}, which was not created by this plan's deployment (no matching {OWNER_TAG_KEY} tag); nothing was changed. Check the role and pass --adopt to remove an untagged one")
        planned.append((None, Change(name, "delete-role", "role removed from the plan", removal=True)))

    done: list[dict] = []
    blocked: list[dict] = []
    for d, change in planned:
        if change.removal and not (allow_removal and info is not None and is_listed(info, change.role, change.kind, change.data if isinstance(change.data, str) else "")):
            blocked.append(change.as_dict())
            continue
        entry = change.as_dict()
        if write:
            try:
                if change.kind == "delete-role":
                    _delete_role(iam, change.role, account, partition)
                else:
                    assert d is not None
                    execute(iam, d, change, account, partition, verify)
            except TrustGuardError:
                raise
            except Exception as error:
                translated = translate(error)
                detail = translated.message if translated else error.__class__.__name__
                raise AwsError(f"{detail} while applying {change.kind} on {change.role}; {len(done)} change(s) were applied before it and stay in place. Nothing is half-written within a change and `apply` only adds what is missing, so fix the cause and run the same command again: it resumes at this change") from None
        done.append(entry)

    post = {"rolesChecked": 0, "trustProblems": 0}
    arns: dict[str, str] = {}
    if write:
        problems = []
        for d in desired:
            live = iam.get_role(RoleName=d.name)["Role"]
            arns[d.name] = live.get("Arn") or f"arn:{partition}:iam::{account}:role/{d.name}"
            post["rolesChecked"] += 1
            problems += [f"{d.name}: {p}" for p in trust_audit(live["AssumeRolePolicyDocument"], account, partition, verify)]
        post["trustProblems"] = len(problems)
        if problems:
            raise TrustGuardError(
                f"live audit after apply found trust problem(s): {'; '.join(problems[:20])}. "
                f"The {len(done)} change(s) written before it were: {json.dumps(_count(done), sort_keys=True)}"
            )
    exit_code = EXIT_DRIFT if blocked else EXIT_OK
    result = {
        "ok": exit_code == EXIT_OK,
        "command": "apply",
        "exitCode": exit_code,
        "mode": "apply" if write else "dry-run",
        "account": account,
        "partition": partition,
        "roles": len(desired),
        "changes": done,
        "counts": _count(done),
        "blocked": blocked,
        "notes": notes,
        "postAudit": post,
        "knownAudiences": list(known),
    }
    if write:
        result["rolesApplied"] = roles_applied_document(plan, arns)
    return result, exit_code


def render_apply(result: dict) -> str:
    verb = "applied" if result["mode"] == "apply" else "would apply"
    lines = [f"{result['mode']}: {result['roles']} planned role(s) in account {result['account']} ({result['partition']})"]
    lines += [f"  {c['role']}: {c['kind']} {c['detail']}" for c in result["changes"]]
    lines.append(f"{verb} {len(result['changes'])} change(s)" + (f": {result['counts']}" if result["counts"] else ""))
    for c in result["blocked"]:
        lines.append(f"  blocked (needs a removal plan and --allow-removal): {c['role']}: {c['kind']} {c['detail']}")
    lines += [f"note: {n}" for n in result["notes"]]
    if result["mode"] == "dry-run":
        lines.append("dry run: nothing was written; pass --apply to write")
    else:
        lines.append(f"live audit after the writes: {result['postAudit']['rolesChecked']} role(s), {result['postAudit']['trustProblems']} trust problem(s)")
    return "\n".join(lines) + "\n"


def run_audit(plan: dict, aws: Aws, extra_drift: list | None = None) -> tuple[dict, int]:
    generated = plan["generatedFrom"]
    account, partition = generated["account"], generated["partition"]
    _caller_check(aws, account, partition)
    verify = own_pool_verifier(aws, plan)
    iam = aws.client("iam")
    desired = desired_roles(plan, account, partition)
    trust_problem_list: list[dict] = []
    drift: list[dict] = []
    for d in desired:
        live = read_live(iam, d)
        if live is not None:
            for problem in trust_audit(live.trust, account, partition, verify):
                trust_problem_list.append({"role": d.name, "problem": problem})
        for change in compare(d, live, verify):
            drift.append(change.as_dict())
    planned = {d.name for d in desired}
    prefix = plan["options"].get("namePrefix", "")
    unplanned: list[str] = []
    if prefix:
        for role in paged(iam, "list_roles", "Roles"):
            name = role["RoleName"]
            if name.startswith(prefix + "-") and name not in planned:
                unplanned.append(name)
                for problem in trust_audit(role["AssumeRolePolicyDocument"], account, partition, verify):
                    trust_problem_list.append({"role": name, "problem": problem})
                drift.append({"role": name, "kind": "unplanned-role", "detail": "a role with the plan's name prefix that the plan does not hold", "removal": False})
    drift += extra_drift or []
    exit_code = 5 if trust_problem_list else (EXIT_DRIFT if drift else EXIT_OK)
    result = {
        "ok": exit_code == EXIT_OK,
        "command": "audit",
        "exitCode": exit_code,
        "account": account,
        "partition": partition,
        "roles": len(desired),
        "trustProblems": trust_problem_list,
        "drift": drift,
        "counts": _count(drift),
        "unplannedRoles": sorted(unplanned),
    }
    return result, exit_code


def render_audit(result: dict) -> str:
    lines = [f"audited {result['roles']} planned role(s) in account {result['account']} ({result['partition']})"]
    lines += [f"  TRUST PROBLEM {p['role']}: {p['problem']}" for p in result["trustProblems"]]
    lines += [f"  drift {c['role']}: {c['kind']} {c['detail']}" for c in result["drift"]]
    lines.append(f"trust problems: {len(result['trustProblems'])}, drift: {len(result['drift'])}")
    blocked = [c for c in result["drift"] if c.get("removal")]
    if blocked:
        lines.append(f"{len(blocked)} drift item(s) are removals (statements, policies or roles the plan no longer holds) and stay until a removal plan is applied")
        lines.append("hint: add the earlier plans that were applied since the last removal pass: diff <first old plan> <final plan> --old <next old plan> ... --removal-plan FILE")
    return "\n".join(lines) + "\n"
