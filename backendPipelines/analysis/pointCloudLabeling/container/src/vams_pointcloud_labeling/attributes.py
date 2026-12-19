# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""File attributes written beside the sidecar, as an ``<file>.attribute.json`` document."""

import json

STATUS_OK = "ok"
STATUS_EMPTY = "empty"


def build_attributes(detections, architecture, weights_sha256, source_version_id, run_at, min_confidence):
    """The attribute document for the source file. Every value is a string; updateType is update.

    ``detections`` is the sidecar's detection list, so the classes and counts use the labels that passed
    the label pattern.
    """
    counts = {}
    for detection in detections:
        counts[detection["label"]] = counts.get(detection["label"], 0) + 1
    ordered = dict(sorted(counts.items()))
    values = [
        ("pcl_detectionCount", str(len(detections))),
        ("pcl_classes", ",".join(ordered)),
        ("pcl_classCounts", json.dumps(ordered, separators=(",", ":"))),
        ("pcl_minConfidence", str(min_confidence)),
        ("pcl_architecture", architecture),
        ("pcl_weightsSha256", weights_sha256 or ""),
        ("pcl_sourceVersionId", source_version_id or ""),
        ("pcl_runAt", run_at),
        ("pcl_status", STATUS_OK if detections else STATUS_EMPTY),
    ]
    return {
        "type": "attribute",
        "updateType": "update",
        "metadata": [{"metadataKey": key, "metadataValue": value} for key, value in values],
    }


def to_json_bytes(document):
    return json.dumps(document, ensure_ascii=True, separators=(",", ":")).encode("utf-8")
