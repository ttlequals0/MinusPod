ARG BASE_APP_IMAGE=ubuntu:26.04

# Patched packages image, pinned by digest; scripts/bump_security_packages.sh rewrites both lines.
# patch-inputs-hash: 884c631bb4380cd7
ARG SECURITY_PACKAGES_IMAGE=ttlequals0/minuspod-security-packages@sha256:934589c00f47f3d136a22db6873728f87467869be62ae8888cf02c40293b8d06
# SECURITY_SRC=stub uses stock Ubuntu packages (local use only).
ARG SECURITY_SRC=image

# Stage 1: Build frontend
FROM node:26-alpine@sha256:e71ac5e964b9201072425d59d2e876359efa25dc96bb1768cb73295728d6e4ea AS frontend-builder

WORKDIR /app/frontend

# Copy frontend package files (.npmrc carries legacy-peer-deps for vite-plugin-pwa peer cap)
COPY frontend/package.json frontend/package-lock.json* frontend/.npmrc ./

# Install dependencies
RUN --mount=type=cache,id=npmcache,target=/root/.npm \
    npm ci

# Copy frontend source
COPY frontend/ ./

# Build frontend
RUN npm run build

# Copy Swagger UI assets into the built static dir so the /docs route
# can serve them locally (no third-party CDN).
RUN mkdir -p /app/static/ui/swagger \
    && cp node_modules/swagger-ui-dist/swagger-ui.css \
          node_modules/swagger-ui-dist/swagger-ui-bundle.js \
          node_modules/swagger-ui-dist/swagger-ui-standalone-preset.js \
          /app/static/ui/swagger/

# Stage 2: Patched security packages (published image, or stock-package stub)
FROM ${SECURITY_PACKAGES_IMAGE} AS security-image
FROM ${BASE_APP_IMAGE} AS security-stub-tree
RUN for family in core media misc graphics aux; do mkdir -p /out/$family/packages /out/$family/provenance; done
FROM scratch AS security-stub
COPY --from=security-stub-tree /out/ /
FROM security-${SECURITY_SRC} AS security-out

# Python application
# Plain Ubuntu base - no nvidia/cuda image. ctranslate2 statically links the
# CUDA runtime, and cuDNN/cuBLAS come from the pip nvidia-* wheels pinned
# below via LD_LIBRARY_PATH. GPU access is injected by the NVIDIA
# container runtime, driven by the NVIDIA_* env vars in the ENV block.
FROM ${BASE_APP_IMAGE}
ARG MINUSPOD_VERSION=dev

# Install Python 3.12 from deadsnakes PPA and system dependencies
# Ubuntu 26.04 ships Python 3.14; deadsnakes pins 3.12 (cp312 is the
# ceiling for numpy<2.0 wheels; see the numpy pin in requirements.in)
# setpriv (from util-linux, present in the base image) is used by
# entrypoint.sh to drop privileges after the root-only chown step that
# migrates the data volume on first boot.
RUN : "$MINUSPOD_VERSION" && apt-get update && apt-get install -y --no-install-recommends \
    software-properties-common \
    && add-apt-repository ppa:deadsnakes/ppa \
    && apt-get update && apt-get install -y --no-install-recommends \
    python3.12 \
    python3.12-dev \
    python3.12-venv \
    ffmpeg \
    curl \
    libsndfile1 \
    libchromaprint-tools \
    tzdata \
    unzip \
    && apt-get upgrade -y \
    # CVE-2026-18374 fix ships in Ubuntu glibc 2.43-2ubuntu2.7
    && dpkg --compare-versions "$(dpkg-query -W -f='${Version}' libc6)" ge 2.43-2ubuntu2.7 \
    # CVE-2026-18477 and CVE-2026-18508 fixes ship in Ubuntu tar 1.35+dfsg-4ubuntu0.5
    && dpkg --compare-versions "$(dpkg-query -W -f='${Version}' tar)" ge 1.35+dfsg-4ubuntu0.5 \
    && rm -rf /usr/lib/python3/dist-packages/cryptography* \
              /usr/lib/python3/dist-packages/PyJWT* \
              /usr/lib/python3/dist-packages/jwt* \
    # pebble ships in the ubuntu:26.04 OCI rootfs (not dpkg-owned); unused
    # here and its embedded Go deps carry unfixed HIGH CVEs, so drop it
    && rm -rf /usr/bin/pebble /var/lib/pebble \
    && rm -rf /var/lib/apt/lists/* /tmp/* /var/tmp/* \
    && setpriv --reuid=nobody --regid=nogroup --init-groups true

# yt-dlp floor: the pinned release is baked in; the app copies it to the data
# volume on boot and self-updates there, so a new image never downgrades it.
ARG TARGETARCH
ARG DENO_VERSION=v2.9.8
COPY ytdlp-version.txt /tmp/ytdlp-version.txt
RUN set -eu; \
    YTDLP_VERSION=$(tr -d '[:space:]' < /tmp/ytdlp-version.txt); \
    case "${TARGETARCH:-amd64}" in \
      amd64) YTDLP_ASSET=yt-dlp_linux; DENO_ASSET=deno-x86_64-unknown-linux-gnu.zip ;; \
      arm64) YTDLP_ASSET=yt-dlp_linux_aarch64; DENO_ASSET=deno-aarch64-unknown-linux-gnu.zip ;; \
      *) echo "unsupported TARGETARCH ${TARGETARCH}" >&2; exit 1 ;; \
    esac; \
    base="https://github.com/yt-dlp/yt-dlp/releases/download/${YTDLP_VERSION}"; \
    curl -fsSL --retry 5 --retry-all-errors --retry-delay 5 -o /tmp/yt-dlp "${base}/${YTDLP_ASSET}"; \
    curl -fsSL --retry 5 --retry-all-errors --retry-delay 5 -o /tmp/SHA2-256SUMS "${base}/SHA2-256SUMS"; \
    grep " ${YTDLP_ASSET}\$" /tmp/SHA2-256SUMS | sed "s| ${YTDLP_ASSET}| /tmp/yt-dlp|" | sha256sum -c -; \
    install -m 0755 /tmp/yt-dlp /usr/local/bin/yt-dlp; \
    curl -fsSL --retry 5 --retry-all-errors --retry-delay 5 -o /tmp/deno.zip "https://github.com/denoland/deno/releases/download/${DENO_VERSION}/${DENO_ASSET}"; \
    curl -fsSL --retry 5 --retry-all-errors --retry-delay 5 -o /tmp/deno.zip.sha256sum "https://github.com/denoland/deno/releases/download/${DENO_VERSION}/${DENO_ASSET}.sha256sum"; \
    (cd /tmp && sed 's|  .*| deno.zip|' deno.zip.sha256sum | sha256sum -c -); \
    unzip -q /tmp/deno.zip -d /usr/local/bin && chmod 0755 /usr/local/bin/deno; \
    rm -f /tmp/yt-dlp /tmp/SHA2-256SUMS /tmp/deno.zip /tmp/deno.zip.sha256sum /tmp/ytdlp-version.txt; \
    /usr/local/bin/yt-dlp --version && /usr/local/bin/deno --version

# Set python3.12 as default, create venv for all pip installs
# Venv avoids pip 26+ "uninstall-no-record-file" errors with system packages
RUN update-alternatives --install /usr/bin/python3 python3 /usr/bin/python3.12 1 \
    && update-alternatives --install /usr/bin/python python /usr/bin/python3.12 1 \
    && python3.12 -m venv /opt/venv

ENV PATH="/opt/venv/bin:$PATH"

RUN --mount=type=cache,id=pipcache,target=/root/.cache/pip \
    pip install --upgrade pip==26.2.1 setuptools==84.0.0 \
    && rm -rf /opt/venv/lib/python3.12/site-packages/setuptools/_vendor/jaraco* \
              /opt/venv/lib/python3.12/site-packages/setuptools/_vendor/wheel*

# CUDA 12 libraries loaded by onnxruntime-gpu (Parakeet) and ctranslate2 (cuBLAS).
# cuDNN stays on 9.10.2, the last release supporting Maxwell/Pascal/Volta; its
# cu12 build covers compute capability 5.0 through 12.0 (#988).
# CUDA 12.x keeps the driver floor at 525.
# cuDNN dlopens NVRTC for runtime-compiled kernels; torch used to pull it in.
RUN --mount=type=cache,id=pipcache,target=/root/.cache/pip \
    pip install nvidia-cuda-runtime-cu12==12.9.79 \
    nvidia-cuda-nvrtc-cu12==12.9.86 \
    nvidia-cublas-cu12==12.9.1.4 \
    nvidia-cudnn-cu12==9.10.2.21 \
    nvidia-cufft-cu12==11.4.1.4 \
    nvidia-curand-cu12==10.3.10.19

# Set working directory
WORKDIR /app

# Copy requirements and install remaining Python dependencies
COPY requirements.txt .
RUN --mount=type=cache,id=pipcache,target=/root/.cache/pip \
    pip install -r requirements.txt && pip check
# Parakeet CUDA provider. Same version as the CPU pin; links cudart 12, cudnn 9,
# cublas 12, cufft 11, curand 10, nvrtc 12 from the nvidia-* wheels pinned above.
# pip check runs before this swap (faster-whisper declares onnxruntime, not -gpu).
# The assert keeps a later wheel from lifting cuDNN past 9.10 unnoticed (#988).
RUN --mount=type=cache,id=pipcache,target=/root/.cache/pip \
    pip uninstall -y onnxruntime && pip install onnxruntime-gpu==1.24.4 \
    && python -c "from importlib.metadata import version as v; c = v('nvidia-cudnn-cu12'); assert c.startswith('9.10.'), c"
COPY --from=security-out / /opt/security/
ARG SECURITY_SRC
# Stub builds keep stock packages; every other build must install all five families.
RUN apt-get update \
    && if [ "$SECURITY_SRC" != stub ]; then \
        apt-get purge -y \
            linux-libc-dev python3.12-dev libpython3.12-dev libc6-dev libexpat1-dev \
        && apt-get install -y --no-install-recommends /opt/security/core/packages/*.deb \
        && for family in media misc graphics aux; do \
            apt-get install -y --no-install-recommends /opt/security/$family/packages/*.deb || exit 1; \
        done; \
    fi \
    && for family in core media misc graphics aux; do \
        mkdir -p /usr/share/minuspod/$family-security \
        && cp -a /opt/security/$family/provenance/. /usr/share/minuspod/$family-security/; \
    done \
    && rm -rf /opt/security /var/lib/apt/lists/*

# Use Ubuntu's supported GNU provider instead of the protected Rust provider.
RUN apt-get update \
    && apt-get install -y --no-install-recommends --allow-remove-essential \
        coreutils-from-gnu coreutils-from-uutils- rust-coreutils- \
    && apt-get purge -y --allow-remove-essential \
        software-properties-common python3-jwt systemd systemd-sysv libpam-systemd \
    && apt-get autoremove -y \
    && if [ "$SECURITY_SRC" != stub ]; then \
        for family in core media misc graphics aux; do \
            python3.12 /usr/share/minuspod/$family-security/build_media_security_packages.py --verify-installed || exit 1; \
        done; \
    fi \
    && python -m pip uninstall -y pip \
    && rm -rf /var/lib/apt/lists/* /root/.cache /tmp/* \
    && find /opt/venv -type d -name '__pycache__' -exec rm -rf {} +

# Set cache directories to /app/data/.cache (works with volume mounts and non-root users)
# HOME must point to writable location (/app/data is the volume mount)
# ORT_LOG_LEVEL=3 suppresses onnxruntime warnings (GPU discovery fails for AMD, irrelevant for NVIDIA)
# LD_LIBRARY_PATH: venv nvidia pip dirs. ctranslate2 dlopens cuBLAS only (no
# cuDNN references, cudart linked statically); onnxruntime-gpu (Parakeet) loads
# cudart, cuDNN, cuBLAS, cuFFT, cuRAND and NVRTC from the same dirs.
# cuda_runtime is for onnxruntime-gpu; ctranslate2 links cudart statically.
# NVIDIA_*: make the NVIDIA container runtime inject the driver under
# --gpus/legacy runtime (compose device reservations inject regardless).
# NVIDIA_REQUIRE_CUDA restores the fail-fast start gate the nvidia/cuda base
# provided, at the true CUDA 12 wheel floor: CUDA 12.x minor-version compat
# means any driver >= 525 (CUDA 12.0) works. Do NOT raise it to cuda>=12.6 --
# that would refuse drivers that merely predate 12.6 but run the CUDA 12 wheels fine.
ENV HOME=/app/data \
    DENO_DIR=/app/data/.cache/deno \
    WHISPER_MODEL=small \
    HF_HOME=/app/data/.cache \
    HUGGINGFACE_HUB_CACHE=/app/data/.cache/hub \
    XDG_CACHE_HOME=/app/data/.cache \
    RETENTION_PERIOD=1440 \
    ORT_LOG_LEVEL=3 \
    MALLOC_ARENA_MAX=2 \
    OPENBLAS_NUM_THREADS=1 \
    NVIDIA_VISIBLE_DEVICES=all \
    NVIDIA_DRIVER_CAPABILITIES=compute,utility \
    NVIDIA_REQUIRE_CUDA="cuda>=12.0" \
    LD_LIBRARY_PATH=/opt/venv/lib/python3.12/site-packages/nvidia/cudnn/lib:/opt/venv/lib/python3.12/site-packages/nvidia/cublas/lib:/opt/venv/lib/python3.12/site-packages/nvidia/cuda_runtime/lib:/opt/venv/lib/python3.12/site-packages/nvidia/cufft/lib:/opt/venv/lib/python3.12/site-packages/nvidia/curand/lib:/opt/venv/lib/python3.12/site-packages/nvidia/cuda_nvrtc/lib

# Fail the build if a CUDA library onnxruntime preloads is missing, or NVRTC
# does not resolve by soname, which is how cuDNN opens it.
RUN out=$(python -B -c "import ctypes, onnxruntime; ctypes.CDLL('libnvrtc.so.12'); onnxruntime.preload_dlls()" 2>&1); rc=$?; \
    echo "$out"; [ $rc -eq 0 ] && ! echo "$out" | grep -q 'Failed to load'

# Copy application code
COPY src/ ./src/
COPY version.py ./
COPY CHANGELOG.md ./
COPY assets/ ./assets/
COPY assets/ ./assets_builtin/
COPY openapi.yaml ./
COPY gunicorn.conf.py ./

# Copy built frontend from builder stage
COPY --from=frontend-builder /app/static/ui ./static/ui/

# Copy entrypoint script
COPY entrypoint.sh /app/

# Set permissions - use find to recursively set permissions on subdirectories
# IMPORTANT: glob pattern *.py does NOT match files in subdirectories!
# Create a non-root minuspod user (UID/GID 1000) that entrypoint.sh drops
# privileges to via setpriv. The container still starts as root so the
# entrypoint can chown the data volume on first boot; no app code runs
# as root. UID/GID are overridable at runtime with APP_UID/APP_GID.
RUN find ./src -type f -name '*.py' -exec chmod 644 {} \; && \
    find ./src -type d -exec chmod 755 {} \; && \
    find ./static/ui -type f -exec chmod 644 {} \; && \
    find ./static/ui -type d -exec chmod 755 {} \; && \
    chmod 755 /app/entrypoint.sh && \
    mkdir -p /app/data && \
    (getent passwd ubuntu && userdel -r ubuntu 2>/dev/null || true) && \
    (getent group ubuntu && groupdel ubuntu 2>/dev/null || true) && \
    groupadd --system --gid 1000 minuspod && \
    useradd --system --uid 1000 --gid minuspod --home-dir /app/data \
            --shell /sbin/nologin minuspod && \
    chown -R minuspod:minuspod /app

LABEL org.opencontainers.image.version="${MINUSPOD_VERSION}"

# Expose port
EXPOSE 8000

# Health check - verify the app is responding
HEALTHCHECK --interval=30s --timeout=5s --retries=3 --start-period=30s \
  CMD curl -f http://localhost:${MINUSPOD_PORT:-8000}/api/v1/health || exit 1

# Run the application via entrypoint
ENTRYPOINT ["/app/entrypoint.sh"]
