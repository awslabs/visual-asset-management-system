"""The human review file: what the IAM team must read before it creates a role."""

from __future__ import annotations

from .layout import INLINE_LIMIT, MANAGED_LIMIT


def render_review(plan: dict) -> str:
    roles = plan["roles"]
    source = plan["generatedFrom"]
    lines = [
        "# IAM role plan review",
        "",
        f"- Account: {source['account']}, partition: {source['partition']}, Region: {source['region']}",
        f"- VAMS version: {source['vamsVersion'] or 'unknown'}, aws-cdk-lib: {source['cdkLibVersion']}, cloud assembly: {source['assemblyVersion']}",
        f"- Roles in this plan: {len(roles)}",
        f"- Roles with customer-managed policies (over {INLINE_LIMIT} characters inline): {sum(1 for r in roles if r['customerPolicies'])}",
        f"- Roles without any policy statement: {sum(1 for r in roles if not r['statements'])}",
        f"- Placeholders to replace after the first deploy: {len(plan['placeholders'])}",
        "",
        "## Resource * (REVIEW)",
        "",
        "Statements whose actions support resource-level permissions but are scoped to `*`.",
        "",
    ]
    review = [(r["path"], f) for r in roles for f in r["findings"] if f["kind"] == "wildcard-resource-review"]
    lines += [f"- `{path}` statement {f['statement']}: {f['detail']}" for path, f in review] or ["None."]
    lines += ["", "## Patterns", "", "Resources that end in a wildcard because the name is generated at deploy time. `finalize` narrows them.", ""]
    patterns = sorted({(f["detail"]) for r in roles for f in r["findings"] if f["kind"] == "pattern"})
    lines += [f"- `{value}`" for value in patterns] or ["None."]
    lines += ["", "## Placeholders", ""]
    lines += [
        f"- `{p['role']}` ({p['roleName']}): {p['kind']} under {p['operator']} {p['key']} (reference `{p['reference']}`)"
        for p in plan["placeholders"]
    ] or ["None."]
    lines += ["", "## Other findings", ""]
    other = [
        (r["path"], f)
        for r in roles
        for f in r["findings"]
        if f["kind"] not in ("wildcard-resource-review", "pattern", "wildcard-resource-allowed", "trust-placeholder")
    ]
    lines += [f"- {f['severity'].upper()} `{path}`: {f['kind']}: {f['detail']}" for path, f in other] or ["None."]
    lines += [
        "",
        "## Sizes",
        "",
        f"Characters without white space. Inline limit {INLINE_LIMIT}, customer-managed policy limit {MANAGED_LIMIT}.",
        "",
        "| Role | Characters | Layout |",
        "| --- | ---: | --- |",
    ]
    for r in sorted(roles, key=lambda r: (-r["compactSize"], r["path"]))[:25]:
        layout = "none" if not r["statements"] else ("inline" if r["inline"] else f"{len(r['customerPolicies'])} customer-managed")
        lines.append(f"| `{r['name']}` | {r['compactSize']} | {layout} |")
    lines.append("")
    return "\n".join(lines) + "\n"
