# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""
The core Jobs framework: one record contract, one state machine, one kind registry and one set of
routes (``handlers/jobs/jobsService.py``) for long-running operations.

New asynchronous work runs on the core workflow engine or registers a ``JobKind`` here
(``common/jobKinds.py`` core, ``common/addonJobKinds.py`` add-on, ``custom/customJobKinds.py``
fork). A feature does not add its own job table, status vocabulary, cancel route or polling route.
A kind tracks its backend run by the ``backendRef`` it returns from ``launch`` and reads it in
``reconcile``; it never registers a callback in core.

Core code in this package names no add-on and no pipeline.
"""
