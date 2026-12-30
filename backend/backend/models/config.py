# Copyright 2023 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

from typing import List

from aws_lambda_powertools.utilities.parser import BaseModel


class SecureConfigAssetCapabilityModel(BaseModel, extra='ignore'):
    """One asset capability the registry offers, with the helper text a client shows. `available` is
    the system-wide answer for this deployment (the capability's feature is deployed and enabled); it
    says nothing about a database or an asset, which the API decides on each write."""
    id: str
    kind: str
    label: str
    description: str
    filesConsidered: List[str] = []
    produces: List[str] = []
    removalEffect: str
    available: bool


class SecureConfigResponseModel(BaseModel, extra='ignore'):
    """Response model for the runtime secure configuration"""
    featuresEnabled: str = ""
    locationServiceApiUrl: str = ""
    webDeployedUrl: str = ""
    # Retired capabilities are omitted; an unavailable one is listed with available=false so a client can
    # label an id already stored on an asset.
    assetCapabilities: List[SecureConfigAssetCapabilityModel] = []

    # The Regions a bucket registered at run time may be in, the deployment Region first
    # (app.assetBuckets.runtimeRegistration.regions after it); empty with run-time registration off.
    # The bucket routes still refuse any other Region.
    runtimeBucketRegions: List[str] = []
