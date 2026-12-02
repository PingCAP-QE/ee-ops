#!/usr/bin/env bash
# Prove the vendored authorization registry still matches the revision it is
# pinned to.
#
# The registry is reviewed in ee-apps and applied from a copy in this repository
# (apps/gcp/authzd/registry/), because the deployment must not depend on a
# hand-edited copy in Secret Manager. The copy records where it came from in
# registry/SOURCE; this check fetches that exact revision and compares, so a
# change to the reviewed file is a deliberate re-pin rather than a silent
# divergence.
#
#   scripts/check_authz_registry_pin.sh
#
# Exit codes: 0 identical, 1 drift, 2 cannot run.
set -euo pipefail

repo_root=${AUTHZ_REPO_ROOT:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}
registry_dir=${AUTHZ_REGISTRY_DIR:-$repo_root/apps/gcp/authzd/registry}
source_file="$registry_dir/SOURCE"
vendored="$registry_dir/registry-v1.json"

for tool in curl python3; do
  if ! command -v "$tool" >/dev/null 2>&1; then
    echo "FAIL: required tool '$tool' is not installed" >&2
    exit 2
  fi
done

if [ ! -r "$source_file" ] || [ ! -r "$vendored" ]; then
  echo "FAIL: expected $source_file and $vendored" >&2
  exit 2
fi

repo=$(sed -n 's/^repo=//p' "$source_file")
ref=$(sed -n 's/^ref=//p' "$source_file")
path=$(sed -n 's/^path=//p' "$source_file")
if [ -z "$repo" ] || [ -z "$ref" ] || [ -z "$path" ]; then
  echo "FAIL: $source_file must set repo, ref and path" >&2
  exit 2
fi

tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT

url="https://raw.githubusercontent.com/${repo}/${ref}/${path}"
if ! curl -fsSL --retry 3 --retry-delay 2 -o "$tmp/upstream.json" "$url" 2>"$tmp/curl.err"; then
  echo "FAIL: cannot fetch $url" >&2
  sed 's/^/  /' "$tmp/curl.err" >&2
  exit 2
fi

python3 - "$tmp/upstream.json" "$vendored" "$repo" "$ref" <<'PY'
import json
import sys

upstream_path, vendored_path, repo, ref = sys.argv[1:5]

try:
    upstream = json.load(open(upstream_path))
    vendored = json.load(open(vendored_path))
except json.JSONDecodeError as err:
    sys.exit("FAIL: cannot parse registry json: %s" % err)

problems = []
if upstream.get("version") != vendored.get("version"):
    problems.append("version: %s pinned %r, upstream %r" % (repo, vendored.get("version"), upstream.get("version")))

ours = {r.get("id"): r for r in vendored.get("routes", [])}
theirs = {r.get("id"): r for r in upstream.get("routes", [])}
for rule_id in sorted(set(ours) - set(theirs)):
    problems.append("rule %s: vendored but absent upstream" % rule_id)
for rule_id in sorted(set(theirs) - set(ours)):
    problems.append("rule %s: upstream but not vendored" % rule_id)
for rule_id in sorted(set(ours) & set(theirs)):
    for field in sorted(set(ours[rule_id]) | set(theirs[rule_id])):
        if ours[rule_id].get(field) != theirs[rule_id].get(field):
            problems.append("rule %s: %s vendored %r, upstream %r" % (rule_id, field, ours[rule_id].get(field), theirs[rule_id].get(field)))

if problems:
    print("not ok - the vendored registry no longer matches %s@%s" % (repo, ref[:12]))
    for problem in problems:
        print("  " + problem)
    print("  re-pin: copy %s into registry/registry-v1.json and update registry/SOURCE" % sys.argv[1])
    sys.exit(1)

print("ok - vendored registry matches %s@%s (%d rules)" % (repo, ref[:12], len(ours)))
PY
