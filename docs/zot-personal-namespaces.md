# zot `personal/**` namespaces (tencentcloud)

Users in the `pingcap.com` Google Workspace can publish images under
`cr.pingcap.net/personal/<email-local-part>/...`. For example,
`alice@pingcap.com` can push `cr.pingcap.net/personal/alice/my-tool:test`.
The repository path uses the lowercase email local part.

## Access policy

The [Zot ACL](../apps/tencentcloud/zot/config/access-control.yaml) grants
`read` across `personal/**` to the Workspace group and the existing
`pullers` and `pushers` groups. A separate rule grants Workspace users
`create`, `update` and `delete` under their own prefix. The rule also lists
`read` as required by Zot.

```cel
req.repository.startsWith('personal/' + req.user.username.split('@')[0].lowerAscii() + '/')
```

For example, Alice can pull from `personal/bob/...` and write to
`personal/alice/...`. A push to Bob's directory returns `403`. GitHub
Actions and anonymous requests have no access to `personal/**`. Zot's
global administrator policy also applies to these repositories.

## Publish an image

1. Sign in to Zot with Google. Zot maps the signed `hd` claim to the Workspace
   group and saves it with the identity.
2. Use your Zot API key as the Docker password and your Google email as the
   username. Sign in with Google again if the key was created before group
   mapping was enabled. The sign-in refreshes the saved group for the existing
   key.
3. Tag and push the image to your own directory.

   ```bash
   docker tag my-tool:test cr.pingcap.net/personal/alice/my-tool:test
   docker push cr.pingcap.net/personal/alice/my-tool:test
   ```

For a failed push, check the email used for Docker login, the Workspace group
refreshed by Google sign-in, and the lowercase directory name. An ownership
mismatch returns `403` with the policy message `only your personal namespace`.
