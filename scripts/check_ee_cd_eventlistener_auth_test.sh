#!/usr/bin/env bash
# Self-test for check_ee_cd_eventlistener_auth.sh.
#
# Every case writes throwaway EventListener fixtures into a temp "repo" (the
# guard derives its repo root from its own location, so it is copied next to the
# fixtures) and asserts the guard's exit code. Run it directly; it needs python3
# and yq on PATH.
set -euo pipefail

script_dir=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
guard="$script_dir/check_ee_cd_eventlistener_auth.sh"

for tool in python3 yq; do
  if ! command -v "${tool}" >/dev/null 2>&1; then
    echo "FAIL: ${tool} is required to run this self-test" >&2
    exit 1
  fi
done

tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT

mkdir -p "$tmp/scripts"
cp "$guard" "$tmp/scripts/"

fixtures="$tmp/apps/gcp/tekton/configs/triggers/event-listeners"
mkdir -p "$fixtures"

reason="fixture reason: the producer cannot sign the body, so this surface is declared"

write_listener() {
  # write_listener <file> <annotations-yaml> <group-name> <github-secretref: yes|no>
  local file=$1 annotations=$2 group=$3 signed=$4
  {
    printf 'apiVersion: triggers.tekton.dev/v1beta1\nkind: EventListener\nmetadata:\n  name: fixture\n'
    if [[ -n "${annotations}" ]]; then
      printf '%s\n' "${annotations}"
    fi
    printf 'spec:\n  triggerGroups:\n    - name: %s\n      interceptors:\n' "${group}"
    if [[ "${signed}" == "yes" ]]; then
      printf '        - ref: { name: github }\n          params:\n            - name: secretRef\n              value: { secretName: s, secretKey: k }\n'
    else
      printf '        - ref: { name: cel }\n          params:\n            - name: filter\n              value: "body.type == 1"\n'
    fi
  } >"${fixtures}/${file}"
}

expect() {
  local want=$1 name=$2
  set +e
  bash "$tmp/scripts/check_ee_cd_eventlistener_auth.sh" >/dev/null 2>&1
  local got=$?
  set -e
  if [[ "${got}" -ne "${want}" ]]; then
    echo "FAIL: ${name}: expected exit ${want}, got ${got}" >&2
    exit 1
  fi
}

rm -f "${fixtures}"/*.yaml
write_listener signed.yaml "" group yes
expect 0 "verified sender passes"

rm -f "${fixtures}"/*.yaml
write_listener open.yaml "" group no
expect 1 "undeclared unauthenticated group fails"

rm -f "${fixtures}"/*.yaml
write_listener declared.yaml "  annotations:
    tekton.pingcap.net/unauthenticated-groups: \"group\"
    tekton.pingcap.net/unauthenticated-reason: \"${reason}\"" group no
expect 0 "declared surface with a reason passes"

rm -f "${fixtures}"/*.yaml
write_listener stale.yaml "  annotations:
    tekton.pingcap.net/unauthenticated-groups: \"gone\"
    tekton.pingcap.net/unauthenticated-reason: \"${reason}\"" group no
expect 1 "stale exemption fails"

rm -f "${fixtures}"/*.yaml
write_listener noreason.yaml "  annotations:
    tekton.pingcap.net/unauthenticated-groups: \"group\"" group no
expect 1 "declaration without a reason fails"

echo "PASS: check_ee_cd_eventlistener_auth.sh self-test"
