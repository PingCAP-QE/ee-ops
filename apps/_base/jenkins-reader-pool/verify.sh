#!/usr/bin/env bash
# Local render only. Pass a path to the Jenkins 5.13.3 chart for offline use.
set -euo pipefail
cd "$(git rev-parse --show-toplevel)"
for path in apps/gcp/jenkins/beta apps/tencentcloud/jenkins; do
  manifests=$(kustomize build "$path/post")
  objects=$(yq -o=json '.' <<<"$manifests" | jq -s '.')
  helm_values=$(yq 'select(.kind == "HelmRelease" and .metadata.name == "reader").spec.values' <<<"$manifests")
  rendered=$(helm template reader "${1:-jenkins/jenkins}" --version 5.13.3 \
    --namespace jenkins-reader-system -f - <<<"$helm_values")
  grep -q 'serviceAccountName: "jenkins-reader-scheduler"' <<<"$rendered"
  if grep -Eq '^kind: (Cluster)?Role(Binding)?$' <<<"$rendered"; then
    echo "Unexpected chart RBAC in $path" >&2
    exit 1
  fi
  for project in tidb tiflash tiflow; do
    ns=jenkins-$project-reader
    jq -e --arg ns "$ns" '
      [.[] | select(.metadata.namespace == $ns)] |
      ([.[] | select(.kind == "ServiceAccount") | .metadata.name] == ["github-reader"]) and
      ([.[] | select(.kind == "RoleBinding") | .subjects[] | [.namespace,.name]] ==
        [["jenkins-reader-system","jenkins-reader-scheduler"]]) and
      ([.[] | select(.kind == "NamespacedValidatingPolicy") | .metadata.name] == ["restrict-jenkins-github-reader"]) and
      ([.[] | select(.kind == "Role") | .rules[].resources[]] | sort == ["events","pods","pods/log"])
    ' <<<"$objects" >/dev/null
    yq -r 'select(.kind == "ConfigMap" and .metadata.name == "reader-jenkins").data["jcasc-default-config.yaml"]' <<<"$rendered" |
      yq -o=json '.jenkins.clouds' | jq -e --arg ns "$ns" --arg project "$project" '
        [.[] | .kubernetes | select(.namespace == $ns and .name == ($project + "-reader")) |
          .templates[] | select(.namespace == $ns and .serviceAccount == "github-reader" and
            (.label | split(" ") | index($project + "-reader") != null))] | length == 1
      ' >/dev/null
    echo "$path $ns OK"
  done
  test "$(grep -c 'serviceAccount: "github-reader"' <<<"$rendered")" -eq 3
done
