# sob-runtime: the common runtime for corpus collection and measurement (Linux). It contains no compression tool.
# This is the only image that may be published (GHCR). Tool layers (docker/tools/*) are built locally from each official release.
#
# Pinning
# - base: python:3.13-bookworm, pinned by digest (multi-arch index digest looked up on Docker Hub on 2026-11-29).
#   Python and git come from the base image. Nothing else is installed with apt (versions would change with install time).
# - Python packages: installed only from requirements.txt, hash-pinned from uv.lock.
# - always run with --platform linux/amd64.
FROM python:3.13-bookworm@sha256:ee1a30c36c5cf43df939eb664489fb167e1bbe07cd884ea694054f6aff4dd9d9

# An uncommon user name, so placeholder substitution never touches other words (words like root are common in output).
RUN useradd --create-home --uid 10001 sobcollector

COPY requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir --no-deps --require-hashes -r /tmp/requirements.txt \
    && rm /tmp/requirements.txt

# Node.js (for npm, tsc and eslint samples). The official tarball is verified against SHASUMS256.
# v26.13.1 = 2026-11-10 LTS "Lithium" (npm 11.20.0). Source: https://nodejs.org/dist/v26.13.1/SHASUMS256.txt
ARG NODE_VERSION=v26.13.1
ARG NODE_SHA256=5c063e46bab0fbc1c17cc445d7ff129cbdcd0471be6ed83b6ab864f8143bc864
RUN curl -fsSL -o /tmp/node.tar.xz "https://nodejs.org/dist/${NODE_VERSION}/node-${NODE_VERSION}-linux-x64.tar.xz" \
    && echo "${NODE_SHA256}  /tmp/node.tar.xz" | sha256sum -c - \
    && tar -xJf /tmp/node.tar.xz -C /usr/local --strip-components=1 --no-same-owner \
    && rm /tmp/node.tar.xz

# libfaketime: git and ls commands run under a fixed clock (so git relative dates "4 weeks ago" and the ls -l date
# format with its 6-month cutoff do not depend on the measurement date). A .deb from a fixed URL (snapshot.debian.org), pinned by sha256, instead of apt.
# The sha256 equals the value in the bookworm main amd64 Packages index (checked 2026-11-30). License GPL-2.0:
# copyright file at /usr/share/doc/libfaketime/copyright, source at snapshot.debian.org (faketime 0.9.10-2.1).
ARG FAKETIME_DEB=libfaketime_0.9.10-2.1_amd64.deb
ARG FAKETIME_SHA256=b09481e7690680966005330c3f907bba4b5eefc35e1faaea4783cc55655d1150
RUN curl -fsSL -o /tmp/${FAKETIME_DEB} \
        "https://snapshot.debian.org/archive/debian/20250101T000000Z/pool/main/f/faketime/${FAKETIME_DEB}" \
    && echo "${FAKETIME_SHA256}  /tmp/${FAKETIME_DEB}" | sha256sum -c - \
    && dpkg -i /tmp/${FAKETIME_DEB} \
    && rm /tmp/${FAKETIME_DEB} \
    && test -f /usr/lib/x86_64-linux-gnu/faketime/libfaketime.so.1

# Record the tool versions actually installed inside the image. Collection and measurement meta copy this file as-is.
COPY write_versions.py /opt/sob/write_versions.py
RUN python /opt/sob/write_versions.py

USER sobcollector
ENV HOME=/home/sobcollector USER=sobcollector LOGNAME=sobcollector PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /work
