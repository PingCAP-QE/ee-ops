#!/usr/bin/env bash
# Check the rendered API and worker templates without fetching live secrets.
set -euo pipefail

cd "$(dirname "$0")/.."
for cluster in gcp prod2; do
  configs=(config.yaml)
  if [[ "$cluster" == prod2 ]]; then
    configs+=(config-tiup-staging.yaml config-tiup-prod.yaml)
  fi
  templates=$(kustomize build "apps/$cluster/tibuild/v2" |
    yq eval --no-doc -j -I=0 '.' - |
    jq -se 'map(select(.kind == "ExternalSecret" and .metadata.name == "v2-config")) |
      select(length == 1) | .[0].spec.target.template.data')
  for config in "${configs[@]}"; do
    echo "Checking $cluster/$config"
    # Stand in for External Secrets substitutions before parsing nested YAML.
    jq -er --arg key "$config" '.[$key]' <<<"$templates" |
      sed -E 's/\{\{[^}]+\}\}/placeholder/g' |
      yq eval --no-doc -j -I=0 '.publish.oci_source_allowed_hosts' - |
      jq -e 'sort == [
        "hub.pingcap.net/pingcap",
        "hub.pingcap.net/tikv",
        "us-docker.pkg.dev/pingcap-testing-account/hub"
      ]' >/dev/null
  done
done
