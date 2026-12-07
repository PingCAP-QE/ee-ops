#!/usr/bin/env python3
"""Compile non-secret zot sources into an ESO v2 template; never load credentials."""

import argparse
import copy
import json
import os
from pathlib import Path
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "apps/tencentcloud/zot/config"
OUTPUT = ROOT / "apps/tencentcloud/zot/pre/config.json.tmpl"
NAMES = ("base", "access-control", "sync")
REQUIRED = ("region", "bucket", "accessKey", "accessSecret", "REDIS_PASSWORD",
            "client-id", "client-secret", "personalUsers")
BINDINGS = {
    ("storage", "storageDriver", "region"): "region",
    ("storage", "storageDriver", "regionendpoint"): "cosEndpoint",
    ("storage", "storageDriver", "bucket"): "bucket",
    ("storage", "storageDriver", "accesskey"): "accessKey",
    ("storage", "storageDriver", "secretkey"): "accessSecret",
    ("storage", "cacheDriver", "url"): "redisUrl",
    ("http", "auth", "openid", "providers", "google", "clientid"): "client-id",
    ("http", "auth", "openid", "providers", "google", "clientsecret"): "client-secret",
    ("http", "accessControl", "repositories", "personal/**", "policies", 0, "users"): "personalUsers",
}
EXPRESSIONS = {
    name: '{{ index . "' + name + '" | mustToJson }}'
    for name in REQUIRED if name != "personalUsers"
}
EXPRESSIONS.update({
    "personalUsers": "{{ $personalUsers | mustToJson }}",
    "cosEndpoint": '{{ printf "https://cos.%s.myqcloud.com" .region | mustToJson }}',
    "redisUrl": '{{ printf "redis://:%s@redis-master:6379/0?dial_timeout=3&read_timeout=6s" (.REDIS_PASSWORD | urlquery | replace "+" "%20") | mustToJson }}',
})


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def load_parts(source):
    parts = {}
    for name in NAMES:
        try:
            value = json.loads(
                (source / (name + ".json")).read_text(),
                object_pairs_hook=unique_object,
                parse_constant=lambda _: (_ for _ in ()).throw(ValueError("non-finite JSON")),
            )
        except (OSError, ValueError) as error:
            # Do not include the input content (or parser exception) in output.
            raise ValueError("invalid or missing source: " + name) from error
        if not isinstance(value, dict):
            raise ValueError("source must be a JSON object: " + name)
        parts[name] = value
    return parts


def lookup(config, path):
    try:
        for key in path:
            config = config[key]
    except (KeyError, TypeError, IndexError) as error:
        raise ValueError("required configuration path is missing") from error
    return config


def compile_config(parts):
    if set(parts) != set(NAMES):
        raise ValueError("expected exactly Base, Access Control and Sync")
    base, acl, sync = (copy.deepcopy(parts[name]) for name in NAMES)
    if not all(isinstance(value, dict) for value in (base, acl, sync)):
        raise ValueError("configuration sources must be objects")
    if not set(base) <= {"log", "storage", "http", "extensions"}:
        raise ValueError("Base contains an unowned root field")
    if not {"repositories", "groups", "adminPolicy"} <= set(acl):
        raise ValueError("Access Control is incomplete")
    if not set(acl) <= {"repositories", "groups", "adminPolicy"}:
        raise ValueError("Access Control contains an unowned field")
    http, extensions = lookup(base, ("http",)), lookup(base, ("extensions",))
    if not isinstance(http, dict) or not isinstance(extensions, dict):
        raise ValueError("HTTP and extensions must be objects")
    if "accessControl" in http or "sync" in extensions:
        raise ValueError("configuration ownership conflict")
    if not {"enable", "registries", "credentialsFile"} <= set(sync):
        raise ValueError("Sync is incomplete")
    http["accessControl"] = acl
    extensions["sync"] = sync
    for path, name in BINDINGS.items():
        if lookup(base, path) != {"$input": name}:
            raise ValueError("required input binding was removed or replaced")
    replacements = {}

    def encode(value, path=()):
        if isinstance(value, dict):
            if "$input" in value:
                name = BINDINGS.get(path)
                if value != {"$input": name} or name not in EXPRESSIONS:
                    raise ValueError("unknown or misplaced input binding")
                token = "@@ZOT_INPUT_" + str(len(replacements)) + "@@"
                replacements[json.dumps(token)] = EXPRESSIONS[name]
                return token
            return {check_string(key): encode(item, path + (key,))
                    for key, item in value.items()}
        if isinstance(value, list):
            return [encode(item, path + (index,)) for index, item in enumerate(value)]
        if isinstance(value, str):
            return check_string(value)
        return value

    def check_string(value):
        if any(token in value for token in ("{{", "}}", "@@ZOT_INPUT_")):
            raise ValueError("template expressions are not allowed in JSON sources")
        return value

    body = json.dumps(encode(base), indent=2, ensure_ascii=True, allow_nan=False)
    for token, expression in replacements.items():
        body = body.replace(token, expression)
    header = ['{{/* Generated by scripts/generate_zot_config.py; edit config/*.json, not this file. */}}']
    for key in REQUIRED:
        header.append('{{- if not (index . "' + key + '") -}}{{ fail "missing required input: '
                      + key + '" }}{{- end -}}')
    header.extend([
        '{{- $personalUsers := mustFromJson .personalUsers -}}',
        '{{- if not (kindIs "slice" $personalUsers) -}}{{ fail "personalUsers must be an array" }}{{- end -}}',
        '{{- range $user := $personalUsers -}}',
        '{{- if or (not (kindIs "string" $user)) (not $user) -}}{{ fail "personalUsers must contain non-empty strings" }}{{- end -}}',
        '{{- end -}}',
    ])
    return "\n".join(header) + "\n" + body + "\n"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=SOURCE)
    parser.add_argument("--output", type=Path, default=OUTPUT)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args(argv)
    try:
        content = compile_config(load_parts(args.source))
        if args.check:
            if not args.output.is_file() or args.output.read_text() != content:
                raise ValueError("generated template is stale; run scripts/generate_zot_config.py")
        else:
            # Only unrendered templates are written. Never accept real secret input.
            with tempfile.NamedTemporaryFile(mode="w", dir=args.output.parent, delete=False) as output:
                temporary = Path(output.name)
                try:
                    output.write(content)
                    output.close()
                    os.replace(temporary, args.output)
                finally:
                    temporary.unlink(missing_ok=True)
    except (OSError, ValueError) as error:
        print(str(error), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
