"""Count Envoy responses by fixed route group. Never echo input fields."""
import json
import re
import sys
from collections import Counter, defaultdict


PREFIXES = {
    "/web/assets": "assets", "/web": "pages",
    "/tibuild/web": "old-build", "/tibuild/assets": "old-build",
    "/tibuild/api/v2": "build", "/ee": "old-ee",
    "/dl/grants/api/v1": "delivery", "/dl/grants": "old-delivery",
    "/gsa/api/v1/upstreams": "catalog", "/gsa-broker/api/v1": "gsa",
    "/github-broker/api/v1": "github",
}
SESSION = {prefix + suffix for prefix in ("/web", "/tibuild", "/dl/grants")
           for suffix in ("/oauth2/callback", "/logout")} | {"/dl/grants/login"}
COLUMNS = ("2xx", "3xx", "401", "403", "404", "410", "4xx-rest", "5xx", "other")


# Envoy can log the upstream URL after a successful rewrite and the
# external URL on a denial. Never attribute a generic /api path by itself.
REWRITES = {
    "httproute/apps/gsa-advisory-forks": ("/v1/upstreams", "/gsa/api"),
    "httproute/dl-approval/dl-approval-grants": ("/api/v1", "/dl/grants"),
    "httproute/tibuild/v2-tibuild-v2": ("/api/v2", "/tibuild"),
}


def group(path, method, route):
    if isinstance(route, str):
        rule = REWRITES.get(route.partition("/rule/")[0])
        if rule:
            prefix, base = rule
            if path == prefix or path.startswith(prefix + "/"):
                path = base + path
            elif base == "/dl/grants" and not path.startswith(base):
                path = base + path
    if path in SESSION:
        return "session"
    if method == "POST" and re.fullmatch(
            r"/dl/grants/api/v1/requests/[^/]+/(approve|reject|revoke)", path):
        return "decisions"
    for prefix, name in PREFIXES.items():
        if path == prefix or path.startswith(prefix + "/"):
            return name


def bucket(code):
    if code in (401, 403, 404, 410):
        return str(code)
    return {2: "2xx", 3: "3xx", 4: "4xx-rest", 5: "5xx"}.get(code // 100, "other")


def report(lines):
    rows = defaultdict(Counter)
    invalid = 0
    for line in lines:
        try:
            entry = json.loads(line)
            host = entry[":authority"]
            url = entry["x-envoy-origin-path"]
            code = entry["response_code"]
            if not isinstance(url, str) or type(code) is not int or not isinstance(host, str):
                raise ValueError
        except (ValueError, KeyError, TypeError, RecursionError):
            invalid += 1
            continue
        if host.lower().removesuffix(":443") not in ("prow.pingcap.net", "prow.tidb.net"):
            continue
        name = group(url.partition("?")[0], entry.get("method"), entry.get("route_name"))
        if name:
            rows[name][bucket(code)] += 1

    print(f"group          total  {'  '.join(COLUMNS)}  (unparsed={invalid})")
    if not rows:
        print("NO DATA")
    for name, counts in sorted(rows.items()):
        cells = "  ".join(f"{counts[k]:{len(k)}d}" for k in COLUMNS)
        print(f"{name:14} {sum(counts.values()):5}  {cells}")


if __name__ == "__main__":
    report(sys.stdin.buffer)
