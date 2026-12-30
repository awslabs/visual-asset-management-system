#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""Runs NVIDIA FoundationFlow (installed from its pinned clone) on checked RGB-D frames."""

import logging
import time

logger = logging.getLogger(__name__)


def correlation_backend() -> str:
    """``cuda`` when FoundationFlow's compiled correlation kernel loaded, else ``pytorch`` (its slower
    fallback). The image build fails without the kernel, so ``pytorch`` here means the kernel did not
    load on this GPU."""
    from foundationflow.model.motion import correlation  # noqa: PLC0415

    return "cuda" if getattr(correlation, "foundationflow_correlation", None) is not None else "pytorch"


def gpu_description() -> str:
    import torch  # noqa: PLC0415

    if not torch.cuda.is_available():
        return "no GPU"
    props = torch.cuda.get_device_properties(0)
    return f"{props.name} ({props.total_memory / 1024 ** 3:.1f} GiB, compute capability {props.major}.{props.minor})"


def free_gpu_bytes() -> int:
    import torch  # noqa: PLC0415

    if not torch.cuda.is_available():
        return 0
    free, _total = torch.cuda.mem_get_info()
    return int(free)


def load_model(checkpoint_path, precision: str):
    """The FoundationFlow model, loaded from the verified checkpoint (``torch.load`` with
    ``weights_only=True`` and a format check, inside upstream's loader)."""
    import torch  # noqa: PLC0415
    from foundationflow import FoundationFlow  # noqa: PLC0415

    if not torch.cuda.is_available():
        raise RuntimeError("No CUDA GPU is visible to the container; FoundationFlow runs on an NVIDIA GPU")
    capability = torch.cuda.get_device_capability(0)
    if capability[0] < 8:
        raise RuntimeError(
            f"The GPU has compute capability {capability[0]}.{capability[1]}; FoundationFlow runs on NVIDIA Ampere "
            "(8.0) or newer GPUs")
    started = time.time()
    model = FoundationFlow.from_pretrained(str(checkpoint_path), precision=precision)
    logger.info(f"Model loaded in {time.time() - started:.1f}s, precision {model.config.get('inference_precision')}")
    backend = correlation_backend()
    if backend == "cuda":
        logger.info("Correlation: the compiled CUDA kernel is in use")
    else:
        logger.warning("Correlation: the CUDA kernel did not load; the slower PyTorch fallback is in use")
    return model


def predict(model, frames, depth_scale: float, camera_motion_fusion: bool):
    """(scene flow as numpy arrays, inference seconds, peak GPU memory in bytes) for one pair."""
    import torch  # noqa: PLC0415

    torch.cuda.reset_peak_memory_stats()
    torch.cuda.synchronize()
    started = time.perf_counter()
    result = model.predict(
        frames.rgb1, frames.rgb2, frames.depth1, frames.depth2, frames.intrinsics,
        depth_scale=depth_scale, camera_motion_fusion=camera_motion_fusion)
    torch.cuda.synchronize()
    seconds = time.perf_counter() - started
    peak = int(torch.cuda.max_memory_allocated())
    return result.numpy(), seconds, peak


def precision_in_use(model) -> str:
    """The precision upstream settled on (it falls back from bf16 to fp32 on GPUs without bf16)."""
    return str(model.config.get("inference_precision", "fp32"))
