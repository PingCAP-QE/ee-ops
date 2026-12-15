#!/bin/sh
# Five ordinary YAML documents -> one verified runtime YAML file.
set -eu
umask 077

YQ_BINARY=${YQ_BINARY:-yq}
ZOT_BINARY=${ZOT_BINARY:-/usr/local/bin/zot-linux-amd64}
SH_BINARY=${SH_BINARY:-sh}
INPUT_DIR=${INPUT_DIR:-/inputs}
OUTPUT_DIR=${OUTPUT_DIR:-/run/zot}
POLL_INTERVAL=${POLL_INTERVAL:-5}

case "${1:---watch}" in
  --watch)
    trap 'exit 0' INT TERM
    while :; do
      # A separate shell preserves errexit inside --once, even in this condition.
      "$SH_BINARY" "$0" --once || :
      sleep "$POLL_INTERVAL"
    done
    ;;
  --once) ;;
  *) printf '%s\n' 'usage: merge-config.sh [--once|--watch]' >&2; exit 2 ;;
esac

stage=$(mktemp -d "$OUTPUT_DIR/.merge.XXXXXX")
finish() {
  status=$?
  trap - EXIT
  rm -rf "$stage"
  if [ "$status" -ne 0 ]; then
    printf '%s\n' 'configuration update rejected; keeping last valid output' >&2
  fi
  exit "$status"
}
trap finish EXIT
trap 'exit 0' INT TERM

# Kubelet atomically swaps ..data. Resolve it once, rather than reading a mixture
# of old/new files; local fixtures can use a normal directory.
source_dir=$INPUT_DIR
if [ -L "$INPUT_DIR/..data" ]; then
  source_dir=$(CDPATH= cd "$INPUT_DIR/..data" && pwd -P)
fi
for name in base.yaml bearer-oidc.yaml access-control.yaml projects.yaml sync.yaml region bucket accessKey accessSecret \
            redisPassword clientId clientSecret; do
  [ -s "$source_dir/$name" ]
  cp "$source_dir/$name" "$stage/$name"
done
export SNAPSHOT_DIR=$stage

# No duplicate map keys and no source is allowed to shadow another's leaves.
for name in base bearer-oidc access-control projects sync; do
  "$YQ_BINARY" ea -e '[.] | length == 1' "$stage/$name.yaml" >/dev/null 2>&1
  "$YQ_BINARY" -e \
    '[.. | select(tag == "!!map") | select((keys | length) != (keys | unique | length))] | length == 0' \
    "$stage/$name.yaml" >/dev/null 2>&1
done
"$YQ_BINARY" -e '
  tag == "!!map" and
  ((.http | has("accessControl")) == false) and
  ((.http.auth | has("bearer")) == false) and
  ((.extensions | has("sync")) == false) and
  ((.storage.storageDriver | has("accesskey")) == false) and
  ((.storage.storageDriver | has("secretkey")) == false) and
  ((.storage.storageDriver | has("region")) == false) and
  ((.storage.storageDriver | has("bucket")) == false) and
  ((.storage.storageDriver | has("regionendpoint")) == false) and
  ((.storage.cacheDriver | has("url")) == false) and
  ((.http.auth.openid.providers.google | has("clientid")) == false) and
  ((.http.auth.openid.providers.google | has("clientsecret")) == false)
' "$stage/base.yaml" >/dev/null 2>&1
"$YQ_BINARY" -e '
  ((keys | length) == 1) and has("http") and
  ((.http | keys | length) == 1) and (.http | has("auth")) and
  ((.http.auth | keys | length) == 1) and (.http.auth | has("bearer")) and
  (.http.auth.bearer | tag == "!!map")
' "$stage/bearer-oidc.yaml" >/dev/null 2>&1
# Reject the old empty users placeholder if the script projection updates
# before the ACL projection. The last valid config remains in service.
"$YQ_BINARY" -e '
  ((keys | length) == 1) and has("http") and
  ((.http | keys | length) == 1) and (.http | has("accessControl")) and
  (.http.accessControl | tag == "!!map") and
  ([.http.accessControl.repositories."personal/**".policies[] |
    select(has("users") and ((.users | length) == 0))] | length == 0)
' "$stage/access-control.yaml" >/dev/null 2>&1
"$YQ_BINARY" -e '
  ((keys | length) == 1) and has("extensions") and
  ((.extensions | keys | length) == 1) and (.extensions | has("sync")) and
  (.extensions.sync | tag == "!!map")
' "$stage/sync.yaml" >/dev/null 2>&1

# projects/ belongs exclusively to dynamic ACLs, except for the static deny
# fallback. Reject nested static rules (including globs) that could shadow them.
"$YQ_BINARY" -e '
  (.http.accessControl.repositories | to_entries |
   map(select(.key | test("^projects/[*][*]$"))) | length == 1) and
  (.http.accessControl.repositories | to_entries | all_c(
    (.key | test("^projects/") | not) or
    ((.key | test("^projects/[*][*]$")) and
     ((.value | @json) == ({"policies": []} | @json)))
  ))
' "$stage/access-control.yaml" >/dev/null 2>&1

# Permit only projects/ ACLs and deny-only legacy tombstones. A missing input
# must never fall back to "**".
"$YQ_BINARY" -e '
  ((keys | @json) == (["http"] | @json)) and (.http | (keys | @json) == (["accessControl"] | @json)) and
  (.http.accessControl | (keys | @json) == (["repositories"] | @json)) and
  (.http.accessControl.repositories | tag == "!!map") and
  ([.. | select(kind == "alias")] | length == 0)
' "$stage/projects.yaml" >/dev/null 2>&1
"$YQ_BINARY" -e '
  .http.accessControl.repositories | to_entries |
  all_c(
    (
      (.key | test("^projects/([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?/)+[*][*]$")) or
      ((.key | test("^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?/[*][*]$")) and
       (.key | test("^(projects|personal|mirrors|ttl-[^/]+)/") | not) and
       ((.value | keys | @json) == (["policies"] | @json)) and
       ((.value.policies | @json) == ([] | @json)))
    ) and
    (.value | tag == "!!map") and
    (.value | keys | all_c(. == "policies" or . == "anonymousPolicy" or . == "defaultPolicy")) and
    (.value.policies | tag == "!!seq") and
    (
      ((.value | has("defaultPolicy") | not) and
        (((.value | has("anonymousPolicy") | not) and (.value.policies | length == 0)) or
         ((.value.anonymousPolicy | @json) == ([] | @json)))) or
      (((.value.anonymousPolicy | @json) == (["read"] | @json)) and
       ((.value.defaultPolicy | @json) == (["read"] | @json)))
    ) and
    (.value.policies | all_c(
      (keys | (sort | @json) == (["actions","users"] | @json)) and
      ((.users | tag == "!!seq") and (.users | length == 1)) and
      ((.users[0] | tag == "!!str") and (.users[0] | test("^[^[:space:]@]+@[^[:space:]@]+$"))) and
      ((.actions | @json) == (["read"] | @json) or (.actions | @json) == (["read","create","update"] | @json) or
        (.actions | @json) == (["read","create","update","delete"] | @json))
    ))
  )
' "$stage/projects.yaml" >/dev/null 2>&1
"$YQ_BINARY" -e '
  (load(strenv(SNAPSHOT_DIR) + "/access-control.yaml").http.accessControl.repositories | keys |
   map(select(test("^projects/[*][*]$") | not) | split("/")[0])) as $reserved |
  (.http.accessControl.repositories | keys |
   map(select(test("^projects/") | not) | split("/")[0])) as $projects |
  (($reserved + $projects | unique | length) == (($reserved | unique | length) + ($projects | length)))
' "$stage/projects.yaml" >/dev/null 2>&1

candidate=$stage/config.yaml
# The merge itself is just yq's recursive map merge. Arrays are not appended.
"$YQ_BINARY" ea -P '. as $part ireduce ({}; . * $part)' \
  "$stage/base.yaml" "$stage/bearer-oidc.yaml" \
  "$stage/sync.yaml" >"$candidate" 2>/dev/null

# Recursive merge interprets glob keys. Append validated, disjoint entries literally.
"$YQ_BINARY" -i '
  .http.accessControl = load(strenv(SNAPSHOT_DIR) + "/access-control.yaml").http.accessControl |
  .http.accessControl.repositories += load(strenv(SNAPSHOT_DIR) + "/projects.yaml").http.accessControl.repositories
' "$candidate" >/dev/null 2>&1

# Bind raw Secret files, never interpolate their contents as YAML or templates.
if "$YQ_BINARY" -e '.storage.storageDriver.name == "s3"' "$candidate" >/dev/null 2>&1; then
  "$YQ_BINARY" -i '
    .storage.storageDriver.region = load_str(strenv(SNAPSHOT_DIR) + "/region") |
    .storage.storageDriver.regionendpoint = ("https://cos." + load_str(strenv(SNAPSHOT_DIR) + "/region") + ".myqcloud.com") |
    .storage.storageDriver.bucket = load_str(strenv(SNAPSHOT_DIR) + "/bucket") |
    .storage.storageDriver.accesskey = load_str(strenv(SNAPSHOT_DIR) + "/accessKey") |
    .storage.storageDriver.secretkey = load_str(strenv(SNAPSHOT_DIR) + "/accessSecret")
  ' "$candidate" >/dev/null 2>&1
fi
if "$YQ_BINARY" -e '.storage.cacheDriver.name == "redis"' "$candidate" >/dev/null 2>&1; then
  "$YQ_BINARY" -i '
    .storage.cacheDriver.url = ("redis://:" +
      (load_str(strenv(SNAPSHOT_DIR) + "/redisPassword") | @uri | sub("\\+"; "%20")) +
      "@redis-master:6379/0?dial_timeout=3&read_timeout=6s")
  ' "$candidate" >/dev/null 2>&1
fi
if "$YQ_BINARY" -e '.http.auth.openid.providers.google != null' "$candidate" >/dev/null 2>&1; then
  "$YQ_BINARY" -i '
    .http.auth.openid.providers.google.clientid = load_str(strenv(SNAPSHOT_DIR) + "/clientId") |
    .http.auth.openid.providers.google.clientsecret = load_str(strenv(SNAPSHOT_DIR) + "/clientSecret")
  ' "$candidate" >/dev/null 2>&1
fi
if [ -f "$OUTPUT_DIR/config.yaml" ] && cmp -s "$candidate" "$OUTPUT_DIR/config.yaml"; then
  exit 0
fi
if command -v timeout >/dev/null 2>&1; then
  timeout 30 "$ZOT_BINARY" verify "$candidate" >/dev/null 2>&1
else
  "$ZOT_BINARY" verify "$candidate" >/dev/null 2>&1
fi
if [ -L "$INPUT_DIR/..data" ]; then
  [ "$(CDPATH= cd "$INPUT_DIR/..data" && pwd -P)" = "$source_dir" ]
fi
chmod 0600 "$candidate"
mv -f "$candidate" "$OUTPUT_DIR/config.yaml"
printf '%s\n' 'verified YAML configuration published'
