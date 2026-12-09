# CI Dashboard machine API keys

> **PREPARE ONLY — DO NOT MERGE OR APPLY this configuration yet.** The current
> `release.yaml` image is deliberately unchanged and is not asserted to support
> API keys. No real key or client-config Secret has been created. Registration
> and the required environment reference are prepared together for review, not
> an atomic or authorized rollout. Before activation, publish and verify the
> supporting backend image, create/sync the actual hash config, and complete the
> staged gates below. Static CI does not establish any of those prerequisites.

HTTPRoute's `spec.rules.maxItems` is 16. The same 17 approved Exact GET
rewrites therefore use two routes (8 direct APIs + 9 page reads), preserving
all hostname/Gateway/backend/auth/rewrite semantics. This is a CRD compatibility
adjustment, not additional permissions.

## Source and readers

The API owner issues one credential for the initial client `flaky`. Generate
32 CSPRNG bytes, encoded as 43-character unpadded base64url, **only before an
approved deployment**. Agree an owner and UTC expiry before issuing it; there
is no permanent-key default. Store the raw key in the caller's approved Secret
Manager with caller-specific read IAM. Do not put it in Git, this runbook,
chat, issue text, command output/history, gateway config or Dashboard Pods.

Dashboard holds only SHA-256 hashes of the raw strings, UTC expiries and exact
permissions. GCP Secret Manager `ci-dashboard-api-clients` contains a JSON
object with a `clients.json` field whose **string value** is the serialized
client array. This dedicated JSON object has only that field.
`api-clients-secret.yaml` extracts the object (preserving the literal dotted key) through
`ClusterSecretStore/ee-gcp-sm` to `apps/ci-dashboard-api-clients`, key
`clients.json`. The required, non-optional `CI_DASHBOARD_API_CLIENTS_JSON`
`secretKeyRef` is app-only; jobs/workers do not receive it. OAuth and DB Secrets
are separate and unchanged. The client array contract is:

```text
[{"client_id":"flaky","allowed_paths":[<all 17 literal internal paths below>],
  "keys":[{"sha256":<64 lowercase hex characters>,"expires_at":<RFC3339 UTC ending Z>}]}]
```

This is a schema illustration, **not a deployable value**. Usually one key per
client, at most two during rotation; unique client IDs/hashes, no unknown fields,
no prefixes/templates or extra paths. `[]` revokes all machine clients. The
backend rejects malformed config (503 for key requests) without weakening Google
login or changing shared readiness. Missing required Secret/key prevents new
Pods starting, even though malformed *present* config is isolated to key requests.

The existing store has broad access; the [ESO inventory](../external-secrets-scope.md)
is **not** proof of per-caller raw-key IAM isolation. Keep caller raw-key Secrets
out of this broad store's accessible scope unless separately reviewed. No raw
key is needed by Dashboard or ESO for this feature.

## Exact authorization and routing

The sole machine hostname is `prow.tidb.net`. `ci-dashboard-machine-api` serves
the 8 direct APIs; `ci-dashboard-machine-flaky-pages` serves the 9 page reads.
Both use `eg-internal` and only Exact GET matches; `/dashboard-api/v1/...`
rewrites to the matching `/api/v1/...` while preserving query parameters. Both
serve the same `ci-dashboard:80` business handlers. No OIDC/CSRF policy, auth-header
pass-through, header-based routing, prefix fallback or automatic retry is added.
Each route's `authz.pingcap.net/exempt` annotation declares **backend independent
per-client authentication and exact GET authorization**, not anonymous access.
The [gateway matrix](../gcp-gateway-auth.md) records this narrow exception.

Approved internal paths for `flaky` (17 literal paths, not brace syntax in config):

```text
/api/v1/flaky/trend
/api/v1/flaky/composition
/api/v1/flaky/distinct-case-counts
/api/v1/flaky/case-flow-v2
/api/v1/flaky/issue-weekly-rates
/api/v1/flaky/top-cases
/api/v1/flaky/top-jobs
/api/v1/flaky/period-comparison
/api/v1/pages/flaky
/api/v1/pages/flaky/distinct_flaky_case_counts
/api/v1/pages/flaky/issue_sections
/api/v1/pages/flaky/issue_case_rates
/api/v1/pages/flaky/chart_sections
/api/v1/pages/flaky/top_jobs
/api/v1/pages/flaky/failure_category_share
/api/v1/pages/flaky/failure_category_trend
/api/v1/pages/flaky/period_comparison
```

No filters/status/cost/utilization/static/docs/UI-shell/write permissions are
implied. Complete endpoint access is **not repo/team row-level isolation**:
all original supported query parameters and returned data are available to the
client. Resource Utilization's Google-email checks remain unchanged.

Send the raw key only in `X-CI-Dashboard-API-Key` from a server-side caller, not
query/Cookie/Authorization/browser storage. Backend verification also protects
direct Service/Pod calls. Invalid/present keys never fall back to Google identity;
keys do not manufacture employee email. No/invalid/expired credentials reject
before business work; valid keys outside exact GET permissions reject too.
Key-branch responses, including failures, must be `Cache-Control: private, no-store`.
Paths/methods outside the machine route need not return a particular public
status: they may follow another route. Existing browser routes still require
Google OIDC and CSRF even if a client sends this key there.

## Predeployment gates and staged activation

Merging this prepared bundle as-is would let Flux reconcile route and app
independently; Kubernetes resource order is not a sequencing control. **Do not
merge/activate until the supporting released image and actual key/hash Secret
exist**, and do not open either route before backend verification:

1. Obtain separate deployment authorization. Publish the reviewed backend and
   app/jobs images; verify provenance and choose the actual released tag in a
   subsequent reviewed image change. This preparation does not guess a tag,
   bump a chart or change worker/job images. Recheck current upstream before
   merging; API/key configuration cannot make an old backend support keys.
2. With separate authorization, create the actual provider hash-config version
   first. Keep both machine routes unregistered/unexposed and leave the app
   image/env unchanged. Reconcile **only the independent ExternalSecret** next;
   a new ExternalSecret cannot synchronize before it exists. Split this prepared
   bundle into the future stage-specific changes and review corresponding guard
   expectations. The current registered draft is **not a stage-one merge or
   deployable bundle**; do not apply this whole directory as staging.
3. Verify ESO projected the intended version to `apps/ci-dashboard-api-clients`
   and that the literal `clients.json` key exists, using approved non-disclosing
   key-presence and synchronization/version/resource-metadata checks. Never print
   or decode Secret values. A provider version or `Ready=True` alone does not
   prove the intended target/key is synchronized; stop if this cannot be verified.
4. Only after the target/key/version checks pass, release the supporting app image
   and its required env reference. Keep both routes absent and require a complete
   new app rollout. Missing required Secret/key must not be bypassed or made
   optional. Never use the development authentication bypass.
5. Validate every app replica's effective config using the actual key without
   printing it: authorized read and original parameter-error behavior, no/invalid
   key denial, expired/removed key denial as applicable, valid key on unapproved
   GET/method denial, and unauthenticated direct Service/Pod denial. Readiness
   alone cannot detect invalid API config. Also require real company browser
   login/session refresh and unchanged Utilization access; verify app/gateway
   logs do not record the credential header, hashes, tokens or sensitive query.
6. Only then, with explicit activation authorization, register both routes for
   the unchanged 17-path contract.
   Require current-generation Accepted/ResolvedRefs, effective policy with no
   OIDC/CSRF or retry attachment, query-preserving exact rewrites, 401 for absent
   and invalid keys, actual business success with the authorized key and no
   Google redirect. Recheck both old browser hostnames' OIDC/CSRF behavior.
7. Deliver to `flaky` only after checks pass. Caller contract: at most one
   in-flight request, interval at least one minute, backoff on failure, no
   concurrent/automatic retries. There is **no server-enforced limiter**;
   accept the shared Dashboard capacity risk explicitly. The earlier isolated
   Gateway probe establishes route separation, not production integration,
   Google login, capacity or abuse resistance.

## Rotation and revocation (separate operations authorization required)

Config is parsed and cached on each process's first key-bearing request. ESO refresh (normally 1h) **does not
restart Pods or update their environment**; expiry itself is checked per request.
Record config version, operator and date without recording key material.

1. Rotation: add a second hash/expiry to `flaky`, retain the old hash briefly,
   publish the new server config version, then force ESO synchronization.
2. Confirm ESO has synchronized the **intended** provider/config version using
   non-sensitive synchronization/version/resource metadata and the operator's
   version record; do not print Secret `.data`, decode it, or regard an unchanged
   `Ready=True` alone as proof. If the provider's metadata cannot establish
   intended-version identity, stop and obtain an approved non-disclosing check.
3. Restart the app Deployment and verify the entire rollout and every serving
   replica loaded the new config. Do not restart jobs/workers:

   ```bash
   # Authorized operator only; choose the explicit intended GCP context.
   kubectl --context "$gcp_context" -n apps annotate externalsecret ci-dashboard-api-clients \
     force-sync="$(date +%s)" --overwrite
   # Confirm the intended synchronized version before this restart.
   kubectl --context "$gcp_context" -n apps rollout restart deployment/ci-dashboard
   kubectl --context "$gcp_context" -n apps rollout status deployment/ci-dashboard --timeout=300s
   ```

4. Validate the new key across serving replicas, switch the caller, then remove
   the old hash and repeat sync/version-confirm/restart/full-rollout validation.
   Verify the old key is refused and the new one still succeeds. Do not announce
   revocation until **all old Pods are replaced**, all serving replicas loaded
   the intended config, and old-credential rejection is demonstrated.
5. Exposure/revocation: remove the compromised hash or entire client record;
   an empty array revokes all clients. Repeat the same full process. The window
   includes ESO sync and complete Pod replacement, not just Secret publication.

For emergency external containment, use an authorized GitOps change to remove
both `machine-api-route.yaml` and `machine-flaky-pages-route.yaml` from active
resources and reconcile; verify the data
plane no longer forwards those requests. Manual route deletion is reverted by
Flux and is not durable containment. Route removal **does not revoke direct
backend access**: still remove hashes and replace every old app process.

Rollback removes both machine routes first, then may return to a backend that
still independently enforces company Google identity. Never restore anonymous
backend behavior or set `CI_DASHBOARD_AUTH_DISABLED=true` as a workaround.

## Local checks (no cluster access)

```bash
bash scripts/check_ci_dashboard_auth_config.sh
python3 -m unittest discover -s scripts/tests -p test_ci_dashboard_auth_config.py -v
bash scripts/check_gcp_route_csrf.sh
bash scripts/check_authz_policy_coverage.sh
kustomize build --load-restrictor=LoadRestrictionsNone apps/gcp/ci-dashboard
bash scripts/eso-scope-inventory.sh --check
```

These checks validate prepared source, not credentials, live policy, rollout,
business integration, real Google login or capacity. Independent change review
and explicitly authorized predeployment checks remain required.
