# sob-tool-tokenjuice: local-only image with tokenjuice installed on top of sob-runtime the way its README recommends
# (`npm install -g tokenjuice`, https://github.com/vincentkoc/tokenjuice/blob/v0.11.2/README.md#install).
#
# License: MIT (LICENSE in the repository and in the npm package). Images containing tools are not published (the only
# public image is sob-runtime). LICENSE is kept inside the image.
#
# Pinning
# - the npm package tokenjuice@0.11.2 is downloaded from the npm registry and checked against the registry's sha512
#   integrity (dist.integrity of https://registry.npmjs.org/tokenjuice/0.11.2); the build fails if it differs.
# - `npm install -g` then installs that verified tarball. The package has no dependencies and no install scripts
#   (evidence/tool-licenses/output.txt), so nothing else is downloaded.
#
# Settings: official defaults (no config file is created; TOKENJUICE_STATS is not set). The measurement container runs
# with --network none.
ARG RUNTIME_IMAGE=missing-build-arg/RUNTIME_IMAGE
FROM ${RUNTIME_IMAGE}

ARG TOKENJUICE_VERSION=0.11.2
ARG TOKENJUICE_INTEGRITY=sha512-G4q24PkE1bbSJ3wldqx+k1XygXm0P7kiTcESgby5Fd9rrcMoz3Tn++tocnGXww3pQjUAklUYeyCcH3gnIMo8VA==

USER root
RUN tgz="/tmp/tokenjuice-${TOKENJUICE_VERSION}.tgz" \
    && curl -fsSL -o "${tgz}" "https://registry.npmjs.org/tokenjuice/-/tokenjuice-${TOKENJUICE_VERSION}.tgz" \
    && got="sha512-$(openssl dgst -sha512 -binary "${tgz}" | base64 -w0)" \
    && if [ "${got}" != "${TOKENJUICE_INTEGRITY}" ]; then echo "tokenjuice integrity mismatch: ${got}" >&2; exit 1; fi \
    && npm install -g --no-audit --no-fund "${tgz}" \
    && rm -f "${tgz}" \
    && root="$(npm root -g)/tokenjuice" \
    && mkdir -p /opt/sob/licenses/tokenjuice \
    && cp "${root}/LICENSE" /opt/sob/licenses/tokenjuice/LICENSE \
    && test "$(tokenjuice --version)" = "${TOKENJUICE_VERSION}" -o "$(tokenjuice --version)" = "tokenjuice ${TOKENJUICE_VERSION}" \
    && python /opt/sob/write_versions.py --tool tokenjuice -- tokenjuice --version

USER sobcollector
