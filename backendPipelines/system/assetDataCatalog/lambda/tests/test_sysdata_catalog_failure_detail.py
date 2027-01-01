#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The failure text of a refused .vams-catalog/ folder: the pre-flight counts the foreign items and never names one,
the gate puts the text in the run's outcome, the report step stores it as ``failureDetail`` on the asset record, and
the next run that succeeds removes it."""

import io

import pytest
from moto import mock_aws

from sysdata_catalog_aws import aws_environment
from sysdata_catalog_harness import load_local
from sysdata_catalog_pipeline_driver import BUCKET, ROOT, Pipeline

preflight = load_local("dataCatalogPreflight")

pytestmark = pytest.mark.unit

SCHEMA = (b'{"schemaVersion": 1, "tables": [{"name": "d", "source": "extract", "format": "csv", "location": "d/", '
          b'"match": ["d/*.csv"], "columns": [{"name": "v", "type": "bigint"}]}]}')
PREFIX = "db/asset1/.vams-catalog/"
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


def test_one_foreign_file_is_counted_and_not_named():
    result = preflight.run_preflight(PagedS3(keys_of(["schema.json", "notes.txt"])), "b", ASSET_ROOT, valid)
    assert not result.ok and result.count == 1 and not result.count_is_lower_bound
    text = preflight.describe_conflict(result)
    assert text == ("1 object in the asset's .vams-catalog/ folder is not a catalog file. Remove it; the next run or a "
                    "reprocess recovers the asset.")
    assert "notes" not in text


def test_seven_foreign_items_are_counted_and_none_is_named():
    names = [f"f{n}.txt" for n in range(6)] + ["sub/x.txt"]
    result = preflight.run_preflight(PagedS3(keys_of(["schema.json"] + names)), "b", ASSET_ROOT, valid)
    assert result.count == 7 and not result.count_is_lower_bound
    text = preflight.describe_conflict(result)
    assert text.startswith("7 objects in the asset's .vams-catalog/ folder are not catalog files.")
    assert "f0" not in text and "sub" not in text and "x.txt" not in text


def test_the_count_goes_over_page_boundaries_and_is_bounded():
    names = [f"f{n:04d}.txt" for n in range(40)]
    result = preflight.run_preflight(PagedS3(keys_of(names), page=7), "b", ASSET_ROOT, valid)
    assert result.count == 40 and not result.count_is_lower_bound
    many = [f"g{n:05d}.txt" for n in range(500)]
    s3 = PagedS3(keys_of(many), page=10)
    bounded = preflight.run_preflight(s3, "b", ASSET_ROOT, valid)
    assert bounded.count_is_lower_bound and s3.calls <= preflight.CONFLICT_COUNT_PAGES + 2
    assert preflight.describe_conflict(bounded).startswith(f"At least {bounded.count} objects")


def test_a_hostile_name_never_appears_in_the_failure_text():
    # Regression: the text used to list up to five object names (shown as plain text), so a name chosen by whoever
    # can write to the folder reached the stored detail, the status API and every client. Now only a count is kept.
    hostile = "<img onerror=alert(1)>\x1b[31m\u202eevil" + "x" * 300 + ".txt"
    result = preflight.run_preflight(PagedS3(keys_of([hostile, "other-secret-name.bin"])), "b", ASSET_ROOT, valid)
    text = preflight.describe_conflict(result)
    assert text.startswith("2 objects in the asset's .vams-catalog/ folder are not catalog files.")
    for fragment in ("<img", "onerror", "evil", "xxx", "other-secret", "\x1b", "\u202e", ".txt", ".bin"):
        assert fragment not in text
    assert hostile not in repr(result) and "other-secret-name" not in repr(result)
    assert len(text) < 200


def test_an_invalid_schema_and_a_tables_folder_have_their_own_text():
    bad = preflight.run_preflight(PagedS3(keys_of(["schema.json"])), "b", ASSET_ROOT, lambda _d: False)
    assert ".vams-catalog/schema.json is not a valid schema" in preflight.describe_conflict(bad)
    tables = preflight.run_preflight(PagedS3(keys_of(["tables/t/part-0.parquet"])), "b", ASSET_ROOT, valid)
    assert ".vams-catalog/tables/ folder holds files" in preflight.describe_conflict(tables)


def test_a_clean_folder_passes_and_names_nothing():
    result = preflight.run_preflight(PagedS3(keys_of(["schema.json", "tables/"])), "b", ASSET_ROOT, valid)
    assert result.ok and preflight.describe_conflict(result) is None


@pytest.fixture()
def pipeline(monkeypatch):
    aws_environment(monkeypatch)
    with mock_aws():
        yield Pipeline()


def test_the_run_stores_the_text_and_the_next_good_run_removes_it(pipeline):
    pipeline.raw.put_object(Bucket=BUCKET, Key=ROOT + ".vams-catalog/schema.json", Body=SCHEMA)
    pipeline.put("/d/1.csv", b"v\n1\n")
    versions = []
    for name in ["a.txt", "b.txt", "c.txt", "d.txt", "e.txt", "f.txt", "g.txt"]:
        versions.append((name, pipeline.raw.put_object(Bucket=BUCKET, Key=ROOT + ".vams-catalog/" + name,
                                                       Body=b"x")["VersionId"]))
    state = pipeline.run("exec-1", report=True)
    assert state["outcome"]["error"] == "DataCatalogFolderConflict"
    record = pipeline.record()
    assert record["failureReason"] == "DataCatalogFolderConflict"
    assert record["failureDetail"] == state["outcome"]["cause"]
    assert record["failureDetail"].startswith("7 objects in the asset's .vams-catalog/ folder are not catalog files.")
    assert not any(f"{name}" in record["failureDetail"] for name, _version in versions)
    for name, version in versions:
        pipeline.raw.delete_object(Bucket=BUCKET, Key=ROOT + ".vams-catalog/" + name, VersionId=version)
    good = pipeline.run("exec-2", report=True)
    assert good["commit"]["outcome"] == "committed"
    record = pipeline.record()
    assert "failureReason" not in record and "failureDetail" not in record


def test_a_later_failure_with_another_code_drops_the_old_text(pipeline):
    import catalogState  # the pipeline's own module, as loaded by the driver
    pipeline.raw.put_object(Bucket=BUCKET, Key=ROOT + ".vams-catalog/schema.json", Body=SCHEMA)
    pipeline.put("/d/1.csv", b"v\n1\n")
    pipeline.run("exec-1")
    table = pipeline.states
    assert catalogState.set_failure_reason(table, "db1", "a1", "DataCatalogFolderConflict", detail="holds catalog/x")
    assert table.get_item(Key={"databaseId:assetId": "db1:a1", "recordKey": "ASSET"})["Item"]["failureDetail"]
    assert catalogState.set_failure_reason(table, "db1", "a1", "DataCatalogCommitFailed")
    record = table.get_item(Key={"databaseId:assetId": "db1:a1", "recordKey": "ASSET"})["Item"]
    assert record["failureReason"] == "DataCatalogCommitFailed" and "failureDetail" not in record


def test_the_ros2_output_folder_is_neither_named_nor_counted():
    names = ["schema.json", "ros2/run1/out.json", "a.txt", "b.txt"]
    result = preflight.run_preflight(PagedS3(keys_of(names)), "b", ASSET_ROOT, valid)
    # The two foreign files are counted (never named); the ROS 2 job folder is neither.
    assert not result.ok and result.key is None
    assert result.count == 2 and not result.count_is_lower_bound
    text = preflight.describe_conflict(result)
    assert "2 objects" in text and "ros2" not in text and "a.txt" not in text
    assert preflight.run_preflight(PagedS3(keys_of(["schema.json", "ros2/run1/out.json"])), "b", ASSET_ROOT, valid).ok
