# Tencent Cloud zot configuration

One zot instance still reads one configuration file. Chart `0.1.127`, zot
`v2.1.22`, routes, storage, retention, authorization and upstream mappings are
unchanged by this refactor. No custom merger executable or image is introduced.

## Plain YAML sources

| Source | Owns |
| --- | --- |
| `config/base.yaml` | Logging, storage/cache, retention, HTTP, Google login, Basic auth, rate limits and non-sync extensions |
| `config/bearer-oidc.yaml` | The complete `http.auth.bearer` object, including the GitHub repository and branch allowlist |
| `config/access-control.yaml` | Static ACLs, groups and administrators |
| `config/sync.yaml` | The complete `extensions.sync` object |

These are ordinary YAML: no Go templates, `$input` expressions or generated
deployment templates. Modify only the relevant source. The shell sidecar uses
`yq ea '. as $part ireduce ({}; . * $part)'` for base, bearer and sync. ACL maps are assigned separately to preserve literal glob keys. Arrays are replaced,
not appended. It then binds the fixed Secret fields and runs `zot verify`.
Single-document inputs, duplicate keys and cross-source ownership are checked
before merging. The personal namespace policy grants Workspace members
access to write under their own prefix.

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

Every key must exist and be non-empty.
`load_str` treats credentials as data, not YAML or template syntax. The Redis
password is URL-userinfo-encoded. Do not add credential values to ConfigMaps,
Helm values, Git, shell tracing, logs or CI artifacts.

`Secret/zot-secret` still supplies htpasswd, session keys and `sync_auth.json`.
The Internal-type Google OAuth client controls Workspace login. Zot maps the
Google `hd` claim to the group used by the shared TTL read/create rules. See
[TTL scratch namespaces](../../../docs/zot-ttl-namespaces.md) for the access policy
and the one-time sign-in to refresh existing identities.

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
The init container waits for the OIDC providers and their ACLs from
`zot-pre` before Zot starts. Missing or invalid initial inputs cause init retries and leave both regular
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

## GitHub Actions image pulls

Jobs from allowlisted repositories and branches can request a short-lived
GitHub OIDC token with `id-token: write` and the audience configured in the OIDC provider.
Trusted events are `push`, `schedule`, and `workflow_dispatch`.

To add a repository or branch, edit `allowedRepos` in [bearer-oidc.yaml](config/bearer-oidc.yaml).
Each key has the form `<GitHub owner ID>:<GitHub repository ID>:<owner>/<repository>`.
Its value lists exact branch refs such as `refs/heads/main`. Roll Zot after `zot-pre` has
applied allowlist changes, since Zot loads OIDC providers at startup.

The workflow sends the token directly as Bearer using `oras cp --from-header`.
The `**` rule grants reads to the mapped workflow group
only with GitHub OIDC claims on each request. More specific rules replace
this policy, including its condition. The `personal/**` and TTL policies
grant access separately. Zot API keys do not carry GitHub OIDC claims.
Private reads for people and robots use the Google Workspace, puller, and
pusher groups. The existing Basic challenge serves htpasswd and API-key clients.
Existing Google users need to sign in with Google once after rollout to
refresh the group used by their browser sessions and API keys.

The personal write policy requires both the `pingcap.com` group and a
case-insensitive match between the full username and `<owner>@pingcap.com`
for `personal/<owner>/<image>`. Existing paths and read permissions stay
unchanged. A bare username or a matching local part at a different domain
does not qualify for the owner grant. For example, `alice@pingcap.com`
can push to `personal/alice/tool`. Neither `alice` nor `alice@example.org`
can write there through this rule.

After rollout, use an allowlisted workflow and branch to verify an image
pull and denied reads under TTL and `personal/**`.

## Operational acceptance and changes

1. Before changing a source, confirm `zot-config-inputs` and `zot-secret` are
   Ready. Do not put credentials in ConfigMaps, Helm values, Git, logs or CI
   artifacts.
2. After a rollout, check `config-init` completed, both regular containers are
   running, Pod Ready and sanitized merger/server logs. Do not dump runtime
   config or Secret data.
3. Check `/v2/` authentication, allowed and denied image operations, OIDC/API-key
   login, representative mirror pulls and COS/Redis connectivity.
4. For subsequent changes, confirm projection, successful publication **and**
   effective server behavior. Restart only with operator authorization where
   required; do not inject invalid configurations into production for testing.

## Cleanup and rollback

To roll back GitHub OIDC, remove the GitHub issuer and restart Zot before
restoring any previous authenticated-user write defaults. ACLs can reload
while the earlier OIDC settings are still active.

The legacy full-config `ExternalSecret/zot-config` and its intermediate
`ExternalSecret/zot-config-secrets` have been removed after production
acceptance. The plain YAML files are now the only configuration sources. The
authentication helper `ExternalSecret/zot-secret`, registry data and PVC remain
in use.

Rollback to the pre-split deployment requires a coordinated GitOps change that
restores the legacy ExternalSecrets and the old Secret-backed chart wiring; do
not revert only one half. Confirm `ExternalSecret/zot-config` is Ready before
the authorized rollback rollout. Never roll back to historical ConfigMap
credential substitution. Do not delete the PVC, registry data or authentication
Secret. Recheck authentication, allowed/denied operations, mirror pulls and
COS/Redis afterward.

## Project ACL operations

Flux zot-pre seeds zot-projects and seven backup slots using IfNotPresent.
Reconciliation skips existing objects. Pruning is disabled. Do not use
ordinary kubectl apply on these seed manifests. Only projects.yaml is projected.
Managed ACLs now live exclusively under `projects/NAME/**`, including nested
names such as `projects/a/b/**`. CLI names remain relative (`a` or `a/b`).
The static `projects/**` rule denies unallocated top-level project namespaces.
No other static rule may live under `projects/`, including wildcard rules.
A more specific child rule replaces its parent's permissions; without a child
rule, the parent policy applies. Creating a child defaults to private without
inheriting members. Retiring a parent does not revoke independent child rules.

The merger checks input ownership, project paths and visibility. Legacy
top-level rules are accepted only as deny tombstones (`policies: []`, with
no other fields). It passes native member policies through unchanged and
runs `zot verify` on the merged candidate before publication. Failure keeps
the prior verified config.

`kubectl zot` validates member types and role limits.
**Direct ConfigMap writes and backup restores bypass these checks.** Zot can
accept syntactically valid policies that grant unintended write access. Restrict direct updates to trusted administrators and review backups
before restoring them.
A cold start requires valid inputs. Old pods can reject the new merge script
until the Helm rollout adds the new projection.

1. Reconcile zot-pre and confirm zot-projects exists before rolling Zot.
   Verify the config-init and config-merge logs and all replica readiness.
2. Bind Role zot-project-manager only to approved registry administrators.
   No operator identity is bound by default. This role allows direct edits
   across all projects. Never delegate it to a single project owner.
3. Use ee-apps/kubectl-zot on an unused test prefix. Check private access
   with a member and an outsider, anonymous and authenticated public pulls,
   member revocation, and denial after retirement. Confirm the original
   personal, mirror and TTL rules still work. Check the ConfigMap survives
   two Flux reconciliations. Verify real requests after each publication.
4. The backup CronJob rotates seven namespace-local copies at 02:17 UTC.
   Check Job completion and the timestamp of the weekday slot. These snapshots
   contain email addresses. Restrict access and export encrypted off-cluster
   copies separately for cluster recovery.

### Project member roles

Users and groups support the same roles. A `reader` can pull, a `writer` can
also create and update images, and a `maintainer` can also delete them.
Kubernetes RBAC controls changes to the project ACL.

Deploy the merger and upgrade operator clients first. Back up the live ACL
securely and preview one grant per approved project. The following example
uses a fictional cluster, project and username.

```sh
umask 077
ctx=example-cluster
project=demo
id=ci:example/demo
kubectl zot --context "$ctx" validate
kubectl zot --context "$ctx" export > projects-before.yaml
kubectl zot --context "$ctx" member list "$project"
kubectl zot --context "$ctx" --dry-run --diff member add "$project" --user "$id" --role reader
```

Use the exact username supplied by Zot. A grant to `--group example-readers`
covers all current and future members of the group. New grants match the
authenticated identity regardless of credential source. They do not inherit
the issuer condition from the less specific `**` rule. Check for other
credentials or mappings that could supply the same identity.

After approval, repeat without `--dry-run` and verify publication, reload and
real pulls. To revoke, use `member remove` with the same selector and omit
`--role`. Check overlapping grants before testing denial. Remove all group and
non-email user entries before downgrading to email-only versions.

### Recovery

Deleting zot-projects can cause Flux to recreate an empty map,
losing project grants and legacy top-level denials. Block registry traffic before restoring
or rolling back. Pause writers. Inspect the snapshot timestamp and compare it
with current permissions. Include every later private or retired prefix as a
deny rule before reopening access. For example, stage a Monday snapshot:

```sh
umask 077
kubectl -n zot get cm zot-projects-mon -o jsonpath='{.data.projects\.yaml}' > restore.yaml
test -s restore.yaml
kubectl -n zot get cm zot-projects -o yaml > current.yaml
yq '.data."projects.yaml" = load_str("restore.yaml")' current.yaml > reviewed.yaml
kubectl -n zot replace --dry-run=server -f reviewed.yaml
```

After review, replace using the same resourceVersion with
`kubectl -n zot replace -f reviewed.yaml`. On conflict, fetch again and review.
Verify the published ACL and access tests before restoring traffic. Never
remove a prefix merely to delete its project. Zot would fall back to the next
matching rule, which may grant access.

### Moving existing projects under projects/

1. Back up the live `zot-projects` ConfigMap, retaining its resourceVersion.
   Inventory any images already pushed and consumers using the old prefix.
   ACL migration does not copy or rename registry data.
2. Retire existing top-level projects with the old CLI before deploying the new
   merger, or the new merger will reject the active legacy rules. Retain their
   explicit deny entries throughout the migration. Confirm publication and
   plan the interruption with users.
3. Merge and reconcile the namespace validation and static `projects/**` deny
   rule in this repository. Confirm merger acceptance before using the new CLI.
4. Install the companion ee-apps CLI. Create each relative project name and
   restore the reviewed memberships. Keep the old deny tombstones. Use
   resourceVersion concurrency protection for any bulk replacement.
5. Verify runtime publication, Zot reload and member/outsider requests. Update
   push/pull addresses to `registry.example.org/projects/NAME/IMAGE:TAG`.

Do not restore a pre-migration snapshot verbatim. Transform its active rules to
`projects/` paths and retain deny entries for old and later private prefixes.
