# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""A moto-backed environment for the upload session finaliser tests (#1528, #2927).

``FinaliserEnv`` extends the service's ``SessionEnv`` (same tables, asset bucket and identity) and also patches the
finaliser module's table handles, S3 client, queue, event client and audit writer. A session is built through the
service's own routes (create, register, part URLs, parts, file complete), so the finaliser works on the records the
real API leaves. ``run`` delivers messages the way the SQS event source does.
"""

import json
import uuid
from types import SimpleNamespace
from typing import List
from unittest.mock import MagicMock

from backend.tests.uploadSessionHarness import ALICE, ASSET_ID, BUCKET, DATABASE_ID, SessionEnv

MIB = 1024 * 1024


class FakeContext:
    def __init__(self, remaining_ms: int = 300000):
        self._remaining = remaining_ms

    def get_remaining_time_in_millis(self):
        return self._remaining


class FinaliserEnv(SessionEnv):
    def __init__(self, svc, fin, monkeypatch, versioned: bool = True):
        super().__init__(svc, monkeypatch)
        self.fin = fin
        # One move thread: moto is not thread-safe, and a pool made the suite flaky (#2927 S3-D6).
        monkeypatch.setattr(fin, "MOVE_THREADS", 1)
        if versioned:
            self.s3.put_bucket_versioning(Bucket=BUCKET, VersioningConfiguration={"Status": "Enabled"})
        self.fin_queue = MagicMock()
        self.fin_audit = MagicMock()
        self.events = MagicMock()
        self.mailer = MagicMock()
        self.events.put_events.return_value = {"FailedEntryCount": 0, "Entries": [{"EventId": "e1"}]}
        self.executable_keys = set()
        self.header_error = None

        def header_is_executable(bucket, key, size=None, version_id=None):
            if self.header_error:
                raise self.header_error
            return key in self.executable_keys

        def single_copy(source_bucket, source_key, dest_bucket, dest_key, extra_args, write_token, source_size,
                        source_version_id=None, **_kwargs):
            source = {"Bucket": source_bucket, "Key": source_key}
            if source_version_id:
                source["VersionId"] = source_version_id
            response = self.s3.copy_object(CopySource=source, Bucket=dest_bucket, Key=dest_key,
                                           Metadata=extra_args["Metadata"], MetadataDirective="REPLACE")
            self.copies.append((source_key, dest_key))
            return response.get("VersionId")

        self.copies = []
        for name, value in (("uploads_table", self.uploads), ("files_table", self.files), ("asset_table", self.assets),
                            ("database_table", self.databases), ("buckets_table", self.buckets), ("s3", self.s3),
                            ("sqs", self.fin_queue), ("events_client", self.events), ("log_action", self.fin_audit),
                            ("FINALISER_QUEUE_URL", "https://queue.example/finaliser"),
                            ("EVENT_BUS_NAME", "orchestration-bus"), ("EVENT_SOURCE_PREFIX", "vams-test"),
                            ("lambda_client", self.mailer), ("SEND_EMAIL_FUNCTION_NAME", "send-email-function"),
                            ("uploadHeaderIsExecutable", header_is_executable),
                            ("copy_s3_object_repeat_safe", single_copy)):
            monkeypatch.setattr(fin, name, value)

    # --- building a session ----------------------------------------------------------------------
    def upload_file(self, session_id: str, name: str, content: bytes = b"hello", content_type: str = "text/plain",
                    complete: bool = True) -> str:
        """Register one file, put its parts and complete it into staging. Returns the file id."""
        size = len(content)
        entry = {"relativeKey": f"/{name}", "sizeBytes": size, "contentType": content_type}
        row = self.register(session_id, [entry])[0]
        fid = row["fileId"]
        if size:
            self.call("POST", f"/uploads/sessions/{session_id}/files/{fid}/parts/urls", {"fromPart": 1})
            item = self.file_item(session_id, fid)
            part_size = int(item["partSizeBytes"])
            for number in range(1, int(item["partCount"]) + 1):
                body = content[(number - 1) * part_size:number * part_size]
                self.s3.upload_part(Bucket=item["stagedBucket"], Key=item["stagedKey"], UploadId=item["s3UploadId"],
                                    PartNumber=number, Body=body)
        if complete:
            status, body, _ = self.call("POST", f"/uploads/sessions/{session_id}/files/{fid}/complete")
            assert status == 200, body
        return fid

    def session_with(self, names: List[str], **options) -> tuple:
        sid = self.create(**options)
        ids = {name: self.upload_file(sid, name) for name in names}
        return sid, ids

    def complete_session(self, session_id: str, **body):
        status, data, _ = self.call("POST", f"/uploads/sessions/{session_id}/complete", body or {})
        assert status in (200, 202), data
        return data

    # --- driving the finaliser -------------------------------------------------------------------
    def message(self, kind: str, session_id: str, **fields) -> dict:
        return {"v": 1, "type": kind, "uploadId": session_id, **fields}

    def run(self, *messages, remaining_ms: int = 300000):
        """Deliver messages as one SQS batch. Returns the handler's response."""
        records = [{"messageId": f"m{index}-{uuid.uuid4().hex[:6]}", "body": json.dumps(message)}
                   for index, message in enumerate(messages)]
        self.last_records = records
        return self.fin.lambda_handler({"Records": records}, FakeContext(remaining_ms))

    def sent(self) -> List[dict]:
        """The messages the finaliser put on its own queue."""
        return [json.loads(call.kwargs["MessageBody"]) for call in self.fin_queue.send_message.call_args_list]

    def final_object(self, key: str):
        return self.s3.get_object(Bucket=BUCKET, Key=key)

    def state(self, session_id: str, file_id: str) -> str:
        return self.file_item(session_id, file_id)["state"]

    def audited(self, action: str) -> list:
        return [call for call in self.fin_audit.call_args_list if call.args[1] == action]


NS = SimpleNamespace
CLAIMS = ALICE
IDS = (DATABASE_ID, ASSET_ID)
