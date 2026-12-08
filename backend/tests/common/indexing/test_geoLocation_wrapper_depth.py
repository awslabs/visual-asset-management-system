# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Feature / FeatureCollection wrapper levels are unwrapped to a bound, and one unreadable
location value leaves that document without a location instead of raising.

The module is loaded through its `backend.backend.*` path: `tests/conftest.py` replaces
`common.indexing.geoLocation` in sys.modules with a stub.
"""

import pytest

from backend.backend.common.indexing import geoLocation as geo

POINT = {"type": "Point", "coordinates": [10.0, 20.0]}


def _wrap(levels, kind="Feature"):
    value = POINT
    for _ in range(levels):
        value = {"type": "Feature", "geometry": value} if kind == "Feature" else \
            {"type": "FeatureCollection", "features": [value]}
    return value


@pytest.mark.unit
@pytest.mark.parametrize("kind", ["Feature", "FeatureCollection"])
def test_deeply_wrapped_location_is_skipped(kind):
    assert geo.build_geo_location({"location": _wrap(5000, kind)}) is None


@pytest.mark.unit
@pytest.mark.parametrize("kind", ["Feature", "FeatureCollection"])
def test_shallow_wrapped_location_is_read(kind):
    assert geo.build_geo_location({"location": _wrap(3, kind)}) == POINT


@pytest.mark.unit
def test_unreadable_value_returns_none_and_next_call_works(monkeypatch):
    def boom(_value):
        raise RecursionError("maximum recursion depth exceeded")

    monkeypatch.setattr(geo, "_normalize_geojson_geometry", boom)
    assert geo.build_geo_location({"location": POINT}) is None
    monkeypatch.undo()
    assert geo.build_geo_location({"location": POINT}) == POINT
