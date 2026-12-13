# Trixie ships git 2.47; relative worktree links (doc/worktrees.md)
# need >= 2.48, so build one. Same version as the host's.
# INSTALL_SYMLINKS: COPY --from turns hard links into full copies, which
# would store the git binary ~150 times.
FROM python:3-slim-trixie AS git-build
ARG GIT_VERSION=2.50.1
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        ca-certificates curl xz-utils gcc make libc6-dev \
        libcurl4-openssl-dev libssl-dev zlib1g-dev libexpat1-dev \
    && curl -fsSL "https://mirrors.edge.kernel.org/pub/software/scm/git/git-${GIT_VERSION}.tar.xz" \
        | tar -xJ -C /tmp \
    && make -C "/tmp/git-${GIT_VERSION}" -j"$(nproc)" prefix=/usr/local \
        NO_GETTEXT=1 NO_TCLTK=1 NO_PERL=1 NO_PYTHON=1 \
        INSTALL_SYMLINKS=1 install \
    && strip /usr/local/bin/git /usr/local/bin/git-shell \
        /usr/local/libexec/git-core/git-* 2>/dev/null || true

FROM python:3-slim-trixie

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        curl make ripgrep neovim jq libcurl4 libexpat1 sudo \
    && rm -rf /var/lib/apt/lists/* \
    && useradd -m -s /bin/bash claude \
    && echo 'claude ALL=(root) NOPASSWD: /usr/bin/apt-get, /usr/bin/dpkg' > /etc/sudoers.d/claude \
    && chmod 0440 /etc/sudoers.d/claude \
    && mkdir -p /home/claude/.claude && chown -R claude:claude /home/claude/.claude

COPY --from=git-build /usr/local/ /usr/local/

ENV EDITOR=nvim
ENV VISUAL=nvim
ENV TERM=xterm-256color

COPY --chmod=755 rootfs/ /

USER claude
ENV PATH=/opt/agent-test:/home/claude/.local/bin:$PATH
RUN curl -fsSL https://claude.ai/install.sh | bash

WORKDIR /project
CMD ["claude", "--dangerously-skip-permissions", \
     "--plugin-dir", "/opt/statusline-footer"]
