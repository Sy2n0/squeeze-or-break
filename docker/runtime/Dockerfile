# sob-runtime: corpus 수집과 측정에 쓰는 공통 실행 환경 (Linux). 압축 도구는 들어 있지 않다.
# 공개(GHCR) 대상은 이 이미지뿐이다. 도구 레이어(docker/tools/*)는 각자 공식 릴리스에서 받아 로컬에서 만든다.
#
# 고정
# - 베이스: python:3.13-bookworm, digest 고정 (2026-11-29 Docker Hub에서 조회한 멀티아키 인덱스 digest).
#   Python과 git은 베이스에 들어 있는 것을 쓴다. apt로 추가 설치하지 않는다 (설치 시점마다 버전이 달라지므로).
# - 파이썬 패키지: uv.lock에서 해시까지 고정한 requirements.txt로만 설치한다.
# - 실행은 항상 --platform linux/amd64.
FROM python:3.13-bookworm@sha256:ee1a30c36c5cf43df939eb664489fb167e1bbe07cd884ea694054f6aff4dd9d9

# 자리표시자 치환이 다른 낱말을 건드리지 않도록 흔하지 않은 사용자명을 쓴다 (root 같은 낱말은 출력에 흔함).
RUN useradd --create-home --uid 10001 sobcollector

COPY requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir --no-deps --require-hashes -r /tmp/requirements.txt \
    && rm /tmp/requirements.txt

# Node.js (npm·tsc·eslint 샘플용). 공식 tarball을 SHASUMS256 값으로 검증한다.
# v26.13.1 = 2026-11-10 LTS "Lithium" (npm 11.20.0). 출처: https://nodejs.org/dist/v26.13.1/SHASUMS256.txt
ARG NODE_VERSION=v26.13.1
ARG NODE_SHA256=5c063e46bab0fbc1c17cc445d7ff129cbdcd0471be6ed83b6ab864f8143bc864
RUN curl -fsSL -o /tmp/node.tar.xz "https://nodejs.org/dist/${NODE_VERSION}/node-${NODE_VERSION}-linux-x64.tar.xz" \
    && echo "${NODE_SHA256}  /tmp/node.tar.xz" | sha256sum -c - \
    && tar -xJf /tmp/node.tar.xz -C /usr/local --strip-components=1 --no-same-owner \
    && rm /tmp/node.tar.xz

# libfaketime: 레시피 명령을 고정 시계로 돌린다 (git의 상대 날짜 "4 weeks ago", ls -l의 6개월 기준 날짜 형식이
# 측정 날짜에 따라 달라지지 않게). apt 대신 .deb 파일을 고정 URL(snapshot.debian.org)과 sha256으로 받는다.
# sha256은 bookworm main amd64 Packages 색인의 값과 같다 (2026-11-30 확인). 라이선스 GPL-2.0:
# 저작권 파일은 /usr/share/doc/libfaketime/copyright, 소스는 snapshot.debian.org의 faketime 0.9.10-2.1.
ARG FAKETIME_DEB=libfaketime_0.9.10-2.1_amd64.deb
ARG FAKETIME_SHA256=b09481e7690680966005330c3f907bba4b5eefc35e1faaea4783cc55655d1150
RUN curl -fsSL -o /tmp/${FAKETIME_DEB} \
        "https://snapshot.debian.org/archive/debian/20250101T000000Z/pool/main/f/faketime/${FAKETIME_DEB}" \
    && echo "${FAKETIME_SHA256}  /tmp/${FAKETIME_DEB}" | sha256sum -c - \
    && dpkg -i /tmp/${FAKETIME_DEB} \
    && rm /tmp/${FAKETIME_DEB} \
    && test -f /usr/lib/x86_64-linux-gnu/faketime/libfaketime.so.1

# 실제로 들어간 도구 버전을 이미지 안에 기록한다. 수집·측정 결과의 meta가 이 파일을 그대로 옮겨 적는다.
COPY write_versions.py /opt/sob/write_versions.py
RUN python /opt/sob/write_versions.py

USER sobcollector
ENV HOME=/home/sobcollector USER=sobcollector LOGNAME=sobcollector PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /work
