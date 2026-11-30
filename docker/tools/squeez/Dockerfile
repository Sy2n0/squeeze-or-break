# sob-tool-squeez: sob-runtime 위에 squeez를 공식 GitHub 릴리스에서 받아 설치한 로컬 전용 이미지.
#
# 라이선스: Apache-2.0 (저장소 LICENSE, NOTICE). 재배포는 가능하지만, 도구가 든 이미지는 RTK와 같은 기준으로
# 공개하지 않는다 (공개 이미지는 sob-runtime 하나). 이미지 안에 LICENSE·NOTICE를 함께 둔다.
#
# 고정
# - 바이너리 sha256: https://github.com/claudioemmanuel/squeez/releases/tag/v1.50.0 의 checksums.sha256
# - LICENSE·NOTICE: 같은 태그(커밋 eed2ca4f2c33e84de03bcff41a657819387caf6f)의 파일, sha256을 직접 계산해 고정
# - 해시가 다르면 빌드가 실패한다.
#
# 설정: 공식 기본값 그대로 (config 파일을 만들지 않는다). 측정 컨테이너는 --network none이다.
# 네트워크를 쓰는 코드는 `squeez update`(직접 실행할 때만)와 OTLP export(엔드포인트를 설정할 때만)뿐이다.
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
