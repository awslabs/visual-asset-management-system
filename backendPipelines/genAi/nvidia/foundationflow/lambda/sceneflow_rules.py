#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The input rules of the NVIDIA FoundationFlow pipeline: run options, bundle structure, file roles.

One copy lives in the pipeline's ``lambda/`` folder and a byte-identical copy in its ``container/``
folder (a Lambda code asset and a container build context each hold only their own folder). The
launch Lambda applies them before any GPU instance starts, and the container applies them again to
what it actually downloads and extracts. Edit one copy, then copy it over the other;
``lambda/tests/test_sceneflow_rules.py`` holds the two to one digest.

Standard library only: the Lambda runtime and the container share no other dependency.
"""

import json
import math
import posixpath
import re
import unicodedata

# --- input forms ------------------------------------------------------------------------------------

INPUT_FORM_PAIR_BUNDLE = "pairBundle"
INPUT_FORM_SEQUENCE_BUNDLE = "sequenceBundle"
INPUT_FORM_PAIR_FILES = "pairFiles"
INPUT_FORMS = (INPUT_FORM_PAIR_BUNDLE, INPUT_FORM_SEQUENCE_BUNDLE, INPUT_FORM_PAIR_FILES)

RGB_EXTENSIONS = (".png", ".jpg", ".jpeg")
DEPTH_EXTENSIONS = (".png", ".npy")
INTRINSICS_EXTENSIONS = (".txt", ".json")
BUNDLE_EXTENSIONS = (".zip",)

# The roles of a frame pair, with the file stems that name each (compared case-insensitively).
PAIR_ROLES = ("rgb1", "rgb2", "depth1", "depth2", "intrinsics")
ROLE_STEMS = {
    "rgb1": ("rgb1", "image1"),
    "rgb2": ("rgb2", "image2"),
    "depth1": ("depth1",),
    "depth2": ("depth2",),
    "intrinsics": ("k", "intrinsics"),
}
ROLE_EXTENSIONS = {
    "rgb1": RGB_EXTENSIONS,
    "rgb2": RGB_EXTENSIONS,
    "depth1": DEPTH_EXTENSIONS,
    "depth2": DEPTH_EXTENSIONS,
    "intrinsics": INTRINSICS_EXTENSIONS,
}
# An optional bundle file that names other member files for the roles and overrides two options.
BUNDLE_SETTINGS_NAME = "sceneflow.json"
BUNDLE_SETTINGS_MAX_BYTES = 64 * 1024

# --- limits -----------------------------------------------------------------------------------------

PAIR_MAX_MEMBERS = 16
SEQUENCE_EXTRA_MEMBERS = 8
PAIR_MAX_UNCOMPRESSED_BYTES = 2 * 1024 ** 3
SEQUENCE_MAX_UNCOMPRESSED_BYTES = 50 * 1024 ** 3
# A member is refused when it expands more than MAX_COMPRESSION_RATIO times AND is at least
# RATIO_CHECK_MIN_BYTES uncompressed: a small, very regular file (a synthetic depth map of flat
# planes) deflates far better than 100:1 and is harmless, while a large one is how an archive bomb
# fills a disk. The total cap and the container's free-disk check bound everything else.
MAX_COMPRESSION_RATIO = 100
RATIO_CHECK_MIN_BYTES = 16 * 1024 ** 2
MAX_MEMBER_NAME_LENGTH = 512
# ZIP compression methods a bundle may use: stored and deflate (what every common zip tool writes).
ALLOWED_COMPRESSION_METHODS = (0, 8)

MAX_PAIRS_LIMIT = 500
PAIR_STRIDE_MAX = 30
DEPTH_SCALE_MAX = 100.0
POINT_CLOUD_MAX_POINTS_LIMIT = 20_000_000

_SEQUENCE_FRAME = re.compile(r"^(rgb|depth)/([0-9]{1,9})(\.[A-Za-z]+)$")


class RuleError(ValueError):
    """An input or option that breaks a rule. The message names the file or option and the limit."""


# --- options ----------------------------------------------------------------------------------------

DEFAULT_OPTIONS = {
    "DEPTH_SCALE": 2.0,
    "DEPTH_PNG_UNITS_PER_METER": 1000.0,
    "PRECISION": "bf16",
    "CAMERA_MOTION_FUSION": True,
    "WRITE_POINT_CLOUD": True,
    "POINT_CLOUD_MAX_POINTS": 2_000_000,
    "DOWNSCALE_TO_FIT": False,
    "PAIR_STRIDE": 1,
    "MAX_PAIRS": 100,
    "WRITE_VIDEO": True,
}


def _as_bool(name, value):
    if isinstance(value, bool):
        return value
    if isinstance(value, str) and value.strip().lower() in ("true", "false"):
        return value.strip().lower() == "true"
    raise RuleError(f"{name} must be true or false, got {value!r}")


def _as_number(name, value):
    if isinstance(value, bool):
        raise RuleError(f"{name} must be a number, got {value!r}")
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise RuleError(f"{name} must be a number, got {value!r}")
    if not math.isfinite(number):
        raise RuleError(f"{name} must be a finite number, got {value!r}")
    return number


def _as_int(name, value):
    number = _as_number(name, value)
    if number != int(number):
        raise RuleError(f"{name} must be a whole number, got {value!r}")
    return int(number)


def input_form_of(config):
    """The input form a template's configuration names (INPUT_FORM), the pair bundle when absent."""
    form = (config or {}).get("INPUT_FORM", "") or INPUT_FORM_PAIR_BUNDLE
    if form not in INPUT_FORMS:
        raise RuleError(f"INPUT_FORM must be one of {', '.join(INPUT_FORMS)}, got {form!r}")
    return form


def parse_options(config):
    """The run options from a template's configuration body, with defaults and checks applied.

    A key that is missing or empty takes its default. Raises RuleError naming the option and its
    limit for a value outside it.
    """
    config = config or {}
    options = dict(DEFAULT_OPTIONS)
    for key in DEFAULT_OPTIONS:
        value = config.get(key)
        if value is None or (isinstance(value, str) and value.strip() == ""):
            continue
        default = DEFAULT_OPTIONS[key]
        if isinstance(default, bool):
            options[key] = _as_bool(key, value)
        elif isinstance(default, int):
            options[key] = _as_int(key, value)
        elif isinstance(default, float):
            options[key] = _as_number(key, value)
        else:
            options[key] = str(value).strip()
    if not 0 < options["DEPTH_SCALE"] <= DEPTH_SCALE_MAX:
        raise RuleError(
            f"DEPTH_SCALE must be greater than 0 and at most {DEPTH_SCALE_MAX:g}, got {options['DEPTH_SCALE']:g}")
    if options["DEPTH_PNG_UNITS_PER_METER"] <= 0:
        raise RuleError(
            f"DEPTH_PNG_UNITS_PER_METER must be greater than 0, got {options['DEPTH_PNG_UNITS_PER_METER']:g}")
    if options["PRECISION"] not in ("bf16", "fp32"):
        raise RuleError(f"PRECISION must be bf16 or fp32, got {options['PRECISION']!r}")
    if not 1 <= options["POINT_CLOUD_MAX_POINTS"] <= POINT_CLOUD_MAX_POINTS_LIMIT:
        raise RuleError(
            f"POINT_CLOUD_MAX_POINTS must be between 1 and {POINT_CLOUD_MAX_POINTS_LIMIT}, "
            f"got {options['POINT_CLOUD_MAX_POINTS']}")
    if not 1 <= options["PAIR_STRIDE"] <= PAIR_STRIDE_MAX:
        raise RuleError(f"PAIR_STRIDE must be between 1 and {PAIR_STRIDE_MAX}, got {options['PAIR_STRIDE']}")
    if not 1 <= options["MAX_PAIRS"] <= MAX_PAIRS_LIMIT:
        raise RuleError(f"MAX_PAIRS must be between 1 and {MAX_PAIRS_LIMIT}, got {options['MAX_PAIRS']}")
    return options


# --- member names -----------------------------------------------------------------------------------

def member_name_problem(name):
    """Why an archive member name is refused, or None. Allowlist: relative POSIX paths of printable
    characters, no parent or empty segment, no drive letter, no backslash."""
    if not isinstance(name, str) or name == "":
        return "an empty name"
    if len(name) > MAX_MEMBER_NAME_LENGTH:
        return f"a name longer than {MAX_MEMBER_NAME_LENGTH} characters"
    if "\\" in name:
        return "a backslash in its name"
    if any(unicodedata.category(ch) in ("Cc", "Cf") for ch in name):
        return "a control character in its name"
    if name.startswith("/"):
        return "an absolute path"
    if re.match(r"^[A-Za-z]:", name):
        return "a drive letter"
    segments = name.rstrip("/").split("/")
    if any(segment in ("", ".", "..") for segment in segments):
        return "an empty, '.' or '..' path segment"
    return None


def _common_top_folder(names):
    """The single top-level folder every member sits in (a zipped folder), or ''."""
    tops = {name.split("/", 1)[0] for name in names}
    if len(tops) == 1 and all("/" in name for name in names):
        return next(iter(tops)) + "/"
    return ""


def strip_top_folder(names):
    """(prefix, {name without the prefix: original name}) for the members that are files."""
    files = [name for name in names if not name.endswith("/")]
    prefix = _common_top_folder(files)
    return prefix, {name[len(prefix):]: name for name in files}


def role_of(filename):
    """The pair role a file name gives (rgb1, rgb2, depth1, depth2, intrinsics), or None."""
    base = posixpath.basename(filename)
    stem, ext = posixpath.splitext(base)
    stem, ext = stem.lower(), ext.lower()
    for role in PAIR_ROLES:
        if stem in ROLE_STEMS[role] and ext in ROLE_EXTENSIONS[role]:
            return role
    return None


def pair_roles(names):
    """The member for each pair role among archive-root names: {role: name}. Raises RuleError when a
    role is missing or claimed twice."""
    found = {}
    for name in names:
        if "/" in name:
            continue
        role = role_of(name)
        if role is None:
            continue
        if role in found:
            raise RuleError(f"the bundle holds two files for {role}: {found[role]} and {name}")
        found[role] = name
    missing = [role for role in PAIR_ROLES if role not in found]
    if missing:
        raise RuleError(
            "the bundle has no " + ", ".join(missing) + " file. A pair bundle holds rgb1 and rgb2 "
            "(.png or .jpg; image1/image2 also accepted), depth1 and depth2 (16-bit .png or .npy) and "
            "K.txt or intrinsics.txt/.json at its top level")
    return found


def pair_file_roles(filenames):
    """The role of each of five selected files: {role: filename}. Raises RuleError naming a file whose
    name gives no role, a role claimed twice, or a missing role."""
    found = {}
    for filename in filenames:
        role = role_of(filename)
        if role is None:
            raise RuleError(
                f"{posixpath.basename(filename)} does not name a role. Name the five files rgb1, rgb2, "
                "depth1, depth2 and K (or image1, image2, intrinsics), with their extensions")
        if role in found:
            raise RuleError(
                f"two selected files claim {role}: {posixpath.basename(found[role])} and "
                f"{posixpath.basename(filename)}")
        found[role] = filename
    missing = [role for role in PAIR_ROLES if role not in found]
    if missing:
        raise RuleError("no selected file is the " + ", ".join(missing) + " file")
    return found


def sequence_frames(names, pair_stride=1, max_pairs=DEFAULT_OPTIONS["MAX_PAIRS"]):
    """(rgb by frame id, depth by frame id, intrinsics name, the frame pairs) of a sequence bundle's
    names relative to its top folder. Frames pair as (t, t+stride) over the frames both folders hold,
    in frame order, at most ``max_pairs``. Raises RuleError for a missing intrinsics file, frames with
    no partner, or fewer than two frames."""
    rgb, depth, intrinsics = {}, {}, None
    for name in names:
        match = _SEQUENCE_FRAME.match(name)
        if match:
            kind, frame, ext = match.group(1), int(match.group(2)), match.group(3).lower()
            allowed = RGB_EXTENSIONS if kind == "rgb" else DEPTH_EXTENSIONS
            if ext not in allowed:
                raise RuleError(f"{name} has an extension a {kind} frame may not have ({', '.join(allowed)})")
            target = rgb if kind == "rgb" else depth
            if frame in target:
                raise RuleError(f"the bundle holds two {kind} files for frame {frame}: {target[frame]} and {name}")
            target[frame] = name
        elif "/" not in name and role_of(name) == "intrinsics":
            if intrinsics is not None:
                raise RuleError(f"the bundle holds two intrinsics files: {intrinsics} and {name}")
            intrinsics = name
    if intrinsics is None:
        raise RuleError("the sequence bundle has no K.txt or intrinsics.txt/.json at its top level")
    unmatched = sorted(set(rgb) ^ set(depth))
    if unmatched:
        raise RuleError(
            f"frame {unmatched[0]} has an rgb file and no depth file, or the reverse; every frame needs both "
            f"({len(unmatched)} frame(s) unmatched)")
    frames = sorted(rgb)
    if len(frames) < 2:
        raise RuleError("a sequence bundle needs at least two frames under rgb/ and depth/")
    pairs = [(frames[i], frames[i + pair_stride]) for i in range(0, len(frames) - pair_stride)]
    if not pairs:
        raise RuleError(f"PAIR_STRIDE {pair_stride} leaves no frame pair among {len(frames)} frames")
    return rgb, depth, intrinsics, pairs[:max_pairs]


# --- archive checks ---------------------------------------------------------------------------------

def max_members(input_form):
    """The most members a bundle of the form may hold. A sequence may hold more frames than one run
    uses (only the frames of the first MAX_PAIRS pairs are extracted), up to the frames the largest
    allowed run reads, plus its intrinsics file and folder entries."""
    if input_form == INPUT_FORM_SEQUENCE_BUNDLE:
        return 2 * (MAX_PAIRS_LIMIT + PAIR_STRIDE_MAX) + SEQUENCE_EXTRA_MEMBERS
    return PAIR_MAX_MEMBERS


def max_uncompressed_bytes(input_form):
    if input_form == INPUT_FORM_SEQUENCE_BUNDLE:
        return SEQUENCE_MAX_UNCOMPRESSED_BYTES
    return PAIR_MAX_UNCOMPRESSED_BYTES


def check_archive_entries(entries, input_form, options, bundle_name="the bundle"):
    """Checks an archive's central directory against the bundle rules, before anything is extracted.

    ``entries`` is a list of dicts with ``name``, ``compressed``, ``uncompressed``, ``method``,
    ``encrypted`` and ``symlink``. Returns the names relative to a single top folder. Raises RuleError
    naming the member and the rule.
    """
    if not entries:
        raise RuleError(f"{bundle_name} is an empty archive")
    limit = max_members(input_form)
    if len(entries) > limit:
        raise RuleError(f"{bundle_name} holds {len(entries)} members, more than the {limit} this input form allows")
    total = 0
    for entry in entries:
        name = entry["name"]
        problem = member_name_problem(name)
        if problem:
            raise RuleError(f"{bundle_name} member {name!r} has {problem}")
        if entry.get("encrypted"):
            raise RuleError(f"{bundle_name} member {name} is encrypted; bundles must not be encrypted")
        if entry.get("symlink"):
            raise RuleError(f"{bundle_name} member {name} is a symbolic link; bundles hold regular files only")
        if name.endswith("/"):
            continue
        if entry.get("method") not in ALLOWED_COMPRESSION_METHODS:
            raise RuleError(
                f"{bundle_name} member {name} uses compression method {entry.get('method')}; only stored and "
                "deflate are accepted")
        uncompressed = int(entry.get("uncompressed") or 0)
        compressed = int(entry.get("compressed") or 0)
        if uncompressed >= RATIO_CHECK_MIN_BYTES and uncompressed > MAX_COMPRESSION_RATIO * max(compressed, 1):
            raise RuleError(
                f"{bundle_name} member {name} expands {uncompressed // max(compressed, 1)} times, more than the "
                f"{MAX_COMPRESSION_RATIO}:1 a member of {RATIO_CHECK_MIN_BYTES // 1024 ** 2} MiB or more may")
        total += uncompressed
    cap = max_uncompressed_bytes(input_form)
    if total > cap:
        raise RuleError(
            f"{bundle_name} expands to {total} bytes, more than the {cap} bytes ({cap // 1024 ** 3} GiB) this "
            "input form allows")
    _, relative = strip_top_folder([entry["name"] for entry in entries])
    if input_form == INPUT_FORM_PAIR_BUNDLE:
        if BUNDLE_SETTINGS_NAME not in {name.lower() for name in relative}:
            pair_roles(relative)
    elif input_form == INPUT_FORM_SEQUENCE_BUNDLE:
        sequence_frames(relative, options["PAIR_STRIDE"], options["MAX_PAIRS"])
    return relative


def parse_bundle_settings(text, member_names):
    """A pair bundle's sceneflow.json: optional role file names and two option overrides.

    Returns ({role: member name}, {option: value}). Raises RuleError for a key it does not know, a
    file that is not a member, or a value outside its option's limit."""
    try:
        settings = json.loads(text)
    except ValueError as error:
        raise RuleError(f"{BUNDLE_SETTINGS_NAME} is not valid JSON: {error}")
    if not isinstance(settings, dict):
        raise RuleError(f"{BUNDLE_SETTINGS_NAME} must hold a JSON object")
    option_keys = {"depthPngUnitsPerMeter": "DEPTH_PNG_UNITS_PER_METER", "depthScale": "DEPTH_SCALE"}
    unknown = sorted(set(settings) - set(PAIR_ROLES) - set(option_keys))
    if unknown:
        raise RuleError(f"{BUNDLE_SETTINGS_NAME} has keys it does not know: {', '.join(unknown)}")
    roles = {}
    for role in PAIR_ROLES:
        if role in settings:
            name = settings[role]
            if not isinstance(name, str) or name not in member_names:
                raise RuleError(f"{BUNDLE_SETTINGS_NAME} names {name!r} for {role}, which is not a file in the bundle")
            ext = posixpath.splitext(name)[1].lower()
            if ext not in ROLE_EXTENSIONS[role]:
                raise RuleError(
                    f"{BUNDLE_SETTINGS_NAME} names {name} for {role}, whose extension is not one of "
                    f"{', '.join(ROLE_EXTENSIONS[role])}")
            roles[role] = name
    overrides = {}
    for key, option in option_keys.items():
        if key in settings:
            overrides[option] = settings[key]
    return roles, overrides
