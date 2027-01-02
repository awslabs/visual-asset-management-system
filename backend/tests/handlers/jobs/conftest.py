# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Harness for the core Jobs framework tests.

The root harness replaces ``sys.modules['common']`` with a mock module that is not a package, so the
real ``common.jobs`` package and its lane files are registered here by path (the approach of
``tests/handlers/audit/conftest.py``). The tests then import ``common.jobs.*`` exactly as the handler
does, so there is one module object per name.
"""

import importlib.util
import os
import sys

_SOURCE = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "..", "backend"))


def _register(name, relative, package=False):
    if name in sys.modules and getattr(sys.modules[name], "__file__", None):
        return
    path = os.path.join(_SOURCE, *relative)
    if package:
        directory = os.path.dirname(path)
        spec = importlib.util.spec_from_file_location(
            name, path, submodule_search_locations=[directory])
    else:
        spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)


_register("common.addonFeatures", ("common", "addonFeatures.py"))
_register("common.boundedCall", ("common", "boundedCall.py"))
_register("common.jobKinds", ("common", "jobKinds.py"))
_register("common.jobs", ("common", "jobs", "__init__.py"), package=True)
if "common" in sys.modules:
    setattr(sys.modules["common"], "jobs", sys.modules["common.jobs"])
# The add-on lane imports the Asset Data Catalog kinds and their params models; the root harness mocks
# ``handlers`` and ``models`` as non-packages, so both modules are registered by path too.
_register("common.jobs.states", ("common", "jobs", "states.py"))
_register("common.jobs.kinds", ("common", "jobs", "kinds.py"))
_register("models.addon.assetDataCatalogRos2", ("models", "addon", "assetDataCatalogRos2.py"))
_register("handlers.addon.assetDataCatalog.dataCatalogJobKinds",
          ("handlers", "addon", "assetDataCatalog", "dataCatalogJobKinds.py"))
_register("handlers.addon.assetDataCatalog.dataCatalogQueryJobKind",
          ("handlers", "addon", "assetDataCatalog", "dataCatalogQueryJobKind.py"))
_register("common.addonJobKinds", ("common", "addonJobKinds.py"))
