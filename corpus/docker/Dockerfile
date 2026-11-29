# corpus 수집 환경 (Linux). 같은 이미지면 어느 PC에서든 같은 파이썬·git·pytest 버전으로 수집한다.
#
# 베이스: python:3.13-bookworm, digest 고정 (2026-11-29 Docker Hub에서 조회한 멀티아키 인덱스 digest).
# git은 베이스 이미지에 들어 있다. apt로 추가 설치하지 않는다 (설치 시점마다 버전이 달라지므로).
FROM python:3.13-bookworm@sha256:ee1a30c36c5cf43df939eb664489fb167e1bbe07cd884ea694054f6aff4dd9d9

# 자리표시자 치환이 다른 낱말을 건드리지 않도록 흔하지 않은 사용자명을 쓴다 (root 같은 낱말은 출력에 흔함).
RUN useradd --create-home --uid 10001 sobcollector

# 파이썬 의존성은 uv.lock에서 해시까지 고정한 목록으로만 설치한다.
COPY requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir --no-deps --require-hashes -r /tmp/requirements.txt \
    && rm /tmp/requirements.txt

USER sobcollector
ENV HOME=/home/sobcollector USER=sobcollector LOGNAME=sobcollector PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /work
