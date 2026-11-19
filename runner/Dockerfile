FROM python:3.12-slim
WORKDIR /opt/adapter
COPY entry.py /opt/adapter/entry.py
RUN touch /run/adapter-broker.sock && chmod 0444 /opt/adapter/entry.py
USER 65532:65532
ENTRYPOINT ["python","-IB","/opt/adapter/entry.py"]
