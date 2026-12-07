"""The VAMS CLI version a connector feature needs, and the check against the installed one.

Pure Python, standard library only: it is imported by the extension and also run by ``server.py`` with the VAMS
CLI's own interpreter, where it reads the installed version from ``vamscli.version``.

Minimums, from the CLI features each part of the connector uses:

- ``MIN_CLI_VERSION``: the VAMS Connector window. Every command it runs (auth, database, assets, file, workflow,
  pipeline) and every option it passes exists in VAMS CLI 2.6.7 (checked against the v2.6.7 tag), so an older
  CLI is refused and 2.6.7 or later is accepted.
- ``MIN_CLI_VERSION_STORAGE_ADAPTER``: the Content window connection. The adapter builds the CLI's ``APIClient``
  with a bearer token (``APIClient(api_url, bearer_token=...)``), which is new in 2.7.0.
"""
import re

MIN_CLI_VERSION = (2, 6, 7)
MIN_CLI_VERSION_STORAGE_ADAPTER = (2, 7, 0)

# `VamsCLI version X.Y.Z` (what `vamscli --version` prints), or a bare `X.Y.Z` that opens the text (the
# version string read from the CLI's environment). A dotted number elsewhere, such as a wrapper's
# `urllib3 1.26.5`, is not a CLI version.
_VERSION = re.compile(r"(?:\bversion\s+|\A\s*)(\d+)\.(\d+)\.(\d+)", re.IGNORECASE)


def parse_version(text):
    """``(major, minor, patch)`` from text such as ``VamsCLI version 2.7.0`` (a suffix such as ``-rc1`` is ignored)
    or a bare ``2.7.0``, or None when the text holds neither."""
    found = _VERSION.search(text or "")
    return tuple(int(part) for part in found.groups()) if found else None


def format_version(version):
    return ".".join(str(part) for part in version)


def version_problem(installed, minimum, what="This connector"):
    """One sentence for the user when ``installed`` (a tuple, or None when unreadable) is older than ``minimum``;
    None when the version is fine or cannot be read (an unreadable version never blocks)."""
    if installed is None or installed >= minimum:
        return None
    return (f"{what} needs VAMS CLI {format_version(minimum)} or later; {format_version(installed)} is installed. "
            "Upgrade it from the same VAMS release as the connector: "
            "pip install -e <path-to-VAMS>/tools/VamsCLI")
