# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The failure text of a refused catalog folder (``describe_conflict``) and the foreign-item counting, run against the
backend's own copy of the pre-flight (the asset sync uses it; the pipeline's copy has the same tests)."""

import io

import pytest

from backend.backend.handlers.addon.assetDataCatalog import dataCatalogPreflight as preflight

pytestmark = pytest.mark.unit

SCHEMA = (b'{"schemaVersion": 1, "tables": [{"name": "d", "source": "extract", "format": "csv", "location": "d/", '
          b'"match": ["d/*.csv"], "columns": [{"name": "v", "type": "bigint"}]}]}')
PREFIX = "db/asset1/catalog/"
ASSET_ROOT = "db/asset1/"


class PagedS3:
    """A listing that pages like S3 (the page size is the call's ``MaxKeys``, or ``page`` when smaller)."""

    def __init__(self, keys, page=1000):
        self.keys, self.page, self.calls = sorted(keys), page, 0

    def list_objects_v2(self, **kwargs):
        self.calls += 1
        prefix, start = kwargs["Prefix"], int(kwargs.get("ContinuationToken") or 0)
        children, seen = [], set()
        for key in self.keys:
            if not key.startswith(prefix):
                continue
            relative = key[len(prefix):]
            if kwargs.get("Delimiter") and "/" in relative:
                folder = prefix + relative.split("/", 1)[0] + "/"
                if folder in seen:
                    continue
                seen.add(folder)
                children.append(("prefix", folder))
            else:
                children.append(("key", key))
        window = children[start:start + self.page]
        more = start + self.page < len(children)
        page = {"Contents": [{"Key": v} for kind, v in window if kind == "key"],
                "CommonPrefixes": [{"Prefix": v} for kind, v in window if kind == "prefix"], "IsTruncated": more}
        if more:
            page["NextContinuationToken"] = str(start + self.page)
        return page

    def get_object(self, **kwargs):
        return {"Body": io.BytesIO(SCHEMA)}


def valid(_data):
    return True


def keys_of(names):
    return [PREFIX + name for name in names]


def test_one_foreign_file_is_named_alone():
    result = preflight.run_preflight(PagedS3(keys_of(["schema.json", "notes.txt"])), "b", ASSET_ROOT, valid)
    assert not result.ok and result.keys == ("notes.txt",) and result.more == 0
    assert preflight.describe_conflict(result) == (
        "The asset's catalog/ folder holds catalog/notes.txt, which the catalog does not own. Remove it; the next "
        "run or a reprocess recovers the asset.")


def test_seven_foreign_items_list_five_and_count_two():
    names = [f"f{n}.txt" for n in range(6)] + ["sub/x.txt"]
    result = preflight.run_preflight(PagedS3(keys_of(["schema.json"] + names)), "b", ASSET_ROOT, valid)
    assert len(result.keys) == 5 and result.more == 2 and not result.more_is_lower_bound
    text = preflight.describe_conflict(result)
    assert text.count("catalog/") == 6  # five names and the folder word itself
    assert "and 2 more" in text and "these items" in text


def test_the_count_goes_over_page_boundaries_and_is_bounded():
    names = [f"f{n:04d}.txt" for n in range(40)]
    result = preflight.run_preflight(PagedS3(keys_of(names), page=7), "b", ASSET_ROOT, valid)
    assert len(result.keys) == 5 and result.more == 35 and not result.more_is_lower_bound
    many = [f"g{n:05d}.txt" for n in range(500)]
    s3 = PagedS3(keys_of(many), page=10)
    bounded = preflight.run_preflight(s3, "b", ASSET_ROOT, valid)
    assert bounded.more_is_lower_bound and s3.calls <= preflight.CONFLICT_COUNT_PAGES + 2
    assert "and at least " in preflight.describe_conflict(bounded)


def test_hostile_names_are_plain_short_text():
    hostile = "<img onerror=alert(1)>\x1b[31m\u202eevil" + "x" * 300 + ".txt"
    result = preflight.run_preflight(PagedS3(keys_of([hostile])), "b", ASSET_ROOT, valid)
    text = preflight.describe_conflict(result)
    assert "\x1b" not in text and "\u202e" not in text and "..." in text
    assert len(text) < 400
    assert "<img onerror=alert(1)>" in text  # shown as text; the clients never treat it as markup


def test_an_invalid_schema_and_a_tables_folder_have_their_own_text():
    bad = preflight.run_preflight(PagedS3(keys_of(["schema.json"])), "b", ASSET_ROOT, lambda _d: False)
    assert "catalog/schema.json is not a valid schema" in preflight.describe_conflict(bad)
    tables = preflight.run_preflight(PagedS3(keys_of(["tables/t/part-0.parquet"])), "b", ASSET_ROOT, valid)
    assert "catalog/tables/ folder holds files" in preflight.describe_conflict(tables)


def test_a_clean_folder_passes_and_names_nothing():
    result = preflight.run_preflight(PagedS3(keys_of(["schema.json", "tables/"])), "b", ASSET_ROOT, valid)
    assert result.ok and preflight.describe_conflict(result) is None
