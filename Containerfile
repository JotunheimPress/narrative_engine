# syntax=docker/dockerfile:1

# Muninn, the memory package shared with Pantheon (../muninn). Its own repo, used by
# Pantheon and Rhapsode. Public under MIT. Builds pass a local checkout when there is one
# (run-podman.sh and compose.yaml both use ../muninn); the pinned clone below is the
# fallback. MUNINN_REF records the version tested:
#   podman build --build-context muninn-src=../muninn .
FROM python:3.12-slim AS muninn-git
ARG MUNINN_REPO=https://github.com/JotunheimPress/muninn.git
ARG MUNINN_REF=v0.1.0a4
RUN apt-get update && apt-get install -y --no-install-recommends git ca-certificates \
    && rm -rf /var/lib/apt/lists/*
RUN git clone --filter=blob:none "$MUNINN_REPO" /src \
    && git -C /src checkout --quiet "$MUNINN_REF" \
    && rm -rf /src/.git

FROM scratch AS muninn-src
COPY --from=muninn-git /src /

# bifrost, the JotunheimPress auth package (../bifrost, public under MIT): only its token verifier, for the
# caller check that NE_REQUIRE_CALLER=1 turns on (SEVERAL_PLAYERS_PLAN.md S-9). Same pattern as Muninn:
#   podman build --build-context bifrost-src=../bifrost .
FROM python:3.12-slim AS bifrost-git
ARG BIFROST_REPO=https://github.com/JotunheimPress/bifrost.git
ARG BIFROST_REF=0bc8b2f866023b2e5279969f4993c1705b3f9198
RUN apt-get update && apt-get install -y --no-install-recommends git ca-certificates \
    && rm -rf /var/lib/apt/lists/*
RUN git clone --filter=blob:none "$BIFROST_REPO" /src \
    && git -C /src checkout --quiet "$BIFROST_REF" \
    && rm -rf /src/.git

FROM scratch AS bifrost-src
COPY --from=bifrost-git /src /

FROM python:3.12-slim

# Metadata
LABEL org.opencontainers.image.title="Rhapsode"
LABEL org.opencontainers.image.description="Rhapsode, the Narrative Engine — FastAPI story/RPG app for KoboldCPP"

# Install OS deps (curl for health checks)
RUN apt-get update && apt-get install -y --no-install-recommends curl \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Install Python deps first (layer caches unless requirements change)
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# The embedding model for recall and lore found by meaning (WHIMSY_PARITY_PLAN.md D-6): Muninn's
# int8 BGE-small-en-v1.5 (33 MB, as companion), on the CPU through onnxruntime. One turn takes
# ~13 ms; the GPU stays for KoboldCPP. Before Muninn, so a Muninn change doesn't download it again.
ENV EMBED_DIR=/app/models/embed
ENV EMBED_MODEL=${EMBED_DIR}/model.onnx
ENV EMBED_TOKENIZER=${EMBED_DIR}/tokenizer.json
RUN mkdir -p ${EMBED_DIR} && \
    curl -fsSL -o "$EMBED_MODEL" https://huggingface.co/Xenova/bge-small-en-v1.5/resolve/main/onnx/model_quantized.onnx && \
    curl -fsSL -o "$EMBED_TOKENIZER" https://huggingface.co/Xenova/bge-small-en-v1.5/resolve/main/tokenizer.json

COPY --from=muninn-src / /tmp/muninn
RUN pip install --no-cache-dir "/tmp/muninn[embed]" && rm -rf /tmp/muninn

COPY --from=bifrost-src / /tmp/bifrost
RUN pip install --no-cache-dir "/tmp/bifrost[fastapi,hub]" && rm -rf /tmp/bifrost

# Copy application source
COPY main.py .
COPY run.py .
COPY models/ ./models/
COPY rhapsode/ ./rhapsode/
COPY campaign/ ./campaign/
COPY chat/ ./chat/
COPY services/ ./services/
COPY templates/ ./templates/
COPY static/ ./static/

# Data directories are mounted as volumes; create them so the app
# doesn't fail if the mount is absent.
RUN mkdir -p /app/data/sessions /app/data/scenarios

# KoboldCPP URL — override with -e KOBOLD_URL=http://... at runtime.
# Default assumes both containers share the same Podman network and
# the KoboldCPP container is named "koboldcpp".
ENV KOBOLD_URL=http://koboldcpp:5001

# Fortuna (ai-stack's decision backend) for the chat emotion, intimacy and guard reads, KoboldCPP as the
# fallback. Empty turns it off; run-podman.sh sets it when fortuna-local is on ai-net.
# EMOTION_ENGINE, INTIMACY_ENGINE and GUARD_ENGINE (fortuna | kobold) pick per read.
ENV FORTUNA_URL=

EXPOSE 7860

# HEALTHCHECK is a docker-format field with no OCI slot, so podman drops it unless the build
# passes --format docker (run-podman.sh does). Without that flag this block is silently inert.
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD curl -fs http://localhost:7860/api/kobold/status || exit 1

CMD ["python3", "-m", "uvicorn", "main:app", "--host", "0.0.0.0", "--port", "7860"]
