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
   job) and `fga_runtime` (select, insert, update and delete on `ee_openfga`,
   used by the server, so it cannot change the schema). Their passwords live in
   the Secret Manager JSON secret `ee-openfga-backend` under
   `mysql_root_password`, `mysql_migrate_password` and `mysql_runtime_password`.
   The entrypoint creates the accounts once, on the first start of an empty
   volume; changing a password in Secret Manager afterwards does not change it
   in the database, so rotate with `ALTER USER` and update the secret after.
3. The same secret carries `uri` (migration account DSN), `runtime_uri` (runtime
   account DSN) and `keys` (a generated OpenFGA API key). Both DSNs are Go MySQL
   driver strings of the form
   `<account>:<password>@tcp(openfga-mysql-0.openfga-mysql.ee-authz.svc.cluster.local:3306)/ee_openfga?parseTime=true&tls=skip-verify`.
   Only parameters the driver knows belong there: this OpenFGA build hands any
   other query parameter to the server as a `SET <name>=<value>`, so something
   like `allowPublicKeyRetrieval=true` fails the connection with
   `Unknown system variable`. `parseTime` is required.
   `tls=skip-verify` encrypts the connection without authenticating the server,
   and `require_secure_transport = ON` in `openfga.cnf` makes that mandatory, so
   a DSN that loses the parameter fails instead of falling back to plaintext.
   Authentication would need more than a parameter: the certificate MySQL
   generates in its data directory has no subject alternative name, and Go
   refuses such a certificate even when its CA is trusted, so the server
   certificate would have to be regenerated with SANs and its CA placed in the
   client's trust store - which, in a distroless image, means an initContainer
   that builds a bundle. NetworkPolicy decides who may connect; it does not
   encrypt anything. Keep database and API credentials out of Git. Flux installs
   chart 0.4.3, whose migration job uses `uri` to create the schema.
4. From a trusted administration workload labeled `app: openfga-admin` running
   as the `openfga-admin` service account, create a store once and write the
   reviewed authorization model to it with the OpenFGA CLI. Use the internal
   API at http://openfga:8080 with token authentication. Retain the store ID,
   immutable model ID and reviewed model revision. Reuse the store on upgrade.
5. Populate `ee-authzd-config` in GCP Secret Manager. Provide string properties
   `AUTHZD_OPENFGA_STORE_ID`, `AUTHZD_OPENFGA_MODEL_ID`,
   `AUTHZD_OPENFGA_API_TOKEN` (the API key), `AUTHZD_CREDENTIAL_MODES` (JSON)
   and `registry.json` (reviewed registry JSON). Restart authzd after changing
   configuration supplied via environment variables or the startup registry.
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
