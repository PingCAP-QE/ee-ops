# External Secrets access by namespace

On GKE each namespace uses its own `ee-gcp-sm-<namespace>` store and
a dedicated Workload Identity reader in infra. Each reader needs secret-level
access to the keys listed for that namespace. See the
[reader rollout and IAM checks](gke-secret-readers.md). Access is shared by
consumers within a namespace.

TKE and prod2 still use the shared `ee-gcp-sm` store with static credentials.
The tables record requested keys. The cloud credential can read more than
these keys until its IAM grants are narrowed.

The prepared Dashboard `ci-dashboard-api-clients` consumer contains **only
server-side hashes, UTC expiries and exact permissions**, not raw API keys.
Caller-owned raw-key Secrets require separately reviewed per-caller read IAM;
this broad store inventory does not establish that isolation. See the
[prepare-only activation and rotation gates](credential-rotation/dashboard-api-key.md).

## How the matrix is produced

`scripts/eso-scope-inventory.sh` walks the Flux Kustomization tree of every
cluster (`clusters/<cluster>` → nested `Kustomization` objects) and renders each
path the way kustomize-controller does:

- kustomize `namespace:` transforms,
- Flux `spec.targetNamespace`,
- Flux `postBuild.substitute` variables (for example the `TEST_PODS_NAMESPACE`
  substitution that gives the Prow PR-job manifests their namespace).

It then reads namespace restrictions from the rendered stores and
joins it with the `ExternalSecret` objects that reference it. Paths applied by a
source other than the in-repo `flux-system` GitRepository are not built, and a
manifest that is reconciled twice is counted once.

Regenerate and commit the block below after touching ExternalSecrets or a
namespace allowlist:

```bash
scripts/eso-scope-inventory.sh --write
```

`scripts/eso-scope-inventory.sh --check` fails when the committed block differs
from a fresh render; CI runs it for every pull request that can change the
result. The table is intentionally generated, so a new namespace or secret shows
up as a reviewable diff instead of silently widening the blast radius.

## Reading the tables

- **Allowlisted namespaces** are the union of the store namespace restrictions.
- **Consuming namespaces** have at least one rendered ExternalSecret referencing
  a tracked store. On GKE every reference must name that namespace's own store.
- **Namespaces without consumers** are allowed to use a store but have no
  matching consumer in the rendered tree.
- **Trust domain** groups related consumers for reporting. Each GKE namespace
  remains an independent authorization boundary.
- **Counts** — the `ExternalSecrets` column counts objects, so the same
  ExternalSecret name in two namespaces counts twice. The secret column counts
  distinct GCP secret names, and one ExternalSecret may pull several, so the two
  columns are not comparable with each other.

<!-- BEGIN GENERATED: eso-scope (scripts/eso-scope-inventory.sh) -->
### Summary

| Cluster | Allowlisted namespaces | Consuming namespaces | Namespaces without consumers | ExternalSecrets | Distinct GCP secrets |
| :--- | ---: | ---: | ---: | ---: | ---: |
| `gcp` | 22 | 22 | 0 | 79 | 59 |
| `tencentcloud` | 17 | 17 | 0 | 37 | 36 |
| `prod2` | 6 | 6 | 0 | 12 | 22 |
| **Total** | **45** | **45** | **0** | **128** | **91** |

### Consumers by namespace

#### `gcp`

| Namespace | Trust domain | ExternalSecrets | GCP secret names |
| :--- | :--- | ---: | :--- |
| `apps` | CORE | 7 | `ci-dashboard-api-clients`, `ci-dashboard-utilization-allowed-emails`, `gcp_ci_dashboard_kafka_password`, `gcp_cost_insight_azure_utilization_daily_kafka_password`, `gcp_kafka_cluster_ca`, `google-oauth2-client-ee-apps` |
| `chatops-lark` | APP | 1 | `gcp_chatops_lark_json` |
| `cs` | APP | 2 | `gcp_cloudevents_kafka_password`, `gcp_cloudevents_lark_app_secret`, `gcp_cloudevents_test_case_run_dsn`, `gcp_kafka_cluster_ca` |
| `dl` | APP | 4 | `gcp_dl_config_json`, `gcp_dl_delivery_policy_json`, `gcp_dl_delivery_tidb_json`, `google-oauth2-client-ee-apps` |
| `dl-approval` | APP | 3 | `gcp_dl_approval_config_json`, `gcp_dl_approval_tidb_json`, `google-oauth2-client-ee-apps` |
| `ee-authz` | CORE | 2 | `ee-authzd-config`, `ee-openfga-backend` |
| `ee-cd` | CI | 8 | `ga_offline_pkg_s3_json`, `gcp_dockerconfig_json_ee-releaser`, `gcp_prow_github_app_webhook_hmac`, `gcp_sa_json_ee-releaser`, `gcp_tibuild_cloudevent_hmac`, `github-bot-ssh-rsa-json`, `github-bot-token`, `github-bot-username`, `tidbx-delivery-github-issue` |
| `flux-system` | CORE | 1 | `tencentcloud_ci_terraform_creds` |
| `github-token-broker` | CORE | 2 | `gha__system__github_app_private_key`, `github-token-broker-policy` |
| `infra` | CORE | 2 | `gcp_wildcard_pingcap_net_cert_json`, `gcp_wildcard_tidb_net_cert_json` |
| `jenkins` | JENKINS | 12 | `gcp_jenkins_cache_s3_json`, `github-bot-ssh-rsa-json`, `github-bot-token`, `github-bot-username`, `google-oauth2-client-jenkins`, `prod2_jenkins_beta_codecov_tokens_json`, `prod2_jenkins_beta_ks3util_config` |
| `jenkins-pd` | JENKINS-AGENTS | 1 | `ci_registry_auth_dockerconfig_json` |
| `jenkins-ticdc` | JENKINS-AGENTS | 1 | `ci_registry_auth_dockerconfig_json` |
| `jenkins-tidb` | JENKINS-AGENTS | 1 | `ci_registry_auth_dockerconfig_json` |
| `jenkins-tiflash` | JENKINS-AGENTS | 1 | `ci_registry_auth_dockerconfig_json` |
| `jenkins-tiflow` | JENKINS-AGENTS | 1 | `ci_registry_auth_dockerconfig_json` |
| `jenkins-tikv` | JENKINS-AGENTS | 1 | `ci_registry_auth_dockerconfig_json` |
| `kafka` | APP | 3 | `gcp_ci_dashboard_kafka_password`, `gcp_cloudevents_kafka_password`, `gcp_cost_insight_azure_utilization_daily_kafka_password` |
| `prow` | CI | 8 | `gcp_gcs_sa_json`, `gcp_prow_external_clusters_kubeconfig`, `gcp_prow_github_app_json`, `gcp_prow_github_app_oauth_cookie_secret`, `gcp_prow_github_app_webhook_hmac`, `gcp_prow_jenkins_operator_0_auth_json`, `gcp_prow_jenkins_operator_1_auth_json`, `gcp_prow_openai_json`, `github-bot-token` |
| `prow-test-pods` | CI | 9 | `gcp_ci_smtp_config_json`, `gcp_codecov_tokens_json`, `gcp_gcs_sa_json`, `gcp_prow_ci_job_params_flattened`, `gcp_prow_docs_cn_s3_json`, `prow-community-lifecycle-repositories`, `prow-flaky-cse-repository`, `tencentcloud_ci_terraform_creds` |
| `tekton-pipelines` | CI | 1 | `google-oauth2-client-ee-apps` |
| `tibuild` | APP | 8 | `gcp_dockerconfig_json_ee-releaser`, `gcp_sa_json_ee-releaser`, `gcp_tibuild_cloudevent_hmac`, `github-bot-token`, `github__ti_security_bot__pat`, `google-oauth2-client-ee-apps`, `gsa__onboarding__config`, `gsa__onboarding__invitation_pat`, `gsa__onboarding__management_pat`, `tcms_public_api_json`, `tibuild_v2_dsn`, `tibuild_v2_lark_app_id`, `tibuild_v2_lark_app_secret`, `tidbcloud_ops_api_dev_json`, `tidbcloud_ops_api_prod_json` |

#### `tencentcloud`

| Namespace | Trust domain | ExternalSecrets | GCP secret names |
| :--- | :--- | ---: | :--- |
| `arc-runners` | CI | 1 | `arc__org__pingcap-qe__github_app_installation_id`, `gha__system__github_app_id`, `gha__system__github_app_private_key` |
| `cache` | APP | 3 | `ci_registry_auth_dockerconfig_json`, `tencentcloud_common_creds_json`, `tencentcloud_kellnr_admin_json` |
| `cs` | APP | 2 | `tencentcloud_cloudevents_kafka_password`, `tencentcloud_kafka_cluster_ca`, `tencentcloud_test_case_run_dsn` |
| `ee-cd` | CI | 1 | `tencentcloud_ci_dashboard_db_json` |
| `github-token-broker` | CORE | 2 | `gha__system__github_app_private_key`, `github-token-broker-policy` |
| `infra` | CORE | 2 | `gcp_wildcard_pingcap_net_cert_json`, `gcp_wildcard_tidb_net_cert_json` |
| `jenkins` | JENKINS | 6 | `google-oauth2-client-jenkins`, `tencentcloud_common_creds_json`, `tencentcloud_jenkins_artifact_s3_json`, `tencentcloud_jenkins_cache_s3_json`, `tencentcloud_jenkins_codecov_tokens_json` |
| `jenkins-pd` | JENKINS-AGENTS | 1 | `ci_registry_auth_dockerconfig_json` |
| `jenkins-ticdc` | JENKINS-AGENTS | 1 | `ci_registry_auth_dockerconfig_json` |
| `jenkins-tidb` | JENKINS-AGENTS | 1 | `ci_registry_auth_dockerconfig_json` |
| `jenkins-tiflash` | JENKINS-AGENTS | 1 | `ci_registry_auth_dockerconfig_json` |
| `jenkins-tiflow` | JENKINS-AGENTS | 1 | `ci_registry_auth_dockerconfig_json` |
| `jenkins-tikv` | JENKINS-AGENTS | 1 | `ci_registry_auth_dockerconfig_json` |
| `kafka` | APP | 1 | `tencentcloud_cloudevents_kafka_password` |
| `prow-test-pods` | CI | 7 | `ci_registry_auth_dockerconfig_json`, `gcp_ci_smtp_config_json`, `gcp_codecov_tokens_json`, `gcp_gcs_sa_json`, `gcp_prow_ci_job_params_flattened`, `gcp_prow_docs_cn_s3_json`, `prow-flaky-cse-repository` |
| `tibuild` | APP | 3 | `gcp_dockerconfig_json_ee-releaser`, `gcp_sa_json_ee-releaser`, `github-bot-token`, `tibuild_v2_dsn`, `tibuild_v2_lark_app_id`, `tibuild_v2_lark_app_secret`, `tidbx-ops-client-tibuild-v2-basic-auth` |
| `zot` | APP | 3 | `google-oauth2-client-zot`, `tencentcloud_common_creds_json`, `tencentcloud_zot_htpasswd`, `tencentcloud_zot_redis_password`, `tencentcloud_zot_s3_json`, `tencentcloud_zot_sessionKeys_json`, `tencentcloud_zot_sync_auth_credentials_json` |

#### `prod2`

| Namespace | Trust domain | ExternalSecrets | GCP secret names |
| :--- | :--- | ---: | :--- |
| `arc-runners` | single store | 1 | `arc__repo__pingcap__tiup__github_app_installation_id`, `gha__system__github_app_id`, `gha__system__github_app_private_key` |
| `dl` | single store | 2 | `prod2_dl_config_json`, `prod2_publisher_worker_dockerconfig_json` |
| `infra` | single store | 1 | `gcp_wildcard_pingcap_net_cert_json` |
| `tibuild` | single store | 4 | `gcp_sa_json_ee-releaser`, `github-bot-token`, `prod2_ee-releasor_dockerconfig_json`, `tibuild_v2_dsn`, `tibuild_v2_lark_app_id`, `tibuild_v2_lark_app_secret`, `tibuild_v2_lark_channels`, `tiup-prod-mirror-url`, `tiup-prod-private-key-json`, `tiup-staging-mirror-url`, `tiup-staging-private-key-json` |
| `tirelease` | single store | 1 | `tirelease-tibuild-sa-key_json`, `tirelease_secret_json` |
| `zot` | single store | 3 | `prod2_zot_redis_password`, `prod2_zot_s3`, `prod2_zot_sync_auth_credentials_json` |

### Planned trust domains

`gcp` uses one `ee-gcp-sm-<namespace>` store per consumer namespace. The trust domain labels above do not confer shared access.

#### `tencentcloud`

| Domain | Target store | Namespaces | ExternalSecrets | Distinct GCP secrets |
| :--- | :--- | :--- | ---: | ---: |
| CORE | `ee-gcp-sm` | `github-token-broker`, `infra` | 4 | 4 |
| CI | `ee-gcp-sm-ci-app` | `arc-runners`, `ee-cd`, `prow-test-pods` | 9 | 11 |
| JENKINS | `ee-gcp-sm-ci-app` | `jenkins` | 6 | 5 |
| JENKINS-AGENTS | `ee-gcp-sm-ci-app` | `jenkins-pd`, `jenkins-ticdc`, `jenkins-tidb`, `jenkins-tiflash`, `jenkins-tiflow`, `jenkins-tikv` | 6 | 1 |
| APP | `ee-gcp-sm-ci-app` | `cache`, `cs`, `kafka`, `tibuild`, `zot` | 12 | 19 |

`prod2` keeps a single store; 6 namespaces, 22 distinct secret names.

The same store keeps the organisation-wide GitHub App private key (`gha__system__github_app_private_key`) readable from `arc-runners`, so narrowing this store's GCP IAM does not reduce that key's reach: it needs a separate store or an explicit accepted risk.

### Secret index

| GCP secret | Cluster | Namespaces that can read it |
| :--- | :--- | :--- |
| `arc__org__pingcap-qe__github_app_installation_id` | `tencentcloud` | `arc-runners` |
| `arc__repo__pingcap__tiup__github_app_installation_id` | `prod2` | `arc-runners` |
| `ci-dashboard-api-clients` | `gcp` | `apps` |
| `ci-dashboard-utilization-allowed-emails` | `gcp` | `apps` |
| `ci_registry_auth_dockerconfig_json` | `gcp` | `jenkins-pd`, `jenkins-ticdc`, `jenkins-tidb`, `jenkins-tiflash`, `jenkins-tiflow`, `jenkins-tikv` |
| `ci_registry_auth_dockerconfig_json` | `tencentcloud` | `cache`, `jenkins-pd`, `jenkins-ticdc`, `jenkins-tidb`, `jenkins-tiflash`, `jenkins-tiflow`, `jenkins-tikv`, `prow-test-pods` |
| `ee-authzd-config` | `gcp` | `ee-authz` |
| `ee-openfga-backend` | `gcp` | `ee-authz` |
| `ga_offline_pkg_s3_json` | `gcp` | `ee-cd` |
| `gcp_chatops_lark_json` | `gcp` | `chatops-lark` |
| `gcp_ci_dashboard_kafka_password` | `gcp` | `apps`, `kafka` |
| `gcp_ci_smtp_config_json` | `gcp` | `prow-test-pods` |
| `gcp_ci_smtp_config_json` | `tencentcloud` | `prow-test-pods` |
| `gcp_cloudevents_kafka_password` | `gcp` | `cs`, `kafka` |
| `gcp_cloudevents_lark_app_secret` | `gcp` | `cs` |
| `gcp_cloudevents_test_case_run_dsn` | `gcp` | `cs` |
| `gcp_codecov_tokens_json` | `gcp` | `prow-test-pods` |
| `gcp_codecov_tokens_json` | `tencentcloud` | `prow-test-pods` |
| `gcp_cost_insight_azure_utilization_daily_kafka_password` | `gcp` | `apps`, `kafka` |
| `gcp_dl_approval_config_json` | `gcp` | `dl-approval` |
| `gcp_dl_approval_tidb_json` | `gcp` | `dl-approval` |
| `gcp_dl_config_json` | `gcp` | `dl` |
| `gcp_dl_delivery_policy_json` | `gcp` | `dl` |
| `gcp_dl_delivery_tidb_json` | `gcp` | `dl` |
| `gcp_dockerconfig_json_ee-releaser` | `gcp` | `ee-cd`, `tibuild` |
| `gcp_dockerconfig_json_ee-releaser` | `tencentcloud` | `tibuild` |
| `gcp_gcs_sa_json` | `gcp` | `prow`, `prow-test-pods` |
| `gcp_gcs_sa_json` | `tencentcloud` | `prow-test-pods` |
| `gcp_jenkins_cache_s3_json` | `gcp` | `jenkins` |
| `gcp_kafka_cluster_ca` | `gcp` | `apps`, `cs` |
| `gcp_prow_ci_job_params_flattened` | `gcp` | `prow-test-pods` |
| `gcp_prow_ci_job_params_flattened` | `tencentcloud` | `prow-test-pods` |
| `gcp_prow_docs_cn_s3_json` | `gcp` | `prow-test-pods` |
| `gcp_prow_docs_cn_s3_json` | `tencentcloud` | `prow-test-pods` |
| `gcp_prow_external_clusters_kubeconfig` | `gcp` | `prow` |
| `gcp_prow_github_app_json` | `gcp` | `prow` |
| `gcp_prow_github_app_oauth_cookie_secret` | `gcp` | `prow` |
| `gcp_prow_github_app_webhook_hmac` | `gcp` | `ee-cd`, `prow` |
| `gcp_prow_jenkins_operator_0_auth_json` | `gcp` | `prow` |
| `gcp_prow_jenkins_operator_1_auth_json` | `gcp` | `prow` |
| `gcp_prow_openai_json` | `gcp` | `prow` |
| `gcp_sa_json_ee-releaser` | `gcp` | `ee-cd`, `tibuild` |
| `gcp_sa_json_ee-releaser` | `tencentcloud` | `tibuild` |
| `gcp_sa_json_ee-releaser` | `prod2` | `tibuild` |
| `gcp_tibuild_cloudevent_hmac` | `gcp` | `ee-cd`, `tibuild` |
| `gcp_wildcard_pingcap_net_cert_json` | `gcp` | `infra` |
| `gcp_wildcard_pingcap_net_cert_json` | `tencentcloud` | `infra` |
| `gcp_wildcard_pingcap_net_cert_json` | `prod2` | `infra` |
| `gcp_wildcard_tidb_net_cert_json` | `gcp` | `infra` |
| `gcp_wildcard_tidb_net_cert_json` | `tencentcloud` | `infra` |
| `gha__system__github_app_id` | `tencentcloud` | `arc-runners` |
| `gha__system__github_app_id` | `prod2` | `arc-runners` |
| `gha__system__github_app_private_key` | `gcp` | `github-token-broker` |
| `gha__system__github_app_private_key` | `tencentcloud` | `arc-runners`, `github-token-broker` |
| `gha__system__github_app_private_key` | `prod2` | `arc-runners` |
| `github-bot-ssh-rsa-json` | `gcp` | `ee-cd`, `jenkins` |
| `github-bot-token` | `gcp` | `ee-cd`, `jenkins`, `prow`, `tibuild` |
| `github-bot-token` | `tencentcloud` | `tibuild` |
| `github-bot-token` | `prod2` | `tibuild` |
| `github-bot-username` | `gcp` | `ee-cd`, `jenkins` |
| `github-token-broker-policy` | `gcp` | `github-token-broker` |
| `github-token-broker-policy` | `tencentcloud` | `github-token-broker` |
| `github__ti_security_bot__pat` | `gcp` | `tibuild` |
| `google-oauth2-client-ee-apps` | `gcp` | `apps`, `dl`, `dl-approval`, `tekton-pipelines`, `tibuild` |
| `google-oauth2-client-jenkins` | `gcp` | `jenkins` |
| `google-oauth2-client-jenkins` | `tencentcloud` | `jenkins` |
| `google-oauth2-client-zot` | `tencentcloud` | `zot` |
| `gsa__onboarding__config` | `gcp` | `tibuild` |
| `gsa__onboarding__invitation_pat` | `gcp` | `tibuild` |
| `gsa__onboarding__management_pat` | `gcp` | `tibuild` |
| `prod2_dl_config_json` | `prod2` | `dl` |
| `prod2_ee-releasor_dockerconfig_json` | `prod2` | `tibuild` |
| `prod2_jenkins_beta_codecov_tokens_json` | `gcp` | `jenkins` |
| `prod2_jenkins_beta_ks3util_config` | `gcp` | `jenkins` |
| `prod2_publisher_worker_dockerconfig_json` | `prod2` | `dl` |
| `prod2_zot_redis_password` | `prod2` | `zot` |
| `prod2_zot_s3` | `prod2` | `zot` |
| `prod2_zot_sync_auth_credentials_json` | `prod2` | `zot` |
| `prow-community-lifecycle-repositories` | `gcp` | `prow-test-pods` |
| `prow-flaky-cse-repository` | `gcp` | `prow-test-pods` |
| `prow-flaky-cse-repository` | `tencentcloud` | `prow-test-pods` |
| `tcms_public_api_json` | `gcp` | `tibuild` |
| `tencentcloud_ci_dashboard_db_json` | `tencentcloud` | `ee-cd` |
| `tencentcloud_ci_terraform_creds` | `gcp` | `flux-system`, `prow-test-pods` |
| `tencentcloud_cloudevents_kafka_password` | `tencentcloud` | `cs`, `kafka` |
| `tencentcloud_common_creds_json` | `tencentcloud` | `cache`, `jenkins`, `zot` |
| `tencentcloud_jenkins_artifact_s3_json` | `tencentcloud` | `jenkins` |
| `tencentcloud_jenkins_cache_s3_json` | `tencentcloud` | `jenkins` |
| `tencentcloud_jenkins_codecov_tokens_json` | `tencentcloud` | `jenkins` |
| `tencentcloud_kafka_cluster_ca` | `tencentcloud` | `cs` |
| `tencentcloud_kellnr_admin_json` | `tencentcloud` | `cache` |
| `tencentcloud_test_case_run_dsn` | `tencentcloud` | `cs` |
| `tencentcloud_zot_htpasswd` | `tencentcloud` | `zot` |
| `tencentcloud_zot_redis_password` | `tencentcloud` | `zot` |
| `tencentcloud_zot_s3_json` | `tencentcloud` | `zot` |
| `tencentcloud_zot_sessionKeys_json` | `tencentcloud` | `zot` |
| `tencentcloud_zot_sync_auth_credentials_json` | `tencentcloud` | `zot` |
| `tibuild_v2_dsn` | `gcp` | `tibuild` |
| `tibuild_v2_dsn` | `tencentcloud` | `tibuild` |
| `tibuild_v2_dsn` | `prod2` | `tibuild` |
| `tibuild_v2_lark_app_id` | `gcp` | `tibuild` |
| `tibuild_v2_lark_app_id` | `tencentcloud` | `tibuild` |
| `tibuild_v2_lark_app_id` | `prod2` | `tibuild` |
| `tibuild_v2_lark_app_secret` | `gcp` | `tibuild` |
| `tibuild_v2_lark_app_secret` | `tencentcloud` | `tibuild` |
| `tibuild_v2_lark_app_secret` | `prod2` | `tibuild` |
| `tibuild_v2_lark_channels` | `prod2` | `tibuild` |
| `tidbcloud_ops_api_dev_json` | `gcp` | `tibuild` |
| `tidbcloud_ops_api_prod_json` | `gcp` | `tibuild` |
| `tidbx-delivery-github-issue` | `gcp` | `ee-cd` |
| `tidbx-ops-client-tibuild-v2-basic-auth` | `tencentcloud` | `tibuild` |
| `tirelease-tibuild-sa-key_json` | `prod2` | `tirelease` |
| `tirelease_secret_json` | `prod2` | `tirelease` |
| `tiup-prod-mirror-url` | `prod2` | `tibuild` |
| `tiup-prod-private-key-json` | `prod2` | `tibuild` |
| `tiup-staging-mirror-url` | `prod2` | `tibuild` |
| `tiup-staging-private-key-json` | `prod2` | `tibuild` |

### ExternalSecrets using other stores

These consumers use stores outside the `ee-gcp-sm` inventory:

- `gcp`: `SecretStore/gcp-sm-github-actions` × 8

### Findings

- Allowlists match consumption and every namespace has a trust domain.
<!-- END GENERATED: eso-scope -->
