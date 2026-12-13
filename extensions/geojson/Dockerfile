FROM python:3.13-slim
COPY --chown=10001:10001 worker.py /worker.py
USER 10001:10001
CMD ["python", "-B", "/worker.py"]
