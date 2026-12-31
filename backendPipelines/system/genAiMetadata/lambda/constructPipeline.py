#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

import base64
import binascii
import datetime
import hashlib
import os
import re
import boto3
from botocore.config import Config
from botocore.exceptions import ClientError
from customLogging.logger import safeLogger
import executionLogKeys
import manifestHelper
import fileClassifier
import analysisCommon as common

# Adaptive retry with client-side rate limiting, per backendPipelines/CLAUDE.md. A pipeline lambda
# runs against throttling-prone services (Step Functions, Amazon S3, EventBridge) for the length of
# a job, so a bare client leaves it on botocore's default mode with no rate limiting and a sustained
# burst surfaces as a throttling error on the caller instead of being smoothed.
retry_config = Config(retries={'max_attempts': 5, 'mode': 'adaptive'})

logger = safeLogger(service="SystemGenAiMetadataConstructPipeline")

s3_client = boto3.client('s3', config=retry_config)

VECTOR_SEARCH_ENABLED = os.environ.get("VECTOR_SEARCH_ENABLED", "false").strip().lower() == "true"
# The Bedrock analysis layer. Off, the pipeline is attributes-only: every branch still extracts, no branch
# renders images (they exist only as model input), and generateMetadata makes no Converse call.
GENAI_ANALYSIS_ENABLED = os.environ.get("GENAI_ANALYSIS_ENABLED", "true").strip().lower() == "true"
# Whether the analysis model takes image input. False renders no views: the analysis gets the attributes and
# text only, and a video gets no per-window analysis (each window is described from its frames).
ANALYSIS_MODEL_SUPPORTS_IMAGES = common.env_flag(os.environ, "ANALYSIS_MODEL_SUPPORTS_IMAGES", True)
USE_FARGATE_RENDERER = os.environ.get("USE_FARGATE_RENDERER", "false").strip().lower() == "true"
MAX_INPUT_FILE_SIZE_MB = int(os.environ.get("MAX_INPUT_FILE_SIZE_MB", "2048"))
MAX_POINT_CLOUD_POINTS = int(os.environ.get("MAX_POINT_CLOUD_POINTS", "20000000"))

# sys_file.sha256 is computed by streaming the object; above this size the digest is omitted.
SHA256_MAX_BYTES = 512 * 1024 * 1024
_HASH_CHUNK_BYTES = 8 * 1024 * 1024
# The object's user metadata (x-amz-meta-*) is recorded as sys_file.s3Metadata, bounded per value.
S3_METADATA_MAX_KEYS = 50
S3_METADATA_VALUE_MAX_CHARS = 500
# The keys VAMS writes into an asset object's user metadata for its own use are left out of s3Metadata, as the
# file indexer leaves them out of search: the asset context keys and every `vams-` key (change provenance,
# lifecycle status, the upload token of the large object copy engine and of Download as Zip) except the
# user-assigned primary type. Mirrors ASSET_CONTEXT_METADATA_KEYS, VAMS_METADATA_KEY_PREFIX and
# SEARCHABLE_VAMS_METADATA_KEYS in backend/backend/common/s3MetadataKeys.py.
S3_SYSTEM_METADATA_KEYS = frozenset({"assetid", "databaseid", "uploadid"})
S3_SYSTEM_METADATA_PREFIX = "vams-"
S3_SEARCHABLE_SYSTEM_METADATA_KEYS = frozenset({"vams-primarytype"})

# S3 user metadata is US-ASCII, so a non-ASCII value comes back as RFC 2047 encoded words: one Q word for a
# short value, several space-separated B words for a long one. A value is decoded before it is recorded and
# before the S3_METADATA_VALUE_MAX_CHARS cut, so s3Metadata holds the text and the cut never lands inside an
# encoded word. Mirrors decode_metadata_value in backend/backend/common/s3MetadataKeys.py (this Lambda cannot
# import the backend); tests/test_sysgenai_s3_system_metadata.py compares the two.
_ENCODED_WORD = re.compile(r"=\?([A-Za-z0-9_.:-]+)\?(?:([Bb])\?([A-Za-z0-9+/]*={0,2})|([Qq])\?([!->@-~]*))\?=")
_ENCODED_WORDS = re.compile(rf"{_ENCODED_WORD.pattern}(?:[ \t]+{_ENCODED_WORD.pattern})*")
_Q_STRAY_EQUALS = re.compile(r"=(?![0-9A-Fa-f]{2})")

# Template values copied into the state for the branch handlers that read them from their event; the
# defaults match the default template's tag values.
DEFAULT_RENDER_VIEWS = 8
DEFAULT_MAX_TEXT_CHARS = 12000
DEFAULT_VIDEO_SEGMENT_SECONDS = 0
DEFAULT_CONTENT_CHUNKING = True
# Template tag RESOLVE_DEPENDENCIES arrives under this key. A configuration rendered from a template written
# before the tag existed carries INCLUDE_SIBLING_FILES' key instead, which is read when the new one is absent
# so a customised template that turned the walk off keeps it off.
RESOLVE_DEPENDENCIES_KEY = "resolveDependencies"
LEGACY_RESOLVE_DEPENDENCIES_KEY = "includeSiblingFiles"

# The input's HeadObject answers these when the file is gone: no such key or version (a HEAD carries no error body,
# so the code is the HTTP status), or 405 for a version id that names the delete marker of an archived file.
INPUT_MISSING_ERROR_CODES = frozenset({"404", "NoSuchKey", "NoSuchVersion", "NotFound", "405", "MethodNotAllowed"})
ERROR_INPUT_FILE_MISSING = "InputFileMissing"
INPUT_FILE_MISSING_CAUSE = ("The input file, or the version the run reads, no longer exists; it was deleted or archived "
                            "before the run started.")
# Set on the state of a run whose input is gone; the render Choice sends that state straight to PipelineEndTask.
INPUT_FILE_MISSING_STATE_KEY = "inputFileMissing"


def _version_kwargs(version_id):
    """``VersionId`` for a read of the input at the run's version. ``"null"`` is the version S3 reports
    for an object written while the bucket's versioning was off; S3 accepts it on a read, and reading it
    keeps a newer upload from replacing the file the run describes. Only ``""`` reads the current object."""
    if version_id:
        return {"VersionId": version_id}
    return {}


def _head(bucket, key, version_id, s3=None):
    return (s3 or s3_client).head_object(Bucket=bucket, Key=key, **_version_kwargs(version_id))


def is_missing_input(error) -> bool:
    """Whether a HeadObject ``ClientError`` says the input file (or its version) no longer exists."""
    code = str(((getattr(error, "response", None) or {}).get("Error") or {}).get("Code") or "")
    return code in INPUT_MISSING_ERROR_CODES


def _sniffer(bucket, key, version_id, s3=None):
    """A header reader for the classifier: one ranged GET, memoised so the classification and the
    point-count check share it. An unreadable header classifies the file as ``other``."""
    cache = {}
    client = s3 or s3_client

    def sniff(nbytes):
        if nbytes in cache:
            return cache[nbytes]
        try:
            response = client.get_object(Bucket=bucket, Key=key, Range=f"bytes=0-{nbytes - 1}",
                                         **_version_kwargs(version_id))
            data = response["Body"].read()
        except Exception as e:
            logger.warning(f"Header read failed for s3://{bucket}/{key}: {e}")
            data = b""
        cache[nbytes] = data
        return data

    return sniff


def _sha256(bucket, key, version_id, s3=None):
    """The object's SHA-256, streamed in chunks; ``None`` when the object cannot be read, so a digest
    that could not be taken is absent rather than a failed run."""
    digest = hashlib.sha256()
    try:
        body = (s3 or s3_client).get_object(Bucket=bucket, Key=key, **_version_kwargs(version_id))["Body"]
        for chunk in body.iter_chunks(_HASH_CHUNK_BYTES):
            digest.update(chunk)
    except Exception as e:
        logger.warning(f"sha256 skipped for s3://{bucket}/{key}: {e}")
        return None
    return digest.hexdigest()


def _input_client(region):
    """The client that reads the input file: the default client for a bucket in the deployment Region
    (an empty Region, or a state from an older Lambda), a client for ``region`` otherwise."""
    return manifestHelper.s3_client_for_region(region) if region else s3_client


def bucket_regions(event) -> dict:
    """Bucket name -> Region for the asset buckets this run reads and writes, from the Regions the
    vamsExecute Lambda resolved from the manifest. The containers sign each listed bucket's requests
    with a client for that Region. A bucket in the deployment Region (an empty Region, or a state from
    an older Lambda) is left out: requests for it use the default client, as do the auxiliary bucket's."""
    regions = {}
    for path_key, region_key in (("inputS3AssetFilePath", "inputBucketRegion"),
                                 ("outputS3AssetFilesPath", "outputBucketRegion")):
        uri, region = event.get(path_key) or "", event.get(region_key) or ""
        if uri.startswith("s3://") and region:
            regions[uri[len("s3://"):].split("/", 1)[0]] = region
    return regions


def _iso_timestamp(value):
    """An ISO-8601 UTC text for a datetime the S3 client returned, or None."""
    if value is None:
        return None
    try:
        return value.astimezone(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    except (AttributeError, ValueError):
        return str(value)


def _encoded_word_bytes(word) -> bytes:
    if word.group(2):
        return base64.b64decode(word.group(3), validate=True)
    if _Q_STRAY_EQUALS.search(word.group(5)):
        raise ValueError("malformed Q escape")
    return binascii.a2b_qp(word.group(5).encode("ascii"), header=True)


def decode_metadata_value(value):
    """The text an S3 user metadata value carries: a run of well-formed B or Q encoded words of non-ASCII text is
    decoded; any other value is returned as it is."""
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


def is_system_metadata_key(key) -> bool:
    """Whether an object user-metadata key is one VAMS writes for itself (S3_SYSTEM_METADATA_KEYS, or the
    S3_SYSTEM_METADATA_PREFIX outside S3_SEARCHABLE_SYSTEM_METADATA_KEYS). S3 returns the keys lowercase."""
    name = str(key).lower()
    if name in S3_SEARCHABLE_SYSTEM_METADATA_KEYS:
        return False
    return name in S3_SYSTEM_METADATA_KEYS or name.startswith(S3_SYSTEM_METADATA_PREFIX)


def s3_user_metadata(head):
    """The object's user metadata as a bounded, sorted dict (``x-amz-meta-`` keys without the prefix,
    which is how S3 returns them), without the keys VAMS writes for itself (is_system_metadata_key);
    ``{}`` when the object carries none. Each value is decoded (decode_metadata_value) before it is cut to
    S3_METADATA_VALUE_MAX_CHARS characters."""
    metadata = head.get("Metadata") or {}
    recorded = {}
    for key in sorted(key for key in metadata if not is_system_metadata_key(key))[:S3_METADATA_MAX_KEYS]:
        value = metadata[key]
        if value is None:
            continue
        text = decode_metadata_value(str(value))
        if not text.strip():
            continue
        recorded[str(key)] = text[:S3_METADATA_VALUE_MAX_CHARS]
    return recorded


def build_sys_file(name, ext, head, version_id, sha256_hex, detected_format=None):
    """The ``sys_file`` attribute every file class carries: the object's own facts (name, extension, size,
    content type, ETag, version, last-modified time), the user metadata stored on it, the format its
    leading bytes identify, and the digest when it was taken."""
    sys_file = {
        "name": name,
        "ext": ext,
        "sizeBytes": int(head.get("ContentLength", 0) or 0),
        "contentType": head.get("ContentType", "") or "",
        "etag": (head.get("ETag", "") or "").strip('"'),
        "versionId": version_id or "",
    }
    last_modified = _iso_timestamp(head.get("LastModified"))
    if last_modified:
        sys_file["lastModified"] = last_modified
    user_metadata = s3_user_metadata(head)
    if user_metadata:
        sys_file["s3Metadata"] = user_metadata
    if detected_format:
        sys_file["detectedFormat"] = detected_format
    if sha256_hex:
        sys_file["sha256"] = sha256_hex
    return sys_file


def fargate_reads_region(region):
    """Whether the Fargate render job, which runs in the VPC's isolated subnets, can read a bucket in
    ``region``: the deployment Region (``""`` or ``AWS_REGION``) through the S3 gateway endpoint, or a
    Region in ``CROSS_REGION_S3_ENDPOINT_REGIONS`` through the VPC's cross-Region S3 interface endpoint."""
    return (not region or region == os.environ.get("AWS_REGION", "")
            or region in manifestHelper.cross_region_s3_endpoint_regions())


def fargate_is_unreachable(render_branch, input_region):
    """True when an over-limit 3D file would go to the Fargate renderer but its bucket's Region is one the
    VPC cannot reach, so the size gate keeps it on NONE instead."""
    return (USE_FARGATE_RENDERER and render_branch in FARGATE_SOURCE_BRANCHES
            and not fargate_reads_region(input_region))


# The branches that render a 3D scene, the only ones whose files may go to the Fargate render job when they
# exceed the Lambda limits: the job runs the 3D render image's analysis (preview_pipeline/analysis), which
# reads the 3D formats only, so a file of any other class sent there pays for a Batch job and gets nothing.
FARGATE_SOURCE_BRANCHES = (fileClassifier.BRANCH_BLENDER, fileClassifier.BRANCH_RENDER3D)


def apply_size_gate(file_class, render_branch, size_bytes, point_count, input_region=""):
    """``(renderBranch, renderSkipped)`` after the Lambda render limits (``MAX_INPUT_FILE_SIZE_MB`` and,
    for a point cloud, ``MAX_POINT_CLOUD_POINTS``), which bound the 3D render branches only. A class that
    never renders keeps NONE with ``unsupported``. A MEDIA-branch file keeps MEDIA at any size: that branch
    applies its own bounds (the download bound, the reads by URL or by range, the text and chunk bounds).
    A 3D file over a limit goes to Fargate when the operator enabled that branch and the job can read the
    file's bucket Region (``input_region``), else to NONE with ``size``: no Lambda branch takes it, so the
    file is described from its attributes."""
    if render_branch == fileClassifier.BRANCH_NONE:
        return render_branch, common.RENDER_SKIPPED_UNSUPPORTED
    if render_branch == fileClassifier.BRANCH_MEDIA:
        return render_branch, None
    over_size = size_bytes > MAX_INPUT_FILE_SIZE_MB * 1024 * 1024
    over_points = (file_class == fileClassifier.CLASS_POINTCLOUD and point_count is not None
                   and point_count > MAX_POINT_CLOUD_POINTS)
    if not (over_size or over_points):
        return render_branch, None
    if (USE_FARGATE_RENDERER and render_branch in FARGATE_SOURCE_BRANCHES
            and fargate_reads_region(input_region)):
        return fileClassifier.BRANCH_FARGATE, None
    return fileClassifier.BRANCH_NONE, common.RENDER_SKIPPED_SIZE


def resolve_dependencies(config):
    """Whether the render branches load the files a scene references: the configuration's
    ``resolveDependencies``, else its earlier ``includeSiblingFiles``, else true."""
    value = config.get(RESOLVE_DEPENDENCIES_KEY)
    if value is None:
        value = config.get(LEGACY_RESOLVE_DEPENDENCIES_KEY)
    return common.as_bool(value, True)


def lambda_handler(event, context):
    """
    ConstructPipeline
    Classifies the input file, applies the Lambda limits, writes the analysis manifest with sys_file,
    and returns the pipeline state the render branches and the analysis steps read.
    """

    # VAMS reads this function's shared log group for the run's execution ids, so they go on every
    # line; the previous invocation's ids are removed first (see executionLogKeys).
    executionLogKeys.bind_execution_ids(logger, event)

    # Identifiers only: the state carries externalSfnTaskToken, so it is never rendered whole.
    logger.info("Event", jobName=event.get("jobName", ""), assetId=event.get("assetId", ""),
                databaseId=event.get("databaseId", ""),
                workflowExecutionId=event.get("workflowExecutionId", ""),
                inputS3AssetFilePath=event.get("inputS3AssetFilePath", ""), eventKeys=sorted(event))
    logger.info(f"Context: {context}")

    bucket, key = manifestHelper.parse_s3_uri(event["inputS3AssetFilePath"])
    aux_bucket, aux_prefix = manifestHelper.parse_s3_uri(event["inputOutputS3AssetAuxiliaryFilesPath"])
    config = manifestHelper.fetch_input_configuration(s3_client, event.get("inputConfigurationS3Location", ""))
    version_id = event.get("versionId", "") or ""
    input_region = event.get("inputBucketRegion", "") or ""
    input_s3 = _input_client(input_region)
    try:
        head = _head(bucket, key, version_id, input_s3)
    except ClientError as e:
        if not is_missing_input(e):
            raise
        # The file was deleted or archived before the run reached this step. The run ends with a plain reason the
        # process-output step records as the execution's error; the trace stays in this function's log.
        logger.warning(f"Input file missing: s3://{bucket}/{key} (version {version_id or 'current'})",
                       exc_info=True)
        common.write_execution_status(s3_client, event["outputS3AssetResultsPath"], ERROR_INPUT_FILE_MISSING,
                                      INPUT_FILE_MISSING_CAUSE)
        state = dict(event)
        state[INPUT_FILE_MISSING_STATE_KEY] = True
        return state
    version_id = version_id or (head.get("VersionId", "") or "")

    name = key.rsplit("/", 1)[-1]
    ext = os.path.splitext(name)[1].lower()
    file_ext = ext or "none"
    size_bytes = int(head.get("ContentLength", 0) or 0)

    sniff = _sniffer(bucket, key, version_id, input_s3)
    file_class, natural_branch = fileClassifier.classify(ext, sniff)

    point_count = None
    if file_class == fileClassifier.CLASS_POINTCLOUD and natural_branch != fileClassifier.BRANCH_NONE:
        point_count = fileClassifier.point_count_from_header(ext, sniff(fileClassifier.SNIFF_BYTES))

    render_branch, render_skipped = apply_size_gate(file_class, natural_branch, size_bytes, point_count,
                                                    input_region)

    sha256_hex = _sha256(bucket, key, version_id, input_s3) if size_bytes <= SHA256_MAX_BYTES else None
    sys_file = build_sys_file(name, ext, head, version_id, sha256_hex,
                              fileClassifier.detect_format(sniff(fileClassifier.SNIFF_BYTES)))

    manifest = common.new_analysis_manifest(file_class, render_branch, sys_file, render_skipped)
    if render_skipped == common.RENDER_SKIPPED_SIZE:
        manifest["warnings"].append(
            f"render skipped: the file exceeds the Lambda limits (sizeBytes={size_bytes}, "
            f"points={point_count}, maxInputFileSizeMb={MAX_INPUT_FILE_SIZE_MB}, "
            f"maxPointCloudPoints={MAX_POINT_CLOUD_POINTS})")
        if fargate_is_unreachable(natural_branch, input_region):
            manifest["warnings"].append(
                f"Fargate renderer not used: it runs in the VPC, which has no cross-Region Amazon S3 endpoint "
                f"for {input_region}, where the file's bucket is; the file is described from its attributes")
    manifest_uri = common.uri_join(event["inputOutputS3AssetAuxiliaryFilesPath"],
                                   common.ANALYSIS_MANIFEST_FILENAME)
    common.write_json(s3_client, manifest_uri, manifest)
    logger.info(f"Analysis manifest written: {manifest_uri} ({file_class}/{render_branch})")

    state = dict(event)
    state.update({
        "pipelineExecutionId": manifestHelper.pipeline_execution_id_from_event_prefix(
            event.get("orchestrationEventPrefix", "")),
        "versionId": version_id,
        "etag": sys_file["etag"],
        "fileSize": size_bytes,
        "contentType": sys_file["contentType"],
        "fileClass": file_class,
        "fileExt": file_ext,
        "renderBranch": render_branch,
        "renderSkipped": render_skipped,
        "analysisManifestS3Location": manifest_uri,
        "vectorSearchEnabled": VECTOR_SEARCH_ENABLED,
        "genAiAnalysisEnabled": GENAI_ANALYSIS_ENABLED,
        "analysisModelSupportsImages": ANALYSIS_MODEL_SUPPORTS_IMAGES,
        "status": "STARTING",
        # Split locations and template values for the branch handlers, which receive the whole state
        # as their event (a state machine cannot read S3).
        "inputBucket": bucket,
        "inputKey": key,
        "auxBucket": aux_bucket,
        "auxTempPrefix": aux_prefix,
        # Bucket name -> Region for the asset buckets outside the deployment Region; the branch
        # handlers sign each listed bucket's requests for its Region.
        "bucketRegions": bucket_regions(event),
        "renderViews": common.as_int(config.get("renderViews"), DEFAULT_RENDER_VIEWS),
        "maxTextChars": common.as_int(config.get("maxTextChars"), DEFAULT_MAX_TEXT_CHARS),
        RESOLVE_DEPENDENCIES_KEY: resolve_dependencies(config),
        "extractGeoLocation": common.as_bool(config.get("extractGeoLocation"), True),
        "videoSegmentSeconds": common.as_int(config.get("videoSegmentSeconds"), DEFAULT_VIDEO_SEGMENT_SECONDS),
        "contentChunking": common.as_bool(config.get("contentChunking"), DEFAULT_CONTENT_CHUNKING),
        "maxPointCloudPoints": MAX_POINT_CLOUD_POINTS,
        # Renders (3D views, keyframes, page rasters) exist only as analysis-model input, so the branches
        # produce them only when the GenAI layer is on and its model takes images.
        "renderImages": GENAI_ANALYSIS_ENABLED and ANALYSIS_MODEL_SUPPORTS_IMAGES,
    })
    # The classification outcome by its keys; the state itself carries externalSfnTaskToken.
    logger.info("State", fileClass=state.get("fileClass"), renderBranch=state.get("renderBranch"),
                renderSkipped=state.get("renderSkipped"),
                analysisManifestS3Location=state.get("analysisManifestS3Location"),
                vectorSearchEnabled=state.get("vectorSearchEnabled"),
                genAiAnalysisEnabled=state.get("genAiAnalysisEnabled"),
                renderImages=state.get("renderImages"),
                detectedFormat=sys_file.get("detectedFormat"), stateKeys=sorted(state))
    return state
