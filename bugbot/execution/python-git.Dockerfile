FROM python:3.12-slim
RUN apt-get -o Acquire::Retries=1 update && apt-get -o Acquire::Retries=1 install -y --no-install-recommends git && rm -rf /var/lib/apt/lists/*
