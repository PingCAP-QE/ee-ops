#!/usr/bin/env bash

# Prerequisites
# - yq v4.6
# - kustomize v4.1
# - kubeconform v0.4.12

set -o errexit

echo "INFO - Downloading Flux OpenAPI schemas"
mkdir -p /tmp/flux-crd-schemas/master-standalone-strict

# Three matrix legs run this at the same time, so three anonymous downloads of
# the same release asset hit github.com within seconds of each other; when one
# of them comes back as an error page or a cut-off body, `curl | tar` reports
# `gzip: invalid magic` and the leg fails before anything was validated. Retry
# the download and the extract together, and say which URL failed.
schema_archive="$(mktemp)"
schema_ok=0
for attempt in 1 2 3 4 5; do
  if curl --fail --silent --show-error --location \
    --retry 3 --retry-delay 2 --connect-timeout 10 --max-time 300 \
    "https://github.com/fluxcd/flux2/releases/latest/download/crd-schemas.tar.gz" \
    -o "$schema_archive" &&
    tar -xzf "$schema_archive" -C /tmp/flux-crd-schemas/master-standalone-strict; then
    schema_ok=1
    break
  fi
  echo "INFO - Flux OpenAPI schema download failed (attempt ${attempt}/5), retrying" >&2
  sleep $((attempt * 2))
done
rm -f "$schema_archive"
if [[ "$schema_ok" != "1" ]]; then
  echo "ERROR - could not download the Flux OpenAPI schemas" >&2
  exit 1
fi

find . -type f -name '*.yaml' -print0 | while IFS= read -r -d $'\0' file;
  do
    # Skip Helm chart templates: they contain Go template directives and are
    # not valid standalone YAML.
    if [[ "$file" == ./charts/*/templates/* ]]; then
      echo "INFO - Skipping Helm template $file"
      continue
    fi
    echo "INFO - Validating $file"
    yq e 'true' "$file" > /dev/null
done

kubeconform_config="-strict -ignore-missing-schemas -schema-location default -schema-location /tmp/flux-crd-schemas -verbose"

echo "INFO - Validating clusters"
find ./clusters -maxdepth 2 -type f -name '*.yaml' -print0 | while IFS= read -r -d $'\0' file;
  do
    kubeconform $kubeconform_config ${file}
    if [[ ${PIPESTATUS[0]} != 0 ]]; then
      exit 1
    fi
done

# mirror kustomize-controller build options
kustomize_flags="--load-restrictor=LoadRestrictionsNone"
kustomize_config="kustomization.yaml"

echo "INFO - Validating kustomize overlays"
find . -type f -name $kustomize_config -print0 | while IFS= read -r -d $'\0' file;
  do
    echo "INFO - Validating kustomization ${file/%$kustomize_config}"
    kustomize build "${file/%$kustomize_config}" $kustomize_flags | \
      kubeconform $kubeconform_config
    if [[ ${PIPESTATUS[0]} != 0 ]]; then
      exit 1
    fi
done
