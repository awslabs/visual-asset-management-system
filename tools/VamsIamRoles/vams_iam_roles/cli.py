"""Command line: `vams-iam-roles inspect | plan | diff | export | validate | apply | audit | finalize | narrow`.

Logs go to stderr. With --json every command prints exactly one JSON document on stdout, also when it
fails. No log line or message carries a CDK token, a credential or a policy body (only --verbose adds
statement counts and paths, still not policy bodies).
"""

from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import logging
import sys
from pathlib import Path

from . import __version__
from .apply import guard_plan, render_apply, render_audit, run_apply, run_audit
from .aws import Aws, translate
from .bundle import partition_for_region, read_bundle
from .diff import diff_plans, render
from .errors import (
    EXIT_CODE_TABLE,
    EXIT_INTERNAL,
    EXIT_OK,
    EXIT_USAGE,
    InputError,
    ToolError,
    UsageError,
)
from .plan import (
    PlanOptions,
    build_plan,
    check_no_secrets,
    dumps,
    mapping_document,
    output_paths,
    read_plan,
    write_text,
)
from .applied import applied_mismatches, applied_path
from .export import plan_input, refuse_edit_of_export, render_export, run_export
from .manifest import approve, file_sha256, read_verified_plan
from .permissions import add_allowed_managed
from .removal import make_removal_plan, refuse_other_deployment
from .finalize import render_finalize, render_narrow, run_finalize, run_narrow
from .review import render_review
from .typewide import accept_type_wide, describe
from .validate import FAIL_LEVELS, render_validate, run_validate

LOG = logging.getLogger("vams_iam_roles")
# Tests set this to a callable (service, region) -> client; None means boto3.
AWS_FACTORY = None


class _Parser(argparse.ArgumentParser):
    json_errors = False  # set by main() when --json is on the command line

    def error(self, message: str):  # argparse exits 2 by default; 2 means unsupported input here
        self.print_usage(sys.stderr)
        text = f"{self.prog}: error: {message}"
        if _Parser.json_errors:
            sys.stdout.write(dumps({"ok": False, "command": None, "exitCode": EXIT_USAGE, "error": {"kind": "usage", "message": text}}))
        self.exit(EXIT_USAGE, text + "\n")


def _common() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--json", action="store_true", dest="json_output", help="print one JSON document on stdout")
    common.add_argument("-v", "--verbose", action="store_true", help="log paths and counts at debug level (never policy bodies)")
    return common


def build_parser() -> argparse.ArgumentParser:
    parser = _Parser(
        prog="vams-iam-roles",
        description="Turn the cdk.out bundle of a VAMS synth into a reviewable plan of pre-created IAM roles.",
        epilog="Exit codes: " + "; ".join(f"{code} {text}" for code, text in EXIT_CODE_TABLE),
    )
    parser.add_argument("--version", action="version", version=f"vams-iam-roles {__version__}")
    sub = parser.add_subparsers(dest="command", required=True, parser_class=_Parser)
    common = _common()

    inspect = sub.add_parser("inspect", parents=[common], help="validate a cdk.out bundle and count its roles")
    inspect.add_argument("cdk_out", help="the cdk.out directory of `npx cdk synth`")

    plan = sub.add_parser("plan", parents=[common], help="resolve the report into a plan, a role mapping and a review file")
    plan.add_argument("cdk_out", help="the cdk.out directory of `npx cdk synth`")
    plan.add_argument("--out", required=True, help="plan file to write; the mapping, review and manifest files go beside it")
    plan.add_argument("--mapped-report", action="store_true", help="the report comes from a synth that already maps the roles (names passed roles)")
    plan.add_argument("--mapping", help="with --mapped-report: check the report against this mapping file")
    plan.add_argument("--partition", help="aws, aws-us-gov, aws-eusc or aws-cn (default: from the Region of the synth)")
    plan.add_argument("--name-prefix", default="vams-pcr", help="role name prefix (default vams-pcr)")
    plan.add_argument("--name-suffix", default="", help="optional role name suffix")
    plan.add_argument("--tag", action="append", default=[], metavar="KEY=VALUE", help="tag for every role (repeatable)")
    plan.add_argument("--permissions-boundary", default="", metavar="ARN", help="permissions boundary policy ARN for every role")
    plan.add_argument("--role-path", default="/", help="IAM role path; only '/' is supported")
    plan.add_argument("--scope-match", default="prefix", choices=("prefix", "contains"), help="how generated names are matched: the prefix CloudFormation gives each type (default) or `*<stack>*`")
    plan.add_argument("--fail-on-wildcard", action="store_true", help="exit 4 when a review finding is left: Resource *, a leading wildcard, a scope for every resource of a type, a token replaced by position")

    diff = sub.add_parser("diff", parents=[common], help="compare two plans (exit 0 none, 10 additions only, 11 removals)")
    diff.add_argument("old", help="baseline plan (or an export directory)")
    diff.add_argument("new", help="new plan (or an export directory)")
    diff.add_argument("--old", dest="extra_old", action="append", default=[], metavar="PLAN", help="another older plan that was applied since the last removal pass (repeatable); the removal plan then lists the removals of every old plan's statements that the new plan no longer holds")
    diff.add_argument("--check", action="store_true", help="print the summary line only (for CI)")
    diff.add_argument("--out", help="also write the full result as JSON to this file")
    diff.add_argument("--removal-plan", metavar="FILE", help="write the new plan marked as a removal plan (needed by `apply --allow-removal`)")

    export = sub.add_parser("export", parents=[common], help="write the plan as one plain IAM JSON file per role, with an index, for a team that applies without cdk.out")
    export.add_argument("plan", help="plan file (or an export directory)")
    export.add_argument("--out", required=True, help="directory to write; it also gets plan.json, its manifest, mapping and review unchanged, which every plan command accepts")

    aws_common = argparse.ArgumentParser(add_help=False)
    aws_common.add_argument("--profile", help="AWS profile name (default: the standard boto3 credential chain)")
    aws_common.add_argument("--region", help="Region for the Region-bound services (default: the Region of the plan)")

    validate = sub.add_parser("validate", parents=[common, aws_common], help="offline checks and IAM Access Analyzer validation of a plan")
    validate.add_argument("plan", help="plan file, or an export directory")
    validate.add_argument("--approve", action="store_true", help="when every check passes, record this plan file's hash in its manifest so `apply` accepts it")
    validate.add_argument(
        "--allow-managed-policy",
        action="append",
        default=[],
        metavar="ARN",
        help="with --approve: accept this AWS-managed policy ARN that a role of the plan attaches and the tool does not list; recorded in the plan (covered by its hash) and in the manifest. Administrator-equivalent policies are never accepted",
    )
    validate.add_argument(
        "--accept-type-wide",
        action="store_true",
        help="with --approve: accept the statements that give a sensitive action (KMS, Cognito, OpenSearch, ECR, Bedrock, CloudFront, WAF) a scope for every resource of a type; they are printed and their hashes recorded in the plan",
    )
    validate.add_argument("--fail-on-wildcard", action="store_true", help="exit 4 while the plan still holds a review finding for Resource *, a leading wildcard or a scope for every resource of a type, accepted or not")
    validate.add_argument("--offline", action="store_true", help="skip Access Analyzer (no AWS call)")
    validate.add_argument("--require-access-analyzer", action="store_true", help="exit 6 when Access Analyzer cannot be used")
    validate.add_argument("--fail-on", default="error", choices=sorted(FAIL_LEVELS), help="lowest Access Analyzer finding type that exits 4 (default error)")

    apply_ = sub.add_parser("apply", parents=[common, aws_common], help="create or update the roles of a plan (dry run unless --apply)")
    apply_.add_argument("plan", help="plan file, or an export directory")
    apply_.add_argument("--apply", action="store_true", dest="write", help="write to IAM (without it nothing is written)")
    apply_.add_argument("--plan-sha256", metavar="HEX", help="SHA-256 of the plan file you reviewed (instead of the manifest beside it)")
    apply_.add_argument("--adopt", action="store_true", help="also take over (or, with a removal plan, delete) a role that exists without this tool's owner tag; a role tagged for another deployment is never touched")
    apply_.add_argument("--allow-removal", action="store_true", help="also execute removals; needs a plan written by `diff --removal-plan`")

    audit = sub.add_parser("audit", parents=[common, aws_common], help="compare the live roles with a plan (exit 7 drift, 5 trust problem)")
    audit.add_argument("plan", help="plan file, or an export directory")

    finalize = sub.add_parser("finalize", parents=[common, aws_common], help="after the first deploy: exact ARNs from CloudFormation, pending narrowings")
    finalize.add_argument("plan", help="plan file, or an export directory")
    finalize.add_argument("--out", required=True, help="finalized plan file to write (the review, mapping and manifest files go beside it)")
    finalize.add_argument("--stack", action="append", default=[], help="a stack of the plan to read (repeatable; default all stacks of the plan)")
    finalize.add_argument("--plan-sha256", metavar="HEX", help="SHA-256 of the plan file you reviewed (instead of the manifest beside it)")

    narrow = sub.add_parser("narrow", parents=[common, aws_common], help="write the real identity pool id into the live trust documents (dry run unless --apply)")
    narrow.add_argument("plan", help="finalized plan file, or an export directory")
    narrow.add_argument("--plan-sha256", metavar="HEX", help="SHA-256 of the plan file you reviewed (instead of the manifest beside it)")
    narrow.add_argument("--apply", action="store_true", dest="write", help="write to IAM")
    narrow.add_argument("--confirm", action="append", default=[], metavar="POOL_ID", help="identity pool id to confirm (once per pool)")
    narrow.add_argument("--out", help="with --apply: the narrowed plan file to write")
    return parser


def _emit(args: argparse.Namespace, document: dict, text: str) -> None:
    if args.json_output:
        sys.stdout.write(dumps(document))
    else:
        sys.stdout.write(text)


def _tags(raw: list) -> dict:
    tags = {}
    for item in raw:
        if "=" not in item:
            raise UsageError(f"--tag must be KEY=VALUE, got {item!r}")
        key, value = item.split("=", 1)
        tags[key] = value
    return tags


def cmd_inspect(args: argparse.Namespace) -> int:
    bundle = read_bundle(args.cdk_out)
    kinds = {"create": 0, "service-linked": 0, "named": 0}
    for role in bundle.roles:
        kinds[role.kind] += 1
    regions = sorted({s.region for s in bundle.stacks.values()})
    partition = partition_for_region(bundle.primary_stack.region, None)
    document = {
        "ok": True,
        "command": "inspect",
        "assemblyVersion": bundle.assembly_version,
        "cdkLibVersion": bundle.cdk_lib_version,
        "vamsVersion": bundle.vams_version,
        "account": bundle.account,
        "partition": partition,
        "regions": regions,
        "stacks": sorted(bundle.stacks),
        "roles": {"toCreate": kinds["create"], "serviceLinked": kinds["service-linked"], "named": kinds["named"]},
        "unresolvedTokens": bundle.token_count,
        "iamRolesInTemplates": bundle.iam_roles_in_templates,
    }
    mode = "discovery report (roles to create)" if kinds["create"] else "mapped report (roles named)"
    text = (
        f"cloud assembly {bundle.assembly_version}, aws-cdk-lib {bundle.cdk_lib_version}, VAMS {bundle.vams_version or 'unknown'}\n"
        f"account {bundle.account}, partition {partition}, Region(s) {', '.join(regions)}\n"
        f"stacks: {', '.join(sorted(bundle.stacks))}\n"
        f"roles to create: {kinds['create']}, service-linked: {kinds['service-linked']}, already named: {kinds['named']} ({mode})\n"
        f"CDK tokens in the report: {bundle.token_count}\n"
        f"AWS::IAM::Role resources in the templates: {bundle.iam_roles_in_templates}\n"
    )
    _emit(args, document, text)
    return EXIT_OK


def cmd_plan(args: argparse.Namespace) -> int:
    mapping = None
    if args.mapping:
        if not args.mapped_report:
            raise UsageError("--mapping needs --mapped-report")
        try:
            mapping = json.loads(Path(args.mapping).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raise InputError(f"mapping file is not readable JSON: {Path(args.mapping).name}") from None
    options = PlanOptions(
        partition=args.partition,
        name_prefix=args.name_prefix,
        name_suffix=args.name_suffix,
        tags=_tags(args.tag),
        permissions_boundary=args.permissions_boundary,
        role_path=args.role_path,
        scope_match=args.scope_match,
        mapped_report=args.mapped_report,
        mapping=mapping,
        fail_on_wildcard=args.fail_on_wildcard,
    )
    bundle = read_bundle(args.cdk_out)
    LOG.info("read %d report roles from %s", len(bundle.roles), Path(args.cdk_out).name)
    result = build_plan(bundle, options)
    plan_text = dumps(result.plan)
    mapping_text = dumps(mapping_document(result.plan))
    review_text = render_review(result.plan)
    for label, text in (("plan", plan_text), ("mapping", mapping_text), ("review", review_text)):
        check_no_secrets(text, label)
    paths = output_paths(Path(args.out))
    manifest = {
        "generatedAt": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "toolVersion": __version__,
        "planSha256": hashlib.sha256(plan_text.encode("utf-8")).hexdigest(),
        "files": sorted(p.name for p in paths.values()),
    }
    write_text(paths["plan"], plan_text)
    write_text(paths["mapping"], mapping_text)
    write_text(paths["review"], review_text)
    write_text(paths["manifest"], dumps(manifest))
    counts: dict = {}
    for role in result.plan["roles"]:
        for finding in role["findings"]:
            counts[finding["kind"]] = counts.get(finding["kind"], 0) + 1
    document = {
        "ok": result.exit_code == EXIT_OK,
        "command": "plan",
        "exitCode": result.exit_code,
        "roles": len(result.plan["roles"]),
        "withCustomerPolicies": sum(1 for r in result.plan["roles"] if r["customerPolicies"]),
        "placeholders": len(result.plan["placeholders"]),
        "findings": dict(sorted(counts.items())),
        "messages": result.messages,
        "files": {key: str(path) for key, path in sorted(paths.items())},
    }
    text = (
        f"planned {document['roles']} role(s), {document['withCustomerPolicies']} with customer-managed policies, "
        f"{document['placeholders']} placeholder(s)\n"
        + "".join(f"wrote {path}\n" for _key, path in sorted(paths.items()))
        + "".join(f"{message}\n" for message in result.messages)
    )
    _emit(args, document, text)
    return result.exit_code


def cmd_diff(args: argparse.Namespace) -> int:
    # A removal plan is a new plan with a fresh manifest, so every plan it is made from must match its own manifest,
    # as `apply` would require: an edited plan is not turned into one `apply` accepts. A plain diff writes no plan.
    read = (lambda path: read_verified_plan(path, None)) if args.removal_plan else read_plan
    old, new = read(plan_input(args.old)[0]), read(plan_input(args.new)[0])
    result = diff_plans(old, new)
    extra_old = [read(plan_input(path)[0]) for path in args.extra_old]
    if args.out:
        write_text(Path(args.out), dumps(result))
    if args.removal_plan:
        for earlier in [old, *extra_old]:
            refuse_other_deployment(earlier, new)
        marked = make_removal_plan(old, new, result, hashlib.sha256(dumps(old).encode("utf-8")).hexdigest(), extra_old)
        check_no_secrets(dumps(marked), "removal plan")
        _guard_derived(marked)
        _write_plan_files(marked, args.removal_plan, review=False)
    document = dict(result, ok=True, command="diff")
    _emit(args, document, render(result, args.check))
    return result["exitCode"]


def _guard_derived(plan: dict) -> None:
    """The trust guard on a plan that a command is about to write (offline): a derived plan never carries a refused trust."""
    generated = plan["generatedFrom"]
    guard_plan(plan, generated["account"], generated["partition"], tuple(plan.get("knownAudiences") or ()))


def _aws(args: argparse.Namespace, plan: dict) -> Aws:
    return Aws(plan["generatedFrom"]["partition"], args.region or plan["generatedFrom"].get("region"), args.profile, AWS_FACTORY)


def _write_plan_files(plan: dict, out: str, review: bool = True) -> dict:
    plan_text = dumps(plan)
    review_text = render_review(plan) if review else ""
    mapping_text = dumps(mapping_document(plan)) if review else ""
    for label, text in (("plan", plan_text), ("mapping", mapping_text), ("review", review_text)):
        check_no_secrets(text, label)
    paths = output_paths(Path(out))
    if not review:  # a removal plan is a plan and its manifest; the mapping and the review belong to the plan it came from
        paths = {key: path for key, path in paths.items() if key in ("plan", "manifest")}
    manifest = {
        "generatedAt": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "toolVersion": __version__,
        "planSha256": hashlib.sha256(plan_text.encode("utf-8")).hexdigest(),
        "files": sorted(p.name for p in paths.values()),
    }
    write_text(paths["plan"], plan_text)
    if review:
        write_text(paths["mapping"], mapping_text)
        write_text(paths["review"], review_text)
    write_text(paths["manifest"], dumps(manifest))
    return paths


def cmd_export(args: argparse.Namespace) -> int:
    args.plan, _exported = plan_input(args.plan)
    result = run_export(args.plan, args.out)
    _emit(args, result, render_export(result))
    return EXIT_OK


def cmd_validate(args: argparse.Namespace) -> int:
    args.plan, exported = plan_input(args.plan)
    if args.approve:
        refuse_edit_of_export(exported, "--approve")
    plan = read_plan(args.plan)
    if args.allow_managed_policy:
        if not args.approve:
            raise UsageError("--allow-managed-policy records an exception, so it needs --approve")
        add_allowed_managed(plan, args.allow_managed_policy)
    accepted: list = []
    if args.accept_type_wide:
        if not args.approve:
            raise UsageError("--accept-type-wide records an acceptance, so it needs --approve")
        accepted = accept_type_wide(plan)
    aws = None if args.offline else _aws(args, plan)
    result, code = run_validate(
        plan, aws, offline=args.offline, fail_on=args.fail_on, require_aa=args.require_access_analyzer, approving=args.approve, fail_on_wildcard=args.fail_on_wildcard
    )
    if accepted:
        result["typeWideAccepted"] = accepted
        result["notes"] += [f"accepting: {describe(item)}" for item in accepted]
    if args.approve and code == EXIT_OK:
        if args.allow_managed_policy or args.accept_type_wide:
            write_text(Path(args.plan), dumps(plan))
        approve(args.plan, __version__, plan.get("allowedManagedPolicies"))
        result["approved"] = True
        result["planSha256"] = file_sha256(args.plan)
        result["notes"].append(f"plan SHA-256 {result['planSha256']}: give it to the person who applies, who passes it as --plan-sha256 (the manifest beside the plan is not tamper-proof)")
        if plan.get("allowedManagedPolicies"):
            result["notes"].append("accepted AWS-managed policies recorded in the plan: " + ", ".join(sorted(plan["allowedManagedPolicies"])))
    _emit(args, result, render_validate(result))
    return code


def cmd_apply(args: argparse.Namespace) -> int:
    args.plan, _exported = plan_input(args.plan)
    plan = read_verified_plan(args.plan, args.plan_sha256)
    result, code = run_apply(plan, _aws(args, plan), write=args.write, allow_removal=args.allow_removal, adopt=args.adopt)
    applied = result.pop("rolesApplied", None)
    if applied is not None:
        write_text(applied_path(args.plan), dumps(applied))
        result["files"] = {"rolesApplied": str(applied_path(args.plan))}
    _emit(args, result, render_apply(result))
    return code


def cmd_audit(args: argparse.Namespace) -> int:
    args.plan, _exported = plan_input(args.plan)
    plan = read_plan(args.plan)
    result, code = run_audit(plan, _aws(args, plan), applied_mismatches(args.plan))
    _emit(args, result, render_audit(result))
    return code


def cmd_finalize(args: argparse.Namespace) -> int:
    args.plan, _exported = plan_input(args.plan)
    plan = read_verified_plan(args.plan, args.plan_sha256)  # the finalized plan gets a fresh manifest: check the input first
    _guard_derived(plan)
    new_plan, summary = run_finalize(plan, _aws(args, plan), args.stack)
    _guard_derived(new_plan)
    paths = _write_plan_files(new_plan, args.out)
    summary["files"] = {key: str(path) for key, path in sorted(paths.items())}
    _emit(args, summary, render_finalize(summary) + "".join(f"wrote {p}\n" for _k, p in sorted(summary["files"].items())))
    return summary["exitCode"]


def cmd_narrow(args: argparse.Namespace) -> int:
    args.plan, _exported = plan_input(args.plan)
    plan = read_verified_plan(args.plan, args.plan_sha256)  # narrow writes trust documents and a new plan: check the input first
    if args.write and not args.out:
        raise UsageError("--apply needs --out: the narrowed plan file to write")
    _guard_derived(plan)
    new_plan, result, code = run_narrow(plan, _aws(args, plan), write=args.write, confirmed=args.confirm)
    if new_plan is not None:
        _guard_derived(new_plan)
        result["files"] = {key: str(path) for key, path in sorted(_write_plan_files(new_plan, args.out).items())}
    _emit(args, result, render_narrow(result) + "".join(f"wrote {p}\n" for _k, p in sorted(result.get("files", {}).items())))
    return code


COMMANDS = {
    "inspect": cmd_inspect,
    "plan": cmd_plan,
    "diff": cmd_diff,
    "validate": cmd_validate,
    "apply": cmd_apply,
    "audit": cmd_audit,
    "export": cmd_export,
    "finalize": cmd_finalize,
    "narrow": cmd_narrow,
}


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    _Parser.json_errors = "--json" in (sys.argv[1:] if argv is None else argv)
    args = parser.parse_args(argv)
    logging.basicConfig(
        stream=sys.stderr,
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(levelname)s %(message)s",
        force=True,
    )
    try:
        return COMMANDS[args.command](args)
    except ToolError as error:
        sys.stderr.write(f"error: {error.message}\n")
        if args.json_output:
            sys.stdout.write(dumps({"ok": False, "command": args.command, "exitCode": error.exit_code, "error": {"kind": error.kind, "message": error.message}}))
        return error.exit_code
    except Exception as error:  # a defect: name the class, never the data
        translated = translate(error)
        if translated is not None:  # an AWS failure: the error code only, never a response body
            sys.stderr.write(f"error: {translated.message}\n")
            if args.json_output:
                sys.stdout.write(dumps({"ok": False, "command": args.command, "exitCode": translated.exit_code, "error": {"kind": translated.kind, "message": translated.message}}))
            return translated.exit_code
        sys.stderr.write(f"error: internal error ({error.__class__.__name__}); re-run with -v for the location\n")
        if args.verbose:
            LOG.exception("unexpected failure")
        if args.json_output:
            sys.stdout.write(dumps({"ok": False, "command": args.command, "exitCode": EXIT_INTERNAL, "error": {"kind": "internal", "message": error.__class__.__name__}}))
        return EXIT_INTERNAL


if __name__ == "__main__":
    sys.exit(main())
