#!/usr/bin/env python3
# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""
CI check that `.grype.yaml` stays in step with `.github/python-audit-allowlist.json` (job
`python-dependency-audit`).

The release scan reads `.grype.yaml` at the repository root; the CI dependency audit reads the
allowlist. Every ignore rule must mirror an allowlist decision, so this check fails when:

1. a tracked path other than `.grype.yaml` is `.grype` or starts with `.grype.` or `.grype/`: grype
   reads `.grype.yml`, `.grype.json`, `.grype/config.yaml` and the like as well, and merges them with
   `.grype.yaml`;
2. `.grype.yaml` holds a character other than printable ASCII and LF line ends (CRLF counts as one
   line end; any other CR fails);
3. the file has any top-level key other than `ignore`, or a line that is not a comment, a blank line,
   `ignore:` or a rule;
4. a rule is not one flow mapping on one line with exactly `vulnerability`, `package` (exactly `name`,
   `version` and `location`) and `reason`, or any of them is empty, not a string, or holds a wildcard;
5. a rule's `vulnerability` is not a full GHSA, CVE or PYSEC id;
6. a rule's `location` is not `/<project>/uv.lock` for a project directory with a tracked `uv.lock`;
7. a rule's `reason` does not start with `python-audit-allowlist <id>[/<id>...]`, or an id it cites has no
   allowlist entry for the rule's package (PEP 503 name) that lists the rule's project;
8. two rules have the same advisory, package, version and location.

The file is read line by line, not with a YAML library: only the one-line rule form `.grype.yaml` uses
is accepted. YAML also ends a line at a lone CR, U+0085, U+2028 and U+2029, which this reader would
not; with every character outside printable ASCII refused, both read the same lines. So every rule the
release scan loads from the repository is one this check has read and scoped to one package version in
one project lock. A plain (unquoted) value must read as a string in YAML; quote anything else. No grype
and no network.

shortcut: a rule's grype advisory id and the pip-audit id its entry names are not compared, because
they differ (GHSA or CVE against mostly PYSEC) and joining them needs advisory alias data; the release
scan review checks that join. Upgrade when the allowlist records each entry's aliases.

Standard library only. Needs git (for the tracked files).
"""

import argparse
import json
import os
import posixpath
import re
import sys

import python_dependency_audit as audit

GRYPE_PATH = ".grype.yaml"
RULE_KEYS = {"vulnerability", "package", "reason"}
PACKAGE_KEYS = {"name", "version", "location"}
VULNERABILITY_ID = re.compile(r"^(GHSA(-[23456789cfghjmpqrvwx]{4}){3}|CVE-\d{4}-\d{4,}|PYSEC-\d{4}-\d+)$")
WILDCARD = re.compile(r"[*?\[\]{}!\\]")
PACKAGE_NAME = re.compile(r"^[A-Za-z0-9]([A-Za-z0-9._-]*[A-Za-z0-9])?$")
VERSION = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]*$")
REASON = re.compile(r"^python-audit-allowlist ([A-Za-z0-9][A-Za-z0-9._-]*(?:/[A-Za-z0-9][A-Za-z0-9._-]*)*)(?:; .*)?$")
RULE_INDENT = "    - "
KEY = re.compile(r"[A-Za-z][A-Za-z0-9_-]*")
QUOTED = re.compile(r'"([^"\\\n]*)"')
PLAIN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]*")
# A plain value YAML reads as a string: it starts with a letter and is not a boolean or null word, or
# it is a version with a local label (`2.7.1+cu128`), which no YAML number matches.
PLAIN_LETTER = re.compile(r"^[A-Za-z][A-Za-z0-9._+-]*$")
PLAIN_LOCAL_VERSION = re.compile(r"^\d+(\.\d+)*\+[A-Za-z0-9.]+$")
NOT_STRINGS = {"true", "false", "yes", "no", "on", "off", "y", "n", "null"}
# Anything a line may not hold: YAML ends a line at CR, U+0085, U+2028 and U+2029, and Python's
# `strip()` drops blanks YAML keeps, so only printable ASCII is read the same by both.
NOT_PRINTABLE_ASCII = re.compile(r"[^\x20-\x7e]")


class RuleSyntaxError(Exception):
    """A rule line that is not the one-line flow mapping this check reads."""


def parse_flow_mapping(text, pos):
    """Parse `{ key: value, ... }` starting at `text[pos]`; values are quoted, plain or a nested mapping."""
    if text[pos : pos + 1] != "{":
        raise RuleSyntaxError("expected `{`")
    pos += 1
    mapping = {}
    while True:
        while text[pos : pos + 1] == " ":
            pos += 1
        if text[pos : pos + 1] == "}" and not mapping:
            return mapping, pos + 1
        key = KEY.match(text, pos)
        if not key:
            raise RuleSyntaxError(f"expected a key at column {pos + 1}")
        name = key.group(0)
        pos = key.end()
        if text[pos : pos + 2] != ": ":
            raise RuleSyntaxError(f"expected `: ` after `{name}`")
        pos += 2
        while text[pos : pos + 1] == " ":
            pos += 1
        if text[pos : pos + 1] == "{":
            value, pos = parse_flow_mapping(text, pos)
        elif text[pos : pos + 1] == '"':
            quoted = QUOTED.match(text, pos)
            if not quoted:
                raise RuleSyntaxError(f"`{name}` has an unterminated quote or a backslash")
            value, pos = quoted.group(1), quoted.end()
        else:
            plain = PLAIN.match(text, pos)
            if not plain:
                raise RuleSyntaxError(f"`{name}` has no value this check can read; quote it")
            value, pos = plain.group(0), plain.end()
            if not (PLAIN_LETTER.match(value) or PLAIN_LOCAL_VERSION.match(value)) or value.lower() in NOT_STRINGS:
                raise RuleSyntaxError(f"`{name}: {value}` may not read as a string in YAML; quote it")
        if name in mapping:
            raise RuleSyntaxError(f"`{name}` is given twice")
        mapping[name] = value
        while text[pos : pos + 1] == " ":
            pos += 1
        if text[pos : pos + 1] == ",":
            pos += 1
            continue
        if text[pos : pos + 1] == "}":
            return mapping, pos + 1
        raise RuleSyntaxError(f"expected `,` or `}}` at column {pos + 1}")


def parse_rules(text):
    """(rules, problems): each rule is (line number, mapping)."""
    rules = []
    problems = []
    seen_ignore = False
    # CRLF is one line end to YAML as well (a Windows checkout under `text=auto` writes it).
    for number, line in enumerate(text.replace("\r\n", "\n").split("\n"), start=1):
        where = f"{GRYPE_PATH} line {number}"
        bad = NOT_PRINTABLE_ASCII.search(line)
        if bad:
            problems.append(
                f"{where} column {bad.start() + 1}: character U+{ord(bad.group()):04X} is not allowed; "
                f"{GRYPE_PATH} may hold only printable ASCII, with LF or CRLF line ends"
            )
            continue
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if line == "ignore:":
            if seen_ignore:
                problems.append(f"{where}: `ignore:` is given twice")
            seen_ignore = True
            continue
        if line.startswith("ignore:"):
            problems.append(f"{where}: write `ignore:` alone on its line, with the rules below it")
            continue
        if not line.startswith(" ") and re.match(r"^[^\s#-][^:]*:", line):
            problems.append(f"{where}: only the top-level key `ignore` is allowed")
            continue
        if not line.startswith(RULE_INDENT + "{"):
            problems.append(
                f"{where}: not a comment, `ignore:` or a rule; write each rule as one flow mapping on one "
                f"line, indented four spaces, as the existing rules are"
            )
            continue
        if not seen_ignore:
            problems.append(f"{where}: rule before `ignore:`")
            continue
        try:
            mapping, end = parse_flow_mapping(line, len(RULE_INDENT))
        except RuleSyntaxError as exc:
            problems.append(f"{where}: {exc}")
            continue
        if line[end:].strip():
            problems.append(f"{where}: text after the rule")
            continue
        rules.append((number, mapping))
    return rules, problems


def lock_project(location, lock_dirs):
    """The project directory of `/<project>/uv.lock`, or None when it is not a tracked project's lock."""
    if not isinstance(location, str) or not location.startswith("/") or location.startswith("//"):
        return None
    relative = location[1:]
    if posixpath.normpath(relative) != relative or posixpath.basename(relative) != "uv.lock":
        return None
    project = posixpath.dirname(relative) or "."
    return project if project in lock_dirs else None


def check_rules(rules, entries, lock_dirs):
    """Problems with the parsed rules against the allowlist entries and the tracked lock directories."""
    covered = set()
    for entry in entries:
        if not isinstance(entry, dict) or not isinstance(entry.get("projects"), list):
            continue
        for project in entry["projects"]:
            covered.add((str(entry.get("id")), audit.canonical_name(entry.get("package")), project))
    problems = []
    seen = {}
    for number, rule in rules:
        where = f"{GRYPE_PATH} line {number}"
        if set(rule) != RULE_KEYS:
            problems.append(
                f"{where}: the rule has keys {sorted(rule)}; a rule needs exactly vulnerability, "
                f"package (name, version, location) and reason"
            )
            continue
        package = rule["package"]
        if not isinstance(package, dict) or set(package) != PACKAGE_KEYS:
            keys = sorted(package) if isinstance(package, dict) else package
            problems.append(f"{where}: package has {keys}; it needs exactly name, version and location")
            continue
        values = {
            "vulnerability": rule["vulnerability"],
            "name": package["name"],
            "version": package["version"],
            "location": package["location"],
            "reason": rule["reason"],
        }
        empty = [field for field, value in values.items() if not isinstance(value, str) or not value.strip()]
        if empty:
            problems.append(f"{where}: {', '.join(empty)} must be a non-empty string")
            continue
        vulnerability, name, version, location = (
            values["vulnerability"],
            values["name"],
            values["version"],
            values["location"],
        )
        label = f"{where} ({vulnerability} {name} {version})"
        if not VULNERABILITY_ID.match(vulnerability):
            problems.append(f"{label}: vulnerability must be one full GHSA, CVE or PYSEC id")
        wild = [field for field in ("name", "version", "location") if WILDCARD.search(values[field])]
        if wild:
            problems.append(f"{label}: wildcard or pattern character in {', '.join(wild)}")
            continue
        if not PACKAGE_NAME.match(name):
            problems.append(f"{label}: name must be one package name")
            continue
        if not VERSION.match(version):
            problems.append(f"{label}: version must be one exact version, not a range or constraint")
            continue
        project = lock_project(location, lock_dirs)
        if project is None:
            problems.append(
                f"{label}: location {location} is not the uv.lock of a project directory "
                f"(`/<project>/uv.lock`, a tracked uv.lock)"
            )
            continue
        reason = REASON.match(values["reason"])
        if not reason:
            problems.append(f"{label}: reason must start with `python-audit-allowlist <id>[/<id>...]`")
            continue
        for ident in reason.group(1).split("/"):
            if (ident, audit.canonical_name(name), project) not in covered:
                problems.append(
                    f"{label}: cites allowlist id {ident}, but {audit.ALLOWLIST_PATH} has no {ident} entry "
                    f"for {name} that lists {project}"
                )
        key = (vulnerability, audit.canonical_name(name), version, location)
        if key in seen:
            problems.append(f"{label}: same advisory, package, version and location as line {seen[key]}")
        else:
            seen[key] = number
    return problems


def check(text, entries, lock_dirs):
    """(rule count, problems) for the text of `.grype.yaml`."""
    rules, problems = parse_rules(text)
    return len(rules), problems + check_rules(rules, entries, set(lock_dirs))


def other_config_files(tracked):
    """Tracked paths besides `.grype.yaml` that grype may read as configuration from the repository root.

    grype 0.118.0 merges `.grype.yml`, `.grype.json`, `.grype.toml` and `.grype/config.{yaml,yml,json}`
    with `.grype.yaml`. Matching the `.grype` name and the `.grype.` and `.grype/` prefixes also covers a
    name a later grype reads; case is ignored, for a file system that folds it.
    """
    return sorted(
        path
        for path in tracked
        if path != GRYPE_PATH and (path.lower() == ".grype" or path.lower().startswith((".grype.", ".grype/")))
    )


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.strip().split("\n\n")[0])
    parser.add_argument("--root", default=".", help="repository root (default: current directory)")
    args = parser.parse_args(argv)
    root = os.path.abspath(args.root)
    grype_path = os.path.join(root, GRYPE_PATH)
    text = None
    try:
        tracked = audit.tracked_files(root)
        if os.path.exists(grype_path):
            # newline="" keeps every CR as written, so a CR that is not part of CRLF is refused.
            with open(grype_path, encoding="utf-8", newline="") as handle:
                text = handle.read()
            with open(os.path.join(root, audit.ALLOWLIST_PATH), encoding="utf-8") as handle:
                data = json.load(handle)
            entries = data.get("entries") if isinstance(data, dict) else None
            if not isinstance(entries, list):
                raise audit.AuditError(f'{audit.ALLOWLIST_PATH} must be an object with an "entries" list')
    except (OSError, ValueError, audit.AuditError) as exc:
        audit.error("grype ignore rules", audit.last_line(exc))
        return 1
    problems = [
        f"{path}: grype reads this file as configuration together with {GRYPE_PATH}; "
        f"keep every grype setting and ignore rule in {GRYPE_PATH}"
        for path in other_config_files(tracked)
    ]
    count = 0
    if text is not None:
        lock_dirs = {os.path.dirname(p) or "." for p in tracked if os.path.basename(p) == "uv.lock"}
        count, rule_problems = check(text, entries, lock_dirs)
        problems += rule_problems
    for problem in problems:
        audit.error("grype ignore rules", problem)
    if text is None:
        print(f"No {GRYPE_PATH}; {len(problems)} problem(s).")
    else:
        print(f"{GRYPE_PATH}: {count} rule(s) checked against {audit.ALLOWLIST_PATH}, {len(problems)} problem(s).")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
