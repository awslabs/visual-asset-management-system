#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""H1 regression corpus (P10a review round 1): hostile files must end their item as a bounded skip, or decode with
the envelope only, within a memory and a time bound. Each case runs in its own process under an address-space
limit (``RLIMIT_AS``) and a timeout; the child reports its peak resident memory, which the test bounds well below
the extract Lambda's 4,096 MB."""

import io
import json
import os
import resource
import struct
import subprocess
import sys

import pytest

pytestmark = pytest.mark.unit

TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
CHILD = os.path.join(TESTS_DIR, "sysdata_catalog_hostile_child.py")
ADDRESS_SPACE_BYTES = 6 * 1024 ** 3
PEAK_RSS_MB = 1024
WALL_SECONDS = 60
MCAP_MAGIC = b"\x89MCAP0\r\n"


def run_child(path, relative_key, table, seconds=60.0, mode="extract"):
    def limit():
        resource.setrlimit(resource.RLIMIT_AS, (ADDRESS_SPACE_BYTES, ADDRESS_SPACE_BYTES))
    completed = subprocess.run([sys.executable, CHILD, str(path), relative_key, json.dumps(table), str(seconds),
                                mode],
                               capture_output=True, text=True, timeout=WALL_SECONDS, preexec_fn=limit)
    lines = [line for line in completed.stdout.splitlines() if line.startswith("{")]
    assert lines, completed.stderr[-2000:]
    outcome = json.loads(lines[-1])
    assert outcome["status"] != "RAISED", outcome
    assert outcome["maxrss_mb"] < PEAK_RSS_MB, outcome
    return outcome


def table(name, fmt, columns, match, **extra):
    value = {"name": name, "source": "extract", "format": fmt, "location": "data/", "match": match,
             "columns": [{"name": n, "type": t} for n, t in columns]}
    value.update(extra)
    return value


def mcap_bytes(channels):
    from mcap.writer import Writer
    sink = io.BytesIO()
    writer = Writer(sink)
    writer.start(profile="", library="x")
    for topic, name, encoding, data, messages in channels:
        schema_id = writer.register_schema(name=name, encoding=encoding, data=data)
        channel = writer.register_channel(topic=topic, message_encoding="cdr", schema_id=schema_id)
        for index, (log_time, payload) in enumerate(messages):
            writer.add_message(channel_id=channel, log_time=log_time, data=payload, publish_time=log_time,
                               sequence=index)
    writer.finish()
    return sink.getvalue()


MCAP_TABLE = table("t", "mcap", [("n", "int")], ["*.mcap"], topics=["/t"])
CDR_MESSAGE = b"\x00\x01\x00\x00" + struct.pack("<i", 5)
SEP = b"=" * 80


def test_parquet_dictionary_bomb(tmp_path):
    import pyarrow as pa
    import pyarrow.parquet as pq
    path = tmp_path / "dictbomb.parquet"
    values = pa.DictionaryArray.from_arrays(pa.array([0] * 32768, pa.int32()), pa.array(["z" * (1 << 20)]))
    pq.write_table(pa.table({"a": values}), path, compression="zstd", use_dictionary=True)
    assert os.path.getsize(path) < 4096
    outcome = run_child(path, "/dictbomb.parquet", table("t", "parquet", [("a", "string")], ["*.parquet"]))
    assert (outcome["status"], outcome["reason"]) == ("skipped", "extractLimitExceeded")


def test_parquet_page_bomb(tmp_path):
    import pyarrow as pa
    import pyarrow.parquet as pq
    path = tmp_path / "pagebomb.parquet"
    rows = 262144
    pq.write_table(pa.table({"a": pa.array(["q" * 1024] * rows)}), path, compression="zstd", use_dictionary=False,
                   data_page_size=1 << 30, row_group_size=rows, write_batch_size=rows)
    outcome = run_child(path, "/pagebomb.parquet", table("t", "parquet", [("a", "string")], ["*.parquet"]))
    assert (outcome["status"], outcome["reason"]) == ("skipped", "extractLimitExceeded")


@pytest.mark.parametrize("name,definition", [
    ("emptybomb", b"pkg/Empty[16777216] e\nint32 n\n" + SEP + b"\nMSG: pkg/Empty\n"),
    ("emptynest", b"pkg/Mid[16777216] m\nint32 n\n" + SEP + b"\nMSG: pkg/Mid\npkg/Empty[16777216] e\n" + SEP
     + b"\nMSG: pkg/Empty\n"),
    ("selfref", b"pkg/Msg[16777216] m\nint32 n\n"),
])
def test_ros2_arrays_of_empty_types_keep_the_envelope(tmp_path, name, definition):
    path = tmp_path / (name + ".mcap")
    path.write_bytes(mcap_bytes([("/t", "pkg/Msg", "ros2msg", definition, [(i, CDR_MESSAGE) for i in range(50)])]))
    outcome = run_child(path, "/" + name + ".mcap", MCAP_TABLE)
    assert outcome["status"] == "ok" and outcome["rows"] == 50 and outcome["seconds"] < 10


def test_mcap_schema_flood(tmp_path):
    out = io.BytesIO()
    out.write(MAGIC := MCAP_MAGIC)
    header = struct.pack("<I", 0) + struct.pack("<I", 0)
    out.write(struct.pack("<BQ", 1, len(header)) + header)
    data = b"x" * 65000
    for index in range(300):
        body = (struct.pack("<H", index + 1) + struct.pack("<I", 1) + b"n" + struct.pack("<I", 7) + b"ros2msg"
                + struct.pack("<I", len(data)) + data)
        out.write(struct.pack("<BQ", 3, len(body)) + body)
    out.write(struct.pack("<BQ", 2, 20) + b"\x00" * 20)
    out.write(MAGIC)
    path = tmp_path / "flood.mcap"
    path.write_bytes(out.getvalue())
    outcome = run_child(path, "/flood.mcap", MCAP_TABLE)
    assert (outcome["status"], outcome["reason"]) == ("skipped", "unreadableFile")


def _varint(number):
    out = b""
    while True:
        byte = number & 0x7f
        number >>= 7
        if number:
            out += bytes([byte | 0x80])
        else:
            return out + bytes([byte])


def test_protobuf_descriptor_chain_and_packed_bomb(tmp_path):
    from google.protobuf import descriptor_pb2 as d
    files = []
    for index in range(800):
        fd = d.FileDescriptorProto(name="f%d.proto" % index, package="p%d" % index, syntax="proto3")
        fd.message_type.add(name="M")
        if index:
            fd.dependency.append("f%d.proto" % (index - 1))
        files.append(fd)
    files.reverse()
    chain = d.FileDescriptorSet(file=files).SerializeToString()
    path = tmp_path / "chain.mcap"
    path.write_bytes(mcap_bytes([("/t", "p0.M", "protobuf", chain, [(1, b"")])]))
    outcome = run_child(path, "/chain.mcap", table("t", "mcap", [("x", "int")], ["*.mcap"], topics=["/t"]))
    assert outcome["status"] == "ok" and outcome["seconds"] < 5

    fd = d.FileDescriptorProto(name="p.proto", package="v", syntax="proto3")
    message = fd.message_type.add(name="M")
    message.field.add(name="vals", number=1, type=d.FieldDescriptorProto.TYPE_INT32,
                      label=d.FieldDescriptorProto.LABEL_REPEATED)
    packed = b"\xff\xff\x01" * 3_000_000
    payload = b"\x0a" + _varint(len(packed)) + packed
    path = tmp_path / "packed.mcap"
    path.write_bytes(mcap_bytes([("/t", "v.M", "protobuf", d.FileDescriptorSet(file=[fd]).SerializeToString(),
                                  [(1, payload)])]))
    outcome = run_child(path, "/packed.mcap", table("t", "mcap", [("vals", "array<int>")], ["*.mcap"],
                                                    topics=["/t"]))
    assert outcome["status"] == "ok"


def test_csv_without_newlines_is_bounded(tmp_path):
    path = tmp_path / "oneline.csv"
    with open(path, "wb") as handle:
        handle.write(b"a,b\n")
        block = b"x" * (1 << 20)
        for _ in range(40):
            handle.write(block)
    outcome = run_child(path, "/oneline.csv", table("t", "csv", [("a", "string"), ("b", "string")], ["*.csv"]))
    assert (outcome["status"], outcome["reason"]) == ("skipped", "extractLimitExceeded")


def test_a_wide_csv_header_is_linear_and_bounded(tmp_path):
    path = tmp_path / "wide.csv"
    width = 16000
    path.write_text(",".join("c%d" % i for i in range(width)) + "\n" + ",".join("1" for _ in range(width)) + "\n")
    outcome = run_child(path, "/wide.csv", table("t", "csv", [("c1", "int")], ["*.csv"]))
    assert outcome["status"] == "ok" and outcome["seconds"] < 5
    path.write_text(",".join("c%d" % i for i in range(40000)) + "\n")
    outcome = run_child(path, "/wide.csv", table("t", "csv", [("c1", "int")], ["*.csv"]))
    assert (outcome["status"], outcome["reason"]) == ("skipped", "extractLimitExceeded")
    assert outcome["seconds"] < 5


def test_a_lone_surrogate_is_a_null_value_not_a_failed_item(tmp_path):
    path = tmp_path / "weird.jsonl"
    path.write_bytes(b'{"a":"\\ud800 lone","b":1}\n{"a":"ok","b":2}\n')
    outcome = run_child(path, "/weird.jsonl", table("t", "jsonl", [("a", "string"), ("b", "bigint")], ["*.jsonl"]))
    assert outcome["status"] == "ok" and outcome["rows"] == 2


def test_the_item_deadline_is_read_inside_a_message(tmp_path):
    """One large array decodes under the element budget's guard: with no time left the item ends at once."""
    count = 1_000_000
    payload = b"\x00\x01\x00\x00" + struct.pack("<I", count) + b"\x00" * (8 * count)
    path = tmp_path / "floats.mcap"
    path.write_bytes(mcap_bytes([("/t", "pkg/Msg", "ros2msg", b"float64[] v\n", [(1, payload)])]))
    outcome = run_child(path, "/floats.mcap", table("t", "mcap", [("v", "array<double>")], ["*.mcap"],
                                                     topics=["/t"]), seconds=0.0)
    assert (outcome["status"], outcome["reason"]) == ("failed", "extractTimeout")


def test_the_in_place_check_reads_a_bounded_header_line(tmp_path):
    """Review round 2 M2: the in-place CSV check read the whole first line (800 MiB newline-free: 1,682 MB)."""
    path = tmp_path / "inplace.csv"
    with open(path, "wb") as handle:
        block = b"a" * (1 << 20)
        for _ in range(64):
            handle.write(block)
    in_place = dict(table("t", "csv", [("a", "string")], ["*.csv"]), source="inPlace")
    outcome = run_child(path, "/inplace.csv", in_place, mode="inPlaceCheck")
    assert (outcome["status"], outcome["reason"]) == ("skipped", "extractLimitExceeded")
    assert outcome["maxrss_mb"] < 300 and outcome["seconds"] < 5


def test_identical_csv_headers_are_named_in_linear_time(tmp_path):
    """Review round 2 L2: 16,000 copies of one header name took 19.7 s."""
    path = tmp_path / "same.csv"
    width = 16000
    path.write_text(",".join("Same Name" for _ in range(width)) + "\n" + ",".join("1" for _ in range(width)) + "\n")
    outcome = run_child(path, "/same.csv", table("t", "csv", [("same_name", "int")], ["*.csv"]))
    assert outcome["status"] == "ok" and outcome["seconds"] < 5


def _bag_field(name, value):
    return struct.pack("<I", len(name) + 1 + len(value)) + name + b"=" + value


def _bag_record(fields, data):
    header = b"".join(_bag_field(k, v) for k, v in fields)
    return struct.pack("<I", len(header)) + header + struct.pack("<I", len(data)) + data


def test_bag_definitions_are_bounded_in_all(tmp_path):
    """Review round 2 L3: 3,000 distinct 160 KB definitions held 1,557 MB. The definitions of one file are bounded
    in all, as MCAP schema records are."""
    count, fields = 200, 11000
    connections = []
    for i in range(count):
        definition = b"".join(b"int32 f%d\n" % (j + i * fields) for j in range(fields))
        connections.append(_bag_record([(b"op", b"\x07"), (b"conn", struct.pack("<I", i)), (b"topic", b"/t")],
                                       _bag_field(b"topic", b"/t") + _bag_field(b"type", b"pkg/Msg%d" % i)
                                       + _bag_field(b"message_definition", definition)))
    magic = b"#ROSBAG V2.0\n"
    first = _bag_record([(b"op", b"\x03"), (b"index_pos", struct.pack("<Q", 0)),
                         (b"conn_count", struct.pack("<I", count)), (b"chunk_count", struct.pack("<I", 0))], b" " * 40)
    first = _bag_record([(b"op", b"\x03"), (b"index_pos", struct.pack("<Q", len(magic) + len(first))),
                         (b"conn_count", struct.pack("<I", count)), (b"chunk_count", struct.pack("<I", 0))], b" " * 40)
    path = tmp_path / "flood.bag"
    path.write_bytes(magic + first + b"".join(connections))
    outcome = run_child(path, "/flood.bag", table("t", "bag", [("n", "int")], ["*.bag"], topics=["/t"]))
    assert (outcome["status"], outcome["reason"]) == ("skipped", "unreadableFile")
    assert outcome["maxrss_mb"] < 600
