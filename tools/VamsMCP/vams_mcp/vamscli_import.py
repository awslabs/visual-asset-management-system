"""Make the ``vamscli`` package importable for the server and ``vams-mcp setup-remote``.

``vamscli`` is installed into the same environment from the wheel built from ``tools/VamsCLI``. In a
repository checkout without that install, the sibling ``tools/VamsCLI`` directory is used instead.
Anywhere else, the caller gets an ``ImportError`` whose message gives the install steps.
"""

from __future__ import annotations

import sys
from pathlib import Path

VAMSCLI_MISSING = (
    "vams-mcp needs the vamscli package in the same Python environment. Build its wheel from "
    "tools/VamsCLI in the VAMS repository and install that file: pip install build, then "
    "python -m build --wheel tools/VamsCLI, then "
    "pip install tools/VamsCLI/dist/vamscli-<version>-py3-none-any.whl."
)


def ensure_vamscli_importable() -> None:
    """Return when ``vamscli`` can be imported, adding the sibling ``tools/VamsCLI`` directory to
    ``sys.path`` when needed; raise ``ImportError`` with the install steps otherwise."""
    try:
        import vamscli  # noqa: F401

        return
    except ImportError:
        pass

    # tools/VamsMCP/vams_mcp/vamscli_import.py -> tools/VamsCLI
    candidate = Path(__file__).resolve().parents[2] / "VamsCLI"
    if (candidate / "vamscli").is_dir():
        sys.path.insert(0, str(candidate))
        return

    raise ImportError(VAMSCLI_MISSING)
