#!/bin/bash
# Runs once, on the first start of an empty volume, after the entrypoint has set
# the root password and created MYSQL_DATABASE. It creates the two application
# accounts: schema changes belong to the migration account, and the server that
# answers checks only reads and writes rows.
set -euo pipefail

: "${MYSQL_ROOT_PASSWORD:?MYSQL_ROOT_PASSWORD is required}"
: "${FGA_MIGRATE_PASSWORD:?FGA_MIGRATE_PASSWORD is required}"
: "${FGA_RUNTIME_PASSWORD:?FGA_RUNTIME_PASSWORD is required}"

# Keep the password out of the process arguments; root is only reachable over
# the local socket this connects to.
export MYSQL_PWD="${MYSQL_ROOT_PASSWORD}"

mysql --protocol=socket -uroot <<SQL
-- The image creates root@'%' unless MYSQL_ROOT_HOST says otherwise; remove it
-- here as well so a volume initialized by an older manifest cannot keep a
-- remote superuser.
DROP USER IF EXISTS 'root'@'%';
CREATE USER IF NOT EXISTS 'fga_migrate'@'%' IDENTIFIED BY '${FGA_MIGRATE_PASSWORD}';
CREATE USER IF NOT EXISTS 'fga_runtime'@'%' IDENTIFIED BY '${FGA_RUNTIME_PASSWORD}';
GRANT ALL PRIVILEGES ON \`ee_openfga\`.* TO 'fga_migrate'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON \`ee_openfga\`.* TO 'fga_runtime'@'%';
FLUSH PRIVILEGES;
SQL
