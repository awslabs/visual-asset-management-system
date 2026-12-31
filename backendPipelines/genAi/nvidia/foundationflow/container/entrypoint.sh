#!/bin/bash
set -e

# The upstream commit the image was built from, so a run's log names the model code it ran.
if [ -f /opt/foundationflow/VAMS_UPSTREAM_COMMIT ]; then
    echo "FoundationFlow commit: $(cat /opt/foundationflow/VAMS_UPSTREAM_COMMIT)"
fi

echo "=== GPU Diagnostics ==="
echo "NVIDIA_VISIBLE_DEVICES=${NVIDIA_VISIBLE_DEVICES:-not set}"
nvidia-smi 2>&1 | head -12 || echo "nvidia-smi not available"
python -c "import torch; print(f'torch {torch.__version__}, cuda.is_available()={torch.cuda.is_available()}, device_count={torch.cuda.device_count()}')" 2>&1 || echo "torch CUDA check failed"
echo "=== End GPU Diagnostics ==="

# The xet transfer client can stall partway through a large download while holding the cache lock file;
# the checkpoint is one 1.27 GB file, fetched over plain HTTPS instead.
export HF_HUB_DISABLE_XET=1
export HF_XET_DISABLE=1

# Sweep stale download artefacts from earlier crashed runs. The cache is on a shared EFS mount: another
# job may be downloading into it right now, so only files older than any live job are removed. That age
# comes from the job definition (HF_CACHE_STALE_MINUTES, derived from the Batch attempt duration); without
# a whole number of minutes nothing is removed.
HF_CACHE=${HF_HOME:-/mnt/efs/foundationflow-models/hf_cache}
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

# Execute the command passed by Batch (python __main__.py {json})
exec "$@"
