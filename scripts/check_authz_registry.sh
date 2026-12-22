#!/usr/bin/env bash
# Validate the deployment registry with the parser revision shipped in authzd.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."

GOTOOLCHAIN=auto go run github.com/PingCAP-QE/ee-apps/authzd/cmd/registry-check@68ee1c7c328bba39958dfda480243abedfa6a9f5 \
  apps/gcp/authzd/registry/registry-v1.json
