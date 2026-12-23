#!/usr/bin/env python3
"""Standalone probe for the Unraid GraphQL API (Unraid 7.2+, tested on 7.4.0).

The official API lives at POST /graphql and authenticates with an ``x-api-key``
header.  This script is read-only: it only ever sends GraphQL *query*
operations.

Modes
-----
probe       (default)  run a small set of confirmed read-only queries
introspect             dump the full GraphQL schema (bounded introspection)
                       and then run the confirmed queries
show-schema            print the built-in Unraid 7.4.0 schema snapshot
                       (no server or API key needed)

Usage
-----
    export UNRAID_API_KEY=...            # or pass --api-key (never logged)
    python scripts/unraid_probe.py --introspect
    python scripts/unraid_probe.py --introspect --no-run
    python scripts/unraid_probe.py --show-schema
    python scripts/unraid_probe.py --url https://192.168.0.215/graphql

Only the standard library is required; ``requests`` is used when available.
The API key is redacted from every printed line and exception message.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import ssl
import sys
import urllib.error
import urllib.request
import warnings

try:  # optional dependency: silence its unverified-TLS spam (we warn once)
    from urllib3.exceptions import InsecureRequestWarning

    warnings.simplefilter("ignore", InsecureRequestWarning)
except ImportError:  # pragma: no cover - requests/urllib3 not installed
    pass

DEFAULT_URL = "https://192.168.0.215/graphql"

# Bounded introspection: never explode on a large schema.
MAX_DEPTH = 4
MAX_TYPES = 50
MAX_FIELDS_PER_TYPE = 60

# Top-level query fields worth expanding during introspection.
INTERESTING_FIELDS = ("info", "array", "disks", "docker", "vms", "metrics", "shares", "notifications")

# Field names that appear in the official docs (docs.unraid.net/API).  Fields
# not in this set are marked NEW/UNKNOWN so the user can spot undocumented
# extras (e.g. extra memory fields beyond total/used/free).
DOCUMENTED_FIELDS = {
    "os", "platform", "distro", "release", "uptime",
    "cpu", "manufacturer", "brand", "cores", "threads",
    "array", "state", "capacity", "disks", "free", "used", "total",
    "name", "size", "status", "temp",
    "docker", "containers", "id", "names", "autoStart",
    "vms", "domains", "id",
    "memory",
}

# Fields confirmed by live introspection on Unraid 7.4.0 (192.168.0.215,
# 23-12-2026) but NOT in the official docs.  They are shown without the
# NEW/UNKNOWN marker because they are verified to exist.
VERIFIED_UNDOCUMENTED_FIELDS = {
    # metrics.memory (MemoryUtilization) -- extra fields beyond total/used/free
    "available", "buffcache", "percentTotal",
    # vms.domains items are VmDomain: { id, name, state }
    "domain",
    # array.disks (ArrayDisk) extras useful for a dashboard
    "device", "rotational", "numReads", "numWrites", "numErrors",
    "fsSize", "fsFree", "fsUsed", "isSpinning", "warning", "critical",
    # info.os extras
    "kernel", "arch", "hostname", "codename",
    # info.cpu extras
    "speed", "processors", "vendor", "family", "model",
    # metrics
    "temperature", "network",
    # notifications
    "overview", "list", "warningsAndAlerts", "unread", "archive",
    # shares
    "share", "shares",
}

# Snapshot of the live 7.4.0 schema for the fields we care about, captured
# with --introspect on 192.168.0.215 on 23-12-2026.  Use --show-schema to
# print it without contacting the server.  Key facts:
#   - docker { containers { id names state status autoStart } }  (NOT dockerContainers)
#   - info.memory is InfoMemory { id layout } only -- real memory numbers are
#     in metrics.memory (MemoryUtilization): total/used/free/available/
#     buffcache/percentTotal.  "used" includes Linux cache, hence ~99%.
#   - vms { id domains { id name state } } -- domains items are VmDomain.
#   - array.disks items are ArrayDisk with temp (Int, null without sensor).
#   - disk (top level) is the physical Disk type with temperature (Float).
LIVE_SCHEMA_740 = """\
Unraid 7.4.0 schema snapshot (live introspection, 23-12-2026):

query root (selected):
    info        Info!          array  UnraidArray!   disks  [ArrayDisk!]
    docker      Docker         vms    Vms            metrics Metrics!
    shares      [Share!]       notifications Notifications

info: Info { os InfoOs, cpu InfoCpu, memory InfoMemory, versions InfoVersions, ... }
  InfoOs:   platform distro release uptime kernel arch hostname codename ...
  InfoCpu:  manufacturer brand cores threads speed processors vendor family model ...
  InfoMemory: id layout            # NO total/used/free here!

metrics: Metrics { cpu CpuUtilization, memory MemoryUtilization,
                   temperature TemperatureMetrics, network [NetworkInterface!] }
  MemoryUtilization: total used free available buffcache percentTotal swap* ...
  # "used" includes buff/cache -> shows ~99% on a healthy server;
  # prefer "available" or total-buffcache for real usage.

array: UnraidArray { state ArrayState, capacity ArrayCapacity, disks [ArrayDisk!], ... }
  ArrayCapacity: kilobytes Capacity, disks Capacity { free used total }
  ArrayDisk: id idx name device size status temp rotational numReads numWrites
             numErrors fsSize fsFree fsUsed isSpinning warning critical ...
  # temp is Int and null when the disk has no temperature sensor.

docker: Docker { containers [DockerContainer!], networks, container, logs, ... }
  DockerContainer: id names [String!] state status autoStart ...
  # NOTE: the docs' top-level `dockerContainers` does NOT exist on 7.4.0.

vms: Vms { id domains [VmDomain!] domain [VmDomain!] }
  VmDomain: id name state (VmState)

shares: [Share!]   notifications: Notifications { overview list warningsAndAlerts }
"""

# Confirmed read-only queries (verified against Unraid 7.4.0; the old
# docs' `dockerContainers` and `info.memory` shapes do NOT exist there).
CONFIRMED_QUERIES = [
    ("info", "query { info { os { platform distro release uptime } cpu { manufacturer brand cores threads } } }"),
    ("array", "query { array { state capacity { disks { free used total } } disks { name size status temp } } }"),
    ("docker", "query { docker { containers { id names state status autoStart } } }"),
    ("metrics", "query { metrics { memory { total used free available buffcache percentTotal } } }"),
    ("vms", "query { vms { id domains { id name state } } }"),
]

# When the vms query fails, show the introspection of these types instead.
VM_FALLBACK_FIELDS = ("vms", "domains")

SECRET_KEY_PATTERNS = ("api_key", "apikey", "x-api-key", "token", "password", "secret")

REDACTED = "***REDACTED***"


# --------------------------------------------------------------------------
# Redaction
# --------------------------------------------------------------------------

def redact_text(text, api_key):
    """Remove the API key (and key-shaped values) from a string."""
    if not text:
        return text
    if api_key:
        text = text.replace(api_key, REDACTED)
    # Redact anything that looks like a secret assignment, even if the exact
    # key value is absent (e.g. echoed request headers).
    pattern = re.compile(
        r"(?i)(x-api-key|api[_-]?key|token|password|secret)(\s*[:=]\s*)(\"[^\"]*\"|'[^']*'|\S+)"
    )
    return pattern.sub(lambda m: m.group(1) + m.group(2) + REDACTED, text)


def redact_data(obj, api_key):
    """Deep-copy *obj* with secret-shaped values replaced by REDACTED."""
    if isinstance(obj, dict):
        out = {}
        for key, value in obj.items():
            if isinstance(key, str) and any(p in key.lower() for p in SECRET_KEY_PATTERNS):
                out[key] = REDACTED
            else:
                out[key] = redact_data(value, api_key)
        return out
    if isinstance(obj, list):
        return [redact_data(item, api_key) for item in obj]
    if isinstance(obj, str):
        return redact_text(obj, api_key)
    return obj


# --------------------------------------------------------------------------
# HTTP transport (requests when available, urllib otherwise)
# --------------------------------------------------------------------------

def build_ssl_context(verify):
    """SSL context; verify=False only for the user's own LAN (self-signed)."""
    context = ssl.create_default_context()
    if not verify:
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
    return context


def graphql_request(url, api_key, query, verify=True, timeout=15):
    """POST a GraphQL query.  Returns (http_status, parsed_json_or_text).

    GraphQL errors come back as HTTP 200 with an ``errors`` list; this
    function does not treat them as transport failures.
    """
    body = json.dumps({"query": query}).encode("utf-8")
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "x-api-key": api_key or "",
    }
    try:
        import requests  # optional dependency
    except ImportError:
        requests = None

    if requests is not None:
        try:
            response = requests.post(
                url, data=body, headers=headers, timeout=timeout, verify=verify
            )
        except requests.RequestException as exc:  # pragma: no cover - network
            raise RuntimeError(redact_text(str(exc), api_key)) from exc
        text = response.text
        status = response.status_code
    else:
        request = urllib.request.Request(url, data=body, headers=headers, method="POST")
        context = build_ssl_context(verify)
        try:
            with urllib.request.urlopen(request, timeout=timeout, context=context) as resp:
                status = resp.status
                text = resp.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as exc:
            status = exc.code
            text = exc.read().decode("utf-8", errors="replace")
        except (urllib.error.URLError, OSError) as exc:  # pragma: no cover - network
            raise RuntimeError(redact_text(str(exc), api_key)) from exc

    try:
        return status, json.loads(text)
    except (ValueError, TypeError):
        return status, text


# --------------------------------------------------------------------------
# Introspection
# --------------------------------------------------------------------------

ROOT_SCHEMA_QUERY = (
    "query { __schema { queryType { fields { name type { name kind "
    "ofType { name kind ofType { name } } } } } } }"
)


def type_ref_name(type_ref):
    """Human-readable name for a nested __Type reference."""
    if not isinstance(type_ref, dict):
        return "?"
    if type_ref.get("name"):
        return type_ref["name"]
    inner = type_ref_name(type_ref.get("ofType"))
    kind = type_ref.get("kind", "")
    if kind == "NON_NULL":
        return inner + "!"
    if kind == "LIST":
        return "[" + inner + "]"
    return inner or "?"


def unwrap_type_name(type_ref):
    """Named type behind NON_NULL/LIST wrappers (None for scalars)."""
    if not isinstance(type_ref, dict):
        return None
    if type_ref.get("name"):
        return type_ref["name"]
    return unwrap_type_name(type_ref.get("ofType"))


def fetch_type_fields(url, api_key, type_name, verify=True):
    """Fetch fields of one named type via __type(name: ...).

    Returns (fields, error).  *fields* is a list of dicts with name/type.
    """
    query = (
        "query IntrospectType($name: String!) { __type(name: $name) { kind "
        "fields { name type { name kind ofType { name kind ofType { name } } } } } }"
    )
    body = json.dumps({"query": query, "variables": {"name": type_name}})
    status, payload = _post_raw(url, api_key, body, verify)
    if status != 200 or not isinstance(payload, dict):
        return None, "HTTP %s" % status
    errors = payload.get("errors")
    if errors:
        return None, "; ".join(str(e.get("message", e)) for e in errors)
    type_data = (payload.get("data") or {}).get("__type")
    if not type_data:
        return None, "type not found"
    fields = []
    for field in type_data.get("fields") or []:
        fields.append({"name": field.get("name"), "type": type_ref_name(field.get("type"))})
    return fields, None


def _post_raw(url, api_key, body, verify):
    """Low-level POST used by fetch_type_fields (same transport rules)."""
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "x-api-key": api_key or "",
    }
    try:
        import requests
    except ImportError:
        requests = None
    if requests is not None:
        response = requests.post(url, data=body.encode("utf-8"), headers=headers,
                                 timeout=15, verify=verify)
        try:
            return response.status_code, response.json()
        except ValueError:
            return response.status_code, response.text
    request = urllib.request.Request(url, data=body.encode("utf-8"), headers=headers, method="POST")
    context = build_ssl_context(verify)
    try:
        with urllib.request.urlopen(request, timeout=15, context=context) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8", errors="replace"))
    except urllib.error.HTTPError as exc:
        try:
            return exc.code, json.loads(exc.read().decode("utf-8", errors="replace"))
        except ValueError:
            return exc.code, None


def introspect_schema(url, api_key, verify=True, max_depth=MAX_DEPTH, max_types=MAX_TYPES):
    """Bounded recursive introspection of the Unraid GraphQL schema.

    Returns a dict:
      {
        "root_fields": [{name, type}],
        "types": {type_name: [ {name, type} ]},   # expanded object types
        "errors":  [str],
        "truncated": bool,
      }
    """
    result = {"root_fields": [], "types": {}, "errors": [], "truncated": False}

    status, payload = graphql_request(url, api_key, ROOT_SCHEMA_QUERY, verify=verify)
    if status != 200 or not isinstance(payload, dict):
        result["errors"].append("schema query failed: HTTP %s" % status)
        return result
    if payload.get("errors"):
        result["errors"].extend(str(e.get("message", e)) for e in payload["errors"])
        return result
    query_type = ((payload.get("data") or {}).get("__schema") or {}).get("queryType") or {}
    root_fields = query_type.get("fields") or []
    result["root_fields"] = [
        {"name": f.get("name"), "type": type_ref_name(f.get("type"))} for f in root_fields
    ]

    # Expand interesting top-level fields first, then everything else,
    # breadth-first with a hard type budget.
    interesting = [f for f in root_fields if f.get("name") in INTERESTING_FIELDS]
    ordered = interesting + [f for f in root_fields if f not in interesting]

    queue = []  # (type_name, depth)
    for field in ordered:
        type_name = unwrap_type_name(field.get("type"))
        # Skip unnamed list items ("[?]") -- they cannot be introspected.
        if type_name and type_name != "?":
            queue.append((type_name, 1))

    seen = set()
    while queue:
        if len(result["types"]) >= max_types:
            result["truncated"] = True
            break
        type_name, depth = queue.pop(0)
        if type_name in seen or depth > max_depth:
            continue
        seen.add(type_name)
        fields, error = fetch_type_fields(url, api_key, type_name, verify=verify)
        if error:
            result["errors"].append("%s: %s" % (type_name, error))
            continue
        result["types"][type_name] = fields[:MAX_FIELDS_PER_TYPE]
        if len(fields) > MAX_FIELDS_PER_TYPE:
            result["truncated"] = True
        if depth < max_depth:
            for field in fields:
                inner = unwrap_type_name({"ofType": _parse_ref(field["type"])})
                if inner and inner != "?" and inner not in seen:
                    queue.append((inner, depth + 1))
    return result


def _parse_ref(ref_string):
    """Parse a rendered type reference like '[Foo!]!' back to an ofType chain."""
    ref_string = ref_string.strip()
    if ref_string.startswith("[") and ref_string.endswith("]"):
        return {"kind": "LIST", "ofType": _parse_ref(ref_string[1:-1])}
    if ref_string.endswith("!"):
        return {"kind": "NON_NULL", "ofType": _parse_ref(ref_string[:-1])}
    return {"name": ref_string}


def format_field_line(field, known_fields):
    """One schema line: name, type, and a docs marker."""
    known = known_fields if isinstance(known_fields, (set, frozenset)) else set(known_fields)
    marker = "" if field["name"] in known else "  [NEW/UNKNOWN]"
    return "    %-24s %s%s" % (field["name"], field["type"], marker)


def format_introspection(schema, known_fields=None):
    """Render the introspection result as text."""
    if known_fields is None:
        known_fields = DOCUMENTED_FIELDS | VERIFIED_UNDOCUMENTED_FIELDS
    lines = ["=== GraphQL schema (bounded introspection) ==="]
    lines.append("Root query fields:")
    for field in schema["root_fields"]:
        lines.append(format_field_line(field, known_fields))
    lines.append("")
    lines.append("Expanded types:")
    for type_name in sorted(schema["types"]):
        lines.append("  type %s:" % type_name)
        for field in schema["types"][type_name]:
            lines.append(format_field_line(field, known_fields))
    if schema["truncated"]:
        lines.append("")
        lines.append("(schema truncated: depth/type limits reached)")
    for error in schema["errors"]:
        lines.append("introspection error: %s" % error)
    return "\n".join(lines)


# --------------------------------------------------------------------------
# Confirmed queries
# --------------------------------------------------------------------------

def truncate_sample(text, limit=800):
    if len(text) <= limit:
        return text
    return text[:limit] + "... [truncated]"


def run_confirmed_queries(url, api_key, verify=True, known_fields=None):
    """Run CONFIRMED_QUERIES and return a list of result dicts."""
    if known_fields is None:
        known_fields = DOCUMENTED_FIELDS | VERIFIED_UNDOCUMENTED_FIELDS
    results = []
    for label, query in CONFIRMED_QUERIES:
        entry = {"label": label, "query": query}
        try:
            status, payload = graphql_request(url, api_key, query, verify=verify)
        except RuntimeError as exc:
            entry["status"] = None
            entry["error"] = str(exc)
            results.append(entry)
            continue
        entry["status"] = status
        if isinstance(payload, dict):
            errors = payload.get("errors")
            if errors:
                entry["errors"] = [
                    redact_text(str(e.get("message", e)), api_key) for e in errors
                ]
            if payload.get("data") is not None:
                sample = json.dumps(redact_data(payload["data"], api_key), indent=1)
                entry["sample"] = truncate_sample(sample)
        else:
            entry["sample"] = truncate_sample(str(payload), api_key)
        results.append(entry)
    return results


def format_query_result(entry, known_fields=None):
    lines = ["--- %s ---" % entry["label"]]
    lines.append("  query: %s" % entry["query"])
    lines.append("  HTTP:  %s" % (entry.get("status") if entry.get("status") is not None else "no response"))
    if entry.get("error"):
        lines.append("  error: %s" % entry["error"])
    for message in entry.get("errors") or []:
        lines.append("  graphql error: %s" % message)
    if entry.get("sample"):
        lines.append("  data sample:")
        for line in entry["sample"].splitlines():
            lines.append("    " + line)
    if entry["label"] == "vms" and entry.get("errors"):
        lines.append("  hint: 'vms' failed; check the introspection output above for the")
        lines.append("        real field names of the vms/domains types.")
    return "\n".join(lines)


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

def parse_args(argv=None):
    parser = argparse.ArgumentParser(description="Read-only Unraid GraphQL probe")
    parser.add_argument("--url", default=DEFAULT_URL, help="GraphQL endpoint (default: %s)" % DEFAULT_URL)
    parser.add_argument("--api-key", default=None,
                        help="API key (prefer env UNRAID_API_KEY; never logged)")
    parser.add_argument("--introspect", action="store_true",
                        help="dump the full GraphQL schema, then run confirmed queries")
    parser.add_argument("--no-run", action="store_true",
                        help="with --introspect: skip the confirmed queries")
    parser.add_argument("--show-schema", action="store_true",
                        help="print the built-in Unraid 7.4.0 schema snapshot (no server needed)")
    ssl_group = parser.add_mutually_exclusive_group()
    ssl_group.add_argument("--verify-ssl", dest="verify_ssl", action="store_true", default=False,
                           help="verify the TLS certificate (default: off)")
    ssl_group.add_argument("--no-verify-ssl", dest="verify_ssl", action="store_false",
                           help="do not verify TLS (default; own LAN only!)")
    return parser.parse_args(argv)


def main(argv=None):
    args = parse_args(argv)
    if args.show_schema:
        print(LIVE_SCHEMA_740)
        return 0
    api_key = args.api_key or os.environ.get("UNRAID_API_KEY") or ""
    if not api_key:
        print("error: no API key. Set UNRAID_API_KEY or pass --api-key.", file=sys.stderr)
        return 2
    if not args.verify_ssl:
        print("WARNING: TLS verification is disabled. Only use this on your own LAN "
              "(self-signed certificate).", file=sys.stderr)

    try:
        if args.introspect:
            print("Introspecting %s ..." % args.url)
            schema = introspect_schema(args.url, api_key, verify=args.verify_ssl)
            print(format_introspection(schema))
            if args.no_run:
                return 0
            print()
        else:
            print("Probing %s ..." % args.url)

        results = run_confirmed_queries(args.url, api_key, verify=args.verify_ssl)
        for entry in results:
            print(format_query_result(entry))
    except RuntimeError as exc:
        print("error: %s" % exc, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())