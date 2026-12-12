#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The values of a catalog run that come from its launch context or its rendered template (spec 7.1, SD-14).

A launcher run carries a launch context in its run manifest (core writes it for a system run it started); that
context is validated and is the only source of the run's reason and run id. A run without one was started by hand
and gets the fixed manual reason. The context is validated before any use: the reason must be one the template
declares and the run id must match ``RUN_ID_PATTERN``. A value that fails is refused with ``TemplateValueInvalid``,
whose detail names the field, never the value.
"""

import re
from dataclasses import dataclass
from typing import Any, Optional

from catalogConstants import DEFAULT_REASON, DIRECT_RUN_ID, RUN_ID_PATTERN, TEMPLATE_LAUNCH_REASONS

LAUNCH_CONTEXT_VERSION = 1
# The reason of a run that has no launch context: the one value that asks for no more than the run itself.
MANUAL_REASON = DEFAULT_REASON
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


def read_template_values(s3, input_configuration_s3_location: str,
                         launch_context: Optional[dict] = None) -> TemplateValues:
    """The run's reason and run id.

    A ``launch_context`` that is not ``None`` is the launcher's: core writes it into the run manifest only for a
    system run that the launcher's marked cross-call started as ``SYSTEM_USER``, and the gate validates it here. It
    is the only source of a run's reason and run id.

    A run without a launch context was started by hand (a workflow execute by a user, or another workflow). Its
    template tags are user-editable and its caller never passed the permission of the route that matches a reason,
    so the tags are not read: such a run is always ``MANUAL_REASON`` with ``DIRECT_RUN_ID``. A user cannot start a
    reprocess, or take the run id of a launcher's pending run, through the template. ``s3`` and
    ``input_configuration_s3_location`` stay in the signature for the caller and are not used.
    """
    del s3, input_configuration_s3_location
    if launch_context is not None:
        return _from_launch_context(launch_context)
    return TemplateValues(MANUAL_REASON, DIRECT_RUN_ID)
