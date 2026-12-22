#!/usr/bin/env bash
# Validate the deployment registry with the parser revision shipped in authzd.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."

GOTOOLCHAIN=auto go run github.com/PingCAP-QE/ee-apps/authzd/cmd/registry-check@d38a1916da688b8e44abd7d5dddbb9e52d9d76b2 \
  apps/gcp/authzd/registry/registry-v1.json
