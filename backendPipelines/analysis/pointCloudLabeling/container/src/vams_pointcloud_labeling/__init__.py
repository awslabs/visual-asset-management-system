# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""VAMS entry point for the point cloud labeling pipeline.

The package imports the upstream detector as a library, supplies its own detection backend, and
writes the VAMS detections sidecar and file attributes. It is started as
``python -m vams_pointcloud_labeling <definition>``.
"""

PRODUCER_NAME = "vams-point-cloud-labeling"
PRODUCER_VERSION = "2.8.0"
UPSTREAM_REPO = "aws-samples/sample-point-cloud-object-detection-on-aws"
UPSTREAM_COMMIT = "7bb113336d5d25931524100ef669dade11f99f53"
