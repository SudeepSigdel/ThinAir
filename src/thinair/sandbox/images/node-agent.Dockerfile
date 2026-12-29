# Base image for *agent* runs in node projects: the full official image, so the agent has git,
# curl, make and a compiler like a developer's machine does (no apt needed to build it). Install
# and test sandboxes keep using the slim image, so profile results don't change.
FROM node:22
ENV npm_config_cache=/tmp/npm npm_config_update_notifier=false npm_config_fund=false
RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin agent \
    && mkdir /workspace /cache && chown 10001:10001 /workspace /cache
WORKDIR /workspace
USER 10001:10001
