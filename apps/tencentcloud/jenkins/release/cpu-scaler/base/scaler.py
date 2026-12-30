"""One controller per process. No persistence, eviction or template writes."""
import argparse
from datetime import datetime
import http.client
import json
from pathlib import Path
import re
import ssl
import time

SA = Path("/var/run/secrets/kubernetes.io/serviceaccount")
# (request, limit) in millicores. Staging runs on two-vCPU nodes.
PROFILES = {
    "jenkins-staging": [(500, 1500), (1000, 2000), (1500, 2000)],
    "jenkins": [(2000, 8000), (4000, 10000), (6000, 12000), (8000, 14000)],
}
STARTUP = {"jenkins": (4000, 8000), "jenkins-staging": (1000, 2000)}
POLL = 30
MAX_AGE = 90


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def cpu(value):
    match = re.fullmatch(r"([0-9]+(?:\.[0-9]+)?)([num]?)", value)
    require(match, "invalid CPU quantity")
    return float(match[1]) * {"n": 1e-6, "u": 0.001, "m": 1, "": 1000}[match[2]]


def budget(resources):
    return tuple(cpu(resources[key]["cpu"]) for key in ("requests", "limits"))


def stamp(value):
    return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()


def inspect(instance, pod, metrics, now):
    meta, spec, status = pod["metadata"], pod["spec"], pod["status"]
    name = instance + "-0"
    require(meta["name"] == name and not meta.get("deletionTimestamp"), "wrong or deleting Pod")
    require(any(o.get("controller") and o["kind"] == "StatefulSet" and o["name"] == instance
                for o in meta["ownerReferences"]), "unexpected owner")
    conditions = {c["type"] for c in status["conditions"] if c["status"] == "True"}
    require("Ready" in conditions and not conditions.intersection(
        {"PodResizePending", "PodResizeInProgress"}), "not ready or resize outstanding")
    index, container = next((i, c) for i, c in enumerate(spec["containers"]) if c["name"] == "jenkins")
    require(all(r["restartPolicy"] == "NotRequired" for r in container.get("resizePolicy", [])
                if r["resourceName"] == "cpu"), "resize requires restart")
    current = budget(container["resources"])
    actual = next(c for c in status["containerStatuses"] if c["name"] == "jenkins")
    require(actual["ready"] and budget(actual["resources"]) == current, "resize not applied")
    require(current in PROFILES[instance] or current == STARTUP[instance], "unmanaged CPU settings")
    ts = stamp(metrics["timestamp"])
    require(metrics["metadata"]["name"] == name and 0 <= now - ts <= MAX_AGE, "stale or wrong metrics")
    window = re.fullmatch(r"(\d+(?:\.\d+)?)s", metrics["window"])
    require(window and 0 < float(window[1]) <= MAX_AGE, "invalid metrics window")
    require(ts - float(window[1]) >= stamp(actual["state"]["running"]["startedAt"]),
            "sample predates container")
    usage = next(c["usage"] for c in metrics["containers"] if c["name"] == "jenkins")
    key = (meta["uid"], actual["restartCount"], current)
    return index, key, ts, cpu(usage["cpu"])


class Window:
    """Require consecutive fresh observations. Restarting forgets all evidence."""
    def __init__(self):
        self.key = self.last = self.since = None

    def decide(self, instance, key, ts, usage, quiet):
        current = key[-1]
        levels = PROFILES[instance]
        i = next(i for i, pair in enumerate(levels) if pair[0] == current[0])
        if usage >= min(current[1] * 0.75, current[0] * 1.25) and i + 1 < len(levels):
            target, delay = levels[i + 1], 120
        elif i and usage < levels[i - 1][0] * 0.7 and quiet():
            target, delay = levels[i - 1], 1800
        else:
            target, delay = None, 0
        identity = (key, target)
        if self.key != identity or ts < self.last or ts - self.last > MAX_AGE:
            self.key, self.since = identity, ts
        self.last = ts
        if target and ts - self.since >= delay:
            self.since = ts
            return target
        return None


def patch(pod, index, target):
    path = f"/spec/containers/{index}"
    return [
        {"op": "test", "path": "/metadata/uid", "value": pod["metadata"]["uid"]},
        {"op": "test", "path": "/metadata/resourceVersion", "value": pod["metadata"]["resourceVersion"]},
        {"op": "test", "path": path + "/name", "value": "jenkins"},
        *[{"op": "replace", "path": path + "/resources/" + k + "/cpu", "value": f"{v}m"}
          for k, v in zip(("requests", "limits"), target)],
    ]


def request(conn, path, headers, patch_ops=None):
    try:
        body = None if patch_ops is None else json.dumps(patch_ops)
        conn.request("GET" if body is None else "PATCH", path, body, headers)
        response = conn.getresponse()
        require(response.status == 200, f"{path} HTTP {response.status}")
        return json.loads(response.read(2 * 1024 * 1024))
    finally:
        conn.close()


def api(path, patch_ops=None):
    headers = {"Authorization": "Bearer " + (SA / "token").read_text().strip(),
               "Content-Type": "application/json-patch+json", "Accept": "application/json"}
    conn = http.client.HTTPSConnection("kubernetes.default.svc", timeout=5,
                                       context=ssl.create_default_context(cafile=str(SA / "ca.crt")))
    return request(conn, path, headers, patch_ops)


def idle(instance):
    # No Kubernetes credentials on Jenkins requests. Never follow redirects.
    start = time.monotonic()
    conn = http.client.HTTPConnection(instance + ".jenkins.svc", 8080, timeout=3)
    data = request(conn, f"/{instance}/queue/api/json?tree=items[id]", {})
    return data["items"] == [] and time.monotonic() - start < 2


def tick(instance, window, apply):
    path = f"/namespaces/jenkins/pods/{instance}-0"
    pod = api("/api/v1" + path)
    metrics = api("/apis/metrics.k8s.io/v1beta1" + path)
    index, key, ts, usage = inspect(instance, pod, metrics, time.time())
    target = window.decide(instance, key, ts, usage, lambda: idle(instance))
    print(json.dumps(dict(instance=instance, usage_m=round(usage, 2), current=key[-1],
                          sample=ts, target=target, apply=apply)))
    if target and apply:
        api("/api/v1" + path + "/resize", patch(pod, index, target))
        print("resize accepted", target)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("instance", choices=PROFILES)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    window = Window()
    while True:
        try:
            tick(args.instance, window, args.apply)
        except Exception as exc:
            window = Window()
            print("holding", type(exc).__name__, str(exc)[:200])
        time.sleep(POLL)


if __name__ == "__main__":
    main()
