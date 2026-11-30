# sob-tool-squeez: local-only image with squeez installed on top of sob-runtime from the official GitHub release.
#
# License: Apache-2.0 (LICENSE and NOTICE in the repository). Redistribution is allowed, but images containing tools follow
# the same rule as RTK and are not published (the only public image is sob-runtime). LICENSE and NOTICE are kept inside the image.
#
# Pinning
# - binary sha256: checksums.sha256 of https://github.com/claudioemmanuel/squeez/releases/tag/v1.50.0
# - LICENSE and NOTICE: files from the same tag (commit eed2ca4f2c33e84de03bcff41a657819387caf6f), sha256 computed and pinned by us
# - the build fails if a hash differs.
#
# Settings: official defaults (no config file is created). The measurement container runs with --network none.
# The only code that uses the network is `squeez update` (only when run explicitly) and OTLP export (only with an endpoint configured).
ARG RUNTIME_IMAGE=missing-build-arg/RUNTIME_IMAGE
FROM ${RUNTIME_IMAGE}

ARG SQUEEZ_VERSION=v1.50.0
ARG SQUEEZ_ASSET=squeez-linux-x86_64
ARG SQUEEZ_SHA256=20e3b0eaec5be5e5f79128e311399597829cac50d0fe28782fadeb811c6bed0c
ARG SQUEEZ_LICENSE_SHA256=0ad859ba49ea50268b7cc3f2e9e670fd9b724a6df1b949c263d6f35a173ba087
ARG SQUEEZ_NOTICE_SHA256=c4d8ac127257138ef9c3b1040c77c2c939dd01f40d60b696e7e894402affda57

USER root
RUN base="https://github.com/claudioemmanuel/squeez" \
    && raw="https://raw.githubusercontent.com/claudioemmanuel/squeez/${SQUEEZ_VERSION}" \
    && curl -fsSL -o /tmp/squeez "${base}/releases/download/${SQUEEZ_VERSION}/${SQUEEZ_ASSET}" \
    && echo "${SQUEEZ_SHA256}  /tmp/squeez" | sha256sum -c - \
    && mkdir -p /opt/sob/licenses/squeez \
    && curl -fsSL -o /opt/sob/licenses/squeez/LICENSE "${raw}/LICENSE" \
    && curl -fsSL -o /opt/sob/licenses/squeez/NOTICE "${raw}/NOTICE" \
    && echo "${SQUEEZ_LICENSE_SHA256}  /opt/sob/licenses/squeez/LICENSE" | sha256sum -c - \
    && echo "${SQUEEZ_NOTICE_SHA256}  /opt/sob/licenses/squeez/NOTICE" | sha256sum -c - \
    && install -m 0755 /tmp/squeez /usr/local/bin/squeez \
    && rm -f /tmp/squeez \
    && python /opt/sob/write_versions.py --tool squeez -- squeez --version

USER sobcollector
