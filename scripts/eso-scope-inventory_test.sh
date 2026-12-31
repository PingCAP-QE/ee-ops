#!/usr/bin/env bash
# Self-test for scripts/eso-scope-inventory.sh.
#
# The inventory is a security-relevant report, so the test drives the real
# script against a fixture repository and asserts the parts that are easy to get
# wrong: Flux targetNamespace, postBuild.substitute, nested Kustomization
# walking, store separation, and the documentation drift guard.
set -o errexit
set -o nounset
set -o pipefail

script_dir=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
inventory=${script_dir}/eso-scope-inventory.sh

for tool in kustomize yq python3; do
  if ! command -v "${tool}" >/dev/null 2>&1; then
    echo "ERROR - ${tool} is required" >&2
    exit 1
  fi
done

workdir=$(mktemp -d)
if [[ -z "${ESO_TEST_KEEP:-}" ]]; then
  trap 'rm -rf "${workdir}"' EXIT
fi

failures=0

pass() { printf 'PASS - %s\n' "$1"; }
fail() {
  printf 'FAIL - %s\n' "$1" >&2
  failures=$((failures + 1))
}

assert_contains() {
  local description=$1 haystack=$2 needle=$3
  if printf '%s' "${haystack}" | grep -qF -- "${needle}"; then
    pass "${description}"
  else
    fail "${description}: expected to find '${needle}'"
  fi
}

assert_not_contains() {
  local description=$1 haystack=$2 needle=$3
  if printf '%s' "${haystack}" | grep -qF -- "${needle}"; then
    fail "${description}: did not expect to find '${needle}'"
  else
    pass "${description}"
  fi
}

write_file() {
  local path=$1
  mkdir -p "$(dirname "${path}")"
  cat >"${path}"
}

# build_fixture <root>
# Minimal GitOps tree: a cluster kustomization without a kustomization.yaml
# (Flux synthesises one), a nested Flux Kustomization for the store, an app path
# that needs postBuild.substitute, and a path that needs targetNamespace.
build_fixture() {
  local root=$1

  write_file "${root}/clusters/gcp/00-infrastructure.yaml" <<'YAML'
apiVersion: kustomize.toolkit.fluxcd.io/v1
kind: Kustomization
metadata:
  name: infrastructure
  namespace: flux-system
spec:
  path: ./infrastructure/gcp
  sourceRef:
    kind: GitRepository
    name: flux-system
YAML

  write_file "${root}/clusters/gcp/01-apps.yaml" <<'YAML'
apiVersion: kustomize.toolkit.fluxcd.io/v1
kind: Kustomization
metadata:
  name: apps
  namespace: flux-system
spec:
  path: ./apps/gcp
  sourceRef:
    kind: GitRepository
    name: flux-system
YAML

  write_file "${root}/infrastructure/gcp/kustomization.yaml" <<'YAML'
apiVersion: kustomize.config.k8s.io/v1beta1
kind: Kustomization
resources:
  - external-secrets
YAML

  write_file "${root}/infrastructure/gcp/external-secrets/kustomization.yaml" <<'YAML'
apiVersion: kustomize.config.k8s.io/v1beta1
kind: Kustomization
resources:
  - post.yaml
YAML

  write_file "${root}/infrastructure/gcp/external-secrets/post.yaml" <<'YAML'
apiVersion: kustomize.toolkit.fluxcd.io/v1
kind: Kustomization
metadata:
  name: external-secrets-post
  namespace: flux-system
spec:
  path: ./infrastructure/gcp/external-secrets/post
  sourceRef:
    kind: GitRepository
    name: flux-system
YAML

  write_file "${root}/infrastructure/gcp/external-secrets/post/kustomization.yaml" <<'YAML'
apiVersion: kustomize.config.k8s.io/v1beta1
kind: Kustomization
resources:
  - store.yaml
YAML

  write_file "${root}/infrastructure/gcp/external-secrets/post/store.yaml" <<'YAML'
apiVersion: external-secrets.io/v1
kind: ClusterSecretStore
metadata:
  name: ee-gcp-sm
spec:
  conditions:
    - namespaceSelector:
        matchExpressions:
          - key: kubernetes.io/metadata.name
            operator: In
            values:
              - apps
              - jenkins
              - jenkins-pd
              - ee-cd
              - tibuild
              - unused-ns
  provider:
    gcpsm:
      projectID: example
YAML

  write_file "${root}/apps/gcp/kustomization.yaml" <<'YAML'
apiVersion: kustomize.config.k8s.io/v1beta1
kind: Kustomization
resources:
  - plain
  - job-ns.yaml
  - target.yaml
  - jenkins
  - jenkins-pd
  - other-store
YAML

  # Jenkins controller and agent namespaces: separate trust domains, mapped to
  # different stores on GCP.
  for jenkins_namespace in jenkins jenkins-pd; do
    write_file "${root}/apps/gcp/${jenkins_namespace}/kustomization.yaml" <<YAML
apiVersion: kustomize.config.k8s.io/v1beta1
kind: Kustomization
namespace: ${jenkins_namespace}
resources:
  - es.yaml
YAML
    write_file "${root}/apps/gcp/${jenkins_namespace}/es.yaml" <<YAML
apiVersion: external-secrets.io/v1
kind: ExternalSecret
metadata:
  name: ${jenkins_namespace}
spec:
  secretStoreRef:
    name: ee-gcp-sm
    kind: ClusterSecretStore
  data:
    - secretKey: value
      remoteRef:
        key: ${jenkins_namespace}_secret
YAML
  done

  # Plain namespace transform.
  write_file "${root}/apps/gcp/plain/kustomization.yaml" <<'YAML'
apiVersion: kustomize.config.k8s.io/v1beta1
kind: Kustomization
namespace: apps
resources:
  - es.yaml
YAML

  write_file "${root}/apps/gcp/plain/es.yaml" <<'YAML'
apiVersion: external-secrets.io/v1
kind: ExternalSecret
metadata:
  name: plain
spec:
  secretStoreRef:
    name: ee-gcp-sm
    kind: ClusterSecretStore
  data:
    - secretKey: value
      remoteRef:
        key: apps_secret
YAML

  # Namespace comes from a Flux postBuild.substitute variable, exactly like
  # apps/gcp/prow/post/job-ns in the real tree.
  write_file "${root}/apps/gcp/job-ns/kustomization.yaml" <<'YAML'
apiVersion: kustomize.config.k8s.io/v1beta1
kind: Kustomization
namespace: ${JOB_NAMESPACE}
resources:
  - es.yaml
YAML

  write_file "${root}/apps/gcp/job-ns/es.yaml" <<'YAML'
apiVersion: external-secrets.io/v1
kind: ExternalSecret
metadata:
  name: job
spec:
  secretStoreRef:
    name: ee-gcp-sm
    kind: ClusterSecretStore
  data:
    - secretKey: value
      remoteRef:
        key: jobs_secret
YAML

  # Nested Flux Kustomization that sets targetNamespace and the substitute.
  write_file "${root}/apps/gcp/job-ns.yaml" <<'YAML'
apiVersion: kustomize.toolkit.fluxcd.io/v1
kind: Kustomization
metadata:
  name: job-ns
  namespace: flux-system
spec:
  path: ./apps/gcp/job-ns
  sourceRef:
    kind: GitRepository
    name: flux-system
  postBuild:
    substitute:
      JOB_NAMESPACE: ee-cd
YAML

  # Namespace from Flux targetNamespace, no namespace: in kustomize.
  write_file "${root}/apps/gcp/target/kustomization.yaml" <<'YAML'
apiVersion: kustomize.config.k8s.io/v1beta1
kind: Kustomization
resources:
  - es.yaml
YAML

  write_file "${root}/apps/gcp/target/es.yaml" <<'YAML'
apiVersion: external-secrets.io/v1
kind: ExternalSecret
metadata:
  name: targeted
spec:
  secretStoreRef:
    name: ee-gcp-sm
    kind: ClusterSecretStore
  data:
    - secretKey: value
      remoteRef:
        key: targeted_secret
YAML

  write_file "${root}/apps/gcp/target.yaml" <<'YAML'
apiVersion: kustomize.toolkit.fluxcd.io/v1
kind: Kustomization
metadata:
  name: target
  namespace: flux-system
spec:
  path: ./apps/gcp/target
  targetNamespace: tibuild
  sourceRef:
    kind: GitRepository
    name: flux-system
YAML

  # Uses a namespaced SecretStore, so it is outside the ee-gcp-sm blast radius.
  write_file "${root}/apps/gcp/other-store/kustomization.yaml" <<'YAML'
apiVersion: kustomize.config.k8s.io/v1beta1
kind: Kustomization
namespace: apps
resources:
  - es.yaml
YAML

  write_file "${root}/apps/gcp/other-store/es.yaml" <<'YAML'
apiVersion: external-secrets.io/v1
kind: ExternalSecret
metadata:
  name: other
spec:
  secretStoreRef:
    name: gcp-sm-github-actions
    kind: SecretStore
  data:
    - secretKey: value
      remoteRef:
        key: other_secret
YAML

  write_file "${root}/docs/external-secrets-scope.md" <<'YAML'
# Fixture

<!-- BEGIN GENERATED: eso-scope (scripts/eso-scope-inventory.sh) -->
<!-- END GENERATED: eso-scope -->
YAML
}

fixture="${workdir}/fixture"
build_fixture "${fixture}"

if ! rendered=$(bash "${inventory}" --repo "${fixture}" 2>"${workdir}/render.err"); then
  fail "render should succeed on a consistent fixture (stderr: $(cat "${workdir}/render.err"))"
fi

assert_contains "summary counts the store consumers" "${rendered}" \
  '| `gcp` | 6 | 5 | 1 | 5 | 5 |'
assert_contains "kustomize namespace: is honoured" "${rendered}" '| `apps` | CORE | 1 | `apps_secret` |'
assert_contains "Flux postBuild.substitute is honoured" "${rendered}" \
  '| `ee-cd` | CI | 1 | `jobs_secret` |'
assert_not_contains "substitute placeholders do not leak into namespaces" "${rendered}" '${JOB_NAMESPACE}'
assert_contains "Flux targetNamespace is honoured" "${rendered}" '| `tibuild` | APP | 1 | `targeted_secret` |'
assert_contains "allowlisted namespace without consumers is reported" "${rendered}" \
  'allowlisted namespaces without any ExternalSecret, to be dropped from the allowlist: `unused-ns`'
assert_contains "namespaced SecretStore consumers stay out of the matrix" "${rendered}" \
  '`SecretStore/gcp-sm-github-actions` × 1'
assert_contains "nested Flux Kustomizations are walked" "${rendered}" '`ee-gcp-sm`'
assert_contains "store allowlist is read from the rendered store" "${rendered}" '| CORE | `ee-gcp-sm` | `apps` |'
assert_contains "the Jenkins controller keeps its own domain" "${rendered}" \
  '| JENKINS | `ee-gcp-sm-jenkins` | `jenkins` | 1 | 1 |'
assert_contains "jenkins-* agent namespaces move to their own store" "${rendered}" \
  '| JENKINS-AGENTS | `ee-gcp-sm-jenkins-agents` | `jenkins-pd` | 1 | 1 |'
assert_contains "tencentcloud keeps a single non-CORE store" "${rendered}" '`ee-gcp-sm-ci-app`'

# Prow must have a dedicated store and may not remain on the shared allowlist.
prow="${workdir}/prow"
cp -R "${fixture}" "${prow}"
sed -i.bak 's/JOB_NAMESPACE: ee-cd/JOB_NAMESPACE: prow-test-pods/' "${prow}/apps/gcp/job-ns.yaml"
sed -i.bak 's/name: ee-gcp-sm/name: ee-prow-sm/' "${prow}/apps/gcp/job-ns/es.yaml"
shared="${prow}/infrastructure/gcp/external-secrets/post/store.yaml"
cat >>"${shared}" <<'YAML'
---
apiVersion: external-secrets.io/v1
kind: ClusterSecretStore
metadata:
  name: ee-prow-sm
spec:
  conditions:
    - namespaces: [prow-test-pods]
  provider:
    gcpsm:
      projectID: example
YAML
prow_report=$(bash "${inventory}" --repo "${prow}")
assert_contains "Prow grants use the rendered key" "${prow_report}" '| `gcp` | 1 | `jobs_secret` |'
sed -i.bak 's/- ee-cd$/- prow-test-pods/' "${shared}"
if bash "${inventory}" --repo "${prow}" >"${workdir}/prow.md" 2>"${workdir}/prow.err"; then
  fail "Prow must not regain access to the shared store"
fi
assert_contains "Prow shared store violation" "$(cat "${workdir}/prow.md")" \
  'prow-test-pods must not use the shared store'

# A consumer outside the allowlist would be rejected by the store: the report
# must fail instead of quietly listing it.
rogue="${workdir}/rogue"
cp -R "${fixture}" "${rogue}"
sed -i.bak 's/^namespace: apps$/namespace: rogue/' "${rogue}/apps/gcp/plain/kustomization.yaml"
rm -f "${rogue}/apps/gcp/plain/kustomization.yaml.bak"
if bash "${inventory}" --repo "${rogue}" >"${workdir}/rogue.md" 2>"${workdir}/rogue.err"; then
  fail "render must fail when a consumer is missing from the store allowlist"
else
  pass "render fails when a consumer is missing from the store allowlist"
fi
assert_contains "the allowlist violation names the namespace" "$(cat "${workdir}/rogue.md")" \
  'namespaces consume the store but are missing from its allowlist: `rogue`'

# A selector the script cannot evaluate (only `metadata.name In [...]` is
# supported) must be an error, not a silently empty allowlist.
selector="${workdir}/selector"
cp -R "${fixture}" "${selector}"
sed -i.bak 's/^            operator: In$/            operator: NotIn/' \
  "${selector}/infrastructure/gcp/external-secrets/post/store.yaml"
rm -f "${selector}/infrastructure/gcp/external-secrets/post/store.yaml.bak"
if bash "${inventory}" --repo "${selector}" >"${workdir}/selector.md" 2>/dev/null; then
  fail "render must fail on a namespace selector it cannot evaluate"
else
  pass "render fails on a namespace selector it cannot evaluate"
fi
assert_contains "the unsupported selector is named" "$(cat "${workdir}/selector.md")" \
  'selector expressions the inventory cannot evaluate: kubernetes.io/metadata.name NotIn'

# prod2 keeps one store, but it still hands the organisation-wide GitHub App key
# to arc-runners; the report has to say so instead of implying the key is gone.
prod2="${workdir}/prod2"
cp -R "${fixture}" "${prod2}"
write_file "${prod2}/clusters/prod2/00-apps.yaml" <<'YAML'
apiVersion: kustomize.toolkit.fluxcd.io/v1
kind: Kustomization
metadata:
  name: apps
  namespace: flux-system
spec:
  path: ./apps/prod2
  sourceRef:
    kind: GitRepository
    name: flux-system
YAML
write_file "${prod2}/apps/prod2/kustomization.yaml" <<'YAML'
apiVersion: kustomize.config.k8s.io/v1beta1
kind: Kustomization
resources:
  - store.yaml
  - es.yaml
YAML
write_file "${prod2}/apps/prod2/store.yaml" <<'YAML'
apiVersion: external-secrets.io/v1
kind: ClusterSecretStore
metadata:
  name: ee-gcp-sm
spec:
  conditions:
    - namespaceSelector:
        matchExpressions:
          - key: kubernetes.io/metadata.name
            operator: In
            values:
              - arc-runners
YAML
write_file "${prod2}/apps/prod2/es.yaml" <<'YAML'
apiVersion: external-secrets.io/v1
kind: ExternalSecret
metadata:
  name: github-app
  namespace: arc-runners
spec:
  secretStoreRef:
    name: ee-gcp-sm
    kind: ClusterSecretStore
  data:
    - secretKey: key
      remoteRef:
        key: gha__system__github_app_private_key
YAML
if ! rendered_prod2=$(bash "${inventory}" --repo "${prod2}" 2>"${workdir}/prod2.err"); then
  fail "render should succeed on the prod2 fixture (stderr: $(cat "${workdir}/prod2.err"))"
fi
assert_contains "prod2 reports the remaining GitHub App key exposure" "${rendered_prod2}" \
  'readable from `arc-runners`, so narrowing this store'

# A second ExternalSecret in the same namespace must not repeat the namespace in
# that sentence.
cat >>"${prod2}/apps/prod2/es.yaml" <<'YAML'
---
apiVersion: external-secrets.io/v1
kind: ExternalSecret
metadata:
  name: github-app-second
  namespace: arc-runners
spec:
  secretStoreRef:
    name: ee-gcp-sm
    kind: ClusterSecretStore
  data:
    - secretKey: key
      remoteRef:
        key: gha__system__github_app_private_key
YAML
if ! rendered_prod2_two=$(bash "${inventory}" --repo "${prod2}" 2>"${workdir}/prod2-two.err"); then
  fail "render should succeed with two ExternalSecrets in one namespace (stderr: $(cat "${workdir}/prod2-two.err"))"
fi
if [[ "${rendered_prod2_two}" == *'readable from `arc-runners`, `arc-runners`'* ]]; then
  fail "the GitHub App key sentence repeats a namespace that holds two ExternalSecrets"
else
  pass "the GitHub App key sentence lists a namespace once"
fi

# Drift guard: --write records the block, --check accepts it, and any stale copy
# is rejected.
bash "${inventory}" --repo "${fixture}" --write >/dev/null 2>&1
if bash "${inventory}" --repo "${fixture}" --check >/dev/null 2>"${workdir}/check.err"; then
  pass "--check accepts a freshly written document"
else
  fail "--check rejected a freshly written document (stderr: $(cat "${workdir}/check.err"))"
fi
sed -i.bak 's/| `gcp` | 6 | 5 | 1 | 5 | 5 |/| `gcp` | 9 | 9 | 9 | 9 | 9 |/' \
  "${fixture}/docs/external-secrets-scope.md"
rm -f "${fixture}/docs/external-secrets-scope.md.bak"
if bash "${inventory}" --repo "${fixture}" --check >/dev/null 2>"${workdir}/drift.err"; then
  fail "--check must reject a document that drifted from the manifests"
else
  pass "--check rejects a document that drifted from the manifests"
fi
assert_contains "drift report points at the refresh command" "$(cat "${workdir}/drift.err")" \
  'Run '"'"'scripts/eso-scope-inventory.sh --write'"'"' and commit the result.'

if [[ "${failures}" -ne 0 ]]; then
  printf '\n%d assertion(s) failed\n' "${failures}" >&2
  exit 1
fi

echo "INFO - eso scope inventory self-test passed"
