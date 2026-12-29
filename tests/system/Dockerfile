# A Linux machine with two users: `tester` runs mandor, and `agent` is who the agents run as.
ARG IMAGE
FROM ghcr.io/astral-sh/uv:0.11.8 AS uv

FROM ${IMAGE}
# Ubuntu servers come with sudo-rs, but its image has neither that nor the original.
RUN apt-get update -qq \
    && . /etc/os-release \
    && DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends \
        ca-certificates git procps sudo $([ "$ID" = ubuntu ] && echo sudo-rs)
COPY --from=uv /uv /usr/local/bin/
# Where both users can reach it.
ENV UV_PYTHON_INSTALL_DIR=/opt/python UV_TOOL_DIR=/opt/tools UV_TOOL_BIN_DIR=/usr/local/bin
RUN uv tool install --quiet --python 3.12 specify-cli==1.4.5
RUN useradd --create-home --shell /bin/bash tester \
    && useradd --create-home --shell /bin/bash agent \
    && echo 'tester ALL=(agent) NOPASSWD:SETENV: ALL' >/etc/sudoers.d/mandor \
    && chmod 0440 /etc/sudoers.d/mandor
USER tester
WORKDIR /home/tester/mandor
