#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""Reads a ZIP archive's central directory from Amazon S3 with bounded ranged GETs.

The launch Lambda checks a bundle's structure (member count, names, sizes, encryption, symbolic
links) before any GPU instance starts, without downloading or decompressing the archive: it reads
the end-of-central-directory record from the object's last bytes, then the central directory itself,
at the run's object version. Every count and offset the archive declares is compared with the
object's size before it is read, so a header that claims more than the object holds is refused by
arithmetic. Standard library plus the caller's S3 client.
"""

import struct

EOCD_SIGNATURE = b"PK\x05\x06"
ZIP64_LOCATOR_SIGNATURE = b"PK\x06\x07"
ZIP64_EOCD_SIGNATURE = b"PK\x06\x06"
CENTRAL_HEADER_SIGNATURE = b"PK\x01\x02"
EOCD_SIZE = 22
EOCD_MAX_COMMENT = 65535
ZIP64_LOCATOR_SIZE = 20
ZIP64_EOCD_MIN_SIZE = 56
CENTRAL_HEADER_SIZE = 46
# The most central-directory bytes a bundle may have: about 1,000 members with 512-character names
# and their extra fields, far above what any allowed bundle needs.
MAX_CENTRAL_DIRECTORY_BYTES = 4 * 1024 * 1024
MAX_RANGED_GETS = 4
_UNIX_SYMLINK = 0o120000
_UNIX_FILE_TYPE_MASK = 0o170000


class ZipDirectoryError(ValueError):
    """The object is not a readable ZIP archive, or its directory is larger than allowed."""


class _RangedObject:
    """Ranged GETs of one S3 object version, at most MAX_RANGED_GETS of them."""

    def __init__(self, s3_client, bucket, key, version_id=""):
        self._client, self._bucket, self._key, self._version = s3_client, bucket, key, version_id or ""
        self._gets = 0
        head = {"Bucket": bucket, "Key": key}
        if self._version:
            head["VersionId"] = self._version
        self.size = int(s3_client.head_object(**head)["ContentLength"])

    def read(self, offset, length):
        if offset < 0 or length < 0 or offset + length > self.size:
            raise ZipDirectoryError("the archive declares data beyond the end of the file")
        if length == 0:
            return b""
        self._gets += 1
        if self._gets > MAX_RANGED_GETS:
            raise ZipDirectoryError("reading the archive's directory needed more requests than allowed")
        request = {"Bucket": self._bucket, "Key": self._key, "Range": f"bytes={offset}-{offset + length - 1}"}
        if self._version:
            request["VersionId"] = self._version
        body = self._client.get_object(**request)["Body"].read()
        if len(body) != length:
            raise ZipDirectoryError("the archive could not be read in full")
        return body


def _zip64_extra(extra, uncompressed, compressed, offset):
    """Sizes from a ZIP64 extended information field, for the values the header set to 0xFFFFFFFF."""
    position = 0
    while position + 4 <= len(extra):
        header_id, size = struct.unpack_from("<HH", extra, position)
        data = extra[position + 4:position + 4 + size]
        position += 4 + size
        if header_id != 0x0001:
            continue
        values = [value for (value,) in struct.iter_unpack("<Q", data[:len(data) // 8 * 8])]
        index = 0
        if uncompressed == 0xFFFFFFFF and index < len(values):
            uncompressed = values[index]
            index += 1
        if compressed == 0xFFFFFFFF and index < len(values):
            compressed = values[index]
            index += 1
        if offset == 0xFFFFFFFF and index < len(values):
            offset = values[index]
        break
    return uncompressed, compressed


def parse_central_directory(directory, count):
    """The entries of a central directory: name, sizes, method, encryption and symbolic-link flags."""
    entries = []
    position = 0
    for _ in range(count):
        if directory[position:position + 4] != CENTRAL_HEADER_SIGNATURE or \
                position + CENTRAL_HEADER_SIZE > len(directory):
            raise ZipDirectoryError("the archive's central directory is damaged")
        (_sig, made_by, _needed, flags, method, _time, _date, _crc, compressed, uncompressed, name_length,
         extra_length, comment_length, _disk, _internal, external, offset) = struct.unpack_from(
            "<4sHHHHHHIIIHHHHHII", directory, position)
        start = position + CENTRAL_HEADER_SIZE
        end = start + name_length + extra_length + comment_length
        if end > len(directory):
            raise ZipDirectoryError("the archive's central directory is damaged")
        raw_name = directory[start:start + name_length]
        name = raw_name.decode("utf-8" if flags & 0x800 else "cp437", errors="replace")
        extra = directory[start + name_length:start + name_length + extra_length]
        uncompressed, compressed = _zip64_extra(extra, uncompressed, compressed, offset)
        is_unix = (made_by >> 8) == 3
        symlink = is_unix and ((external >> 16) & _UNIX_FILE_TYPE_MASK) == _UNIX_SYMLINK
        entries.append({
            "name": name,
            "compressed": compressed,
            "uncompressed": uncompressed,
            "method": method,
            "encrypted": bool(flags & 0x1),
            "symlink": symlink,
        })
        position = end
    return entries


def read_entries(s3_client, bucket, key, version_id="", max_entries=2000):
    """The central-directory entries of the ZIP archive at ``s3://bucket/key`` (at ``version_id``)."""
    obj = _RangedObject(s3_client, bucket, key, version_id)
    if obj.size < EOCD_SIZE:
        raise ZipDirectoryError("the file is too small to be a ZIP archive")
    tail_length = min(obj.size, EOCD_SIZE + EOCD_MAX_COMMENT + ZIP64_LOCATOR_SIZE)
    tail_offset = obj.size - tail_length
    tail = obj.read(tail_offset, tail_length)
    eocd = tail.rfind(EOCD_SIGNATURE)
    if eocd < 0 or eocd + EOCD_SIZE > len(tail):
        raise ZipDirectoryError("the file is not a ZIP archive (no end-of-central-directory record)")
    (_sig, disk, cd_disk, _disk_entries, count, cd_size, cd_offset, _comment) = struct.unpack_from(
        "<4sHHHHIIH", tail, eocd)
    if disk not in (0, 0xFFFF) or cd_disk not in (0, 0xFFFF):
        raise ZipDirectoryError("multi-disk (split) ZIP archives are not supported")
    if count == 0xFFFF or cd_size == 0xFFFFFFFF or cd_offset == 0xFFFFFFFF:
        locator = eocd - ZIP64_LOCATOR_SIZE
        if locator < 0 or tail[locator:locator + 4] != ZIP64_LOCATOR_SIGNATURE:
            raise ZipDirectoryError("the archive's ZIP64 record is missing")
        (_lsig, _ldisk, zip64_offset, _disks) = struct.unpack_from("<4sIQI", tail, locator)
        record = obj.read(zip64_offset, ZIP64_EOCD_MIN_SIZE)
        if record[:4] != ZIP64_EOCD_SIGNATURE:
            raise ZipDirectoryError("the archive's ZIP64 record is damaged")
        (_zsig, _zsize, _made, _needed, _zdisk, _zcd_disk, _zentries, count, cd_size, cd_offset) = \
            struct.unpack_from("<4sQHHIIQQQQ", record, 0)
    if count > max_entries:
        raise ZipDirectoryError(f"the archive holds {count} members, more than {max_entries}")
    if cd_size > MAX_CENTRAL_DIRECTORY_BYTES:
        raise ZipDirectoryError(
            f"the archive's central directory is {cd_size} bytes, more than {MAX_CENTRAL_DIRECTORY_BYTES}")
    if cd_offset + cd_size > obj.size:
        raise ZipDirectoryError("the archive declares a central directory beyond the end of the file")
    if cd_offset >= tail_offset and cd_offset + cd_size <= tail_offset + len(tail):
        directory = tail[cd_offset - tail_offset:cd_offset - tail_offset + cd_size]
    else:
        directory = obj.read(cd_offset, cd_size)
    return parse_central_directory(directory, count)
