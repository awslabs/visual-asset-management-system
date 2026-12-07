#!/bin/bash
set -e

# The upstream framework commit the image was built from, so a run's log names the inference
# code it actually ran -- and, for the checkpoint_db patch below, the revision its
# pattern was written against.
if [ -f /opt/cosmos-transfer2.5/VAMS_UPSTREAM_COMMIT ]; then
    echo "cosmos-transfer2.5 commit: $(cat /opt/cosmos-transfer2.5/VAMS_UPSTREAM_COMMIT)"
fi

# The CUDA forward-compatibility libraries in /usr/local/cuda*/compat are deliberately NOT placed on
# LD_LIBRARY_PATH. cosmos-transfer2.5 needs CUDA 12.8, which the AL2023 NVIDIA AMI's driver satisfies
# natively. Forward compatibility only applies when the host driver is OLDER than the container's CUDA
# version, and it is not backwards compatible: a compat libcuda.so.1 that precedes the host-mounted
# driver makes CUDA initialization fail with error 803, "system has unsupported display driver / cuda
# driver combination". The compat directory stays on disk for Triton's compile-time linking.

# Pick up the host-mounted NVIDIA driver libraries the container runtime injects.
ldconfig 2>/dev/null || true

# Ensure Python.h is findable for Triton JIT compilation. The Dockerfile already links the venv
# headers into /usr/include/python3.10 at build time (as root); this is only a fallback and must
# never abort the entrypoint — the runtime user (uid 10000) cannot write under /usr/include, so the
# mkdir/ln are guarded to no-op rather than fail under `set -e`.
if [ ! -f /usr/include/python3.10/Python.h ]; then
    PYTHON_INCLUDE=$(python -c "import sysconfig; print(sysconfig.get_path('include'))" 2>/dev/null)
    if [ -n "$PYTHON_INCLUDE" ] && [ -f "$PYTHON_INCLUDE/Python.h" ]; then
        mkdir -p /usr/include/python3.10 2>/dev/null && \
            ln -sf "$PYTHON_INCLUDE"/* /usr/include/python3.10/ 2>/dev/null || \
            echo "Python.h not linkable at runtime (expected: linked at build time)"
    fi
fi

# Log GPU diagnostics
echo "=== GPU Diagnostics ==="
nvidia-smi 2>&1 | head -5 || echo "nvidia-smi not available"
echo "LD_LIBRARY_PATH=${LD_LIBRARY_PATH}"
python -c "import torch; print(f'torch.cuda.is_available()={torch.cuda.is_available()}, device_count={torch.cuda.device_count()}')" 2>&1 || echo "torch CUDA check failed"
# The NCCL wheel this job runs with; the image installs it from requirements-nccl.lock.
python -c "import importlib.metadata as m; print('nvidia-nccl-cu12', m.version('nvidia-nccl-cu12'))" 2>&1 || echo "nvidia-nccl-cu12 version check failed"
echo "=== End GPU Diagnostics ==="

cd /opt/cosmos-transfer2.5

# No `uv sync` here. The image build already synced upstream's environment at the pinned commit and
# then installed the hashed NCCL wheel over it. A sync at job start would put upstream's locked NCCL
# back (nvidia-nccl-cu12 2.26.2 for the cu128 extra), and it can do so from the image's uv cache with
# no network. tests/test_cosmos_transfer_runtime_environment.py keeps environment changes out of this
# script.

# Disable hf_xet chunked transfer: the xet client has been observed to
# deadlock in futex_wait partway through multi-GB checkpoint downloads while
# holding the HF cache lockfile. Falling back to standard HF transport is
# slower but reliable.
export HF_HUB_DISABLE_XET=1
export HF_XET_DISABLE=1

# Sweep stale xet/hf download artifacts from prior crashed runs so a fresh
# download can proceed without tripping on orphaned lockfiles or partial blobs.
HF_CACHE=${HF_HOME:-/mnt/efs/cosmos-models/hf_cache}
# The cache is on a shared EFS mount: another job, on this or another instance, may be downloading into
# it right now, so only files older than any live job are removed (#1689). That age comes from the job
# definition (HF_CACHE_STALE_MINUTES, derived from the Batch attempt duration in hfCacheStale.ts);
# without a whole number of minutes nothing is removed.
STALE_MINUTES=${HF_CACHE_STALE_MINUTES:-}
if [ -d "$HF_CACHE" ] && [[ "$STALE_MINUTES" =~ ^[1-9][0-9]*$ ]]; then
    find "$HF_CACHE" -name "*.incomplete" -mmin +"$STALE_MINUTES" -delete 2>/dev/null || true
    find "$HF_CACHE" -name "*.lock"       -mmin +"$STALE_MINUTES" -delete 2>/dev/null || true
    if [ -d "$HF_CACHE/xet" ]; then
        find "$HF_CACHE/xet" -mindepth 1 -type f -mmin +"$STALE_MINUTES" -delete 2>/dev/null || true
    fi
elif [ -d "$HF_CACHE" ]; then
    echo "HF_CACHE_STALE_MINUTES is not set to a whole number of minutes; leaving the shared cache as it is" >&2
fi

# Cosmos's checkpoint_db._hf_download() does two back-to-back subprocess calls:
# `uvx hf download ...` then `uvx hf download ... --quiet` wrapped in
# subprocess.check_output. The patch silences the second call's progress
# output, which is many thousands of lines on a multi-GB download and buries
# the surrounding log.
#
# It is NOT a deadlock fix, whatever an earlier version of this comment said:
# check_output pipes stdout only and drains it through communicate(), and
# stderr is inherited, so there is no stderr pipe to fill. Measured: a child
# writing ~14 MB to stderr returns in 0.4 s with stderr=DEVNULL and 2.2 s
# inherited, every line drained, while a Popen(stdout=PIPE) with no reader DID
# hang -- so the harness can see a real deadlock and this is not one.
# See backendPipelines/CLAUDE.md, which forbids restating that claim.
CHECKPOINT_DB=/opt/cosmos-transfer2.5/cosmos_transfer2/_src/imaginaire/utils/checkpoint_db.py
if [ -f "$CHECKPOINT_DB" ] && ! grep -q "VAMS_PATCHED_CHECKOUTPUT" "$CHECKPOINT_DB"; then
    python -c "
import pathlib
p = pathlib.Path('$CHECKPOINT_DB')
src = p.read_text()
old = 'return subprocess.check_output([*cmd, \"--quiet\"], text=True, env=dict(os.environ) | {\"HF_HUB_OFFLINE\": \"1\"}).strip()'
new = 'return subprocess.check_output([*cmd, \"--quiet\"], text=True, stderr=subprocess.DEVNULL, env=dict(os.environ) | {\"HF_HUB_OFFLINE\": \"1\"}).strip()  # VAMS_PATCHED_CHECKOUTPUT'
if old in src:
    p.write_text(src.replace(old, new))
    print('[VAMS] Patched checkpoint_db._hf_download')
else:
    print('[VAMS] checkpoint_db.py already patched or pattern changed — skipping')
"
fi

cd /opt/ml/code

# Execute the command passed by Batch (e.g., python __main__.py {json})
exec "$@"
