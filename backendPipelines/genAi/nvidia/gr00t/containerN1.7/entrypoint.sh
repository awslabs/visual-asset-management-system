#!/bin/bash
set -e

cd /workspace

# The upstream framework commit the image was built from, so a run's log names the inference
# code it actually ran.
if [ -f /workspace/VAMS_UPSTREAM_COMMIT ]; then
    echo "Isaac-GR00T commit: $(cat /workspace/VAMS_UPSTREAM_COMMIT)"
fi

# Ensure PYTHONPATH includes workspace for gr00t imports
export PYTHONPATH=/workspace:${PYTHONPATH}
# The fine-tune and evaluation processes log through loguru; INFO keeps their step and metric lines.
export LOGURU_LEVEL=${LOGURU_LEVEL:-INFO}
# albumentations otherwise asks PyPI for a newer release each time it is imported.
export NO_ALBUMENTATIONS_UPDATE=1

# Preventive: disable hf_xet chunked transfer. The xet client has been
# observed to deadlock in futex_wait partway through multi-GB HF downloads
# while holding the HF cache lockfile, with no recovery. gr00t downloads
# the base model (nvidia/GR00T-N1.7-3B, ~7GB) and its backbone (nvidia/Cosmos-Reason2-2B, ~5GB) via HuggingFace on
# first run. Falling back to standard HF transport is slower but reliable.
export HF_HUB_DISABLE_XET=1
export HF_XET_DISABLE=1

# Sweep stale xet/hf download artifacts from prior crashed runs.
HF_CACHE=${HF_HOME:-/mnt/efs/gr00t-models/hf_cache}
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

cd /opt/ml/code

# Execute the command passed by Batch (e.g., python __main__.py {json})
exec "$@"
