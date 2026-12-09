"""Make the ``vamscli`` package importable for the server and ``vams-mcp setup-remote``.

``vamscli`` is installed into the same environment from the wheel built from ``tools/VamsCLI``. In a
repository checkout without that install, the sibling ``tools/VamsCLI`` directory is used instead.
Anywhere else, or when vamscli is found but a package it needs is not installed, the caller gets an
``ImportError`` whose message gives the install steps.
"""

from __future__ import annotations

import importlib
import sys
from pathlib import Path

VAMSCLI_MISSING = (
    "vams-mcp needs the vamscli package in the same Python environment. Build its wheel from "
    "tools/VamsCLI in the VAMS repository and install that file: pip install build, then "
    "python -m build --wheel tools/VamsCLI, then "
    "pip install tools/VamsCLI/dist/vamscli-<version>-py3-none-any.whl."
)


def ensure_vamscli_importable(*modules: str) -> None:
    """Return when ``vamscli`` and the vamscli ``modules`` the caller uses can be imported, adding the
    sibling ``tools/VamsCLI`` directory to ``sys.path`` when needed; raise ``ImportError`` with the
    install steps otherwise, naming the missing module when one of vamscli's own dependencies is
    absent (the sibling directory found, but its requirements never installed)."""
    try:
        import vamscli  # noqa: F401
    except ImportError:
        # tools/VamsMCP/vams_mcp/vamscli_import.py -> tools/VamsCLI
        candidate = Path(__file__).resolve().parents[2] / "VamsCLI"
        if not (candidate / "vamscli").is_dir():
            raise ImportError(VAMSCLI_MISSING) from None
        sys.path.insert(0, str(candidate))

    for module in modules:
        try:
            importlib.import_module(module)
        except ImportError as exc:
            missing = exc.name or module
            raise ImportError(f"{VAMSCLI_MISSING} Missing module: {missing}.") from None
