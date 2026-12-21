# Copyright 2023 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

from typing import Any, Dict, Optional

from aws_lambda_powertools.utilities.parser import BaseModel


class SecureConfigResponseModel(BaseModel, extra='ignore'):
    """Response model for the runtime secure configuration"""
    featuresEnabled: str = ""
    locationServiceApiUrl: str = ""
    webDeployedUrl: str = ""
    # The limits a client of resumable upload sessions follows (batch sizes, caps, request rate). Present
    # only while the UPLOADSESSIONS feature is deployed (#1528).
    uploadSessionLimits: Optional[Dict[str, Any]] = None
