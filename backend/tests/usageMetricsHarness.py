# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Loads the REAL usage metrics modules by path for the usage metrics suites.

The root harness replaces `common`, `models` and `handlers` with mock packages, so a plain import of
these modules would resolve to a mock. Each module is registered under the name the production code
imports it by, so the aggregator and the producer helper see each other and a patch on
`handlers.usageMetrics.usageMetricsAggregator` reaches the one module instance.
"""

import importlib.util
import os
import sys

_BACKEND_SOURCE = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "backend"))
os.environ.setdefault("USAGE_METRICS_STORAGE_TABLE_NAME", "usageMetricsStorageTable")

# (module name, path under backend/backend), in dependency order.
_MODULES = (
    ("models.usageMetrics", "models/usageMetrics.py"),
    ("common.usageMetricsRegistry", "common/usageMetricsRegistry.py"),
    ("common.usageMetrics", "common/usageMetrics.py"),
    ("common.usageMetricsDownloads", "common/usageMetricsDownloads.py"),
    ("common.usageMetricsRead", "common/usageMetricsRead.py"),
    ("models.favorites", "models/favorites.py"),
    ("common.favorites", "common/favorites.py"),
    ("common.favoritesCleanup", "common/favoritesCleanup.py"),
    ("common.usageMetricsIndex", "common/usageMetricsIndex.py"),
    ("common.searchUsage", "common/searchUsage.py"),
    ("common.usageMetricsLifecycle", "common/usageMetricsLifecycle.py"),
    ("handlers.usageMetrics.usageMetricsAggregator", "handlers/usageMetrics/usageMetricsAggregator.py"),
)


def load_common():
    """Register only the producer and reader modules the handlers import (no aggregator, which builds
    AWS clients at import). The root conftest calls this so every handler test that imports a
    download, stream, export, database or file-listing module resolves the real helpers."""
    return load(only=tuple(name for name, _ in _MODULES if not name.startswith("handlers.")))


def load(only=None):
    """Register and return the real modules, keyed by their dotted names."""
    loaded = {}
    for name, relative in _MODULES:
        if only is not None and name not in only:
            continue
        existing = sys.modules.get(name)
        if existing is not None and getattr(existing, "__vams_usage_metrics_real__", False):
            loaded[name] = existing
            continue
        spec = importlib.util.spec_from_file_location(name, os.path.join(_BACKEND_SOURCE, *relative.split("/")))
        module = importlib.util.module_from_spec(spec)
        module.__vams_usage_metrics_real__ = True
        sys.modules[name] = module
        spec.loader.exec_module(module)
        parent_name, _, child = name.rpartition(".")
        parent = sys.modules.get(parent_name)
        if parent is not None:
            setattr(parent, child, module)
        loaded[name] = module
    return loaded
