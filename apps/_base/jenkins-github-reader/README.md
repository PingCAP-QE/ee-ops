# Jenkins reader admission

Only a dedicated scheduler authenticated as
`system:serviceaccount:jenkins:jenkins-reader-scheduler` may request a Pod
with `spec.serviceAccountName: github-reader`. The shared production and
staging clouds both accept job-supplied Pod templates. Never grant them the
scheduler identity or authorize a Pod based on its labels.

This is the admission stage. The scheduler can create Pods in the three
project namespaces. No token or controller binding is provisioned here.
Default agents stay on their current account. Do not grant broker access to the reader at this stage.

1. Drain staging jobs targeting the three production namespaces. Route them
   to the staging agent pool. Confirm staging no longer has Pod create or
   pods/exec there. Confirm the validating policies are ready on both clusters.
2. Connect an isolated scheduling path restricted to trusted jobs using a
   short-lived projected token for the scheduler account. Explicitly select
   `github-reader` in its trusted Pod template. Keep its
   credentials out of shared clouds and keep shared jobs from executing in
   reader Pods. Verify GCP TiDB cache access separately. The reader does not
   inherit the default account's cloud identity.
3. Only then grant the scoped reader policy and select the account on the
   trusted templates. Verify actual Pod identities and broker audit records
   before removing any default grants.

Revert the routing changes independently if checkout regresses. Remove any
reader grants and drain reader Pods before lifting admission restrictions.
