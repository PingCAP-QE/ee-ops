#!/usr/bin/env bash
# Compare the registry the deployment is serving with the reviewed file.
#
# The registry reaches authzd through the `authzd-config` Secret rather than
# through Flux, so no CI job can prove the two agree: this check needs cluster
# access and is therefore an operator step, run before and after changing either
# side.
#
# A differing rule mode matters more than it looks. authzd resolves the effective
# mode to the weaker of the rule mode and AUTHZD_DECISION_MODE, so a file full of
# `observe` silently disables enforcement even while the process reports
# decision_mode=enforce.
#
#   scripts/check_authz_registry_drift.sh --registry <reviewed.json>
#
# Exit codes: 0 identical, 1 drift, 2 cannot run.
set -euo pipefail

namespace="ee-authz"
secret_name="authzd-config"
secret_key="registry.json"
registry=""

usage() {
  sed -n '2,18p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'
}

while [ "$#" -gt 0 ]; do
  case "$1" in
    --registry) registry=${2:?--registry needs a path}; shift 2 ;;
    --namespace) namespace=${2:?--namespace needs a value}; shift 2 ;;
    --secret) secret_name=${2:?--secret needs a value}; shift 2 ;;
    --key) secret_key=${2:?--key needs a value}; shift 2 ;;
    -h | --help) usage; exit 0 ;;
    *) echo "unknown argument: $1" >&2; usage >&2; exit 2 ;;
  esac
done

if [ -z "$registry" ]; then
  echo "FAIL: --registry is required" >&2
  exit 2
fi
if [ ! -r "$registry" ]; then
  echo "FAIL: cannot read $registry" >&2
  exit 2
fi
for tool in kubectl python3; do
  if ! command -v "$tool" >/dev/null 2>&1; then
    echo "FAIL: required tool '$tool' is not installed" >&2
    exit 2
  fi
done

tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT

if ! kubectl -n "$namespace" get secret "$secret_name" -o json >"$tmp/secret.json" 2>"$tmp/secret.err"; then
  echo "FAIL: cannot read secret $namespace/$secret_name" >&2
  sed 's/^/  /' "$tmp/secret.err" >&2
  exit 2
fi

python3 - "$tmp/secret.json" "$secret_key" >"$tmp/live.json" <<'PY'
import base64, json, sys

doc = json.load(open(sys.argv[1]))
key = sys.argv[2]
data = doc.get("data") or {}
if key not in data:
    sys.exit("secret has no key %r" % key)
sys.stdout.write(base64.b64decode(data[key]).decode())
PY

python3 - "$tmp/live.json" "$registry" <<'PY'
import json, sys

live = json.load(open(sys.argv[1]))
reviewed = json.load(open(sys.argv[2]))

problems = []

if live.get("version") != reviewed.get("version"):
    problems.append("version: live %r, reviewed %r" % (live.get("version"), reviewed.get("version")))

live_rules = {r.get("id"): r for r in live.get("routes", [])}
reviewed_rules = {r.get("id"): r for r in reviewed.get("routes", [])}

for rule_id in sorted(set(live_rules) - set(reviewed_rules)):
    problems.append("rule %s: served but not reviewed" % rule_id)
for rule_id in sorted(set(reviewed_rules) - set(live_rules)):
    problems.append("rule %s: reviewed but not served" % rule_id)
for rule_id in sorted(set(live_rules) & set(reviewed_rules)):
    served, wanted = live_rules[rule_id], reviewed_rules[rule_id]
    for field in sorted(set(served) | set(wanted)):
        if served.get(field) != wanted.get(field):
            problems.append(
                "rule %s: %s served %r, reviewed %r"
                % (rule_id, field, served.get(field), wanted.get(field))
            )

if problems:
    print("not ok - served registry differs from the reviewed file")
    for problem in problems:
        print("  " + problem)
    if any(": mode " in p for p in problems):
        print("  note: a weaker mode here silently weakens enforcement; authzd takes the weaker of rule mode and AUTHZD_DECISION_MODE")
    sys.exit(1)

print("ok - served registry matches the reviewed file (%d rules)" % len(live_rules))
PY
