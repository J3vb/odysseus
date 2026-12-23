#!/usr/bin/env python3
"""Probe a local Unraid server read-only and report which API endpoints work.

Part of the Unraid research for Odysseus (docs/unraid-api-research.md). The
script walks the candidate endpoint list, calls each one with the API key in
the X-API-Key header and/or the ?api_key= query parameter, and prints the HTTP
status, whether the body is JSON, and a short redacted sample of the structure.
Only the Python standard library is used, so it can run anywhere (laptop, or
inside the Odysseus container) without dependencies.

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

# Candidate endpoints, same list as docs/unraid-api-research.md.
# "category" groups them for the summary; "confidence" is zeker/verifiëren.
ENDPOINTS = [
    # Official Unraid API (docs.unraid.net, Unraid 6.12+/7.x).
    {"id": "api-index", "method": "GET", "path": "/api/",
     "description": "API index / version info", "category": "basisinfo",
     "confidence": "zeker"},
    {"id": "api-openapi", "method": "GET", "path": "/api/openapi.json",
     "description": "OpenAPI spec - lists every official endpoint",
     "category": "basisinfo", "confidence": "zeker"},
    {"id": "api-system-devices", "method": "GET", "path": "/api/system/devices",
     "description": "Device/disk info", "category": "disks",
     "confidence": "verifiëren"},
    {"id": "api-system-disks", "method": "GET", "path": "/api/system/disks",
     "description": "Per-disk status and temperature", "category": "disks",
     "confidence": "verifiëren"},
    {"id": "api-devices", "method": "GET", "path": "/api/devices",
     "description": "Alternative device info path", "category": "disks",
     "confidence": "verifiëren"},
    {"id": "api-vms", "method": "GET", "path": "/api/virtualizations/",
     "description": "VM list", "category": "vms", "confidence": "verifiëren"},
    {"id": "api-docker-containers", "method": "GET",
     "path": "/api/virtualizations/docker/containers",
     "description": "Docker container list (official API)", "category": "docker",
     "confidence": "verifiëren"},
    {"id": "api-docker-stats", "method": "GET",
     "path": "/api/virtualizations/docker/containers/stats",
     "description": "Per-container CPU/RAM", "category": "docker",
     "confidence": "verifiëren"},
    {"id": "api-movements", "method": "GET", "path": "/api/movements",
     "description": "Mover activity (array in movement)", "category": "array",
     "confidence": "verifiëren"},
    {"id": "api-notifications", "method": "GET", "path": "/api/notification",
     "description": "Notifications", "category": "notifications",
     "confidence": "verifiëren"},
    # Classic / unofficial endpoints used by the community.
    {"id": "dashboard", "method": "GET", "path": "/webGui/include/Dashboard.php",
     "description": "Dashboard JSON: array status, CPU, disk temps",
     "category": "array", "confidence": "zeker"},
    {"id": "disks", "method": "GET", "path": "/webGui/include/Disks.php",
     "description": "Per-disk temp/mount/filesystem", "category": "disks",
     "confidence": "zeker"},
    {"id": "flash", "method": "GET", "path": "/webGui/include/Flash.php",
     "description": "USB flash usage", "category": "basisinfo",
     "confidence": "verifiëren"},
    {"id": "parity", "method": "GET", "path": "/webGui/include/ParityCheck.php",
     "description": "Parity check status", "category": "array",
     "confidence": "verifiëren"},
    {"id": "services", "method": "GET", "path": "/webGui/include/Services.php",
     "description": "Services status", "category": "basisinfo",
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
     "category": "docker", "confidence": "zeker"},
    {"id": "vm-list-php", "method": "GET", "path": "/vm_list.php",
     "description": "VM list: name, state, vCPU, memory", "category": "vms",
     "confidence": "verifiëren"},
    {"id": "array-webgui", "method": "GET", "path": "/webGui/include/Array.php",
     "description": "Array detail (encryption, autostart)", "category": "array",
     "confidence": "verifiëren"},
    {"id": "update", "method": "GET", "path": "/update",
     "description": "Update page (Unraid version)", "category": "basisinfo",
     "confidence": "verifiëren"},
    {"id": "version-webgui", "method": "GET",
     "path": "/webGui/include/Version.php",
     "description": "Version info", "category": "basisinfo",
     "confidence": "verifiëren"},
]

# Values that look like secrets are redacted from samples.
_SECRET_KEY_HINTS = ("key", "token", "password", "secret", "session")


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


def probe_endpoint(base_url, endpoint, api_key, key_mode, timeout):
    """Call one endpoint and return a result dict. Never raises."""
    url = build_url(base_url, endpoint["path"], api_key, key_mode)
    headers = {"Accept": "application/json"}
    if key_mode in ("header", "both") and api_key:
        headers["X-API-Key"] = api_key
    request = urllib.request.Request(url, headers=headers, method=endpoint["method"])

    result = {
        "id": endpoint["id"],
        "path": endpoint["path"],
        "category": endpoint["category"],
        "confidence": endpoint["confidence"],
        "status": None,
        "is_json": False,
        "structure": "",
        "sample": "",
        "error": None,
        "ok": False,
    }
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

    text = body.decode("utf-8", errors="replace")
    try:
        data = json.loads(text)
        result["is_json"] = True
        result["structure"] = summarize_structure(data)
        result["sample"] = sample_json(data, api_key)
    except (ValueError, TypeError):
        result["structure"] = f"geen JSON, {len(text)} bytes tekst"
        result["sample"] = text[:SAMPLE_LIMIT] + ("..." if len(text) > SAMPLE_LIMIT else "")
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
    print(f"Unraid probe: {base_url} (key-modus: {key_mode})")
    print("=" * 78)
    for result in results:
        print(format_mark(result))
        if result["ok"] and result["structure"]:
            print(f"      structuur: {result['structure']}")
    print("=" * 78)
    print("Samenvatting per categorie:")
    for entry in summary:
        print(f"  {entry['category']:<14} {entry['working']}/{entry['total']} werkt"
              + (f"  ({', '.join(entry['working_ids'])})" if entry["working_ids"] else ""))
    working = sum(1 for r in results if r["ok"])
    print(f"\nTotaal: {working}/{len(results)} endpoints bereikbaar.")
    if working == 0:
        print("Geen enkel endpoint werkte: controleer URL, of de server online is,")
        print("of de API key (401/403) en probeer --key-mode both.")


def main(argv=None):
    parser = argparse.ArgumentParser(description="Unraid read-only endpoint probe")
    parser.add_argument("--url", default=os.environ.get("UNRAID_URL", DEFAULT_URL),
                        help="Unraid base URL (default: $UNRAID_URL of " + DEFAULT_URL + ")")
    parser.add_argument("--api-key", default=os.environ.get("UNRAID_API_KEY", ""),
                        help="Unraid API key (default: $UNRAID_API_KEY)")
    parser.add_argument("--key-mode", choices=("header", "query", "both"), default="both",
                        help="Hoe de key meegaat: header (X-API-Key), query (?api_key=) of beide")
    parser.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT,
                        help=f"Timeout per request in seconden (default: {DEFAULT_TIMEOUT})")
    parser.add_argument("--json", action="store_true", dest="as_json",
                        help="Machine-leesbare JSON-output")
    args = parser.parse_args(argv)

    if not args.api_key:
        print("Waarschuwing: geen API key gegeven; probes zonder key verwachten 401/403.",
              file=sys.stderr)

    results = [
        probe_endpoint(args.url, endpoint, args.api_key, args.key_mode, args.timeout)
        for endpoint in ENDPOINTS
    ]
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