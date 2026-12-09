#!/usr/bin/env bash
# Guard: no new unauthenticated path into the `ee-cd` EventListeners.
#
# Every EventListener in `ee-cd` turns an HTTP request into a PipelineRun or
# TaskRun that runs with the namespace's release credentials. An unauthenticated
# request is therefore enough to start that work, and with NetworkPolicy
# enforcement still off on the GCP cluster (`docs/github-token-broker-https.md`)
# an in-cluster Pod is enough to send one (Helix finding on
# `[Requirement: tenant-isolation-best-practices]`).
#
# A trigger group counts as authenticated when one of its interceptors verifies
# the sender: a `github`/`gitlab`/`bitbucket` interceptor with a `secretRef`, i.e.
# an HMAC check over the raw body. The CEL filter alone (matching a header or a
# body field) is NOT authentication: the request body is attacker-controlled.
#
# The remaining groups are allowed only when the EventListener says so, in its
# own manifest:
#
#   metadata:
#     annotations:
#       tekton.pingcap.net/unauthenticated-groups: "harbor-image-pushed,request-build"
#       tekton.pingcap.net/unauthenticated-reason: >
#         <why, and what the producer needs to do to sign>
#
# The guard fails when an unauthenticated group is not declared, when a declared
# group no longer exists (a stale exemption hides a new gap), and when the reason
# is missing or too short to be a reason.
#
# This is a report-and-block guard, not authentication: it keeps the surface from
# growing silently. Closing the listed groups is a producer change (Harbor, the
# TiBuild notification service), tracked in docs/tekton-eventlistener-auth.md.
set -euo pipefail

repo_root=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)

if ! command -v python3 >/dev/null 2>&1; then
  echo "FAIL: python3 is required to run this guard" >&2
  exit 1
fi
if ! command -v yq >/dev/null 2>&1; then
  echo "FAIL: yq is required to run this guard" >&2
  exit 1
fi

# yq renamed the JSON output flag over time: CI pins v4.6.x where it is `-j`,
# newer releases deprecated it in favour of `-o=json`.
yq_json_flag=-j
if yq eval --help 2>&1 | grep -q -- '--output-format'; then
  yq_json_flag=-o=json
fi

listeners="${repo_root}/apps/gcp/tekton/configs/triggers/event-listeners"
if [[ ! -d "${listeners}" ]]; then
  echo "FAIL: ${listeners} does not exist" >&2
  exit 1
fi

python3 - "${listeners}" "${yq_json_flag}" <<'PY'
import json
import subprocess
import sys
from pathlib import Path

listeners_dir = Path(sys.argv[1])
yq_flag = sys.argv[2]

AUTHENTICATING_INTERCEPTORS = {"github", "gitlab", "bitbucket"}
GROUP_ANNOTATION = "tekton.pingcap.net/unauthenticated-groups"
REASON_ANNOTATION = "tekton.pingcap.net/unauthenticated-reason"
MIN_REASON = 40


def load(path):
    """Return every EventListener document in the file, compacted to one line each."""
    out = subprocess.run(
        ["yq", "eval", "--no-doc", yq_flag, "-I=0",
         'select(.kind == "EventListener")', str(path)],
        check=True, capture_output=True, text=True,
    ).stdout
    return [json.loads(line) for line in out.splitlines() if line.strip()]


def verifies_sender(interceptors):
    for interceptor in interceptors or []:
        ref = (interceptor or {}).get("ref") or {}
        if ref.get("name") not in AUTHENTICATING_INTERCEPTORS:
            continue
        for param in interceptor.get("params") or []:
            param = param or {}
            if param.get("name") != "secretRef":
                continue
            value = param.get("value")
            if isinstance(value, dict) and value.get("secretName"):
                return True
    return False


failures = []
declared_surface = []

for path in sorted(listeners_dir.glob("*.yaml")):
    for doc in load(path):
        name = (doc.get("metadata") or {}).get("name") or path.name
        annotations = (doc.get("metadata") or {}).get("annotations") or {}
        declared = {
            group.strip()
            for group in (annotations.get(GROUP_ANNOTATION) or "").split(",")
            if group.strip()
        }
        reason = (annotations.get(REASON_ANNOTATION) or "").strip()

        groups = (doc.get("spec") or {}).get("triggerGroups") or []
        if not groups:
            failures.append(f"{path.name}: EventListener {name} has no triggerGroups")
            continue

        unauthenticated = []
        for group in groups:
            group = group or {}
            group_name = group.get("name") or "<unnamed>"
            if not verifies_sender(group.get("interceptors")):
                unauthenticated.append(group_name)

        missing = sorted(set(unauthenticated) - declared)
        if missing:
            failures.append(
                "%s: group(s) %s accept requests without verifying the sender and are "
                "not declared. Add a %s interceptor with a secretRef, or declare them "
                "in %s with %s."
                % (path.name, ", ".join(missing), "github", GROUP_ANNOTATION, REASON_ANNOTATION)
            )

        stale = sorted(declared - {g.get("name") for g in groups if g})
        if stale:
            failures.append(
                "%s: %s names %s, which no longer exist(s); remove the stale exemption."
                % (path.name, GROUP_ANNOTATION, ", ".join(stale))
            )

        if declared and len(reason) < MIN_REASON:
            failures.append(
                "%s: %s is %d characters; state why the group cannot verify the sender "
                "and what the producer must change (at least %d)."
                % (path.name, REASON_ANNOTATION, len(reason), MIN_REASON)
            )

        if unauthenticated:
            declared_surface.append(f"{name}: {', '.join(unauthenticated)}")

if failures:
    for failure in failures:
        print(f"FAIL: {failure}")
    sys.exit(1)

if declared_surface:
    print("PASS: unauthenticated EventListener surface is declared and unchanged:")
    for entry in declared_surface:
        print(f"  - {entry}")
    print("  These groups still need a producer-side signature; see docs/tekton-eventlistener-auth.md.")
else:
    print("PASS: every EventListener trigger group verifies the sender.")
PY
