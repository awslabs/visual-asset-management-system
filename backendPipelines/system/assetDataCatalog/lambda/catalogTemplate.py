#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The values of a catalog run that come from its launch context or its rendered template (spec 7.1, SD-14).

A launcher run carries a launch context in its run manifest (core writes it for a system run it started); that
context is used and no configuration object is read. A direct run has no context and reads the template's rendered
configuration. Both are untrusted input and are validated before any use: the reason must be one the template
declares and the run id must match ``RUN_ID_PATTERN``. A value that fails is refused with ``TemplateValueInvalid``,
whose detail names the field, never the value.
"""

import json
import os
import re
from dataclasses import dataclass
from typing import Any, Dict, Optional

import jsonschema

import manifestHelper
from catalogConstants import DEFAULT_REASON, DIRECT_RUN_ID, RUN_ID_PATTERN, TEMPLATE_LAUNCH_REASONS

SCHEMA_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "schema", "catalog-template-v1.json")
LAUNCH_CONTEXT_VERSION = 1
_RUN_ID = re.compile(RUN_ID_PATTERN)


class TemplateValueInvalid(Exception):
    """A template or launch-context value is not valid. ``detail`` names the field, never the value."""

    def __init__(self, detail: str):
        super().__init__(detail)
        self.detail = detail


@dataclass(frozen=True)
class TemplateValues:
    reason: str
    run_id: str


def _run_id(value: Any) -> str:
    if not isinstance(value, str) or (value != "" and not _RUN_ID.fullmatch(value)):
        raise TemplateValueInvalid("runId is not valid")
    return value or DIRECT_RUN_ID


def _from_launch_context(context: Any) -> TemplateValues:
    if not isinstance(context, dict):
        raise TemplateValueInvalid("the launch context is not an object")
    version = context.get("v")
    if version != LAUNCH_CONTEXT_VERSION or isinstance(version, bool):
        raise TemplateValueInvalid("the launch context version is not supported")
    reason = context.get("reason")
    if not isinstance(reason, str) or reason not in TEMPLATE_LAUNCH_REASONS or reason == DEFAULT_REASON:
        raise TemplateValueInvalid("reason is not valid")
    if "runId" not in context:
        raise TemplateValueInvalid("runId is not valid")
    run_id = _run_id(context["runId"])
    chunk = context.get("chunk", 0)
    if isinstance(chunk, bool) or not isinstance(chunk, int) or chunk < 0:
        raise TemplateValueInvalid("chunk is not valid")
    return TemplateValues(reason, run_id)


def _load_schema() -> Dict[str, Any]:
    with open(SCHEMA_PATH, encoding="utf-8") as handle:
        return json.load(handle)


def _from_template(s3, input_configuration_s3_location: str) -> TemplateValues:
    try:
        configuration = manifestHelper.fetch_input_configuration(s3, input_configuration_s3_location)
    except manifestHelper.InputConfigurationError:
        raise TemplateValueInvalid("the configuration is not a JSON object") from None
    if not configuration:
        raise TemplateValueInvalid("the configuration is empty")
    try:
        jsonschema.validate(configuration, _load_schema())
    except jsonschema.ValidationError:
        raise TemplateValueInvalid("the configuration does not match the template schema") from None
    return TemplateValues(configuration["reason"], _run_id(configuration["runId"]))


def read_template_values(s3, input_configuration_s3_location: str,
                         launch_context: Optional[dict] = None) -> TemplateValues:
    """The run's reason and run id. A ``launch_context`` that is not ``None`` (a launcher run) is used instead of
    the template configuration, and no object is read. ``None`` (a direct run) reads the rendered configuration.
    In both an empty ``runId`` becomes ``DIRECT_RUN_ID``."""
    if launch_context is not None:
        return _from_launch_context(launch_context)
    return _from_template(s3, input_configuration_s3_location)
