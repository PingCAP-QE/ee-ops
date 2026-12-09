# GCP OpenFGA and authzd

The two services share the dedicated ee-authz namespace. Restrict pod creation,
deployment updates, exec and port-forward in this namespace to infrastructure
administrators. NetworkPolicy selectors and the administration service account
rely on this namespace boundary. There is no Gateway attachment. The authzd
reader reaches only the check proxy. Metrics are scraped by GKE Managed
Prometheus from the private pod port.

## Database and bootstrap

1. OpenFGA reads and writes one MySQL instance in this namespace (`mysql.yaml`):
   one StatefulSet, one 5Gi volume, no operator and no replica. The dataset is a
   single authorization model and a few dozen tuples, so a lost volume is
   rebuilt by the migration job plus the tuple sync rather than restored from
   backup. It stays a single instance because the store's availability problem
   was distance, not size: the previous store was TiDB Cloud in another cloud,
   where an occasional dropped connection became a client 503 under fail-closed
   authorization.
2. Authentication is mandatory and every account has a generated password:
   `root` (local socket only, used by the entrypoint and the probes),
   `fga_migrate` (all privileges on `ee_openfga`, used by the chart's migration
   job), `fga_runtime` (select, insert, update and delete on `ee_openfga`, used
   by the server, so it cannot change the schema) and `fga_tls_reload`
   (`CONNECTION_ADMIN`, which MySQL requires for `ALTER INSTANCE RELOAD TLS`; it
   can end connections and ignore the connection limit, but cannot read or write
   a row - used by the certificate reload job). Their passwords live in the Secret Manager JSON secret
   `ee-openfga-backend` under `mysql_root_password`, `mysql_migrate_password`,
   `mysql_runtime_password` and `mysql_tls_reload_password`.
   The entrypoint creates the accounts once, on the first start of an empty
   volume; changing a password in Secret Manager afterwards does not change it
   in the database, so rotate with `ALTER USER` and update the secret after.
3. The same secret carries `uri` (migration account DSN), `runtime_uri` (runtime
   account DSN) and `keys` (a generated OpenFGA API key). Both DSNs are Go MySQL
   driver strings of the form
   `<account>:<password>@tcp(openfga-mysql-0.openfga-mysql.ee-authz.svc.cluster.local:3306)/ee_openfga?parseTime=true&tls=true`.
   Only parameters the driver knows belong there: this OpenFGA build hands any
   other query parameter to the server as a `SET <name>=<value>`, so something
   like `allowPublicKeyRetrieval=true` fails the connection with
   `Unknown system variable`. `parseTime` is required.
   `tls=true` verifies the server against the private CA in `mysql-tls.yaml`,
   which cert-manager issues and renews: the CA lives ten years, the server
   certificate one year and is renewed thirty days before expiry, with
   subject alternative names covering the pod address above. Go reads its trust
   roots from a single file, so `SSL_CERT_FILE` points at the mounted CA and the
   process trusts only that CA. OpenFGA makes no other outbound TLS call today
   (playground and tracing are off); if that changes, mount a bundle of the
   image's own roots plus the CA instead of the CA alone. The chart's migration
   job gets the same environment and mount through `extraEnvVars` and
   `migrate.extraVolumeMounts`, because it uses `uri` and would otherwise fail
   the pre-upgrade hook. `require_secure_transport = ON` in `openfga.cnf` makes
   encryption mandatory. NetworkPolicy decides who may connect; it does not
   encrypt anything.
   A renewal only rewrites the Secret, so `mysql-reload.yaml` runs
   `ALTER INSTANCE RELOAD TLS` daily; without it the server would keep presenting
   the old certificate until the next restart. OpenFGA verifies against the CA
   and needs no restart when the leaf changes; a CA replacement needs both sides
   restarted. The CA private key lives in the cluster Secret `openfga-mysql-ca`,
   which is what makes renewal automatic and why this namespace is restricted to
   infrastructure administrators.
   Keep database, certificate and API credentials out of Git, and keep Flux on
   chart 0.4.3, whose migration job uses `uri` to create the schema.
4. From a trusted administration workload labeled `app: openfga-admin` running
   as the `openfga-admin` service account, create a store once and write the
   reviewed authorization model to it with the OpenFGA CLI. Use the internal
   API at http://openfga:8080 with token authentication. Retain the store ID,
   immutable model ID and reviewed model revision. Reuse the store on upgrade.
5. Populate `ee-authzd-config` in GCP Secret Manager. Provide string properties
   `AUTHZD_OPENFGA_STORE_ID`, `AUTHZD_OPENFGA_MODEL_ID`,
   `AUTHZD_OPENFGA_API_TOKEN` (the API key). The public JWT credential-mode
   parameters live in `../authzd/credential-modes.json`, and the reviewed route
   registry lives in `../authzd/registry/registry-v1.json`. Kustomize generates
   separate hashed ConfigMaps for them, so Flux rolls authzd when either
   changes. Legacy secret properties for these files are no longer consumed.
   Keep both TiBuild machine audiences during the hostname migration. Restart
   authzd after changing secret values supplied via environment variables.
6. Verify both deployments, the migration job, the authzd PodDisruptionBudget
   and the external secrets in ee-authz. Check health, readiness and metrics on
   authzd port 9003 via an administrator port-forward. Verify the collector can
   scrape, an unrelated namespace cannot reach the services and the reader
   cannot write tuples. Capture evidence before attaching any route.

The store ID and the model ID are pinned in `ee-authzd-config`, so moving the
data to another database either copies the rows with those IDs intact or updates
authzd in the same window. Copying rows (data only, no DDL, no migration
bookkeeping) keeps the IDs and makes the change one secret version; rollback is
the previous version of `ee-openfga-backend` and a restart, with the old store
left untouched and still reachable.
