#!/bin/bash

set -euo pipefail

YQ_VERSION="v4.6.1"
KUSTOMIZE_VERSION="4.5.2"
KUBECONFORM_VERSION="0.4.12"

mkdir -p "$GITHUB_WORKSPACE/bin"
cd "$GITHUB_WORKSPACE/bin"

# GitHub serves an error page or a truncated body instead of the asset often
# enough to matter: `CD Test` runs its three matrix legs at the same second, so
# three runners pull ~10 MB each from github.com simultaneously and the
# anonymous downloads get rate limited or cut short. `curl -sL | tar xz` then
# feeds that page to tar and dies with `gzip: invalid magic`, one step before
# anything this workflow is meant to verify - see the retry loop below instead
# of a bare pipeline.
curl_opts=(
  --fail
  --silent
  --show-error
  --location
  --retry 3
  --retry-delay 2
  --connect-timeout 10
  --max-time 300
)

# fetch_retry <url> <output>: retries the download itself, because `--retry`
# cannot catch a 200 that is not the asset (an error page, a truncated body).
fetch_retry() {
  url="$1"
  out="$2"
  for attempt in 1 2 3 4 5; do
    if curl "${curl_opts[@]}" "$url" -o "$out"; then
      return 0
    fi
    echo "download failed (attempt ${attempt}/5): ${url}" >&2
    sleep $((attempt * 2))
  done
  echo "giving up on ${url}" >&2
  return 1
}

# extract_tar_retry <url>: same, but validates the archive before trusting it,
# so a bad body is retried instead of reported as a tar error.
extract_tar_retry() {
  url="$1"
  archive="$(mktemp)"
  for attempt in 1 2 3 4 5; do
    if curl "${curl_opts[@]}" "$url" -o "$archive" && tar -xzf "$archive"; then
      rm -f "$archive"
      return 0
    fi
    echo "download or extract failed (attempt ${attempt}/5): ${url}" >&2
    sleep $((attempt * 2))
  done
  rm -f "$archive"
  echo "giving up on ${url}" >&2
  return 1
}

fetch_retry "https://github.com/mikefarah/yq/releases/download/${YQ_VERSION}/yq_linux_amd64" yq
chmod +x "$GITHUB_WORKSPACE/bin/yq"

kustomize_url=https://github.com/kubernetes-sigs/kustomize/releases/download
extract_tar_retry \
  "${kustomize_url}/kustomize%2Fv${KUSTOMIZE_VERSION}/kustomize_v${KUSTOMIZE_VERSION}_linux_amd64.tar.gz"
chmod +x "$GITHUB_WORKSPACE/bin/kustomize"

extract_tar_retry \
  "https://github.com/yannh/kubeconform/releases/download/v${KUBECONFORM_VERSION}/kubeconform-linux-amd64.tar.gz"
chmod +x "$GITHUB_WORKSPACE/bin/kubeconform"

echo "$GITHUB_WORKSPACE/bin" >> "$GITHUB_PATH"
echo "$RUNNER_WORKSPACE/$(basename "$GITHUB_REPOSITORY")/bin" >> "$GITHUB_PATH"
