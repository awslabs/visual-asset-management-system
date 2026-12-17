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
        "- Stacks: " + (", ".join(f"`{s.get('name')}` ({s.get('region')})" for s in source.get("stacks", []) if isinstance(s, dict)) or "none"),
        f"- VAMS version: {source['vamsVersion'] or 'unknown'}, aws-cdk-lib: {source['cdkLibVersion']}, cloud assembly: {source['assemblyVersion']}",
        f"- Roles in this plan: {len(roles)}",
        f"- Roles with customer-managed policies (over {INLINE_LIMIT} characters inline): {sum(1 for r in roles if r['customerPolicies'])}",
        f"- Roles without any policy statement: {sum(1 for r in roles if not r['statements'])}",
        f"- Placeholders to replace after the first deploy: {len(plan['placeholders'])}",
        "",
        "## Broad scopes and guesses (REVIEW)",
        "",
        "Every finding of severity review, by kind. `--fail-on-wildcard` exits 4 while any is left. After the first deploy `finalize` replaces a type-wide scope by the exact ARN only for a resource of the stacks it can read (KMS key, Cognito user pool, OpenSearch domain or collection, ECR repository, Bedrock guardrail, CloudFront distribution, WAF web ACL, CodeBuild project, Batch job queue, subnet, EFS file system). Until then, and for every other type-wide scope, `validate --approve --accept-type-wide` records that a person read each statement that gives a sensitive action such a scope.",
        "",
    ]
    if plan["options"]["scopeMatch"] == "contains":
        lines[9:9] = ["- **Warning:** this plan was made with `--scope-match contains`: generated names are matched as `*<stack name>*`, which also matches other deployments in the account and Region.", ""]
    titles = {
        "wildcard-resource-review": "Resource * on actions that support resource-level permissions",
        "leading-wildcard": "Resource that starts with a wildcard (matches other deployments in the account and Region)",
        "type-wide": "Every resource of a type in the account and Region",
        "token-by-position": "CDK token replaced by a wildcard name (Batch queue or definition)",
        "sns-asset-topic": "SNS resource scoped by rule to the AssetTopic* topics",
        "object-placeholder": "Value the report prints as an object",
        "nameless-role-arn": "Role ARN without a role name (discovery report)",
        "needs-mapped-report": "Statement that passes a role with no name yet (written by the plan made from the mapped report)",
        "not-element": "NotAction or NotResource statement",
    }
    review = {}
    for r in roles:
        for f in r["findings"]:
            if f["severity"] == "review":
                review.setdefault(f["kind"], []).append((r["path"], f))
    if not review:
        lines.append("None.")
    for kind in sorted(review):
        lines += ["", f"### {titles.get(kind, kind)} ({len(review[kind])})", ""]
        for path, f in sorted(review[kind], key=lambda item: (item[0], item[1].get("statement", -1), item[1]["detail"])):
            where = f" statement {f['statement']}" if "statement" in f else ""
            lines.append(f"- `{path}`{where}: {f['detail']}")
    lines += ["", "## Patterns", "", "Resources that end in a wildcard because the name is generated at deploy time. `finalize` makes a pattern exact only when the pattern carries the logical id of the resource it stands for (before its first wildcard) and `finalize` can read that resource's ARN from the stack; every other pattern, such as `<stack name>-*` and the CloudFormation stack patterns, stays as it is.", ""]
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
        if f["severity"] != "review" and f["kind"] not in ("pattern", "wildcard-resource-allowed", "trust-placeholder")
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
