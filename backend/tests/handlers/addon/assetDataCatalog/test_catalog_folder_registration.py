# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The Asset Data Catalog's folder name is registered in the backend add-on lane and every runtime copy agrees.

The catalog writes each asset's catalog under `.vams-catalog/`. The name is a system-owned folder
(`common/systemFolders.py`, #3336): core refuses it in every user write path at any depth, and the catalog's IAM
grants name only it. The backend lane, the pipeline lambdas, the infra add-on lane file and the web add-on copy
must name the same folder; a copy that is not on this branch yet is skipped.
"""

import os
import re
import sys

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "..", "..", ".."))
NAME = ".vams-catalog"


def test_the_backend_add_on_lane_registers_the_folder_and_the_schema_path():
    lane = sys.modules["common.addonConstants"]
    assert NAME in lane.ADDON_SYSTEM_OWNED_FOLDERS
    assert "/" + NAME + "/schema.json" in lane.ADDON_SYSTEM_OWNED_USER_PATHS


def test_the_merged_lists_hold_the_catalog_entries():
    sf = sys.modules["common.systemFolders"]
    assert NAME in sf.SYSTEM_OWNED_FOLDERS
    assert "/" + NAME + "/schema.json" in sf.SYSTEM_OWNED_USER_PATHS
    assert sf.system_owned_key_refusal("a1/data/" + NAME + "/x", "a1/") == sf.SYSTEM_OWNED_FOLDER_REFUSAL
    assert sf.system_owned_key_refusal("a1/" + NAME + "/schema.json", "a1/", allow_user_paths=True) is None
    # The old name is an ordinary folder.
    assert sf.system_owned_key_refusal("a1/catalog/x.csv", "a1/") is None


def test_every_runtime_copy_of_the_name_matches():
    sources = [
        ("backendPipelines/system/assetDataCatalog/lambda/catalogLayout.py", r'CATALOG_FOLDER\s*=\s*"([^"]+)/"'),
        ("backend/backend/handlers/addon/assetDataCatalog/assetDataCatalogService.py",
         r'CATALOG_FOLDER_NAME\s*=\s*"([^"]+)"'),
        ("infra/common/addonSystemFolders.ts", r'CATALOG_FOLDER_NAME\s*=\s*"([^"]+)"'),
        ("web/src/addons/assetDataCatalog/constants.ts", r'CATALOG_FOLDER_NAME\s*=\s*"([^"]+)"'),
    ]
    for rel, pattern in sources:
        path = os.path.join(REPO, rel)
        if not os.path.exists(path):
            continue
        found = re.search(pattern, open(path, encoding="utf-8").read())
        if found:
            assert found.group(1) == NAME, rel
