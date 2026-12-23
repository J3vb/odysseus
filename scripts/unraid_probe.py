#!/usr/bin/env python3
"""Probe a local Unraid server read-only and report which API endpoints work.

Part of the Unraid research for Odysseus (docs/unraid-api-research.md). The
official Unraid API (7.2+, or the Unraid Connect plugin) is GraphQL on
/graphql with the key in the x-api-key header; the classic webGui endpoints
are an unverified community fallback. This script probes both: the GraphQL
read-queries from the official docs, and the classic GET endpoints. Only the
Python standard library is used, so it can run anywhere (laptop, or inside
the Odysseus container) without dependencies.

Usage:
    UNRAID_URL=http://192.168.0.215 UNRAID_API_KEY=<key> python scripts/unraid_probe.py
    python scripts/unraid_probe.py --url http://192.168.0.215 --api-key <key> --json
"""

import argparse
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request

DEFAULT_URL = "http://192.168.0.215"
DEFAULT_TIMEOUT = 5.0
SAMPLE_LIMIT = 400

# Official GraphQL read-queries, taken from docs.unraid.net/API/how-to-use-the-api/.
# All are queries (never mutations): the integration is strictly read-only.
GRAPHQL_QUERIES = [
    {"id": "gql-info", "category": "basisinfo", "confidence": "zeker",
     "description": "OS info (platform, distro, release, uptime) + CPU",
     "query": "query { info { os { platform distro release uptime } "
              "cpu { manufacturer brand cores threads } } }"},
    {"id": "gql-array", "category": "array", "confidence": "zeker",
     "description": "Array state, capacity, per-disk status + temp",
     "query": "query { array { state capacity { disks { free used total } } "
              "disks { name size status temp } } }"},
    {"id": "gql-docker", "category": "docker", "confidence": "zeker",
     "description": "Docker containers: id, names, state, status, autoStart",
     "query": "query { dockerContainers { id names state status autoStart } }"},
    {"id": "gql-memory", "category": "basisinfo", "confidence": "verifiëren",
     "description": "Memory use (field name guessed - check in the sandbox)",
     "query": "query { info { memory { total used free } } }"},
    {"id": "gql-vms", "category": "vms", "confidence": "verifiëren",
     "description": "VM list (query name guessed - check in the sandbox)",
     "query": "query { vms { id name state } }"},
]

# Classic / unofficial endpoints (community knowledge, unverified).
ENDPOINTS = [
    {"id": "dashboard", "method": "GET", "path": "/webGui/include/Dashboard.php",
     "description": "Dashboard JSON: array status, CPU, disk temps",
     "category": "array", "confidence": "verifiëren"},
    {"id": "disks", "method": "GET", "path": "/webGui/include/Disks.php",
     "description": "Per-disk temp/mount/filesystem", "category": "disks",
     "confidence": "verifiëren"},
    {"id": "parity", "method": "GET", "path": "/webGui/include/ParityCheck.php",
     "description": "Parity check status", "category": "array",
     "confidence": "verifiëren"},
    {"id": "notifications-webgui", "method": "GET",
     "path": "/webGui/include/Notifications.php",
     "description": "Notifications (webGui)", "category": "notifications",
     "confidence": "verifiëren"},
    {"id": "logs", "method": "GET", "path": "/webGui/include/Logs.php",
     "description": "Syslog fragment", "category": "notifications",
     "confidence": "verifiëren"},
    {"id": "docker-containers-php", "method": "GET",
     "path": "/docker_containers.php",
     "description": "Docker containers: name, state, CPU/RAM",
     "category": "docker", "confidence": "verifiëren"},
    {"id": "vm-list-php", "method": "GET", "path": "/vm_list.php",
     "description": "VM list: name, state, vCPU, memory", "category": "vms",
     "confidence": "verifiëren"},
    {"id": "array-webgui", "method": "GET", "path": "/webGui/include/Array.php",
     "description": "Array detail (encryption, autostart)", "category": "array",
     "confidence": "verifiëren"},
    {"id": "update", "method": "GET", "path": "/update",
     "description": "Update page (Unraid version)", "category": "basisinfo",
     "confidence": "verifiëren"},
]


def build_url(base_url, path, api_key, key_mode):
    """Join base URL and path, optionally adding ?api_key= to the query."""
    url = base_url.rstrip("/") + path
    if key_mode in ("query", "both") and api_key:
        sep = "&" if urllib.parse.urlparse(url).query else "?"
        url = f"{url}{sep}api_key={urllib.parse.quote(api_key)}"
    return url


def redact(value):
    """Replace secret-looking values with '***'."""
    text = str(value)
    if len(text) >= 8:
        return "***"
    return text


def summarize_structure(data, depth=0):
    """Short description of a JSON structure: top-level keys or list length."""
    if isinstance(data, dict):
        keys = list(data.keys())
        shown = ", ".join(keys[:12])
        if len(keys) > 12:
            shown += f", ... (+{len(keys) - 12})"
        return f"object met {len(keys)} keys: {shown}"
    if isinstance(data, list):
        first = summarize_structure(data[0], depth + 1) if data else ""
        return f"array met {len(data)} items" + (f" (eerste item: {first})" if first else "")
    return f"{type(data).__name__}: {redact(data)}"


def sample_json(data, api_key):
    """Truncated JSON sample with secrets redacted."""
    text = json.dumps(data, ensure_ascii=False, default=str)
    if api_key and api_key in text:
        text = text.replace(api_key, "***")
    if len(text) > SAMPLE_LIMIT:
        text = text[:SAMPLE_LIMIT] + "... (afgekapt)"
    return text


def _new_result(endpoint):
    return {
        "id": endpoint["id"],
        "path": endpoint.get("path", "/graphql"),
        "category": endpoint["category"],
        "confidence": endpoint["confidence"],
        "status": None,
        "is_json": False,
        "structure": "",
        "sample": "",
        "error": None,
        "ok": False,
    }


def _parse_body(result, body, api_key):
    """Decode a response body into the result dict."""
    text = body.decode("utf-8", errors="replace")
    try:
        data = json.loads(text)
        result["is_json"] = True
        result["structure"] = summarize_structure(data)
        result["sample"] = sample_json(data, api_key)
    except (ValueError, TypeError):
        result["structure"] = f"geen JSON, {len(text)} bytes tekst"
        result["sample"] = text[:SAMPLE_LIMIT] + ("..." if len(text) > SAMPLE_LIMIT else "")


def probe_graphql(base_url, gql, api_key, timeout):
    """Run one official GraphQL read-query. Never raises."""
    url = base_url.rstrip("/") + "/graphql"
    payload = json.dumps({"query": gql["query"]}).encode("utf-8")
    headers = {
        "Accept": "application/json",
        "Content-Type": "application/json",
    }
    if api_key:
        headers["x-api-key"] = api_key
    request = urllib.request.Request(url, data=payload, headers=headers, method="POST")

    result = _new_result(gql)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = response.read(200_000)
            result["status"] = response.status
            result["ok"] = 200 <= response.status < 300
    except urllib.error.HTTPError as exc:
        result["status"] = exc.code
        body = exc.read(200_000) if exc.fp else b""
        if exc.code in (401, 403):
            result["error"] = "key geweigerd (401/403): key ontbreekt, klopt niet of lacks rights"
        else:
            result["error"] = f"HTTP-fout {exc.code}"
    except urllib.error.URLError as exc:
        result["error"] = f"verbindingsprobleem: {exc.reason}"
        return result
    except TimeoutError:
        result["error"] = "timeout"
        return result
    except OSError as exc:
        result["error"] = f"netwerkfout: {exc}"
        return result

    _parse_body(result, body, api_key)
    # GraphQL can return HTTP 200 with an "errors" list; that is not success.
    if result["ok"] and result["is_json"]:
        try:
            data = json.loads(body.decode("utf-8", errors="replace"))
            if isinstance(data, dict) and data.get("errors"):
                messages = "; ".join(str(e.get("message", "?")) for e in data["errors"][:3])
                result["ok"] = False
                result["error"] = f"GraphQL-fout: {messages}"
        except (ValueError, TypeError):
            pass
    return result


def probe_endpoint(base_url, endpoint, api_key, key_mode, timeout):
    """Call one classic GET endpoint and return a result dict. Never raises."""
    url = build_url(base_url, endpoint["path"], api_key, key_mode)
    headers = {"Accept": "application/json"}
    if key_mode in ("header", "both") and api_key:
        headers["X-API-Key"] = api_key
    request = urllib.request.Request(url, headers=headers, method=endpoint["method"])

    result = _new_result(endpoint)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = response.read(200_000)
            result["status"] = response.status
            result["ok"] = 200 <= response.status < 300
    except urllib.error.HTTPError as exc:
        result["status"] = exc.code
        body = exc.read(200_000) if exc.fp else b""
        if exc.code in (401, 403):
            result["error"] = "key geweigerd (401/403): key ontbreekt, klopt niet of lacks rights"
        else:
            result["error"] = f"HTTP-fout {exc.code}"
    except urllib.error.URLError as exc:
        result["error"] = f"verbindingsprobleem: {exc.reason}"
        return result
    except TimeoutError:
        result["error"] = "timeout"
        return result
    except OSError as exc:
        result["error"] = f"netwerkfout: {exc}"
        return result

    _parse_body(result, body, api_key)
    return result


def summarize(results):
    """Group results per category into a summary list for the report."""
    categories = {}
    for result in results:
        categories.setdefault(result["category"], []).append(result)
    summary = []
    for category in sorted(categories):
        items = categories[category]
        working = [r for r in items if r["ok"]]
        summary.append({
            "category": category,
            "total": len(items),
            "working": len(working),
            "working_ids": [r["id"] for r in working],
        })
    return summary


def format_mark(result):
    """One human-readable line per endpoint."""
    mark = "✓" if result["ok"] else "✗"
    status = result["status"] if result["status"] is not None else "-"
    json_note = "JSON" if result["is_json"] else "geen JSON"
    line = f"  {mark} [{status:>3}] {result['path']:<50} {json_note}"
    if result["error"]:
        line += f"  ({result['error']})"
    return line


def print_report(base_url, key_mode, results, summary):
    """Print the full human-readable probe report."""
    print(f"Unraid probe: {base_url} (key-modus GET: {key_mode}; GraphQL altijd header)")
    print("=" * 78)
    print("Officiële GraphQL API (/graphql):")
    for result in results:
        if result["id"].startswith("gql-"):
            print(format_mark(result))
            if result["ok"] and result["structure"]:
                print(f"      structuur: {result['structure']}")
    print("-" * 78)
    print("Klassieke endpoints (fallback, niet geverifieerd):")
    for result in results:
        if not result["id"].startswith("gql-"):
            print(format_mark(result))
            if result["ok"] and result["structure"]:
                print(f"      structuur: {result['structure']}")
    print("=" * 78)
    print("Samenvatting per categorie:")
    for entry in summary:
        print(f"  {entry['category']:<14} {entry['working']}/{entry['total']} werkt"
              + (f"  ({', '.join(entry['working_ids'])})" if entry["working_ids"] else ""))
    working = sum(1 for r in results if r["ok"])
    print(f"\nTotaal: {working}/{len(results)} endpoints werken.")
    if working == 0:
        print("Geen enkel endpoint werkte: controleer URL, of de server online is,")
        print("of de API key (401/403). Op Unraid < 7.2 is de Unraid Connect-")
        print("plugin nodig voor /graphql; probeer ook --key-mode both voor GET.")


def main(argv=None):
    parser = argparse.ArgumentParser(description="Unraid read-only endpoint probe")
    parser.add_argument("--url", default=os.environ.get("UNRAID_URL", DEFAULT_URL),
                        help="Unraid base URL (default: $UNRAID_URL of " + DEFAULT_URL + ")")
    parser.add_argument("--api-key", default=os.environ.get("UNRAID_API_KEY", ""),
                        help="Unraid API key (default: $UNRAID_API_KEY)")
    parser.add_argument("--key-mode", choices=("header", "query", "both"), default="both",
                        help="Hoe de key bij de klassieke GET-endpoints meegaat: "
                             "header (X-API-Key), query (?api_key=) of beide")
    parser.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT,
                        help=f"Timeout per request in seconden (default: {DEFAULT_TIMEOUT})")
    parser.add_argument("--json", action="store_true", dest="as_json",
                        help="Machine-leesbare JSON-output")
    args = parser.parse_args(argv)

    if not args.api_key:
        print("Waarschuwing: geen API key gegeven; probes zonder key verwachten 401/403.",
              file=sys.stderr)

    results = [
        probe_graphql(args.url, gql, args.api_key, args.timeout)
        for gql in GRAPHQL_QUERIES
    ]
    results.extend(
        probe_endpoint(args.url, endpoint, args.api_key, args.key_mode, args.timeout)
        for endpoint in ENDPOINTS
    )
    summary = summarize(results)

    if args.as_json:
        print(json.dumps({
            "url": args.url,
            "key_mode": args.key_mode,
            "results": results,
            "summary": summary,
            "working": sum(1 for r in results if r["ok"]),
            "total": len(results),
        }, indent=2, ensure_ascii=False))
    else:
        print_report(args.url, args.key_mode, results, summary)
    return 0


if __name__ == "__main__":
    sys.exit(main())