#!/usr/bin/env python3
# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Development-time generator of the ROS 2 message definitions the Asset Data Catalog pipeline ships
(``lambda/ros2Definitions/<distro>.json``). It is not part of the image and runs on a developer machine.

For each distro it reads the pinned commits of the public ROS 2 interface repositories listed in
``lambda/ros2Definitions/sources.json``, checks each repository's licence against ``ALLOWED_LICENSES`` (it stops
when one is not Apache-2.0 or BSD-3-Clause), and writes for every message type of the listed packages one flattened,
dependency-closed definition text in the MCAP ``ros2msg`` form (the root text, then ``MSG: <package>/<Type>``
sections after an ``=`` line). Comments and blank lines are dropped; field and constant lines are kept as written.

Usage:
  generateRos2Definitions.py                  regenerate from the pinned commits (clones with git, needs network)
  generateRos2Definitions.py --update-pins    resolve the branch heads of every distro and rewrite the pins first
  generateRos2Definitions.py --from-dir DIR   read already-cloned repositories ``DIR/<distro>/<repo>`` (offline)
  generateRos2Definitions.py --check          regenerate to a temporary directory and compare with the committed
                                              files; exit 1 on a difference (the drift check)

The output is deterministic: sorted keys, fixed separators, no timestamps.
"""

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
from typing import Dict, List, Optional, Tuple

HERE = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(os.path.dirname(HERE), "lambda", "ros2Definitions")
SOURCES = os.path.join(DATA_DIR, "sources.json")
SEPARATOR = "=" * 80
ALLOWED_LICENSES = {"Apache-2.0": ("Apache License", "Version 2.0"),
                    "BSD-3-Clause": ("Redistribution and use in source and binary forms",
                                     "Neither the name of")}
PRIMITIVES = {"bool", "byte", "char", "float32", "float64", "int8", "uint8", "int16", "uint16", "int32", "uint32",
              "int64", "uint64", "string", "wstring"}
_FIELD = re.compile(r"^([A-Za-z_][A-Za-z0-9_/]*)(<=\d+)?(\[(<=)?\d*\])?\s+([A-Za-z_][A-Za-z0-9_]*)(\s|$)")
_CONSTANT = re.compile(r"^[A-Za-z_][A-Za-z0-9_/<=]*\s+[A-Za-z_][A-Za-z0-9_]*\s*=")


def run(*command: str, cwd: Optional[str] = None) -> str:
    return subprocess.run(command, cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def clone(url: str, branch: str, commit: Optional[str], target: str) -> str:
    """Clone ``url`` and check out ``commit`` (or the head of ``branch`` when no commit is pinned). Returns the sha."""
    run("git", "clone", "-q", "--filter=blob:none", "--no-checkout", url, target)
    reference = commit or "origin/" + branch
    run("git", "checkout", "-q", reference, cwd=target)
    return run("git", "rev-parse", "HEAD", cwd=target)


def _license_file(directory: str) -> Optional[str]:
    for name in ("LICENSE", "LICENSE.txt", "LICENSE.md"):
        candidate = os.path.join(directory, name)
        if os.path.isfile(candidate):
            with open(candidate, encoding="utf-8") as handle:
                text = handle.read()
            for identifier, markers in ALLOWED_LICENSES.items():
                if all(marker in text for marker in markers):
                    return identifier
            raise SystemExit("licence in %s is not one of %s: stop and report" % (directory, sorted(ALLOWED_LICENSES)))
    return None


def license_of(path: str, packages: List[str]) -> str:
    """The licence of a repository: its root LICENSE, or the LICENSE of every listed package when the root has
    none. Anything that is not Apache-2.0 or BSD-3-Clause stops the generator."""
    found = _license_file(path)
    if found is not None:
        return found
    identifiers = set()
    for package in packages:
        directory = path if package == os.path.basename(path) and not os.path.isdir(os.path.join(path, package)) \
            else os.path.join(path, package)
        identifier = _license_file(directory)
        if identifier is None:
            raise SystemExit("no licence file for %s in %s: stop and report" % (package, path))
        identifiers.add(identifier)
    return " AND ".join(sorted(identifiers))


def strip(text: str) -> List[str]:
    lines = []
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].rstrip()
        if line.strip():
            lines.append(line.strip())
    return lines


def dependencies(package: str, lines: List[str], known: Dict[str, List[str]]) -> List[str]:
    found = []
    for line in lines:
        if _CONSTANT.match(line):
            continue
        match = _FIELD.match(line)
        if match is None:
            raise SystemExit("unparsable line in %s: %r" % (package, line))
        base = match.group(1)
        if base in PRIMITIVES:
            continue
        if "/" in base:
            parts = base.split("/")
            name = parts[0] + "/" + parts[-1]
        elif (package + "/" + base) in known:
            name = package + "/" + base
        elif base == "Header":
            name = "std_msgs/Header"
        else:
            raise SystemExit("unresolved type %s in %s" % (base, package))
        if name not in known:
            raise SystemExit("type %s used in %s is not among the listed packages" % (name, package))
        found.append(name)
    return found


def flatten(name: str, known: Dict[str, List[str]]) -> str:
    order: List[str] = []
    seen = {name}

    def visit(current: str):
        for dependency in dependencies(current.split("/")[0], known[current], known):
            if dependency not in seen:
                seen.add(dependency)
                order.append(dependency)
                visit(dependency)
    visit(name)
    parts = ["\n".join(known[name])]
    for dependency in order:
        parts.append(SEPARATOR + "\nMSG: " + dependency + "\n" + "\n".join(known[dependency]))
    return "\n".join(parts) + "\n"


def build_distro(distro: str, spec: Dict, root: str, pins: Dict[str, str]) -> Tuple[Dict, Dict[str, str]]:
    known: Dict[str, List[str]] = {}
    sources = []
    new_pins: Dict[str, str] = {}
    for repo in spec["repositories"]:
        path = os.path.join(root, distro, repo["name"])
        if not os.path.isdir(path):
            os.makedirs(os.path.dirname(path), exist_ok=True)
            sha = clone(repo["url"], spec["branch"], pins.get(repo["name"]), path)
        else:
            sha = run("git", "rev-parse", "HEAD", cwd=path) if os.path.isdir(os.path.join(path, ".git")) \
                else pins.get(repo["name"], "")
        new_pins[repo["name"]] = sha
        licence = license_of(path, repo["packages"])
        sources.append({"repository": repo["url"], "commit": sha, "license": licence,
                        "packages": sorted(repo["packages"])})
        for package in repo["packages"]:
            # A repository that is one package keeps its msg folder at its root.
            root_package = package == repo["name"] and os.path.isdir(os.path.join(path, "msg"))
            message_dir = os.path.join(path, "msg") if root_package else os.path.join(path, package, "msg")
            if not os.path.isdir(message_dir):
                raise SystemExit("package %s has no msg directory in %s" % (package, repo["name"]))
            for entry in sorted(os.listdir(message_dir)):
                if not entry.endswith(".msg"):
                    continue
                with open(os.path.join(message_dir, entry), encoding="utf-8") as handle:
                    known["%s/%s" % (package, entry[:-4])] = strip(handle.read())
    types = {}
    for name in sorted(known):
        # Interface names in recorded bags are <package>/msg/<Type>; the sections inside use <package>/<Type>.
        package, short = name.split("/")
        types["%s/msg/%s" % (package, short)] = flatten(name, known)
    return {"distro": distro, "sources": sources, "types": types}, new_pins


def serialise(document: Dict) -> bytes:
    return (json.dumps(document, sort_keys=True, indent=1, ensure_ascii=True) + "\n").encode("ascii")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--update-pins", action="store_true")
    parser.add_argument("--from-dir")
    parser.add_argument("--check", action="store_true")
    arguments = parser.parse_args()
    with open(SOURCES, encoding="utf-8") as handle:
        configuration = json.load(handle)
    if arguments.update_pins:
        for distro in configuration["distros"].values():
            distro["pins"] = {}
    workdir = arguments.from_dir or tempfile.mkdtemp(prefix="ros2defs-")
    differences = 0
    for distro, spec in sorted(configuration["distros"].items()):
        document, pins = build_distro(distro, spec, workdir, spec.get("pins", {}))
        spec["pins"] = pins
        data = serialise(document)
        target = os.path.join(DATA_DIR, distro + ".json")
        if arguments.check:
            with open(target, "rb") as handle:
                if handle.read() != data:
                    print("DRIFT: %s differs from a regeneration" % target)
                    differences += 1
            continue
        with open(target, "wb") as handle:
            handle.write(data)
        print("%s: %d types, sha256 %s" % (distro, len(document["types"]), hashlib.sha256(data).hexdigest()[:16]))
    if not arguments.check:
        with open(SOURCES, "w", encoding="utf-8") as handle:
            json.dump(configuration, handle, indent=1, sort_keys=True)
            handle.write("\n")
    return 1 if differences else 0


if __name__ == "__main__":
    sys.exit(main())
