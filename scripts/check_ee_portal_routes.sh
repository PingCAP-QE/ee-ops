#!/usr/bin/env bash
# Verify the effective GCP Portal, including routes declared outside this directory.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
for path in apps/gcp/ee-portal/{modules,generated,kustomizeconfig.yaml}; do
  if [[ -e "$path" ]]; then
    echo "retired Portal registry path: $path" >&2
    exit 1
  fi
done
kustomize build apps/gcp | yq eval -j -I=0 -N '
  select(.kind == "HTTPRoute" or .kind == "GRPCRoute" or
         .kind == "SecurityPolicy" or .kind == "ReferenceGrant" or .kind == "ExternalSecret" or
         (.metadata.namespace == "ee-portal" and .kind == "HelmRelease"))
' - | jq -se --slurpfile registry apps/gcp/authzd/registry/registry-v1.json '
  def require($ok; $message): if $ok then . else error($message) end;
  def one($kind; $ns; $name):
    map(select(.kind == $kind and .metadata.namespace == $ns and .metadata.name == $name))
    | require(length == 1; "expected one \($kind) \($ns)/\($name)") | .[0].spec;
  one("HelmRelease"; "ee-portal"; "ee-portal") as $release |
  require(($release.values | has("registry") | not) and
    (($release.valuesFrom // []) | length == 0);
    "static Portal must use explicit values without a registry") |
  one("HTTPRoute"; "apps"; "ee-portal") as $route |
  one("SecurityPolicy"; "apps"; "ee-portal-oidc") as $policy |
  one("HTTPRoute"; "apps"; "gsa-advisory-forks") as $gsaRoute |
  one("SecurityPolicy"; "apps"; "gsa-advisory-forks") as $gsaPolicy |
  one("ReferenceGrant"; "ee-portal"; "ee-portal") as $grant |
  one("ExternalSecret"; "apps"; "ee-portal-oidc") as $secret |
  require([.[] | select(.kind=="HTTPRoute" or .kind=="GRPCRoute") |
    select(.metadata.namespace=="ee-portal" or
      any(.spec.rules[].backendRefs[]?; .name=="ee-portal") or
      any(.spec.rules[].matches[]?; (.path.value // "") | test("^/(ee|web)(/|$)")))]
    | length==1; "unexpected Portal route, alias or direct backend") |
  require([.[] | select(.kind=="HTTPRoute" or .kind=="GRPCRoute") |
    select(any(.spec.rules[].backendRefs[]?; .name=="gsa-catalog")) |
    {kind, namespace:.metadata.namespace, name:.metadata.name}] ==
    [{kind:"HTTPRoute", namespace:"apps", name:"gsa-advisory-forks"}];
    "GSA catalog must have exactly one Gateway route") |
  require($route.hostnames == ["prow.pingcap.net"] and
    $route.parentRefs == [{kind:"Gateway", name:"eg-internal", namespace:"infra"}] and
    ($route.rules|length)==1 and
    $route.rules[0].matches == (["GET","HEAD"] | map({method:.,path:{type:"PathPrefix",value:"/web"}})) and
    $route.rules[0].backendRefs == [{name:"ee-portal", namespace:"ee-portal", port:8080}] and
    $route.rules[0].filters == [{type:"RequestHeaderModifier", requestHeaderModifier:{
      remove:["Authorization","Cookie","X-EE-Portal-ID-Token","X-Authzd-Id-Token","X-User-Id","X-User-Email","X-User-Name"]}},
      {type:"ResponseHeaderModifier",responseHeaderModifier:{remove:["Set-Cookie"]}}];
    "Portal must serve only the static GET/HEAD route") |
  require($grant == {
    from:[{group:"gateway.networking.k8s.io",kind:"HTTPRoute",namespace:"apps"}],
    to:[{group:"",kind:"Service",name:"ee-portal"}]} and
    $secret.secretStoreRef == {name:"ee-gcp-sm-apps",kind:"ClusterSecretStore"} and
    $secret.target == {name:"ee-portal-oidc",creationPolicy:"Owner"} and
    $secret.dataFrom == [{extract:{key:"google-oauth2-client-ee-apps"}}];
    "invalid Portal service grant or OAuth secret source") |
  require($policy.targetRefs == [{group:"gateway.networking.k8s.io",kind:"HTTPRoute",name:"ee-portal"}] and
    $policy.csrf == {} and
    $policy.oidc == {
      cookieNames:{suffix:"ee-apps-v1"},
      provider:{issuer:"https://accounts.google.com"},
      clientIDRef:{name:"ee-portal-oidc"},clientSecret:{name:"ee-portal-oidc"},
      forwardIDToken:{header:"X-EE-Portal-ID-Token"},
      redirectURL:"https://prow.pingcap.net/web/oauth2/callback", logoutPath:"/web/logout",
      scopes:["openid","email","profile"]}; "Portal requires Google login and CSRF on the whole route") |
  require($policy.jwt == {optional:false, providers:[{
    name:"google-portal",issuer:"https://accounts.google.com",
    remoteJWKS:{uri:"https://www.googleapis.com/oauth2/v3/certs"},
    audiences:["890604261603-al13mf4uv3g891tctf31pebp5ohavifk.apps.googleusercontent.com"],
    extractFrom:{headers:[{name:"X-EE-Portal-ID-Token"}]}}]} and
    $policy.authorization == {defaultAction:"Deny",rules:[{
      name:"portal-workspace",action:"Allow",principal:{jwt:{provider:"google-portal",claims:[
        {name:"hd",values:["pingcap.com"]}]}}}]};
    "Portal requires the verified pingcap.com Google Workspace claim") |
  require($gsaRoute.hostnames == $route.hostnames and $gsaRoute.parentRefs == $route.parentRefs and
    ($gsaRoute.rules|length)==1 and
    $gsaRoute.rules[0].matches == [{method:"GET",path:{type:"PathPrefix",value:"/gsa/api/v1/upstreams"}}] and
    $gsaRoute.rules[0].backendRefs == [{name:"gsa-catalog",namespace:"tibuild",port:8444}] and
    $gsaRoute.rules[0].filters == [
      {type:"URLRewrite",urlRewrite:{path:{type:"ReplacePrefixMatch",replacePrefixMatch:"/v1/upstreams"}}},
      {type:"RequestHeaderModifier",requestHeaderModifier:{
        remove:["Authorization","Cookie","X-Authzd-Id-Token","X-EE-Portal-ID-Token","X-User-Id","X-User-Email","X-User-Name"]}},
      {type:"ResponseHeaderModifier",responseHeaderModifier:{remove:["Set-Cookie"]}}];
    "GSA catalog must rewrite GET to its isolated backend and strip credentials") |
  require($gsaPolicy.targetRefs == [{group:"gateway.networking.k8s.io",kind:"HTTPRoute",name:"gsa-advisory-forks"}] and
    $gsaPolicy.oidc == ($policy.oidc + {forwardIDToken:{header:"X-Authzd-Id-Token"}}) and
    $gsaPolicy.extAuth == {
      headersToExtAuth:["x-authzd-id-token","x-request-id"],failOpen:false,timeout:"2s",statusOnError:503,
      contextExtensions:[{name:"identity_mode",value:"browser"},{name:"route_id",value:"gsa-advisory-forks"}],
      grpc:{backendRefs:[{group:"gateway.envoyproxy.io",kind:"Backend",name:"authzd-mtls",namespace:"ee-authz"}]}};
    "GSA catalog requires Portal OIDC and fail-closed authzd over mTLS") |
  require([$registry[0].routes[] | select(.route=="gsa-advisory-forks")] == [{
      id:"gsa-advisory-forks-read",host:"prow.pingcap.net",route:"gsa-advisory-forks",method:"GET",
      path:"/gsa/api/v1/upstreams/{upstream}/advisory-forks",priority:100,mode:"enforce",
      checks:[{object_from:"capability",id_from:"path.upstream",principal_source:"google_workspace_email",relation:"read"}]}];
    "GSA registry must authorize only the advisory fork GET for the requested upstream") | true
' >/dev/null
echo "PASS: EE Portal restricts static pages and protects the GSA catalog route with authzd"
