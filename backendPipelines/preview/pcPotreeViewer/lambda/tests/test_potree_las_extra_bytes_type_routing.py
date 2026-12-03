#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""A LAS/LAZ input with an Extra Bytes data type PotreeConverter has no handler for goes through PDAL (#1222).

PotreeConverter's chunker (createAttributeHandlers in chunker_countsort_laszip.cpp) picks a reader for an
Extra Bytes attribute by its base type and calls it through an empty std::function when the type is
UNDEFINED, which is what data type 0 (undocumented extra bytes) maps to: the run ends with
std::bad_function_call and no preview. lasTypeInfo exits on a data type above 30. The routing reads each
descriptor's data type (byte 2) along with the #783 text check, and PDAL, which reads these files, rewrites
the file first. Reuses the builders of ``test_potree_las_extra_bytes_routing`` (same directory)."""

import os
import struct
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_potree_las_extra_bytes_routing as base  # noqa: E402


def typed(data_type, **kwargs):
    record = bytearray(base.descriptor(**kwargs))
    record[2] = data_type
    return bytes(record)


def file_with(*descriptors):
    return base.las_file([base.extra_bytes_vlr(*descriptors), base.LAZIP_VLR])


def _walk(data):
    las = base._las()
    first, last = las.vlr_block_range(data[:las.HEADER_PREFIX_BYTES])
    return las.has_unreadable_extra_bytes_type(data[first:last + 1], struct.unpack_from("<I", data, 100)[0])


@pytest.mark.unit
class TestDataTypeCheck:
    @pytest.mark.parametrize("data_type", [0, 31, 100, 255])
    def test_a_type_without_a_handler_is_flagged(self, data_type):
        assert _walk(file_with(base.descriptor(), typed(data_type))) is True

    @pytest.mark.parametrize("data_type", [1, 5, 9, 10, 11, 20, 21, 30])
    def test_every_type_potree_maps_is_not_flagged(self, data_type):
        assert _walk(file_with(typed(data_type))) is False

    def test_the_type_check_does_not_read_the_text_fields(self):
        assert _walk(file_with(base.descriptor(description=b"D" * 32))) is False

    def test_the_text_check_does_not_read_the_type(self):
        las = base._las()
        data = file_with(typed(0))
        first, last = las.vlr_block_range(data[:las.HEADER_PREFIX_BYTES])
        assert las.has_unterminated_extra_bytes_text(data[first:last + 1], 2) is False

    def test_a_malformed_block_is_none(self):
        las = base._las()
        assert las.has_unreadable_extra_bytes_type(base.extra_bytes_vlr(typed(0))[:30], 1) is None


@pytest.mark.unit
class TestRouting:
    def test_an_undocumented_extra_bytes_file_is_flagged_in_the_routing_facts(self):
        facts = base._las().read_routing_facts(base.ranged_s3(file_with(typed(0))), "b", "k.laz")
        assert facts == {"pointFormat": 2, "unterminatedExtraBytes": True}

    def test_a_file_with_only_handled_types_keeps_the_direct_path(self):
        facts = base._las().read_routing_facts(base.ranged_s3(file_with(typed(5), typed(10))), "b", "k.laz")
        assert facts == {"pointFormat": 2}

    def test_construct_pipeline_sends_a_flagged_file_through_pdal(self):
        construct = base._construct()
        event = base._construct_event(inputLasUnterminatedExtraBytes=True)
        assert construct.las_input_needs_pdal(event) is True
