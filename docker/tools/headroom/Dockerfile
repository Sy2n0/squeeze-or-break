# sob-tool-headroom: local-only image with Headroom (headroom-ai[all]) installed on top of sob-runtime. Never published.
#
# License: headroom-ai is Apache-2.0 (LICENSE and NOTICE in the wheel, copied to /opt/sob/licenses/headroom/). For model weights see models.lock.json.
#
# Pinning
# - packages: requirements.txt (uv pip compile --generate-hashes, linux x86_64 / Python 3.13), installed with --require-hashes.
#   Kept in a separate venv (/opt/headroom) so they never mix with the runtime's packages.
# - models: HF repository, commit SHA and file sha256 in models.lock.json. Fetched at image build time (network allowed) and hash-checked.
#   Measurement uses only this cache, with HEADROOM_OFFLINE=1, HF_HUB_OFFLINE=1 and --network none.
# Settings: official defaults (savings profile `coding`, mode `cache`). Only network and telemetry are switched off.
ARG RUNTIME_IMAGE=missing-build-arg/RUNTIME_IMAGE
FROM ${RUNTIME_IMAGE}

USER root
COPY requirements.txt /opt/sob/headroom/requirements.txt
RUN python -m venv /opt/headroom \
    && /opt/headroom/bin/python -m pip install --no-cache-dir --require-hashes --no-deps \
        -r /opt/sob/headroom/requirements.txt \
    && /opt/headroom/bin/python -m pip check \
    && mkdir -p /opt/sob/licenses/headroom \
    && cp /opt/headroom/lib/python3.13/site-packages/headroom_ai-0.45.0.dist-info/licenses/LICENSE \
          /opt/headroom/lib/python3.13/site-packages/headroom_ai-0.45.0.dist-info/licenses/NOTICE \
          /opt/sob/licenses/headroom/ \
    && echo "f14dd440c8e3152b4d4d324615de8251ddb011dc81f484daad0b6902093539cc  /opt/sob/licenses/headroom/LICENSE" | sha256sum -c - \
    && echo "88dc0f4a90a8742dcdd1c61e19050b73a9dba7e45ec9ac41a62ba0ae005aa6aa  /opt/sob/licenses/headroom/NOTICE" | sha256sum -c - \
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
