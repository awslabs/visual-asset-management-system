# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The warning for a location value that cannot be read names the document and the value's shape."""

from unittest.mock import MagicMock

import pytest

from backend.backend.common.indexing import geoLocation as geo


def _text(log):
    call = log.warning.call_args
    return call.args[0] % call.args[1:]


@pytest.mark.unit
def test_warning_names_document_exception_type_and_value_shape(monkeypatch):
    def boom(_value):
        raise KeyError("geometry")

    monkeypatch.setattr(geo, "_normalize_geojson_geometry", boom)
    log = MagicMock()
    monkeypatch.setattr(geo, "logger", log)
    assert geo.build_geo_location({"location": {"type": "Feature", "a": 1}}, "db1/asset-1") is None

    text = _text(log)
    assert "db1/asset-1" in text and "KeyError" in text and "type='Feature'" in text and "keys=2" in text


@pytest.mark.unit
def test_long_string_value_is_cut_in_the_warning(monkeypatch):
    def boom(_value):
        raise ValueError("bad")

    monkeypatch.setattr(geo, "_point_from_location_string", boom)
    log = MagicMock()
    monkeypatch.setattr(geo, "logger", log)
    assert geo.build_geo_location({"location": "x" * 5000}) is None

    text = _text(log)
    assert "len=5000" in text and "x" * 100 not in text


@pytest.mark.unit
def test_other_exception_classes_still_propagate(monkeypatch):
    def boom(_value):
        raise OSError("not a location problem")

    monkeypatch.setattr(geo, "_normalize_geojson_geometry", boom)
    with pytest.raises(OSError):
        geo.build_geo_location({"location": {"type": "Point", "coordinates": [1, 2]}})
