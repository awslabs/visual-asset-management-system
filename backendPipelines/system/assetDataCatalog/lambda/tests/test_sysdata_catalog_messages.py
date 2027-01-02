#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""Decode bounds of catalogMessages and the extractor's deadline and memory guard (``_Deadline``)."""

import random
import string
import struct

import pytest

from sysdata_catalog_harness import load_local

pytestmark = pytest.mark.unit


def messages():
    return load_local("catalogMessages")


def test_the_element_budget_refuses_before_it_builds_and_runs_the_guard():
    module = messages()
    calls = []
    budget = module.ElementBudget(limit=200000, check=lambda: calls.append(1))
    budget.charge(module.CHECK_EVERY_ELEMENTS)
    assert calls == [1]
    with pytest.raises(module.MessageDecodeError):
        budget.charge(10 ** 9)
    assert budget.used == module.CHECK_EVERY_ELEMENTS


def test_an_array_of_an_empty_type_fails_at_its_count():
    module = messages()
    text = "pkg/Empty[16777216] e\nint32 n\n" + "=" * 80 + "\nMSG: pkg/Empty\n"
    decoder = module.ChannelDecoder("pkg/Msg", "ros2msg", text.encode())
    with pytest.raises(module.MessageDecodeError):
        decoder.decode(b"\x00\x01\x00\x00" + struct.pack("<i", 5), module.ElementBudget())


def test_a_guard_error_inside_a_decode_is_not_swallowed():
    module = messages()

    class Stop(Exception):
        pass

    def check():
        raise Stop()
    decoder = module.ChannelDecoder("pkg/Msg", "ros2msg", b"float64[] v\n")
    count = module.CHECK_EVERY_ELEMENTS + 1
    payload = b"\x00\x01\x00\x00" + struct.pack("<I", count) + b"\x00" * (8 * count)
    with pytest.raises(Stop):
        decoder.decode(payload, module.ElementBudget(check=check))


def test_the_linear_name_rule_equals_inference():
    module = messages()
    inference = load_local("catalogInference")
    generator = random.Random(7)
    alphabet = string.ascii_letters + string.digits + "_ -.é"
    for _ in range(50):
        raws = ["".join(generator.choice(alphabet) for _ in range(generator.randint(0, 6))) for _ in range(40)]
        raws += raws[:10]
        taken_a, taken_b = {"relative_key"}, {"relative_key"}
        for position, raw in enumerate(raws, start=1):
            a = module.sanitise_name_linear(raw, taken_a, position)
            b = inference.sanitise_column_name(raw, taken_b, position)
            assert a == b
            taken_a.add(a)
            taken_b.add(b)


def test_protobuf_files_resolve_in_one_pass_and_are_capped():
    from google.protobuf import descriptor_pb2 as d
    module = messages()

    def chain(count):
        files = []
        for index in range(count):
            fd = d.FileDescriptorProto(name="f%d.proto" % index, package="p%d" % index, syntax="proto3")
            fd.message_type.add(name="M").field.add(name="x", number=1, type=d.FieldDescriptorProto.TYPE_INT32,
                                                   label=d.FieldDescriptorProto.LABEL_OPTIONAL)
            if index:
                fd.dependency.append("f%d.proto" % (index - 1))
            files.append(fd)
        files.reverse()
        return d.FileDescriptorSet(file=files).SerializeToString()
    ok = module.ChannelDecoder("p0.M", "protobuf", chain(module.PROTOBUF_FILES_LIMIT))
    assert [c[0] for c in ok.columns] == ["x"]
    capped = module.ChannelDecoder("p0.M", "protobuf", chain(module.PROTOBUF_FILES_LIMIT + 1))
    assert capped.columns == []


def test_a_schema_above_its_byte_bound_keeps_the_envelope():
    module = messages()
    big = b"float64 x\n" + b"# pad\n" * (module.SCHEMA_BYTES_LIMIT // 6 + 1)
    assert module.ChannelDecoder("pkg/Msg", "ros2msg", big).columns == []


def test_json_messages_are_bounded():
    module = messages()
    decoder = module.ChannelDecoder("Imu", "jsonschema", b'{"type":"object","properties":{"x":{"type":"number"}}}')
    with pytest.raises(module.MessageDecodeError):
        decoder.decode(b'{"x":' + b" " * module.JSON_MESSAGE_BYTES_LIMIT + b'1}', module.ElementBudget())


def test_the_decoded_budget_follows_the_file():
    extract = load_local("catalogExtract")
    limits = extract.LAMBDA_LIMITS
    assert extract.decoded_budget(limits, 0) == extract.DECODED_FLOOR_BYTES
    assert extract.decoded_budget(limits, 10 ** 9) == extract.DECODED_EXPANSION * 10 ** 9
    assert extract.decoded_budget(limits, 10 ** 13) == limits.decoded_bytes


def test_the_guard_ends_an_item_above_its_memory_ceiling(monkeypatch):
    extract = load_local("catalogExtract")
    guard = extract._Deadline(60.0, memory_bytes=100)
    monkeypatch.setattr(extract, "resident_bytes", lambda: 101)
    with pytest.raises(extract._Skip) as raised:
        guard.check()
    assert raised.value.reason == "extractLimitExceeded"
    assert extract.resident_bytes.__name__ == "<lambda>"


def test_resident_bytes_reads_the_process():
    extract = load_local("catalogExtract")
    assert extract.resident_bytes() > 0


def test_the_lambda_memory_ceiling_is_below_the_function_memory():
    extract = load_local("catalogExtract")
    assert extract.LAMBDA_LIMITS.memory_bytes < 4096 * 1024 * 1024
    assert extract.FARGATE_LIMITS.memory_bytes < 16 * 1024 ** 3
    assert extract.FARGATE_LIMITS.too_large_reason == "fileTooLargeForExtractor"
