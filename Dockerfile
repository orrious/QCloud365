FROM ubuntu:26.04
WORKDIR /app
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
RUN apt-get update && apt-get install -y --no-install-recommends python3 python3-psycopg2 python3-wsproto && rm -rf /var/lib/apt/lists/*
# .dockerignore explicitly allowlists the runtime sources.
COPY --chown=10001:10001 . ./
USER 10001:10001
CMD ["python3", "service.py", "--container"]
