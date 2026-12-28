#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""Runs the catalog image's real entry script the way the container does, in a subprocess.

The script (``catalogEntrypoint.sh``) is copied with its ``cd /var/task`` line pointed at this pipeline's lambda
directory, which is the only change: the same ``sh`` runs the same ``exec python ...`` line as in the image, with the
same working directory (the directory that holds every module, as ``/var/task`` does) and no other ``PYTHONPATH``
entry than a ``sitecustomize`` directory. That directory starts moto in the child, makes the buckets and objects the
job reads, optionally adds handler modules to ``ros2Job.HANDLER_MODULES`` (a fixture handler for a branch that has
none), and writes the result object to a file when the child exits. A bug that only shows when the module is started
by ``python -m`` (the registry the entry point reads being a second copy of the module) cannot show in a test that
imports the module in-process, so these tests do not import it.
"""

import json
import os
import re
import subprocess
import sys
import textwrap
from typing import Any, Dict, Optional, Sequence, Tuple

LAMBDA_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(LAMBDA_DIR, "catalogEntrypoint.sh")
AUX = "aux-bucket"
BUCKET = "asset-bucket"
REQUEST_KEY = "pipelines/system-asset-data-catalog/ros2/run-1/request.json"
RESULT_KEY = "pipelines/system-asset-data-catalog/ros2/run-1/result.json"

SITECUSTOMIZE = textwrap.dedent('''
    import atexit, json, os
    from moto import mock_aws
    import boto3

    _spec = json.load(open(os.environ["ENTRYPOINT_WORLD_SPEC"]))
    _mock = mock_aws()
    _mock.start()
    _s3 = boto3.client("s3", region_name="us-east-1")
    _s3.create_bucket(Bucket=_spec["asset_bucket"])
    _s3.put_bucket_versioning(Bucket=_spec["asset_bucket"], VersioningConfiguration={"Status": "Enabled"})
    _s3.create_bucket(Bucket=_spec["aux_bucket"])
    _versions = {}
    for _key, _path in _spec["objects"].items():
        _versions[_key] = _s3.put_object(Bucket=_spec["asset_bucket"], Key=_key,
                                         Body=open(_path, "rb").read())["VersionId"]
    _request = json.loads(json.dumps(_spec["request"]))
    _request["source"]["versionId"] = _versions[_request["source"]["key"]]
    _s3.put_object(Bucket=_spec["aux_bucket"], Key=_spec["request_key"], Body=json.dumps(_request).encode())
    if _spec["handler_modules"]:
        import sys
        sys.path.append(os.getcwd())      # the script's working directory, which `python -m` puts on the path later
        import ros2Job
        ros2Job.HANDLER_MODULES = tuple(ros2Job.HANDLER_MODULES) + tuple(_spec["handler_modules"])

    def _write_result():
        _out = {"result": None, "outputs": {}}
        try:
            _out["result"] = json.loads(_s3.get_object(Bucket=_spec["aux_bucket"], Key=_spec["result_key"])
                                        ["Body"].read())
            for _o in _s3.list_objects_v2(Bucket=_spec["asset_bucket"], Prefix=_spec["output_prefix"]).get(
                    "Contents", []):
                _out["outputs"][_o["Key"]] = _o["Size"]
        except Exception as _error:
            _out["error"] = type(_error).__name__
        json.dump(_out, open(_spec["out"], "w"))

    atexit.register(_write_result)
''')


# A handler for a branch that has none of its own: the module a real handler module is, importing ``ros2Job`` by its
# package name and registering with the decorator.
FIXTURE_HANDLER = textwrap.dedent('''
    import ros2Job

    @ros2Job.register("pointCloud")
    def handle(ctx):
        ctx.put_output("fixture.txt", b"ran")
        return {"ran": True}
''')


def entry_command() -> str:
    """The ``exec`` line of the ros2 branch of the real script, as the image runs it."""
    text = open(SCRIPT, encoding="utf-8").read()
    match = re.search(r'if \[ "\$\{CATALOG_RUN_MODE:-\}" = "ros2" \]; then\n(?:.*\n)*?\s*exec (.*)\n', text)
    assert match, "the ros2 branch of catalogEntrypoint.sh was not found"
    return match.group(1)


def run_entrypoint(tmp_path, request: Dict[str, Any], objects: Dict[str, bytes], env: Optional[Dict[str, str]] = None,
                   handler_modules: Sequence[str] = (), mode: str = "ros2",
                   command: Optional[str] = None) -> Tuple[int, Dict[str, Any], str]:
    """Runs ``sh catalogEntrypoint.sh`` with ``CATALOG_RUN_MODE=<mode>``. Returns ``(exit code, {"result", "outputs"},
    stderr)``. ``request`` is the job request (its ``source.versionId`` is filled in); ``objects`` are put in the asset
    bucket first."""
    site = tmp_path / "site"
    site.mkdir()
    (site / "sitecustomize.py").write_text(SITECUSTOMIZE)
    (site / "fixture_ros2_handler.py").write_text(FIXTURE_HANDLER)
    files = {}
    for index, (key, body) in enumerate(objects.items()):
        path = tmp_path / f"object{index}"
        path.write_bytes(body)
        files[key] = str(path)
    out = tmp_path / "out.json"
    spec = {"asset_bucket": BUCKET, "aux_bucket": AUX, "objects": files, "request": request,
            "request_key": REQUEST_KEY, "result_key": RESULT_KEY, "handler_modules": list(handler_modules),
            "output_prefix": request["outputPrefix"], "out": str(out)}
    spec_path = tmp_path / "spec.json"
    spec_path.write_text(json.dumps(spec))
    script = tmp_path / "catalogEntrypoint.sh"
    text = open(SCRIPT, encoding="utf-8").read()
    assert "cd /var/task" in text
    text = text.replace("cd /var/task", f"cd {LAMBDA_DIR}")
    if command is not None:        # replaces the ros2 exec line, to check another way of starting the module
        text = text.replace(entry_command(), command, 1)
    script.write_text(text)
    environment = {
        "PATH": os.path.dirname(sys.executable) + os.pathsep + "/usr/bin:/bin",
        "PYTHONPATH": str(site), "HOME": str(tmp_path), "CATALOG_RUN_MODE": mode,
        "ENTRYPOINT_WORLD_SPEC": str(spec_path), "ASSET_AUXILIARY_BUCKET_NAME": AUX,
        "AWS_DEFAULT_REGION": "us-east-1", "AWS_REGION": "us-east-1", "AWS_ACCESS_KEY_ID": "testing",
        "AWS_SECRET_ACCESS_KEY": "testing", "AWS_SESSION_TOKEN": "testing",
        "CATALOG_ROS2_JOB_S3_URI": f"s3://{AUX}/{REQUEST_KEY}", "CATALOG_RESULT_S3_URI": f"s3://{AUX}/{RESULT_KEY}",
        "CATALOG_WORK_ROOT": str(tmp_path), "PYTHONDONTWRITEBYTECODE": "1",
    }
    environment.update(env or {})
    done = subprocess.run(["sh", str(script)], env=environment, capture_output=True, text=True, timeout=300)
    produced = json.loads(out.read_text()) if out.exists() else {"result": None, "outputs": {}}
    return done.returncode, produced, done.stderr
