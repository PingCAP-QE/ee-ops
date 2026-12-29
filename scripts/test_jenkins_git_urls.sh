#!/usr/bin/env bash
# Exercise the actual JCasC entries without contacting a remote.
set -euo pipefail
cd "$(git rev-parse --show-toplevel)"
cdn=https://git-cdn-qcloud.pingcap.net
for file in apps/tencentcloud/jenkins/release/{prod,staging}/values-JCasC.yaml; do
  echo "Checking $file"
  config=$(yq -r '.controller.JCasC.configScripts.global-env | from_yaml |
    .jenkins.globalNodeProperties[].envVars.env[] |
    select(.key | test("^GIT_CONFIG_")) | .key + "=" + .value' "$file")
  args=()
  while IFS= read -r entry; do args+=("$entry"); done <<< "$config"
  [[ ${#args[@]} == 9 && ${args[0]} == GIT_CONFIG_COUNT=4 ]]
  resolve() {
    env -i PATH="$PATH" GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_GLOBAL=/dev/null \
      "${args[@]}" git ls-remote --get-url "$1"
  }
  [[ $(resolve git@github.com:tidbcloud/cloud-storage-engine.git) == "$cdn/pingcap/ticse.git" ]]
  for prefix in https://github.com/ git@github.com: ssh://git@github.com/; do
    [[ $(resolve "${prefix}pingcap/tiflash.git") == "$cdn/pingcap/tiflash.git" ]]
  done
done
