# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Encoding of S3 user metadata values that are not ASCII (RFC 2047 encoded words), the scheme core adopted in #2578.

A byte-for-byte copy of the encoding block of ``backend/backend/common/s3MetadataKeys.py`` (the same four functions and
patterns); ``test_sysdata_catalog_vendored_copies.py`` pins it to that block and to core's test vectors. Standard
library only. Every catalog write passes its metadata through ``encode_metadata`` and every read of a value that can
carry a user-controlled string (an asset ID, a file path) goes through ``decode_metadata``.
"""

import base64
import binascii
import re

# ---------------------------------------------------------------------------
# Values Amazon S3 user metadata cannot carry as they are.
#
# User metadata sent through the REST API must be US-ASCII, and botocore refuses a
# request whose Metadata holds any other character before sending it
# (botocore.handlers.validate_ascii_metadata, in every partition). An asset ID, a user
# ID, a file path or a primary type can hold other characters, so a value that is not
# ASCII is sent as one RFC 2047 encoded word: ``=?UTF-8?B?<base64 of the UTF-8>?=``.
# Amazon S3 decodes it, stores the text, and returns it in its own RFC 2047 form: one
# ``Q`` word for a short value (``=?UTF-8?Q?=E8=B5=84...?=``) and several
# space-separated ``B`` words for a long one, so a reader decodes any run of encoded
# words. An ASCII value is stored as it is, so an object written before this reads back
# unchanged. Encoding a value that is already encoded, in either form, sends its text
# as one ``B`` word, so metadata carried from a source object is sent and measured the
# same way as a value set by the writer. Every writer passes its metadata through
# encode_metadata (replace_metadata_copy_args and folder_marker_metadata do it for
# theirs), and every reader of a value that can be encoded reads it through
# decode_metadata or decode_metadata_value.
# shortcut: an ASCII value written exactly as an encoded word of non-ASCII text (only
#   a file path could be) reads back decoded; escape such a value on write if one appears.
# ---------------------------------------------------------------------------
_ENCODED_WORD = re.compile(r"=\?([A-Za-z0-9_.:-]+)\?(?:([Bb])\?([A-Za-z0-9+/]*={0,2})|([Qq])\?([!->@-~]*))\?=")
_ENCODED_WORDS = re.compile(rf"{_ENCODED_WORD.pattern}(?:[ \t]+{_ENCODED_WORD.pattern})*")
_Q_STRAY_EQUALS = re.compile(r"=(?![0-9A-Fa-f]{2})")


def _encoded_word_bytes(word) -> bytes:
    """The bytes one encoded word carries; raises ValueError (binascii.Error) when they are malformed."""
    if word.group(2):
        return base64.b64decode(word.group(3), validate=True)
    if _Q_STRAY_EQUALS.search(word.group(5)):
        raise ValueError("malformed Q escape")
    return binascii.a2b_qp(word.group(5).encode("ascii"), header=True)


def decode_metadata_value(value):
    """Return the text an S3 user metadata value carries. A value that is one encoded word,
    or several separated by spaces (``B`` or ``Q``, the forms Amazon S3 returns), is decoded
    when every word is well formed, its bytes are valid in their charset and the text is not
    ASCII; any other value is returned as it is. Adjacent words in one charset are joined
    before decoding, so a character split across two words reads back whole."""
    if not isinstance(value, str) or not _ENCODED_WORDS.fullmatch(value):
        return value
    try:
        runs = []
        for word in _ENCODED_WORD.finditer(value):
            charset, data = word.group(1).lower(), _encoded_word_bytes(word)
            if runs and runs[-1][0] == charset:
                runs[-1][1] += data
            else:
                runs.append([charset, data])
        text = "".join(data.decode(charset) for charset, data in runs)
    except (ValueError, UnicodeDecodeError, LookupError):
        return value
    return value if text.isascii() else text


def encode_metadata_value(value):
    """Return ``value`` in the form S3 user metadata can carry: unchanged when it is ASCII
    and not encoded (or not a string), otherwise one RFC 2047 encoded word of its UTF-8
    bytes. A value already encoded is decoded first, so its text is sent the same way."""
    if not isinstance(value, str):
        return value
    text = decode_metadata_value(value)
    if text.isascii():
        return text
    return "=?UTF-8?B?" + base64.b64encode(text.encode("utf-8")).decode("ascii") + "?="


def encode_metadata(metadata) -> dict:
    """Return a copy of ``metadata`` with every value in the form S3 user metadata can carry."""
    return {key: encode_metadata_value(value) for key, value in (metadata or {}).items()}


def decode_metadata(metadata) -> dict:
    """Return a copy of an object's S3 user metadata with every encoded value decoded."""
    return {key: decode_metadata_value(value) for key, value in (metadata or {}).items()}
