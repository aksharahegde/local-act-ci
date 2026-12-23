ARG ALPINE_DIGEST
FROM alpine@${ALPINE_DIGEST}
ARG TARGETARCH
ARG ACT_VERSION
ARG ACT_SHA256_AMD64
ARG ACT_SHA256_ARM64
# apk packages are not version-pinned: Alpine drops old package versions from its
# repositories, so pins break rebuilds. The base image is pinned by digest above.
# curl, unlike BusyBox wget, tries the host's other addresses when one is unreachable.
RUN apk add --no-cache git ca-certificates curl
RUN set -eu; \
    arch="${TARGETARCH:-}"; \
    if [ -z "${arch}" ]; then \
        case "$(uname -m)" in \
            x86_64) arch="amd64" ;; \
            aarch64|arm64) arch="arm64" ;; \
        esac; \
    fi; \
    case "${arch}" in \
        amd64) archive="act_Linux_x86_64.tar.gz"; sum="${ACT_SHA256_AMD64}" ;; \
        arm64) archive="act_Linux_arm64.tar.gz"; sum="${ACT_SHA256_ARM64}" ;; \
        *) echo "unsupported architecture: ${arch}" >&2; exit 1 ;; \
    esac; \
    curl -fsSL --connect-timeout 20 --retry 3 -o /tmp/act.tar.gz "https://github.com/nektos/act/releases/download/v${ACT_VERSION}/${archive}"; \
    echo "${sum}  /tmp/act.tar.gz" | sha256sum -c -; \
    tar -xzf /tmp/act.tar.gz -C /usr/local/bin act; \
    rm /tmp/act.tar.gz
ENTRYPOINT ["act"]
