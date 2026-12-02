#!/usr/bin/env bash
# Check the reviewed GitHub App token broker policy.
#
# The broker decides which workload may mint which GitHub App token. Its policy
# answers "who may act as the App, on which repositories, with which
# permissions" — a privileged question that used to live only in GCP Secret
# Manager, so no reviewer ever saw a diff. The reviewed copy is
# apps/gcp/github-token-broker/policy.yaml; this script keeps it honest.
#
#   scripts/check_github_token_broker_policy.sh            # static checks, CI
#   scripts/check_github_token_broker_policy.sh --live     # also diff the cluster
#
# The YAML is converted to JSON with yq and inspected with python3: the yq the
# CI image ships (v4.6.1) has no comparison operators, so `.rules | length > 0`
# is a parse error there. JSON is version-stable.
#
# Exit codes: 0 ok, 1 a check failed or drift, 2 cannot run.
set -euo pipefail

repo_root=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
policy="$repo_root/apps/gcp/github-token-broker/policy.yaml"
live=false

usage() {
  sed -n '2,18p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'
}

while [ "$#" -gt 0 ]; do
  case "$1" in
    --live) live=true; shift ;;
    -h | --help) usage; exit 0 ;;
    *) echo "unknown argument: $1" >&2; usage >&2; exit 2 ;;
  esac
done

for tool in yq python3; do
  if ! command -v "$tool" > /dev/null 2>&1; then
    echo "FAIL: $tool is required" >&2
    exit 2
  fi
done
if [ ! -r "$policy" ]; then
  echo "FAIL: cannot read $policy" >&2
  exit 2
fi

work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT

# yq v4.6.1 (what the CI image ships) spells JSON output `-j`; newer releases
# accept `-o=json` and treat `-j` as unknown. Pick whichever this binary takes.
yq_json() {
  if yq eval -j '.' "$1" 2> /dev/null; then
    return 0
  fi
  yq eval -o=json '.' "$1"
}

if ! yq_json "$policy" > "$work/policy.json" 2> "$work/yq.err"; then
  echo "FAIL: cannot parse $policy as YAML:" >&2
  cat "$work/yq.err" >&2
  exit 1
fi

# Static checks. Wildcard write grants are reviewed exceptions, keyed
# <namespace>/<service_account>:<permission>; adding one is a visible change.
if ! python3 - "$work/policy.json" <<'PY'
import json
import sys

# Wildcard-repository write grants that were reviewed and accepted.
EXCEPTIONS = {
    "apps/ci-dashboard:issues",
    # Invites collaborators only on the bot's own cherry-pick forks.
    "chatops-lark/chatops-lark:administration",
}
WRITE_LEVELS = {"write", "admin", "maintain"}

doc = json.load(open(sys.argv[1]))
rules = doc.get("rules")
errors = []

if not isinstance(rules, list) or not rules:
    print("FAIL: `rules` must be a non-empty list")
    sys.exit(1)

seen = set()
for i, rule in enumerate(rules):
    caller = rule.get("caller") or {}
    ns = caller.get("namespace")
    sa = caller.get("service_account")
    if not ns or not sa:
        errors.append(f"rules[{i}]: caller needs both namespace and service_account")
        continue
    key = f"{ns}/{sa}"
    if key in seen:
        errors.append(f"rules[{i}]: duplicate caller {key} (only the first rule would apply)")
    seen.add(key)

    allow = rule.get("allow")
    if not isinstance(allow, list) or not allow:
        errors.append(f"rules[{i}] {key}: `allow` must be a non-empty list")
        continue
    for j, entry in enumerate(allow):
        where = f"rules[{i}] {key} allow[{j}]"
        if not entry.get("owner"):
            errors.append(f"{where}: missing owner")
        repos = entry.get("repositories")
        if not isinstance(repos, list) or not repos:
            errors.append(f"{where}: `repositories` must be a non-empty list")
        perms = entry.get("max_permissions")
        if not isinstance(perms, dict) or not perms:
            errors.append(f"{where}: `max_permissions` must be a non-empty map")
            continue
        if repos == ["*"]:
            for perm, level in perms.items():
                if level in WRITE_LEVELS and f"{key}:{perm}" not in EXCEPTIONS:
                    errors.append(
                        f"{key}:{perm} may write to every repository; "
                        "name the repositories or add a reviewed exception"
                    )

if errors:
    for e in errors:
        print(f"FAIL: {e}")
    sys.exit(1)

print(f"PASS: {len(rules)} callers, no unreviewed wildcard write")
PY
then
  exit 1
fi

# A file meant to be reviewable text must not carry credentials.
if grep -Eq -- '-----BEGIN [A-Z ]*PRIVATE KEY-----|gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}' "$policy"; then
  echo "FAIL: $policy looks like it contains credential material" >&2
  exit 1
fi

if [ "$live" = false ]; then
  exit 0
fi

if ! command -v kubectl > /dev/null 2>&1; then
  echo "FAIL: kubectl is required for --live" >&2
  exit 2
fi

if ! kubectl -n github-token-broker get secret github-token-broker-policy \
    -o jsonpath='{.data.policy\.yaml}' 2>/dev/null | base64 -d > "$work/live.yaml"; then
  echo "FAIL: cannot read the live github-token-broker-policy Secret" >&2
  exit 2
fi
if [ ! -s "$work/live.yaml" ]; then
  echo "FAIL: the live github-token-broker-policy Secret decoded to nothing" >&2
  exit 2
fi
yq_json "$work/live.yaml" > "$work/live.json"

# Compare rules only: the committed file carries a review header the Secret does
# not need, so a whole-file diff would always report drift.
if python3 - "$work/policy.json" "$work/live.json" <<'PY'
import json
import sys

reviewed = json.load(open(sys.argv[1])).get("rules")
live = json.load(open(sys.argv[2])).get("rules")
if reviewed == live:
    sys.exit(0)
sys.exit(1)
PY
then
  echo "PASS: the cluster serves the reviewed rules"
  exit 0
fi

echo "FAIL: the cluster policy differs from $policy" >&2
python3 - "$work/policy.json" "$work/live.json" <<'PY' >&2 || true
import json
import sys

def walk(node, path=""):
    if isinstance(node, dict):
        for k in node:
            yield from walk(node[k], f"{path}.{k}")
    elif isinstance(node, list):
        for i, v in enumerate(node):
            yield from walk(v, f"{path}[{i}]")
    else:
        yield path, node

reviewed = dict(walk(json.load(open(sys.argv[1])).get("rules")))
live = dict(walk(json.load(open(sys.argv[2])).get("rules")))
for path in sorted(set(reviewed) | set(live)):
    if reviewed.get(path, "<missing>") != live.get(path, "<missing>"):
        print(f"  {path}: reviewed={reviewed.get(path, '<missing>')!r} live={live.get(path, '<missing>')!r}")
PY
echo "Update the GCP Secret Manager secret github-token-broker-policy in pingcap-testing-account, or revert the file." >&2
exit 1
