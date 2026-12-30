# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Apply the hydra-core 1.3.2 ``hydra/core/utils.py`` fix that the SAM 3D Objects image expects.

The SAM 3D Objects repository ships ``patching/hydra``, which downloads a modified ``hydra/core/utils.py``
from a personal fork of hydra at build time. That fork URL now returns 404, so the download is replaced by
this script, which makes the same edits from text held in this repository and checks the file's SHA-256
before and after.

The edits are those of commit 78f00766b5f37672aa7232ebbf01bdd74246bd60 (message "Add missing import."),
which is reachable through the hydra repository at https://github.com/facebookresearch/hydra. They keep the
traceback of an exception raised inside a job and re-raise it as ``JobException`` instead of re-raising the
stored exception object. hydra-core is MIT licensed, Copyright (c) Facebook, Inc. and its affiliates; the
replacement text below is taken from that project.

Run against the installed hydra at build time. Exits non-zero when the installed file is not the hydra-core
1.3.2 file this was derived from, or when the result does not hash to the expected value, so a moved
version fails the image build rather than shipping an unpatched or differently patched hydra.
"""

import hashlib
import sys

# SHA-256 of hydra/core/utils.py in hydra-core 1.3.2 (PyPI wheel), and of the patched file.
ORIGINAL_SHA256 = "bdeb45521f6301af997f1f977ad8a808a7120dfee3938989915498f2c8cc38d8"
PATCHED_SHA256 = "b5799ea99626593e7650cd6ab7e15639e32d495d1a16f71d627811f86a2a6fba"

# Each entry is (exact source text, replacement).
REPLACEMENTS = (
    (
        "from typing import Any, Dict, Optional, Sequence, Union, cast\n",
        "from typing import Any, Dict, Optional, Sequence, Union, cast\nimport traceback\n",
    ),
    (
        "                ret.return_value = e\n",
        "                ret.return_value = traceback.TracebackException(*sys.exc_info())\n",
    ),
    (
        "    FAILED = 2\n\n\n@dataclass\nclass JobReturn:",
        "    FAILED = 2\n\nclass JobException(Exception):\n"
        "    def __init__(self, traceback_exception: traceback.TracebackException) -> None:\n"
        "        super().__init__()\n"
        "        self.traceback_exception = traceback_exception\n"
        "\n"
        "    def __str__(self) -> str:\n"
        '        body = "".join(self.traceback_exception.format())\n'
        '        return f"JobException(\\n{body})\\n"\n'
        "\n@dataclass\nclass JobReturn:",
    ),
    (
        "            raise self._return_value\n",
        "            raise JobException(self._return_value)\n",
    ),
)


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def main(path: str) -> int:
    with open(path, "rb") as handle:
        raw = handle.read()
    digest = _sha256(raw)
    if digest == PATCHED_SHA256:
        print("already applied: hydra/core/utils.py")
        return 0
    if digest != ORIGINAL_SHA256:
        print(
            f"ERROR: {path} has SHA-256 {digest}, expected the hydra-core 1.3.2 file "
            f"{ORIGINAL_SHA256}. The installed hydra changed; re-derive this patch against it.",
            file=sys.stderr,
        )
        return 1

    source = raw.decode("utf-8")
    for old, new in REPLACEMENTS:
        if source.count(old) != 1:
            print(f"ERROR: expected exactly one occurrence of {old!r} in {path}", file=sys.stderr)
            return 1
        source = source.replace(old, new, 1)

    out = source.encode("utf-8")
    if _sha256(out) != PATCHED_SHA256:
        print("ERROR: the patched file does not hash to the expected value; not written", file=sys.stderr)
        return 1
    with open(path, "wb") as handle:
        handle.write(out)
    print("patched: hydra/core/utils.py")
    return 0


if __name__ == "__main__":
    if len(sys.argv) != 2:
        print(f"usage: {sys.argv[0]} <path to hydra/core/utils.py>", file=sys.stderr)
        raise SystemExit(2)
    raise SystemExit(main(sys.argv[1]))
