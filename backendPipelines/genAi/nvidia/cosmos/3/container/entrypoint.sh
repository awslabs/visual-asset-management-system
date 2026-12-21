#!/bin/bash
set -e

cd /opt/cosmos-framework

# The upstream framework commit the image was built from, so a run's log names the inference code it
# actually ran.
if [ -f /opt/cosmos-framework/VAMS_UPSTREAM_COMMIT ]; then
    echo "cosmos-framework commit: $(cat /opt/cosmos-framework/VAMS_UPSTREAM_COMMIT)"
fi

# HF transport hardening (observed xet client deadlocks mid-download in the
# predict pipeline). Fall back to the standard HF transport.
export HF_HUB_DISABLE_XET=1
export HF_XET_DISABLE=1

# Sweep stale download artifacts from prior crashed runs.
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

cd /opt/ml/code

# Execute the command passed by Batch (e.g., python __main__.py {json})
exec "$@"
