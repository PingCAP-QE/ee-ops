# Jenkins Git CDN Authentication

This document describes how the Jenkins shared library and the cluster
configuration cooperate when GitHub URLs are routed through git-cdn.

## Architecture

```mermaid
flowchart LR
    P[Same CI pipeline in ci/pipelines]
    L[tipipeline prow.groovy]
    E[Jenkins global environment]
    K[GitHub token broker]
    A[GitHub HTTPS URL]
    G[GCP Jenkins agent]
    T[Tencent Cloud Jenkins agent]
    W[internal-https Gateway\ngit-cdn-qcloud.pingcap.net]
    C[git-cdn pods\nTLS sidecar 8443 -> app 8000]
    H[GitHub]

    P --> L
    E --> L
    K -->|short-lived token on demand| L
    L --> A
    A --> G
    A --> T
    G -->|direct HTTPS| H
    T -->|HTTPS URL rewrite| W
    W -->|TLS, internal-ca leaf| C
    C -->|anonymous public request| H
    C -->|BasicAuth after 401| H
```

JCasC supplies CDN and broker routing settings. The shared library normalizes
GitHub remotes to HTTPS before fetching, even for legacy callers passing SSH IDs.

## Transport encryption

The private checkout path forwards short-lived installation tokens over TLS.

| Hop | Transport |
| --- | --- |
| Jenkins agent → `internal-https` gateway | TLS, `*.pingcap.net` wildcard certificate |
| gateway → git-cdn pod | TLS, re-encrypted by Envoy Gateway (`BackendTLSPolicy`), verified against the cluster-internal CA |
| git-cdn pod: TLS sidecar → git-cdn app | plaintext, but on the pod loopback only |
| git-cdn → GitHub | TLS (`GITSERVER_UPSTREAM=https://github.com/`) |

The pieces live in `apps/tencentcloud/cache/git-cdn/`:

- `certificate.yaml` — `internal-ca`-issued certificate for
  `git-cdn.cache.svc`, mounted into the `tls` sidecar;
- `tls-proxy-config.yaml` + the HelmRelease `postRenderers` — nginx sidecar that
  terminates TLS on 8443 and proxies to the app on `127.0.0.1:8000`, plus the
  Service port it listens on;
- `httproute-internal.yaml` — `git-cdn-qcloud.pingcap.net` on the
  `infra/internal-https` Gateway;
- `backendtlspolicy.yaml` — tells Envoy Gateway to verify and re-encrypt to the
  pod instead of downgrading the second hop to cleartext.

The CA certificate that the gateway verifies against is published by
trust-manager (`infrastructure/tencentcloud/cert-manager/post/internal-ca-bundle.yaml`)
as the `cache/internal-ca` ConfigMap. The CA key never leaves `cert-manager`.

## Authentication flow

```mermaid
sequenceDiagram
    participant Job as Jenkins checkout
    participant Git as Git client
    participant GW as internal-https gateway
    participant CDN as git-cdn (TLS sidecar + app)
    participant GH as GitHub
    participant AP as GIT_ASKPASS (token broker)
    participant TB as github-token-broker

    Job->>Git: fetch git@github.com:org/repo.git
    Git->>Git: insteadOf -> https://git-cdn-qcloud.pingcap.net/org/repo.git
    Git->>GW: anonymous TLS request
    GW->>CDN: TLS request (backed by `cache/internal-ca`)
    CDN->>GH: request without Authorization
    alt public repository
        GH-->>CDN: 200 + Git data
        CDN-->>Git: 200 + Git data
    else private repository, brokered
        GH-->>CDN: 401
        CDN-->>Git: 401
        Git->>AP: request username/password
        AP->>TB: mint an installation token (pod ServiceAccount is the identity)
        TB-->>AP: token for this repository
        Git->>GW: TLS BasicAuth retry
        GW->>CDN: TLS BasicAuth retry
        CDN->>GH: forward BasicAuth
        GH-->>CDN: 200 + Git data
        CDN-->>Git: 200 + Git data
    else private repository, not brokered
        GH-->>CDN: 401
        CDN-->>Git: 401
        Note over Git: no credential is configured, checkout fails loudly
    end
```

Git does not query repository visibility before the request. It first tries
without credentials and invokes `GIT_ASKPASS` only when the HTTP server asks
for credentials, so public repositories never carry one. Private repositories
must be covered by the broker allowlist (`GIT_BROKER_ORGS` / `GIT_BROKER_REPOS`):
the long-lived PAT this path used to send (`github-bot-https`) has been removed,
and there is no fallback that would silently hand a durable token to the cache —
a repository missing from the allowlist fails instead.

## URL behavior

Tencent Cloud (prod and staging) configures the following Git rewrite rules:

```text
https://github.com/       -> https://git-cdn-qcloud.pingcap.net/
git@github.com:            -> https://git-cdn-qcloud.pingcap.net/
ssh://git@github.com/      -> https://git-cdn-qcloud.pingcap.net/
```

The host name carries the cluster. Both clusters run a `*.pingcap.net` internal
gateway, on a different address each, so a cluster-agnostic name would resolve
to one cluster and silently redirect the other cluster's agents across the
network. Tencent Cloud therefore uses `-qcloud`; a GCP instance would use
`-gcp` (GCP has `GIT_CDN_ENABLED=false` today).

`GIT_CDN_URL` must match the rewrite target; the shared library uses it for the
explicit rewrites in `component.checkout*`, while the `url.*.insteadOf` entries
above cover the shell `git` invocations inside the pipelines.

With the CDN disabled, Git fetches directly over HTTPS. Neither path
changes pull request refspecs.

### Legacy TiFlash submodules

Both controllers map `git@github.com:tidbcloud/cloud-storage-engine.git`
directly to the CDN URL for `pingcap/ticse.git`. Git uses the longest matching
prefix once, so AskPass sees the new repository and checkout keeps the pinned
commit. Keep the full SSH prefix including `.git` to limit prefix matches.
Staging still uses the ordinary agent identity.

Run `bash scripts/test_jenkins_git_urls.sh` offline. Once supported TiFlash
refs no longer use this URL, remove the extra pair from both controllers,
decrement each count and retire the legacy test case.

## Credential responsibilities

Public repositories use anonymous HTTPS. For private repositories, the
shared library selects the broker using the original GitHub owner and
repository against `GIT_BROKER_ORGS` and `GIT_BROKER_REPOS`. The broker
authorizes each repository for the calling ServiceAccount. Recursive
submodules require the broker. There is no SSH or PAT fallback.

## Cache and security requirements

The CDN must return 401 for an unauthenticated private repository request.
Returning 404 prevents Git from invoking `GIT_ASKPASS`.

An authenticated private request must not make private Git data available to
later unauthenticated requests from the cache. This must be tested explicitly
before enabling the rewrite for private repositories.

The endpoint is internal-only: the `internal-https` Gateway address
(`10.0.6.5`) is not reachable from outside the corporate network, and no
external Gateway route points at git-cdn.

The plaintext listener no longer has a service: the app still listens on
`127.0.0.1:8000` inside the pod, which is where the TLS sidecar proxies to, but
the Service only publishes `https:8443`. The chart's `helm test` hook was moved
to the TLS port for the same reason, so a release cannot reintroduce a plaintext
endpoint without failing.

## Rollout and rollback

1. Deploy the shared library and confirm both controllers load the new version.
2. Verify an anonymous primary fetch and a broker-backed private dependency.
   Check for successful submodules and no SSH agent activation.
3. Drain builds using the previous library before removing the Tencent Jenkins
   SSH ExternalSecret. Verify the alias disappears from both controllers.
4. If the old library is needed again, restore the ExternalSecret first.

Rollback is performed by setting `GIT_CDN_ENABLED=false` and removing the
three Tencent rewrite entries. Jenkins then returns to direct HTTPS
behavior without changing the CI pipeline files.

Going back to the plaintext cache is deliberately not a one-line rollback any
more: the port, the PAT and the host name are gone. Restoring it means
re-adding the Service port, the `github-bot-https` ExternalSecret and
`GIT_HTTP_CREDENTIALS_ID`, which is the review this change exists to prevent.
