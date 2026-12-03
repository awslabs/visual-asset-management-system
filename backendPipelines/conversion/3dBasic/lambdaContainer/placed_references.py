#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""Companion references of a converted glTF or OBJ model, written with the names the write-back gives
the files (#1722).

The workflow inserts the execution's output path extension immediately before each output file's own
name (``backend/backend/common/workflows/outputPathExtension.py``). With a file-name prefix such as
``/E_`` every file of the export is renamed (``model.gltf`` to ``E_model.gltf``, ``gltf_buffer_0.bin`` to
``E_gltf_buffer_0.bin``), while the exporter wrote the model with the unprefixed names, so a glTF lost its
buffers and images and an OBJ its material library and textures. After the export, and before the upload,
the text files that name companions are rewritten to the placed names:

- ``.gltf``: ``buffers[].uri`` and ``images[].uri``;
- ``.obj``: ``mtllib``;
- ``.mtl``: the ``map_*`` texture statements and ``bump``, ``disp``, ``decal`` and ``refl``.

Only a reference that names a file the export wrote is changed; an embedded ``data:`` URI, an absolute or
remote reference and any other text are left as they are, and so are the binary formats that embed their
data (``.glb``, ``.ply``, ``.stl``, ``.3mf``, ``.dae``, ``.off``). A loose USD output names its files by
their placed paths as its layers are written (``usd_io.placed_reference``) and is not touched here.
Without an extension the files are not read at all.
"""

import json
import os
import posixpath
from urllib.parse import quote, unquote

from usd_io import NO_EXTENSION, apply_output_path_extension, normalize_output_path_extension

# The MTL statements whose last argument is a file; the ones before it are options (``-s 1 1 1``).
MTL_FILE_STATEMENTS = frozenset({"bump", "disp", "decal", "refl"})
MTL_MAP_PREFIX = "map_"
# A companion text file is read whole, so one larger than this is left as it is rather than held in memory.
MAX_REWRITTEN_BYTES = 256 * 1024 * 1024


def placed_name(name, extension):
    """The name a file of the export has after the write-back: ``extension`` inserted before its own name."""
    return apply_output_path_extension(name, extension)


def placed_relative(from_name, to_name, extension):
    """The reference from the file ``from_name`` to ``to_name`` (both relative to the export folder) once
    both are placed, without a leading ``./``."""
    placed_from = placed_name(from_name, extension)
    placed_to = placed_name(to_name, extension)
    relative = posixpath.relpath(placed_to, posixpath.dirname(placed_from) or ".")
    return relative[2:] if relative.startswith("./") else relative


def _is_local(reference):
    """True for a reference that is a relative path in the export (not ``data:``, a URL, absolute or empty)."""
    if not reference or reference.startswith(("/", "\\", "#")) or "\\" in reference:
        return False
    head = reference.split("/", 1)[0]
    return ":" not in head


def _target(owner, reference, names, decode):
    """The export file ``reference`` (as written in ``owner``) names, or None."""
    path = unquote(reference) if decode else reference
    if not _is_local(reference):
        return None
    target = posixpath.normpath(posixpath.join(posixpath.dirname(owner), path))
    return target if target in names else None


def _rewrite_uri(owner, reference, names, extension):
    """``reference`` with the placed name, or ``reference`` itself when it names no export file or the
    placed name reads the same."""
    target = _target(owner, reference, names, decode=True)
    if target is None:
        return reference
    placed = placed_relative(owner, target, extension)
    original = posixpath.normpath(unquote(reference))
    if placed == original:
        return reference
    return "/".join(quote(segment, safe="") if segment not in ("..", ".") else segment
                    for segment in placed.split("/"))


def rewrite_gltf(text, owner, names, extension):
    """The glTF JSON ``text`` with its buffer and image URIs placed; ``text`` unchanged when none names
    an export file. Raises ValueError for a document that is not a JSON object."""
    document = json.loads(text)
    if not isinstance(document, dict):
        raise ValueError(f"{owner} is not a glTF JSON object")
    changed = False
    for section in ("buffers", "images"):
        for entry in document.get(section) or []:
            uri = entry.get("uri") if isinstance(entry, dict) else None
            if isinstance(uri, str):
                placed = _rewrite_uri(owner, uri, names, extension)
                if placed != uri:
                    entry["uri"] = placed
                    changed = True
    return json.dumps(document, separators=(",", ":")) if changed else text


def _rewrite_file_argument(owner, rest, names, extension, per_word=False):
    """``rest`` (what follows an OBJ/MTL keyword) with the file it names placed. The whole remainder is
    tried first, since a name may hold spaces; then the last word, which follows any options of an MTL
    statement; with ``per_word`` (an ``mtllib`` line may list several libraries) each word."""
    stripped = rest.strip()
    if not stripped:
        return rest
    candidates = [stripped]
    words = stripped.split()
    if per_word:
        if _target(owner, stripped, names, decode=False) is None:
            candidates = words
    else:
        candidates.append(words[-1])
    result = rest
    for candidate in dict.fromkeys(candidates):
        target = _target(owner, candidate, names, decode=False)
        if target is None:
            continue
        placed = placed_relative(owner, target, extension)
        if placed != posixpath.normpath(candidate):
            result = result.replace(candidate, placed, 1)
        if not per_word:
            break
    return result


def _split_line(line):
    """(keyword, text before the argument, argument, line ending) of a line with a keyword and an argument."""
    body = line.rstrip("\r\n")
    ending = line[len(body):]
    words = body.split(None, 1)
    if len(words) != 2:
        return None
    start = body.index(words[1], len(words[0]))
    return words[0], body[:start], body[start:], ending


def rewrite_obj(text, owner, names, extension):
    """The OBJ ``text`` with every ``mtllib`` name placed (one or several names on the line)."""
    out = []
    for line in text.splitlines(keepends=True):
        parts = _split_line(line)
        if parts and parts[0] == "mtllib":
            _, head, argument, ending = parts
            line = head + _rewrite_file_argument(owner, argument, names, extension, per_word=True) + ending
        out.append(line)
    return "".join(out)


def rewrite_mtl(text, owner, names, extension):
    """The MTL ``text`` with the file of each texture statement placed."""
    out = []
    for line in text.splitlines(keepends=True):
        parts = _split_line(line)
        if parts and (parts[0].startswith(MTL_MAP_PREFIX) or parts[0] in MTL_FILE_STATEMENTS):
            _, head, argument, ending = parts
            line = head + _rewrite_file_argument(owner, argument, names, extension) + ending
        out.append(line)
    return "".join(out)


_REWRITERS = {".gltf": rewrite_gltf, ".obj": rewrite_obj, ".mtl": rewrite_mtl}


def place_companion_references(export_dir, exported, extension):
    """Rewrite, in place under ``export_dir``, the companion references of the glTF, OBJ and MTL files in
    ``exported`` (names relative to ``export_dir``, forward slashes) to the names the write-back gives the
    files under ``extension``. Returns the names of the files it changed. Without an extension nothing is
    read."""
    if extension is None or normalize_output_path_extension(extension) == NO_EXTENSION:
        return []
    names = set(exported)
    changed = []
    for name in exported:
        rewrite = _REWRITERS.get(os.path.splitext(name)[1].lower())
        if rewrite is None:
            continue
        path = os.path.join(export_dir, *name.split("/"))
        if os.path.getsize(path) > MAX_REWRITTEN_BYTES:
            continue
        with open(path, "rb") as handle:
            raw = handle.read()
        # surrogateescape keeps every byte of a file that is not valid UTF-8 as it was
        text = raw.decode("utf-8", errors="surrogateescape")
        rewritten = rewrite(text, name, names, extension)
        if rewritten != text:
            with open(path, "wb") as handle:
                handle.write(rewritten.encode("utf-8", errors="surrogateescape"))
            changed.append(name)
    return changed
