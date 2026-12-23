# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Entry point of the native CAD target (``batch-cad``) of the 3D Basic Conversion image.

The Dockerfile's ``batch-cad`` stage runs this file as its ENTRYPOINT. It is ``batch_entry.main`` (the
AWS Batch task hardening, the stop-signal handling, the task-memory and task-token checks, the attempt
deadline, the one-line errors and the exit statuses, all documented there) with the native CAD worker in
place of the mesh conversion. The lambda and standard batch targets never start this file.
"""

import sys

import batch_entry
import native_cad


def main(environ=None, implementation=None):
    return batch_entry.main(environ, implementation or native_cad.Implementation())


if __name__ == "__main__":
    sys.exit(main())
