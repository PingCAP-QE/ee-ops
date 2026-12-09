# Tencent Cloud zot configuration

One zot instance still reads one configuration file. Chart `0.1.127`, zot
`v2.1.22`, routes, storage, retention, authorization and upstream mappings are
unchanged by this refactor. No custom merger executable or image is introduced.

## Plain YAML sources

| Source | Owns |
| --- | --- |
| `config/base.yaml` | Logging, storage/cache, retention, HTTP/authentication, rate limits and non-sync extensions |
| `config/access-control.yaml` | The complete `http.accessControl` object |
| `config/sync.yaml` | The complete `extensions.sync` object |

These are ordinary YAML: no Go templates, `$input` expressions or generated
deployment templates. Modify only the relevant source. The shell sidecar uses
`yq ea '. as $part ireduce ({}; . * $part)'` to deep-merge maps; arrays are replaced,
not appended. It then binds the fixed Secret fields and runs `zot verify`.
Single-document inputs, duplicate keys and cross-source ownership are checked
before merging. `personal/**`'s first policy has an empty users placeholder,
filled from the existing `personalUsers` Secret input.

The deployment uses pinned, existing BusyBox `1.37.0-musl` and yq `4.54.3`
images to stage static tools in an emptyDir. These two init containers cannot
read input Secrets or registry data. A third, one-shot `config-init` container
runs `merge-config.sh --once`; only after it succeeds do zot and the ordinary
`config-merge` sidecar start. The sidecar is declared through the chart's
`extraContainers` and runs the same script with `--watch`. Both merger containers
use **the same zot image digest as the main container**, plus the staged tools.
There is no native-sidecar feature dependency, runtime package installation or
new image release pipeline.

The `config/zot-config-merge` ConfigMap carries
`kustomize.toolkit.fluxcd.io/substitute: disabled`. Flux post-build substitution
runs `envsubst` over every manifest in the Kustomization, and it resolves POSIX
parameter expansions in the script: `${YQ_BINARY:-yq}` becomes `yq` and
`${1:---watch}` becomes the literal `--watch`, so a `--once` run ignores its
argument and recurses instead of finishing. Never template this script.

From the repository root, with Python 3.8+, yq **4.54.3** and Kustomize:

```bash
sh -n apps/tencentcloud/zot/config/merge-config.sh
YQ_BINARY=/path/to/yq-v4.54.3 \
  python3 -m unittest discover -s scripts/tests -p test_zot_yaml.py -v
kustomize build apps/tencentcloud/zot/pre
kustomize build apps/tencentcloud/zot
```

Python is used only for tests, not for deployment-time configuration merging.
The regression fingerprint detects unintended changes to the original behavior;
do not change it merely to silence a refactoring regression.
Unit tests use a validator substitute. Actual Linux-image verification and
running-server reload tests are separate acceptance requirements.

## Secret contract

ESO supplies raw files in `Secret/zot-config-inputs`, not a full-config template:

| Key | Remote source / role |
| --- | --- |
| `region`, `bucket` | `tencentcloud_zot_s3_json`: COS location |
| `accessKey`, `accessSecret` | `tencentcloud_common_creds_json`: COS credentials |
| `clientId`, `clientSecret` | `google-oauth2-client-zot`: Google OIDC credentials |
| `redisPassword` | `tencentcloud_zot_redis_password`: Redis authentication |
| `personalUsers` | `tencentcloud_zot_personal_users`: JSON array of non-empty strings |

Every key must exist and be non-empty. `personalUsers` may contain `[]`.
`load_str` treats credentials as data, not YAML or template syntax. The Redis
password is URL-userinfo-encoded. Do not add credential values to ConfigMaps,
Helm values, Git, shell tracing, logs or CI artifacts.

`Secret/zot-secret` still supplies htpasswd, session keys and `sync_auth.json`.
The existing Internal-type Google OAuth client remains responsible for Workspace
membership restrictions; this change does not introduce a new claims policy.
Robot groups, personal-space rules, administrator exceptions and the shared
TTL read/create rules are preserved. Port concurrent policy changes into the
appropriate YAML deliberately.

Only the merger reads the combined projected input directory. It resolves one
Kubelet `..data` revision, copies it into a private staging directory, validates
the candidate, checks that the projection did not change during validation and
atomically renames the candidate to `/run/zot/config.yaml`. Staging and output
are in memory-backed emptyDir; files are mode `0600`. The main container mounts
the output directory read-only, **without subPath**. No Kubernetes API token is
mounted. Existing SecretStore/RBAC administration is outside this change.

## Startup, updates and failure behavior

The three ordinary init containers run in order: stage BusyBox, stage yq, then
merge and verify the initial configuration. `config-init --once` must exit
successfully before Kubernetes starts either zot or `config-merge --watch`.
Missing or invalid initial inputs cause init retries and leave both regular
containers gated. No readiness probe is used to enforce startup ordering.
A failed later update never replaces the last valid file; rejected candidates
and snapshots are removed. The watcher retries every five seconds, with a
30-second verifier timeout. Generic success/rejection messages contain no config
values.

ESO normally refreshes hourly; Kubelet projection adds its own propagation
delay. A ConfigMap or raw Secret update does not itself prove server application.
Script and deployment changes should receive an authorized Pod rollout.
The sidecar's readiness probe checks that a valid output exists; it does not
assert that the latest input revision was accepted. Restarting only the sidecar
retains the last valid file and does not rerun `config-init` or restart zot.

zot reloads only a subset of configuration. ACL and Sync changes must be verified
against the running instance, not just the generated file. Storage, COS/Redis
credentials, OIDC settings and other non-reloadable changes require an approved
restart. Authentication helper Secret changes also require explicit checking;
do not assume a file projection refresh reloads all consumers.
**SIGHUP shuts zot down; it is not a reload request.**

Before initial rollout:

1. Wait for `zot-pre`, both source ConfigMaps and
   `ExternalSecret/zot-config-inputs` / `zot-secret` to be Ready.
2. Keep the previous `Secret/zot-config` and its ExternalSecret intact.
3. Arrange a maintenance window: this is one replica with an RWO PVC, so the
   deployment change may briefly interrupt service.
4. After the approved PR merge, check `config-init` completed, both regular
   containers are running, Pod Ready and
   sanitized merger/server logs. Do not dump runtime config or Secret data.
5. Check `/v2/` authentication, allowed and denied image operations, OIDC/API-key
   login, representative mirror pulls and COS/Redis connectivity.
6. For subsequent changes, confirm projection, successful publication **and**
   effective server behavior. Restart only with operator authorization where
   required; do not inject invalid configurations into production for testing.

## Migration compatibility and rollback

`pre/external-secrets.yaml` intentionally retains the **legacy Secret-backed**
full-config template and compatibility Secret during migration. They do not feed
the sidecar. The plain YAML files are the new maintenance sources; do not keep
editing both paths. Before accepting further policy changes, either complete
the post-rollout cleanup or explicitly port required changes to the rollback
configuration. This compatibility window is temporary.

For rollback, revert this PR through GitOps. That restores the previous
Secret-backed full-config mount and removes the new merger wiring. Confirm the
legacy `ExternalSecret/zot-config` is Ready before the authorized rollback
rollout. Never roll back to historical ConfigMap credential substitution.
Do not delete the PVC, registry data or authentication Secret. Recheck
authentication, allowed/denied operations, mirror pulls and COS/Redis afterward.

After successful production acceptance, a follow-up PR should remove the
legacy full-config ESO resource/template and unused compatibility Secret,
retaining authentication helper Secrets and registry data. Production rollout
and cleanup are not authorized merely by local or isolated test success.
