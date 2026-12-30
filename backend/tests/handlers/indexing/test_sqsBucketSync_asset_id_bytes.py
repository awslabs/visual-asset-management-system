# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Bucket sync creates no asset whose folder-derived id is longer than 255 bytes in UTF-8 (#2588).

The new-asset-id rule counts characters (up to 255), but an asset id is sent percent-encoded in every API
path and carried in UTF-8 inside DynamoDB keys and the indexer's writes. A 255-character folder name of
3-byte characters made an asset every asset route answered 414 for. Past the byte bound the folder is
skipped like a name the rule refuses: no asset is created and the record still reaches the indexers. Every
ASCII id the rule admits stays within the bound.
"""

from unittest.mock import MagicMock

import pytest

from common.validators import NEW_ASSET_ID_MAX_UTF8_BYTES, new_asset_id_regex
from tests.handlers.indexing.test_sqsBucketSync_asset_id_in_use import (  # noqa: E402,F401
    OUTER, _fresh, _load, _real_create, _record, _restore_module_attrs, _wire_rows,
)

ASCII_255 = "a" * 255
CJK_85 = "\u957f" * 85                    # 255 bytes
CJK_86 = "\u957f" * 86                    # 258 bytes
CJK_251 = "\u957f" * 251 + "-x"           # the issue's folder name, 755 bytes


@pytest.mark.unit
class TestTheBound:
    def test_it_is_255_bytes(self):
        assert NEW_ASSET_ID_MAX_UTF8_BYTES == 255

    @pytest.mark.parametrize("asset_id", [ASCII_255, CJK_85, CJK_86, CJK_251])
    def test_the_character_rule_alone_admits_every_case(self, asset_id):
        # The bound is the only check that tells these apart
        assert new_asset_id_regex.fullmatch(asset_id) is not None


@pytest.mark.unit
class TestCreateNewAsset:
    @pytest.mark.parametrize("asset_id", [ASCII_255, CJK_85], ids=["ascii-255", "cjk-255-bytes"])
    def test_an_id_within_the_bound_is_created(self, asset_id, monkeypatch, _restore_module_attrs):  # noqa: F811
        m = _load()
        _wire_rows(m, [OUTER])
        create_asset = _real_create(m, monkeypatch, _restore_module_attrs)

        assert m.create_new_asset("bucket-1", "default-db", asset_id) == asset_id
        assert create_asset.called

    @pytest.mark.parametrize("asset_id", [CJK_86, CJK_251], ids=["cjk-258-bytes", "cjk-755-bytes"])
    def test_an_id_over_the_bound_is_not_created(self, asset_id, monkeypatch, _restore_module_attrs):  # noqa: F811
        m = _load()
        _wire_rows(m, [OUTER])
        create_asset = _real_create(m, monkeypatch, _restore_module_attrs)
        monkeypatch.setattr(m, "database_asset_id_rows", MagicMock(side_effect=AssertionError("must not read")))
        logger = MagicMock()
        monkeypatch.setattr(m, "logger", logger)

        assert m.create_new_asset("bucket-1", "db1", asset_id) is None
        create_asset.assert_not_called()
        assert "longer than 255 bytes" in logger.warning.call_args.args[0]


@pytest.mark.unit
class TestTheFolderIsSkipped:
    @pytest.mark.parametrize("asset_id", [CJK_86, CJK_251], ids=["cjk-258-bytes", "cjk-755-bytes"])
    def test_its_folder_is_skipped_with_a_warning(self, asset_id, monkeypatch):
        m = _load()
        _wire_rows(m, [OUTER])
        logger = MagicMock()
        monkeypatch.setattr(m, "logger", logger)

        assert m.process_s3_record(_record(f"{asset_id}/seed.txt")) == (
            False, True, f"Asset ID {asset_id} is longer than 255 bytes")
        m.create_new_asset.assert_not_called()
        m.get_or_create_database_for_bucket.assert_not_called()
        assert any("longer than 255 bytes in UTF-8" in c.args[0] for c in logger.warning.call_args_list)
        logger.error.assert_not_called()
        logger.exception.assert_not_called()

    @pytest.mark.parametrize("asset_id", [ASCII_255, CJK_85], ids=["ascii-255", "cjk-255-bytes"])
    def test_control_a_folder_within_the_bound_goes_on_to_create(self, asset_id, monkeypatch):
        m = _load()
        _wire_rows(m, [OUTER])

        m.process_s3_record(_record(f"{asset_id}/seed.txt"))
        assert m.create_new_asset.called
        assert m.create_new_asset.call_args.args[2] == asset_id
