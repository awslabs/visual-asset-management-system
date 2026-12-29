"""Builds the role plan from a bundle, and writes the plan, mapping and review files.

The plan body holds no timestamp, no absolute path and no CDK token number, so the same bundle and
options give byte-identical output. The time of generation is only in the side manifest.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from . import __version__
from .bundle import ROLE_NAMED, ROLE_TO_CREATE, Bundle, partition_for_region
from .errors import EXIT_POLICY, InputError, PolicyError, TrustGuardError, UnresolvedError, UsageError
from .layout import build_layout
from .live import deployment_stack
from .resolver import Finding, Resolver, statement_findings
from .trust import trust_problems

SCHEMA_VERSION = 1
MAX_ROLE_NAME = 64
MAX_POLICY_NAME = 128
ROLE_NAME_RE = re.compile(r"^[\w+=,.@-]+$", re.ASCII)
TAG_KEY_RE = re.compile(r"^[\w.:/=+@ -]{1,128}$")
TAG_VALUE_RE = re.compile(r"^[\w.:/=+@ -]{0,256}$")
SECRET_PATTERNS = (
    re.compile(r"\b(AKIA|ASIA)[A-Z0-9]{16}\b"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"(?i)aws_secret_access_key"),
    re.compile(r"(?i)aws_session_token"),
)


@dataclass
class PlanOptions:
    partition: str | None = None
    name_prefix: str = "vams-pcr"
    name_suffix: str = ""
    tags: dict = field(default_factory=dict)
    permissions_boundary: str = ""
    role_path: str = "/"
    scope_match: str = "prefix"
    mapped_report: bool = False
    mapping: dict | None = None
    fail_on_wildcard: bool = False


@dataclass
class PlanResult:
    plan: dict
    exit_code: int
    messages: list


def validate_options(options: PlanOptions, partition: str, account: str) -> None:
    if options.role_path != "/":
        raise UsageError("--role-path must be '/': VAMS does not support IAM role paths")
    if options.scope_match not in ("prefix", "contains"):
        raise UsageError("--scope-match must be prefix or contains")
    if not re.fullmatch(r"[A-Za-z0-9+=,.@_-]{1,40}", options.name_prefix):
        raise UsageError("--name-prefix must be 1-40 characters of letters, digits and +=,.@_-")
    if options.name_suffix and not re.fullmatch(r"[A-Za-z0-9+=,.@_-]{1,16}", options.name_suffix):
        raise UsageError("--name-suffix must be 1-16 characters of letters, digits and +=,.@_-")
    for key, value in options.tags.items():
        if not TAG_KEY_RE.fullmatch(key) or key.lower().startswith("aws:") or not TAG_VALUE_RE.fullmatch(value):
            raise UsageError(f"invalid tag {key!r}")
        if key.lower().startswith("vams:"):
            raise UsageError(f"tag {key!r}: the vams: tag keys are set per role from the synth, not by --tag")
    if len(options.tags) > 40:
        raise UsageError("at most 40 tags per role")
    boundary = options.permissions_boundary
    if boundary and not re.fullmatch(rf"arn:{re.escape(partition)}:iam::({account}|aws):policy/[\w+=,.@/-]+", boundary):
        raise UsageError(f"--permissions-boundary must be a managed policy ARN in partition {partition} and account {account}")


def role_name(path: str, options: PlanOptions) -> str:
    digest = hashlib.sha1(path.encode("utf-8"), usedforsecurity=False).hexdigest()[:12]
    name = f"{options.name_prefix}-{digest}" + (f"-{options.name_suffix}" if options.name_suffix else "")
    if len(name) > MAX_ROLE_NAME or not ROLE_NAME_RE.fullmatch(name):
        raise UsageError(f"generated role name {name!r} is not a valid IAM role name")
    return name


def _mapping_values(mapping: dict) -> dict:
    if "vamsStacks" in mapping:
        mapping = mapping["vamsStacks"].get("precreatedRoles", {})
    if not isinstance(mapping, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in mapping.items()):
        raise InputError("mapping file is not a construct path to role name object")
    return mapping


NAMELESS_ROLE_ARN = re.compile(r"^arn:(?:\(PARTITION\)|[\w-]+):iam::(?:\(ACCOUNT\)|\d{12}):role$")
NEEDS_MAPPED_REPORT = "needs-mapped-report"


def _as_list(value):
    return value if isinstance(value, list) else [value]


def resolve_passed_roles(role, bundle: Bundle, names: dict, partition: str):
    """Name the role ARNs of a discovery report that carry no role name, or set the statement aside.

    The discovery report writes `arn:<partition>:iam::<account>:role` for a role that VAMS creates, because the role has no
    name yet. This tool assigns the names, so the ARN is completed with the planned name of the passed role when the sidecar of
    the same synth (`vams-iam-role-bundle.json`, schema 1, same VAMS version) identifies it. Any other statement is taken out of
    the policy and listed as pending (`needs-mapped-report`): it is written by the plan made from the mapped report.
    Returns (the role with resolved statements, the pending statements).
    """
    pending: list[dict] = []
    identity_count = len(role.identity_statements)

    def convert(raw: list, offset: int) -> list:
        out = []
        for position, stmt in enumerate(raw):
            index = offset + position
            resources = _as_list(stmt.get("Resource", [])) if isinstance(stmt, dict) else []
            nameless = [r for r in resources if isinstance(r, str) and NAMELESS_ROLE_ARN.match(r)]
            if not nameless:
                out.append(stmt)
                continue
            target = bundle.passed_roles.get((role.path, index)) if offset == 0 else None
            if target is not None and target in names:
                swapped = [r + "/" + names[target] if r in nameless else r for r in resources]
                out.append(dict(stmt, Resource=swapped if len(swapped) > 1 else swapped[0]))
                continue
            held = dict(stmt, Resource=[f"arn:{partition}:iam::{bundle.account}:role"])
            pending.append({"index": index, "reason": NEEDS_MAPPED_REPORT, "statement": held})
            rest = [r for r in resources if r not in nameless]
            if rest:
                out.append(dict(stmt, Resource=rest if len(rest) > 1 else rest[0]))
        return out

    resolved = dataclasses.replace(
        role,
        identity_statements=convert(role.identity_statements, 0),
        managed_statements=convert(role.managed_statements, identity_count),
    )
    return resolved, pending


def name_trusted_role(role_path: str, trust: list, bundle: Bundle, names: dict, partition: str) -> list:
    """Name the VAMS role a discovery report's trust names with no role name, when the sidecar identifies it.

    A role whose trust is `Principal.AWS` = another VAMS role (the bucket validation canary trusts the validation
    function's role) shows that principal as `arn:<partition>:iam::<account>:role` in the discovery report: the trusted
    role has no name yet. When the sidecar of the same synth names the trusted role (`trustedRoles`) and this plan assigns
    it a name, the ARN of the resolved trust is completed with that name, so the trust stays one exact same-account role
    ARN. Anything else is left as it is, and the trust guard refuses it.
    """
    target = bundle.trusted_roles.get(role_path)
    if target is None or target not in names:
        return trust
    arn = f"arn:{partition}:iam::{bundle.account}:role/{names[target]}"

    def name(value):
        return arn if isinstance(value, str) and NAMELESS_ROLE_ARN.match(value) else value

    out = []
    for stmt in trust:
        principal = stmt.get("Principal") if isinstance(stmt, dict) else None
        if isinstance(principal, dict) and "AWS" in principal:
            values = principal["AWS"]
            principal = dict(principal, AWS=[name(v) for v in values] if isinstance(values, list) else name(values))
            stmt = dict(stmt, Principal=principal)
        out.append(stmt)
    return out


def build_plan(bundle: Bundle, options: PlanOptions) -> PlanResult:
    partition = partition_for_region(bundle.primary_stack.region, options.partition)
    validate_options(options, partition, bundle.account)
    resolver = Resolver(bundle, partition, options.scope_match)

    if options.mapped_report:
        selected = [r for r in bundle.roles if r.kind == ROLE_NAMED]
        unmapped = [r.path for r in bundle.roles if r.kind == ROLE_TO_CREATE]
        if unmapped:
            raise UnresolvedError(
                f"{len(unmapped)} role(s) of the report are not mapped yet (first: {unmapped[0]}): add them to precreatedRoles and synthesize again"
            )
        if options.mapping is not None:
            wanted = _mapping_values(options.mapping)
            have = {r.path: r.name for r in selected}
            if have != wanted:
                diffs = sorted(set(have) ^ set(wanted)) or sorted(p for p in have if have[p] != wanted[p])
                raise InputError(f"mapping and mapped report disagree (first: {diffs[0]})")
    else:
        named = [r for r in bundle.roles if r.kind == ROLE_NAMED]
        if named:
            raise InputError(f"the report names {len(named)} role(s) already (first: {named[0].path}): this is a mapped report, use --mapped-report")
        selected = [r for r in bundle.roles if r.kind == ROLE_TO_CREATE]
    if not selected:
        raise InputError("the report lists no role to create")

    roles: list[dict] = []
    placeholders: list[dict] = []
    trust_issues: list[str] = []
    seen_names: dict[str, str] = {}
    planned_names = {r.path: (r.name if options.mapped_report else role_name(r.path, options)) for r in selected}
    pending_total = 0
    for report_role in sorted(selected, key=lambda r: r.path):
        pending: list[dict] = []
        if not options.mapped_report:
            report_role, pending = resolve_passed_roles(report_role, bundle, planned_names, partition)
            pending_total += len(pending)
        name = report_role.name if options.mapped_report else role_name(report_role.path, options)
        if options.mapped_report and (len(name) > MAX_ROLE_NAME or not ROLE_NAME_RE.fullmatch(name)):
            raise InputError(f"mapped role name {name!r} is not a valid IAM role name (1-{MAX_ROLE_NAME} characters of letters, digits and +=,.@_-)")
        if name in seen_names:
            raise InputError(f"role name {name!r} is generated twice ({seen_names[name]} and {report_role.path})")
        seen_names[name] = report_role.path
        own_placeholders: list[dict] = []
        trust = resolver.resolve_trust(report_role, own_placeholders)
        if not options.mapped_report:
            trust = name_trusted_role(report_role.path, trust, bundle, planned_names, partition)
        statements = resolver.resolve_statements(report_role)
        managed = sorted({resolver.string(a, report_role.path, report_role.path) for a in report_role.managed_policy_arns})
        stack = bundle.stack_for(report_role.path)
        resolver.check_resolved(report_role.path, "trust", trust)
        resolver.check_resolved(report_role.path, "managed policy ARNs", managed)
        resolver.check_resolved(report_role.path, "statements", statements)
        for problem in trust_problems({"Statement": trust}, bundle.account, partition):
            trust_issues.append(f"{report_role.path}: {problem}")
        findings = statement_findings(statements)
        findings += [Finding(kind, "review", detail) for path, _index, kind, detail in resolver.notes if path == report_role.path]
        for placeholder in own_placeholders:
            findings.append(Finding("trust-placeholder", "info", f"{placeholder['key']} holds a placeholder until finalize"))
            placeholders.append(dict(placeholder, role=report_role.path, roleName=name))
        if options.mapped_report:
            findings = [Finding(f.kind, "error", f.detail, f.statement) if f.kind == "nameless-role-arn" else f for f in findings]
        layout = build_layout(name, statements, f"{options.name_prefix}-inline", len(managed))
        for error in layout.errors:
            findings.append(Finding("layout", "error", error))
        for policy_name in layout.customer_policies:
            if len(policy_name) > MAX_POLICY_NAME:
                findings.append(Finding("layout", "error", f"policy name {policy_name} is longer than {MAX_POLICY_NAME}"))
        entry = {
            "path": report_role.path,
            "name": name,
            "stack": stack.name,
            "trust": {"Version": "2012-10-17", "Statement": trust},
            "managedPolicyArns": managed,
            "statements": statements,
            "inline": layout.inline,
            "customerPolicies": layout.customer_policies,
            "compactSize": layout.size,
            "findings": [f.as_dict() for f in sorted(findings, key=lambda f: (f.statement if f.statement is not None else -1, f.kind, f.detail))],
        }
        refs = [r for r in resolver.type_wide_refs(report_role.path) if any(r["fragment"] in v for st in statements for v in _resource_strings(st))]
        if refs:
            entry["typeWideRefs"] = refs
        # The tags the synth says this role must carry (the run-time bucket access tags and vams:stackname, #1735).
        if report_role.path in bundle.role_tags:
            entry["tags"] = dict(bundle.role_tags[report_role.path])
        if pending:
            entry["pending"] = pending
            findings_note = Finding(NEEDS_MAPPED_REPORT, "review", f"{len(pending)} statement(s) pass a role that has no name yet; the plan made from the mapped report writes them")
            entry["findings"] = sorted(entry["findings"] + [findings_note.as_dict()], key=lambda f: (f.get("statement", -1), f["kind"], f["detail"]))
        roles.append(entry)
    resolver.raise_if_errors()
    if trust_issues:
        raise TrustGuardError("trust guard refused " + str(len(trust_issues)) + " problem(s): " + "; ".join(trust_issues[:20]))

    plan = {
        "schemaVersion": SCHEMA_VERSION,
        "toolVersion": __version__,
        "mode": "create",
        "status": "ok",
        "generatedFrom": {
            "account": bundle.account,
            "assemblyVersion": bundle.assembly_version,
            "cdkLibVersion": bundle.cdk_lib_version,
            "mappedReport": options.mapped_report,
            "partition": partition,
            "region": bundle.primary_stack.region,
            "stacks": [{"name": s.name, "region": s.region} for s in sorted(bundle.stacks.values(), key=lambda s: s.name)],
            "vamsVersion": bundle.vams_version,
        },
        "options": {
            "namePrefix": options.name_prefix,
            "nameSuffix": options.name_suffix,
            "permissionsBoundary": options.permissions_boundary,
            "rolePath": options.role_path,
            "scopeMatch": options.scope_match,
            "tags": dict(sorted(options.tags.items())),
        },
        "roles": roles,
        "placeholders": sorted(placeholders, key=lambda p: (p["role"], p["key"])),
    }
    deployment_stack(plan)  # refuses a bundle whose stacks hold more than one core stack
    for entry in roles:
        # AWS CDK tags a role with the name of the top-level stack that holds it; the sidecar must say the same.
        named, holder = (entry.get("tags") or {}).get("vams:stackname"), entry["path"].split("/", 1)[0]
        if named is not None and named != holder:
            raise InputError(f"{entry['path']}: the synth tags the role with stack {named!r}, but the role is in stack {holder!r}")
    exit_code = 0
    messages: list[str] = []
    errors = [(r["path"], f) for r in roles for f in r["findings"] if f["severity"] == "error"]
    reviews = [(r["path"], f) for r in roles for f in r["findings"] if f["severity"] == "review"]
    if errors:
        plan["status"] = "error"  # apply refuses such a plan
        exit_code = EXIT_POLICY
        messages.append(f"{len(errors)} finding(s) of severity error (first: {errors[0][0]}: {errors[0][1]['kind']})")
    if pending_total:
        messages.append(f"{pending_total} statement(s) pass a role that has no name yet and are not in the policies: they wait for the plan made from the mapped report (--mapped-report)")
    if options.fail_on_wildcard and reviews:
        exit_code = EXIT_POLICY
        messages.append(f"{len(reviews)} finding(s) of severity review: broad scope, token by position or placeholder (--fail-on-wildcard)")
    return PlanResult(plan, exit_code, messages)


def _resource_strings(statement: dict) -> list[str]:
    value = statement.get("Resource", [])
    return [v for v in (value if isinstance(value, list) else [value]) if isinstance(v, str)]


def mapping_document(plan: dict) -> dict:
    return {"vamsStacks": {"generateReportOnly": False, "precreatedRoles": {r["path"]: r["name"] for r in plan["roles"]}}}


def dumps(document: object) -> str:
    return json.dumps(document, indent=2, sort_keys=True, ensure_ascii=True) + "\n"


def check_no_secrets(text: str, label: str) -> None:
    for pattern in SECRET_PATTERNS:
        if pattern.search(text):
            raise PolicyError(f"{label} holds something that looks like a credential; nothing was written")


def write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode("utf-8"))  # bytes: no newline translation on Windows


def output_paths(out: Path) -> dict[str, Path]:
    stem = out.name[:-5] if out.name.endswith(".json") else out.name
    return {
        "plan": out,
        "mapping": out.with_name(stem + ".mapping.json"),
        "review": out.with_name(stem + ".review.md"),
        "manifest": out.with_name(stem + ".manifest.json"),
    }


REQUIRED_PLAN_KEYS = ("schemaVersion", "roles", "generatedFrom", "options")
REQUIRED_ROLE_KEYS = ("path", "name", "trust", "managedPolicyArns", "statements")


def read_plan(path: str | Path) -> dict:
    try:
        data = Path(path).read_bytes()
    except OSError as exc:
        raise InputError(f"plan is not readable JSON: {Path(path).name}: {exc.__class__.__name__}") from None
    return parse_plan(data, Path(path).name)


def parse_plan(data: bytes, name: str) -> dict:
    try:
        plan = json.loads(data.decode("utf-8"))
    except ValueError as exc:
        raise InputError(f"plan is not readable JSON: {name}: {exc.__class__.__name__}") from None
    if not isinstance(plan, dict) or not isinstance(plan.get("roles"), list) or "schemaVersion" not in plan:
        raise InputError(f"{name} is not a vams-iam-roles plan")
    if not isinstance(plan["schemaVersion"], int) or isinstance(plan["schemaVersion"], bool) or plan["schemaVersion"] > SCHEMA_VERSION:
        raise InputError(f"{name} has plan schema version {plan['schemaVersion']!r}; this tool reads up to {SCHEMA_VERSION}")
    missing = [key for key in REQUIRED_PLAN_KEYS if key not in plan]
    if missing or not isinstance(plan["generatedFrom"], dict) or not isinstance(plan["options"], dict):
        raise InputError(f"{name} is not a vams-iam-roles plan: missing or malformed {', '.join(missing) or 'generatedFrom/options'}")
    for position, entry in enumerate(plan["roles"]):
        if not isinstance(entry, dict):
            raise InputError(f"{name} role {position} is not an object")
        absent = [key for key in REQUIRED_ROLE_KEYS if key not in entry]
        if absent:
            raise InputError(f"{name} role {position} lacks key(s) {', '.join(absent)}")
        if not isinstance(entry["statements"], list) or not isinstance(entry["managedPolicyArns"], list):
            raise InputError(f"{name} role {position}: statements and managedPolicyArns must be lists")
        if not all(isinstance(item, dict) for item in entry["statements"]) or not isinstance(entry["trust"], dict):
            raise InputError(f"{name} role {position}: trust must be an object and every statement an object")
    return plan
