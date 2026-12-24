#!/bin/sh
set -eu

# The smaller profile also uses a smaller physical batch to reduce scratch space.
case "${AGENT_CONTEXT:-16384}" in
    16384) context=16384; ubatch=128 ;;
    8192) context=8192; ubatch=64 ;;
    *) echo 'AGENT_CONTEXT must be 8192 or 16384' >&2; exit 2 ;;
esac

exec /opt/llama/llama-server \
    --host 0.0.0.0 --port 11434 --offline --no-webui --no-slots \
    --model /models/qwen.gguf --alias qwen35-4b \
    --mmproj /models/vision.gguf --no-mmproj-offload --image-max-tokens 768 \
    --parallel 1 --threads 2 --threads-batch 2 --ctx-size "$context" \
    --batch-size 256 --ubatch-size "$ubatch" --cache-ram 0 --ctx-checkpoints 0 \
    --n-gpu-layers all --fit off --flash-attn auto \
    --jinja --reasoning on --reasoning-format deepseek --reasoning-budget 512
