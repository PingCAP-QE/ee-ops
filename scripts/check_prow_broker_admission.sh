#!/usr/bin/env bash
# Run after Flux sync. All create requests are server dry-runs.
set -euo pipefail
cd "$(dirname "$0")/.."
gcp=${1:?usage: check_prow_broker_admission.sh GCP_CONTEXT TKE_CONTEXT}
tke=${2:?missing TKE context}
namespace=prow-test-pods
fixtures=apps/gcp/prow/post/job-ns/tests/broker-writers/pods.yaml

# Policy readiness alone does not prove the API server will call Kyverno.
check_webhook() {
  kubectl --context "$1" get validatingwebhookconfiguration kyverno-resource-validating-webhook-cfg -o json |
    jq -e --arg path "/nvpol/$2" --arg resource "$3" --arg ns "$namespace" '
      [.webhooks[] | select(.clientConfig.service.path == $path)] |
      length == 1 and all(.[];
        .failurePolicy == "Fail" and .matchPolicy == "Exact" and
        (.objectSelector // {}) == {} and
        .namespaceSelector.matchLabels["kubernetes.io/metadata.name"] == $ns and
        any(.rules[]; (.resources | index($resource)) and (.operations | index("CREATE"))))
    ' >/dev/null || { echo "Dedicated webhook for $2 is missing or misconfigured on $1" >&2; return 1; }
}

expect_denial() {
  local result
  if result=$(kubectl --context "$1" create --dry-run=server -f - 2>&1); then
    echo "Unexpected admission on $1: $result" >&2
    return 1
  fi
  if [[ "$result" != *"Policy $2 failed:"* ]]; then
    echo "$result" >&2
    return 1
  fi
}

check_webhook "$gcp" restrict-prow-broker-writers pods
check_webhook "$tke" reserve-gcp-broker-writers serviceaccounts
for fixture in owners unlabeled pull snapshot lts; do
  yq "select(.metadata.name == \"$fixture\") | .metadata.name = \"broker-check-$fixture\"" "$fixtures" |
    expect_denial "$gcp" restrict-prow-broker-writers
done
yq 'select(.metadata.name == "ordinary") | .metadata.name = "broker-check-ordinary"' "$fixtures" |
  kubectl --context "$gcp" create --dry-run=server -f -
accounts=$(yq -N '.metadata.name' apps/gcp/prow/post/job-ns/broker-writers.yaml)
while read -r account; do
  kubectl --context "$gcp" -n "$namespace" get serviceaccount "$account" -o name
  kubectl -n "$namespace" create serviceaccount "$account" --dry-run=client -o yaml |
    expect_denial "$tke" reserve-gcp-broker-writers
done <<< "$accounts"
