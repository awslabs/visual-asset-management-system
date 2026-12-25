# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Trigger capability exclusion in core, with made-up capability ids and no add-on code.

Covers the matcher, the dispatcher (counter, no skipped record, no extra read, fail open), the record and
save semantics (absent keeps, empty clears), the system-trigger lock and the importer's deploy-time
exclusions. A golden check pins that without the field every decision and request equals what it was."""

import json
import os
import sys
import types
from unittest.mock import MagicMock, patch

import pytest

for _name, _value in (
        ("PIPELINE_SERVICE_V2_FUNCTION_NAME", "t-pipe-v2"), ("PIPELINE_TEMPLATE_SERVICE_FUNCTION_NAME", "t-tpl"),
        ("WORKFLOW_SERVICE_V2_FUNCTION_NAME", "t-wf-v2"), ("WORKFLOW_TRIGGER_SERVICE_FUNCTION_NAME", "t-trig"),
        ("LAMBDA_PIPELINE_SAMPLE_FUNCTION_BUCKET", "t-artefacts"),
        ("WORKFLOW_TRIGGERS_STORAGE_TABLE_NAME", "t-triggers"), ("ASSET_STORAGE_TABLE_NAME", "t-assets"),
        ("S3_ASSET_BUCKETS_STORAGE_TABLE_NAME", "t-buckets"), ("EXECUTE_WORKFLOW_V2_LAMBDA_FUNCTION_NAME", "t-execv2")):
    os.environ.setdefault(_name, _value)
if "common.workflows.stepfunctions_builder" not in sys.modules:
    _stub = types.ModuleType("common.workflows.stepfunctions_builder")
    _stub.get_task_builder = lambda *a, **k: None
    sys.modules["common.workflows.stepfunctions_builder"] = _stub

from backend.backend.common.workflows import dispatchMetrics as dm
from backend.backend.common.workflows import systemRecords as sr
from backend.backend.common.workflows import triggerMatching as tm
from backend.backend.common.workflows import vamsSchemaImport as vsi
from backend.backend.common.workflows import workflowRecords as wr
from backend.backend.handlers.workflows import importGlobalPipelineWorkflow as igw
from backend.backend.handlers.workflows import workflowTriggerService as wts
from backend.backend.handlers.workflows.sfn import workflowTriggerDispatch as wd
from backend.tests.handlers.workflows import test_trigger_dispatch_golden_launches as golden
from models.workflows import SetTriggerRequestModel


def _trigger(workflow_id, exclude=None, allow=None, enabled=True):
    config = {"inputFileFilters": {"allow": allow or []}, "defaultTemplateIds": {}}
    if exclude is not None:
        config["excludeAssetCapabilities"] = exclude
    return {"triggerType": "fileUpload", "triggerBaseType": "fileUpload", "workflowDatabaseId": "GLOBAL",
            "workflowId": workflow_id, "enabled": enabled, "triggerConfig": config}


def _fired(rows, capabilities, **kwargs):
    return [m[1] for m in tm.match_fileupload_triggers(rows, "db1", "a1", "/x.glb", asset_capabilities=capabilities,
                                                       **kwargs)]


@pytest.mark.unit
class TestMatcher:
    ROWS = [_trigger("plain"), _trigger("excl", ["testCapA"]), _trigger("emptyList", []),
            _trigger("other", ["testCapB"])]

    def test_an_asset_holding_a_listed_capability_does_not_fire_that_trigger(self):
        assert _fired(self.ROWS, ["testCapA"]) == ["plain", "emptyList", "other"]

    def test_an_asset_with_no_capabilities_fires_everything(self):
        assert _fired(self.ROWS, []) == ["plain", "excl", "emptyList", "other"]

    def test_unknown_asset_capabilities_fail_open(self):
        assert _fired(self.ROWS, None) == ["plain", "excl", "emptyList", "other"]

    def test_any_overlap_excludes(self):
        rows = [_trigger("multi", ["testCapA", "testCapB"])]
        assert _fired(rows, ["testCapZzz", "testCapB"]) == []

    def test_disjoint_capabilities_do_not_exclude(self):
        assert _fired([_trigger("excl", ["testCapA"])], ["testCapB"]) == ["excl"]

    def test_a_disabled_trigger_and_a_filtered_file_stay_what_they_were(self):
        rows = [_trigger("off", ["testCapA"], enabled=False), _trigger("filtered", ["testCapA"], allow=[".e57"])]
        assert _fired(rows, ["testCapB"]) == []
        counted = []
        _fired(rows, ["testCapA"], on_excluded=lambda *a: counted.append(a))
        assert counted == []  # neither would have fired, so neither counts as excluded

    def test_the_callback_names_each_excluded_trigger(self):
        counted = []
        _fired(self.ROWS, ["testCapA", "testCapB"], on_excluded=lambda db, wf: counted.append((db, wf)))
        assert counted == [("GLOBAL", "excl"), ("GLOBAL", "other")]

    def test_a_malformed_stored_value_reads_as_not_excluded(self):
        row = _trigger("bad")
        row["triggerConfig"]["excludeAssetCapabilities"] = "testCapA"
        assert _fired([row], ["testCapA"]) == ["bad"]

    def test_the_body_of_a_firing_trigger_is_unchanged_by_the_field(self):
        with_field = tm.match_fileupload_triggers([_trigger("w", ["testCapA"])], "db1", "a1", "/x.glb",
                                                  asset_capabilities=["testCapB"])
        without = tm.match_fileupload_triggers([_trigger("w")], "db1", "a1", "/x.glb")
        assert with_field == without


def _resolve_with(capabilities):
    def resolve(bucket, key, version_id="", binding=None, registration_bucket_id=""):
        base = golden.RESOLVED_BY_KEY.get(key)
        return None if base is None else base + (capabilities,)
    return resolve


def _run_dispatch(triggers, capabilities):
    wd._workflow_row_cache.clear()
    rows = {t["workflowId"]: {"enabled": True, "systemConfig": {"inputFileArity": "one"}} for t in triggers}
    invoke = MagicMock(side_effect=golden._lambda_invoke)
    event = golden._event()
    event["Records"] = event["Records"][:1]  # model.glb only
    with patch.object(wd, "_event_source_prefix", ""), \
         patch.object(wd, "_list_fileupload_triggers", return_value=triggers), \
         patch.object(wd, "_resolve_asset_relative_key", side_effect=_resolve_with(capabilities)), \
         patch.object(wd.workflow_storage_table_v2, "get_item",
                      side_effect=lambda Key: {"Item": rows[Key["workflowId"]]}), \
         patch.object(wd.lambda_client, "invoke", invoke):
        response = wd.lambda_handler(event, MagicMock())
    launched = [json.loads(c.kwargs["Payload"].decode())["pathParameters"]["workflowId"]
                for c in invoke.call_args_list]
    return response, launched, wd._counters.snapshot()


@pytest.mark.unit
class TestDispatcher:
    TRIGGERS = [_trigger("plain"), _trigger("excl", ["testCapA"])]

    def test_an_excluded_trigger_launches_nothing_and_is_counted(self):
        response, launched, counts = _run_dispatch(self.TRIGGERS, ["testCapA"])
        assert launched == ["plain"]
        assert counts[dm.LAUNCHES_EXCLUDED_BY_CAPABILITY] == 1
        assert counts[dm.LAUNCHES_STARTED] == 1
        assert counts[dm.LAUNCHES_FAILED] == 0 and counts[dm.LAUNCHES_NOT_DISPATCHABLE] == 0
        assert json.loads(response["body"])["workflowsLaunched"] == 1

    def test_an_asset_without_the_capability_launches_both(self):
        _, launched, counts = _run_dispatch(self.TRIGGERS, ["testCapB"])
        assert launched == ["plain", "excl"]
        assert counts[dm.LAUNCHES_EXCLUDED_BY_CAPABILITY] == 0

    def test_an_unreadable_capability_list_fails_open(self):
        _, launched, counts = _run_dispatch(self.TRIGGERS, None)
        assert launched == ["plain", "excl"]
        assert counts[dm.LAUNCHES_EXCLUDED_BY_CAPABILITY] == 0

    def test_the_log_summary_carries_the_count(self):
        with patch.object(wd.logger, "info") as info:
            _run_dispatch(self.TRIGGERS, ["testCapA"])
        assert any("LaunchesExcludedByCapability=1" in str(c.args[0]) for c in info.call_args_list)

    def test_no_skipped_execution_record_is_written(self):
        """The exclusion never reaches the execute handler, the only writer of skipped records."""
        _, launched, _ = _run_dispatch([_trigger("excl", ["testCapA"])], ["testCapA"])
        assert launched == []

    def test_the_asset_capabilities_come_from_the_row_already_read(self):
        attribution = MagicMock(attributed=True, database_id="db1", asset_id="a1", relative_path="/x.glb",
                                asset_row={"assetCapabilities": ["testCapA", 5, "testCapB"]})
        with patch.object(wd, "_head_object_metadata", return_value={}), \
             patch.object(wd, "attribute_object", return_value=attribution) as attribute:
            resolved = wd._resolve_asset_relative_key("b1", "p/a1/x.glb")
        assert resolved[5] == ["testCapA", "testCapB"]
        assert attribute.call_count <= 1  # the row the attribution already read: no second read
        attribution.asset_row = {}
        with patch.object(wd, "_head_object_metadata", return_value={}), \
             patch.object(wd, "attribute_object", return_value=attribution):
            assert wd._resolve_asset_relative_key("b1", "p/a1/x.glb")[5] is None

    def test_a_five_element_resolution_still_dispatches(self):
        """A resolution without the capability element (an older caller or test double) excludes nothing."""
        wd._workflow_row_cache.clear()
        with patch.object(wd.workflow_storage_table_v2, "get_item",
                          return_value={"Item": {"enabled": True, "systemConfig": {}}}), \
             patch.object(wd, "_invoke_execute", return_value=True) as invoke:
            launched = wd._launch_matching_triggers([_trigger("excl", ["testCapA"])],
                                                    ("db1", "a1", "/x.glb", "", ""))
        assert launched == 1
        assert invoke.call_args is not None


@pytest.mark.unit
class TestGoldenWithoutTheField:
    def test_the_mixed_batch_decisions_equal_the_release_before(self):
        """Same inputs as test_trigger_dispatch_golden_launches: with no field the launch list, the counts
        and the response are the ones pinned there."""
        response, launches = golden._run()
        assert [w for w, _ in launches] == ["wfGlb", "wfAny", "wfAny", "wfLocked", "wfBroken", "wfAny"]
        assert json.loads(response["body"])["workflowsLaunched"] == 4
        assert wd._counters.snapshot()[dm.LAUNCHES_EXCLUDED_BY_CAPABILITY] == 0

    def test_a_trigger_config_without_an_exclusion_is_what_it_was(self):
        assert wr.build_file_upload_trigger_config() == {
            "inputFileFilters": {"allow": [], "exclude": []}, "defaultTemplateIds": {}}
        assert wr.build_file_upload_trigger_config(exclude_asset_capabilities=[]) == {
            "inputFileFilters": {"allow": [], "exclude": []}, "defaultTemplateIds": {}}
        assert wr.build_file_upload_trigger_config(exclude_asset_capabilities=["testCapA"])[
            "excludeAssetCapabilities"] == ["testCapA"]


@pytest.mark.unit
class TestSaveSemantics:
    STORED = {"triggerConfig": {"inputFileFilters": {"allow": [".glb"]}, "defaultTemplateIds": {},
                                "excludeAssetCapabilities": ["testCapA"]}}

    def _config(self, **body):
        return wts._build_file_upload_config(SetTriggerRequestModel(**body), self.STORED)

    def test_an_absent_field_keeps_the_stored_list(self):
        assert self._config()["excludeAssetCapabilities"] == ["testCapA"]

    def test_an_empty_list_clears_it(self):
        assert "excludeAssetCapabilities" not in self._config(excludeAssetCapabilities=[])

    def test_a_new_list_replaces_it(self):
        assert self._config(excludeAssetCapabilities=["testCapB"])["excludeAssetCapabilities"] == ["testCapB"]

    def test_a_trigger_that_never_had_the_field_stays_without_it(self):
        config = wts._build_file_upload_config(SetTriggerRequestModel(), None)
        assert "excludeAssetCapabilities" not in config


STORED_SYSTEM = {"inputFileFilters": {"allow": [".glb"], "exclude": []}, "defaultTemplateIds": {},
                 "excludeAssetCapabilities": ["testCapA", "testCapB"]}


@pytest.mark.unit
class TestSystemTriggerLock:
    def test_the_field_is_a_locked_field(self):
        assert "excludeAssetCapabilities" in sr.TRIGGER_LOCKED_FIELDS

    def test_resending_the_stored_trigger_is_not_a_change(self):
        body = {"inputFileFilters": {"allow": [".glb"], "exclude": []}, "defaultTemplateIds": {},
                "excludeAssetCapabilities": ["testCapB", "testCapA"], "enabled": False}
        assert sr.trigger_locked_field_changed(body, STORED_SYSTEM) is None

    def test_an_absent_field_keeps_the_stored_value(self):
        assert sr.trigger_locked_field_changed({"enabled": False}, STORED_SYSTEM) is None

    @pytest.mark.parametrize("value", [[], ["testCapA"], ["testCapA", "testCapB", "testCapC"], "testCapA", {}])
    def test_a_different_list_is_refused(self, value):
        assert sr.trigger_locked_field_changed({"excludeAssetCapabilities": value}, STORED_SYSTEM) == (
            "excludeAssetCapabilities")

    def test_an_empty_list_equals_a_trigger_without_the_field(self):
        stored = {"inputFileFilters": {"allow": []}, "defaultTemplateIds": {}}
        assert sr.trigger_locked_field_changed({"excludeAssetCapabilities": []}, stored) is None
        assert sr.trigger_locked_field_changed({"excludeAssetCapabilities": ["testCapA"]}, stored) == (
            "excludeAssetCapabilities")

    def test_the_other_locked_fields_still_lock(self):
        assert sr.trigger_locked_field_changed({"inputFileFilters": {"allow": [".e57"]}}, STORED_SYSTEM) == (
            "inputFileFilters")


def _bundle():
    return {
        "pipeline": {"pipelineId": "pw", "pipelineName": "P", "executionConfig": {"executionType": "Lambda",
                                                                                 "lambda": {}}},
        "workflow": {"workflowId": "wfx", "workflowName": "W",
                     "triggers": [{"triggerType": "fileUpload", "inputFileFilters": {"allow": [".glb"]}}]},
    }


@pytest.mark.unit
class TestImporter:
    def _trigger_body(self, **kwargs):
        reqs = vsi.build_import_requests(_bundle(), **kwargs)
        return next(r for r in reqs if r["kind"] == "trigger")["setBody"]

    def test_without_overrides_the_requests_equal_the_release_before(self):
        baseline = vsi.build_import_requests(_bundle())
        for overrides in (None, {}, {"someOtherWorkflow": ["testCapA"]}):
            assert vsi.build_import_requests(_bundle(), trigger_exclusion_overrides=overrides) == baseline
        assert "excludeAssetCapabilities" not in self._trigger_body()

    def test_a_contribution_produces_the_field(self):
        body = self._trigger_body(trigger_exclusion_overrides={"wfx": ["testCapA"]})
        assert body["excludeAssetCapabilities"] == ["testCapA"]

    def test_a_disabled_feature_sends_an_empty_list_to_remove_the_exclusion(self):
        body = self._trigger_body(trigger_exclusion_overrides={"wfx": []})
        assert body["excludeAssetCapabilities"] == []

    def test_the_other_trigger_fields_are_untouched(self):
        plain = self._trigger_body()
        body = self._trigger_body(trigger_exclusion_overrides={"wfx": ["testCapA"]})
        assert {k: v for k, v in body.items() if k != "excludeAssetCapabilities"} == plain

    def test_the_importer_property_is_parsed(self):
        assert igw._parse_trigger_exclusions_prop(None) == {}
        assert igw._parse_trigger_exclusions_prop("") == {}
        assert igw._parse_trigger_exclusions_prop('{"wfx": ["testCapA"]}') == {"wfx": ["testCapA"]}

    @pytest.mark.parametrize("bad", ["not json", "[]", '{"wfx": "testCapA"}', '{"wfx": [1]}'])
    def test_a_malformed_property_fails_the_registration(self, bad):
        with pytest.raises(igw.ImportError_):
            igw._parse_trigger_exclusions_prop(bad)

    def test_the_importer_is_exempt_from_the_lock_and_the_api_is_not(self):
        import_event = {"lambdaCrossCall": {"userName": sr._IMPORT_USER_NAME, "source": sr.IMPORT_SOURCE_MARKER}}
        assert sr.is_schema_import_call(import_event) is True
        assert sr.is_schema_import_call({"requestContext": {}}) is False
