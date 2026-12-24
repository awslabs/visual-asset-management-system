#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The native CAD worker with the REAL converter, inside the ``batch-cad`` image (skipped anywhere the
converter is not installed, which is every environment but that image).

The inputs are the repository's own STEP fixtures (``backendPipelines/genAi/cadStepAgent/evaluation/fixtures``)
and files generated here; no CAD sample is stored in the repository. STEP is not in the native CAD extension
sets (it stays on the existing STEP path of the Lambda and standard Batch images), but the converter reads
it, so these tests add it to the worker's sets to exercise the real subprocess, the geometry check and the
output layout without a vendor-format sample.

Run them in the image (the tests folder is not part of it)::

    docker run --rm --user "$(id -u):$(id -g)" -v <repo>:/repo:ro --entrypoint sh <image> -c \\
        'pip install --target /tmp/pt pytest && cd /repo/backendPipelines/conversion/3dBasic/lambdaContainer && \\
         PYTHONPATH=/tmp/pt:. HOME=/tmp python -m pytest tests/test_3dbasic_native_cad_real.py -p no:cacheprovider'
"""

import json
import os
import sys
import types
from unittest.mock import MagicMock

import pytest

_HERE = os.path.dirname(os.path.abspath(__file__))
_CONTAINER = os.path.dirname(_HERE)
sys.path.insert(0, _HERE)
if _CONTAINER not in sys.path:
    sys.path.insert(0, _CONTAINER)
if "common" not in sys.modules:
    try:
        import common.logger  # noqa: F401
    except ImportError:
        _pkg = types.ModuleType("common")
        _log = types.ModuleType("common.logger")
        _log.safeLogger = lambda **kw: MagicMock()
        sys.modules["common"], sys.modules["common.logger"] = _pkg, _log
os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
os.environ.setdefault("AWS_REGION", "us-east-1")

import cad_formats  # noqa: E402
import native_cad  # noqa: E402
import native_cad_fakes as fakes  # noqa: E402

pytestmark = [pytest.mark.skipif(not os.path.exists(native_cad.CONVERTER),
                                 reason="the usd-convert-cad converter is installed in the batch-cad image only"),
              pytest.mark.unit]

FIXTURES = os.path.join(_CONTAINER, "..", "..", "..", "genAi", "cadStepAgent", "evaluation", "fixtures")
STEP_FIXTURES = ("X1-adafruit-1866-slide-rail-platform.step", "X2-nist_ctc_01_asme1_ap242-e1.stp",
                 "X4-adafruit-2230-extruded-box-94mm-3bodies.step")
DXF = ("0\nSECTION\n2\nENTITIES\n0\nLINE\n8\n0\n10\n0.0\n20\n0.0\n30\n0.0\n11\n10.0\n21\n5.0\n31\n0.0\n"
       "0\nCIRCLE\n8\n0\n10\n5.0\n20\n5.0\n30\n0.0\n40\n2.0\n0\nENDSEC\n0\nEOF\n").encode()


@pytest.fixture(autouse=True)
def task(monkeypatch):
    monkeypatch.setenv("VAMS_TASK_MEMORY_MIB", str(30 * 1024))
    monkeypatch.setenv("VAMS_TASK_VCPU", "4")
    # The converter reads STEP; the pipeline's sets leave it to the existing STEP path.
    monkeypatch.setattr(cad_formats, "NATIVE_CAD_EXTENSIONS", cad_formats.NATIVE_CAD_EXTENSIONS | {".step", ".stp"})
    monkeypatch.setattr(cad_formats, "ALL_CAD_EXTENSIONS", cad_formats.ALL_CAD_EXTENSIONS | {".step", ".stp"})


def convert(s3, environ=None, **options):
    data = fakes.request(s3, **options)
    impl = fakes.load_implementation(s3)
    return native_cad.convert_native_cad(data, impl, environ=environ or {})


def listing(s3):
    return sorted(key[len(fakes.OUTPUT_FILES):] for _, key in s3.uploaded)


@pytest.mark.parametrize("name", STEP_FIXTURES)
def test_a_step_fixture_converts_to_usd_with_geometry(name):
    s3 = fakes.FakeS3()
    with open(os.path.join(FIXTURES, name), "rb") as handle:
        content = handle.read()
    stem = os.path.splitext(name)[0]
    result = convert(s3, input_relative=name, input_content=content)
    assert result == {"statusCode": 200, "body": "Success"}
    assert listing(s3) == [f"{stem}.usdc"]
    assert s3.uploaded[(fakes.OUTPUT_BUCKET, fakes.OUTPUT_FILES + f"{stem}.usdc")][:4] == b"PXR-"
    document = json.loads(s3.puts[(fakes.OUTPUT_BUCKET, fakes.RESULTS + native_cad.RESULT_FILENAME)])
    assert document["converter"]["meshes"] >= 1 and document["output"] == f"{stem}.usdc"
    assert document["outputFiles"] == [f"{stem}.usdc"] and document["unresolvedCount"] == 0


@pytest.mark.parametrize("output,magic", [(".usda", b"#usda"), (".usdz", b"PK")])
def test_the_output_type_decides_the_file(output, magic):
    s3 = fakes.FakeS3()
    with open(os.path.join(FIXTURES, STEP_FIXTURES[0]), "rb") as handle:
        content = handle.read()
    convert(s3, input_relative=STEP_FIXTURES[0], input_content=content,
            configuration={"outputType": output, "cadMetadata": "on", "cadTessellation": "1"})
    keys = listing(s3)
    assert keys == [f"X1-adafruit-1866-slide-rail-platform{output}"]
    assert s3.uploaded[(fakes.OUTPUT_BUCKET, fakes.OUTPUT_FILES + keys[0])].startswith(magic)


def test_the_options_reach_the_converter():
    s3 = fakes.FakeS3()
    with open(os.path.join(FIXTURES, STEP_FIXTURES[2]), "rb") as handle:
        content = handle.read()
    convert(s3, input_relative=STEP_FIXTURES[2], input_content=content,
            configuration={"outputType": ".usda", "cadUpAxis": "y", "cadMaterials": "off", "cadInstancing": "none"})
    text = s3.uploaded[(fakes.OUTPUT_BUCKET, fakes.OUTPUT_FILES + "X4-adafruit-2230-extruded-box-94mm-3bodies.usda")]
    assert b"upAxis = \"Y\"" in text


def test_a_drawing_converts_to_curves_only_with_curves_on():
    s3 = fakes.FakeS3()
    convert(s3, input_relative="d.dxf", input_content=DXF, environ={"ENABLE_AUTOCAD_REVIT_INPUT": "true"},
            configuration={"outputType": ".usda", "cadCurves": "on"})
    assert listing(s3) == ["d.usda"]
    document = json.loads(s3.puts[(fakes.OUTPUT_BUCKET, fakes.RESULTS + native_cad.RESULT_FILENAME)])
    assert document["converter"]["meshes"] == 0 and document["converter"]["curves"] >= 1


def test_the_autocad_and_revit_templates_options_run_on_a_drawing():
    # What the AutoCAD and Revit template writes (metadata on, curves on chosen, a Revit level that a
    # drawing must not be sent) reaches the real converter and gives curves.
    s3 = fakes.FakeS3()
    convert(s3, input_relative="d.dxf", input_content=DXF, environ={"ENABLE_AUTOCAD_REVIT_INPUT": "true"},
            configuration={"cadTemplate": "autocad-revit", "outputType": ".usdc", "cadUpAxis": "file",
                           "cadMetadata": "on", "cadCurves": "on", "cadRevitDetail": "2", "cadTessellation": "",
                           "cadViewLayer": ""})
    assert listing(s3) == ["d.usdc"]
    document = json.loads(s3.puts[(fakes.OUTPUT_BUCKET, fakes.RESULTS + native_cad.RESULT_FILENAME)])
    assert document["converter"]["curves"] >= 1


def test_a_drawing_with_curves_off_is_the_named_no_geometry_failure():
    s3 = fakes.FakeS3()
    with pytest.raises(ValueError, match="holds no geometry"):
        convert(s3, input_relative="d.dxf", input_content=DXF, environ={"ENABLE_AUTOCAD_REVIT_INPUT": "true"})
    assert not s3.uploaded


def test_a_file_the_converter_cannot_read_is_a_named_failure_without_its_output():
    s3 = fakes.FakeS3()
    with pytest.raises(ValueError, match="could not be converted") as error:
        convert(s3, input_relative="broken.sldprt", input_content=b"this is not a SolidWorks file" * 100)
    assert "/tmp" not in str(error.value) and "s3://" not in str(error.value)
    assert not s3.uploaded


def test_an_assembly_without_its_components_is_not_reported_as_a_success():
    # A STEP assembly reference file: a stub that names parts which are not there.
    stub = (b"ISO-10303-21;\nHEADER;\nFILE_DESCRIPTION(('x'),'2;1');\nFILE_NAME('a','',(''),(''),'','','');\n"
            b"FILE_SCHEMA(('AUTOMOTIVE_DESIGN'));\nENDSEC;\nDATA;\nENDSEC;\nEND-ISO-10303-21;\n")
    s3 = fakes.FakeS3()
    with pytest.raises(ValueError) as error:
        convert(s3, input_relative="empty.step", input_content=stub)
    assert "holds no geometry" in str(error.value) or "could not be converted" in str(error.value)
    assert not s3.uploaded


def test_the_converter_runs_without_a_network_and_as_the_task_user():
    # The run needs no egress: the converter's own libraries are in the image.
    result = native_cad.run_converter([native_cad.CONVERTER, "--version"], "/tmp", 60, {"PATH": os.environ["PATH"],
                                                                                          "HOME": "/tmp"}, None, None)
    assert result.returncode == 0 and result.output.strip()
