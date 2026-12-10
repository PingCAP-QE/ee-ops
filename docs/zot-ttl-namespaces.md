# zot `ttl-*` scratch namespaces (tencentcloud)

`cr.pingcap.net` exposes three auto-expiring, shared image prefixes, modelled on
[ttl.sh](https://ttl.sh):

| Prefix | Retention |
|---|---|
| `ttl-1h/**` | tags pushed within the last 1 hour |
| `ttl-1d/**` | tags pushed within the last 24 hours |
| `ttl-1w/**` | tags pushed within the last 168 hours |

Employees can use these namespaces for throwaway test images. The access policy
lives in [access-control.yaml](../apps/tencentcloud/zot/config/access-control.yaml).

## Access

The Google OAuth client is an Internal-type app in the `pingcap.com` Workspace.
Zot maps the signed Google `hd` claim to a group. The TTL policies grant
`read` and `create` to that group, so Workspace users can pull images and push
new tags. Robot users and GitHub Actions identities receive no TTL access.
The global administrator policy also applies to these repositories.

The group is stored when a user signs in to Zot. Existing users should sign in
with Google once after rollout to populate the group for browser sessions and
existing Zot API keys. This group also authorizes reads from private
repositories outside the TTL namespaces. Docker still uses the Zot API key with the user's email.

Ordinary Workspace members can push a new tag and pull it. Retention and GC
remove expired tags with the intervals above. Create a new tag for each push.
