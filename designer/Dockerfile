# Claude in its own container (contract 39). Build context: the repository root (see docker-compose.yml).
# Two images: `proxy` (egress proxy) and `designer` (Claude Code + the clad command + the dispatcher).

# ---- egress proxy: one stdlib script
FROM python:3.13-slim-trixie AS proxy
COPY designer/proxy.py /opt/proxy.py
USER 65534:65534
EXPOSE 3128
HEALTHCHECK --interval=30s --timeout=5s CMD python -c "import socket;socket.create_connection(('127.0.0.1',3128),3).close()"
CMD ["python", "/opt/proxy.py"]

# ---- Claude Code, pinned, with the official native installer (it verifies the download's checksum)
FROM python:3.13-slim-trixie AS claude
ARG CLAUDE_VERSION=2.1.358
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates curl && rm -rf /var/lib/apt/lists/*
RUN curl -fsSL https://claude.ai/install.sh -o /tmp/install.sh && HOME=/opt/cc bash /tmp/install.sh "$CLAUDE_VERSION" \
    && cp -L /opt/cc/.local/bin/claude /claude && /claude --version

# ---- the designer
FROM python:3.13-slim-trixie AS designer
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates tmux && rm -rf /var/lib/apt/lists/* \
    && useradd -u 1000 -m designer
COPY --from=claude /claude /usr/local/bin/claude
COPY LICENSE /usr/share/licenses/clad/LICENSE
COPY bin/clad /usr/local/bin/clad
COPY designer/dispatcher.py designer/transcript.py designer/entrypoint.py designer/isolation.py designer/reporter.py \
    designer/statusline.py designer/project-run.sh designer/PROJECT-AGENT.md /opt/designer/
# Clad's own transcript readers (stdlib only), so the reported status and tokens are computed as on the server
COPY server/__init__.py server/resident.py server/tokens.py /opt/designer/cladreader/
COPY CLAUDE.md /opt/designer/CLAD-GUIDE.md
COPY examples /opt/designer/examples
# managed settings: root-owned on a read-only file system, above anything in the home volume
COPY designer/managed-settings.json /etc/claude-code/managed-settings.json
RUN chmod 755 /usr/local/bin/clad /opt/designer/project-run.sh \
    && mkdir -p /home/designer/work /home/designer/state /home/designer/.claude && chown -R designer /home/designer
ENV HOME=/home/designer LANG=C.UTF-8 PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 TERM=xterm-256color SHELL=/bin/bash \
    CLAD_URL=http://clad:8801 CLAD_WORK_LOCAL=/home/designer/work CLAD_FILE_ROOT=/home/designer/work \
    DISABLE_UPDATES=1 DISABLE_AUTOUPDATER=1 DISABLE_TELEMETRY=1 DISABLE_ERROR_REPORTING=1 \
    CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1
USER designer
WORKDIR /home/designer/work
VOLUME /home/designer
# unhealthy unless the isolation check passed (a failing check also ends the container)
HEALTHCHECK --interval=30s --timeout=5s --start-period=200s CMD test -f /tmp/isolation-ok
ENTRYPOINT ["python", "/opt/designer/entrypoint.py"]
