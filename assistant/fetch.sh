#!/bin/sh
set -eu
model=qwen3.5:4b-q4_K_M
ollama serve &
server=$!
trap 'kill "$server" 2>/dev/null || true' EXIT
attempt=0
until ollama list >/dev/null 2>&1; do
    kill -0 "$server"
    attempt=$((attempt + 1))
    [ "$attempt" -le 60 ] || exit 1
    /tools/busybox sleep 1
done
ollama pull "$model"
ollama show "$model"
# Ollama verifies downloaded blobs. Refuse a re-tagged manifest under this release.
ollama list | /tools/busybox grep -Ei '^qwen3[.]5:4b-q4_k_m[[:space:]]+d8b0f5e9760c[[:space:]]'
