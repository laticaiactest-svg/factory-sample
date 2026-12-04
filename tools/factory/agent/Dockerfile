# The agent's container: Claude Code, Python (uv), git. It holds no key; the model token comes in as an
# environment variable for one run (CLAUDE_CODE_OAUTH_TOKEN), and the repo copy is mounted at /work.
# Jenkins passes the ECR pull-through path, so no build pulls straight from Docker Hub.
ARG NODE_IMAGE=node:22-bookworm-slim
FROM ${NODE_IMAGE}

ARG CLAUDE_CODE_VERSION=2.1.333
RUN apt-get update \
 && apt-get install -y --no-install-recommends git ca-certificates curl ripgrep \
 && rm -rf /var/lib/apt/lists/* \
 && npm install -g "@anthropic-ai/claude-code@${CLAUDE_CODE_VERSION}" \
 && npm cache clean --force
COPY --from=ghcr.io/astral-sh/uv:0.11.7 /uv /uvx /usr/local/bin/

# The Jenkins agent runs Docker as ubuntu (uid 1000), so files the agent writes belong to the workspace owner.
# The node image already has the user `node` with uid 1000.
USER node
ENV UV_PYTHON_INSTALL_DIR=/home/node/.python UV_CACHE_DIR=/home/node/.cache/uv
RUN uv python install 3.14
COPY --chown=node:node PLAYBOOK.md settings.json /agent/
RUN git config --global --add safe.directory /work
WORKDIR /work
