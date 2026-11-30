# sob-tool-headroom: sob-runtime 위에 Headroom(headroom-ai[all])을 설치한 로컬 전용 이미지. 공개하지 않는다.
#
# 라이선스: headroom-ai는 Apache-2.0 (PyPI license_expression). 모델 가중치는 models.lock.json 참조.
#
# 고정
# - 패키지: requirements.txt (uv pip compile --generate-hashes, linux x86_64 / Python 3.13). --require-hashes로 설치.
#   runtime의 패키지와 섞이지 않도록 별도 venv(/opt/headroom)에 둔다.
# - 모델: models.lock.json의 HF 저장소·커밋 SHA·파일 sha256. 이미지를 만들 때(네트워크 허용) 받아 해시를 검증한다.
#   측정 때는 HEADROOM_OFFLINE=1, HF_HUB_OFFLINE=1, --network none으로 이 캐시만 쓴다.
# 설정: 공식 기본값 (savings profile `coding`, mode `cache`). 바꾸는 것은 네트워크·텔레메트리 끄기뿐이다.
ARG RUNTIME_IMAGE=missing-build-arg/RUNTIME_IMAGE
FROM ${RUNTIME_IMAGE}

USER root
COPY requirements.txt /opt/sob/headroom/requirements.txt
RUN python -m venv /opt/headroom \
    && /opt/headroom/bin/python -m pip install --no-cache-dir --require-hashes --no-deps \
        -r /opt/sob/headroom/requirements.txt \
    && /opt/headroom/bin/python -m pip check \
    && python /opt/sob/write_versions.py --tool headroom -- /opt/headroom/bin/python -c \
        "import importlib.metadata as m; print('headroom-ai', m.version('headroom-ai'))"

ENV HF_HOME=/opt/sob/hf \
    TIKTOKEN_CACHE_DIR=/opt/sob/tiktoken \
    HF_HUB_DISABLE_PROGRESS_BARS=1 \
    HEADROOM_BEACON=off \
    HEADROOM_TELEMETRY=off \
    DO_NOT_TRACK=1 \
    ORT_DISABLE_TELEMETRY=1 \
    HEADROOM_NO_SUBSCRIPTION_TRACKING=1

COPY fetch_models.py models.lock.json /opt/sob/headroom/
RUN mkdir -p /opt/sob/hf && /opt/headroom/bin/python /opt/sob/headroom/fetch_models.py /opt/sob/headroom/models.lock.json \
    && chmod -R a+rX /opt/sob/hf /opt/sob/tiktoken

USER sobcollector
