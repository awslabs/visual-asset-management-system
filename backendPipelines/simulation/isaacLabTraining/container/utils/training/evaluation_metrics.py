#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The evaluation run's ``metrics.csv`` when Isaac Lab wrote no TensorBoard events (issue #1316).

``isaaclab play`` writes no TensorBoard events for Isaac Lab's built-in tasks (rsl_rl and rl_games
create no summary writer, skrl sets ``write_interval = 0``), so the TensorBoard export has nothing to
read. The run's ``metrics.csv`` is then a summary of the evaluation that ran: ``metric,value`` rows
naming the task, library, physics engine, environments and the number of steps the playback was asked
for (``steps_requested``, the ``--video_length`` given to play). It records no episode returns and no
measured step count, because the play scripts report neither. A run whose environment writes its own
events still gets the TensorBoard export (steps, wall time and one column per scalar).

Values are written with the ``csv`` module, so a comma, quote or line break in the free-text task name
stays inside its cell. A text value that a spreadsheet would read as a formula (one starting with ``=``,
``+``, ``-``, ``@``, a tab or a carriage return) is written with a leading apostrophe.
"""

import csv
import os

METRICS_FILENAME = "metrics.csv"
SOURCE_RUN_SUMMARY = "run-summary"
# The first characters a spreadsheet application reads as the start of a formula.
_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def _cell(value):
    """``value`` as written to the CSV: text a spreadsheet would evaluate as a formula gets a leading
    apostrophe; numbers and other text are unchanged."""
    if isinstance(value, str) and value.startswith(_FORMULA_PREFIXES):
        return "'" + value
    return value


def evaluation_summary_rows(config) -> list[tuple[str, object]]:
    """``(metric, value)`` rows describing the evaluation ``config`` asked for."""
    return [
        ("source", SOURCE_RUN_SUMMARY),
        ("task", config.task),
        ("rl_library", config.rl_library),
        ("physics", config.physics),
        ("num_envs", config.num_envs),
        ("num_episodes", config.num_episodes),
        ("steps_per_episode", config.steps_per_episode),
        ("steps_requested", config.num_episodes * config.steps_per_episode),
        ("video_recorded", str(bool(config.record_video)).lower()),
        ("note", "Isaac Lab play reports no episode returns or measured step count; this file summarizes "
                 "the evaluation run"),
    ]


def write_evaluation_summary_csv(log_dir: str, config) -> str:
    """Write ``<log_dir>/metrics.csv`` as a ``metric,value`` run summary and return its path."""
    os.makedirs(log_dir, exist_ok=True)
    path = os.path.join(log_dir, METRICS_FILENAME)
    with open(path, "w", newline="") as handle:
        writer = csv.writer(handle, quoting=csv.QUOTE_MINIMAL)
        writer.writerow(["metric", "value"])
        writer.writerows((metric, _cell(value)) for metric, value in evaluation_summary_rows(config))
    return path
