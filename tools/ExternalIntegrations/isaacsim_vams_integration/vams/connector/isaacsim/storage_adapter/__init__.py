"""VAMS as an Omniverse Storage provider for the Isaac Sim Content window.

``server.py`` runs as its own process, started by the extension with the VAMS CLI's Python, never inside Kit.
``token_helper.py`` runs the same way, once per sign-in request from the client library. ``naming.py`` and ``cli_version.py`` are
shared, pure Python (``cli_version.py`` holds the minimum VAMS CLI versions; the extension's ``vams_cli_service.py`` and
``content_connection.py`` import it). ``_proto/`` holds Python modules generated from NVIDIA's public Omniverse Storage API
protos (``proto/``, Apache-2.0); see ``proto/README.md``.

The extension's Kit modules import only ``cli_version``; they start the two scripts by path.
"""
