# EE Portal operations

Use [EE Portal](https://prow.pingcap.net/web) on `prow.pingcap.net`.
[Supported deep links and release inputs](https://github.com/PingCAP-QE/ee-apps/tree/main/ee-portal)
are maintained with the SPA. The [deployment](../apps/gcp/ee-portal)
serves static GET and HEAD requests. A Workspace login opens the shell.
It does not grant access to a repository or a business action.

## Responsibility and escalation

| Signal | First responder and handoff |
| --- | --- |
| Shell, dependencies, generated clients, browser or packaging failure | [Portal maintainers](https://github.com/PingCAP-QE/ee-apps/blob/main/ee-portal/OWNERS) own dependency upgrades and browser tests. Involve the API owner for contract changes. |
| Gateway, session, Helm or Flux failure | [GCP maintainers](../apps/gcp/ee-portal/OWNERS) own the route and release. Review the [session contract](../scripts/check_gcp_oidc_sessions.py) and [authzd](../apps/gcp/authzd) with the security owner. |
| `/web/tibuild`, `/web/gsa` build picker | [TiBuild on-call](../apps/gcp/tibuild) for `/tibuild/api/v2`. Check the [catalog](../apps/gcp/gsa-catalog-route.yaml) and per-upstream authorization separately. |
| `/web/delivery` | [Delivery Approval on-call](../apps/gcp/dl-approval) for `/dl/grants/api/v1`, notifications, decisions and revocation. |
| `/web/gsa/snapshots` or `/web/gsa/policies` | [GSA Broker maintainers](https://github.com/PingCAP-QE/ee-apps/tree/main/gsa-broker) for `/gsa-broker/api/v1`, discovery and lease state. |
| `/web/github/policies` or `/web/github/permissions` | [GitHub Token Broker on-call](../apps/gcp/github-token-broker) for `/github-broker/api/v1`. The GCP view cannot establish Tencent Cloud state. Keep token issuance separate. |

Use the existing service rotation. If the responder is unknown, ask the
[GCP approvers](../OWNERS_ALIASES) to route the incident. These are review
groups. No personal rota or additional access is created here. For access
changes, have a second maintainer review the service owner’s scope, allow
and deny examples, expiry and revocation. Revoke access at the enforcing
service or authzd and confirm denial with a fresh request. Check subject
and email grants where applicable. Broker change previews are local only.

## Traffic report

From the repository root with read-only access to the intended GKE context,
run the following in Bash. Use Python 3.9 or newer. Keep raw logs in the pipe.

```bash
set -o pipefail
kubectl config current-context
kubectl -n infra logs -l gateway.envoyproxy.io/owning-gateway-name=eg-internal \
  -c envoy --since=15m --tail=12000 | python3 scripts/ee_portal_health.py
```

The table aggregates both Prow hosts, including synthetic probes. It uses
fixed labels and handles rewritten backend paths by HTTPRoute. The tail
limit applies per pod. A missing row or `NO DATA` gives no evidence of
success. Check pod coverage, log format, `unparsed` count and time window.
The sample does not measure distinct users, client-side exceptions or
successful delivery. Use a signed-in browser and service evidence as well.
Never attach raw logs, private paths, cookies, query strings or identities.

| Signal | Action |
| --- | --- |
| `old-ee` or `old-build` | Expect 404 for `/ee` and the former TiBuild UI on the Portal host. Fix the source of new links. Keep the fixed TiBuild 404 route so the API cannot receive a retired path. |
| `old-delivery` | Includes non-API paths under `/dl/grants`. Anonymous requests can redirect to Google before the authenticated 404. Retired form submissions can return 410. Send users to [My requests](https://prow.pingcap.net/web/delivery/requests) or [Pending](https://prow.pingcap.net/web/delivery/pending). Historical cards have no redirect. Preserve login, callback, logout and API paths. |
| `session`, `pages` or API redirects | A 302 by itself is normal. Reproduce a repeated callback with a signed-in browser. Verify host, OAuth secret readiness, accepted policies, CSRF, cookie suffix and clock. Keep Dashboard, Jenkins and machine routes independent. |
| `assets` 404, blank page, repeat 5xx | Freeze promotion. Check both replicas and the asset manifests below. Reproduce in a fresh tab without replaying a write. Escalate persistent failures or roll back the shell. |
| 401, 403 or 5xx | Separate expired identity, per-resource denial and unavailable authorization. Catalog reads fan out across upstreams and may have mixed 200 and 403. Compare the intended scope with authzd reason counts. Investigate new denials for known allowed resources. Do not relax policy to clear errors. |
| `decisions` errors, uncertain build or approval | Stop retries. Read the current object and service audit trail before taking another action. A conflict may mean a concurrent decision. Involve the service owner for signing, revocation or notification failures. A successful HTTP response alone is insufficient. |

During the first 14 days and through one normal release cycle, review these
signals at each release and during normal traffic. Record UTC window, version,
sample size, supported links, denials, failed approvals and follow-up owner.
Use retained monitoring for gaps beyond pod log retention. An interval
without approval traffic still needs an isolated decision test.

## Release and recovery

1. Check `flux get kustomizations -n flux-system`, the applied revision,
   `kubectl -n ee-portal get helmrelease,pods` and
   `kubectl -n apps get httproute,securitypolicy,externalsecret`.
   Require Ready and successful Helm tests, two ready pods, Accepted and
   ResolvedRefs for the route and an accepted policy. Verify the registry
   with `bash scripts/check_authz_registry_drift.sh --registry apps/gcp/authzd/registry/registry-v1.json`.
2. Dispatch the EE Portal workflow on main with the live previous digest.
   Preserve `delivery_shared`, `gsa` and `github_policy` enabled and
   `hold_gsa_builds` disabled for the current scope. Default push builds
   are not production releases. Publish the paired stage and switch images.
3. Pin stage in [release.yaml](../apps/gcp/ee-portal/release.yaml) by PR.
   Check both replicas before a separate PR pins switch. Verify each
   replica has the same files and both phases carry identical assets.
   Only the index should change between phases.

   ```bash
   for pod in $(kubectl -n ee-portal get pods -o name); do
     echo "$pod"
     kubectl -n ee-portal exec "$pod" -- sh -ec \
       'cd /usr/share/nginx/html/web && sha256sum index.html assets/*' |
       LC_ALL=C sort -k2 | sha256sum
   done
   ```

4. If switch fails, pin the matching stage by PR. If stage itself failed
   before switch, restore the pre-stage pin. Recheck Flux, Helm tests, file
   hashes, Deck root, anonymous Google redirect and authenticated deep links.
   Keep both asset generations for cached tabs. Never restore the legacy
   proxy, generated registry, old approval forms or bypass API checks.
   For a service failure use that service's recovery procedure.

On 2026-12-23 the production image pair from [run 51242571934](https://github.com/PingCAP-QE/ee-apps/actions/runs/51242571934)
was exercised locally from `rollout-51242571934-1-switch` to
`rollout-51242571934-1-stage` and forward. Both trees matched the rebuilt
files, including 74 shared assets and the respective index. No live rollback
was performed. Repeat with the current pair after every release.
