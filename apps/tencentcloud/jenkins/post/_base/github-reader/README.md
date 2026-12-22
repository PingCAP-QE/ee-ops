# Tencent Jenkins reader admission

A reviewed CI build template selects the identity and its token consumers.

```yaml
metadata:
  annotations:
    ci.pingcap.net/sa-token-containers: golang
spec:
  serviceAccountName: github-reader
```

Use distinct regular container names separated by commas without spaces.
The SA disables automount. Supply neither a token volume nor a token mount.
The controller identity comes from the API request. The annotation alone
does not authorize a reader. No Job or build image list is maintained here.

| Creating controller | Final SA | Projected token |
| --- | --- | --- |
| Production | github-reader | 600 seconds, read-only in declared containers |
| Staging | default | None, automount stays disabled |
| Other | Denied | None |

Ordinary templates are unchanged. Staging continues to schedule, exec and
garbage-collect ordinary agents. Private checkouts are unavailable on downgraded
agents. The separate guard still blocks staging writes and connections to
production readers. Pod inspection and logs remain readable through shared RBAC.

The Broker uses the API server audience for TokenReview. Keep the SA free of
Kubernetes RBAC grants. Code running in a selected container can use all
project reader grants. Trust the production controller, its main library,
reviewed templates and administrators. Restrict Configure and Replay. Do not
use this profile for checkout-only isolation from untrusted build scripts.

Background scans lack the admission username. The controller match skips
mutation in that case. Reproduce with `kyverno test tests/scan` and check
for new kyverno-scan events after rollout. Existing events may outlive
the policy update.

## Rollout

1. Run `kyverno test tests` here. Render Jenkins post and release with Kustomize.
   Deploy both policies before changing CI templates. The old tokenless probe
   is retired. Verify the SA still disables automount.
2. With disposable agents verify production mounts, staging downgrade, ordinary
   scheduling, exec and GC, and staging refusal on production reader exec,
   patch and delete. Check the final Pod after all admission webhooks.
3. Separately verify project read grants and both Broker replicas before
   enabling templates. Test cold builds and verify actual caller logs.
   Existing default grants still apply to ordinary agents until retired.
4. Roll back templates first and drain readers before reverting admission.
