# sob-tool-rtk: local-only image with RTK installed on top of sob-runtime from the official release. Never published.
#
# Why local only: the RTK engine is BUSL-1.1. Its redistribution terms (license notice duty, the "paid or hosted product or
# service" restriction) are hard for us to judge, so images containing RTK are not uploaded; everyone fetches the official release.
# (See "Tools under test" in README.md.)
#
# Pinning
# - version, file and sha256 are the ARGs below. Source: checksums.txt of https://github.com/rtk-ai/rtk/releases/tag/v1.2.1
# - edition: `rtk`, the default of the official install script (Apache-2.0 + BUSL-1.1). Installed unless RTK_EDITION=oss.
# - the build fails if the hash differs.
# sob docker build rtk passes --build-arg RUNTIME_IMAGE=sob-runtime:<recipe hash>. Without it the build fails immediately.
ARG RUNTIME_IMAGE=missing-build-arg/RUNTIME_IMAGE
FROM ${RUNTIME_IMAGE}

ARG RTK_VERSION=v1.2.1
ARG RTK_ASSET=rtk-x86_64-unknown-linux-musl.tar.gz
ARG RTK_SHA256=75f64525711be935657a6b228d929c24bd9d1ab7d640ea374a8b913e5b5bac05

USER root
RUN curl -fsSL -o /tmp/rtk.tar.gz "https://github.com/rtk-ai/rtk/releases/download/${RTK_VERSION}/${RTK_ASSET}" \
    && echo "${RTK_SHA256}  /tmp/rtk.tar.gz" | sha256sum -c - \
    && mkdir -p /tmp/rtk /opt/sob/licenses/rtk \
    && tar -xzf /tmp/rtk.tar.gz -C /tmp/rtk \
    && install -m 0755 /tmp/rtk/rtk /usr/local/bin/rtk \
    && cp /tmp/rtk/LICENSE /tmp/rtk/LICENSE-ENGINE /opt/sob/licenses/rtk/ \
    && rm -rf /tmp/rtk /tmp/rtk.tar.gz \
    && python /opt/sob/write_versions.py --tool rtk -- rtk --version

USER sobcollector
