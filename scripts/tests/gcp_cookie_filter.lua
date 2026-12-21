-- Run the actual Gateway script against synthetic header maps.
local function exchange(route, cookies, responses, skipRequest, host, rule)
  local fields = {[":authority"] = {host or "prow.pingcap.net"}, cookie = cookies}
  local headers = {}
  function headers:get(k) return (fields[k] or {})[1] end
  function headers:getNumValues(k) return #(fields[k] or {}) end
  function headers:getAtIndex(k, n) return fields[k][n + 1] end
  function headers:remove(k) fields[k] = nil end
  function headers:add(k, v)
    fields[k] = fields[k] or {}
    table.insert(fields[k], v)
  end
  local meta = {}
  function meta:set(ns, k, v)
    self[ns] = self[ns] or {}
    self[ns][k] = v
  end
  function meta:get(ns) return self[ns] end
  local handle = {}
  local response
  function handle:respond(headers, _) response = headers[":status"] end
  function handle:headers() return headers end
  function handle:streamInfo() return self end
  function handle:dynamicMetadata() return meta end
  function handle:routeName() return "httproute/" .. route .. "/rule/" .. (rule or 0) .. "/match/0/prow.pingcap.net" end
  if not skipRequest then envoy_on_request(handle) end
  if response then return "rejected", response end
  local sent = table.concat(fields.cookie or {}, "; ")
  fields = {["set-cookie"] = responses}
  envoy_on_response(handle)
  return sent, table.concat(fields["set-cookie"] or {}, "|")
end

local prow = "prow/prow"
local approval = "dl-approval/dl-approval-grants"
local csrf = "approval_csrf=synthetic"
local session = "oauth-session=code_123=="
local protected = "IdToken-ee-apps-v1=synthetic"
local deletion = "github_login=; Path=/; Expires=Thu, 01 Jan 1970 00:00:00 GMT; Secure"
local input = {session .. "; " .. protected, "unknown=1; " .. csrf}
local output = {protected, session .. "; Secure", csrf .. "; HttpOnly", deletion}
local sent, got = exchange(prow, input, output)
assert(sent == session and got == session .. "; Secure|" .. deletion)
sent, got = exchange(approval, input, output, false, "PROW.TIDB.NET:443")
assert(sent == csrf and got == csrf .. "; HttpOnly")
for _, route in ipairs({"tibuild/v2-tibuild-v2", "apps/ee-portal", "apps/ci-dashboard",
                        "dl/dl", "tekton-pipelines/tekton", "other/prow", "prow/prow-integrations"}) do
  sent, got = exchange(route, input, output)
  assert(sent == "" and got == "")
end
sent, got = exchange(prow, {session, session}, {session .. ", " .. protected})
assert(sent == "" and got == "")
sent, got = exchange(prow, {"access-token-session=abc==; github_login=some-user"}, {})
assert(sent == "access-token-session=abc==; github_login=some-user" and got == "")
sent, got = exchange(approval, {}, {protected}, true)
assert(got == protected, "OIDC local redirects must survive")
sent, got = exchange("github-token-broker/github-token-broker-gateway", {session}, {protected},
                     false, "github-token-broker-gcp.pingcap.net")
assert(sent == session and got == protected)
for rule = 1, 3 do
  sent, got = exchange(prow, input, output, false, nil, rule)
  assert(sent == "" and got == "", "only rule 0 points at Deck")
end
print("PASS: scoped request and response cookie filtering")

for _, member in ipairs({"apps/ee-portal", "tibuild/v2-tibuild-v2"}) do
  sent, got = exchange(member, {protected, protected}, {})
  assert(sent == "rejected" and got == "400", "ambiguous shared identity")
end
for _, guard in ipairs({"infra/ee-cookie-conflict", "infra/ee-build-cookie-conflict"}) do
  sent, got = exchange(guard, {protected, protected}, {})
  assert(sent == "rejected" and got == "400", "respond before changing a routing header")
end
