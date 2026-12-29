# Copyright 2023 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

from typing import List

from aws_lambda_powertools.utilities.parser import BaseModel


class SecureConfigResponseModel(BaseModel, extra='ignore'):
    """Response model for the runtime secure configuration"""
    featuresEnabled: str = ""
    locationServiceApiUrl: str = ""
    webDeployedUrl: str = ""
    # The Regions a bucket registered at run time may be in, the deployment Region first
    # (app.assetBuckets.runtimeRegistration.regions after it); empty with run-time registration off.
    # The bucket routes still refuse any other Region.
    runtimeBucketRegions: List[str] = []
