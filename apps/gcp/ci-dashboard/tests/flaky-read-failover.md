# Flaky read failover: validation and rollout checks

On 2026-11-29 at 05:39 UTC one Dashboard replica timed out dialing TiDB (PyMySQL
2003) on `period_comparison` and `issue_case_rates` and returned HTTP 500. A
separate `top-cases` read stalled waiting for the first result packet (2013);
Envoy returned 504 before the app's 35s socket timeout. The other Dashboard
replica handled requests in the same window. This change tolerates a failed
replica; it does not diagnose or repair the database network path.

At the time of the incident the TiDB statement summary's matching Top Cases
bucket had a maximum of 2.04s. In the retained 05:32–07:12 UTC sample, the maxima
were 5.25s for Top Cases (40 executions), 0.15s for period summaries (51), and
2.47s for weekly Issue queries (18). These are statement timings, not HTTP
percentiles or a guarantee for wider date windows. The 8s first attempt leaves
roughly 7s for recovery under the unchanged 15s total. A legitimate request
needing more than 8s on either replica can now fail earlier. The app may still
be running after Envoy stops waiting; the retry can issue another read. There
is only one retry, no hedging, and only the three exact GET paths opt in. An
unrelated app 500 on those paths can also be tried once, but will still fail if
it reproduces on the next endpoint.

Before rollout:

- Render `kubectl kustomize apps/gcp/ci-dashboard` and validate the HTTPRoute,
  BackendTrafficPolicy, and SecurityPolicy against the installed CRDs with
  server dry-run. Do not change the live objects while testing.
- Translate with Envoy Gateway 1.9.3. Check that the new exact matches precede
  the catch-all; rewrites preserve query strings; the three retry policies
  have one retry, 8s per try, 15s total, and the previous-host predicate;
  and the catch-all has no retry. Both routes must use the same OIDC filter and
  forward the ID token as before; the callback stays on the catch-all.
- In an isolated Envoy 1.39.5 test with two fake backends, confirm 500 and
  stalled first attempts recover on the other backend. When both fail, verify
  a maximum of two attempts and a 504 by 15s for a double stall. Verify 401,
  422, POST, and the aggregate route are not retried by this policy.

After rollout, check `Accepted`/`ResolvedRefs` for the new route and `Accepted`
for both policies. Verify anonymous requests go through company login and a
signed-in user can open the affected scopes and query broader date windows.
Compare per-route retry, timeout, final 5xx, and latency metrics and the app's
DB timeout counts; inspect Envoy upstream endpoints on retries. Roll back the
route/policy and remove its OIDC target together if authenticated requests
regress, or if retries increase load or timeouts without recovering requests.
