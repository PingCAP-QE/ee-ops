#!/usr/bin/env bash
# Regression guard for the browser-facing GCP OIDC routes. Requires yq v4.
set -euo pipefail

repo_root=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)

check_policy() {
  local file=$1 namespace=$2 route
  shift 2
  if (( $# == 0 )); then
    echo "FAIL: no expected routes specified for $file" >&2
    return 1
  fi
  # An empty CSRF policy enforces all mutating requests with no extra origins.
  # Do not replace it with shadow mode or exempt requests based on an unverified
  # Authorization header: these routes also accept ambient OIDC cookies.
  if ! NAMESPACE="$namespace" TARGETS="$#" yq eval -e '
    .kind == "SecurityPolicy" and
    .metadata.namespace == strenv(NAMESPACE) and
    ((.spec.csrf | tag) == "!!map") and
    ((.spec.csrf | length) == 0) and
    (.spec.targetRefs | length == env(TARGETS))
  ' "$repo_root/$file" > /dev/null; then
    echo "FAIL: $file must enforce CSRF on the expected $namespace routes: $*" >&2
    return 1
  fi
  for route in "$@"; do
    if ! ROUTE="$route" yq eval -e '
      [.spec.targetRefs[] | select(
        .group == "gateway.networking.k8s.io" and
        .kind == "HTTPRoute" and
        .name == strenv(ROUTE) and
        (has("sectionName") | not)
      )] | length == 1
    ' "$repo_root/$file" > /dev/null; then
      echo "FAIL: $file must enforce CSRF on the entire $namespace/$route route" >&2
      return 1
    fi
    echo "PASS: $namespace/$route enforces CSRF"
  done
}

# The EE Portal is deliberately not exposed through the Gateway: its route
# authorized any OIDC employee with no principal allowlist and its TiBuild pages
# only called /tibuild/api/v2. It is in-cluster only. If a policy reappears
# without its route it is dead weight, so keep checking the shape whenever it is
# present; check_portal_not_routed below guards the route itself.
if [ -f "$repo_root/apps/gcp/ee-portal/security-policy.yaml" ]; then
  check_policy apps/gcp/ee-portal/security-policy.yaml ee-portal ee-portal
fi
check_policy apps/gcp/tibuild/v2/security-policy.yaml tibuild v2-tibuild-v2
check_policy apps/gcp/ci-dashboard/security-policy.yaml apps ci-dashboard ci-dashboard-flaky-read
check_policy apps/gcp/tekton/setup/dashboard-security-policy.yaml tekton-pipelines tekton

# The browser route must stay OIDC-only. A JWT provider with optional: true, or
# passThroughAuthHeader, lets a non-canonical Authorization header skip OIDC.
check_oidc_only_browser_policy() {
  local file=$1 namespace=$2 route=$3
  if ! NAMESPACE="$namespace" ROUTE="$route" yq eval -e '
    .kind == "SecurityPolicy" and
    .metadata.namespace == strenv(NAMESPACE) and
    .metadata.name == "tibuild-v2-oidc" and
    (.spec | has("jwt") | not) and
    (.spec.oidc | has("passThroughAuthHeader") | not) and
    (.spec.targetRefs | length == 1) and
    .spec.targetRefs[0].group == "gateway.networking.k8s.io" and
    .spec.targetRefs[0].kind == "HTTPRoute" and
    .spec.targetRefs[0].name == strenv(ROUTE)
  ' "$repo_root/$file" > /dev/null; then
    echo "FAIL: $file must keep the browser route OIDC-only (no JWT, no passThroughAuthHeader)" >&2
    return 1
  fi
  echo "PASS: $namespace/$route is OIDC-only"
}

check_oidc_only_browser_policy apps/gcp/tibuild/v2/security-policy.yaml tibuild v2-tibuild-v2

check_machine_policy() {
  local file=$1 route=$2
  shift 2
  if (( $# == 0 )); then
    echo "FAIL: no expected hostnames specified for $file" >&2
    return 1
  fi
  if (( $# != 2 )); then
    echo "FAIL: $file must specify both expected hostnames" >&2
    return 1
  fi
  local first_hostname=$1 second_hostname=$2
  local directory
  directory=$(dirname "$file")
  yq eval -e '.resources[] | select(. == "machine-access.yaml")' \
    "$repo_root/$directory/kustomization.yaml" > /dev/null
  if ! FIRST_HOSTNAME="$first_hostname" SECOND_HOSTNAME="$second_hostname" yq eval -e '
    select(.kind == "HTTPRoute") |
    (.spec.hostnames | length == 2) and
    .spec.hostnames[0] == strenv(FIRST_HOSTNAME) and
    .spec.hostnames[1] == strenv(SECOND_HOSTNAME)
  ' "$repo_root/$file" > /dev/null; then
    echo "FAIL: $file must serve both expected hostnames" >&2
    return 1
  fi
  # GET + Bearer must outrank the browser GET match; retain the method-less
  # Bearer fallback and an exact create POST match to outrank the browser POST.
  ROUTE="$route" yq eval -e '
    select(.kind == "HTTPRoute") |
    .metadata.name == strenv(ROUTE) and
    (.spec.rules | length == 3) and
    .spec.rules[0].matches[0].method == "GET" and
    (.spec.rules[1].matches[0] | has("method") | not) and
    ([.spec.rules[] |
      select(
        (.matches | length == 1) and
        .matches[0].path.type == "PathPrefix" and
        .matches[0].path.value == "/tibuild" and
        (.matches[0].headers | length == 1) and
        .matches[0].headers[0].name == "Authorization" and
        .matches[0].headers[0].type == "RegularExpression" and
        .matches[0].headers[0].value == "^Bearer .+$" and
        (.filters | length == 1) and
        .filters[0].type == "URLRewrite" and
        .filters[0].urlRewrite.path.type == "ReplacePrefixMatch" and
        .filters[0].urlRewrite.path.replacePrefixMatch == "/" and
        (.backendRefs | length == 1) and
        .backendRefs[0].name == "v2-tibuild-v2" and
        .backendRefs[0].port == 80
      )
    ] | length == 2)
  ' "$repo_root/$file" > /dev/null
  if ! yq eval -e '
    select(.kind == "HTTPRoute") |
    [.spec.rules[] |
      select(
        (.matches | length == 1) and
        .matches[0].method == "POST" and
        .matches[0].path.type == "Exact" and
        .matches[0].path.value == "/tibuild/api/v2/devbuilds" and
        (.matches[0].headers | length == 1) and
        .matches[0].headers[0].name == "Authorization" and
        .matches[0].headers[0].type == "RegularExpression" and
        .matches[0].headers[0].value == "^Bearer .+$" and
        (.filters | length == 1) and
        .filters[0].type == "URLRewrite" and
        .filters[0].urlRewrite.path.type == "ReplaceFullPath" and
        .filters[0].urlRewrite.path.replaceFullPath == "/api/v2/devbuilds" and
        (.backendRefs | length == 1) and
        .backendRefs[0].name == "v2-tibuild-v2" and
        .backendRefs[0].port == 80
      )
    ] | length == 1
  ' "$repo_root/$file" > /dev/null; then
    echo "FAIL: $file must match the exact DevBuild create POST with Bearer credentials on port 80" >&2
    return 1
  fi
  # The policy may cover the privileged-path route as well, so allow up to two
  # targets. Counted in bash: the yq release CI installs (v4.6.1) cannot parse
  # array construction inside this expression.
  targets=$(yq eval 'select(.kind == "SecurityPolicy") | .spec.targetRefs[].name' "$repo_root/$file" 2>/dev/null | grep -c . || true)
  if [ "${targets:-0}" -lt 1 ] || [ "${targets:-0}" -gt 2 ]; then
    echo "FAIL: $file must target one or two HTTPRoutes (found ${targets:-0})" >&2
    return 1
  fi
  if ! FIRST_HOSTNAME="$first_hostname" SECOND_HOSTNAME="$second_hostname" yq eval -e '
    select(.kind == "SecurityPolicy") |
    (.spec | has("oidc") | not) and
    .spec.jwt.optional == false and
    (.spec.jwt.providers | length == 1) and
    .spec.jwt.providers[0].issuer == "https://accounts.google.com" and
    .spec.jwt.providers[0].remoteJWKS.uri == "https://www.googleapis.com/oauth2/v3/certs" and
    (.spec.jwt.providers[0].audiences | length == 2) and
    .spec.jwt.providers[0].audiences[0] == strenv(FIRST_HOSTNAME) and
    .spec.jwt.providers[0].audiences[1] == strenv(SECOND_HOSTNAME)
  ' "$repo_root/$file" > /dev/null; then
    echo "FAIL: $file must require JWT authentication without OIDC fallback" >&2
    return 1
  fi
  echo "PASS: $route requires a verified JWT"
}

check_machine_policy apps/gcp/tibuild/v2/machine-access.yaml tibuild-v2-machine prow.tidb.net prow.pingcap.net

# Gateway JWT acceptance alone does not make a token valid at authzd. Keep its
# independent verifier on the same two machine audiences and ensure this public
# configuration is actually supplied to the deployment through GitOps.
check_authzd_machine_audiences() {
  local directory="$repo_root/apps/gcp/authzd"
  if ! yq eval -e '
    .machine.issuer == "https://accounts.google.com" and
    .machine.jwks_url == "https://www.googleapis.com/oauth2/v3/certs" and
    .machine.header == "authorization" and
    (.machine | has("audience") | not) and
    (.machine.audiences | length == 2) and
    .machine.audiences[0] == "prow.tidb.net" and
    .machine.audiences[1] == "prow.pingcap.net" and
    .browser.audience != .machine.audiences[0] and
    .browser.audience != .machine.audiences[1] and
    .browser.header != .machine.header
  ' "$directory/credential-modes.json" > /dev/null; then
    echo "FAIL: authzd must accept both TiBuild machine audiences, separately from the browser audience" >&2
    return 1
  fi
  yq eval -e '
    .configMapGenerator[] | select(.name == "authzd-credentials") |
    .files[0] == "credential-modes.json"
  ' "$directory/kustomization.yaml" > /dev/null
  yq eval -e '
    select(.kind == "Deployment") |
    [.spec.template.spec.containers[].env[] | select(.name == "AUTHZD_CREDENTIAL_MODES") |
     select(.valueFrom.configMapKeyRef.name == "authzd-credentials" and
            .valueFrom.configMapKeyRef.key == "credential-modes.json")] | length == 1
  ' "$directory/workload.yaml" > /dev/null
  echo "PASS: authzd accepts both machine audiences from reviewed GitOps configuration"
}

check_authzd_machine_audiences

# The machine (write) path must keep the external authorization check attached
# and fail closed. authzd is the unified authorization service (apps/gcp/authzd,
# decisions in OpenFGA); detaching extAuth, or flipping failOpen, silently
# reduces the write path to the JWT service-account allowlist above.
check_machine_ext_authz() {
  local file=$1
  if ! yq eval -e '
    select(.kind == "SecurityPolicy") |
    .metadata.name == "tibuild-v2-machine-jwt" and
    .spec.extAuth.failOpen == false and
    .spec.extAuth.statusOnError == 503 and
    (.spec.extAuth.grpc.backendRefs | length == 1) and
    .spec.extAuth.grpc.backendRefs[0].name == "authzd" and
    .spec.extAuth.grpc.backendRefs[0].namespace == "ee-authz" and
    (.spec.extAuth.grpc.backendRefs[0].port == 9002) and
    (.spec.extAuth.contextExtensions | length == 2) and
    .spec.extAuth.contextExtensions[0].name == "identity_mode" and
    .spec.extAuth.contextExtensions[1].name == "route_id"
  ' "$repo_root/$file" > /dev/null; then
    echo "FAIL: $file must call authzd for every machine request and fail closed (failOpen: false, statusOnError: 503)" >&2
    return 1
  fi
  echo "PASS: tibuild machine route authorizes through authzd and fails closed"
}

check_machine_ext_authz apps/gcp/tibuild/v2/machine-access.yaml

# The same browser policy preserves the OIDC session and checks creation with
# authzd. Keep the forwarded token header aligned with the dedicated verifier.
check_browser_ext_authz() {
  local policy="$repo_root/apps/gcp/tibuild/v2/security-policy.yaml"
  local credentials="$repo_root/apps/gcp/authzd/credential-modes.json"
  yq eval -e '
    .spec.oidc.forwardIDToken.header == "X-Tibuild-Id-Token" and
    .spec.extAuth.failOpen == false and
    .spec.extAuth.statusOnError == 503 and
    (.spec.extAuth.grpc.backendRefs | length == 1) and
    .spec.extAuth.grpc.backendRefs[0].name == "authzd" and
    .spec.extAuth.grpc.backendRefs[0].namespace == "ee-authz" and
    .spec.extAuth.grpc.backendRefs[0].port == 9002 and
    (.spec.extAuth.contextExtensions | length == 2) and
    .spec.extAuth.contextExtensions[0].name == "identity_mode" and
    .spec.extAuth.contextExtensions[0].value == "tibuild-browser" and
    .spec.extAuth.contextExtensions[1].name == "route_id" and
    .spec.extAuth.contextExtensions[1].value == "tibuild-v2-browser"
  ' "$policy" > /dev/null
  yq eval -e '
    [
      [ (."tibuild-browser".header == "x-tibuild-id-token"),
        (."tibuild-browser".issuer == "https://accounts.google.com"),
        (."tibuild-browser".principal_prefix == "user:google/sub/"),
        (."tibuild-browser".subject_claim == "sub"),
        (."tibuild-browser".audience != .browser.audience),
        (."tibuild-browser".audience != .machine.audiences[0]),
        (."tibuild-browser".audience != .machine.audiences[1]),
        (."tibuild-browser".audience != null)
      ] | .[] | select(. != true)
    ] | length == 0
  ' "$credentials" > /dev/null
  echo "PASS: tibuild browser route authorizes through authzd with a separate browser audience"
}

check_browser_ext_authz

# Headerless browser fallbacks must remain available to cookie clients.
yq eval -e '
  [.spec.values.httpRoute.rules[].matches[] | select(has("headers"))] | length == 0
' "$repo_root/apps/gcp/ci-dashboard/release.yaml" > /dev/null
yq eval -e '
  [.spec.values.httpRoute.rules[].matches[] | select(.method != "POST") | select(has("headers"))] | length == 0
' "$repo_root/apps/gcp/tibuild/v2/release.yaml" > /dev/null
# The Portal must stay unrouted. It is reached with a port-forward; exposing it
# again needs its own authorization model, and this check is what makes that a
# deliberate change rather than an accident.
check_portal_not_routed() {
  local stray=""
  local file
  while IFS= read -r file; do
    [ -n "$file" ] || continue
    stray="$stray ${file#"$repo_root"/}"
  done < <(grep -rl --include='*.yaml' -E '^kind: (HTTPRoute|GRPCRoute)$' \
             "$repo_root/apps/gcp/ee-portal" 2>/dev/null || true)
  if [ -n "$stray" ]; then
    echo "FAIL: ee-portal must not be exposed through the Gateway (found:$stray); add an authorization model first" >&2
    return 1
  fi
  echo "PASS: ee-portal is not routed"
}

check_portal_not_routed

# Privileged TiBuild prefixes must be carved out of the browser route. This
# drifted once already: `docs/gcp-gateway-auth.md` listed `/api/v2/tidbcloud/*`
# as covered while the HTTPRoute only carried publish/hotfix/artifact, so an
# OIDC employee could still roll component versions and sync kernel images.
check_privileged_prefixes() {
  local file=$1
  local directory
  directory=$(dirname "$file")
  yq eval -e '.resources[] | select(. == "privileged-access.yaml")' \
    "$repo_root/$directory/kustomization.yaml" > /dev/null

  local broken=""
  local prefix
  for prefix in publish hotfix artifact tidbcloud; do
    # Each prefix needs its own rule, and the rewrite has to name the prefix
    # itself: rewriting to "/" drops the api/v2/<kind> part of the path.
    if ! PREFIX="/tibuild/api/v2/$prefix" REWRITE="/api/v2/$prefix" yq eval -e '
      select(.kind == "HTTPRoute") |
      [.spec.rules[]
        | select(.matches[0].path.value == strenv(PREFIX))
        | select(.filters[0].urlRewrite.path.replacePrefixMatch == strenv(REWRITE))
      ] | length == 1
    ' "$repo_root/$file" > /dev/null; then
      broken="$broken $prefix"
    fi
  done
  if [ -n "$broken" ]; then
    echo "FAIL: $file must route these privileged prefixes to the machine policy:$broken" >&2
    return 1
  fi
  echo "PASS: privileged TiBuild prefixes are machine-only"
}

check_privileged_prefixes apps/gcp/tibuild/v2/privileged-access.yaml

# The exact DevBuild create POST is the only browser write.
check_write_methods() {
  local route_file=$1 browser_file=$2

  if ! yq eval -e '
    .spec.values.service.browserCreatePort as $browserPort |
    .spec.values.httpRoute.rules as $rules |
    [$rules[].matches[] | select(.method != "GET") | select(.method != "HEAD") | select(.method != "OPTIONS")] as $writes |
    [
      [
        (($writes | length) == 1),
        ($writes[0].method == "POST"),
        ($writes[0].path.type == "Exact"),
        ($writes[0].path.value == "/tibuild/api/v2/devbuilds"),
        (($writes[0] | has("headers")) == false),
        ($browserPort == 8081),
        (([$rules[] | select(.backendPort == $browserPort)] | length) == 1),
        (([$rules[] | select(.matches[0].method == "POST") | select(.backendPort == $browserPort)] | length) == 1),
        (([$rules[] | select(.matches[0].method != "POST") | select(.backendPort != null and .backendPort != 80)] | length) == 0),
        (([$rules[] | select((.matches[0].method == "POST") and ((.matches | length) == 1))
          | .filters[] | select(.type == "URLRewrite")
          | .urlRewrite.path | select((.type == "ReplaceFullPath") and (.replaceFullPath == "/api/v2/devbuilds"))
        ] | length) == 1)
      ] | .[] | select(. != true)
    ] | length == 0
  ' "$repo_root/$browser_file" > /dev/null; then
    echo "FAIL: $browser_file must route only the exact DevBuild create to the dedicated port, without a header match" >&2
    return 1
  fi

  local missing=""
  local method
  for method in POST PUT PATCH DELETE; do
    if ! METHOD="$method" yq eval -e '
      select(.kind == "HTTPRoute") |
      [ .spec.rules[]
        | select(.filters[0].urlRewrite.path.replacePrefixMatch == "/")
        | .matches[]
        | select(.method == strenv(METHOD) and .path.value == "/tibuild")
      ] | length == 1
    ' "$repo_root/$route_file" > /dev/null; then
      missing="$missing $method"
    fi
  done
  if [ -n "$missing" ]; then
    echo "FAIL: $route_file must serve these mutating methods on /tibuild:$missing" >&2
    return 1
  fi
  echo "PASS: only DevBuild creation uses browser OIDC; machine writes remain protected"
}

check_write_methods apps/gcp/tibuild/v2/privileged-access.yaml apps/gcp/tibuild/v2/release.yaml

# A client must not be able to assert an identity the Gateway did not verify.
# The browser route installs no claimToHeaders, so stripping `X-User-*` there is
# lossless; the service records them for audit and refuses to use them as a
# principal. Machine routes are deliberately excluded: `claimToHeaders` writes
# the verified claims, and a route-level remove runs after that filter, so
# stripping there would delete the values Envoy itself vouched for.
check_browser_strips_identity_headers() {
  local file=$1 expected="X-User-Id,X-User-Email,X-User-Name"
  local rules stripped
  rules=$(yq eval '.spec.values.httpRoute.rules | length' "$repo_root/$file")
  stripped=$(yq eval '
    .spec.values.httpRoute.rules[].filters[]
    | select(.type == "RequestHeaderModifier")
    | .requestHeaderModifier.remove | join(",")
  ' "$repo_root/$file" 2>/dev/null || true)
  if [ -z "$stripped" ] || [ "$(printf '%s\n' "$stripped" | grep -c .)" -ne "$rules" ]; then
    echo "FAIL: every browser rule in $file must carry one RequestHeaderModifier that strips the identity headers (rules=$rules, strippers=$(printf '%s\n' "$stripped" | grep -c .))" >&2
    return 1
  fi
  if [ "$(printf '%s\n' "$stripped" | grep -cvxF "$expected")" -ne 0 ]; then
    echo "FAIL: $file must remove exactly X-User-Id, X-User-Email and X-User-Name on every browser rule" >&2
    return 1
  fi
  echo "PASS: browser route strips client-supplied X-User-* headers"
}

check_browser_strips_identity_headers apps/gcp/tibuild/v2/release.yaml

# tibuild cannot authenticate its callers, so the Gateway has to be the only way
# in. Without this policy any Pod in the cluster reaches the ClusterIP and skips
# every SecurityPolicy above — the authentication finding this closes.
# The admitted namespaces are reviewed: infra is the Envoy data plane, tibuild
# is the release itself, chatops-lark proxies through the in-cluster Service
# (creating devbuilds and hotfix tags), and ee-cd runs the Tekton delivery
# tasks that present a service-account token and therefore cannot use the
# Gateway. ee-portal was removed on 2026-12-02 with its deployment; adding a
# namespace here needs a reason it cannot use the Gateway.
check_tibuild_service_isolation() {
  local directory=apps/gcp/tibuild/v2
  local file=$directory/networkpolicy.yaml
  if ! yq eval -e '.resources[] | select(. == "networkpolicy.yaml")' \
      "$repo_root/$directory/kustomization.yaml" > /dev/null; then
    echo "FAIL: $directory/kustomization.yaml must ship networkpolicy.yaml" >&2
    return 1
  fi
  # The yq release CI installs (v4.6.1) has neither sort nor contains for
  # arrays, so compare the joined list. Order is part of the expectation.
  if ! yq eval -e '
    select(.kind == "NetworkPolicy") |
    .metadata.namespace == "tibuild" and
    .spec.podSelector.matchLabels."app.kubernetes.io/name" == "tibuild-v2" and
    .spec.podSelector.matchLabels."app.kubernetes.io/instance" == "v2" and
    (.spec.policyTypes | length == 1) and
    .spec.policyTypes[0] == "Ingress" and
    (.spec.ingress | length == 2) and
    ([ .spec.ingress[0].from[]
       | .namespaceSelector.matchLabels."kubernetes.io/metadata.name" ] | join(",")
     == "infra,tibuild,chatops-lark,ee-cd") and
    (.spec.ingress[0].ports | length == 1) and
    .spec.ingress[0].ports[0].port == 80 and
    (.spec.ingress[0].ports[0].endPort == null) and
    (.spec.ingress[1].ports | length == 1) and
    .spec.ingress[1].ports[0].port == 8081 and
    .spec.ingress[1].ports[0].protocol == "TCP" and
    (.spec.ingress[1].ports[0].endPort == null) and
    (.spec.ingress[1].from | length == 1) and
    .spec.ingress[1].from[0].namespaceSelector.matchLabels."kubernetes.io/metadata.name" == "infra" and
    .spec.ingress[1].from[0].podSelector.matchLabels."app.kubernetes.io/name" == "envoy" and
    .spec.ingress[1].from[0].podSelector.matchLabels."gateway.envoyproxy.io/owning-gateway-name" == "eg-internal"
  ' "$repo_root/$file" > /dev/null; then
    echo "FAIL: $file must isolate browser create port 8081 from the general API port 80" >&2
    return 1
  fi
  echo "PASS: only eg-internal Envoy Pods can reach the browser create port"
}

check_tibuild_service_isolation
