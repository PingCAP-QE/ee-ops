Guide for jenkins helm chart value configuration
===

## Pre requests

- Setup PVC `jenkins` in namespace `jenkins-<stage>`
  - size should bigger than 8Gi.
  - if replicas > 1, the PVC access mode should be `ReadWriteMany` to support jenkins server HA mode.

## values guide and schema

- [jenkins chart values summary doc](https://github.com/jenkinsci/helm-charts/blob/main/charts/jenkins/VALUES_SUMMARY.md)
- [jenkins chart values default template](https://github.com/jenkinsci/helm-charts/blob/main/charts/jenkins/values.yaml)

## Checklist

1. values between all `values-*.yaml` should not be conflict.

## Restoring the standby controller

The shared host reserves `/jenkins` with an Envoy 503 response. Scaling the
controller up restores internal access only. Keep this response in place so
neither Jenkins nor the Prow fallback receives requests for that prefix.

Before restoring browser access, provision a dedicated hostname and TLS,
configure Jenkins' public URL and register its Google OAuth callback at
`/jenkins/securityRealm/finishLogin` on that host. Use a separate route and
health check. Leave the standby host unchanged. Verify login, logout and
Jenkins session cookies on the new host and confirm the shared host still
returns 503 without Set-Cookie.
