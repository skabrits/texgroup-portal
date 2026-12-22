#!/bin/sh
# Build locally. Only the explicit push-all command publishes images.
set -eu
cd "$(dirname "$0")/.."
portal=skabrits/texgroup-portal:1.8.0
iam=skabrits/texgroup-iam:1.7.2
postgres=skabrits/texgroup-postgres:16-1.2.0
runner=skabrits/texgroup-runner:1.7.2
adapter=skabrits/texgroup-adapter:1.2.0
case "${1:-all}" in
    portal) docker build --pull -t "$portal" -f Dockerfile . ;;
    iam) docker build --pull -t "$iam" -f iam/Dockerfile . ;;
    postgres) docker build --pull -t "$postgres" -f ops/postgres.Dockerfile . ;;
    adapter) docker build --pull -t "$adapter" -f runner/Dockerfile runner ;;
    runner) docker build --pull -t "$runner" -f runner/supervisor.Dockerfile . ;;
    all)
        for target in portal iam postgres runner adapter; do
            sh ops/build-images.sh "$target"
        done
        ;;
    push-all)
        docker image inspect "$portal" "$iam" "$postgres" "$runner" "$adapter" >/dev/null
        for image in "$postgres" "$adapter" "$runner" "$iam" "$portal"; do
            docker push "$image"
        done
        ;;
    *) echo 'Usage: sh ops/build-images.sh [portal|iam|postgres|runner|adapter|all|push-all]' >&2
       exit 2 ;;
esac
