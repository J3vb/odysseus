"""Offline tests for scripts/unraid_probe.py (no network, no real API key)."""

import importlib.util
import json
import ssl
import sys
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
SCRIPT_PATH = ROOT / "scripts" / "unraid_probe.py"


def load_module():
    spec = importlib.util.spec_from_file_location("unraid_probe", SCRIPT_PATH)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


probe = load_module()

FAKE_KEY = "SUPER-SECRET-KEY-12345"


# --------------------------------------------------------------------------
# Redaction
# --------------------------------------------------------------------------

def test_redact_text_removes_api_key():
    text = 'request failed for x-api-key: %s at https://host' % FAKE_KEY
    out = probe.redact_text(text, FAKE_KEY)
    assert FAKE_KEY not in out
    assert probe.REDACTED in out


def test_redact_text_masks_secret_shaped_assignments():
    text = 'echo "api_key: abc123" and token=xyz789 and password: "pw"'
    out = probe.redact_text(text, None)
    assert "abc123" not in out and "xyz789" not in out and "pw" not in out
    assert out.count(probe.REDACTED) == 3


def test_redact_data_masks_secret_keys_and_values():
    data = {"name": "docker", "apiKey": FAKE_KEY, "nested": [{"token": "t", "state": "running"}]}
    out = probe.redact_data(data, FAKE_KEY)
    assert out["apiKey"] == probe.REDACTED
    assert out["nested"][0]["token"] == probe.REDACTED
    assert out["nested"][0]["state"] == "running"
    assert FAKE_KEY not in json.dumps(out)


# --------------------------------------------------------------------------
# Type reference helpers
# --------------------------------------------------------------------------

def test_type_ref_name_unwraps_lists_and_non_null():
    ref = {"kind": "NON_NULL", "ofType": {"kind": "LIST", "ofType": {"name": "DockerContainer"}}}
    assert probe.type_ref_name(ref) == "[DockerContainer]!"
    assert probe.unwrap_type_name(ref) == "DockerContainer"


def test_parse_ref_roundtrip():
    ref = {"kind": "NON_NULL", "ofType": {"kind": "LIST", "ofType": {"name": "Disk"}}}
    parsed = probe._parse_ref(probe.type_ref_name(ref))
    assert probe.unwrap_type_name(parsed) == "Disk"


# --------------------------------------------------------------------------
# Bounded introspection (mocked transport)
# --------------------------------------------------------------------------

def _schema_payload():
    return {
        "data": {
            "__schema": {
                "queryType": {
                    "fields": [
                        {"name": "info", "type": {"name": "Info"}},
                        {"name": "docker", "type": {"name": "Docker"}},
                        {"name": "vms", "type": {"kind": "LIST", "ofType": {"name": "VM"}}},
                        {"name": "unrelated", "type": {"name": "Unrelated"}},
                    ]
                }
            }
        }
    }


def _type_payload(fields):
    return {"data": {"__type": {"kind": "OBJECT", "fields": fields}}}


def test_introspect_schema_expands_interesting_fields_first(monkeypatch):
    calls = []

    def fake_graphql(url, api_key, query, verify=True, timeout=15):
        return 200, _schema_payload()

    def fake_fetch(url, api_key, type_name, verify=True):
        calls.append(type_name)
        if type_name == "Info":
            return [{"name": "os", "type": "OS!"}, {"name": "cpu", "type": "CPU!"}], None
        if type_name == "OS":
            return [{"name": "platform", "type": "String!"}], None
        return [{"name": "id", "type": "ID!"}], None

    monkeypatch.setattr(probe, "graphql_request", fake_graphql)
    monkeypatch.setattr(probe, "fetch_type_fields", fake_fetch)

    schema = probe.introspect_schema("https://x/graphql", FAKE_KEY)
    assert [f["name"] for f in schema["root_fields"]] == ["info", "docker", "vms", "unrelated"]
    # Interesting fields are expanded before the rest.
    assert calls[0] == "Info"
    assert "Info" in schema["types"] and "OS" in schema["types"]
    assert not schema["errors"]


def test_introspect_schema_respects_max_types(monkeypatch):
    monkeypatch.setattr(probe, "graphql_request", lambda *a, **k: (200, _schema_payload()))
    monkeypatch.setattr(
        probe, "fetch_type_fields", lambda url, key, name, verify=True: ([{"name": "id", "type": "ID!"}], None)
    )
    schema = probe.introspect_schema("https://x/graphql", FAKE_KEY, max_types=2)
    assert len(schema["types"]) <= 2
    assert schema["truncated"]


def test_introspect_schema_respects_max_depth(monkeypatch):
    monkeypatch.setattr(probe, "graphql_request", lambda *a, **k: (200, _schema_payload()))
    monkeypatch.setattr(
        probe, "fetch_type_fields", lambda url, key, name, verify=True: ([{"name": "child", "type": "Deep!"}], None)
    )
    schema = probe.introspect_schema("https://x/graphql", FAKE_KEY, max_depth=1)
    # Only depth-1 types are expanded; "Deep" (depth 2) is not.
    assert "Deep" not in schema["types"]


def test_introspect_schema_reports_graphql_errors(monkeypatch):
    payload = {"errors": [{"message": "introspection disabled"}]}
    monkeypatch.setattr(probe, "graphql_request", lambda *a, **k: (200, payload))
    schema = probe.introspect_schema("https://x/graphql", FAKE_KEY)
    assert schema["root_fields"] == []
    assert "introspection disabled" in schema["errors"][0]


def test_format_introspection_marks_new_fields():
    schema = {
        "root_fields": [{"name": "info", "type": "Info!"}, {"name": "metrics", "type": "Metrics!"}],
        "types": {"Info": [{"name": "os", "type": "OS!"}, {"name": "quantumStuff", "type": "String"}]},
        "errors": [],
        "truncated": False,
    }
    text = probe.format_introspection(schema)
    assert "quantumStuff" in text and "[NEW/UNKNOWN]" in text
    # 'os' is documented, so no marker on that line.
    os_line = [line for line in text.splitlines() if "os" in line and "quantum" not in line][0]
    assert "[NEW/UNKNOWN]" not in os_line


# --------------------------------------------------------------------------
# Confirmed queries
# --------------------------------------------------------------------------

def test_run_confirmed_queries_collects_status_errors_and_samples(monkeypatch):
    responses = {
        "info": (200, {"data": {"info": {"os": {"platform": "Unraid"}}}}),
        "array": (200, {"data": {"array": {"state": "STARTED"}}}),
        "docker": (200, {"data": {"docker": {"containers": []}}}),
        "metrics": (200, {"data": {"metrics": {"memory": {"total": "16 GiB"}}}}),
        "vms": (200, {"errors": [{"message": "Unknown field 'domains'"}]}),
    }
    monkeypatch.setattr(
        probe, "graphql_request", lambda url, key, query, verify=True, timeout=15:
        responses[query.split("{")[1].split()[0]]
    )
    results = probe.run_confirmed_queries("https://x/graphql", FAKE_KEY)
    assert [r["label"] for r in results] == ["info", "array", "docker", "metrics", "vms"]
    assert all(r["status"] == 200 for r in results)
    assert "platform" in results[0]["sample"]
    assert results[4]["errors"] and "domains" in results[4]["errors"][0]
    hint = probe.format_query_result(results[4])
    assert "introspection" in hint


def test_run_confirmed_queries_truncates_long_samples(monkeypatch):
    big = {"data": {"blob": "x" * 5000}}
    monkeypatch.setattr(probe, "graphql_request", lambda *a, **k: (200, big))
    results = probe.run_confirmed_queries("https://x/graphql", FAKE_KEY)
    for entry in results:
        assert len(entry["sample"]) <= 800 + len("... [truncated]")
        assert "[truncated]" in entry["sample"]


def test_run_confirmed_queries_redacts_key_in_errors(monkeypatch):
    payload = {"errors": [{"message": "bad key %s" % FAKE_KEY}]}
    monkeypatch.setattr(probe, "graphql_request", lambda *a, **k: (200, payload))
    results = probe.run_confirmed_queries("https://x/graphql", FAKE_KEY)
    assert all(FAKE_KEY not in json.dumps(r) for r in results)


def test_run_confirmed_queries_handles_transport_error(monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("connection refused")

    monkeypatch.setattr(probe, "graphql_request", boom)
    results = probe.run_confirmed_queries("https://x/graphql", FAKE_KEY)
    assert all(r.get("error") == "connection refused" for r in results)


# --------------------------------------------------------------------------
# CLI / SSL options
# --------------------------------------------------------------------------

def test_parse_args_defaults_to_no_verify():
    args = probe.parse_args([])
    assert args.verify_ssl is False
    assert args.url == probe.DEFAULT_URL
    assert args.introspect is False and args.no_run is False


def test_parse_args_flags():
    args = probe.parse_args(["--introspect", "--no-run", "--verify-ssl", "--url", "https://h/graphql"])
    assert args.introspect and args.no_run and args.verify_ssl
    assert args.url == "https://h/graphql"


def test_build_ssl_context_no_verify():
    context = probe.build_ssl_context(False)
    assert context.check_hostname is False
    assert context.verify_mode == ssl.CERT_NONE
    context = probe.build_ssl_context(True)
    assert context.check_hostname is True
    assert context.verify_mode == ssl.CERT_REQUIRED


def test_graphql_request_uses_no_verify_path(monkeypatch):
    """--no-verify-ssl default path: urllib with a CERT_NONE context."""
    captured = {}

    class FakeResponse:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def read(self):
            return b'{"data": {"ok": true}}'

    def fake_urlopen(request, timeout=None, context=None):
        captured["context"] = context
        captured["headers"] = request.headers
        return FakeResponse()

    # Force the urllib path even if requests is installed.
    monkeypatch.setitem(sys.modules, "requests", None)
    monkeypatch.setattr(probe.urllib.request, "urlopen", fake_urlopen)

    status, payload = probe.graphql_request("https://192.168.0.215/graphql", FAKE_KEY, "query { ok }", verify=False)
    assert status == 200 and payload == {"data": {"ok": True}}
    assert captured["context"].verify_mode == ssl.CERT_NONE
    assert captured["headers"]["X-api-key"] == FAKE_KEY


def test_main_requires_api_key(capsys):
    assert probe.main(["--introspect"]) == 2
    assert "API key" in capsys.readouterr().err


def test_main_introspect_no_run(monkeypatch, capsys):
    monkeypatch.setenv("UNRAID_API_KEY", FAKE_KEY)
    monkeypatch.setattr(
        probe, "introspect_schema",
        lambda url, key, verify=True: {
            "root_fields": [{"name": "info", "type": "Info!"}],
            "types": {}, "errors": [], "truncated": False,
        },
    )
    called = []
    monkeypatch.setattr(probe, "run_confirmed_queries", lambda *a, **k: called.append(1) or [])
    assert probe.main(["--introspect", "--no-run"]) == 0
    out = capsys.readouterr().out
    assert "GraphQL schema" in out and "info" in out
    assert called == []  # --no-run skips the queries


def test_main_warns_about_disabled_verification(monkeypatch, capsys):
    monkeypatch.setenv("UNRAID_API_KEY", FAKE_KEY)
    monkeypatch.setattr(probe, "introspect_schema", lambda *a, **k: {
        "root_fields": [], "types": {}, "errors": [], "truncated": False})
    monkeypatch.setattr(probe, "run_confirmed_queries", lambda *a, **k: [])
    probe.main(["--introspect", "--no-run"])
    err = capsys.readouterr().err
    assert "TLS verification is disabled" in err
    assert FAKE_KEY not in err


# --------------------------------------------------------------------------
# Live-verified schema knowledge (Unraid 7.4.0)
# --------------------------------------------------------------------------

def test_confirmed_queries_use_740_shapes():
    queries = dict(probe.CONFIRMED_QUERIES)
    assert "docker { containers {" in queries["docker"]
    assert "dockerContainers" not in queries["docker"]
    for field in ("available", "buffcache", "percentTotal"):
        assert field in queries["metrics"]
    assert "domains { id name state }" in queries["vms"]


def test_verified_undocumented_fields_not_marked_new():
    schema = {
        "root_fields": [{"name": "metrics", "type": "Metrics!"}],
        "types": {
            "MemoryUtilization": [
                {"name": "total", "type": "BigInt!"},
                {"name": "buffcache", "type": "BigInt!"},
                {"name": "percentTotal", "type": "Float!"},
                {"name": "quantumFlux", "type": "Float!"},
            ]
        },
        "errors": [],
        "truncated": False,
    }
    text = probe.format_introspection(schema)
    buffcache_line = [l for l in text.splitlines() if "buffcache" in l][0]
    percent_line = [l for l in text.splitlines() if "percentTotal" in l][0]
    assert "[NEW/UNKNOWN]" not in buffcache_line
    assert "[NEW/UNKNOWN]" not in percent_line
    flux_line = [l for l in text.splitlines() if "quantumFlux" in l][0]
    assert "[NEW/UNKNOWN]" in flux_line


def test_show_schema_prints_snapshot_without_key_or_network(capsys):
    assert probe.main(["--show-schema"]) == 0
    out = capsys.readouterr().out
    assert "7.4.0" in out
    assert "docker" in out and "containers" in out
    assert "VmDomain" in out