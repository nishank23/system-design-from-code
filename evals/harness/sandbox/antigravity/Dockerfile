# The trial sandbox plus the Linux Antigravity CLI, for held-out run 3.
#   docker build -t sdfc-sandbox-antigravity:1 evals/harness/sandbox/antigravity
# The official installer is pinned by the SHA-256 of the copy reviewed on 2026-11-20: a changed script fails the
# build until it is reviewed again. The installer itself checks the binary's SHA-512 against Google's manifest.
# The root file system is read-only at run time, so agy cannot replace itself mid-campaign.
FROM sdfc-sandbox:1
ARG INSTALLER_SHA256=62966c07365423bd4dc209355060744058fb30d60f5323e2d360e39de64e5042
RUN apt-get update && apt-get install -y --no-install-recommends curl ca-certificates \
 && rm -rf /var/lib/apt/lists/* \
 && curl -fsSL -o /tmp/agy-install.sh https://antigravity.google/cli/install.sh \
 && echo "${INSTALLER_SHA256}  /tmp/agy-install.sh" | sha256sum -c - \
 && HOME=/tmp/agy-home bash /tmp/agy-install.sh --dir /usr/local/bin \
 && rm -rf /tmp/agy-install.sh /tmp/agy-home \
 && chmod 0755 /usr/local/bin/agy \
 && agy --version
