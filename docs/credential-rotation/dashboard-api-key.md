# CI Dashboard machine API keys

> **Phase C preparation — same APIs and URLs, Key-selected routing.** Phase A
> [#3070](https://github.com/PingCAP-QE/ee-ops/pull/3070) and app-only Phase B
> [#3079](https://github.com/PingCAP-QE/ee-ops/pull/3079) are merged. This change
> prepares only exact GET/Header routing on the existing primary-domain URLs;
> it adds no business API or URL prefix and changes no image or credential.
> Browser Google/CSRF and other-consumer restrictions remain. Preparation is not
> authorization to merge or activate the actual PR.

## Current deployment evidence (2026-12-10 UTC)

The API-key-capable backend is already deployed: Dashboard **1.10.5**, image tag
`v2026.12.6-27-g5872ba76`, from [ee-apps #1072](https://github.com/PingCAP-QE/ee-apps/pull/1072)
and [#1074](https://github.com/PingCAP-QE/ee-apps/pull/1074), release run
[48463005616](https://github.com/PingCAP-QE/ee-apps/actions/runs/48463005616),
deployed by [ee-ops #3073](https://github.com/PingCAP-QE/ee-ops/pull/3073)
(`c328bb154f897bd4861c77e6510fe1304608e33c`). Web 2/2 and both workers 1/1
completed rollout with running digests matching the published images.

Phase B #3079 merged as `da13af80c6eda66012c30ee8f6f05a621734cc7f` on
2026-12-10. Flux/Helm v162 automatically replaced both app Pods. Operator checks
passed all 17 allowed reads on each Pod: 34 successful business reads among
64 total HTTP requests across both Pods, including denial/cache/parameter/health
controls, plus a separate anonymous direct-Service 401 check.
The reviewed private procedure reverified intended config version/target equality.
Workers and all eight CronJobs remained without API config. These were operator
live executions, not independent live reviewer executions.

Both domains' current company-authenticated trend/Utilization, version, session
reload and invalid-Key/no-Google-fallback checks passed. **Availability remains a
known risk:** primary full aggregation returned 500/504 before a later 200 recovery
sample. The incident window contains confirmed same-node Cloud NAT TCP resource
drops to the DB; precise attribution of every 504 is not established. Investigation
was deferred separately, not fixed or waived by this routing preparation. Actual
activation with that risk requires explicit authorization. Reload is not proof of
OAuth refresh across token expiry; no such expiry-refresh PASS is claimed.

A separately authorized isolated same-URL probe on Envoy Gateway 1.9.3 / Envoy
1.39.5 matched 19/19 HTTP expectations for two representative paths, including an
older competing Exact GET route, absent/invalid/empty/repeated Key headers and
query rewrite. Its runner reported cleanup verification failure; explicit later
reads verified the namespace and all nine owned infra resource kinds absent and
six production specs unchanged. Independent Astra audited the evidence, not the
live requests. Fake credentials/backend only: this is not all-17 production ingress,
real Google login, error-cache or capacity acceptance. Recheck current prerequisites
before activation; historical evidence alone does not authorize it.

## Source and readers

The API owner issues one credential for the initial client `flaky`. Generate
32 CSPRNG bytes, encoded as 43-character unpadded base64url, **only under
separately approved credential provisioning**, not as part of routing edits.
Agree an owner and UTC expiry before issuing it; there is no permanent-key default. Store the raw key in the caller's approved Secret
Manager with caller-specific read IAM. Do not put it in Git, this runbook,
chat, issue text, command output/history, gateway config or Dashboard Pods.

Approved provisioning completed in `pingcap-testing-account`: raw Secret
`flaky-dashboard-api-key` v1 and hash-config Secret `ci-dashboard-api-clients` v1
are ENABLED with server-acknowledged CRC32C writes. Owner: **yinsu@pingcap.com**;
issued **2026-12-10T08:51:28Z**, expires **2032-12-10T08:51:28Z** (six calendar
years). No raw key or hash was printed or saved locally. Dedicated reader
`flaky-dashboard-reader@pingcap-testing-account.iam.gserviceaccount.com` has only
a new raw-Secret-level accessor grant, no VM binding or SA JSON key. The
same-project raw Secret and two inherited project-wide readers,
`external-secrets-sa` and `gcp-sm-github-actions`, were explicitly accepted;
caller access is **not exclusive**.

Dashboard's configuration holds only SHA-256 hashes of the raw strings, UTC
expiries and exact permissions. The provisioned GCP Secret Manager
`ci-dashboard-api-clients` value is a JSON object containing exactly one literal
field, `clients.json`, whose **string value** is the serialized client array.
`api-clients-secret.yaml` declares extraction through `ClusterSecretStore/ee-gcp-sm`
to `apps/ci-dashboard-api-clients`, literal key `clients.json`, with a 1h refresh.
At **2026-12-10T09:24:16Z**, the reviewed read-only private procedure verified
exact target payload equality with the approved sole enabled provider version 1:
expected config was derived from raw caller version 1 in RAM, the 17 paths from
published commit `5872ba7626a732aea9b2492024acf6bec6d45f27`, and the expiry above.
Its Base64 encoding matched target `.data`, without decoding or printing target
values. Store/source, owner UID, field set and stable target resourceVersion were
also checked. This is operator-executed synchronization evidence, not independent
live execution, loaded-Pod or real-key API acceptance. Recheck before deployment
if the provider or target changes; `Ready=True` alone remains insufficient.

Phase B already requires a unique app-only `CI_DASHBOARD_API_CLIENTS_JSON`
`valueFrom.secretKeyRef`, exactly `name: ci-dashboard-api-clients` and
`key: clients.json`, without literal or `optional`. Jobs/workers, other app
fields, `envFrom` and ConfigMap/prefix indirection must never consume this
configuration. OAuth and DB Secrets remain separate and unchanged.
The client array contract is:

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
is **not** proof of per-caller raw-key IAM isolation. The same-project raw Secret
and inherited readers above were explicitly accepted; that does not authorize
additional readers or raw-key consumers. No raw key is needed by Dashboard or
ESO for this feature.

## Exact authorization and routing

Phase C prepares `ci-dashboard-key-read` (8 direct APIs) and
`ci-dashboard-key-pages` (9 page reads). Two HTTPRoute objects only accommodate
the rule limit of 16; they are not new business APIs. Both use `prow.pingcap.net`,
parent `infra/eg-internal`, and the **existing** `/dashboard/api/v1/...` URLs,
rewriting to the same `/api/v1/...` on `ci-dashboard:80` with queries preserved.
The previously proposed `/dashboard-api/` prefix is not used.

Every match is Exact GET **and** `X-CI-Dashboard-API-Key` with RegularExpression
`.*`. This selects a present Header, including an empty value; it does not validate
or authorize it. Missing Header keeps the original Google route. Invalid, empty,
whitespace or repeated values reaching the Key branch are rejected by the existing
backend, not retried as Google identity. Method matching plus the additional Header
wins the tie with the existing Exact GET browser reads; Exact wins over the browser
prefix. Do not replace `.*` with `.+`, which would exclude empty values.

Only the two new Key routes are exempt from gateway Google policy: the annotation
records **backend independent per-client authentication and exact GET authorization**,
not anonymous access. They must inherit no SecurityPolicy/BackendTrafficPolicy,
OIDC/CSRF, retry or auth-header pass-through. Existing browser policies and their
targets are unchanged; the alias remains Google-protected. No wildcard, prefix
fallback, gateway raw-key list or extra backend is introduced; see the
[gateway model](../gcp-gateway-auth.md).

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

No wildcards, route templates, filters/freshness/status, Cost, Utilization,
static/docs/UI-shell or write permissions are implied. Complete endpoint access is **not repo/team row-level isolation**:
all original supported query parameters and returned data are available to the
client. Resource Utilization's Google-email checks remain unchanged.

Send the raw key only in `X-CI-Dashboard-API-Key` from a server-side caller, not
query/Cookie/Authorization/browser storage. Backend verification also protects
direct Service/Pod calls. Invalid/present keys never fall back to Google identity;
keys do not manufacture employee email. No/invalid/expired credentials reject
before business work; valid keys outside exact GET permissions reject too.
Key-branch responses, including failures, must be `Cache-Control: private, no-store`.
Paths/methods outside the machine route need not return a particular public
status: they may follow the original Google/CSRF route. Browser/UI paths and
alias URLs remain Google-protected even with this Header. The 17 primary-domain
Exact GET URLs select the existing backend Key branch only when the Header is present.

## Staged rollout gates (separate authorization required)

Flux does not guarantee file ordering or atomic readiness. A Secret declaration
is not proof of synchronized configuration; Secret/config must precede a required
app env reference, and every serving app process must be verified before routes
are opened. No management UI, database, dependency or phase-switch mechanism is
needed for this sequence.

1. **Phase A — merged #3070, Secret-only.** The dedicated ExternalSecret was
   registered without app/job consumers or new machine routes.
2. **Configuration provisioned; initial synchronization verified above.** The
   approved owner, expiry, caller IAM and version metadata are recorded above.
   Require current non-disclosing proof of exact approved config version/payload
   equality at `apps/ci-dashboard-api-clients`, literal `clients.json`, before
   deploying the required app env. Never print values, raw keys or hashes, or
   decode Kubernetes Secret `.data`. Read the caller Key only into the approved
   private process's memory for this check and acceptance. `Ready=True`,
   refresh timestamp, resourceVersion, or a provider version alone is insufficient.
   Stop if expected-version/target/key correspondence cannot be demonstrated.
3. **Phase B — merged #3079 and deployed, Key routes still absent.** The exact
   required app `secretKeyRef` was activated after synchronization verification;
   both app Pods were replaced. Retain the supporting image, app-only consumer and
   all-serving-replica checks for any later config change. Missing Secret/key must
   never be bypassed with `optional: true` or development authentication bypass.
   This routing-only preparation changes no app/worker/job image or env.
4. **Phase B acceptance, still no routes.** Use the actual key through an
   approved private channel on every new app replica, without CLI raw values,
   header tracing or secret logs. Check all permitted reads with meaningful
   parameters/results, original parameter-error behavior, no/invalid key denial,
   expired/removed key denial as applicable, valid-key unapproved GET/method
   denial, and anonymous direct Service/Pod denial. Readiness cannot prove API
   config validity. Require real company browser login/session refresh and
   unchanged Utilization access; verify app/gateway logs omit credentials,
   hashes, tokens and sensitive query. `api_client_id=flaky` is a machine
   identity, not employee impersonation. Any failure stops progression.
5. **Phase C — current same-URL routing preparation, not activation.** With
   explicit authorization to merge/activate the actual PR and a decision on known
   availability risk, register the 8+9 Exact GET/Header routes. Require current-
   generation Accepted/ResolvedRefs, no inherited OIDC/CSRF/retry policy, exact
   query-preserving rewrites and real business success without Google for valid
   Keys. On all 17 primary URLs, absent Header must retain Google and invalid/empty
   Header must return 401 without Google fallback. Check Header case/repetition
   across the actual outer ingress, error cache controls and unchanged browser/
   alias/Utilization behavior. The two-path isolated probe is not this acceptance.
6. **Delivery.** Deliver to `flaky` only after checks pass, using its approved
   Secret-reader identity, never chat. Caller contract: at most one in-flight
   request, interval at least one minute, failure backoff, no concurrent/automatic
   retries. There is **no server-enforced limiter**; explicitly accept shared
   Dashboard capacity risk. The earlier isolated Gateway probe proves route
   separation, not production integration, Google login, capacity or abuse resistance.

Current guard/tests enforce **only this same-URL Phase C contract**: exact app
config, no other consumers, exactly the two approved Key/Header routes and no new
prefix, expanded paths, browser changes or inherited policies. Changes require
reviewed expectations and regression tests, not phase flags or disabled checks.
Historical reviews and the isolated probe do not authorize this actual PR merge
or prove its production acceptance.

## Rotation and revocation (separate operations authorization required)

Config is parsed and cached on each process's first key-bearing request.
ESO refresh (normally 1h) **does not restart Pods or update their environment**;
expiry itself is checked per request.
Record config version, operator and date without recording key material.

1. Rotation: add a second hash/expiry to `flaky`, retain the old hash briefly,
   publish the new server config version, then force ESO synchronization.
2. Use the separately prepared/reviewed non-disclosing procedure to confirm ESO
   synchronized the **intended** provider/config version to the target/key.
   Never print Secret `.data`, decode it or output hashes. `Ready=True`, refresh
   timestamp and resourceVersion alone are not proof. If approved metadata/checks
   cannot establish intended-version identity and target/key presence, stop.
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

For emergency external containment, use an **authorized GitOps revert of the
routing change as a unit**: remove both `api-key-read-route.yaml` and
`api-key-pages-route.yaml` resources/registrations and restore the matching reviewed
Phase B guard/test expectations together. Removing registrations alone fails the
mandatory Phase C guard. Keep strict checks enabled, retain Phase A/B app config
and current deployment notes, and require rollback CI to pass before reconciliation.
Verify Key-only requests no longer bypass Google while normal browser access on
the same URLs retains its original protection. Manual route deletion is reverted
by Flux and is not durable containment. This route-only rollback requires no app
restart and **does not revoke direct backend access**.

If credential revocation is also authorized, after route closure remove the
hash/client (or use `[]`), verify synchronization and replace every app process as
above. Only then may an authorized rollback return to a backend that still
independently enforces company Google identity. Before Phase C, keep both routes
absent and stop the next stage on failure. Never restore anonymous backend behavior,
make the Secret optional or set `CI_DASHBOARD_AUTH_DISABLED=true` as a workaround.

## Local checks (no cluster access)

```bash
bash scripts/check_ci_dashboard_auth_config.sh
python3 -m unittest discover -s scripts/tests -p test_ci_dashboard_auth_config.py -v
bash scripts/check_gcp_route_csrf.sh
bash scripts/check_authz_policy_coverage.sh
kustomize build --load-restrictor=LoadRestrictionsNone apps/gcp/ci-dashboard
bash scripts/eso-scope-inventory.sh --check
```

These checks enforce the same-URL Phase C source/effective constraints, not live
Secret equality, real credentials, outer ingress, Google refresh or capacity.
Independent review and separately authorized production acceptance remain required;
future changes must retain strict reviewed expectations rather than bypass checks.
