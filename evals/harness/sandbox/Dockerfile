# The trial sandbox: Python 3 for the skill's scripts, nothing of the host. A paid campaign also needs a Linux
# build of the agent CLI on PATH (agy, codex or opencode): add it in an image built FROM this one and pass that
# image with --sandbox-image. Preflight checks for the CLI from inside the container.
#   docker build -t sdfc-sandbox:1 evals/harness/sandbox
FROM python:3.12-slim@sha256:5e2bdb1b0d542d5039cffb8181c65930093949194a65c365dfb1b0fe13a4fa5b
ENV PYTHONDONTWRITEBYTECODE=1 HOME=/home/agent
WORKDIR /trial
