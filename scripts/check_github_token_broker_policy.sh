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
# Static checks (no cluster):
#   - parses, has rules, each rule names a namespace AND a ServiceAccount
#   - every allow entry has owner, a non-empty repository list and max_permissions
#   - no duplicate caller
#   - an entry that says `repositories: ["*"]` may not grant a write permission,
#     unless it is one of the reviewed exceptions below
#   - no credential material (private key blocks, token prefixes)
#
# --live decodes the running Secret and reports drift. That is an operator step,
# not a CI step, because CI has no cluster.
#
# Exit codes: 0 ok, 1 a check failed or drift, 2 cannot run.
set -euo pipefail

repo_root=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
policy="$repo_root/apps/gcp/github-token-broker/policy.yaml"
live=false

usage() {
  sed -n '2,24p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'
}

while [ "$#" -gt 0 ]; do
  case "$1" in
    --live) live=true; shift ;;
    -h | --help) usage; exit 0 ;;
    *) echo "unknown argument: $1" >&2; usage >&2; exit 2 ;;
  esac
done

if ! command -v yq > /dev/null 2>&1; then
  echo "FAIL: yq is required" >&2
  exit 2
fi
if [ ! -r "$policy" ]; then
  echo "FAIL: cannot read $policy" >&2
  exit 2
fi

# Wildcard write grants that were reviewed and accepted, as
# <namespace>/<service_account>:<permission>. Adding one is a deliberate change a
# reviewer will see in the diff.
wildcard_write_exceptions=(
  'apps/ci-dashboard:issues'
  'chatops-lark/chatops-lark:administration'
)

fail=0
fail_msg() { echo "FAIL: $*" >&2; fail=1; }

if ! yq eval -e '.rules | length > 0' "$policy" > /dev/null 2>&1; then
  fail_msg "$policy does not parse as a policy with a non-empty \`rules\` list"
  exit 1
fi

# 1. Every rule identifies its caller by namespace AND ServiceAccount.
if ! yq eval -e '
  [ .rules[]
    | select(
        ((.caller.namespace // "") == "") or
        ((.caller.service_account // "") == "")
      )
  ] | length == 0
' "$policy" > /dev/null; then
  fail_msg "every rule must name both caller.namespace and caller.service_account"
fi

# 2. Every allow entry is complete: owner, repositories, max_permissions.
if ! yq eval -e '
  [ .rules[].allow[]
    | select(
        ((.owner // "") == "") or
        ((.repositories // []) | length == 0) or
        ((.max_permissions // {}) | length == 0)
      )
  ] | length == 0
' "$policy" > /dev/null; then
  fail_msg "every allow entry needs owner, a non-empty repositories list and max_permissions"
fi

# 3. One rule per caller; a second one would be silently ignored by the broker.
callers=$(yq eval '.rules[].caller | .namespace + "/" + .service_account' "$policy")
dupes=$(printf '%s\n' "$callers" | sort | uniq -d)
if [ -n "$dupes" ]; then
  fail_msg "duplicate callers (only the first rule would apply): $(printf '%s' "$dupes" | tr '\n' ' ')"
fi

# 4. Wildcard repositories plus a write permission is the combination that turns
#    one compromised workload into write access across an organization. Flatten
#    to one line per permission and filter in awk: yq's string `==` treats the
#    right-hand side as a glob, so `repositories[0] == "*"` matches every entry.
# shellcheck disable=SC2016  # $doc/$r/$a are yq variables, not shell expansions
wildcard_writes=$(yq eval '
  . as $doc
  | $doc.rules[] as $r
  | $r.allow[] as $a
  | $a.max_permissions | to_entries[]
  | [ ($r.caller.namespace + "/" + $r.caller.service_account), $a.owner, ($a.repositories | join(",")), .key, .value ]
  | @tsv
' "$policy" \
  | awk -F'\t' '$3 == "*" && $5 ~ /^(write|admin|maintain)$/ { print $1 ":" $4 }' \
  | sort -u)

while IFS= read -r grant; do
  [ -n "$grant" ] || continue
  allowed=false
  for exception in "${wildcard_write_exceptions[@]}"; do
    if [ "$exception" = "$grant" ]; then allowed=true; break; fi
  done
  if [ "$allowed" = false ]; then
    fail_msg "$grant may write to every repository; name the repositories or add a reviewed exception"
  fi
done <<< "$wildcard_writes"

# 5. This file is meant to be reviewable text.
if grep -Eq -- '-----BEGIN [A-Z ]*PRIVATE KEY-----|gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}' "$policy"; then
  fail_msg "$policy looks like it contains credential material"
fi

if [ "$fail" -ne 0 ]; then
  exit 1
fi
echo "PASS: $(printf '%s\n' "$callers" | grep -c .) callers, no unreviewed wildcard write"

if [ "$live" = false ]; then
  exit 0
fi

if ! command -v kubectl > /dev/null 2>&1; then
  echo "FAIL: kubectl is required for --live" >&2
  exit 2
fi

live_policy=$(kubectl -n github-token-broker get secret github-token-broker-policy \
  -o jsonpath='{.data.policy\.yaml}' 2>/dev/null | base64 -d 2>/dev/null || true)
if [ -z "$live_policy" ]; then
  echo "FAIL: cannot read the live github-token-broker-policy Secret" >&2
  exit 2
fi

# Compare rules only: the committed file carries a review header the Secret does
# not need, so a whole-file diff would always report drift.
live_rules=$(mktemp)
file_rules=$(mktemp)
trap 'rm -f "$live_rules" "$file_rules"' EXIT
printf '%s\n' "$live_policy" | yq eval '.rules' - > "$live_rules"
yq eval '.rules' "$policy" > "$file_rules"

if diff -u "$file_rules" "$live_rules" > /dev/null; then
  echo "PASS: the cluster serves the reviewed rules"
  exit 0
fi
echo "FAIL: the cluster policy differs from $policy" >&2
diff -u "$file_rules" "$live_rules" >&2 || true
echo "Update the GCP Secret Manager secret github-token-broker-policy in pingcap-testing-account, or revert the file." >&2
exit 1
