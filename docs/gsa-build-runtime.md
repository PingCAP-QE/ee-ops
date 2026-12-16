# GSA build runtime preparation

Reuse the existing GCP `prow` cluster and `ee-cd`/`tibuild` namespaces. Runtime
configuration maps scenes to GAR; GitHub credentials use the existing token
broker as the single client entry point.

- No source PAT Secret is created in `ee-cd` or in GitHub token broker. The
  existing source credential stays mounted only in GSA broker's trusted context.
- Checkout reuses the existing `github-bot` ServiceAccount and its default
  Kubernetes token mount to authenticate to GitHub token broker. Its legacy
  PAT/SSH Secret associations were removed in ee-ops#3122. No dedicated GSA
  ServiceAccount or custom checkout token projection is needed.
- GitHub token broker first uses its existing App installation lookup. Only
  `ErrNoInstallation` reaches the configured GSA broker URL. For eligible reads
  denied by App policy, it checks installation coverage without issuing an App
  token. App-covered repositories remain subject to App policy; GitHub errors
  and token-mint failures never delegate. Disabled delegation fails closed.
- GSA broker serves an internal TLS endpoint, independently TokenReviews relay
  and original caller proofs, and checks its registration/ledger plus live
  GitHub identity, advisory and fork access. It returns only the source PAT;
  management and invitation credentials never leave the service.
- GSA credentials are identified as `source=gsa`, carry no fake token expiry,
  and are not cached by either broker or the updated git helper. CI pins the published helper with this no-cache behavior.
- `tibuild-build-scenarios` is the sole dev/hotfix/gsa-to-GAR mapping. Triggers
  receive it through Flux substitution and pass the resolved registry through
  the existing Pipeline input. Tibuild sends only its scene, source repository
  and fixed SHA through the signed synthetic event; it sends no registry override.

The internal certificate uses the existing `internal-ca`; GitHub token broker
mounts the existing `github-token-broker-ca` trust bundle. TokenReview permission
is limited to the GSA service identity. This adds no dedicated namespace or
candidate-code isolation boundary. Source PAT permissions/lifetime remain those
of the original bot token; request approval is not GitHub token narrowing.

TokenReview is a cluster-scoped API. Its role grants only `create tokenreviews`
and is bound only to `tibuild/gsa-onboarding`; a namespaced Role cannot grant
this access. Adding `resourceNames` would prevent top-level creation rather than
limit the identities being reviewed; see the
[Kubernetes RBAC documentation](https://kubernetes.io/docs/reference/access-authn-authz/rbac/#referring-to-resources).
The projected API identity requests a 600-second expiration. Kubelet rotates the
file, which the published reviewer reads again for every Kubernetes API request.

## Rollout prerequisites

The GCP GitHub token broker uses chart `0.2.6` and the published ee-apps#1117
image pinned in `apps/gcp/github-token-broker/release.yaml`. The existing replicas
already understand `gsa.repository_patterns`; the new image adds independent
GSA authorization when an eligible request has no App-policy grant. Preserve
legacy exact-fork App-policy entries until every new replica is Ready.

The GSA endpoint and existing CA bundle are unchanged. Configure this stable
route once:

```yaml
gsa:
  repositoryPatterns:
    - "*/*"
```

This is permission to consult GSA after an installation lookup miss, not an App
grant or an advisory approval. No repository naming convention or per-advisory
route update is required. GSA authenticates both relay and original caller and
checks the exact approved registration, expiry, fresh readiness and live access
on every request. Only single-repository `contents: read` requests can delegate.
App-covered repositories still require App policy; other GitHub errors and App
token issuance failures never delegate. TencentCloud delegation is unchanged.

The independent GSA worker remains pinned to its existing ee-apps#1101 digest.
Tibuild's API/worker were upgraded through
[ee-ops#3126](https://github.com/PingCAP-QE/ee-ops/pull/3126); chatops and the CI
helper also carry the no-cache client behavior. Recheck actual deployment health,
the exact registered fork's access and the private policy before activating or
re-enabling delegation. Resource readiness alone is insufficient.

To disable delegation, clear `gsa.repositoryPatterns` or `gsa.url` in the GCP HelmRelease and reconcile it.
Verify the runtime config has an empty route or URL and normal App requests
still succeed. Keep registrations and the persistent ledger intact;
do not remove existing caller/App grants when reverting an added fork grant.
URL activation does not itself create builds or publish artifacts.

After the new broker rollout, reread the latest private
`github-token-broker-policy` Secret Manager version. Remove only duplicate exact
registered-fork `contents: read` grants for `ee-cd/github-bot` and
`tibuild/v2-tibuild-v2`, preserving every unrelated caller, App grant and unknown
field. If a grant includes unrelated repositories, retain those names. Check
that the source version has not changed before publishing one new version,
force the existing ExternalSecret refresh and verify the projected policy.

GSA's separate caller policy already allows those two service identities and
trusts only `github-token-broker/github-token-broker` as relay. New advisory
onboarding changes only GSA registrations; neither general-broker App policy nor
its deployment-level route needs a per-advisory edit. Never store a source PAT
in the general broker. Verify App issuance and registered/unregistered GSA
success/denial after removing duplicates; no product build is required.

An image rollback to a version that requires duplicate App grants must restore
only the removed grants into the latest private policy before rolling back the
image. Preserve concurrent unrelated policy changes; do not replace the whole
policy with an old snapshot.

Deploy GSA TLS/API/RBAC and verify access denials. A legacy ledger must complete
a successful reconciliation to bind readiness to the current source-token
fingerprint; token rotation must also pass that check before issuance resumes.
Keep the credential listener reconciliation interval at most one minute.
The Deployment's `/healthz` readiness probe checks listener availability only;
it does not prove a registration is eligible for credentials. Validate the
restricted ledger and protected credential requests before activation. An idle
service or an expired registration must not take the shared endpoint away from
other callers; request-level readiness and fingerprint checks remain mandatory.

The release dependency fix is tracked in
[ee-apps#1103](https://github.com/PingCAP-QE/ee-apps/pull/1103), which rebuilds
consumer images when the shared client changes. Before enabling the token broker GSA URL, deploy the updated HTTP client
consumers (including tibuild and chatops) as well as the new helper. Older HTTP
clients can cache a GSA PAT and do not honor the terminal `gsa_unavailable` error
marker. Their new image pins are an activation prerequisite, in addition to
the two broker images and helper release. Then enable the updated token
broker with its GSA URL and CA. Deploy the updated CI helper/checkout and simulated-event
receiver before enabling tibuild GSA requests. Recheck private GAR IAM and authenticated dashboard/API/log
reads before submitting a fresh fixed-SHA canary. Resource creation does not
trigger a build. Tibuild uses its existing create/rerun API and HMAC-signed pull-request event
sender after the receiver/runtime changes reconcile; the web form stays dev.
The retired operator-generated PipelineRun plan is not the submission path.

## Listener and denial checks

After the new API is deployed, open this local-only port forward in one terminal:

```bash
set -euo pipefail
: "${CONTEXT:?Set CONTEXT to the approved GCP kubeconfig context}"
kubectl --context "$CONTEXT" -n tibuild port-forward \
  --address 127.0.0.1 service/gsa-onboarding 18443:8443
```

In another terminal, verify the actual certificate hostname with the public CA
bundle. These requests contain no identity tokens or repository identifiers and
discard response bodies:

```bash
set -euo pipefail
: "${CONTEXT:?Set CONTEXT to the same GCP kubeconfig context}"
gsa_check_dir=$(mktemp -d)
trap 'rm -rf "$gsa_check_dir"' EXIT
kubectl --context "$CONTEXT" -n github-token-broker get configmap github-token-broker-ca \
  -o jsonpath='{.data.ca\.crt}' > "$gsa_check_dir/ca.crt"
gsa_origin=https://gsa-onboarding.tibuild.svc:18443
gsa_curl=(curl --silent --show-error --max-time 10 --noproxy '*' \
  --cacert "$gsa_check_dir/ca.crt" \
  --resolve gsa-onboarding.tibuild.svc:18443:127.0.0.1 \
  --output /dev/null --write-out '%{http_code}')
test "$("${gsa_curl[@]}" "$gsa_origin/healthz")" = 200
test "$("${gsa_curl[@]}" --request POST --header 'Content-Type: application/json' \
  --data '{}' "$gsa_origin/v1/source-credential")" = 401
echo 'TLS listener and unauthenticated denial passed'
```

Stop the port forward after verification. These checks establish listener TLS
and rejection of missing relay authentication. They do not establish eligibility
for any registration. Missing/expired registrations, unauthorized caller proofs,
stale ledgers, revocation and source-token rotation are covered in the published
[credential API tests](https://github.com/PingCAP-QE/ee-apps/blob/78724cc78a904861e17ca45b446ad541ea1f624a/gsa-broker/internal/credentials/handler_test.go).
The activation canary must additionally exercise the protected path and record
only sanitized status/audit evidence; never print returned credentials.

GSA submission accepts only `pull/<positive PR number>`. Only the existing PR
listener group admits GSA; branch push and tag create remain ordinary
dev/hotfix routes. Reruns preserve the PR record and its original SHA.
