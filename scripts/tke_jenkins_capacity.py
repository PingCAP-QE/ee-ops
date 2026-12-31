"""Render a short-lived landing pad or verify its placement. No cluster writes."""
import argparse
import json
import subprocess

CONTEXT = "tke-pingcap-cicd"
ZONE = "topology.com.tencent.cloud.csi.cbs/zone"
SELECTOR = {"compute-class": "ee-application"}
IMAGE = "docker.io/library/alpine@sha256:25109184c71bdad752c8312a8623239686a9a2071e8825f20acb8f2198c3f659"


def get(kind, *names):
    return json.loads(subprocess.check_output([
        "kubectl", "--context", CONTEXT, "-n", "jenkins", "get", kind, *names, "-o", "json"
    ]))


def require(ok, message):
    if not ok:
        raise SystemExit(message)


def volume_zone(pv):
    # CBS volumes here have one mandatory topology term. Fail closed on ambiguity.
    terms = pv["spec"]["nodeAffinity"]["required"]["nodeSelectorTerms"]
    require(len(terms) == 1, "expected one CBS topology term")
    expr = terms[0]["matchExpressions"]
    require(len(expr) == 1 and expr[0]["key"] == ZONE and expr[0]["operator"] == "In"
            and len(expr[0]["values"]) == 1, "expected one CBS zone")
    return expr[0]["values"][0]


def reserve(name, zone):
    # Reserve the full production burst budget before handing off to the controller.
    cpu, mem = ("1", "4Gi") if name == "jenkins-staging" else ("12", "22Gi")
    return {
        "apiVersion": "v1", "kind": "Pod",
        "metadata": {"name": name + "-capacity", "namespace": "jenkins"},
        "spec": {
            "restartPolicy": "Never", "activeDeadlineSeconds": 1800,
            "terminationGracePeriodSeconds": 1, "automountServiceAccountToken": False,
            "nodeSelector": {**SELECTOR, ZONE: zone},
            "containers": [{
                "name": "reserve", "image": IMAGE, "command": ["sleep", "1800"],
                "resources": {"requests": {"cpu": cpu, "memory": mem}},
                "securityContext": {
                    "runAsNonRoot": True, "runAsUser": 65532, "readOnlyRootFilesystem": True,
                    "allowPrivilegeEscalation": False, "capabilities": {"drop": ["ALL"]},
                    "seccompProfile": {"type": "RuntimeDefault"},
                },
            }],
        },
    }


def ready(obj):
    return not obj["metadata"].get("deletionTimestamp") and any(
        c["type"] == "Ready" and c["status"] == "True" for c in obj["status"]["conditions"]
    )


def verify(pod, node, claims, zone):
    require(ready(pod), "Pod unavailable or deleting")
    require(ready(node) and not node["spec"].get("unschedulable"), "node unavailable")
    require(not any(t["effect"] in ("NoSchedule", "NoExecute")
                    for t in node["spec"].get("taints", [])), "node tainted")
    require(all(node["metadata"]["labels"].get(k) == v
                for k, v in {**SELECTOR, ZONE: zone}.items()), "wrong compute class or zone")
    # The scheduler can place the smaller initial request on another node during handoff.
    if pod["metadata"]["name"] in ("jenkins-capacity", "jenkins-0"):
        cpu = node["status"]["allocatable"]["cpu"]
        millicores = int(cpu[:-1]) if cpu.endswith("m") else int(cpu) * 1000
        require(millicores >= 12000, "node cannot accommodate production CPU limit")
    matches = [c for c in claims if c.get("status", {}).get("nodeName") == node["metadata"]["name"]]
    require(len(matches) == 1 and ready(matches[0]) and matches[0]["spec"].get("expireAfter") == "Never",
            "missing, expiring, deleting or unhealthy NodeClaim")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("instance", choices=["jenkins-staging", "jenkins"])
    parser.add_argument("action", choices=["render", "check", "verify"])
    args = parser.parse_args()
    name = args.instance
    pvc = get("pvc", name)
    require(pvc["status"]["phase"] == "Bound", "unbound PVC")
    zone = volume_zone(get("pv", pvc["spec"]["volumeName"]))
    manifest = reserve(name, zone)
    if args.action == "render":
        print(json.dumps(manifest, indent=2))
        return
    if args.action == "check":
        pod = get("pod", name + "-capacity")
        expected = manifest["spec"]["containers"][0]["resources"]["requests"]
        actual = pod["spec"]["containers"][0]["resources"]["requests"]
        require(all(actual.get(k) == v for k, v in expected.items()), "reservation size changed")
        require(pod["spec"]["nodeName"] != get("pod", name + "-0")["spec"]["nodeName"],
                "capacity must be on another node")
    else:
        pod = get("pod", name + "-0")
        sts = get("sts", name)
        require(pod["metadata"]["labels"]["controller-revision-hash"] == sts["status"]["updateRevision"],
                "controller has not adopted the latest template")
        require(any(v.get("persistentVolumeClaim", {}).get("claimName") == name
                    for v in pod["spec"]["volumes"]), "unexpected PVC")
    node = get("node", pod["spec"]["nodeName"])
    verify(pod, node, get("nodeclaims")["items"], zone)
    print(pod["metadata"]["name"], zone, node["metadata"]["name"], "placement verified")


if __name__ == "__main__":
    main()
