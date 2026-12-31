#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The FoundationFlow vamsSchema bundle: every tag is declared and referenced, its body is typed JSON,
its defaults are values the run options accept, and every template states the licence."""

import json
import os
import re

import pytest

import sceneflow_rules
from conftest import LAMBDA_DIR

pytestmark = pytest.mark.unit

BUNDLE = os.path.join(os.path.dirname(LAMBDA_DIR), "vamsSchema", "foundationflow-v1")
TEMPLATES = sorted(os.listdir(os.path.join(BUNDLE, "templates")))


def load(name):
    with open(os.path.join(BUNDLE, name), encoding="utf-8") as handle:
        return json.load(handle)


def template(name):
    return load(os.path.join("templates", name))


def test_three_templates_and_one_default():
    assert TEMPLATES == ["foundationflow-pair-bundle.json", "foundationflow-pair-files.json",
                         "foundationflow-sequence-bundle.json"]
    assert [t for t in TEMPLATES if template(t)["isDefault"]] == ["foundationflow-pair-bundle.json"]
    trigger = load("workflow.json")["triggers"][0]
    assert trigger["enabled"] is False
    assert trigger["defaultTemplateIds"] == {"GLOBAL:nvidia-foundationflow-v1": "foundationflow-pair-bundle"}


@pytest.mark.parametrize("name", TEMPLATES)
def test_every_tag_is_declared_and_referenced_with_type_driven_quoting(name):
    doc = template(name)
    body = doc["configBody"]
    declared = {tag["tagKey"]: tag for tag in doc["tagSchema"]}
    referenced = set(re.findall(r"\{\{(\w+)\}\}", body))
    assert referenced == set(declared)
    for key, tag in declared.items():
        quoted = f'"{{{{{key}}}}}"' in body
        assert quoted == (tag["type"] in ("string", "enum")), key


@pytest.mark.parametrize("name", TEMPLATES)
def test_the_defaults_fill_a_body_the_run_options_accept(name):
    doc = template(name)
    body = doc["configBody"]
    for tag in doc["tagSchema"]:
        value = tag["default"]
        text = json.dumps(value) if tag["type"] not in ("string", "enum") else str(value)
        body = body.replace("{{" + tag["tagKey"] + "}}", text)
    config = json.loads(body)
    form = sceneflow_rules.input_form_of(config)
    assert form == {"foundationflow-pair-bundle.json": "pairBundle",
                    "foundationflow-pair-files.json": "pairFiles",
                    "foundationflow-sequence-bundle.json": "sequenceBundle"}[name]
    assert sceneflow_rules.parse_options(config) == sceneflow_rules.parse_options({})


@pytest.mark.parametrize("name", TEMPLATES)
def test_the_licence_is_stated(name):
    doc = template(name)
    for text in (doc["description"], doc["inputInstructions"]):
        assert "NVIDIA License" in text and "non-commercial" in text
    assert "DINOv3 License" in doc["inputInstructions"]


def test_the_pipeline_states_the_licence_and_waits_for_its_callback():
    pipeline = load("pipeline.json")
    assert "non-commercial" in pipeline["description"]
    assert pipeline["executionConfig"]["waitForCallback"] == "Enabled"
    assert pipeline["systemConfig"]["requireTemplate"] is True
    assert pipeline["category"] == "WFM"


def test_only_the_five_file_template_takes_several_files():
    assert template("foundationflow-pair-files.json")["overrides"]["inputFileArity"] == "multi"
    for name in ("foundationflow-pair-bundle.json", "foundationflow-sequence-bundle.json"):
        overrides = template(name)["overrides"]
        assert "inputFileArity" not in overrides
        assert overrides["inputFileFilters"]["allow"] == ["*.zip"]
    assert load("workflow.json")["systemConfig"]["inputFileArity"] == "multi"
