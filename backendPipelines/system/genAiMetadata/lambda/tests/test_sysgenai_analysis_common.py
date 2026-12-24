#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The results-channel constants match the backend consumer, and the shared helpers behave.

``execution.status.json`` is a reserved results file name the process-output step reads to record an
execution FAILED. The pipeline cannot import the backend constant, so the two are pinned equal by
reading the backend module by path — a rename on either side fails here rather than as a run that
reports SUCCEEDED with attributes and no metadata.

The existing-metadata helpers turn the execution envelope's four scopes into the ``key: value`` lines
both analysis Lambdas consume — the prompt sections and the embedding text — so every rule (scope
order, key sort, blank and pipeline-owned keys skipped, whitespace, the GeoJSON rendering, the value
cut, the whole-line budget) is pinned once here; the GeoJSON type names are pinned equal to the
classifier's set the same way the status file name is pinned to the backend constant."""

import importlib.util
import io
import json
import os

import pytest

import sysgenai_harness as h

common = h.load_local("analysisCommon")
fc = h.load_local("fileClassifier")

_S3_PATH_PATTERNS = os.path.join(h.REPO_ROOT, "backend", "backend", "common", "s3PathPatterns.py")


def _backend_s3_path_patterns():
    spec = importlib.util.spec_from_file_location("sysgenai_backend_s3PathPatterns", _S3_PATH_PATTERNS)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.unit
class TestReservedNames:
    def test_status_file_name_matches_the_backend_constant(self):
        backend = _backend_s3_path_patterns()
        assert hasattr(backend, "EXECUTION_STATUS_RESULTS_FILENAME"), (
            "backend/backend/common/s3PathPatterns.py has no EXECUTION_STATUS_RESULTS_FILENAME: the backend's "
            "results-prefix reader has not landed, so nothing would read the status file this pipeline writes")
        assert common.EXECUTION_STATUS_RESULTS_FILENAME == backend.EXECUTION_STATUS_RESULTS_FILENAME
        assert common.EXECUTION_STATUS_RESULTS_FILENAME == "execution.status.json"

    def test_other_names_and_codes(self):
        assert common.ANALYSIS_SUMMARY_RESULTS_FILENAME == "analysis-summary.json"
        assert common.ANALYSIS_MANIFEST_FILENAME == "analysis.json"
        assert common.ANALYSIS_MANIFEST_SCHEMA_VERSION == 1
        assert (common.ERROR_BEDROCK_ACCESS_DENIED, common.ERROR_BEDROCK_MODEL,
                common.ERROR_BEDROCK_THROTTLED, common.ERROR_BEDROCK_EMBEDDING,
                common.ERROR_BEDROCK_GUARDRAIL_INTERVENED, common.ERROR_BEDROCK_NO_USABLE_REPLY) == (
            "BedrockAccessDenied", "BedrockModelError", "BedrockThrottled", "BedrockEmbeddingError",
            "BedrockGuardrailIntervened", "BedrockNoUsableReply")

    def test_the_skipped_failures_and_their_reasons(self):
        assert common.skipped_reason(common.ERROR_BEDROCK_GUARDRAIL_INTERVENED) == "skipped: content filter"
        assert common.skipped_reason(common.ERROR_BEDROCK_NO_USABLE_REPLY) == "skipped: no usable model reply"
        for code in (common.ERROR_BEDROCK_ACCESS_DENIED, common.ERROR_BEDROCK_MODEL, common.ERROR_BEDROCK_THROTTLED,
                     common.ERROR_BEDROCK_EMBEDDING, ""):
            assert common.skipped_reason(code) is None, code

    def test_a_no_usable_reply_record_names_its_reason_and_logs_no_guardrail_event(self):
        s3 = h.FakeS3()
        common.logger.reset_mock()
        common.write_skipped_record(s3, "s3://abkt/results/", common.ERROR_BEDROCK_NO_USABLE_REPLY, "3 attempts")
        record = s3.json_at("abkt", "results/analysis-skipped.json")
        assert record == {"status": "SKIPPED", "reason": "skipped: no usable model reply",
                          "error": "BedrockNoUsableReply", "cause": "3 attempts"}
        common.logger.warning.assert_not_called()


@pytest.mark.unit
class TestS3Helpers:
    def test_join_key_uses_exactly_one_slash(self):
        assert common.join_key("pipelines/x/E1/", "analysis.json") == "pipelines/x/E1/analysis.json"
        assert common.join_key("pipelines/x/E1", "analysis.json") == "pipelines/x/E1/analysis.json"
        assert common.join_key("pipelines/x/E1/", "/analysis.json") == "pipelines/x/E1/analysis.json"
        assert common.join_key("", "analysis.json") == "analysis.json"

    @pytest.mark.parametrize("relative_path, uri", [
        ("/x.glb", "s3://abkt/p/metadata/x.glb.metadata.json"),
        ("//x.glb", "s3://abkt/p/metadata//x.glb.metadata.json"),
        ("///x.glb", "s3://abkt/p/metadata///x.glb.metadata.json"),
        ("/a//b.glb", "s3://abkt/p/metadata/a//b.glb.metadata.json"),
        ("/sub/y.glb", "s3://abkt/p/metadata/sub/y.glb.metadata.json"),
        ("x.glb", "s3://abkt/p/metadata/x.glb.metadata.json"),
    ])
    def test_a_file_document_keeps_every_slash_after_the_first(self, relative_path, uri):
        assert common.file_document_uri("s3://abkt/p/metadata/", relative_path, ".metadata.json") == uri
        assert common.file_document_uri("s3://abkt/p/metadata", relative_path, ".metadata.json") == uri

    def test_uri_join(self):
        assert common.uri_join("s3://aux/pipelines/x/E1/", "analysis.json") == \
            "s3://aux/pipelines/x/E1/analysis.json"

    def test_write_then_read_json_round_trips(self):
        s3 = h.FakeS3()
        uri = common.write_json(s3, "s3://aux/p/analysis.json", {"a": 1, "b": [1, 2]})
        assert uri == "s3://aux/p/analysis.json"
        assert s3.puts == [("aux", "p/analysis.json")]
        assert common.read_json(s3, uri) == {"a": 1, "b": [1, 2]}

    def test_read_json_rejects_a_non_object(self):
        s3 = h.FakeS3({("aux", "p/list.json"): b"[1, 2]"})
        with pytest.raises(ValueError):
            common.read_json(s3, "s3://aux/p/list.json")


@pytest.mark.unit
class TestExecutionStatus:
    def test_status_file_shape_and_location(self):
        s3 = h.FakeS3()
        uri = common.write_execution_status(
            s3, "s3://abkt/pipelines/p/j/output/E1/results/", common.ERROR_BEDROCK_ACCESS_DENIED,
            "AccessDeniedException: no model access")
        assert uri == "s3://abkt/pipelines/p/j/output/E1/results/execution.status.json"
        body = s3.json_at("abkt", "pipelines/p/j/output/E1/results/execution.status.json")
        assert body == {"status": "FAILED", "error": "BedrockAccessDenied",
                        "cause": "AccessDeniedException: no model access"}

    def test_cause_is_truncated_to_the_limit(self):
        s3 = h.FakeS3()
        common.write_execution_status(s3, "s3://abkt/results/", common.ERROR_BEDROCK_MODEL, "x" * 5000)
        body = s3.json_at("abkt", "results/execution.status.json")
        assert len(body["cause"]) == common.STATUS_CAUSE_MAX_CHARS == 1024


@pytest.mark.unit
class TestGuardrailInterventionLogMarker:
    def test_a_skipped_record_logs_the_fixed_marker_without_the_file_or_the_cause(self):
        s3 = h.FakeS3()
        common.logger.reset_mock()
        common.write_skipped_record(s3, "s3://abkt/results/", common.ERROR_BEDROCK_GUARDRAIL_INTERVENED,
                                    "prompt attack on secret-file.txt")
        assert s3.json_at("abkt", "results/analysis-skipped.json")["status"] == "SKIPPED"
        common.logger.warning.assert_called_once()
        record = common.logger.warning.call_args.kwargs["extra"]
        assert record["event"] == "guardrail_intervention"
        assert record["code"] == "BedrockGuardrailIntervened"
        assert record["step"] == "analysis-skipped.json"
        assert "secret-file" not in json.dumps(record)

    def test_the_embedding_step_is_named_by_its_results_file(self):
        common.logger.reset_mock()
        common.write_skipped_record(h.FakeS3(), "s3://abkt/results/", common.ERROR_BEDROCK_GUARDRAIL_INTERVENED, "x",
                                    filename=common.EMBEDDING_SKIPPED_RESULTS_FILENAME)
        assert common.logger.warning.call_args.kwargs["extra"]["step"] == "embedding-skipped.json"

    def test_the_log_line_carries_the_marker_keys_at_the_top_level(self, monkeypatch):
        """The documented metric filter ``{ $.event = "guardrail_intervention" }`` matches the emitted JSON line."""
        pytest.importorskip("aws_lambda_powertools")
        spec = importlib.util.spec_from_file_location(
            "sysgenai_real_logger", os.path.join(h.LAMBDA_DIR, "customLogging", "logger.py"))
        real = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(real)
        stream = io.StringIO()
        monkeypatch.setattr(common, "logger", real.safeLogger(service="ShapeTest", stream=stream))
        common.write_skipped_record(h.FakeS3(), "s3://abkt/results/", common.ERROR_BEDROCK_GUARDRAIL_INTERVENED,
                                    "prompt attack on secret-file.txt")
        line = json.loads(stream.getvalue().strip().splitlines()[-1])
        assert line["event"] == "guardrail_intervention"
        assert line["code"] == "BedrockGuardrailIntervened"
        assert line["step"] == "analysis-skipped.json"
        assert line["level"] == "WARNING"
        assert not isinstance(line["message"], dict)
        assert "secret-file" not in stream.getvalue()

    def test_other_bedrock_failures_write_no_skipped_record_and_no_marker(self):
        s3 = h.FakeS3()
        common.logger.reset_mock()
        assert not common.is_content_filter_block(common.ERROR_BEDROCK_MODEL)
        common.write_execution_status(s3, "s3://abkt/results/", common.ERROR_BEDROCK_MODEL, "boom")
        common.logger.warning.assert_not_called()


@pytest.mark.unit
class TestBedrockErrorCode:
    @pytest.mark.parametrize("code,message,expected", [
        ("AccessDeniedException", "not authorized", "BedrockAccessDenied"),
        ("ValidationException", "Your account is not authorized to invoke this API operation. "
                                "FTUFormNotFilled", "BedrockAccessDenied"),
        ("ThrottlingException", "Too many requests", "BedrockThrottled"),
        ("ServiceUnavailableException", "", "BedrockThrottled"),
        ("ModelNotReadyException", "", "BedrockThrottled"),
        ("ValidationException", "Input is too long for requested model.", "BedrockModelError"),
        ("ResourceNotFoundException", "Could not resolve the foundation model", "BedrockModelError"),
        ("ModelErrorException", "", "BedrockModelError"),
    ])
    def test_mapping(self, code, message, expected):
        assert common.bedrock_error_code(h.client_error(code, message)) == expected

    def test_a_non_client_error_is_a_model_error(self):
        assert common.bedrock_error_code(RuntimeError("boom")) == "BedrockModelError"


@pytest.mark.unit
class TestCoercions:
    @pytest.mark.parametrize("value,default,expected", [
        (True, False, True), (False, True, False), ("true", False, True), ("False", True, False),
        ("1", False, True), ("0", True, False), (None, True, True), ("maybe", False, False),
    ])
    def test_as_bool(self, value, default, expected):
        assert common.as_bool(value, default) is expected

    def test_as_int(self):
        assert common.as_int(8, 4) == 8
        assert common.as_int("12000", 4) == 12000
        assert common.as_int("lots", 4) == 4
        assert common.as_int(None, 4) == 4


@pytest.mark.unit
class TestAnalysisManifest:
    def test_new_manifest_shape(self):
        sys_file = {"name": "pump.glb", "ext": ".glb", "sizeBytes": 10, "contentType": "model/gltf-binary",
                    "etag": "e", "versionId": "v1"}
        manifest = common.new_analysis_manifest("mesh", "BLENDER", sys_file)
        assert manifest == {
            "schemaVersion": 1, "fileClass": "mesh", "renderBranch": "BLENDER",
            "attributes": {"sys_file": sys_file}, "renderImages": [], "textExcerpt": "",
            "facts": {}, "warnings": [], "renderSkipped": None,
        }
        assert list(manifest) == ["schemaVersion", "fileClass", "renderBranch", "attributes",
                                  "renderImages", "textExcerpt", "facts", "warnings", "renderSkipped"]

    def test_render_skipped_is_recorded(self):
        manifest = common.new_analysis_manifest("cad", "NONE", {}, common.RENDER_SKIPPED_UNSUPPORTED)
        assert manifest["renderSkipped"] == "unsupported"


def _view(file_metadata=None, asset_metadata=None, database_metadata=None, file_attributes=None):
    """A legacy view as to_legacy_vams_view projects it from a v2 envelope: every value a string."""
    return {"VAMS": {
        "assetData": {"assetName": "Gear Pump"},
        "assetMetadata": asset_metadata if asset_metadata is not None else {},
        "fileMetadata": file_metadata if file_metadata is not None else {},
        "fileAttributes": file_attributes if file_attributes is not None else {},
        "databaseMetadata": database_metadata if database_metadata is not None else {},
    }}


@pytest.mark.unit
class TestExistingMetadata:
    def test_constants_match_the_registry(self):
        assert common.EXISTING_METADATA_SCOPES == ("fileMetadata", "assetMetadata", "databaseMetadata",
                                                   "fileAttributes")
        assert common.EXISTING_METADATA_EXCLUDED_PREFIXES == ("ext_", "genai_", "sys_")
        assert common.EXISTING_METADATA_MAX_CHARS == 12000
        assert common.EXISTING_VALUE_MAX_CHARS == 400

    def test_geojson_type_names_match_the_classifier(self):
        """Restated, not imported (this module stays a leaf); the classifier's set is the one the media image's
        text extractor consults too, so the copies must name the same nine types."""
        assert common.GEOJSON_TYPE_NAMES == fc.GEOJSON_ROOT_TYPES
        assert len(common.GEOJSON_TYPE_NAMES) == 9

    def test_an_ordinary_pair_passes_through_unchanged(self):
        # Positive control for every skip/cut rule below: a plain key and value are one line, nothing dropped.
        assert common.existing_metadata_lines(_view(file_metadata={"PART_NO": "GP-100"})) == (
            [("fileMetadata", "PART_NO: GP-100")], 0)

    def test_scopes_contribute_file_then_asset_then_database_then_attributes(self):
        kept, dropped = common.existing_metadata_lines(_view(
            file_metadata={"PART_NO": "GP-100"}, asset_metadata={"PROJECT": "Alpha"},
            database_metadata={"SITE": "Plant 7"}, file_attributes={"SOURCE_SCANNER": "Leica RTC360"}))
        assert kept == [("fileMetadata", "PART_NO: GP-100"), ("assetMetadata", "PROJECT: Alpha"),
                        ("databaseMetadata", "SITE: Plant 7"), ("fileAttributes", "SOURCE_SCANNER: Leica RTC360")]
        assert dropped == 0

    def test_keys_sort_within_a_scope(self):
        kept, _dropped = common.existing_metadata_lines(_view(file_metadata={"b": "2", "a": "3", "A": "1"}))
        assert [line for _scope, line in kept] == ["A: 1", "a: 3", "b: 2"]

    def test_blank_keys_and_blank_or_null_values_are_skipped(self):
        kept, dropped = common.existing_metadata_lines(_view(
            file_metadata={"empty": "", "spaces": "   ", "none": None, "": "no key", "  ": "blank key", "kept": "x"}))
        assert kept == [("fileMetadata", "kept: x")] and dropped == 0

    def test_pipeline_owned_and_system_keys_are_skipped(self):
        """ext_*, genai_* and sys_* are what this pipeline writes; an earlier run's copy is never fed back
        in. A legacy autoGeneratedKeywords row, an AB_* row, a key that merely begins with the letters
        'ext' and a key that carries the pipeline's prefix in another case (Sys_Notes — the prefix match is
        case-sensitive) are existing metadata and stay."""
        kept, dropped = common.existing_metadata_lines(_view(
            file_metadata={"ext_units": "m", "genai_title": "Old title", "autoGeneratedKeywords": "pump", "extra": "kept"},
            asset_metadata={"genai_asset_keywords": "old", "AB_source": "scan", "Sys_Notes": "kept too"},
            file_attributes={"sys_file": '{"name":"pump.glb"}', "SOURCE_SCANNER": "Leica RTC360"}))
        assert [line for _scope, line in kept] == ["autoGeneratedKeywords: pump", "extra: kept", "AB_source: scan",
                                                    "Sys_Notes: kept too", "SOURCE_SCANNER: Leica RTC360"]
        assert dropped == 0  # a skipped key is not a dropped line

    def test_values_are_whitespace_normalised(self):
        assert common.render_existing_value("  two\n lines\t here ") == "two lines here"
        kept, _dropped = common.existing_metadata_lines(_view(file_metadata={"NOTE": "a\n\nb"}))
        assert kept == [("fileMetadata", "NOTE: a b")]

    def test_a_geojson_value_renders_as_its_type_without_coordinates(self):
        assert common.render_existing_value({"type": "Point", "coordinates": [8.54, 47.37]}) == "Point geometry"
        assert common.render_existing_value(
            '{"type": "FeatureCollection", "features": [{"type": "Feature", "geometry": null}]}'
        ) == "FeatureCollection geometry"
        assert common.render_existing_value({"type": "GeometryCollection", "geometries": []}) == "GeometryCollection geometry"
        # A bare type word is not GeoJSON, and an unknown type is not either: both render as their JSON.
        assert common.render_existing_value({"type": "Point"}) == '{"type":"Point"}'
        assert common.render_existing_value({"type": "Pointy", "coordinates": [1, 2]}) == '{"coordinates":[1,2],"type":"Pointy"}'
        # A geometry whose coordinates alone exceed the value limit is still its type, never a cut JSON string.
        ring = ",".join(f"[{8.5 + i / 1000:.3f},{47.3 + i / 1000:.3f}]" for i in range(60))
        long_polygon = '{"type":"Polygon","coordinates":[[' + ring + ']]}'
        assert len(long_polygon) > common.EXISTING_VALUE_MAX_CHARS
        assert common.render_existing_value(long_polygon) == "Polygon geometry"
        assert common.render_existing_value(json.loads(long_polygon)) == "Polygon geometry"
        kept, _dropped = common.existing_metadata_lines(_view(
            file_metadata={"location": '{"type":"Polygon","coordinates":[[[8.5,47.3],[8.6,47.3],[8.6,47.4],[8.5,47.3]]]}'}))
        assert kept == [("fileMetadata", "location: Polygon geometry")]

    def test_a_long_value_is_cut_with_an_ellipsis(self):
        rendered = common.render_existing_value("x" * 1000)
        assert rendered == "x" * 400 + "\u2026" and len(rendered) == common.EXISTING_VALUE_MAX_CHARS + 1
        assert common.render_existing_value("x" * 400) == "x" * 400  # at the limit, untouched

    def test_lines_are_kept_whole_and_everything_after_the_first_drop_goes(self):
        """10 + 10 + 18 > 30: the third line would cross the budget and is dropped; the fourth would fit on its
        own and is dropped anyway — every line after the first drop goes, across scopes too."""
        kept, dropped = common.existing_metadata_lines(_view(
            file_metadata={"a": "x" * 7, "b": "y" * 7, "c": "z" * 15}, asset_metadata={"d": "1"}), max_chars=30)
        assert kept == [("fileMetadata", "a: " + "x" * 7), ("fileMetadata", "b: " + "y" * 7)]
        assert dropped == 2

    def test_a_line_that_exactly_fills_the_budget_is_kept(self):
        """10 + 10 = 20 lands exactly on the budget: the second line is kept; the third is the first drop."""
        kept, dropped = common.existing_metadata_lines(_view(
            file_metadata={"a": "x" * 7, "b": "y" * 7, "c": "z"}), max_chars=20)
        assert kept == [("fileMetadata", "a: " + "x" * 7), ("fileMetadata", "b: " + "y" * 7)]
        assert sum(len(line) for _scope, line in kept) == 20 and dropped == 1

    def test_the_default_budget_is_the_module_constant(self):
        """40 lines of 409 characters (16,360) against 12,000: 29 whole lines (11,861) are kept, the 30th
        would cross the budget, and it, the remaining 10 file lines and the asset line are dropped."""
        notes = {f"NOTE_{i:02d}": "n" * 400 for i in range(40)}
        kept, dropped = common.existing_metadata_lines(_view(file_metadata=notes, asset_metadata={"PROJECT": "Alpha"}))
        assert len(kept) == 29 and dropped == 12
        assert sum(len(line) for _scope, line in kept) == 29 * 409 <= common.EXISTING_METADATA_MAX_CHARS
        assert all(len(line) == 409 for _scope, line in kept)  # whole lines only, never a cut line
        assert ("assetMetadata", "PROJECT: Alpha") not in kept


@pytest.mark.unit
class TestModelSettingsFromTheEnvironment:
    """The deployment's inference settings: an absent setting keeps the previous request (maxTokens 2048, no
    temperature beyond what the deployment sets), a malformed one is its default and says so."""

    @pytest.mark.parametrize("environ, expected", [
        ({}, (2048, None)),
        ({"BEDROCK_MAX_TOKENS": ""}, (2048, None)),
        ({"BEDROCK_MAX_TOKENS": " 4096 "}, (4096, None)),
        ({"BEDROCK_MAX_TOKENS": "256"}, (256, None)),
        ({"BEDROCK_MAX_TOKENS": "8192"}, (8192, None)),
    ])
    def test_max_tokens(self, environ, expected):
        assert common.max_tokens_from_env(environ) == expected

    @pytest.mark.parametrize("raw", ["255", "8193", "2048.5", "many", "-1"])
    def test_max_tokens_out_of_bounds_is_the_default_with_a_warning(self, raw):
        value, warning = common.max_tokens_from_env({"BEDROCK_MAX_TOKENS": raw})
        assert value == 2048 and "BEDROCK_MAX_TOKENS" in warning and repr(raw) in warning

    @pytest.mark.parametrize("environ, expected", [
        ({}, None), ({"BEDROCK_TEMPERATURE": ""}, None), ({"BEDROCK_TEMPERATURE": " "}, None),
        ({"BEDROCK_TEMPERATURE": "0"}, 0.0), ({"BEDROCK_TEMPERATURE": "0.2"}, 0.2), ({"BEDROCK_TEMPERATURE": "1"}, 1.0),
    ])
    def test_temperature(self, environ, expected):
        assert common.temperature_from_env(environ) == (expected, None)

    @pytest.mark.parametrize("raw", ["1.01", "-0.1", "nan", "warm"])
    def test_temperature_out_of_bounds_is_omitted_with_a_warning(self, raw):
        value, warning = common.temperature_from_env({"BEDROCK_TEMPERATURE": raw})
        assert value is None and "BEDROCK_TEMPERATURE" in warning and repr(raw) in warning

    def test_the_inference_config_omits_an_unset_temperature(self):
        assert common.inference_config(2048, None) == {"maxTokens": 2048}
        assert common.inference_config(1024, 0.0) == {"maxTokens": 1024, "temperature": 0.0}

    @pytest.mark.parametrize("raw, expected", [
        (None, True), ("", True), ("true", True), (" TRUE ", True), ("false", False), ("False", False), ("no", True),
    ])
    def test_env_flag(self, raw, expected):
        environ = {} if raw is None else {"ANALYSIS_MODEL_SUPPORTS_IMAGES": raw}
        assert common.env_flag(environ, "ANALYSIS_MODEL_SUPPORTS_IMAGES", True) is expected


@pytest.mark.unit
class TestModelKeyRefusal:
    """A template configuration or override that names a model is refused: the models are deployment
    settings and their IAM grants are scoped to them at synth."""

    def test_every_spelling_at_any_depth_is_found(self):
        config = {
            "modelId": "x", "renderViews": 8,
            "nested": {"bedrockModelId": "y", "items": [{"text_model_id": "z"}, {"keep": 1}]},
            "TEXTMODELID": "w", "classificationVocabulary": {"categories": {}},
        }
        assert common.model_key_paths(config) == [
            "modelId", "nested.bedrockModelId", "nested.items[0].text_model_id", "TEXTMODELID"]

    def test_a_value_naming_a_model_is_not_a_model_key(self):
        # Only keys decide: a vocabulary entry or a field-mapping name that spells a model id is data.
        config = {"fieldMapping": {"title": ["modelId"]}, "notes": "modelId", "model": "family", "models": ["a"]}
        assert common.model_key_paths(config) == []
        assert common.model_key_refusal(config) is None

    @pytest.mark.parametrize("config", [
        # A vocabulary category whose name ends in "Model ID" is operator data, at the top level or in an
        # override.
        {"classificationVocabulary": {"categories": {"Product Model ID": {"description": "x", "subcategories": []}}}},
        {"overrides": [{"classificationVocabulary": {"categories": {"modelId": {"subcategories": ["Model ID"]}}}}]},
        # A field mapping whose entry is named modelId (an unknown field, ignored with a warning) or lists it.
        {"fieldMapping": {"modelId": ["model id"], "title": ["modelId"]}},
    ])
    def test_the_vocabulary_and_the_field_mapping_are_data(self, config):
        assert common.model_key_paths(config) == []
        assert common.model_key_refusal(config) is None

    @pytest.mark.parametrize("config, paths", [
        ({"modelId": "x", "classificationVocabulary": {"categories": {"Product Model ID": {}}}}, ["modelId"]),
        ({"overrides": {"textModelId": "x", "fieldMapping": {"title": ["t"]}}}, ["overrides.textModelId"]),
        ({"classificationVocabularyModelId": "x"}, ["classificationVocabularyModelId"]),
    ])
    def test_a_model_key_beside_the_data_is_still_found(self, config, paths):
        assert common.model_key_paths(config) == paths

    def test_the_refusal_names_the_keys_and_the_deployment_setting(self):
        message = common.model_key_refusal({"modelId": "x", "inner": {"embeddingModelId": "y"}})
        assert "modelId" in message and "inner.embeddingModelId" in message
        assert "app.pipelines.useSystemGenAiMetadata.bedrockModels" in message

    def test_the_shipped_template_names_no_model(self):
        template = h.read_json_file(os.path.join(h.VAMS_SCHEMA_DIR, "templates", "system-genai-metadata-default.json"))
        assert common.model_key_paths(template) == []
