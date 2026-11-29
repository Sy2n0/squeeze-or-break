# sob-tool-rtk: sob-runtime 위에 RTK를 공식 릴리스에서 받아 설치한 로컬 전용 이미지. 공개하지 않는다.
#
# 왜 로컬 전용인가: RTK 엔진은 BUSL-1.1이다. 재배포 조건(라이선스 표시 의무, "paid or hosted product or
# service" 제한)을 우리가 판단하기 애매하므로, RTK가 든 이미지는 올리지 않고 각자 공식 릴리스에서 받는다.
# (CLAUDE.md "첫 공개 체크리스트" 참조)
#
# 고정
# - 버전·파일·sha256은 아래 ARG. 출처: https://github.com/rtk-ai/rtk/releases/tag/v1.2.1 의 checksums.txt
# - 에디션: 공식 설치 스크립트의 기본값 `rtk` (Apache-2.0 + BUSL-1.1). RTK_EDITION=oss가 아니면 이것이 설치된다.
# - 해시가 다르면 빌드가 실패한다.
# sob docker build rtk 가 --build-arg RUNTIME_IMAGE=sob-runtime:<recipe hash> 로 넘긴다. 빠뜨리면 바로 실패한다.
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
