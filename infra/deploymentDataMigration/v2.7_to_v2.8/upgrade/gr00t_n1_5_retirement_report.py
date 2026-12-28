#!/usr/bin/env python3
# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""GR00T N1.5 retirement report for the VAMS v2.7 to v2.8 upgrade (issues #3170, #3201).

VAMS v2.8.0 replaces GR00T N1.5 fine-tuning (``app.pipelines.useNvidiaGr00t.modelsFinetune.gr00tN1_5_3B``) with
GR00T N1.7 (``gr00tN1_7_3B``). The v2.8 deploy removes the N1.5 resources (image, AWS Batch compute environment,
job queue and job definition, state machine and Lambda functions), and the schema registration archives the
built-in pipeline and workflow ``nvidia-gr00t-finetune-n1-5-3b`` under ``GLOBAL`` and deletes that workflow's
triggers. What the operator built on them stays as it was, and this report lists it so it can be re-pointed to
the N1.7 ids:

- the retired GLOBAL pipeline and workflow rows (present, archived, enabled) and the retired pipeline's templates;
- unfinished runs of the retired workflow and of every workflow with a step on the retired pipeline;
- workflows whose steps name the retired pipeline (they fail at execute once it is archived);
- workflow triggers on the retired workflow, and triggers whose default templates name the retired pipeline;
- pipelines, in any database, whose Lambda target is the retired pipeline's function (deleted by the deploy);
- role and user constraints whose criteria name the retired id.

It only reads: ``GetItem``, ``Query`` and ``Scan`` on the VAMS tables, and ``GetParametersByPath`` on the
deployment's resource-name prefix when a table is not named on the command line. It writes nothing, repoints
nothing and has no apply mode, so it can be run before the upgrade (to see what will need attention) and after it
(to check what is left), any number of times.

Usage:
    python gr00t_n1_5_retirement_report.py --resource-prefix <ResourceNamesSSMParamPrefixOutput> \\
        [--region <region>] [--profile <profile>] [--limit <rows>] [--report-file report.json]

Exit codes: 0 the report is complete (whatever it lists), 1 a read failed and the report is incomplete, 2 a
command-line error.
"""

import argparse
import json
import logging
import os
import sys
from typing import Callable, Dict, Iterator, List, Optional

_HERE = os.path.dirname(os.path.abspath(__file__))

logger = logging.getLogger("gr00t_n1_5_retirement_report")

GLOBAL_DATABASE = "GLOBAL"
# The built-in v2.8 retires. Pipeline and workflow share an id; both live under GLOBAL.
RETIRED_ID = "nvidia-gr00t-finetune-n1-5-3b"
RETIRED_COMPOSITE = f"{GLOBAL_DATABASE}:{RETIRED_ID}"
# The built-in that replaces it, and the N1.7 template each retired template maps to.
REPLACEMENT_ID = "nvidia-gr00t-finetune-n1-7-3b"
REPLACEMENT_COMPOSITE = f"{GLOBAL_DATABASE}:{REPLACEMENT_ID}"
REPLACEMENT_TEMPLATES = {
    "gr00t-finetune-default": "gr00t-n1-7-finetune-default",
    "gr00t-evaluate-default": "gr00t-n1-7-evaluate-default",
}

TRIGGER_BASE_TYPES = ("fileUpload",)
TRIGGERS_BY_BASE_TYPE_GSI = "TriggersByBaseTypeGSI"
EXECUTIONS_BY_WORKFLOW_GSI = "WorkflowExecutionsByWorkflowGSI"
# Mirrors common.workflows.executionOutputs.TERMINAL_STATUSES.
TERMINAL_EXECUTION_STATUSES = ("SUCCEEDED", "FAILED", "ABORTED", "TIMED_OUT", "SKIPPED")

# Command-line option -> (report table key, ResourceParamKeys attribute).
TABLES = {
    "pipeline_table": "PIPELINE_STORAGE_TABLE_V2",
    "templates_table": "PIPELINE_TEMPLATES_STORAGE_TABLE",
    "workflow_table": "WORKFLOW_STORAGE_TABLE_V2",
    "triggers_table": "WORKFLOW_TRIGGERS_STORAGE_TABLE",
    "executions_table": "WORKFLOW_EXECUTIONS_STORAGE_TABLE_V2",
    "constraints_table": "CONSTRAINTS_STORAGE_TABLE",
}


#######################
# Wire-format helpers
#######################

def _s(item: Optional[Dict], name: str, default: str = "") -> str:
    """A String attribute, or ``default``."""
    value = (item or {}).get(name) or {}
    return value.get("S", default) if isinstance(value, dict) else default


def _bool(item: Optional[Dict], name: str, default: bool = False) -> bool:
    """A Boolean attribute; a String 'true'/'false' is accepted for rows written by tooling that stored text."""
    value = (item or {}).get(name) or {}
    if "BOOL" in value:
        return bool(value["BOOL"])
    if "S" in value:
        return value["S"].strip().lower() == "true"
    return default


def _to_wire(value) -> Dict:
    """A decoded JSON value in DynamoDB wire format (strings, booleans, maps and lists; anything else as text)."""
    if isinstance(value, dict):
        return {"M": {key: _to_wire(entry) for key, entry in value.items()}}
    if isinstance(value, list):
        return {"L": [_to_wire(entry) for entry in value]}
    if isinstance(value, bool):
        return {"BOOL": value}
    return {"S": "" if value is None else str(value)}


def _map(item: Optional[Dict], name: str) -> Dict:
    """A Map attribute's members, or a JSON-object String attribute decoded to wire format ({} otherwise)."""
    value = (item or {}).get(name) or {}
    if "M" in value:
        return value["M"]
    if "S" in value:
        try:
            decoded = json.loads(value["S"])
        except ValueError:
            return {}
        if isinstance(decoded, dict):
            return _to_wire(decoded)["M"]
    return {}


def _paginate(read: Callable[..., Dict], **kwargs) -> Iterator[Dict]:
    """Every item of a paged Query or Scan. Continues while LastEvaluatedKey is present (a filtered page may be
    empty and still carry one)."""
    while True:
        response = read(**kwargs)
        for item in response.get("Items", []):
            yield item
        if "LastEvaluatedKey" not in response:
            return
        kwargs["ExclusiveStartKey"] = response["LastEvaluatedKey"]


#######################
# Listings
#######################

def describe_retired_definitions(dynamodb_client, tables: Dict) -> List[Dict]:
    """The retired GLOBAL pipeline and workflow rows: present, archived, enabled, and the pipeline's Lambda."""
    rows: List[Dict] = []
    for kind, table, key_name in (("pipeline", tables["pipeline_table"], "pipelineId"),
                                  ("workflow", tables["workflow_table"], "workflowId")):
        item = dynamodb_client.get_item(
            TableName=table,
            Key={"databaseId": {"S": GLOBAL_DATABASE}, key_name: {"S": RETIRED_ID}},
            ConsistentRead=True,
        ).get("Item")
        row = {
            "kind": kind,
            "id": RETIRED_ID,
            "present": item is not None,
            "archived": _bool(item, "archived") if item else None,
            "enabled": _bool(item, "enabled", True) if item else None,
        }
        if kind == "pipeline":
            row["lambdaName"] = _lambda_target(item)
        rows.append(row)
    return rows


def _lambda_target(pipeline_row: Optional[Dict]) -> str:
    """executionConfig.lambda.resourceId of a pipeline row ('' when it has none)."""
    execution_config = _map(pipeline_row, "executionConfig")
    lambda_config = _map(execution_config, "lambda")
    return _s(lambda_config, "resourceId")


def list_retired_templates(dynamodb_client, tables: Dict) -> List[Dict]:
    """The templates stored under the retired pipeline, with the N1.7 template that replaces each."""
    found: List[Dict] = []
    for row in _paginate(
        dynamodb_client.query,
        TableName=tables["templates_table"],
        KeyConditionExpression="#pk = :p",
        ExpressionAttributeNames={"#pk": "pipelineDatabaseId:pipelineId"},
        ExpressionAttributeValues={":p": {"S": RETIRED_COMPOSITE}},
    ):
        template_id = _s(row, "templateId")
        found.append({"templateId": template_id, "replacement": REPLACEMENT_TEMPLATES.get(template_id, "")})
    return found


def list_inflight_executions(dynamodb_client, tables: Dict, workflows: List[str],
                             limit: Optional[int] = None) -> List[Dict]:
    """Executions whose status is not terminal, of each workflow in ``workflows`` ('databaseId:workflowId'
    composites, read through WorkflowExecutionsByWorkflowGSI): the retired GLOBAL workflow and every workflow with a
    step on the retired pipeline. A run of any of them reaches the N1.5 job queue and state machine. ``limit`` caps
    the rows returned."""
    found: List[Dict] = []
    for workflow in dict.fromkeys(workflows):
        for row in _paginate(
            dynamodb_client.query,
            TableName=tables["executions_table"],
            IndexName=EXECUTIONS_BY_WORKFLOW_GSI,
            KeyConditionExpression="#wk = :w",
            ExpressionAttributeNames={"#wk": "workflowDatabaseId:workflowId"},
            ExpressionAttributeValues={":w": {"S": workflow}},
        ):
            status = _s(row, "executionStatus")
            if status in TERMINAL_EXECUTION_STATUSES:
                continue
            found.append({
                "executionId": _s(row, "workflowExecutionId"),
                "workflow": workflow,
                "status": status or "UNKNOWN",
                "startDate": _s(row, "executionStartDate"),
            })
            if limit is not None and len(found) >= limit:
                return found
    return found


def _specified_pipeline_refs(row: Dict) -> List[str]:
    """The 'pipelineDatabaseId:pipelineId' composites a workflow row's steps name, in step order."""
    refs: List[str] = []
    for entry in ((row.get("specifiedPipelines") or {}).get("L") or []):
        item = entry.get("M") or {}
        composite = _s(item, "pipelineDatabaseId:pipelineId")
        if not composite:
            composite = f"{_s(item, 'pipelineDatabaseId')}:{_s(item, 'pipelineId')}"
        refs.append(composite)
    return refs


def find_referencing_workflows(dynamodb_client, tables: Dict, limit: Optional[int] = None) -> List[Dict]:
    """Workflow rows, other than the retired built-in, whose steps name the retired pipeline. ``limit`` caps the
    rows scanned."""
    found: List[Dict] = []
    scanned = 0
    for row in _paginate(dynamodb_client.scan, TableName=tables["workflow_table"]):
        if limit is not None and scanned >= limit:
            break
        scanned += 1
        database_id = _s(row, "databaseId")
        workflow_id = _s(row, "workflowId")
        if database_id == GLOBAL_DATABASE and workflow_id == RETIRED_ID:
            continue
        steps = _specified_pipeline_refs(row)
        if RETIRED_COMPOSITE in steps:
            found.append({
                "databaseId": database_id,
                "workflowId": workflow_id,
                "archived": _bool(row, "archived"),
                "steps": [index + 1 for index, ref in enumerate(steps) if ref == RETIRED_COMPOSITE],
            })
    return found


def _trigger_workflow(row: Dict) -> str:
    """'workflowDatabaseId:workflowId' of a trigger row, from its key or its plain attributes."""
    composite = _s(row, "workflowDatabaseId:workflowId")
    return composite or f"{_s(row, 'workflowDatabaseId')}:{_s(row, 'workflowId')}"


def find_naming_triggers(dynamodb_client, tables: Dict, limit: Optional[int] = None) -> List[Dict]:
    """Trigger rows on the retired workflow, and trigger rows whose defaultTemplateIds name the retired pipeline.
    ``limit`` caps the rows read."""
    found: List[Dict] = []
    read = 0
    for base_type in TRIGGER_BASE_TYPES:
        for row in _paginate(
            dynamodb_client.query,
            TableName=tables["triggers_table"],
            IndexName=TRIGGERS_BY_BASE_TYPE_GSI,
            KeyConditionExpression="triggerBaseType = :t",
            ExpressionAttributeValues={":t": {"S": base_type}},
        ):
            if limit is not None and read >= limit:
                return found
            read += 1
            workflow = _trigger_workflow(row)
            default_templates = _map(_map(row, "triggerConfig"), "defaultTemplateIds")
            reasons = []
            if workflow == RETIRED_COMPOSITE:
                reasons.append("on-retired-workflow")
            if RETIRED_COMPOSITE in default_templates:
                reasons.append("default-template-names-retired-pipeline")
            if reasons:
                found.append({
                    "workflow": workflow,
                    "triggerType": _s(row, "triggerType"),
                    "enabled": _bool(row, "enabled", True),
                    "defaultTemplateId": (default_templates.get(RETIRED_COMPOSITE) or {}).get("S", ""),
                    "reasons": reasons,
                })
    return found


def find_pipelines_using_retired_lambda(dynamodb_client, tables: Dict, lambda_name: str,
                                        limit: Optional[int] = None) -> List[Dict]:
    """Pipeline rows, other than the retired built-in, whose Lambda target is the retired pipeline's function.
    ``limit`` caps the rows scanned. Empty when the retired pipeline row names no function."""
    if not lambda_name:
        return []
    found: List[Dict] = []
    scanned = 0
    for row in _paginate(dynamodb_client.scan, TableName=tables["pipeline_table"]):
        if limit is not None and scanned >= limit:
            break
        scanned += 1
        database_id = _s(row, "databaseId")
        pipeline_id = _s(row, "pipelineId")
        if database_id == GLOBAL_DATABASE and pipeline_id == RETIRED_ID:
            continue
        if _lambda_target(row) == lambda_name:
            found.append({
                "databaseId": database_id,
                "pipelineId": pipeline_id,
                "archived": _bool(row, "archived"),
                "lambdaName": lambda_name,
            })
    return found


class UnreadableCriteria(Exception):
    """A stored constraint whose criteria cannot be read."""


def _json_list(item: Dict, name: str) -> list:
    """A JSON-string list attribute of a stored constraint item ([] when absent)."""
    raw = (item or {}).get(name)
    if raw is None:
        return []
    if "S" not in raw:
        raise UnreadableCriteria(f"{name} is not a JSON string")
    try:
        value = json.loads(raw["S"])
    except ValueError as e:
        raise UnreadableCriteria(f"{name} is not valid JSON: {e}")
    if value is None:
        return []
    if not isinstance(value, list):
        raise UnreadableCriteria(f"{name} is not a list")
    return value


def _criterion_values(criterion) -> List[str]:
    """The value(s) of one stored constraint criterion as strings (a value may be a string or a list)."""
    value = criterion.get("value") if isinstance(criterion, dict) else None
    if isinstance(value, (list, tuple)):
        return [str(entry) for entry in value]
    return [] if value is None else [str(value)]


def find_naming_constraints(dynamodb_client, tables: Dict, limit: Optional[int] = None) -> List[Dict]:
    """Stored constraints (role or user lines, any object type) with a criterion value that contains the whole
    retired id. A pattern on part of it (``contains "gr00t"``) is not listed. A constraint whose criteria cannot be
    read is listed as unreadable rather than skipped. ``limit`` caps the rows scanned."""
    found: List[Dict] = []
    scanned = 0
    for row in _paginate(dynamodb_client.scan, TableName=tables["constraints_table"]):
        if limit is not None and scanned >= limit:
            break
        scanned += 1
        hits: List[Dict] = []
        unreadable = ""
        for attribute in ("criteriaAnd", "criteriaOr"):
            try:
                criteria = _json_list(row, attribute)
            except UnreadableCriteria as e:
                unreadable = str(e)
                continue
            for criterion in criteria:
                if any(RETIRED_ID in value for value in _criterion_values(criterion)):
                    hits.append({"field": str(criterion.get("field", "")),
                                 "operator": str(criterion.get("operator", ""))})
        if not hits and not unreadable:
            continue
        found.append({
            "constraintId": _s(row, "constraintId"),
            "objectType": _s(row, "objectType"),
            "role": _s(row, "groupId"),
            "user": _s(row, "userId"),
            "criteria": hits,
            "unreadable": unreadable,
        })
    return found


def build_report(dynamodb_client, tables: Dict, limit: Optional[int] = None) -> Dict:
    """Read-only: every listing, each in its own try so a refused read (AccessDenied, throttling) of one table
    keeps the others. ``errors`` names each listing that could not be read."""
    report: Dict = {
        "retiredId": RETIRED_ID,
        "replacementId": REPLACEMENT_ID,
        "definitions": [],
        "templates": [],
        "inflightExecutions": [],
        "referencingWorkflows": [],
        "namingTriggers": [],
        "pipelinesUsingRetiredLambda": [],
        "namingConstraints": [],
        "errors": {},
    }

    def run(name: str, read: Callable[[], List[Dict]]) -> None:
        try:
            report[name] = read()
        except Exception as e:  # each listing stands alone; the failure is reported, never hidden
            report["errors"][name] = str(e)

    run("definitions", lambda: describe_retired_definitions(dynamodb_client, tables))
    lambda_name = next((d.get("lambdaName", "") for d in report["definitions"] if d["kind"] == "pipeline"), "")
    run("templates", lambda: list_retired_templates(dynamodb_client, tables))
    run("referencingWorkflows", lambda: find_referencing_workflows(dynamodb_client, tables, limit))
    # The runs of the retired workflow and of every workflow found above. When the workflow scan failed, only the
    # retired workflow's runs are listed, and the report carries the referencingWorkflows error.
    workflows = [RETIRED_COMPOSITE] + [f"{w['databaseId']}:{w['workflowId']}" for w in report["referencingWorkflows"]]
    run("inflightExecutions", lambda: list_inflight_executions(dynamodb_client, tables, workflows, limit))
    run("namingTriggers", lambda: find_naming_triggers(dynamodb_client, tables, limit))
    run("pipelinesUsingRetiredLambda",
        lambda: find_pipelines_using_retired_lambda(dynamodb_client, tables, lambda_name, limit))
    run("namingConstraints", lambda: find_naming_constraints(dynamodb_client, tables, limit))
    return report


def needs_action(report: Dict) -> bool:
    """True when the report lists something the operator has to change or decide."""
    unarchived = any(d["present"] and not d["archived"] for d in report["definitions"])
    return bool(unarchived or report["inflightExecutions"] or report["referencingWorkflows"]
                or report["namingTriggers"] or report["pipelinesUsingRetiredLambda"]
                or report["namingConstraints"])


def print_report(report: Dict) -> None:
    line = "=" * 80
    logger.info(line)
    logger.info(f"GR00T N1.5 RETIREMENT REPORT (read-only; nothing was written). Retired: {RETIRED_COMPOSITE}; "
                f"replacement: {REPLACEMENT_COMPOSITE}")
    logger.info(line)

    logger.info("Retired built-in definitions (GLOBAL):")
    for definition in report["definitions"]:
        if not definition["present"]:
            state = "absent"
        elif definition["archived"]:
            state = "archived (expected after the v2.8 deploy)"
        else:
            route = "pipelines" if definition["kind"] == "pipeline" else "workflows"
            state = ("PRESENT AND NOT ARCHIVED. Before the v2.8 deploy this is expected; after it, archive it: "
                     f"DELETE /database/GLOBAL/{route}/{RETIRED_ID}")
        logger.info(f"  {definition['kind']:<8} {RETIRED_ID}: {state}")
        if definition.get("lambdaName"):
            logger.info(f"           Lambda target: {definition['lambdaName']}")

    logger.info("")
    logger.info(f"Templates of the retired pipeline: {len(report['templates'])}")
    for template in report["templates"]:
        replacement = template["replacement"] or "no shipped N1.7 template; recreate it on the N1.7 pipeline"
        logger.info(f"  {template['templateId']}  -> {replacement}")

    logger.info("")
    logger.info("Unfinished runs of the retired workflow and of workflows with a step on the retired pipeline: "
                f"{len(report['inflightExecutions'])}")
    for execution in report["inflightExecutions"]:
        logger.info(f"  {execution['executionId']}  {execution['workflow']}  {execution['status']}  "
                    f"started {execution['startDate'] or 'unknown'}")
    if report["inflightExecutions"]:
        logger.warning("  ACTION REQUIRED: let each one finish, or abort it, before you deploy v2.8: the deploy "
                       "deletes the N1.5 job queue and state machine, so a run still in flight gets no result.")

    logger.info("")
    logger.info(f"Workflows whose steps name the retired pipeline: {len(report['referencingWorkflows'])}")
    for workflow in report["referencingWorkflows"]:
        steps = ", ".join(str(step) for step in workflow["steps"])
        logger.info(f"  {workflow['databaseId']}:{workflow['workflowId']}  archived={workflow['archived']}  "
                    f"step(s) {steps}")
    if report["referencingWorkflows"]:
        logger.warning(f"  ACTION REQUIRED: replace each step with {REPLACEMENT_COMPOSITE} (templates "
                       f"{', '.join(REPLACEMENT_TEMPLATES.values())}) or remove it. Until then the workflow "
                       "fails at execute, because the retired pipeline is archived and its function deleted.")

    logger.info("")
    logger.info(f"Workflow triggers that name the retired workflow or pipeline: {len(report['namingTriggers'])}")
    for trigger in report["namingTriggers"]:
        template = f"  default template {trigger['defaultTemplateId']}" if trigger["defaultTemplateId"] else ""
        logger.info(f"  {trigger['workflow']}  {trigger['triggerType']}  enabled={trigger['enabled']}"
                    f"{template}  ({', '.join(trigger['reasons'])})")
    if report["namingTriggers"]:
        logger.warning("  ACTION REQUIRED: a trigger on the retired workflow is deleted by the v2.8 deploy; delete "
                       "any left after it. In a trigger whose default templates name the retired pipeline, map "
                       f"{REPLACEMENT_COMPOSITE} to its N1.7 template when you re-point the workflow's step.")

    logger.info("")
    logger.info("Pipelines whose Lambda target is the retired pipeline's function: "
                f"{len(report['pipelinesUsingRetiredLambda'])}")
    for pipeline in report["pipelinesUsingRetiredLambda"]:
        logger.info(f"  {pipeline['databaseId']}:{pipeline['pipelineId']}  archived={pipeline['archived']}")
    if report["pipelinesUsingRetiredLambda"]:
        logger.warning("  ACTION REQUIRED: the v2.8 deploy deletes that function. Point each pipeline at the N1.7 "
                       f"pipeline's function (the Lambda target of {REPLACEMENT_COMPOSITE}) or archive it.")

    logger.info("")
    logger.info(f"Role and user constraints naming the retired id: {len(report['namingConstraints'])}")
    for constraint in report["namingConstraints"]:
        principal = (f"role {constraint['role']}" if constraint["role"]
                     else f"user {constraint['user']}" if constraint["user"] else "no principal")
        logger.info(f"  {constraint['constraintId']}  {constraint['objectType'] or 'unknown type'}  {principal}")
        for criterion in constraint["criteria"]:
            logger.info(f"    {criterion['field']} {criterion['operator']}")
        if constraint["unreadable"]:
            logger.info(f"    criteria could not be read: {constraint['unreadable']}")
    if report["namingConstraints"]:
        logger.warning(f"  ACTION REQUIRED: each line grants nothing usable once the retired built-in is archived. "
                       f"Edit it to name {REPLACEMENT_ID}, or delete it.")
    logger.info("  A constraint whose value names only part of the retired id (for example contains \"gr00t\") is "
                "not listed; check such lines by hand.")

    for name, error in sorted(report["errors"].items()):
        logger.error(f"{name}: could not be listed ({error}). The other listings are complete.")
    if not report["errors"] and not needs_action(report):
        logger.info("")
        logger.info("Nothing to do: nothing names the retired GR00T N1.5 pipeline or workflow.")
    logger.info(line)


#######################
# Command line
#######################

def resolve_tables(args) -> Dict:
    """Each table from its command-line option, else from the deployment's resource-name parameters."""
    tables: Dict = {}
    lookup = None
    for option, constant in TABLES.items():
        value = getattr(args, option)
        if value:
            tables[option] = value
            continue
        if not args.resource_prefix:
            raise ValueError(f"--{option.replace('_', '-')} is not given and no --resource-prefix is set to "
                             "resolve it from")
        if lookup is None:
            sys.path.insert(0, os.path.join(_HERE, "..", "..", "tools"))
            from ssm_resource_lookup import SsmResourceLookup  # noqa: E402  (needs boto3; imported on use)
            lookup = SsmResourceLookup(args.resource_prefix, profile=args.profile, region=args.region)
        from ssm_resource_lookup import ResourceParamKeys  # noqa: E402
        tables[option] = lookup.resolve(getattr(ResourceParamKeys, constant))
    return tables


def parse_args(argv: Optional[List[str]] = None):
    parser = argparse.ArgumentParser(
        description="List what still names the retired GR00T N1.5 pipeline and workflow (read-only).")
    parser.add_argument("--resource-prefix", help="The core stack output ResourceNamesSSMParamPrefixOutput.")
    parser.add_argument("--profile", help="AWS profile.")
    parser.add_argument("--region", help="AWS Region of the deployment.")
    for option in TABLES:
        parser.add_argument(f"--{option.replace('_', '-')}", dest=option,
                            help="Table name; overrides the resource-name parameter.")
    parser.add_argument("--limit", type=int, default=None,
                        help="Cap the rows each scan reads (for a first look at a large deployment).")
    parser.add_argument("--report-file", help="Also write the report as one JSON document to this file.")
    args = parser.parse_args(argv)
    if args.limit is not None and args.limit < 1:
        parser.error("--limit must be 1 or more")
    return args


def main(argv: Optional[List[str]] = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    args = parse_args(argv)
    try:
        tables = resolve_tables(args)
    except Exception as e:
        logger.error(f"Could not resolve the table names: {e}")
        return 1

    import boto3  # noqa: E402  (imported on use, so the module imports without it)
    from botocore.config import Config  # noqa: E402

    session_kwargs = {}
    if args.profile:
        session_kwargs["profile_name"] = args.profile
    if args.region:
        session_kwargs["region_name"] = args.region
    dynamodb_client = boto3.Session(**session_kwargs).client(
        "dynamodb", config=Config(retries={"max_attempts": 10, "mode": "adaptive"}))

    for option, table in tables.items():
        logger.info(f"{option.replace('_', ' ')}: {table}")
    report = build_report(dynamodb_client, tables, args.limit)
    print_report(report)
    if args.report_file:
        with open(args.report_file, "w", encoding="utf-8") as handle:
            json.dump(report, handle, indent=2, sort_keys=True)
        logger.info(f"Report written to {args.report_file}")
    return 1 if report["errors"] else 0


if __name__ == "__main__":
    sys.exit(main())
