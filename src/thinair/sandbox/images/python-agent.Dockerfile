# Base image for *agent* runs in python projects: the full official image, so the agent has git,
# curl, make and a compiler like a developer's machine does (no apt needed to build it). Install
# and test sandboxes keep using the slim image, so profile results don't change.
FROM python:3.12
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 PIP_CACHE_DIR=/tmp/pip
RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin agent \
    && mkdir /workspace /cache && chown 10001:10001 /workspace /cache
WORKDIR /workspace
USER 10001:10001
