# zot `ttl-*` scratch namespaces (tencentcloud)

`cr.pingcap.net` exposes three auto-expiring, shared image prefixes, modelled on
[ttl.sh](https://ttl.sh):

| Prefix | Retention |
|---|---|
| `ttl-1h/**` | tags pushed within the last 1 hour |
| `ttl-1d/**` | tags pushed within the last 24 hours |
| `ttl-1w/**` | tags pushed within the last 168 hours |

They exist so any employee can push a throwaway image for a test without asking
for a repository, and it disappears by itself. The design was introduced in
#2213 and the policy lives in
`apps/tencentcloud/zot/pre/external-secrets.yaml` under
`http.accessControl.repositories`.

## Who can authenticate

The only human login path is Google OIDC. The OAuth client is an
**Internal-type app in the `pingcap.com` Workspace**, so only company employees
can complete login. The OAuth client is the allowlist for human sign-ins.

Consequently, whenever this repository or a scanner says "any authenticated
identity" for this registry, it means **any employee**, not any Google account
on the internet.

## Authorization

On Google sign-in, Zot maps the signed `hd` claim into its stored groups.
Signing in again refreshes the group for browser sessions and existing API
keys. The TTL repositories still grant read/create through `defaultPolicy`
for authenticated identities.

## Shared *create* is the point; overwrite is not

```json
"ttl-1h/**": { "anonymousPolicy": [], "defaultPolicy": ["read", "create"] }
```

- `read` + `create`: any employee can push a **new** tag, and pull it.
- `update` is **not** granted, so a tag that already exists cannot be
  overwritten (zot's documented way of making tags immutable:
  <https://zotregistry.dev/v2.1.18/articles/immutable-tags/>). Repush with a new
  tag instead.
- `delete` is not granted either; retention/GC removes expired tags.
- Anonymous access is empty since the anonymous-read removal in 2026-11
  (`8f92f2a7`); unauthenticated clients get `401`.

Cross-tenant *read* of `ttl-*` is deliberate: these are public scratch names,
and nothing in `ee-ops`, `ci`, `ee-apps` or `artifacts` consumes them by mutable
tag. If a workload ever starts pulling `ttl-*` images, revisit this: a shared
prefix is fine for a test image, not for something a deployment trusts.

## Not the same as `**`

The catch-all `**` policy still grants `read` to every employee. That is the
normal registry-read behaviour and is tracked separately from the `ttl-*`
scratch namespaces.
