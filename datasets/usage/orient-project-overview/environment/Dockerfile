# Neutral workspace: no vendor tooling or credentials. Harbor installs the agent CLI.
FROM node:22-bookworm
RUN apt-get update \
 && apt-get install -y --no-install-recommends python3-pip python3-venv \
 && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY app/ /app/
