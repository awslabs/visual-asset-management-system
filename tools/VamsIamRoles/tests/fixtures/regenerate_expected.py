"""Rewrites tests/fixtures/golden/<cell>/expected after an intended change of the plan output.

Run from tools/VamsIamRoles:  python tests/fixtures/regenerate_expected.py
Review the diff of the expected files before committing it: it is the change a customer sees.
"""

from __future__ import annotations

import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1]))

from vams_iam_roles.cli import main  # noqa: E402


def regenerate() -> int:
    for cell in sorted(p for p in (HERE / "golden").iterdir() if p.is_dir()):
        out = cell / "expected" / "plan.json"
        code = main(["plan", str(cell), "--out", str(out)])
        if code != 0:
            return code
        (cell / "expected" / "plan.manifest.json").unlink()  # holds the time of generation: not a golden
    return 0


if __name__ == "__main__":
    sys.exit(regenerate())
