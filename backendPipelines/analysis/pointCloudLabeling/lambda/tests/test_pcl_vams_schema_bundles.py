#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""Consistency checks on the point cloud labeling vamsSchema bundle: the template's tags, its body's
placeholders and the Lambdas' allow-lists agree, the filters agree, the shipped trigger is disabled, and no
tag can carry a weights location."""

import json
import os
import re
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pcl_test_support as support  # noqa: E402

# The state machine's own timeout is three hours (10800 seconds); the workflow task must outlast it.
STATE_MACHINE_TIMEOUT_SECONDS = 10800
EXTENSIONS = {".e57", ".las", ".laz", ".ply"}
GLOBS = {"*" + e for e in EXTENSIONS}
OWN_OUTPUT_EXCLUDES = {"*.detections.json", "*.detections.preview.html", "*.pointlabels.*", "*.previewFile.*"}
WEIGHTS_LIKE = re.compile(r"weight|checkpoint|model|bucket|path|uri|url|location|s3|key(?!word)", re.IGNORECASE)
PLACEHOLDER = re.compile(r"\{\{([A-Za-z0-9_]+)\}\}")


def _load(*parts):
    with open(os.path.join(support.VAMS_SCHEMA_DIR, *parts), encoding="utf-8") as handle:
        return json.load(handle)


def _templates():
    folder = os.path.join(support.VAMS_SCHEMA_DIR, "templates")
    return [_load("templates", n) for n in sorted(os.listdir(folder)) if n.endswith(".json")]


def _template():
    templates = _templates()
    assert len(templates) == 1
    return templates[0]


def _camel(tag_key):
    parts = tag_key.lower().split("_")
    return parts[0] + "".join(p.capitalize() for p in parts[1:])


@pytest.mark.unit
class TestPipelineAndWorkflowRecords:
    def test_the_bundle_is_a_user_pipeline_not_a_system_one(self):
        for document in (_load("pipeline.json"), _load("workflow.json")):
            assert "isSystem" not in document
            assert not str(document["category"]).upper().startswith("SYSTEM")
        assert _load("pipeline.json")["category"] == "Point Cloud Analysis"

    def test_the_pipeline_waits_for_the_callback_and_outlasts_the_state_machine(self):
        execution = _load("pipeline.json")["executionConfig"]
        assert execution["executionType"] == "Lambda" and execution["waitForCallback"] == "Enabled"
        assert int(execution["taskTimeout"]) > STATE_MACHINE_TIMEOUT_SECONDS
        assert execution["taskTimeout"] == "14400"

    def test_the_pipeline_takes_one_file_and_not_the_whole_asset(self):
        system = _load("pipeline.json")["systemConfig"]
        assert system["inputFileArity"] == "one" and system["assetScope"] == {"wholeAsset": False}
        assert system["requireTemplate"] is True

    def test_the_filters_equal_the_extensions_the_lambdas_accept(self):
        pipeline = _load("pipeline.json")["systemConfig"]["inputFileFilters"]
        workflow = _load("workflow.json")["systemConfig"]["inputFileFilters"]
        trigger = _load("workflow.json")["triggers"][0]["inputFileFilters"]
        assert set(pipeline["allow"]) == set(workflow["allow"]) == set(trigger["allow"]) == GLOBS
        mod = support.load("vamsExecutePointCloudLabelingPipeline.py")
        assert {"*" + e for e in mod.ALLOWED_INPUT_FILE_EXTENSIONS} == GLOBS
        assert set(support.BASE_ENV["ALLOWED_INPUT_FILEEXTENSIONS"].split(",")) == EXTENSIONS

    def test_the_trigger_excludes_the_pipelines_own_output(self):
        exclude = set(_load("workflow.json")["triggers"][0]["inputFileFilters"]["exclude"])
        assert exclude == OWN_OUTPUT_EXCLUDES
        # The allow list holds no .json, so a sidecar can never match even without the exclude.
        assert not any(g.endswith(".json") for g in GLOBS)

    def test_the_upload_trigger_ships_disabled_and_names_an_existing_template(self):
        trigger = _load("workflow.json")["triggers"][0]
        assert trigger["triggerType"] == "fileUpload" and trigger["enabled"] is False
        assert list(trigger["defaultTemplateIds"].values()) == [_template()["templateId"]]
        assert list(trigger["defaultTemplateIds"]) == ["GLOBAL:analysis-point-cloud-labeling"]

    def test_the_workflow_does_not_chain_and_writes_beside_the_input(self):
        workflow = _load("workflow.json")
        assert workflow["systemConfig"]["allowWorkflowTriggerChaining"] is False
        assert "defaultOutputFileBaseExecutionPathExtension" not in workflow["systemConfig"]
        assert "defaultOutputFileBaseExecutionPathExtension" not in workflow
        assert "defaultOutputFileBaseExecutionPathExtension" not in _template()
        assert "defaultOutputFileBaseExecutionPathExtension" not in _load("pipeline.json")["systemConfig"]

    def test_no_record_asks_for_metadata_it_does_not_read(self):
        for system in (_load("pipeline.json")["systemConfig"], _load("workflow.json")["systemConfig"]):
            assert not any(system["metadataInputs"].values())

    def test_the_workflow_runs_on_one_file_of_one_asset(self):
        system = _load("workflow.json")["systemConfig"]
        assert system["inputFileArity"] == "one"
        assert system["assetScope"] == {"crossAssetAllowed": False, "singleAssetOnly": True,
                                        "wholeAssetAllowed": False, "folderAllowed": False}
        assert system["outputTarget"] == {"locationType": "asset", "allowOverride": False}


@pytest.mark.unit
class TestTemplateAgreesWithTheLambdas:
    def test_tags_equal_placeholders(self):
        template = _template()
        tags = [t["tagKey"] for t in template["tagSchema"]]
        assert len(tags) == len(set(tags))
        assert set(tags) == set(PLACEHOLDER.findall(template["configBody"]))

    def test_the_body_keys_equal_the_lambdas_allow_list(self):
        options = support.load("pclLaunchOptions.py")
        assert set(json.loads(self._render({}))) == set(options.ALLOWED_KEYS)

    def _render(self, overrides):
        template = _template()
        values = {t["tagKey"]: t["default"] for t in template["tagSchema"]}
        values.update(overrides or {})
        body = template["configBody"]
        for tag in template["tagSchema"]:
            value = values[tag["tagKey"]]
            text = json.dumps(value) if tag["type"] in ("number", "integer", "boolean") else str(value)
            body = body.replace("{{" + tag["tagKey"] + "}}", text)
        return body

    def test_the_tags_map_to_the_body_keys_by_name(self):
        options = support.load("pclLaunchOptions.py")
        mapped = {_camel(t["tagKey"]) for t in _template()["tagSchema"]}
        assert mapped == set(options.DEFAULTS)

    def test_the_rendered_defaults_equal_the_lambdas_defaults_and_pass_validation(self):
        options = support.load("pclLaunchOptions.py")
        rendered = json.loads(self._render({}))
        assert rendered["definitionVersion"] == options.DEFINITION_VERSION
        assert options.parse_run_options(rendered) == options.DEFAULTS
        assert {k: rendered[k] for k in options.DEFAULTS} == options.DEFAULTS

    def test_quoting_follows_the_tag_type(self):
        template = _template()
        for tag in template["tagSchema"]:
            quoted = '"{{' + tag["tagKey"] + '}}"' in template["configBody"].replace('\\"', '"')
            assert quoted == (tag["type"] in ("string", "enum")), tag["tagKey"]

    def test_the_enums_equal_the_lambdas_allow_lists(self):
        options = support.load("pclLaunchOptions.py")
        enums = {t["tagKey"]: t["enumValues"] for t in _template()["tagSchema"] if t["type"] == "enum"}
        assert enums == {"ARCHITECTURE": list(options.ARCHITECTURES), "COORD_FRAME": list(options.COORD_FRAMES)}

    def test_every_default_is_valid_for_its_type_and_the_lambdas(self):
        options = support.load("pclLaunchOptions.py")
        kinds = {"number": (int, float), "integer": (int,), "boolean": (bool,), "enum": (str,)}
        for tag in _template()["tagSchema"]:
            assert isinstance(tag["default"], kinds[tag["type"]]), tag["tagKey"]
            assert tag["required"] is False and tag["label"] and tag["description"]
            assert tag["default"] == options.DEFAULTS[_camel(tag["tagKey"])]

    def test_the_template_is_the_default_and_editable(self):
        template = _template()
        assert template["isDefault"] is True and template["allowCustomEdit"] is True
        assert template["configFormat"] == "json" and template["templateId"] == "point-cloud-labeling"

    def test_the_tag_keys_are_substitutable(self):
        for tag in _template()["tagSchema"]:
            assert re.fullmatch(r"[A-Za-z0-9_]+", tag["tagKey"]) and not tag["tagKey"].startswith("metadata_")

    def test_no_tag_can_carry_weights_or_a_location(self):
        # The template is user-editable and the form is user-filled. Weights come from the deployer only,
        # so no tag may be named like one, and no enum value or default may look like a location.
        for tag in _template()["tagSchema"]:
            key_words = tag["tagKey"].replace("_", " ")
            assert not (WEIGHTS_LIKE.search(key_words) and tag["tagKey"] != "ARCHITECTURE"), tag["tagKey"]
            for value in [tag["default"], *tag.get("enumValues", [])]:
                assert "://" not in str(value) and "/" not in str(value) and ".pth" not in str(value), tag["tagKey"]
        assert "s3://" not in json.dumps(_template())

    def test_the_description_and_instructions_say_the_run_fails_before_start_without_weights(self):
        assert "fails before it starts" in _template()["inputInstructions"]

    def test_the_pipeline_description_names_the_formats_and_the_sidecar(self):
        description = _load("pipeline.json")["description"]
        assert all(e in description for e in EXTENSIONS) and "sidecar" in description
