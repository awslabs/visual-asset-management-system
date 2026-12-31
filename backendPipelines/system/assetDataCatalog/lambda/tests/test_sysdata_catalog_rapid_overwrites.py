#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""Review Focus 4: rapid overwrites. Twenty versions of one file, one single-file run pinned to each, committed in a
seeded shuffled order: only the latest version is catalogued, and every other run counts its item superseded and
changes nothing a reader sees."""

import io
import random

import pyarrow.parquet as pq
import pytest
from moto import mock_aws

from sysdata_catalog_aws import aws_environment
from sysdata_catalog_pipeline_driver import BUCKET, ROOT, Pipeline

pytestmark = pytest.mark.unit


@pytest.fixture()
def pipeline(monkeypatch):
    aws_environment(monkeypatch)
    with mock_aws():
        yield Pipeline()


def committed_parts(pipeline):
    row = pipeline.states.get_item(Key={"databaseId:assetId": "db1:a1", "recordKey": "TABLE#a"},
                                   ConsistentRead=True).get("Item")
    if row is None:
        return None, []
    return row["location"], [o["Key"] for o in pipeline.latest(ROOT + row["location"])]


def part_versions(pipeline, keys):
    found = set()
    for key in keys:
        table = pq.read_table(io.BytesIO(pipeline.raw.get_object(Bucket=BUCKET, Key=key)["Body"].read()))
        found |= set(table.column("version_id").to_pylist())
    return found


SCHEMA = (b'{"schemaVersion": 1, "tables": [{"name": "a", "source": "extract", "format": "csv", "location": "bag/", '
          b'"match": ["bag/*.csv"], "columns": [{"name": "t", "type": "bigint"}, {"name": "v", "type": "bigint"}]}]}')


def test_only_the_latest_version_is_catalogued(pipeline):
    pipeline.raw.put_object(Bucket=BUCKET, Key=ROOT + ".vams-catalog/schema.json", Body=SCHEMA)
    versions = [pipeline.put("/bag/a.csv", f"t,v\n{n},{n}\n".encode()) for n in range(1, 21)]
    states = []
    for number, version in enumerate(versions, start=1):
        state = pipeline.gate_and_resolve(f"exec-{number:02d}", relative_key="/bag/a.csv", version=version)
        assert "outcome" not in state, state.get("outcome")
        pipeline.map(state)
        states.append((version, state))
    random.Random(2530).shuffle(states)
    latest = versions[-1]
    for version, state in states:
        before_location, before_parts = committed_parts(pipeline)
        result = pipeline.commit(state)
        assert "outcome" not in result, result.get("outcome")
        if version != latest:
            assert result["commit"]["counts"]["skippedSuperseded"] == 1
            after_location, after_parts = committed_parts(pipeline)
            assert (after_location, after_parts) == (before_location, before_parts)
    current = [r for r in pipeline.rows("FILE#") if r.get("state", "current") == "current"]
    assert [r["versionId"] for r in current] == [latest]
    location, parts = committed_parts(pipeline)
    assert parts and part_versions(pipeline, parts) == {latest}
    assert pipeline.record().get("openRuns") == []
