# Authentication of the `ee-cd` EventListeners

`ee-cd` is the GCP Tekton instance: every EventListener in it turns an HTTP
request into a PipelineRun or TaskRun that runs with the namespace's release
credentials (`github-bot-token`, `github-ssh-secret`, `image-release-cred`,
`ga-offline-package-s3`, ...). An unauthenticated request is therefore enough to
start that work.

NetworkPolicy is not an enforced boundary on this cluster
(`docs/github-token-broker-https.md`), so "the Service is a ClusterIP" is not an
authentication argument either: any Pod in the cluster can POST to it. This page
records which listeners verify their sender and which do not, so the gap stays
visible instead of being discovered again.

`scripts/check_ee_cd_eventlistener_auth.sh` enforces the inventory: a trigger
group counts as authenticated only when it runs a `github`/`gitlab`/`bitbucket`
interceptor **with a `secretRef`** (an HMAC over the raw body). A CEL filter that
matches a header or a body field does not count — the body is
attacker-controlled. The guard fails when an undeclared group accepts
unauthenticated requests, when a declaration goes stale, or when the declaration
has no reason.

| Listener | Group | Verifies the sender | What a forged request can do |
| :--- | :--- | :--- | :--- |
| `github` | `github-pr`, `github-pr-review`, ... | yes — `github` interceptor with `el-github-webhook` | n/a |
| `tibuild` | `tibuild-fake-github-pr`, ... | yes — `github` interceptor with `el-tibuild-webhook` (see the header comment in `el-tibuild.yaml`) | n/a |
| `harbor` | `harbor-image-pushed` | **no** — CEL allowlist over `resource_url`/`repo_full_name`/`tag` | start a `pingcap/ctl`-style package build for an allow-listed component |
| `notify` | `notify`, `request-build` | **no** — CEL filter on `ce-type`/`ce-source` | start the tidbx image-delivery notification TaskRun (or a future `request-build` trigger) |

The two unauthenticated listeners are declared in their own manifests:

```yaml
metadata:
  annotations:
    tekton.pingcap.net/unauthenticated-groups: "harbor-image-pushed"
    tekton.pingcap.net/unauthenticated-reason: >
      ...
```

## Why they cannot be fixed here

- **`harbor`**: the sender is Harbor, which has no HMAC option. A fixed
  `Authorization` header is not a substitute — the header is attacker-controlled
  in exactly the same way as the body, and a value written in this public
  repository is not a secret. Closing it needs one of:
  - posting through the Gateway with a route-level authentication policy, or
  - an HMAC-capable sender in front of Harbor.
- **`notify`**: the producer is not defined in this repository or in
  `PingCAP-QE/ci`; the events are not sent by `tibuild-v2` (which does sign its
  `el-tibuild` events with `gcp_tibuild_cloudevent_hmac`). Closing it needs the
  producer to sign the body with the same GitHub-style
  `X-Hub-Signature-256` scheme, after which the group gets the same `github`
  interceptor as `el-tibuild`.

Until then, the blast radius is limited by the CEL allowlists in
`PingCAP-QE/ci` (`tekton/v1/triggers/`), which pin the components and the
derived git ref; the guard makes sure that stays the only unauthenticated
surface.
