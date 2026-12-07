# Tencent Cloud zot configuration

This deployment uses one zot instance, chart `0.1.127` / zot `v2.1.22`.
Configuration sources are independent; the process still reads one config file.
This change does not alter authorization, upstream mappings, routes, storage,
retention or chart versions.

## Sources and generated output

| Source | Owns |
| --- | --- |
| `config/base.json` | Logging, storage/cache, retention, HTTP/authentication, rate limits and non-sync extensions |
| `config/access-control.json` | The complete `http.accessControl` object |
| `config/sync.json` | The complete `extensions.sync` object |

`{"$input": "name"}` is a reference, not a credential value or zot syntax.
Only the explicitly supported paths in `scripts/generate_zot_config.py` may use
these references. Do not replace them with real values or Go template expressions.
The generator rejects duplicate JSON keys, conflicting ownership, misplaced
references, missing source files and template injection in source strings.

From the repository root:

```bash
python3 scripts/generate_zot_config.py
python3 scripts/generate_zot_config.py --check
python3 -m unittest discover -s scripts/tests -p test_zot_config.py -v
kustomize build apps/tencentcloud/zot/pre
kustomize build apps/tencentcloud/zot
```

Python 3.8+, Go 1.18+, Kustomize and yq v4 are needed for these checks.
Commit the source change and regenerated `pre/config.json.tmpl` together.
Do not hand-edit the generated file. CI checks it for staleness and validates the
composition, deployment wiring, escaping and rejection cases. The baseline
fingerprint test intentionally detects semantic changes: update it only after
separately reviewing an intended policy or behavior change, not to silence a
refactoring regression.

The test renderer reproduces the limited ESO v2 function subset used here with
Go's template engine; it does not replace an actual ESO reconciliation test.
For native syntax validation, use a verified zot release matching the deployed
version and run `zot verify` against a temporary configuration rendered with
synthetic inputs. Use temporary fixture paths for authentication files and
storage, while retaining COS, Redis, OIDC and Sync settings. Do not use production
credentials; a successful syntax check does not assert service connectivity.

## Credential boundary and input contract

The data flow is:

1. Python composes **unrendered** sources into `pre/config.json.tmpl`.
2. Kustomize embeds that template in `ConfigMap/zot-config-template`.
3. `ExternalSecret/zot-config` uses `templateFrom` to render it, resolving inputs
   directly from the configured external store.
4. Only `Secret/zot-config` contains the rendered configuration. The HelmRelease
   mounts that Secret; neither Flux substitution nor Helm values receive secrets.

The stable ConfigMap name is intentional: ESO references it directly.
`mergePolicy: Replace` prevents fetched provider inputs from being copied as
additional keys into the generated Secret. Never change the target to ConfigMap.

| ESO input | Remote source / role |
| --- | --- |
| `region`, `bucket` | `tencentcloud_zot_s3_json`: COS location |
| `accessKey`, `accessSecret` | `tencentcloud_common_creds_json`: COS credentials |
| `client-id`, `client-secret` | `google-oauth2-client-zot`: Google OIDC credentials |
| `REDIS_PASSWORD` | `tencentcloud_zot_redis_password`: Redis authentication |
| `personalUsers` | `tencentcloud_zot_personal_users`: JSON array of non-empty strings |

Every required input must exist and be non-empty. `personalUsers: []` is valid;
missing input, invalid JSON or a non-array value is rejected rather than replaced
with an empty or permissive policy. Credentials are JSON-encoded, and the Redis
password is URL-userinfo-encoded before interpolation.

`Secret/zot-secret` separately provides htpasswd, session keys and
`sync_auth.json` via ESO. The compatibility `zot-config-secrets` Secret remains
unchanged; it is not a ConfigMap substitution source in this deployment.
Restrict Secret read access to the necessary controllers and workload identities;
this application does not need Kubernetes API permissions to read mounted files.
This directory does not implement global SecretStore or RBAC redesign.

Do not dump rendered Secret data, the full runtime config or credentials into
logs, terminal transcripts, CI artifacts or PRs. Diagnose using status, input key
names and object revisions instead. Do not run production credentials through
the local generator or test renderer.

## Existing authorization semantics

The configuration preserves the reviewed default-branch behavior. Google OIDC
uses the existing Internal-type OAuth client; Workspace membership restrictions
belong to that client configuration, not a new claim check here.
The shared `ttl-*` policy permits authenticated read/create but not update.
Personal-space policies, robot groups and administrator exceptions are retained.
Any concurrent authorization change must be rebased or ported into the relevant
source deliberately; never restore an obsolete embedded template during conflict
resolution.

## Deployment, updates and failure behavior

`flux-system/apps` creates the HelmRelease and `zot/zot-pre`; the latter reconciles
the template ConfigMap and ExternalSecrets. ESO's normal refresh interval remains
one hour. A transient missing ConfigMap causes ESO to retry without replacing the
last successful Secret. Wait for the template and all required inputs to exist
and `ExternalSecret/zot-config` to become Ready before restarting zot.

The existing `/etc/zot/config.json` **subPath mount is deliberately retained**.
Neither configuration changes nor Secret refresh automatically update the running
process. This deployment does not promise independent hot reload. After an
approved configuration or Secret update:

1. Wait for GitOps and ESO convergence and confirm object revisions and Ready.
2. Arrange the maintenance window: this is a single replica with an RWO PVC;
   a rollout may briefly interrupt service.
3. With explicit operator authorization, restart only the zot StatefulSet.
4. Confirm Pod Ready, `/v2/` authentication, permitted and denied image operations,
   OIDC/API-key login, representative mirror pulls and COS/Redis connectivity.

Do not remove a required Secret to test failure in production. On render failure,
ESO preserves the previous successful Secret; on a fresh installation with no
valid Secret, the non-optional mount prevents the workload from starting.
The generator never replaces a previous generated file after source validation
fails. Test rejected inputs and missing-key cases in isolated fixtures/resources.

## Rollback

Keep the old Secret and PVC throughout migration. The first rollout must wait
for successful ESO reconciliation; creating a template ConfigMap alone does not
mean the running configuration changed.

Revert the deployment PR through GitOps, restoring the prior Secret-backed ESO
template. Do not revert further to historical ConfigMap credential substitution.
Wait for the previous template to reconcile successfully, then perform the
authorized zot rollout if a new config was already loaded. Do not delete the PVC,
registry data, authentication Secret or the current generated config Secret.
Recheck authentication, authorized/denied operations, mirror behavior and
COS/Redis connectivity after rollback.
