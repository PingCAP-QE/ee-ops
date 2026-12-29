#!/usr/bin/env bash
# Policy-contract guard. Every statically declared non-Prod2 HTTPRoute must be
# attached to a SecurityPolicy. There is no exception register: an unprotected route
# is a failure.
set -euo pipefail
repo_root=${AUTHZ_REPO_ROOT:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}
yq_bin=${YQ_BIN:-yq}
coverage="$repo_root/scripts/check_authz_policy_coverage.sh"
tmp=$(mktemp)
trap 'rm -f "$tmp"' EXIT

for tool in "$yq_bin" jq; do
  if ! command -v "$tool" >/dev/null 2>&1; then
    echo "FAIL: required tool '$tool' is not installed" >&2
    exit 2
  fi
done

roots=("$repo_root/apps/gcp" "$repo_root/apps/tencentcloud" \
       "$repo_root/infrastructure/gcp" "$repo_root/infrastructure/tencentcloud")
policy_count=0
while IFS= read -r -d '' file; do
  while IFS= read -r policy; do
    [[ -n "$policy" ]] || continue
    policy_count=$((policy_count + 1))
    if ! jq -e --arg source "${file#"$repo_root/"}" '
      def nonempty_string: type == "string" and length > 0;
      def valid_oidc:
        (.spec.oidc.provider.issuer? | nonempty_string) and
        (.spec.oidc.clientIDRef.name? | nonempty_string);
      def valid_jwt:
        (.spec.jwt.providers? | type == "array" and length > 0) and
        all(.spec.jwt.providers[];
          (.issuer? | nonempty_string) and
          (.remoteJWKS.uri? | nonempty_string) and
          (.audiences? | type == "array" and length > 0 and all(.[]; nonempty_string))
        );
      def valid_authorization:
        (.spec.authorization.defaultAction? == "Allow" or .spec.authorization.defaultAction? == "Deny") and
        (.spec.authorization.rules? | type == "array" and length > 0) and
        all(.spec.authorization.rules[]; .action == "Allow" or .action == "Deny");
      # An extAuth-only policy delegates both authentication and authorization to
      # authzd. It is a contract when it fails closed, has a backend, and names
      # the identity mode the backend should use.
      def valid_extauth:
        (.spec.extAuth.failOpen? == false) and
        (.spec.extAuth.grpc.backendRefs? | type == "array" and length > 0) and
        ([.spec.extAuth.contextExtensions[]? | select(.name == "identity_mode")] | length > 0);
      # The approval service verifies ownership, roles and CSRF itself.
      # Keep this exception tied to exactly one file, policy and route.
      def approval_service:
        $source == "apps/gcp/dl-approval/app/security-policy.yaml" and
        .metadata.name == "dl-approval-oidc" and
        (.spec | has("targetRef") or has("targetSelectors") | not) and
        .spec.targetRefs == [{group:"gateway.networking.k8s.io",kind:"HTTPRoute",name:"dl-approval-grants"}] and
        .spec.oidc.forwardIDToken.header == "X-Approval-Id-Token";
      def browser_grant:
        valid_jwt and valid_authorization and .spec.authorization.defaultAction == "Deny" and
        .spec.jwt.optional == false and .spec.jwt.failOpen != true and
        all(.spec.authorization.rules[] | select(.action == "Allow");
          (.principal.jwt.claims | type == "array" and length > 0));
      def browser_extauth:
        valid_extauth and
        .spec.extAuth.grpc.backendRefs == [{
          group:"gateway.envoyproxy.io",kind:"Backend",name:"authzd-mtls",namespace:"ee-authz"
        }] and
        any(.spec.extAuth.contextExtensions[]; .name == "identity_mode" and .value == "browser") and
        any(.spec.extAuth.contextExtensions[]; .name == "route_id" and (.value | nonempty_string));
      def valid_browser_policy:
        valid_oidc and (.spec.oidc | has("passThroughAuthHeader") | not) and
        (browser_grant or browser_extauth or approval_service);
      if (.spec | has("oidc")) then
        valid_browser_policy
      else
        valid_jwt or valid_authorization or valid_extauth
      end
    ' <<<"$policy" >/dev/null; then
      name=$(jq -r '.metadata.name // "<unnamed>"' <<<"$policy")
      echo "FAIL: SecurityPolicy $file ($name) has no structurally valid OIDC, JWT, or authorization contract" >&2
      exit 1
    fi
  done < <("$yq_bin" eval-all -j -I 0 -N 'select(.kind == "SecurityPolicy")' "$file" 2>/dev/null | jq -c '.')
done < <(find "${roots[@]}" -type f \( -name '*.yaml' -o -name '*.yml' \) -print0)
if (( policy_count == 0 )); then
  echo "FAIL: no SecurityPolicy contracts found in non-Prod2 manifests" >&2
  exit 1
fi
echo "PASS: $policy_count static SecurityPolicy resources have explicit authn/authz fields"

if "$coverage" >"$tmp" 2>&1; then
	cat "$tmp"
  exit 0
fi

cat "$tmp"
echo "FAIL: route-policy gaps remain; attach a SecurityPolicy to each route" >&2
exit 1
