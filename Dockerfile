ARG ALPINE_VERSION=3.24
FROM alpine:${ALPINE_VERSION} AS base
COPY config/defaults.env /config/defaults.env
ARG APK_MIRROR
RUN . /config/defaults.env && \
    repository_base="${APK_MIRROR:-$DEFAULT_APK_MIRROR}" && \
    repository_base="${repository_base%/}" && \
    branch="$(cut -d. -f1,2 /etc/alpine-release)" && \
    printf '%s/v%s/main\n%s/v%s/community\n' "$repository_base" "$branch" "$repository_base" "$branch" > /etc/apk/repositories

FROM base AS download
RUN apk add --no-cache ca-certificates curl python3 tar
COPY build/resolve_sing_box.py /build/resolve_sing_box.py

ARG SING_BOX_VERSION=1.14
ARG SING_BOX_RELEASE_BASE_URL
ARG SING_BOX_TAGS_API_URL
# Deprecated; kept so a stale value fails with a clear message.
ARG SING_BOX_RELEASES_API_URL
ARG SING_BOX_DOWNLOAD_URL
ARG TARGETARCH
ARG TARGETVARIANT
RUN set -eu; . /config/defaults.env; \
    case "${TARGETARCH:-$(uname -m)}" in \
      amd64|x86_64) arch=amd64 ;; \
      arm64|aarch64) arch=arm64 ;; \
      386|i686) arch=386 ;; \
      arm) test "$TARGETVARIANT" = v7; arch=armv7 ;; \
      *) echo 'Unsupported architecture' >&2; exit 1 ;; \
    esac; \
    if [ -n "${SING_BOX_DOWNLOAD_URL:-}" ]; then \
      download_url="$SING_BOX_DOWNLOAD_URL"; \
    else \
      version="$(python3 /build/resolve_sing_box.py)"; \
      release_base="${SING_BOX_RELEASE_BASE_URL:-$DEFAULT_SING_BOX_RELEASE_BASE_URL}"; \
      release_base="${release_base%/}"; \
      download_url="$release_base/v$version/sing-box-$version-linux-${arch}-musl.tar.gz"; \
    fi; \
    curl -fsSL --connect-timeout 10 --max-time 180 --retry 3 --retry-all-errors \
      "$download_url" \
      -o /tmp/sing-box.tar.gz; \
    mkdir /tmp/sing-box; \
    tar -xzf /tmp/sing-box.tar.gz --strip-components=1 -C /tmp/sing-box

FROM base
RUN apk add --no-cache ca-certificates curl python3 tzdata
COPY --from=download /tmp/sing-box/sing-box /usr/local/bin/sing-box
RUN sing-box version
COPY scripts/ /app/
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 TZ=UTC
WORKDIR /app
ENTRYPOINT ["python3", "/app/run.py"]
