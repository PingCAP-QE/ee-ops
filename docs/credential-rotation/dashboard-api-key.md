# CI Dashboard machine API keys

> **Phase B — required app env only; no machine routes.** Phase A merged in
> [#3070](https://github.com/PingCAP-QE/ee-ops/pull/3070), registering the dedicated
> hash-config ExternalSecret. This change adds exactly one required app-only
> `CI_DASHBOARD_API_CLIENTS_JSON` reference to `ci-dashboard-api-clients/clients.json`.
> No job/worker or other consumer is permitted. Source preparation does not
> authorize merging or production activation; each actual PR merge needs explicit
> authorization. Phase C remains a separate reviewed and authorized route change.

## Current deployment evidence (2026-12-10 UTC)

The API-key-capable backend is already deployed: Dashboard **1.10.5**, image tag
`v2026.12.6-27-g5872ba76`, from [ee-apps #1072](https://github.com/PingCAP-QE/ee-apps/pull/1072)
and [#1074](https://github.com/PingCAP-QE/ee-apps/pull/1074), release run
[48463005616](https://github.com/PingCAP-QE/ee-apps/actions/runs/48463005616),
deployed by [ee-ops #3073](https://github.com/PingCAP-QE/ee-ops/pull/3073)
(`c328bb154f897bd4861c77e6510fe1304608e33c`). Web 2/2 and both workers 1/1
completed rollout with running digests matching the published images.

Authenticated smoke on `prow.tidb.net` passed Flaky trend/page JSON and
Utilization access/status reads, showed 1.10.5, and retained the session after
reload. A nonsecret invalid key with a valid Google session returned 401 without
fallback. This is **not real-key acceptance**: credentials were subsequently
provisioned, but Phase B has not been deployed and machine routes remain absent.
Azure collection and DDL were not activated. Authenticated `prow.pingcap.net`
and OAuth refresh across expiry were not tested. Recheck the actual version and
these prerequisites before each stage; this dated evidence is not an activation
gate by itself.

## Source and readers

The API owner issues one credential for the initial client `flaky`. Generate
32 CSPRNG bytes, encoded as 43-character unpadded base64url, **only under
separately approved credential provisioning**, not as part of Phase B editing.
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

Phase B adds a required, unique app-only `CI_DASHBOARD_API_CLIENTS_JSON`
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

The following is the **future permission ceiling**, not active Phase B routing.
Phase C will separately review and register `ci-dashboard-machine-api` (8 direct
APIs) and `ci-dashboard-machine-flaky-pages` (9 page reads). The split only fits
HTTPRoute's `spec.rules.maxItems` of 16; it grants no additional permissions.
Both are planned for `prow.tidb.net`, parent `infra/eg-internal`, and only Exact
GET matches. External `/dashboard-api/v1/...` rewrites to matching `/api/v1/...`
on `ci-dashboard:80`, preserving query parameters. No OIDC/CSRF policy,
auth-header pass-through, header-based routing, prefix fallback or automatic
retry is planned. A future `authz.pingcap.net/exempt` annotation must document
**backend independent per-client authentication and exact GET authorization**,
not anonymous access. Phase B adds no such exemption or route; see the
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
status: they may follow another route. Existing browser routes still require
Google OIDC and CSRF even if a client sends this key there.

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
3. **Phase B — current app-env preparation, routes absent.** After the
   synchronization gate and explicit authorization to merge the actual PR,
   reverify the supporting deployed image and activate only the exact required
   app `secretKeyRef` above. Keep both machine routes absent and jobs/workers
   without API config. Complete replacement of both declared app Pods and every
   serving replica is required; no old process may remain. Missing Secret/key
   must not be bypassed with `optional: true` or development authentication bypass.
   Normal config-only activation does not require worker/job image changes.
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
5. **Phase C — separate reviewed route change, only after real-key PASS.**
   With explicit activation authorization, add both 8+9 Exact GET routes for the
   unchanged 17-path ceiling. Require current-generation Accepted/ResolvedRefs,
   effective policy with no OIDC/CSRF or retry attachment, query-preserving exact
   rewrites, 401 for absent/invalid keys and actual authorized business success
   without Google redirect. Recheck both browser hostnames' OIDC/CSRF behavior.
6. **Delivery.** Deliver to `flaky` only after checks pass, using its approved
   Secret-reader identity, never chat. Caller contract: at most one in-flight
   request, interval at least one minute, failure backoff, no concurrent/automatic
   retries. There is **no server-enforced limiter**; explicitly accept shared
   Dashboard capacity risk. The earlier isolated Gateway probe proves route
   separation, not production integration, Google login, capacity or abuse resistance.

Current guard/tests enforce **Phase B only**: the exact app env is required,
all other consumers remain forbidden, and no machine route is allowed. Future
Phase C must update expectations and regression tests through review, retaining
strict checks; do not add flags, disable checks or pre-authorize inactive wildcard
routes. Historical four-round Astra PASS covered the previous final-state
preparation, not this revised staged PR or production activation.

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

For emergency external containment, use an authorized GitOps change to remove
both `machine-api-route.yaml` and `machine-flaky-pages-route.yaml` from active
resources and reconcile; verify the data
plane no longer forwards those requests. Manual route deletion is reverted by
Flux and is not durable containment. Route removal **does not revoke direct
backend access**: still remove hashes and replace every old app process.

After activation, rollback persistently closes **both** machine route
registrations first and verifies data-plane closure, then removes the hash/client
(or uses `[]`), syncs and replaces all app processes to revoke direct access.
Only then may an authorized rollback return to a backend that still independently
enforces company Google identity. Before Phase C, keep both routes absent and
stop the next stage on failure. Never restore anonymous backend behavior, make
the Secret optional or set `CI_DASHBOARD_AUTH_DISABLED=true` as a workaround.

## Local checks (no cluster access)

```bash
bash scripts/check_ci_dashboard_auth_config.sh
python3 -m unittest discover -s scripts/tests -p test_ci_dashboard_auth_config.py -v
bash scripts/check_gcp_route_csrf.sh
bash scripts/check_authz_policy_coverage.sh
kustomize build --load-restrictor=LoadRestrictionsNone apps/gcp/ci-dashboard
bash scripts/eso-scope-inventory.sh --check
```

These checks enforce current Phase B source constraints, not live Secret
existence/version/payload equality, credentials, rollout, real-key business
integration, Google session refresh or capacity. Independent review and separately
authorized stage acceptance remain required; future Phase C expectations and tests
must change through review rather than bypassing the Phase B guard.
