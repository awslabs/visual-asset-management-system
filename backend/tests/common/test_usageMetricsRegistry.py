# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The usage metric registry: naming scheme, internal consistency, and parity with the exported
JSON the CDK constants and the web column list read (`infra/common/usageMetricsRegistry.json`)."""

import json
import re
from pathlib import Path

import pytest

from backend.tests import usageMetricsHarness

registry = usageMetricsHarness.load()["common.usageMetricsRegistry"]

REPO_ROOT = Path(__file__).resolve().parents[3]
EXPORTED = REPO_ROOT / "infra" / "common" / "usageMetricsRegistry.json"
CDK_REGISTRY_TS = REPO_ROOT / "infra" / "common" / "usageMetricsRegistry.ts"

EXPECTED_IDS = ["dl", "dlViewer", "ul", "wf", "fav"]


@pytest.mark.unit
class TestRegistryContent:
    def test_the_registry_lists_the_five_metrics_of_this_feature(self):
        assert [m.metric_id for m in registry.USAGE_METRICS] == EXPECTED_IDS

    def test_attribute_names_follow_the_generic_scheme(self):
        names = registry.all_attribute_names()
        assert names == [
            "dlCount", "dlFileCount", "lastDlAt", "lastDlBy",
            "dlViewerCount", "dlViewerFileCount", "lastDlViewerAt", "lastDlViewerBy",
            "ulCount", "lastUlAt", "lastUlBy",
            "wfCount", "lastWfAt",
            "favCount",
        ]
        assert len(names) == len(set(names))

    def test_search_field_names_follow_the_num_and_date_prefixes(self):
        by_id = {m.metric_id: m for m in registry.USAGE_METRICS}
        assert by_id["dl"].search_count_field == "num_dl_count"
        assert by_id["dlViewer"].search_count_field == "num_dl_viewer_count"
        assert by_id["dlViewer"].search_last_at_field == "date_last_dl_viewer"
        assert by_id["fav"].search_last_at_field is None

    def test_favorites_are_written_by_their_own_api_not_the_queue(self):
        assert [m.metric_id for m in registry.queued_metrics()] == ["dl", "dlViewer", "ul", "wf"]
        assert registry.get_metric("fav").producer == registry.PRODUCER_DIRECT

    def test_only_the_download_metrics_keep_file_rows(self):
        assert [m.metric_id for m in registry.USAGE_METRICS if m.file_rows] == ["dl", "dlViewer"]

    def test_no_metric_has_a_last_actor_without_a_last_time(self):
        for metric in registry.USAGE_METRICS:
            assert metric.has_last_at or not metric.has_last_by

    def test_an_unknown_or_non_string_id_has_no_entry(self):
        assert registry.get_metric("view") is None
        assert registry.get_metric(None) is None
        assert registry.get_metric(5) is None

    def test_metric_ids_are_lower_camel_letters_and_digits(self):
        for metric in registry.USAGE_METRICS:
            assert re.match(r"^[a-z][a-zA-Z0-9]{0,15}$", metric.metric_id)


@pytest.mark.unit
class TestRegistryExportParity:
    def test_the_checked_in_json_is_the_export_of_the_registry(self):
        # Compared as data: the file is kept in the repository's Prettier format, which lays short
        # arrays out on one line.
        assert json.loads(EXPORTED.read_text()) == registry.export_registry(), (
            "infra/common/usageMetricsRegistry.json is out of date; regenerate it from "
            "common.usageMetricsRegistry.export_registry()")

    def test_the_cdk_constants_read_the_exported_json(self):
        source = CDK_REGISTRY_TS.read_text()
        assert 'from "./usageMetricsRegistry.json"' in source

    def test_the_export_covers_every_attribute_the_aggregator_can_write(self):
        exported = json.loads(EXPORTED.read_text())
        attrs = set()
        for entry in exported["metrics"]:
            attrs.add(entry["countAttribute"])
            for extra in entry["extraCounters"]:
                attrs.add(extra["attribute"])
            for key in ("lastAtAttribute", "lastByAttribute"):
                if entry[key]:
                    attrs.add(entry[key])
        assert attrs == set(registry.all_attribute_names())


@pytest.mark.unit
class TestFirstAtAttribute:
    def test_only_uploads_keep_a_first_time(self):
        from common import usageMetricsRegistry as registry
        assert [m.metric_id for m in registry.USAGE_METRICS if m.has_first_at] == ["ul"]
        assert registry.get_metric("ul").first_at_attr == "ulFirstAt"
        assert registry.get_metric("dl").first_at_attr is None

    def test_it_is_not_part_of_the_exported_registry_or_the_counter_list(self):
        from common import usageMetricsRegistry as registry
        assert "ulFirstAt" not in registry.all_attribute_names()
        assert "ulFirstAt" not in json.dumps(registry.export_registry())
