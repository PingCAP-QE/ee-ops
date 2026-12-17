#!/usr/bin/env bash
# Verify the effective GCP pilot, including routes declared outside this directory.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
kustomize build apps/gcp | yq eval -j -I=0 -N '
  select(.kind == "HTTPRoute" or .kind == "GRPCRoute" or
         .kind == "SecurityPolicy" or .kind == "ReferenceGrant" or .kind == "ExternalSecret")
' - | jq -se '
  def require($ok; $message): if $ok then . else error($message) end;
  def one($kind; $ns; $name):
    map(select(.kind == $kind and .metadata.namespace == $ns and .metadata.name == $name))
    | require(length == 1; "expected one \($kind) \($ns)/\($name)") | .[0].spec;
  one("HTTPRoute"; "apps"; "ee-portal") as $route |
  one("SecurityPolicy"; "apps"; "ee-portal-oidc") as $policy |
  one("ReferenceGrant"; "ee-portal"; "ee-portal") as $grant |
  one("ExternalSecret"; "apps"; "ee-portal-oidc") as $secret |
  require([.[] | select(.kind=="HTTPRoute" or .kind=="GRPCRoute") |
    select(.metadata.namespace=="ee-portal" or
      any(.spec.rules[].backendRefs[]?; .name=="ee-portal") or
      any(.spec.rules[].matches[]?; (.path.value // "") | test("^/(ee|web)(/|$)")))]
    | length==1; "unexpected Portal route, alias or direct backend") |
  require($route.hostnames == ["prow.pingcap.net"] and
    $route.parentRefs == [{kind:"Gateway", name:"eg-internal", namespace:"infra"}] and
    ($route.rules|length)==1 and
    $route.rules[0].matches == [{method:"GET",path:{type:"Exact",value:"/web/oauth2/callback"}},
      {method:"HEAD",path:{type:"Exact",value:"/web"}}] and
    $route.rules[0].backendRefs == [{name:"ee-portal", namespace:"ee-portal", port:8080}] and
    $route.rules[0].filters == [{type:"RequestHeaderModifier", requestHeaderModifier:{
      remove:["Authorization","Cookie","X-EE-Portal-ID-Token","X-Authzd-Id-Token","X-User-Id","X-User-Email","X-User-Name"]}}];
    "only HEAD /web and the exact callback are allowed before launch") |
  require($grant == {
    from:[{group:"gateway.networking.k8s.io",kind:"HTTPRoute",namespace:"apps"}],
    to:[{group:"",kind:"Service",name:"ee-portal"}]} and
    $secret.secretStoreRef == {name:"ee-gcp-sm",kind:"ClusterSecretStore"} and
    $secret.target == {name:"ee-portal-oidc",creationPolicy:"Owner"} and
    $secret.dataFrom == [{extract:{key:"google-oauth2-client-ee-apps"}}];
    "invalid Portal service grant or OAuth secret source") |
  require($policy.targetRefs == [{group:"gateway.networking.k8s.io",kind:"HTTPRoute",name:"ee-portal"}] and
    $policy.csrf == {} and
    $policy.oidc == {
      provider:{issuer:"https://accounts.google.com"},
      clientIDRef:{name:"ee-portal-oidc"},clientSecret:{name:"ee-portal-oidc"},
      forwardIDToken:{header:"X-EE-Portal-ID-Token"},
      redirectURL:"https://prow.pingcap.net/web/oauth2/callback", logoutPath:"/web/logout",
      scopes:["openid","email","profile"]}; "pilot requires Google login and CSRF on the whole route") |
  require($policy.jwt == {optional:false, providers:[{
    name:"google-portal",issuer:"https://accounts.google.com",
    remoteJWKS:{uri:"https://www.googleapis.com/oauth2/v3/certs"},
    audiences:["890604261603-al13mf4uv3g891tctf31pebp5ohavifk.apps.googleusercontent.com"],
    extractFrom:{headers:[{name:"X-EE-Portal-ID-Token"}]}}]} and
    $policy.authorization == {defaultAction:"Deny",rules:[{
      name:"portal-pilot",action:"Allow",principal:{jwt:{provider:"google-portal",claims:[
        {name:"hd",values:["pingcap.com"]},{name:"email",values:["wuhui.zuo@pingcap.com"]}]}}}]};
    "pilot requires a verified ID token and only the approved Google account") | true
' >/dev/null
echo "PASS: EE Portal preflight has no application GET and requires the reviewed Google account"
