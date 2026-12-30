# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
#
# Runs the REAL GR00T N1.5 retirement report of the v2.7 to v2.8 migration (gr00t_n1_5_retirement_report.py)
# against fake VAMS tables and prints one JSON object, which migrationGr00tN15RetirementReport.test.ts reads.
# boto3 and botocore are replaced by small fakes, so the harness needs only the Python standard library; the
# migration tools carry no committed Python tests (infra Development Rule 6).
#
# Usage: gr00tN15RetirementReportHarness.py <v2.7_to_v2.8/upgrade directory>
import importlib.util
import io
import json
import logging
import os
import sys
import types

RETIRED = "nvidia-gr00t-finetune-n1-5-3b"
N17 = "nvidia-gr00t-finetune-n1-7-3b"
N15_LAMBDA = "vams-test-vamsExecuteGr00tFinetunePipeline-n15"
N17_LAMBDA = "vams-test-vamsExecuteGr00tFinetunePipeline-n17"
TABLES = {
    "pipeline_table": "t-pipelines",
    "templates_table": "t-templates",
    "workflow_table": "t-workflows",
    "triggers_table": "t-triggers",
    "executions_table": "t-executions",
    "constraints_table": "t-constraints",
}


def S(value):
    return {"S": value}


def pipeline(database_id, pipeline_id, lambda_name, archived=False):
    return {
        "databaseId": S(database_id),
        "pipelineId": S(pipeline_id),
        "archived": {"BOOL": archived},
        "enabled": {"BOOL": True},
        "executionConfig": {"M": {"executionType": S("Lambda"), "lambda": {"M": {"resourceId": S(lambda_name)}}}},
    }


def workflow(database_id, workflow_id, steps, archived=False):
    return {
        "databaseId": S(database_id),
        "workflowId": S(workflow_id),
        "archived": {"BOOL": archived},
        "specifiedPipelines": {"L": [{"M": {"pipelineDatabaseId:pipelineId": S(step)}} for step in steps]},
    }


def trigger(workflow_composite, trigger_type, default_templates, as_json=False):
    config = {"inputFileFilters": {"allow": [], "exclude": []}, "defaultTemplateIds": default_templates}
    stored = S(json.dumps(config)) if as_json else {"M": {
        "inputFileFilters": {"M": {"allow": {"L": []}, "exclude": {"L": []}}},
        "defaultTemplateIds": {"M": {key: S(value) for key, value in default_templates.items()}},
    }}
    return {
        "workflowDatabaseId:workflowId": S(workflow_composite),
        "triggerType": S(trigger_type),
        "triggerBaseType": S("fileUpload"),
        "enabled": {"BOOL": True},
        "triggerConfig": stored,
    }


def constraint(constraint_id, criteria_and, role="", raw_and=None):
    item = {
        "constraintId": S(constraint_id),
        "objectType": S("pipeline"),
        "criteriaAnd": S(raw_and if raw_and is not None else json.dumps(criteria_and)),
        "criteriaOr": S("[]"),
    }
    if role:
        item["groupId"] = S(role)
    return item


def deployment():
    """A deployment upgraded from v2.7 that used N1.5: before the v2.8 deploy, nothing archived yet."""
    return {
        "t-pipelines": [
            pipeline("GLOBAL", RETIRED, N15_LAMBDA),
            pipeline("GLOBAL", N17, N17_LAMBDA),
            pipeline("db1", "my-gr00t-copy", N15_LAMBDA),
            pipeline("db1", "other", "vams-test-other-function"),
        ],
        "t-templates": [
            {"pipelineDatabaseId:pipelineId": S(f"GLOBAL:{RETIRED}"), "templateId": S("gr00t-finetune-default")},
            {"pipelineDatabaseId:pipelineId": S(f"GLOBAL:{RETIRED}"), "templateId": S("gr00t-evaluate-default")},
            {"pipelineDatabaseId:pipelineId": S(f"GLOBAL:{RETIRED}"), "templateId": S("my-own-template")},
            {"pipelineDatabaseId:pipelineId": S(f"GLOBAL:{N17}"), "templateId": S("gr00t-n1-7-finetune-default")},
        ],
        "t-workflows": [
            workflow("GLOBAL", RETIRED, [f"GLOBAL:{RETIRED}"]),
            workflow("GLOBAL", N17, [f"GLOBAL:{N17}"]),
            workflow("db1", "train-then-eval", ["db1:prep", f"GLOBAL:{RETIRED}", f"GLOBAL:{RETIRED}"]),
            workflow("db1", "already-on-n17", [f"GLOBAL:{N17}"]),
            workflow("db2", "archived-old", [f"GLOBAL:{RETIRED}"], archived=True),
        ],
        "t-triggers": [
            trigger(f"GLOBAL:{RETIRED}", "fileUpload", {}),
            trigger("db1:train-then-eval", "fileUpload#a1", {f"GLOBAL:{RETIRED}": "gr00t-finetune-default"}),
            trigger("db1:json-config", "fileUpload", {f"GLOBAL:{RETIRED}": "gr00t-evaluate-default"}, as_json=True),
            trigger("db1:already-on-n17", "fileUpload", {f"GLOBAL:{N17}": "gr00t-n1-7-finetune-default"}),
        ],
        "t-executions": [
            {"workflowDatabaseId:workflowId": S(f"GLOBAL:{RETIRED}"), "workflowExecutionId": S("run-1"),
             "executionStatus": S("RUNNING"), "executionStartDate": S("2026-12-28T10:00:00Z")},
            {"workflowDatabaseId:workflowId": S(f"GLOBAL:{RETIRED}"), "workflowExecutionId": S("run-0"),
             "executionStatus": S("SUCCEEDED"), "executionStartDate": S("2026-12-27T10:00:00Z")},
            {"workflowDatabaseId:workflowId": S(f"GLOBAL:{N17}"), "workflowExecutionId": S("run-n17"),
             "executionStatus": S("RUNNING"), "executionStartDate": S("2026-12-28T11:00:00Z")},
            # Runs of operator workflows: one with an N1.5 step (unfinished and finished), one archived workflow with
            # an N1.5 step still running, and one workflow on N1.7 only.
            {"workflowDatabaseId:workflowId": S("db1:train-then-eval"), "workflowExecutionId": S("run-op-1"),
             "executionStatus": S("IN_PROGRESS"), "executionStartDate": S("2026-12-28T12:00:00Z")},
            {"workflowDatabaseId:workflowId": S("db1:train-then-eval"), "workflowExecutionId": S("run-op-0"),
             "executionStatus": S("FAILED"), "executionStartDate": S("2026-12-27T12:00:00Z")},
            {"workflowDatabaseId:workflowId": S("db2:archived-old"), "workflowExecutionId": S("run-op-archived"),
             "executionStatus": S("RUNNING"), "executionStartDate": S("2026-12-28T13:00:00Z")},
            {"workflowDatabaseId:workflowId": S("db1:already-on-n17"), "workflowExecutionId": S("run-op-n17"),
             "executionStatus": S("RUNNING"), "executionStartDate": S("2026-12-28T14:00:00Z")},
        ],
        "t-constraints": [
            constraint("n15-only#group#robots", [{"field": "pipelineId", "operator": "equals", "value": RETIRED}],
                       role="robots"),
            constraint("in-list#group#ml", [{"field": "workflowId", "operator": "is_one_of",
                                             "value": ["x", RETIRED]}], role="ml"),
            constraint("partial#group#all", [{"field": "pipelineId", "operator": "contains", "value": "gr00t"}],
                       role="all"),
            constraint("broken#group#broken", [], role="broken", raw_and="not json"),
        ],
    }


class FakeDynamo:
    """Scan and Query in pages of two rows, so every listing must follow LastEvaluatedKey. Records every call."""

    def __init__(self, data, refuse=()):
        self.data = data
        self.refuse = set(refuse)
        self.calls = []

    def _page(self, rows, kwargs):
        start = int((kwargs.get("ExclusiveStartKey") or {}).get("i", {}).get("N", "0"))
        page = rows[start:start + 2]
        response = {"Items": page}
        if start + 2 < len(rows):
            response["LastEvaluatedKey"] = {"i": {"N": str(start + 2)}}
        return response

    def _check(self, operation, table):
        self.calls.append([operation, table])
        if table in self.refuse:
            raise RuntimeError(f"AccessDeniedException on {operation} {table}")

    def scan(self, **kwargs):
        self._check("Scan", kwargs["TableName"])
        return self._page(self.data.get(kwargs["TableName"], []), kwargs)

    def query(self, **kwargs):
        table = kwargs["TableName"]
        self._check("Query", table)
        values = kwargs["ExpressionAttributeValues"]
        wanted = next(iter(values.values()))["S"]
        if kwargs.get("IndexName") == "TriggersByBaseTypeGSI":
            key = "triggerBaseType"
        elif kwargs.get("IndexName") == "WorkflowExecutionsByWorkflowGSI":
            key = "workflowDatabaseId:workflowId"
        else:
            key = "pipelineDatabaseId:pipelineId"
        rows = [row for row in self.data.get(table, []) if row.get(key, {}).get("S") == wanted]
        return self._page(rows, kwargs)

    def get_item(self, **kwargs):
        table = kwargs["TableName"]
        self._check("GetItem", table)
        key = {name: value["S"] for name, value in kwargs["Key"].items()}
        for row in self.data.get(table, []):
            if all(row.get(name, {}).get("S") == value for name, value in key.items()):
                return {"Item": row}
        return {}

    def _write(self, **kwargs):
        self.calls.append(["WRITE", kwargs.get("TableName", "")])

    put_item = update_item = delete_item = batch_write_item = transact_write_items = _write


def load(upgrade_dir):
    path = os.path.join(upgrade_dir, "gr00t_n1_5_retirement_report.py")
    spec = importlib.util.spec_from_file_location("gr00t_n1_5_retirement_report", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def capture(module, fn):
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    module.logger.addHandler(handler)
    module.logger.setLevel(logging.INFO)
    module.logger.propagate = False
    try:
        result = fn()
    finally:
        module.logger.removeHandler(handler)
    return result, stream.getvalue().splitlines()


def main():
    upgrade_dir = sys.argv[1]
    # Importing the module must not need boto3: it is imported on use only.
    sys.modules.pop("boto3", None)
    module = load(upgrade_dir)
    out = {"importedWithoutBoto3": "boto3" not in sys.modules}

    full = FakeDynamo(deployment())
    report, log = capture(module, lambda: (module.print_report(r := module.build_report(full, TABLES)), r)[1])
    out["report"] = report
    out["log"] = log
    out["needsAction"] = module.needs_action(report)
    out["writes"] = [call for call in full.calls if call[0] == "WRITE"]
    out["operations"] = sorted({call[0] for call in full.calls})

    limited = FakeDynamo(deployment())
    out["limited"] = module.build_report(limited, TABLES, limit=1)

    # After the v2.8 deploy and the re-pointing: the definitions archived, nothing else names the retired id.
    after = deployment()
    for table in ("t-pipelines", "t-workflows"):
        for row in after[table]:
            if row.get("databaseId", {}).get("S") == "GLOBAL" and RETIRED in json.dumps(row):
                row["archived"] = {"BOOL": True}
    after["t-pipelines"] = [r for r in after["t-pipelines"] if r["pipelineId"]["S"] != "my-gr00t-copy"]
    after["t-workflows"] = [r for r in after["t-workflows"] if r["databaseId"]["S"] == "GLOBAL"]
    after["t-triggers"] = [r for r in after["t-triggers"] if RETIRED not in json.dumps(r)]
    after["t-executions"] = [r for r in after["t-executions"]
                             if r["executionStatus"]["S"] not in ("RUNNING", "IN_PROGRESS")]
    after["t-constraints"] = [r for r in after["t-constraints"] if RETIRED not in json.dumps(r)
                              and "broken" not in json.dumps(r)]
    clean_report, clean_log = capture(module, lambda: (module.print_report(r := module.build_report(
        FakeDynamo(after), TABLES)), r)[1])
    out["clean"] = {"needsAction": module.needs_action(clean_report), "log": clean_log,
                    "errors": clean_report["errors"]}

    # One table refuses its reads: that listing is reported as an error, the others are complete.
    refused = FakeDynamo(deployment(), refuse={"t-triggers"})
    refused_report, refused_log = capture(module, lambda: (module.print_report(r := module.build_report(
        refused, TABLES)), r)[1])
    out["refused"] = {"errors": refused_report["errors"], "log": refused_log,
                      "referencingWorkflows": len(refused_report["referencingWorkflows"]),
                      "namingConstraints": len(refused_report["namingConstraints"])}

    # The workflow table refuses its reads: the retired workflow's own runs are still listed.
    no_workflows = FakeDynamo(deployment(), refuse={"t-workflows"})
    no_workflows_report = module.build_report(no_workflows, TABLES)
    out["refusedWorkflows"] = {"errors": sorted(no_workflows_report["errors"]),
                               "inflight": [e["executionId"] for e in no_workflows_report["inflightExecutions"]]}

    # The command line, end to end, with a fake boto3 that hands out the fake client: exit code and report file.
    fake_boto3 = types.ModuleType("boto3")
    current = {"client": FakeDynamo(deployment())}

    class Session:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

        def client(self, name, config=None):
            return current["client"]

    fake_boto3.Session = Session
    botocore = types.ModuleType("botocore")
    botocore_config = types.ModuleType("botocore.config")
    botocore_config.Config = lambda **kwargs: kwargs
    sys.modules.update({"boto3": fake_boto3, "botocore": botocore, "botocore.config": botocore_config})
    table_args = []
    for option, table in TABLES.items():
        table_args += [f"--{option.replace('_', '-')}", table]
    report_file = os.path.join(os.environ.get("TMPDIR", "/tmp"), f"gr00t-n15-report-{os.getpid()}.json")
    rc_ok, _ = capture(module, lambda: module.main(table_args + ["--report-file", report_file]))
    with open(report_file, encoding="utf-8") as handle:
        written = json.load(handle)
    os.remove(report_file)
    current["client"] = FakeDynamo(deployment(), refuse={"t-constraints"})
    rc_refused, _ = capture(module, lambda: module.main(table_args))
    rc_no_prefix, no_prefix_log = capture(module, lambda: module.main(["--workflow-table", "t-workflows"]))
    out["cli"] = {"ok": rc_ok, "refused": rc_refused, "noPrefix": rc_no_prefix, "noPrefixLog": no_prefix_log,
                  "writtenReferencingWorkflows": len(written["referencingWorkflows"])}
    print(json.dumps(out))


if __name__ == "__main__":
    main()
