# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""The VAMS detection backend, its factory and the backend registry.

``VamsDetectionBackend`` extends the upstream MMDetection3D backend. It replaces ``load_model`` and moves
each box centre ``detect`` returns from the bottom of the box to its middle. For operator weights it builds
the model with the class count read from the weights file, then compares every key and shape of the model
with the file before loading it. The factory built here replaces the upstream factory for the run and never
returns a placeholder backend.
"""

import logging
import os
import tempfile
from dataclasses import dataclass, replace

from pointcloud_detect.backends import mmdet3d as upstream_mmdet3d
from pointcloud_detect.backends.mmdet3d import MMDet3DDetectionBackend

from .errors import UPSTREAM_MESSAGE, ClassMetaError, UpstreamContractError
from .weights import ORIGIN_OPTIN, WeightsInfo, has_url_scheme

logger = logging.getLogger("vams_pointcloud_labeling")

MAX_REPORTED_KEYS = 5

# Where the box centre sits in the tensor the upstream backend reads, per detection config. MMDetection3D
# stores a depth-frame box as (x, y, bottom z, dx, dy, dz, yaw), and the upstream code that follows
# ``detect`` (the axis-aligned box and the overlap removal) treats the centre as the middle of the box.
BOX_CENTER_BOTTOM = "bottom"
BOX_CENTER_GRAVITY = "gravity"
TENSOR_BOX_CENTER = {"fcaf3d_scannet": BOX_CENTER_BOTTOM}

# The upstream test pipeline picks the points a model sees with the global NumPy generator. Each tile starts
# from this seed, so two runs on the same file sample the same points.
SAMPLING_SEED = 0


def seed_sampling():
    """Set the global NumPy generator to ``SAMPLING_SEED``."""
    import numpy  # pyright: ignore[reportMissingImports]

    numpy.random.seed(SAMPLING_SEED)


def model_frame_origin(tile):
    """The whole-metre corner below a tile's points, or ``None`` for a tile that has none.

    The upstream backend casts a tile's coordinates to 32-bit floats for the model. At the size of a
    UTM coordinate a 32-bit float resolves a few centimetres at best, which leaves the model nothing to
    find. ``detect`` subtracts this corner in 64-bit floats before that cast and adds it back to each box.
    """
    xyz = getattr(tile, "xyz", None)
    if xyz is None or len(xyz) == 0:
        return None
    import numpy  # pyright: ignore[reportMissingImports]

    return numpy.floor(numpy.asarray(xyz, dtype=numpy.float64).min(axis=0))


def below_threshold_removed(detections, min_confidence):
    """The detections whose confidence is at least ``min_confidence``; all of them when it is ``None``.

    The upstream overlap removal compares every box with every box it has kept, and runs before the
    upstream confidence filter. A scan of many tiles hands it one low-confidence box after another, which
    takes hours. A box below the threshold can only suppress boxes with a lower confidence, which the
    filter removes anyway, so removing them here gives the same result.
    """
    if min_confidence is None:
        return detections
    return [detection for detection in detections if detection.confidence >= min_confidence]


def to_gravity_center(detection):
    """Move a bottom-centre box centre to the middle of the box: z plus half the height. Returns it."""
    center = detection.center.copy()
    center[2] = float(center[2]) + float(detection.size[2]) / 2.0
    detection.center = center
    return detection


def compare_state_dicts(model_state, file_state):
    """The differences between a model's state dict and the file's, as a list of short strings.

    Reports a key the model has and the file lacks, a key the file has and the model lacks, and a key whose
    shape differs. An empty list means the two match key for key and shape for shape.
    """
    problems = []
    missing = sorted(set(model_state) - set(file_state))
    unexpected = sorted(set(file_state) - set(model_state))
    if missing:
        problems.append(f"{len(missing)} key(s) missing from the weights file, for example {missing[:MAX_REPORTED_KEYS]}")
    if unexpected:
        problems.append(
            f"{len(unexpected)} key(s) in the weights file the model does not have, for example "
            f"{unexpected[:MAX_REPORTED_KEYS]}")
    mismatched = []
    for name in sorted(set(model_state) & set(file_state)):
        model_shape = tuple(getattr(model_state[name], "shape", ()))
        file_shape = tuple(getattr(file_state[name], "shape", ()))
        if model_shape != file_shape:
            mismatched.append(f"{name}: model {model_shape} file {file_shape}")
    if mismatched:
        problems.append(f"{len(mismatched)} shape mismatch(es), for example {mismatched[:MAX_REPORTED_KEYS]}")
    return problems


class VamsDetectionBackend(MMDet3DDetectionBackend):
    """The upstream MMDetection3D detection backend with a ``load_model`` that matches the weights file."""

    def __init__(self, device="auto", weights=None, guard=None, min_confidence=None):
        super().__init__(device=device)
        self._weights = weights
        self._guard = guard
        self._min_confidence = min_confidence
        self._model_key = None

    @property
    def class_names(self):
        return list(self._class_names)

    def load_model(self, config):
        weights = self._weights
        if weights is None:
            raise ClassMetaError("No weights were supplied to the detection backend.")
        self._model_key = config.detection.config
        if weights.origin == ORIGIN_OPTIN:
            # Upstream's own loader fetches the pinned checkpoint and uses the stock class list.
            super().load_model(config)
            return
        self._load_operator_model(config, weights)

    def detect(self, tile):
        """The upstream detections in the tile's own coordinates, each centre at the middle of the box."""
        seed_sampling()
        origin = model_frame_origin(tile)
        if origin is not None:
            tile = replace(tile, xyz=tile.xyz - origin)
        detections = below_threshold_removed(super().detect(tile), self._min_confidence)
        if origin is not None:
            for detection in detections:
                detection.center = detection.center + origin
        if self._guard is not None:
            self._guard.tile_done()
        if TENSOR_BOX_CENTER.get(self._model_key) == BOX_CENTER_BOTTOM:
            detections = [to_gravity_center(detection) for detection in detections]
        return detections

    def _load_operator_model(self, config, weights):
        from mmdet3d.apis import init_model  # pyright: ignore[reportMissingImports]
        from mmengine import Config  # pyright: ignore[reportMissingImports]

        from pointcloud_detect.backends import checkpoints

        model_key = config.detection.config
        info = upstream_mmdet3d.DETECTION_CONFIGS.get(model_key)
        if info is None:
            logger.error("The detection config %r is not known to the detector.", model_key)
            raise UpstreamContractError(UPSTREAM_MESSAGE)
        if has_url_scheme(str(config.detection.weights)):
            raise ClassMetaError("The weights location must be a local file.")

        self._num_dims = int(info["num_dims"])
        config_path = str(upstream_mmdet3d._find_mmdet3d_configs_dir() / info["config"])
        model_config = Config.fromfile(config_path)
        model_config.model.bbox_head.num_classes = len(weights.classes)

        checkpoints.enforce_weights_only()
        device = self._resolve_device()
        model = _build_model(init_model, model_config, device)

        problems = compare_state_dicts(model.state_dict(), weights.state_dict)
        if problems:
            raise ClassMetaError(
                "The weights file does not fit the model built for its " f"{len(weights.classes)} classes: "
                + "; ".join(problems))
        try:
            model.load_state_dict(weights.state_dict, strict=True)
        except Exception as error:
            raise ClassMetaError(
                f"The weights file did not load into the model ({type(error).__name__}).") from error

        self._model = model
        self._class_names = list(weights.classes)
        logger.info("Loaded detection model %s with %d classes from operator weights on %s",
                    model_key, len(self._class_names), device)


def _build_model(init_model, model_config, device):
    """Build the model from a config object, falling back to a config file when the loader needs a path."""
    try:
        return init_model(model_config, None, device=device)
    except TypeError:
        with tempfile.TemporaryDirectory(dir=os.environ.get("TMPDIR") or "/tmp") as folder:
            path = os.path.join(folder, "model_config.py")
            model_config.dump(path)
            return init_model(path, None, device=device)


@dataclass
class BackendLoadOptions:
    model_config: object
    device: str
    guard: object = None
    min_confidence: object = None


def _load_mmdetection3d(weights, options):
    backend = VamsDetectionBackend(device=options.device, weights=weights, guard=options.guard,
                                   min_confidence=options.min_confidence)
    backend.load_model(options.model_config)
    return backend


def _detect_to_common(result):
    """The detections of a pipeline result as plain dictionaries: label, confidence, box in two forms."""
    common = []
    for detection in result.detections:
        entry = {
            "label": str(detection.label),
            "confidence": float(detection.confidence),
            "center": [float(v) for v in detection.center],
            "size": [float(v) for v in detection.size],
            "heading": float(detection.heading),
            "aabbMin": None,
            "aabbMax": None,
        }
        if getattr(detection, "aabb_min", None) is not None and getattr(detection, "aabb_max", None) is not None:
            entry["aabbMin"] = [float(v) for v in detection.aabb_min]
            entry["aabbMax"] = [float(v) for v in detection.aabb_max]
        common.append(entry)
    return common


@dataclass
class BackendSpec:
    load: object
    detect_to_common: object


# One entry per backend, keyed by the model.backend value the sidecar records. A second model adds an entry
# here, a weights map entry and an architecture value.
BACKENDS = {"mmdetection3d": BackendSpec(load=_load_mmdetection3d, detect_to_common=_detect_to_common)}


class BackendHolder:
    """The backend the factory built, so the run can read its class list afterwards."""

    def __init__(self):
        self.backend = None


def make_factory(weights, backend_name="mmdetection3d", holder=None, guard=None, min_confidence=None):
    """A replacement for ``pointcloud_detect.pipeline.create_detection_backend``.

    It builds and loads the VAMS backend for the weights of this run. It does not catch ImportError and
    never returns a placeholder backend: a failure to load the model is a failure of the run.
    """
    spec = BACKENDS[backend_name]

    def vams_create_backend(config, device="auto"):
        backend = spec.load(weights, BackendLoadOptions(model_config=config, device=device, guard=guard,
                                                        min_confidence=min_confidence))
        if holder is not None:
            holder.backend = backend
        return backend

    return vams_create_backend


class installed_factory:
    """Context manager that replaces the factory attribute on the upstream pipeline module for a run."""

    FACTORY_ATTRIBUTE = "create_detection_backend"

    def __init__(self, pipeline_module, factory):
        self._module = pipeline_module
        self._factory = factory
        self._original = None

    def __enter__(self):
        if not hasattr(self._module, self.FACTORY_ATTRIBUTE):
            logger.error("The upstream pipeline module has no %s; the pinned source changed.", self.FACTORY_ATTRIBUTE)
            raise UpstreamContractError(UPSTREAM_MESSAGE)
        self._original = getattr(self._module, self.FACTORY_ATTRIBUTE)
        setattr(self._module, self.FACTORY_ATTRIBUTE, self._factory)
        return self

    def __exit__(self, *exc):
        setattr(self._module, self.FACTORY_ATTRIBUTE, self._original)
        return False


def label_index(classes, label):
    """The index of a class name in the weights file's class list, or -1 for a name it does not hold."""
    try:
        return list(classes).index(label)
    except ValueError:
        return -1
