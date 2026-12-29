# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Contract tests binding documentation/VAMS_API.yaml to the bucket registration answers it documents.

A client generated from the YAML with enum checking (the default of the common generators) rejects an
answer that carries a value outside a documented enum, and a strict reader drops a field the schema does
not name. So:

1. The validation `check` enum names every check a run answers (the validation function's checks, the
   `run` check of a run that stopped on an error and the `start` check of one that could not start).
2. The validation `result` enum names pass, fail, warn and notRun (a check that did not run because an
   earlier one failed).
3. The `bucket` schema names every field of the answer model (`BucketModel`), and `bucketDetail` adds
   the validation.
"""

from pathlib import Path

import pytest

from backend.backend.handlers.buckets import bucketService as service
from backend.backend.handlers.buckets import bucketValidation as validation
from backend.backend.models.buckets import BucketDetailModel
from backend.backend.models.databases import BucketModel

yaml = pytest.importorskip("yaml")

SPEC_PATH = Path(__file__).resolve().parents[3] / "documentation" / "VAMS_API.yaml"


@pytest.fixture(scope="module")
def schemas():
    if not SPEC_PATH.is_file():
        pytest.skip(f"OpenAPI spec not found at {SPEC_PATH}")
    with open(SPEC_PATH, encoding="utf-8") as handle:
        return yaml.safe_load(handle)["components"]["schemas"]


def _check_item(schemas):
    return schemas["bucketValidation"]["properties"]["checks"]["items"]["properties"]


@pytest.mark.unit
def test_the_check_enum_names_every_check_a_run_answers(schemas):
    documented = set(_check_item(schemas)["check"]["enum"])
    answered = set(validation.CHECK_ORDER) | {validation.CHECK_RUN, service.VALIDATION_NOT_STARTED_CHECK["check"]}
    assert answered <= documented, (
        "bucketValidation.checks[].check lacks a check a validation run answers; a client generated with "
        f"enum checking rejects that answer: {sorted(answered - documented)}")
    assert documented <= answered, (
        f"bucketValidation.checks[].check names a check no run answers: {sorted(documented - answered)}")


@pytest.mark.unit
def test_the_result_enum_names_a_check_that_did_not_run(schemas):
    documented = _check_item(schemas)["result"]["enum"]
    assert set(documented) == {"pass", "fail", "warn", "notRun"}, documented


@pytest.mark.unit
def test_the_bucket_schema_names_every_answer_field(schemas):
    documented = set(schemas["bucket"]["properties"])
    answered = set(BucketModel.__fields__)
    assert answered <= documented, (
        f"The bucket schema lacks fields every bucket answer carries: {sorted(answered - documented)}")
    created = schemas["bucket"]["properties"]["createdAt"]
    assert created.get("type") == "string" and created.get("nullable") is True, created


@pytest.mark.unit
def test_the_detail_schema_adds_the_validation(schemas):
    detail_fields = set(BucketDetailModel.__fields__) - set(BucketModel.__fields__)
    assert detail_fields == {"validation"}, detail_fields
    parts = schemas["bucketDetail"]["allOf"]
    assert parts[0] == {"$ref": "#/components/schemas/bucket"}
    assert "validation" in parts[1]["properties"]
