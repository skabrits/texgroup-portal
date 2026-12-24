# syntax=docker/dockerfile:1
# Compile on any linux/amd64 Docker builder. The target is Pascal and a pre-AVX Xeon.
FROM ubuntu:22.04 AS weights
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates curl \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /weights
ARG WEIGHTS=https://huggingface.co/unsloth/Qwen3.5-4B-GGUF/resolve/951946068e7924e25f038e1eab76cd0f976c2619
RUN curl --retry 5 --retry-all-errors -fsSL "$WEIGHTS/Qwen3.5-4B-Q4_K_M.gguf" -o qwen.gguf \
    && echo '00fe7986ff5f6b463e62455821146049db6f9313603938a70800d1fb69ef11a4  qwen.gguf' | sha256sum -c -
RUN curl --retry 5 --retry-all-errors -fsSL "$WEIGHTS/mmproj-F16.gguf" -o vision.gguf \
    && echo 'cd88edcf8d031894960bb0c9c5b9b7e1fea6ebee02b9f7ce925a00d12891f864  vision.gguf' | sha256sum -c -

FROM nvidia/cuda:12.8.1-devel-ubuntu22.04@sha256:a99a1860ba8e2916e5c3e73b72ec4c4301653a84586e05bfc9a2aa2d58027e97 AS compiler
ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential ca-certificates cmake git ninja-build \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /src
RUN git clone --depth 1 --branch v1.2.0 https://github.com/ggml-org/llama.cpp.git . \
    && git rev-parse HEAD | grep -Fx 7b923e60af99239b876f33c192b736623ab573cf
ARG BUILD_JOBS=2
RUN cmake -S . -B build -G Ninja -DCMAKE_BUILD_TYPE=Release \
    -DGGML_CUDA=ON -DCMAKE_CUDA_ARCHITECTURES=61 -DGGML_NATIVE=OFF -DBUILD_SHARED_LIBS=OFF \
    -DGGML_SSE42=OFF -DGGML_AVX=OFF -DGGML_AVX2=OFF -DGGML_F16C=OFF -DGGML_FMA=OFF -DGGML_BMI2=OFF \
    -DCMAKE_C_FLAGS="-march=core2 -msse4.1" -DCMAKE_CXX_FLAGS="-march=core2 -msse4.1" \
    -DLLAMA_BUILD_SERVER=ON -DLLAMA_BUILD_UI=OFF -DLLAMA_OPENSSL=OFF \
    -DLLAMA_BUILD_TESTS=OFF -DLLAMA_BUILD_EXAMPLES=OFF -DLLAMA_BUILD_TOOLS=ON \
    && cmake --build build --target llama-server --parallel "$BUILD_JOBS" \
    && test -x build/bin/llama-server

FROM nvidia/cuda:12.8.1-runtime-ubuntu22.04@sha256:4a801ef9232d2b05e69df4eb8aa054dbbe2824e5499e1e6e857320bb01ac41a9
RUN apt-get update && apt-get install -y --no-install-recommends curl libgomp1 libstdc++6 \
    && rm -rf /var/lib/apt/lists/*
COPY --from=compiler /src/build/bin/ /opt/llama/
COPY --from=weights /weights/ /models/
COPY --chmod=0555 serve-pascal.sh /opt/llama/serve
ENV CUDA_CACHE_PATH=/tmp/cuda-cache XDG_CACHE_HOME=/tmp/cache LD_LIBRARY_PATH=/opt/llama:/usr/local/cuda/lib64:/usr/local/nvidia/lib:/usr/local/nvidia/lib64
USER 10001:10001
HEALTHCHECK --start-period=60s --interval=15s --timeout=5s --retries=5 CMD ["curl","-fsS","--max-time","4","http://127.0.0.1:11434/health"]
ENTRYPOINT ["/opt/llama/serve"]
