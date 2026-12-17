# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Stand-ins for torch, mmengine, mmdet3d and the upstream detector, and a fake S3 client.

Nothing here imports a native library. The upstream stubs follow the shape of the pinned detector closely
enough for the entry point's calls: the config models, the pipeline module with its replaceable factory,
the MMDet3D backend base class and the readers' exception types.
"""

import hashlib
import json
import sys
import types
from dataclasses import dataclass, field
from pathlib import Path

SCANNET18 = [
    "cabinet", "bed", "chair", "sofa", "table", "door", "window", "bookshelf", "picture", "counter",
    "desk", "curtain", "refrigerator", "shower curtain", "toilet", "sink", "bathtub", "other furniture",
]
CRAS9 = ["door", "window", "desk", "chair", "cabinet", "shelf", "bin", "board", "screen"]


class FakeClock:
    """A clock the tests advance by hand, so a run's timing is exact."""

    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


class FakeTensor:
    def __init__(self, shape):
        self.shape = tuple(shape)


class FakeModel:
    """A model whose head size follows ``bbox_head.num_classes`` of the config it was built from."""

    def __init__(self, cfg):
        self.cfg = cfg
        self.num_classes = cfg.model.bbox_head.num_classes
        self.loaded = None
        self.test_pipeline = []

    def state_dict(self):
        return {
            "backbone.conv.kernel": FakeTensor((3, 4)),
            "bbox_head.cls_conv.weight": FakeTensor((self.num_classes, 8)),
        }

    def load_state_dict(self, state, strict=True):
        self.loaded = (dict(state), strict)


def make_state(num_classes, extra_key=False, drop_key=False, wrong_shape=False):
    state = {
        "backbone.conv.kernel": FakeTensor((3, 4)),
        "bbox_head.cls_conv.weight": FakeTensor((num_classes, 8)),
    }
    if extra_key:
        state["extra.weight"] = FakeTensor((1,))
    if drop_key:
        del state["backbone.conv.kernel"]
    if wrong_shape:
        state["backbone.conv.kernel"] = FakeTensor((9, 9))
    return state


def write_checkpoint(path, num_classes=9, classes=CRAS9, unsafe=None, meta=True, **state_kwargs):
    """A fixture 'weights' file: JSON the stub torch understands, with the unsafe globals it should report."""
    body = {
        "unsafe": list(unsafe or []),
        "checkpoint": {"state_dict": {k: list(v.shape) for k, v in make_state(num_classes, **state_kwargs).items()}},
    }
    if meta:
        body["checkpoint"]["meta"] = {"dataset_meta": {"classes": list(classes)}, "base_model": "fcaf3d"}
    Path(path).write_text(json.dumps(body))
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


@dataclass
class Detection:
    label: str
    confidence: float
    center: list
    size: list
    heading: float
    aabb_min: list = None
    aabb_max: list = None


@dataclass
class PipelineResult:
    source_file: str
    detections: list
    segmentation: object = None
    scene_bounds_min: list = field(default_factory=lambda: [0.0, 0.0, 0.0])
    scene_bounds_max: list = field(default_factory=lambda: [1.0, 1.0, 1.0])
    tile_count: int = 1
    processing_time_seconds: float = 0.0
    model_name: str = ""
    model_version: str = ""
    device: str = "cuda:0"


class Cloud:
    def __init__(self, n):
        self.num_points = n


def _ns(value):
    if isinstance(value, dict):
        return types.SimpleNamespace(**{k: _ns(v) for k, v in value.items()})
    return value


class StubPipelineConfig:
    @staticmethod
    def model_validate(raw):
        config = _ns(raw)
        config.raw = raw
        return config


def install(monkeypatch, tmp_path, cuda=True, missing=()):
    """Put the stand-in modules in ``sys.modules`` and return a handle for the tests to steer them."""
    state = types.SimpleNamespace(
        calls=[], factory_seen=None, stub_backend_used=False, plan=(False, [0, 0, 0], [0, 0, 0]),
        plan_error=None, detections=[], parent_load_called=False, unsafe={}, load_kwargs=[],
        cloud_points=1000, header_count=1000, run_error=None, tiles=0, tile_seconds=1.0, clock=FakeClock(), init_model_raises_type_error=False,
        configs_dir=tmp_path / "mmdet3d_configs")
    state.configs_dir.mkdir(exist_ok=True)

    def module(name, **attrs):
        mod = types.ModuleType(name)
        mod.__dict__.update(attrs)
        monkeypatch.setitem(sys.modules, name, mod)
        return mod

    # torch
    def get_unsafe(path):
        return json.loads(Path(path).read_text()).get("unsafe", [])

    def torch_load(path, map_location=None, weights_only=None):
        state.load_kwargs.append({"map_location": map_location, "weights_only": weights_only})
        raw = json.loads(Path(path).read_text())["checkpoint"]
        out = dict(raw)
        out["state_dict"] = {k: FakeTensor(v) for k, v in raw["state_dict"].items()}
        return out

    serialization = types.SimpleNamespace(get_unsafe_globals_in_checkpoint=get_unsafe)
    cuda_ns = types.SimpleNamespace(is_available=lambda: cuda)
    torch = module("torch", cuda=cuda_ns, serialization=serialization, load=torch_load)
    for name in ("mmcv", "MinkowskiEngine", "mmcv.ops"):
        if name not in missing:
            module(name)

    # mmengine and mmdet3d
    class Config:
        @staticmethod
        def fromfile(path):
            count = 18
            text = Path(path).read_text() if Path(path).exists() else ""
            if text.startswith("num_classes="):
                count = int(text.split("=")[1])
            cfg = types.SimpleNamespace(model=types.SimpleNamespace(bbox_head=types.SimpleNamespace(num_classes=count)))
            cfg.dump = lambda p: Path(p).write_text(f"num_classes={cfg.model.bbox_head.num_classes}")
            return cfg

    module("mmengine", Config=Config)

    def init_model(config, checkpoint=None, device="cpu"):
        state.calls.append(("init_model", type(config).__name__, checkpoint))
        if state.init_model_raises_type_error and not isinstance(config, str):
            raise TypeError("config must be a filename")
        cfg = config if not isinstance(config, str) else Config.fromfile(config)
        return FakeModel(cfg)

    module("mmdet3d")
    module("mmdet3d.apis", init_model=init_model)
    if "mmdet3d" in missing:
        monkeypatch.setitem(sys.modules, "mmdet3d", None)

    # pointcloud_detect
    pkg = module("pointcloud_detect")
    pkg.__path__ = []
    config_mod = module("pointcloud_detect.config", PipelineConfig=StubPipelineConfig, ModelConfig=object)
    models_mod = module("pointcloud_detect.models", Detection=Detection, PipelineResult=PipelineResult)

    class FormatMismatchError(ValueError):
        pass

    class UnsupportedFormatError(ValueError):
        pass

    io_readers = module("pointcloud_detect.io_readers", FormatMismatchError=FormatMismatchError,
                        UnsupportedFormatError=UnsupportedFormatError,
                        detect_format=lambda p: Path(p).suffix.lstrip(".").lower())
    streaming = module("pointcloud_detect.streaming", is_streamable=lambda fmt: fmt in ("las", "laz", "e57"),
                       scan_bounds=lambda p, fmt: ([0, 0, 0], [1, 1, 1], state.header_count),
                       plan_tile_extents=lambda *args, **kwargs: [object()] * state.tiles)

    class Checkpoints:
        @staticmethod
        def enforce_weights_only():
            import os
            os.environ.setdefault("TORCH_FORCE_WEIGHTS_ONLY_LOAD", "1")

    class MMDet3DDetectionBackend:
        def __init__(self, device="auto"):
            self._model = None
            self._class_names = []
            self._num_dims = 6
            self._device = device

        def load_model(self, config):
            state.parent_load_called = True
            self._class_names = list(SCANNET18)
            self._model = object()

        def _resolve_device(self):
            return self._device if self._device != "auto" else "cuda:0"

        def detect(self, tile):
            return []

    backends = module("pointcloud_detect.backends")
    backends.__path__ = []
    mmdet3d_backend = module(
        "pointcloud_detect.backends.mmdet3d", MMDet3DDetectionBackend=MMDet3DDetectionBackend,
        DETECTION_CONFIGS={"fcaf3d_scannet": {"config": "fcaf3d/fcaf3d.py", "num_dims": "6", "coord_type": "DEPTH"}},
        SCANNET_CLASSES=list(SCANNET18), _find_mmdet3d_configs_dir=lambda: state.configs_dir)
    checkpoints = module("pointcloud_detect.backends.checkpoints", enforce_weights_only=Checkpoints.enforce_weights_only)
    backends.mmdet3d = mmdet3d_backend
    backends.checkpoints = checkpoints

    class StubBackend:
        def __init__(self):
            state.stub_backend_used = True

        def detect(self, tile):
            return []

    pipeline = module("pointcloud_detect.pipeline")

    def original_factory(config, device="auto"):
        return StubBackend()

    def read_point_cloud(path, max_points=None):
        return Cloud(min(state.cloud_points, max_points or state.cloud_points))

    def preprocess(cloud, config):
        return Cloud(cloud.num_points // 2)

    def plan_ingest(path, config):
        state.calls.append(("plan", config.preprocessing.max_points))
        if state.plan_error is not None:
            raise state.plan_error
        return state.plan

    def run_pipeline(path, config):
        state.calls.append(("run", config.preprocessing.max_points))
        if state.run_error is not None:
            raise state.run_error
        state.factory_seen = pipeline.create_detection_backend
        backend = pipeline.create_detection_backend(config.model, device=config.inference.device)
        cloud = pipeline.preprocess(pipeline.read_point_cloud(path, max_points=config.preprocessing.max_points), None)
        state.backend = backend
        if state.tiles:
            # The tiled route: plan, then one detect call per tile, each taking ``tile_seconds``.
            leaves = streaming.plan_tile_extents(None, None, config)
            for _ in leaves:
                state.clock.advance(state.tile_seconds)
                backend.detect(types.SimpleNamespace())
        out = Path(config.output.directory)
        (out / "input_detections.json").write_text("{}")
        return PipelineResult(source_file=str(path), detections=list(state.detections))

    pipeline.create_detection_backend = original_factory
    pipeline.read_point_cloud = read_point_cloud
    pipeline.preprocess = preprocess
    pipeline._plan_ingest = plan_ingest
    pipeline.run_pipeline = run_pipeline
    pkg.pipeline, pkg.config, pkg.io_readers, pkg.streaming = pipeline, config_mod, io_readers, streaming
    state.pipeline = pipeline
    state.io_readers = io_readers
    state.models = models_mod
    state.torch = torch
    state.original_factory = original_factory
    return state


class FakeBody:
    def __init__(self, data):
        self._data = data

    def iter_chunks(self, size):
        for i in range(0, len(self._data), size):
            yield self._data[i:i + size]

    def close(self):
        pass


class FakeS3Client:
    def __init__(self, region, store, log):
        self.region = region
        self.store = store
        self.log = log

    def head_object(self, **kwargs):
        self.log.append(("head", self.region, kwargs))
        data = self.store[(kwargs["Bucket"], kwargs["Key"])]
        return {"ContentLength": len(data), "VersionId": "v-head"}

    def get_object(self, **kwargs):
        self.log.append(("get", self.region, kwargs))
        data = self.store[(kwargs["Bucket"], kwargs["Key"])]
        return {"Body": FakeBody(data), "ContentLength": len(data), "VersionId": kwargs.get("VersionId", "v-get")}

    def put_object(self, **kwargs):
        self.log.append(("put", self.region, kwargs))
        self.store[(kwargs["Bucket"], kwargs["Key"])] = kwargs["Body"]
        self.last_put = kwargs


class FakeSfn:
    def __init__(self):
        self.successes = []
        self.failures = []

    def send_task_success(self, **kwargs):
        self.successes.append(kwargs)

    def send_task_failure(self, **kwargs):
        self.failures.append(kwargs)
