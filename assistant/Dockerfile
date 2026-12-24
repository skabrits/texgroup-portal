# Reuse the runner already tested on the TeXgroup GTX 1050 Ti.
FROM busybox:1.37.0-musl AS tools
FROM skabrits/texgroup-assistant:qwen35-2b-v1 AS runtime

FROM runtime AS download
USER 0
ENV OLLAMA_MODELS=/opt/qwen4b OLLAMA_HOST=127.0.0.1:11434 HOME=/tmp
COPY --from=tools /bin/busybox /tools/busybox
COPY fetch.sh /tools/fetch.sh
RUN ["/tools/busybox", "sh", "/tools/fetch.sh"]

FROM runtime
ENV OLLAMA_MODELS=/opt/qwen4b OLLAMA_NUM_PARALLEL=1 OLLAMA_MAX_LOADED_MODELS=1 OLLAMA_HOST=0.0.0.0:11434
COPY --from=download --chown=10001:10001 /opt/qwen4b/ /opt/qwen4b/
USER 10001:10001
HEALTHCHECK --start-period=15s --interval=30s --timeout=8s CMD ["ollama", "show", "qwen3.5:4b-q4_K_M"]
