#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The launcher's copy of what the native CAD target accepts and how large an input it admits.

The launcher Lambdas are a separate code asset from the container image, so the extension sets, the memory
factors and the refusal text of ``lambdaContainer/cad_formats.py`` are repeated here, and
``lambdaContainer/tests/test_3dbasic_cad_drift.py`` holds the two copies equal (the same arrangement as the
job-size ladder in ``computeTier.py``). A change to one without the other fails that test.

``route`` answers, for the input of a run, whether it goes to the native CAD job definition, and refuses
(with a message that names the configuration key) a CAD input the deployment does not accept.
"""

import os
import re

NATIVE_CAD_EXTENSIONS = frozenset({
    ".prt", ".asm",
    ".jt",
    ".catpart", ".catproduct", ".cgr",
    ".sldprt", ".sldasm",
    ".ipt", ".iam",
    ".par", ".psm",
    ".x_t", ".x_b", ".xmt_txt", ".xmt_bin",
    ".sat", ".sab",
    ".dgn",
    ".ifc",
    ".igs", ".iges",
})
AUTOCAD_REVIT_EXTENSIONS = frozenset({".dwg", ".dxf", ".rvt", ".rfa"})
REVIT_EXTENSIONS = frozenset({".rvt", ".rfa"})
ALL_CAD_EXTENSIONS = NATIVE_CAD_EXTENSIONS | AUTOCAD_REVIT_EXTENSIONS

# Creo writes a new version on every save. No upper bound is documented, so six digits are accepted here and
# by the template filter (``tests/test_3dbasic_cad_templates.py`` holds the bound equal).
CREO_VERSION_MAX_DIGITS = 6
_CREO_VERSIONED = re.compile(r"\.(prt|asm)\.[0-9]{1,%d}$" % CREO_VERSION_MAX_DIGITS, re.IGNORECASE)

FAMILY_NATIVE = "native"
FAMILY_AUTOCAD = "autocad"
FAMILY_REVIT = "revit"
FAMILY_LABELS = {FAMILY_NATIVE: "native CAD", FAMILY_AUTOCAD: "AutoCAD", FAMILY_REVIT: "Revit"}

NATIVE_CAD_CONFIG_KEY = "app.pipelines.useConversion3dBasic.nvidiaCadConverter.enabled"
AUTOCAD_REVIT_CONFIG_KEY = "app.pipelines.useConversion3dBasic.nvidiaCadConverter.enableAutoCadRevitInput"

# The template a CAD input must be converted with. A CAD template writes ``cadTemplate`` (the kind below) into
# the run's configuration, a literal in its ``configBody``; the template files and these names are held equal
# by ``lambdaContainer/tests/test_3dbasic_cad_drift.py``. The pipeline-level input filter of the bundle holds no
# CAD extension, so the core's execute check already refuses a CAD file under another template; this check is the
# second one, for a run that reaches the launcher by another route (a custom template body, a direct invocation).
TEMPLATE_KEY = "cadTemplate"
TEMPLATE_NATIVE = "native"
TEMPLATE_AUTOCAD_REVIT = "autocad-revit"
TEMPLATE_NAMES = {
    TEMPLATE_NATIVE: "Native CAD to USD",
    TEMPLATE_AUTOCAD_REVIT: "AutoCAD and Revit to USD",
}

GIB = 1024 ** 3
MB = 1024 ** 2
BASE_MEMORY_BYTES = 1536 * MB
NATIVE_MEMORY_FACTOR = 50
AUTOCAD_MEMORY_FACTOR = 50
REVIT_MEMORY_FACTOR = 75
MEMORY_FACTORS = {
    FAMILY_NATIVE: NATIVE_MEMORY_FACTOR,
    FAMILY_AUTOCAD: AUTOCAD_MEMORY_FACTOR,
    FAMILY_REVIT: REVIT_MEMORY_FACTOR,
}
MEMORY_USABLE_FRACTION = 0.9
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


class CadRefused(ValueError):
    """A CAD input this deployment does not accept, or one no permitted job size can convert; the message
    is the run's error."""


def cad_extension(name):
    """The lower-case CAD extension of a file name or key; a versioned Creo name (``a.prt.16``) gives
    ``.prt``."""
    lowered = os.path.basename(str(name or "")).lower()
    versioned = _CREO_VERSIONED.search(lowered)
    if versioned:
        return "." + versioned.group(1)
    return os.path.splitext(lowered)[1]


def family(extension):
    extension = (extension or "").lower()
    if extension in REVIT_EXTENSIONS:
        return FAMILY_REVIT
    if extension in AUTOCAD_REVIT_EXTENSIONS:
        return FAMILY_AUTOCAD
    if extension in NATIVE_CAD_EXTENSIONS:
        return FAMILY_NATIVE
    return None


def is_enabled(value):
    return str(value).strip().lower() == "true"


def route(name, native_enabled, autocad_revit_enabled):
    """``True`` when the input of this name goes to the native CAD job definition, ``False`` when it is not
    a CAD file (the run takes the existing path). Raises ``CadRefused``, naming the configuration key, for
    a CAD file the deployment does not accept."""
    extension = cad_extension(name)
    fam = family(extension)
    if fam is None:
        return False
    if not is_enabled(native_enabled):
        raise CadRefused(
            f"{os.path.basename(name)} was not converted: native CAD input is not enabled in this deployment. "
            f"An administrator can set {NATIVE_CAD_CONFIG_KEY} to true (it needs the AWS Batch tier) in the "
            f"deployment configuration and deploy again.")
    if extension in AUTOCAD_REVIT_EXTENSIONS and not is_enabled(autocad_revit_enabled):
        raise CadRefused(
            f"{os.path.basename(name)} was not converted: DWG, DXF and Revit input is not enabled in this "
            f"deployment. An administrator can set {AUTOCAD_REVIT_CONFIG_KEY} to true in the deployment "
            f"configuration and deploy again.")
    return True


def required_template(extension):
    """The kind of template that converts this CAD extension, ``None`` for a file that is not CAD."""
    if (extension or "").lower() in AUTOCAD_REVIT_EXTENSIONS:
        return TEMPLATE_AUTOCAD_REVIT
    if (extension or "").lower() in NATIVE_CAD_EXTENSIONS:
        return TEMPLATE_NATIVE
    return None


def check_template(name, extension, configuration):
    """Raise ``CadRefused``, naming the template that converts this format, when the run's configuration does not
    come from it. ``configuration`` is the parsed input configuration of the run (``None`` when it could not be
    read)."""
    needed = required_template(extension)
    if needed is None:
        return
    chosen = configuration.get(TEMPLATE_KEY) if isinstance(configuration, dict) else None
    if chosen != needed:
        raise CadRefused(
            f"{os.path.basename(name)} was not converted: {extension} files are converted only by the "
            f"'{TEMPLATE_NAMES[needed]}' template, and this run uses another configuration. Run the workflow again "
            f"and choose the '{TEMPLATE_NAMES[needed]}' template.")


def memory_limit_bytes(extension, task_memory_bytes):
    """The largest input in bytes of this extension's family the task memory admits."""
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


def _mb(value):
    """Megabytes with the exact byte count, so a size and a limit that round alike still differ."""
    return f"{value / MB:,.1f} MB ({value:,} bytes)"


def refusal_text(name, extension, size_bytes, limit_bytes, largest_vcpu, largest_gib):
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
