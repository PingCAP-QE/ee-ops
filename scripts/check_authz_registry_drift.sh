#!/usr/bin/env bash
# Compare the registry the deployment is serving with the reviewed file.
#
# The registry reaches authzd as a ConfigMap applied by Flux, generated from the
# production registry under apps/gcp/authzd/registry/. This check confirms
# that the cluster is serving the reviewed deployment configuration.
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
configmap_key="registry-v1.json"
registry=""

usage() {
  sed -n '2,/^set -/ { /^set -/d; p; }' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'
}

while [ "$#" -gt 0 ]; do
  case "$1" in
    --registry) registry=${2:?--registry needs a path}; shift 2 ;;
    --namespace) namespace=${2:?--namespace needs a value}; shift 2 ;;
    --key) configmap_key=${2:?--key needs a value}; shift 2 ;;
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

configmap=$(kubectl -n "$namespace" get deployment authzd \
  -o jsonpath='{.spec.template.spec.volumes[?(@.name=="registry")].configMap.name}' 2>"$tmp/cm.err") || {
  echo "FAIL: cannot read deployment $namespace/authzd" >&2
  sed 's/^/  /' "$tmp/cm.err" >&2
  exit 2
}
if [ -z "$configmap" ]; then
  echo "FAIL: deployment $namespace/authzd does not mount a registry ConfigMap" >&2
  exit 2
fi

if ! kubectl -n "$namespace" get configmap "$configmap" -o json >"$tmp/cm.json" 2>"$tmp/cm.err"; then
  echo "FAIL: cannot read configmap $namespace/$configmap" >&2
  sed 's/^/  /' "$tmp/cm.err" >&2
  exit 2
fi

python3 - "$tmp/cm.json" "$configmap_key" >"$tmp/live.json" <<'PY'
import json, sys

doc = json.load(open(sys.argv[1]))
key = sys.argv[2]
data = doc.get("data") or {}
if key not in data:
    sys.exit("configmap has no key %r" % key)
sys.stdout.write(data[key])
PY

python3 - "$tmp/live.json" "$registry" <<'PY'
import json, sys

def load_registry(path, source):
    with open(path) as stream:
        doc = json.load(stream)
    if not isinstance(doc, dict) or set(doc) != {"version", "routes"}:
        sys.exit(f"not ok - {source}: expected only version and routes at top-level")
    if not isinstance(doc["routes"], list):
        sys.exit(f"not ok - {source}: expected a list of routes")

    rules = {}
    for index, rule in enumerate(doc["routes"]):
        rule_id = rule.get("id") if isinstance(rule, dict) else None
        if not isinstance(rule_id, str) or not rule_id.strip():
            sys.exit(f"not ok - {source}: invalid rule id at routes[{index}]")
        if rule_id in rules:
            sys.exit(f"not ok - {source}: duplicate rule id {rule_id!r}")
        rules[rule_id] = rule
    return doc["version"], rules


live_version, live_rules = load_registry(sys.argv[1], "served")
reviewed_version, reviewed_rules = load_registry(sys.argv[2], "reviewed")

problems = []

if live_version != reviewed_version:
    problems.append("version: live %r, reviewed %r" % (live_version, reviewed_version))


for rule_id in sorted(set(live_rules) - set(reviewed_rules)):
    problems.append("rule %s: served but not reviewed" % rule_id)
for rule_id in sorted(set(reviewed_rules) - set(live_rules)):
    problems.append("rule %s: reviewed but not served" % rule_id)
for rule_id in sorted(set(live_rules) & set(reviewed_rules)):
    served, wanted = live_rules[rule_id], reviewed_rules[rule_id]
    for field in sorted(set(served) | set(wanted)):
        if field not in served or field not in wanted:
            missing = "served" if field not in served else "reviewed"
            problems.append("rule %s: %s missing from %s" % (rule_id, field, missing))
        elif served[field] != wanted[field]:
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
