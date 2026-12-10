# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The shipped compliance schema templates (`documentation/complianceSchemaTemplates/*.json`): every
template keeps its envelope, its `schemaBody` parses as a `VamsRulesV1Schema` whose rules each build
their typed model, and the schema service's validator accepts it — so a template registered through
`POST /compliance/schemas` evaluates rather than failing as a non-vams-rules body. The pipeline
template targets the built-in 3D conversion pipeline as it is seeded."""

import json
import os

import pytest

from common.compliance import evaluationEngine as engine
from common.workflows import executionValidation
from handlers.compliance import complianceSchemaService as svc
from models.compliance import (
    RULE_TYPE_MODELS, MetadataRule, MetadataScope, PipelineRule, VamsRulesV1Schema,
)

_REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "..", ".."))
TEMPLATES_DIR = os.path.join(_REPO_ROOT, "documentation", "complianceSchemaTemplates")
CONVERSION_SCHEMA_DIR = os.path.join(
    _REPO_ROOT, "backendPipelines", "conversion", "3dBasic", "vamsSchema")

ENVELOPE_KEYS = {"metadata", "schemaName", "description", "schemaBody"}
# The GLOBAL metadata schemas the metadata-schema defaults construct seeds, by the metadata-rule scope
# whose entity type each one is; the only metadata-schema references a template can rely on being
# present. No file metadata schema is seeded, so no shipped template uses the `files` scope.
SEEDED_METADATA_SCHEMAS = {
    MetadataScope.asset: ("GLOBAL", "defaultAsset"),
    MetadataScope.fileAttributes: ("GLOBAL", "defaultAssetFile3dModel"),
    MetadataScope.links: ("GLOBAL", "defaultAssetLinks"),
}


def _template_paths():
    paths = sorted(os.path.join(TEMPLATES_DIR, name) for name in os.listdir(TEMPLATES_DIR)
                   if name.endswith(".json"))
    assert len(paths) >= 4, "the shipped template set was not found"
    return paths


def _load(path):
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)


def _rules(path):
    return VamsRulesV1Schema(**_load(path)["schemaBody"]).parse_rules()


@pytest.mark.unit
class TestEveryShippedTemplate:

    @pytest.mark.parametrize("path", _template_paths(), ids=os.path.basename)
    def test_the_envelope_is_kept_and_the_body_is_a_vams_rules_document(self, path):
        template = _load(path)
        assert set(template) == ENVELOPE_KEYS
        assert template["schemaName"] == os.path.basename(path)[:-len(".json")]
        assert set(template["metadata"]) >= {"name", "description", "version"}
        body = template["schemaBody"]
        assert body["schemaFormat"] == "vams-rules-v1"
        rules = VamsRulesV1Schema(**body).parse_rules()
        assert rules
        assert all(isinstance(rule, tuple(RULE_TYPE_MODELS.values())) for rule in rules.values())

    @pytest.mark.parametrize("path", _template_paths(), ids=os.path.basename)
    def test_the_schema_service_accepts_the_body(self, path):
        assert svc.validate_schema_body(_load(path)["schemaBody"]) == (True, None)

    @pytest.mark.parametrize("path", _template_paths(), ids=os.path.basename)
    def test_metadata_rules_reference_the_seeded_metadata_schema_of_their_scope(self, path):
        for rule in _rules(path).values():
            if isinstance(rule, MetadataRule):
                ref = rule.metadataSchemaRef
                assert rule.scope in SEEDED_METADATA_SCHEMAS
                # No databaseId: looked up in the evaluated asset's database, then GLOBAL, where
                # the seeded schema is found for a database that has none of its own.
                assert ref.databaseId is None
                assert ("GLOBAL", ref.schemaName) == SEEDED_METADATA_SCHEMAS[rule.scope]

    @pytest.mark.parametrize("path", _template_paths(), ids=os.path.basename)
    def test_the_template_names_no_database_outside_a_global_schema(self, path):
        assert svc.schema_reference_error(_load(path)["schemaBody"], "GLOBAL") is None

    def test_a_shipped_template_exercises_a_scoped_metadata_rule(self):
        scopes = {rule.scope for path in _template_paths() for rule in _rules(path).values()
                  if isinstance(rule, MetadataRule)}
        assert MetadataScope.links in scopes

    def test_the_set_exercises_every_rule_type(self):
        kinds = {type(rule) for path in _template_paths() for rule in _rules(path).values()}
        assert kinds == set(RULE_TYPE_MODELS.values())
        assert len(kinds) == 6


@pytest.mark.unit
class TestThe3dModelQualityTemplate:
    """Its pipeline rule targets the built-in 3D conversion pipeline exactly as the bundle under
    `backendPipelines/conversion/3dBasic/vamsSchema/` registers it."""

    def _pipeline_rule(self):
        rules = _rules(os.path.join(TEMPLATES_DIR, "3d-model-quality.json"))
        pipeline_rules = [rule for rule in rules.values() if isinstance(rule, PipelineRule)]
        assert len(pipeline_rules) == 1
        return pipeline_rules[0]

    def test_the_pipeline_ref_names_the_seeded_workflow_pipeline_and_template(self):
        ref = self._pipeline_rule().pipelineRef
        assert (ref.databaseId, ref.workflowId) == ("GLOBAL", "conversion-3d-basic")
        assert (ref.pipelineDatabaseId, ref.pipelineId) == ("GLOBAL", "conversion-3d-basic")
        assert ref.templateId == "convert-to-glb"
        template_path = os.path.join(CONVERSION_SCHEMA_DIR, "templates", f"{ref.templateId}.json")
        assert _load(template_path)["templateId"] == ref.templateId

    def test_the_selection_matches_one_file_by_the_pipelines_own_extensions(self):
        """The filter names source formats the pipeline accepts and leaves out the format its
        template writes back into the asset: with the output selected too, the asset's own
        converted file would be a second candidate and `matching` would no longer resolve to one
        file on the next evaluation."""
        rule = self._pipeline_rule()
        pipeline_config = _load(os.path.join(CONVERSION_SCHEMA_DIR, "pipeline.json"))["systemConfig"]
        assert pipeline_config["inputFileArity"] == "one"
        assert pipeline_config["assetScope"] == {"wholeAsset": False}
        assert rule.inputFiles.mode == "matching"
        accepted = pipeline_config["inputFileFilters"]["allow"]
        template_path = os.path.join(CONVERSION_SCHEMA_DIR, "templates", f"{rule.pipelineRef.templateId}.json")
        output_extension = json.loads(_load(template_path)["configBody"])["outputType"]
        assert f"*{output_extension}" in accepted, "the pipeline accepts its own output format"
        # The filter names formats the pipeline accepts, never its output. It is a subset rather than
        # every other accepted format: the template keeps the mesh formats it was written for, and
        # leaves out STEP, which the pipeline refuses unless a deployment enables it.
        assert rule.inputFiles.filter, rule.inputFiles.filter
        assert f"*{output_extension}" not in rule.inputFiles.filter
        assert set(rule.inputFiles.filter) <= set(accepted), sorted(set(rule.inputFiles.filter) - set(accepted))
        assert not {"*.step", "*.stp"} & set(rule.inputFiles.filter)
        assert "leaves out *.glb" in _load(os.path.join(TEMPLATES_DIR, "3d-model-quality.json"))["description"]

    def test_the_checks_read_only_the_measurements_every_execution_provides(self):
        """The conversion pipeline writes no compliance-output document, so the rule can rely only
        on the two measurements derived from the execution itself."""
        fields = {check.outputField for check in self._pipeline_rule().checks}
        assert fields == {"execution_success", "processing_duration_seconds"}


@pytest.mark.unit
class TestThe3dModelQualityFileRule:
    """The `model-files` rule reads file names in any letter case, as the conversion rule's
    `filter` does: a model exported as `PART.STL` is selected for conversion, so it must also count
    as the asset's source model file, and `part.TMP` or `thumbs.db` must not slip past."""

    def _evaluate(self, *keys):
        rule = _rules(os.path.join(TEMPLATES_DIR, "3d-model-quality.json"))["model-files"]
        files = [engine.CurrentFile(key, f"v{n}") for n, key in enumerate(keys)]
        return engine.evaluate_file_structure_rule("model-files", rule, files)

    @pytest.mark.parametrize("key", ["/m/part.stl", "/m/PART.STL", "/m/part.Obj", "/Model.GLB"])
    def test_a_model_file_passes_in_any_letter_case(self, key):
        result = self._evaluate(key)
        assert result.passed, result.message

    @pytest.mark.parametrize("key", ["/m/PART.STL", "/m/part.Obj"])
    def test_the_conversion_filter_selects_the_same_file(self, key):
        """The pipeline rule's selection is case-insensitive (`executionValidation._matches_any`), so
        both rules agree on which file is the model."""
        rules = _rules(os.path.join(TEMPLATES_DIR, "3d-model-quality.json"))
        assert executionValidation._matches_any(key, rules["converts-to-glb"].inputFiles.filter)

    @pytest.mark.parametrize("key", ["/m/x.tmp", "/m/x.TMP", "/m/x.Bak", "/.DS_Store",
                                     "/sub/.ds_store", "/sub/Thumbs.db", "/sub/thumbs.db"])
    def test_a_temporary_or_system_file_fails_in_any_letter_case(self, key):
        result = self._evaluate("/m/part.stl", key)
        assert not result.passed
        assert result.measured["forbiddenMatches"] == [key]

    def test_an_asset_without_a_model_file_fails(self):
        assert not self._evaluate("/m/readme.txt").passed
