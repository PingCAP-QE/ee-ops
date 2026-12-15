# GSA build runtime preparation

Reuse the existing GCP `prow` cluster and `ee-cd` namespace. No new namespace,
network policy, publisher, or artifact promotion service is introduced.

- `gsa-source-token` projects the existing source-only bot PAT into an Opaque
  Secret without Tekton credential annotations. Never attach it to a general
  build ServiceAccount or compilation Task.
- `gsa-checkout` has no automatic service account token and no GitHub App,
  shared Git, or registry credentials. Only checkout binds the source workspace.
- `tibuild-build-scenarios` maps dev/hotfix/gsa to their GAR bases. The GSA pipeline
  resolver mounts this ConfigMap and resolves the destination itself. Triggers
  receive the same map through Flux `postBuild.substituteFrom`. Tibuild and the
  operator source resolver carry only the scene and have no GAR configuration.

The `security` repository is prepared by
[ee-infra PR 229](https://github.com/PingCAP-QE/ee-infra/pull/229). Its private IAM
must be verified after controller apply. Existing dev/hotfix IAM is unchanged.
Existing project-level roles continue to inherit; this does not create a new
cross-run or node isolation boundary.

Deploy these resources before the scene-aware CI Triggers and private-checkout Pipeline
and before creating a registered GSA PipelineRun. Resource creation alone does
not trigger a build. The common tibuild API continues to reject GSA until its
registered-source integration is enabled. Operator plans must independently
verify current registration readiness and pin the full commit/tree.

The existing `/tekton` HTTPRoute on both Prow domains is covered by Google OIDC,
including the Dashboard API and log proxy. Recheck anonymous denial and logged-in
reads for the actual canary; do not place source inputs in public Prow jobs or
public log objects. Source metadata and artifact references stay in private
operator records. Product CI tests and test gates remain deferred.
