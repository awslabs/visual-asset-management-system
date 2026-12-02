#!/bin/bash
set -e

cd /opt/cosmos-predict2.5

# The upstream framework commit the image was built from, so a run's log names the inference code it
# actually ran -- and, for the checkpoint_db patch below, the revision its pattern was written against.
if [ -f /opt/cosmos-predict2.5/VAMS_UPSTREAM_COMMIT ]; then
    echo "cosmos-predict2.5 commit: $(cat /opt/cosmos-predict2.5/VAMS_UPSTREAM_COMMIT)"
fi

# Ensure deps are synced (fast if already done during build)
uv sync --locked --extra=${CUDA_NAME:-cu128} 2>/dev/null || true

# Disable hf_xet chunked transfer: we observed the xet client deadlocking in
# futex_wait partway through a ~5GB checkpoint download while holding the HF
# cache lockfile, with no recovery. Falling back to the standard HF transport
# is slower but reliable.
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
CHECKPOINT_DB=/opt/cosmos-predict2.5/cosmos_predict2/_src/imaginaire/utils/checkpoint_db.py
if [ -f "$CHECKPOINT_DB" ] && ! grep -q "VAMS_PATCHED_CHECKOUTPUT" "$CHECKPOINT_DB"; then
    python -c "
import re, pathlib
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
