#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""In-test generators of ROS 2 ``.db3`` bags (the rosbag2 ``sqlite3`` storage) and of the same recording as MCAP.

The bags are built with the stdlib ``sqlite3`` (test-only) with the table definitions of each rosbag2 schema
version, and with the ``rosbags`` writer (a public ROS 2 bag writer) for a bag a second, independent producer wrote.
Messages are CDR bytes of standard interface types serialised by the ``rosbags`` typestore, so no ROS installation
and no third-party recording is needed. Every file is our own generated output: no customer data, no downloaded
sample."""

import io
import os
import sqlite3
import tempfile
from typing import Dict, List, Optional, Tuple

import numpy as np

ROS2_DEFINITIONS_SEPARATOR = "=" * 80

DDL = {
    1: ["CREATE TABLE topics(id INTEGER PRIMARY KEY AUTOINCREMENT,name TEXT NOT NULL,type TEXT NOT NULL,"
        "serialization_format TEXT NOT NULL);"],
    2: ["CREATE TABLE topics(id INTEGER PRIMARY KEY AUTOINCREMENT,name TEXT NOT NULL,type TEXT NOT NULL,"
        "serialization_format TEXT NOT NULL,offered_qos_profiles TEXT NOT NULL);"],
    3: ["CREATE TABLE topics(id INTEGER PRIMARY KEY AUTOINCREMENT,name TEXT NOT NULL,type TEXT NOT NULL,"
        "serialization_format TEXT NOT NULL,offered_qos_profiles TEXT NOT NULL);"],
    4: ["CREATE TABLE topics(id INTEGER PRIMARY KEY AUTOINCREMENT,name TEXT NOT NULL,type TEXT NOT NULL,"
        "serialization_format TEXT NOT NULL,offered_qos_profiles TEXT NOT NULL,type_description_hash TEXT NOT NULL);"],
}
MESSAGES_DDL = ("CREATE TABLE messages(id INTEGER PRIMARY KEY AUTOINCREMENT,topic_id INTEGER NOT NULL,"
                "timestamp INTEGER NOT NULL, data BLOB NOT NULL);")


def typestore():
    from rosbags.typesys import Stores, get_typestore
    return get_typestore(Stores.ROS2_HUMBLE)


def imu_cdr(sequence: int) -> bytes:
    types = typestore().types
    header = types["std_msgs/msg/Header"](stamp=types["builtin_interfaces/msg/Time"](sec=sequence, nanosec=5),
                                          frame_id="imu_%d" % sequence)
    vector = types["geometry_msgs/msg/Vector3"]
    message = types["sensor_msgs/msg/Imu"](
        header=header, orientation=types["geometry_msgs/msg/Quaternion"](x=0.0, y=0.0, z=0.0, w=1.0),
        orientation_covariance=np.zeros(9), angular_velocity=vector(x=1.5 + sequence, y=2.0, z=3.0),
        angular_velocity_covariance=np.zeros(9), linear_acceleration=vector(x=0.25, y=0.5, z=sequence * 1.0),
        linear_acceleration_covariance=np.zeros(9))
    return bytes(typestore().serialize_cdr(message, "sensor_msgs/msg/Imu"))


def string_cdr(text: str) -> bytes:
    types = typestore().types
    return bytes(typestore().serialize_cdr(types["std_msgs/msg/String"](data=text), "std_msgs/msg/String"))


def image_cdr(width: int, height: int, fill: int = 7) -> bytes:
    types = typestore().types
    header = types["std_msgs/msg/Header"](stamp=types["builtin_interfaces/msg/Time"](sec=3, nanosec=4),
                                          frame_id="cam")
    data = np.full(width * height, fill, dtype=np.uint8)
    message = types["sensor_msgs/msg/Image"](header=header, height=height, width=width, encoding="mono8",
                                             is_bigendian=0, step=width, data=data)
    return bytes(typestore().serialize_cdr(message, "sensor_msgs/msg/Image"))


def custom_cdr(value: int) -> bytes:
    """A message of a type no shipped definition has (``vams_test_msgs/msg/Custom``: ``int32 value``)."""
    return b"\x00\x01\x00\x00" + int(value).to_bytes(4, "little", signed=True)


def definition_text(type_name: str) -> str:
    """The flattened ``ros2msg`` text of a standard type, from the rosbags typestore (an independent source)."""
    return typestore().generate_msgdef(type_name)[0]


# A recording used by the parity tests: (topic, type, [(timestamp ns, CDR bytes)]).
def standard_recording() -> List[Tuple[str, str, List[Tuple[int, bytes]]]]:
    return [
        ("/imu", "sensor_msgs/msg/Imu", [(1_000_000_000 + i, imu_cdr(i)) for i in range(5)]),
        ("/chatter", "std_msgs/msg/String", [(2_000_000_000 + i, string_cdr("hello %d" % i)) for i in range(3)]),
        ("/camera/image_raw", "sensor_msgs/msg/Image", [(3_000_000_000, image_cdr(8, 4))]),
    ]


def db3_bytes(recording: Optional[List[Tuple[str, str, List[Tuple[int, bytes]]]]] = None, schema_version: int = 4,
              distro: Optional[str] = "humble", definitions: Optional[Dict[str, Tuple[str, str]]] = None,
              compress: bool = False, page_size: int = 4096, serialization: Optional[Dict[str, str]] = None,
              extra_sql: Tuple[str, ...] = (), wal: bool = False) -> bytes:
    """A ``.db3`` file. ``definitions`` maps a type to ``(encoding, text)`` and is stored for schema version 4 only;
    ``None`` stores the typestore's text of every type in the recording as ``ros2msg``. ``serialization`` maps a
    topic to its ``serialization_format`` (default ``cdr``). ``compress`` zstd-compresses every message."""
    recording = recording if recording is not None else standard_recording()
    handle, path = tempfile.mkstemp(suffix=".db3")
    os.close(handle)
    os.unlink(path)
    try:
        connection = sqlite3.connect(path)
        connection.execute("PRAGMA page_size=%d" % page_size)
        if wal:
            connection.execute("PRAGMA journal_mode=WAL")
        for statement in DDL[schema_version]:
            connection.execute(statement)
        connection.execute(MESSAGES_DDL)
        connection.execute("CREATE INDEX timestamp_idx ON messages (timestamp ASC);")
        if schema_version >= 3:
            connection.execute("CREATE TABLE schema(schema_version INTEGER PRIMARY KEY,ros_distro TEXT NOT NULL);")
            connection.execute("CREATE TABLE metadata(id INTEGER PRIMARY KEY, metadata_version INTEGER NOT NULL,"
                               "metadata TEXT NOT NULL);")
            connection.execute("INSERT INTO schema(schema_version, ros_distro) VALUES (?, ?)",
                               (schema_version, distro or ""))
            connection.execute("INSERT INTO metadata(metadata_version, metadata) VALUES (9, 'rosbag2_bagfile_"
                               "information: {}')")
        if schema_version >= 4:
            connection.execute("CREATE TABLE message_definitions(id INTEGER PRIMARY KEY AUTOINCREMENT,"
                               "topic_type TEXT NOT NULL,encoding TEXT NOT NULL,encoded_message_definition TEXT "
                               "NOT NULL,type_description_hash TEXT NOT NULL);")
            texts = definitions
            if texts is None:
                texts = {type_name: ("ros2msg", definition_text(type_name)) for _, type_name, _ in recording
                         if not type_name.startswith("vams_test_msgs/")}
            for type_name, (encoding, text) in texts.items():
                connection.execute("INSERT INTO message_definitions(topic_type, encoding, encoded_message_"
                                   "definition, type_description_hash) VALUES (?,?,?,?)",
                                   (type_name, encoding, text, "RIHS01_0"))
        for statement in extra_sql:
            connection.execute(statement)
        compressor = None
        if compress:
            import zstandard
            compressor = zstandard.ZstdCompressor()
        for number, (topic, type_name, messages) in enumerate(recording, start=1):
            serialization_format = (serialization or {}).get(topic, "cdr")
            if schema_version >= 4:
                connection.execute("INSERT INTO topics(id,name,type,serialization_format,offered_qos_profiles,"
                                   "type_description_hash) VALUES (?,?,?,?,?,?)",
                                   (number, topic, type_name, serialization_format, "", "RIHS01_0"))
            elif schema_version >= 2:
                connection.execute("INSERT INTO topics(id,name,type,serialization_format,offered_qos_profiles) "
                                   "VALUES (?,?,?,?,?)", (number, topic, type_name, serialization_format, ""))
            else:
                connection.execute("INSERT INTO topics(id,name,type,serialization_format) VALUES (?,?,?,?)",
                                   (number, topic, type_name, serialization_format))
            for timestamp, data in messages:
                connection.execute("INSERT INTO messages(topic_id,timestamp,data) VALUES (?,?,?)",
                                   (number, timestamp, compressor.compress(data) if compressor else data))
        connection.commit()
        if wal:
            connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        connection.close()
        with open(path, "rb") as stream:
            return stream.read()
    finally:
        for suffix in ("", "-wal", "-shm", "-journal"):
            if os.path.exists(path + suffix):
                os.unlink(path + suffix)


def rosbags_db3_bytes(recording: Optional[List[Tuple[str, str, List[Tuple[int, bytes]]]]] = None) -> bytes:
    """The recording written by the ``rosbags`` bag writer with the sqlite3 storage (an independent producer: its
    schema version, definitions and row order are its own)."""
    from pathlib import Path

    from rosbags.rosbag2 import Writer, StoragePlugin
    from rosbags.typesys import Stores, get_typestore
    store = get_typestore(Stores.ROS2_HUMBLE)
    recording = recording if recording is not None else standard_recording()
    directory = tempfile.mkdtemp()
    target = Path(directory) / "bag"
    try:
        with Writer(target, version=9, storage_plugin=StoragePlugin.SQLITE3) as writer:
            for topic, type_name, messages in recording:
                connection = writer.add_connection(topic, type_name, typestore=store)
                for timestamp, data in messages:
                    writer.write(connection, timestamp, data)
        with open(target / "bag.db3", "rb") as stream:
            return stream.read()
    finally:
        import shutil
        shutil.rmtree(directory, ignore_errors=True)


def mcap_of(recording: Optional[List[Tuple[str, str, List[Tuple[int, bytes]]]]] = None,
            definitions: Optional[Dict[str, str]] = None) -> bytes:
    """The same recording as an MCAP file: the same CDR bytes, the ``ros2msg`` schema text of each type, the message
    timestamp as log time (publish time too, as the ``.db3`` reader reports it)."""
    from mcap.writer import CompressionType, Writer
    recording = recording if recording is not None else standard_recording()
    sink = io.BytesIO()
    writer = Writer(sink, compression=CompressionType.ZSTD)
    writer.start(profile="", library="vams-test")
    for topic, type_name, messages in recording:
        text = (definitions or {}).get(type_name) or definition_text(type_name)
        schema_id = writer.register_schema(name=type_name, encoding="ros2msg", data=text.encode("utf-8"))
        channel = writer.register_channel(topic=topic, message_encoding="cdr", schema_id=schema_id)
        for sequence, (timestamp, data) in enumerate(messages):
            writer.add_message(channel_id=channel, log_time=timestamp, data=data, publish_time=timestamp,
                               sequence=sequence)
    writer.finish()
    return sink.getvalue()
