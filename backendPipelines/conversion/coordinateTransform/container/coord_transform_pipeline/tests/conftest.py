#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The container reads the Region from AWS_REGION with no fallback; the job definition sets it."""

import os

os.environ.setdefault("AWS_REGION", "us-east-1")
