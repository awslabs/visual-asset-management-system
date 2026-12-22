# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""What the native CAD target of the 3D Basic Conversion pipeline accepts, how it builds the converter's
command line, how it reads the converter's answer, and how large an input it admits.

Used by ``native_cad.py`` (the worker, in the ``batch-cad`` image). The launcher Lambdas repeat the
extension sets, the memory factors and the job-size ladder in ``lambda/cadFormats.py`` and
``lambda/computeTier.py`` (they are a separate code asset), and ``tests/test_3dbasic_cad_drift.py`` holds
the copies equal. Nothing in ``lambda.py``, ``batch_entry.py`` or ``size_check.py`` imports this module:
the Lambda function and the standard Batch task never read a CAD file. It imports neither boto3 nor
trimesh.

Two switches decide what the target accepts (set by CDK, never by the run): the native CAD set is always
available in this image, and the AutoCAD and Revit set only when the job definition carries
``ENABLE_AUTOCAD_REVIT_INPUT=true`` (``app.pipelines.useConversion3dBasic.nvidiaCadConverter.enableAutoCadRevitInput``).
"""

import os
import re

# --- extension sets ---------------------------------------------------------------------------------

# Kernel and interchange CAD, read by the converter's HOOPS readers. STEP and STP are not here: they stay
# on the existing STEP path of the Lambda and standard Batch images. ``.prt`` and ``.asm`` are shared by
# Creo, NX and Solid Edge; the converter tells them apart by content, so the extension cannot.
NATIVE_CAD_EXTENSIONS = frozenset({
    # Creo (Pro/E), NX and Solid Edge
    ".prt", ".asm",
    # Siemens JT
    ".jt",
    # CATIA V5
    ".catpart", ".catproduct", ".cgr",
    # SolidWorks
    ".sldprt", ".sldasm",
    # Inventor
    ".ipt", ".iam",
    # Solid Edge
    ".par", ".psm",
    # Parasolid
    ".x_t", ".x_b", ".xmt_txt", ".xmt_bin",
    # ACIS
    ".sat", ".sab",
    # MicroStation
    ".dgn",
    # IFC
    ".ifc",
    # IGES
    ".igs", ".iges",
})

# AutoCAD and Revit: read through the Open Design Alliance readers the converter bundles. Accepted only
# when ENABLE_AUTOCAD_REVIT_INPUT is true.
AUTOCAD_REVIT_EXTENSIONS = frozenset({".dwg", ".dxf", ".rvt", ".rfa"})
REVIT_EXTENSIONS = frozenset({".rvt", ".rfa"})
ALL_CAD_EXTENSIONS = NATIVE_CAD_EXTENSIONS | AUTOCAD_REVIT_EXTENSIONS

# Creo writes a new version of a file on every save: ``part.prt.16``. The version number is the last
# extension, so the CAD extension is the one before it.
# Creo writes a new version on every save. No upper bound is documented, so six digits are accepted here and
# by the template filter (``tests/test_3dbasic_cad_templates.py`` holds the bound equal).
CREO_VERSION_MAX_DIGITS = 6
_CREO_VERSIONED = re.compile(r"\.(prt|asm)\.[0-9]{1,%d}$" % CREO_VERSION_MAX_DIGITS, re.IGNORECASE)

FAMILY_NATIVE = "native"
FAMILY_AUTOCAD = "autocad"
FAMILY_REVIT = "revit"

FAMILY_LABELS = {FAMILY_NATIVE: "native CAD", FAMILY_AUTOCAD: "AutoCAD", FAMILY_REVIT: "Revit"}

AUTOCAD_REVIT_VARIABLE = "ENABLE_AUTOCAD_REVIT_INPUT"
AUTOCAD_REVIT_CONFIG_KEY = "app.pipelines.useConversion3dBasic.nvidiaCadConverter.enableAutoCadRevitInput"
NATIVE_CAD_CONFIG_KEY = "app.pipelines.useConversion3dBasic.nvidiaCadConverter.enabled"


def cad_extension(name):
    """The lower-case CAD extension of a file name or key, ``""`` when it has none. A versioned Creo name
    (``upper1.prt.16``) gives ``.prt``."""
    lowered = os.path.basename(str(name or "")).lower()
    versioned = _CREO_VERSIONED.search(lowered)
    if versioned:
        return "." + versioned.group(1)
    return os.path.splitext(lowered)[1]


def is_cad_extension(extension):
    return (extension or "").lower() in ALL_CAD_EXTENSIONS


def family(extension):
    """The size family of an extension: ``revit``, ``autocad`` or ``native``; None when it is not CAD."""
    extension = (extension or "").lower()
    if extension in REVIT_EXTENSIONS:
        return FAMILY_REVIT
    if extension in AUTOCAD_REVIT_EXTENSIONS:
        return FAMILY_AUTOCAD
    if extension in NATIVE_CAD_EXTENSIONS:
        return FAMILY_NATIVE
    return None


def autocad_revit_enabled(environ=None):
    environ = os.environ if environ is None else environ
    return str(environ.get(AUTOCAD_REVIT_VARIABLE, "")).strip().lower() == "true"


class CadFormatRefused(ValueError):
    """The input is not a format this deployment's native CAD target reads."""


def check_format(name, extension, environ=None):
    """Raise ``CadFormatRefused`` naming the configuration key when the extension is not accepted."""
    extension = (extension or "").lower()
    if extension in AUTOCAD_REVIT_EXTENSIONS and not autocad_revit_enabled(environ):
        raise CadFormatRefused(
            f"{name} was not converted: DWG, DXF and Revit input is not enabled in this deployment. An "
            f"administrator can set {AUTOCAD_REVIT_CONFIG_KEY} to true in the deployment configuration and "
            f"deploy again.")
    if extension not in ALL_CAD_EXTENSIONS:
        raise CadFormatRefused(
            f"{name} was not converted: the {extension or 'missing'} extension is not a CAD format this "
            f"pipeline reads natively.")


# --- the size check ---------------------------------------------------------------------------------

GIB = 1024 ** 3
MB = 1024 ** 2

# Memory the converter holds before any model is read: measured at 0.90 to 0.92 GB resident for every
# sample converted, whatever its size (3 KB to 1.3 MB, eleven formats), on a 4 vCPU run.
BASE_MEMORY_BYTES = 1536 * MB

# Peak resident memory per byte of input above that base. Only small files (up to 1.3 MB) were available
# to measure, and for them the memory is the flat base, so these three factors are ASSUMED, not measured,
# and conservative: a kernel format stores a compressed boundary representation that the converter
# tessellates, an AutoCAD file is mostly entities, and a Revit file is a compound document whose whole
# model is loaded. Re-measure each on a large assembly and a large Revit project before relying on the
# limits, and then change only these three constants (the launcher's copy follows by the drift test).
NATIVE_MEMORY_FACTOR = 50
AUTOCAD_MEMORY_FACTOR = 50
REVIT_MEMORY_FACTOR = 75
MEMORY_FACTORS = {
    FAMILY_NATIVE: NATIVE_MEMORY_FACTOR,
    FAMILY_AUTOCAD: AUTOCAD_MEMORY_FACTOR,
    FAMILY_REVIT: REVIT_MEMORY_FACTOR,
}

# The share of the task's memory a conversion may plan to use, as for the other formats of the pipeline.
MEMORY_USABLE_FRACTION = 0.9

# Revit reads a file of 2 GB or more only with a 64-bit file size the converter does not have: a Revit
# file at this size is refused on every job size, before it is downloaded.
REVIT_MAX_BYTES = 2 * GIB

# A DWG or DXF input is also capped by conversion time, not only by memory: a dense DXF mesh (3DFACE
# entities) converts in a time that grows about with the 1.8th power of its size (measured: 5 MiB in 8 s,
# 21 MiB in 87 s, 50 MiB in 523 s and 108 MiB in 2,069 s on a 4 vCPU job), so the 15,300 s attempt timeout
# is reached near 325 MiB (extrapolated from those four points, not run to the timeout), well under what
# the memory check admits (522 MiB on the 30 GiB size, about 2.1 GiB on the 120 GiB size). The cap leaves
# the time at about 60 % of the timeout on that curve. Measured on DXF only; applied to DWG as well. It is
# a fixed value, not a deployment setting.
AUTOCAD_MAX_BYTES = 250 * MB
ATTEMPT_TIMEOUT_SECONDS = 15300

# The output is at most this many times the input (USD of a tessellated model plus textures), and the
# staged sibling files are on the disk as well.
OUTPUT_DISK_FACTOR = 4
DISK_HEADROOM_BYTES = 512 * MB

# The Fargate job sizes (vCPU, memory MiB), as ``size_check.BATCH_TASK_SIZES``.
JOB_SIZES = ((4, 30 * 1024), (8, 60 * 1024), (16, 120 * 1024))


def memory_limit_bytes(extension, task_memory_bytes):
    """The largest input in bytes of this extension's family the task memory admits (never negative)."""
    fam = family(extension)
    if fam is None:
        return 0
    usable = int(task_memory_bytes * MEMORY_USABLE_FRACTION) - BASE_MEMORY_BYTES
    limit = max(usable, 0) // MEMORY_FACTORS[fam]
    if fam == FAMILY_REVIT:
        limit = min(limit, REVIT_MAX_BYTES - 1)
    if fam == FAMILY_AUTOCAD:
        limit = min(limit, AUTOCAD_MAX_BYTES)
    return limit


def limits_by_task_memory(extension, sizes=JOB_SIZES):
    """``{memory MiB: limit bytes}`` for every job size."""
    return {mib: memory_limit_bytes(extension, mib * MB) for _, mib in sizes}


def _mb(value):
    """Megabytes with the exact byte count, so a size and a limit that round alike still differ."""
    return f"{value / MB:,.1f} MB ({value:,} bytes)"


def refusal_text(name, extension, size_bytes, limit_bytes, largest_vcpu, largest_gib):
    """The refusal of an input over what the largest permitted job admits: the file, its size, the limit,
    the format and the largest job size."""
    fam = family(extension)
    label = FAMILY_LABELS.get(fam, "CAD")
    if fam == FAMILY_REVIT and size_bytes >= REVIT_MAX_BYTES:
        return (f"{name} is {size_bytes / GIB:,.2f} GiB. Revit files of 2 GiB or more cannot be converted "
                f"(a limit of the Revit reader, whatever the job size). Purge unused data from the model or "
                f"split it, and run the conversion again.")
    if fam == FAMILY_AUTOCAD and size_bytes > AUTOCAD_MAX_BYTES:
        return (f"{name} is {_mb(size_bytes)}, over the {_mb(AUTOCAD_MAX_BYTES)} limit for converting "
                f"{label} ({extension}) files, whatever the job size: a file this large does not finish "
                f"inside the {ATTEMPT_TIMEOUT_SECONDS:,} second limit of one conversion attempt. Split the "
                f"drawing or remove unneeded entities, and run the conversion again.")
    where = f"{largest_vcpu} vCPU and {largest_gib} GiB"
    text = (f"{name} is {_mb(size_bytes)}, over the {_mb(limit_bytes)} limit for converting {label} "
            f"({extension}) files on the largest job size available ({where}). The limit is set by the job "
            f"memory.")
    if fam == FAMILY_REVIT:
        text += " (A Revit file must also stay under 2 GiB, whatever the job size.)"
    return text + " Reduce the model's size and run the conversion again."


def check_size(name, extension, size_bytes, task_memory_bytes, task_vcpu=None):
    """Raise ``ValueError`` (the run's error) when ``size_bytes`` is over what ``task_memory_bytes`` admits,
    or is a Revit file of 2 GiB or more. The launcher already chose a job size that admits the input, so
    this is the task's own check; the text names the file, its size, the limit, the format and this task's
    size."""
    if family(extension) == FAMILY_REVIT and size_bytes >= REVIT_MAX_BYTES:
        raise ValueError(refusal_text(name, extension, size_bytes, 0, 0, 0))
    limit = memory_limit_bytes(extension, task_memory_bytes)
    if size_bytes > limit:
        raise ValueError(refusal_text(name, extension, size_bytes, limit, task_vcpu or "?",
                                      task_memory_bytes // GIB))
    return limit


def required_memory_bytes(extension, total_bytes):
    """The task memory the input needs to be admitted (the inverse of ``memory_limit_bytes``)."""
    fam = family(extension)
    factor = MEMORY_FACTORS.get(fam, max(MEMORY_FACTORS.values()))
    return int((BASE_MEMORY_BYTES + factor * total_bytes) / MEMORY_USABLE_FRACTION)


# --- options ----------------------------------------------------------------------------------------

OUTPUT_TYPES = (".usdc", ".usda", ".usdz")
UP_AXIS_VALUES = ("file", "y", "z")
TESSELLATION_VALUES = ("0", "1", "2", "3", "4")
REVIT_DETAIL_VALUES = ("0", "1", "2", "3")
ON_OFF_VALUES = ("on", "off")
INSTANCING_VALUES = ("none", "reference", "instanceable-reference")
COMPOSITION_VALUES = ("none", "reference", "payload")
VIEW_LAYER_MAX_CHARS = 128

# The configuration keys (camelCase, as a template's configBody writes them) mapped to their template
# tag, allowed values and default. A default of ``None`` leaves the converter's own default in place.
OPTION_KEYS = {
    "cadUpAxis": ("CAD_UP_AXIS", UP_AXIS_VALUES, "file"),
    "cadTessellation": ("CAD_TESSELLATION", TESSELLATION_VALUES, None),
    "cadMaterials": ("CAD_MATERIALS", ON_OFF_VALUES, None),
    "cadMetadata": ("CAD_METADATA", ON_OFF_VALUES, None),
    "cadCurves": ("CAD_CURVES", ON_OFF_VALUES, None),
    "cadRevitDetail": ("CAD_REVIT_DETAIL", REVIT_DETAIL_VALUES, None),
    "cadInstancing": ("CAD_INSTANCING", INSTANCING_VALUES, None),
    "cadComposition": ("CAD_COMPOSITION", COMPOSITION_VALUES, None),
    "cadConstraints": ("CAD_CONSTRAINTS", ON_OFF_VALUES, None),
}
VIEW_LAYER_KEY = "cadViewLayer"
VIEW_LAYER_TAG = "CAD_VIEW_LAYER"

_CONTROL = re.compile(r"[\x00-\x1f\x7f]")


class CadOptions(dict):
    """The validated options of a run: key -> value for each option the run set. An option the template
    leaves empty or absent is not in the dict, so the converter's default stands."""

    @classmethod
    def from_config(cls, config, output_extension=".usdc"):
        config = config if isinstance(config, dict) else {}
        values = cls()
        for key, (tag, allowed, _default) in OPTION_KEYS.items():
            raw = config.get(key)
            if raw is None or (isinstance(raw, str) and not raw.strip()):
                continue
            if isinstance(raw, bool) or not isinstance(raw, (str, int)):
                raise ValueError(f"{tag} must be one of {', '.join(allowed)}; got {str(raw)[:40]!r}.")
            value = str(raw).strip().lower()
            if value not in allowed:
                raise ValueError(f"{tag} must be one of {', '.join(allowed)}; got {str(raw)[:40]!r}.")
            values[key] = value
        layer = config.get(VIEW_LAYER_KEY)
        if layer is not None and not (isinstance(layer, str) and not layer.strip()):
            if not isinstance(layer, str) or _CONTROL.search(layer) or len(layer) > VIEW_LAYER_MAX_CHARS \
                    or layer.strip() != layer:
                raise ValueError(
                    f"{VIEW_LAYER_TAG} must be a name of at most {VIEW_LAYER_MAX_CHARS} characters with no "
                    f"control characters or surrounding spaces.")
            values[VIEW_LAYER_KEY] = layer
        output = (output_extension or ".usdc").lower()
        if output not in OUTPUT_TYPES:
            raise ValueError(f"The output type must be one of {', '.join(OUTPUT_TYPES)}; got {output[:20]!r}.")
        if output == ".usdz" and values.get("cadComposition", "none") != "none":
            # A package holds one monolithic layer; the converter's default composition writes one.
            raise ValueError(
                "CAD_COMPOSITION must be none (or left empty) for a .usdz output: a USDZ package holds one "
                "layer and the converter composes sub-assemblies into it only with the default composition.")
        return values


def build_argv(converter, input_path, output_path, options, extension):
    """The converter's argument list. Every element is one argv word: no shell, no string interpolation,
    and a value that could read as an option (a view layer name) is attached with ``=``."""
    argv = [converter, "-i", input_path, "-o", output_path]
    options = options or {}
    if options.get("cadUpAxis") in ("y", "z"):
        argv += ["--up-axis", options["cadUpAxis"]]
    if "cadTessellation" in options:
        argv += ["--tess-lod", options["cadTessellation"]]
    if options.get("cadMaterials") == "off":
        argv.append("--no-materials")
    if options.get("cadMetadata") == "on":
        argv.append("--convert-metadata")
    if options.get("cadCurves") == "on":
        argv.append("--convert-curves")
    if "cadRevitDetail" in options and (extension or "").lower() in REVIT_EXTENSIONS:
        argv += ["--revit-lod", options["cadRevitDetail"]]
    if "cadInstancing" in options:
        argv += ["--instancing-style", options["cadInstancing"]]
    if "cadComposition" in options:
        argv += ["--composition-style", options["cadComposition"]]
    if options.get("cadConstraints") == "on":
        argv.append("--read-constraints")
    if VIEW_LAYER_KEY in options:
        argv.append("--view-layer-name=" + options[VIEW_LAYER_KEY])
    return argv


# --- the converter's answer -------------------------------------------------------------------------

_COUNT = {
    "meshes": re.compile(r"Total Meshes in USD\s*=\s*(\d+)"),
    "triangles": re.compile(r"Total Triangles in USD\s*=\s*(\d+)"),
    "curves": re.compile(r"Total Curves in USD\s*=\s*(\d+)"),
}
_ERROR_CODE = re.compile(r"Error Code\s+(-?\d+)\s*\(([A-Za-z0-9_]+)\)")
_FAILED_CODE = re.compile(r"conversion failed with code\s+(-?\d+)")

# What a reader error code means for the person who owns the file. Only A3D_LOAD_FILE_TOO_OLD has been
# observed; the others are the reader's documented load results and are unverified on real files.
ERROR_MESSAGES = {
    "A3D_LOAD_FILE_TOO_OLD": "the file was written by a CAD version too old for the reader. Open it in a "
                             "current version of the CAD system, save it again and run the conversion again.",
    "A3D_LOAD_FILE_TOO_RECENT": "the file was written by a CAD version newer than the reader supports. Save "
                                "it in an earlier version or export it to STEP and run the conversion again.",
    "A3D_LOAD_MISSING_COMPONENTS": "the assembly names component files that are not in the asset next to it. "
                                   "Upload the missing components beside the assembly and run it again.",
    "A3D_LOAD_INVALID_FILE_FORMAT": "the file is not in the format its extension names, or is damaged.",
    "A3D_LOAD_CANNOT_ACCESS_CADFILE": "the converter could not read the file.",
}


def parse_output(text):
    """What the converter reported: the counts of ``Total Meshes in USD``, ``Total Triangles in USD`` and
    ``Total Curves in USD`` (each None when the line is absent), and the reader's error code and name."""
    text = text if isinstance(text, str) else ""
    result = {}
    for name, pattern in _COUNT.items():
        found = pattern.findall(text)
        result[name] = int(found[-1]) if found else None
    error = _ERROR_CODE.search(text)
    if error:
        result["errorCode"] = int(error.group(1))
        result["errorName"] = error.group(2)
    else:
        failed = _FAILED_CODE.search(text)
        result["errorCode"] = int(failed.group(1)) if failed else None
        result["errorName"] = None
    return result


def has_geometry(report):
    """Whether the converter wrote at least one mesh or curve."""
    return bool((report.get("meshes") or 0) + (report.get("curves") or 0))


# Signals that end a process which reached a limit the worker set: SIGABRT (6, an allocation failure that
# aborts), SIGSEGV (11, the converter does not handle a failed allocation) and SIGXFSZ (25, the file-size limit).
LIMIT_SIGNALS = (6, 11, 25)
_MEMORY_FAILURE = re.compile(r"bad_alloc|Cannot allocate memory|MemoryError|out of memory", re.IGNORECASE)


def signal_message(name, signal_number):
    """The message of a converter ended by a signal, naming the likely cause for the signals that a memory
    or file-size limit produces."""
    if signal_number in LIMIT_SIGNALS:
        return (f"The conversion of {name} stopped unexpectedly: the converter was ended by signal "
                f"{signal_number}, which is how it ends when it reaches the job's memory or disk limit. "
                f"Reduce the model's size and run the conversion again.")
    return f"The conversion of {name} stopped unexpectedly: the converter was ended by signal {signal_number}."


def failure_message(name, report, output="", returncode=None):
    """The plain message of a converter failure, from its parsed answer (and, for a failure without a code, its
    output, which names an allocation failure)."""
    code, label = report.get("errorCode"), report.get("errorName")
    if label:
        detail = ERROR_MESSAGES.get(label, "the converter could not read the file.")
        return f"{name} could not be converted: {detail} (reader code {code}, {label})"
    if _MEMORY_FAILURE.search(output or ""):
        return (f"{name} could not be converted: the converter ran out of memory. Reduce the model's size and "
                f"run the conversion again.")
    if code is None and isinstance(returncode, int) and returncode > 0:
        code = returncode
    if code is not None:
        return f"{name} could not be converted: the converter failed with code {code}."
    return f"{name} could not be converted: the converter failed."


def no_geometry_message(name, extension, unresolved_count, options):
    """The failure of a conversion that exited cleanly and wrote no mesh and no curve."""
    parts = [f"{name} was converted but holds no geometry: the converter wrote no mesh and no curve."]
    if unresolved_count:
        parts.append(f"{unresolved_count} files of the asset folder could not be staged next to it, so an "
                     f"assembly may be missing its components; the run's results list them.")
    elif family(extension) in (FAMILY_NATIVE, FAMILY_REVIT) and extension in (".iam", ".asm", ".catproduct",
                                                                             ".sldasm", ".jt", ".rvt"):
        parts.append("If this is an assembly, upload its component files into the same asset folder.")
    if (extension or "").lower() in (".dwg", ".dxf") and (options or {}).get("cadCurves") != "on":
        parts.append("A 2D drawing holds curves only: set CAD_CURVES to on to convert them.")
    return " ".join(parts)
