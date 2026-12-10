"""Command line: `vams-iam-roles inspect | plan | diff`.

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
from .review import render_review

LOG = logging.getLogger("vams_iam_roles")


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
    plan.add_argument("--scope-match", default="prefix", choices=("prefix", "contains"), help="how generated names are matched: `<stack>-*` (default) or `*<stack>*`")
    plan.add_argument("--fail-on-wildcard", action="store_true", help="exit 4 when a Resource * needs review")

    diff = sub.add_parser("diff", parents=[common], help="compare two plans (exit 0 none, 10 additions only, 11 removals)")
    diff.add_argument("old", help="baseline plan")
    diff.add_argument("new", help="new plan")
    diff.add_argument("--check", action="store_true", help="print the summary line only (for CI)")
    diff.add_argument("--out", help="also write the full result as JSON to this file")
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
    result = diff_plans(read_plan(args.old), read_plan(args.new))
    if args.out:
        write_text(Path(args.out), dumps(result))
    document = dict(result, ok=True, command="diff")
    _emit(args, document, render(result, args.check))
    return result["exitCode"]


COMMANDS = {"inspect": cmd_inspect, "plan": cmd_plan, "diff": cmd_diff}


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
        sys.stderr.write(f"error: internal error ({error.__class__.__name__}); re-run with -v for the location\n")
        if args.verbose:
            LOG.exception("unexpected failure")
        if args.json_output:
            sys.stdout.write(dumps({"ok": False, "command": args.command, "exitCode": EXIT_INTERNAL, "error": {"kind": "internal", "message": error.__class__.__name__}}))
        return EXIT_INTERNAL


if __name__ == "__main__":
    sys.exit(main())
