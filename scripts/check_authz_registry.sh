#!/usr/bin/env bash
# Validate the deployment registry with the parser revision shipped in authzd.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."

GOTOOLCHAIN=auto go run github.com/PingCAP-QE/ee-apps/authzd/cmd/registry-check@558a5d44007be2eea85ae617c749575bb1454f28 \
  apps/gcp/authzd/registry/registry-v1.json
