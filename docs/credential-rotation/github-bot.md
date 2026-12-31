# GitHub bot credentials (`github-bot-*`) rotation

This document covers the long-lived credentials of the GitHub **machine user**
`ti-chi-bot` used by CI/CD: the classic PAT and the SSH key. Both are stored in
GCP Secret Manager and both are rotated the same way.

It does not cover the GitHub **App** `ti-chi-bot` (App ID `214286`): its private
key is a different credential class with a different rotation shape, see
[`github-app.md`](github-app.md).

## Source of truth

GCP Secret Manager in project `pingcap-testing-account` is the source of truth.
External Secrets Operator (ESO) syncs the values into Kubernetes. Do not edit
the Kubernetes Secrets directly unless the secret is explicitly documented as
manual.

After changing a Secret Manager value, force the relevant `ExternalSecret` to
reconcile instead of waiting for the one-hour refresh:

```bash
kubectl -n <namespace> annotate externalsecret <name> \
  force-sync="$(date +%s)" --overwrite
```

## PAT

The org-wide bot PAT is a classic token with these scopes:

```text
admin:org, admin:repo_hook, notifications, project, repo,
user, workflow
```

It is stored under these canonical secrets:

| Secret Manager secret | Consumer |
|---|---|
| `github-bot-token` | Tekton `ee-cd/github` and `github-pat-secret`; Jenkins; `tibuild/v2-config`; Prow control plane `prow/prow-github` |
| `tidbx-delivery-github-issue` | Tekton `ee-cd/image-delivery-notify-config-tidbx` (`dev_github_token` and `prod_github_token`) |

The former `gcp_prow_github_pat` copy is no longer used; `prow-github` reads
`github-bot-token` directly.

The org-wide PAT must not be mounted into namespaces that run untrusted or
unauthenticated code. `chatops-lark` used to hold a copy as the `github` Secret
for the GitHub MCP tool; that tool has been removed and the ExternalSecret is
deleted with it, so the namespace no longer materialises this token at all. If a
`github` Secret shows up there again, that is a regression, not a fix — and if a
tool needs such a token again, it has to ship with its own scoped credential in
the same change instead of mounting `github-bot-token`.

## SSH key

The canonical secret is `github-bot-ssh-rsa-json`. Despite the name, its
current value is an Ed25519 key. The JSON object must keep the keys
`ssh-privatekey` and `ssh-publickey`.

Consumers:

- GKE Tekton `ee-cd/github-ssh-secret`
- GCP Jenkins beta only `github-bot-ssh` and `github-sre-bot-ssh`

GitHub server keys rotate separately from the bot key pair. Verify replacement
fingerprints against [GitHub's published keys](https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/githubs-ssh-key-fingerprints).
Update Jenkins `approvedHostKeys` and the GKE Tekton ExternalSecret's
`known_hosts` together. After ESO refreshes, verify the published fingerprints
with the command below. If a pin was copied incorrectly, correct it in Git
and wait for sync before retrying jobs. Keep strict checking enabled.

```bash
kubectl -n ee-cd get secret github-ssh-secret -o jsonpath='{.data.known_hosts}' | base64 -d | ssh-keygen -lf -
```

Prow uses HTTPS for checkout. For private repositories, use the Token Broker.
Keep the org SSH key out of `prow-test-pods`.

### One-time cleanup of the legacy Prow copy

The former ExternalSecret used `creationPolicy: Merge`, so pruning it leaves the
target Secret behind. After `prow-post` reconciles, confirm the ExternalSecret
is gone and the SSH policy denies the legacy clonerefs mount. Check that no
active ProwJob or Pod references the key, then remove only the retained GCP
copy in `prow-test-pods` and verify it stays absent. Keep the shared Secret
Manager key and the Tekton and Jenkins copies in place.

## Rotation procedure

Cadence: yearly, or immediately on any suspicion of exposure. The PAT carries an
expiry, so start two weeks before it lapses; the SSH key has no expiry and is
rotated on the same yearly slot.

### 1. Create the new credentials

Create a new classic PAT in the `ti-chi-bot` account with the same scopes and
a one-year expiry. Keep the old token active.

```bash
ssh-keygen -t ed25519 -C "ti-chi-bot@github.com" \
  -f ~/.ssh/ti-chi-bot-$(date +%Y%m%d) -N ""
```

Add the public key to the account, then verify both new credentials:

```bash
curl -s -H "Authorization: Bearer $NEW_PAT" https://api.github.com/user \
  | jq '{login,type}'
ssh -T -i ~/.ssh/ti-chi-bot-$(date +%Y%m%d) \
  -o IdentitiesOnly=yes -o BatchMode=yes git@github.com
```

### 2. Update Secret Manager

```bash
printf '%s' "$NEW_PAT" \
  | gcloud secrets versions add github-bot-token \
      --project=pingcap-testing-account --data-file=-

gcloud secrets versions access latest --secret=tidbx-delivery-github-issue \
    --project=pingcap-testing-account \
  | jq --arg t "$NEW_PAT" '.dev_github_token=$t | .prod_github_token=$t' \
  | gcloud secrets versions add tidbx-delivery-github-issue \
      --project=pingcap-testing-account --data-file=-

jq -n --rawfile priv ~/.ssh/ti-chi-bot-$(date +%Y%m%d) \
      --rawfile pub ~/.ssh/ti-chi-bot-$(date +%Y%m%d).pub \
  '{ "ssh-privatekey": $priv, "ssh-publickey": $pub }' \
  | gcloud secrets versions add github-bot-ssh-rsa-json \
      --project=pingcap-testing-account --data-file=-
```

### 3. Force ESO reconciliation

GCP cluster:

```bash
for item in \
  ee-cd/github ee-cd/github-pat-secret ee-cd/github-ssh-secret \
  ee-cd/image-delivery-notify-config-tidbx \
  jenkins/github-bot-https jenkins/github-bot-token \
  jenkins/github-pr-diff-token jenkins/github-bot-ssh \
  jenkins/github-sre-bot-ssh \
  tibuild/v2-config \
  prow/prow-github; do
  ns=${item%%/*}; name=${item#*/}
  kubectl -n "$ns" annotate externalsecret "$name" \
    force-sync="$(date +%s)" --overwrite
done
```

On TKE, omit all `jenkins/*` and Prow entries. Tencent Cloud Jenkins uses
anonymous HTTPS and the GitHub token broker for GitHub checkout.

### 4. Restart consumers that cache the value at startup

```bash
kubectl -n prow rollout restart \
  deploy/prow-jenkins-operator-0 deploy/prow-jenkins-operator-1 \
  deploy/prow-ti-community-cherrypicker
```

`tibuild-v2` reloads its config (including the GitHub client) every 30 seconds;
Jenkins uses the Kubernetes credentials provider; Tekton reads the Secret when a
new PipelineRun starts. None of them require a restart.

### 5. Verify

- ESO reports `Ready=True` with a fresh `refreshTime`.
- The token hash in `ee-cd/github` matches the new PAT.
- The SSH fingerprint in `ee-cd/github-ssh-secret` matches the new key.
- Prow can trigger a small Jenkins job and a cherry-pick on a canary PR.
- `tibuild-v2` can run a devbuild or hotfix without 401s.
- A Tekton canary PipelineRun can clone/push through
  `github-pat-secret` / `github-ssh-secret`.

### 6. Revoke the old credentials

After the verification window:

1. Delete the old PAT in GitHub.
2. Delete the old SSH keys from the account. Verify with `ssh -T` that they
   return `Permission denied (publickey)`.
3. Disable the old Secret Manager versions:

   ```bash
   gcloud secrets versions disable <old> --secret=github-bot-token \
     --project=pingcap-testing-account
   gcloud secrets versions disable <old> --secret=github-bot-ssh-rsa-json \
     --project=pingcap-testing-account
   ```

4. Remove any local OAuth session for the bot account:

   ```bash
   gh auth logout -u ti-chi-bot
   ```

## Cleanup notes

- `prod2_tibuild_v1_config_yaml` is no longer used after the prod2 tibuild v1
  deployment is removed. Delete the Secret Manager secret after Flux prunes the
  deployment.
- `gcp_prow_github_pat` can be deleted after `prow-github` has reconciled from
  `github-bot-token`.
- `prod2_jenkins_beta_github_json` and `prod2_tibuild_v2_config_yaml` were
  stale copies and have been deleted.
