#!/bin/sh
# Build locally. Only the explicit push-all command publishes images.
set -eu
cd "$(dirname "$0")/.."
portal=skabrits/texgroup-portal:1.37.0
local4b=skabrits/texgroup-assistant:qwen35-4b-sm61-v1
qwen4b=skabrits/texgroup-assistant:qwen35-4b-v1
agent=skabrits/texgroup-agent:1.15.0
iam=skabrits/texgroup-iam:1.8.5
postgres=skabrits/texgroup-postgres:16-1.2.0
runner=skabrits/texgroup-runner:1.9.1
adapter=skabrits/texgroup-adapter:1.2.0
case "${1:-all}" in
    portal) docker build --pull -t "$portal" -f Dockerfile . ;;
    qwen-local) docker build --platform linux/amd64 --pull -t "$local4b" -f assistant/Dockerfile.pascal assistant ;;
    qwen4b) docker build --platform linux/amd64 --pull -t "$qwen4b" -f assistant/Dockerfile assistant ;;
    agent) docker build --pull -t "$agent" -f agent/Dockerfile agent ;;
    iam) docker build --pull -t "$iam" -f iam/Dockerfile . ;;
    postgres) docker build --pull -t "$postgres" -f ops/postgres.Dockerfile . ;;
    adapter) docker build --pull -t "$adapter" -f runner/Dockerfile runner ;;
    runner) docker build --pull -t "$runner" -f runner/supervisor.Dockerfile . ;;
    all)
        for target in portal agent iam postgres runner adapter; do
            sh ops/build-images.sh "$target"
        done
        ;;
    push-all)
        docker image inspect "$portal" "$agent" "$iam" "$postgres" "$runner" "$adapter" >/dev/null
        for image in "$postgres" "$adapter" "$runner" "$iam" "$agent" "$portal"; do
            docker push "$image"
        done
        ;;
    *) echo 'Usage: sh ops/build-images.sh [portal|qwen-local|qwen4b|agent|iam|postgres|runner|adapter|all|push-all]' >&2
       exit 2 ;;
esac
