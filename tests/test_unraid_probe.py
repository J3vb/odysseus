"""Tests for scripts/unraid_probe.py: endpoint list, GraphQL probes, URL
building, redaction and the summary logic. All HTTP is mocked
(urllib.request.urlopen), so the suite runs without network access."""

import io
import json
import sys
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

SCRIPT_PATH = Path(__file__).resolve().parents[1] / "scripts" / "unraid_probe.py"
sys.path.insert(0, str(SCRIPT_PATH.parent))

import unraid_probe  # noqa: E402


class FakeResponse:
    """Minimal stand-in for the object urlopen returns (context manager)."""

    def __init__(self, body, status=200):
        self._body = body if isinstance(body, bytes) else body.encode("utf-8")
        self.status = status

    def read(self, _size=-1):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        return False


class EndpointListTest(unittest.TestCase):
    def test_every_classic_endpoint_is_get_and_has_required_fields(self):
        self.assertTrue(unraid_probe.ENDPOINTS)
        for endpoint in unraid_probe.ENDPOINTS:
            self.assertEqual(endpoint["method"], "GET", endpoint["id"])
            self.assertTrue(endpoint["path"].startswith("/"), endpoint["id"])
            for field in ("id", "path", "description", "category", "confidence"):
                self.assertIn(field, endpoint, endpoint["id"])
            self.assertIn(endpoint["confidence"], ("zeker", "verifiëren"))

    def test_every_graphql_query_is_a_query_not_a_mutation(self):
        self.assertTrue(unraid_probe.GRAPHQL_QUERIES)
        for gql in unraid_probe.GRAPHQL_QUERIES:
            self.assertTrue(gql["query"].lstrip().startswith("query"), gql["id"])
            self.assertNotIn("mutation", gql["query"], gql["id"])
            for field in ("id", "description", "category", "confidence"):
                self.assertIn(field, gql, gql["id"])

    def test_official_docs_queries_are_covered(self):
        queries = " ".join(gql["query"] for gql in unraid_probe.GRAPHQL_QUERIES)
        for expected in ("info", "array", "dockerContainers"):
            self.assertIn(expected, queries)

    def test_ids_are_unique_across_both_lists(self):
        ids = [e["id"] for e in unraid_probe.ENDPOINTS]
        ids += [g["id"] for g in unraid_probe.GRAPHQL_QUERIES]
        self.assertEqual(len(ids), len(set(ids)))

    def test_whitelist_categories_cover_the_dashboard_needs(self):
        categories = {e["category"] for e in unraid_probe.ENDPOINTS}
        categories |= {g["category"] for g in unraid_probe.GRAPHQL_QUERIES}
        for needed in ("array", "disks", "docker", "vms", "basisinfo"):
            self.assertIn(needed, categories)

    def test_classic_fallback_endpoints_present(self):
        paths = [endpoint["path"] for endpoint in unraid_probe.ENDPOINTS]
        self.assertIn("/webGui/include/Dashboard.php", paths)
        self.assertIn("/docker_containers.php", paths)
        self.assertIn("/vm_list.php", paths)


class BuildUrlTest(unittest.TestCase):
    def test_header_mode_has_no_query(self):
        url = unraid_probe.build_url("http://192.168.0.215", "/api/", "secret", "header")
        self.assertEqual(url, "http://192.168.0.215/api/")

    def test_query_mode_appends_api_key(self):
        url = unraid_probe.build_url("http://192.168.0.215", "/api/", "s3cret", "query")
        self.assertEqual(url, "http://192.168.0.215/api/?api_key=s3cret")

    def test_both_mode_appends_api_key_too(self):
        url = unraid_probe.build_url("http://192.168.0.215", "/api/", "k", "both")
        self.assertIn("api_key=k", url)

    def test_trailing_slash_in_base_url_does_not_double(self):
        url = unraid_probe.build_url("http://host/", "/api/", "", "header")
        self.assertEqual(url, "http://host/api/")

    def test_missing_key_adds_no_query(self):
        url = unraid_probe.build_url("http://host", "/api/", "", "query")
        self.assertEqual(url, "http://host/api/")


class ProbeGraphqlTest(unittest.TestCase):
    def setUp(self):
        self.gql = unraid_probe.GRAPHQL_QUERIES[0]  # gql-info

    def _probe(self, side_effect, api_key="testkey"):
        with mock.patch.object(unraid_probe.urllib.request, "urlopen",
                               side_effect=side_effect) as urlopen:
            result = unraid_probe.probe_graphql(
                "http://192.168.0.215", self.gql, api_key, 2.0)
        return result, urlopen

    def test_posts_to_graphql_with_x_api_key_header(self):
        captured = {}

        def fake_urlopen(request, timeout):
            captured["url"] = request.full_url
            captured["method"] = request.get_method()
            captured["headers"] = dict(request.headers)
            captured["body"] = request.data
            return FakeResponse(json.dumps({"data": {"info": {"cpu": {}}}}))

        result, _ = self._probe(fake_urlopen)
        self.assertEqual(captured["url"], "http://192.168.0.215/graphql")
        self.assertEqual(captured["method"], "POST")
        self.assertEqual(captured["headers"].get("X-api-key"), "testkey")
        self.assertEqual(json.loads(captured["body"])["query"], self.gql["query"])
        self.assertTrue(result["ok"])

    def test_graphql_errors_in_200_body_mark_result_not_ok(self):
        body = json.dumps({"errors": [{"message": "Field 'info' not found"}]})
        result, _ = self._probe(lambda req, timeout: FakeResponse(body))
        self.assertFalse(result["ok"])
        self.assertIn("GraphQL-fout", result["error"])
        self.assertIn("Field 'info' not found", result["error"])

    def test_graphql_data_success_is_ok(self):
        body = json.dumps({"data": {"info": {"cpu": {"cores": 8}}}})
        result, _ = self._probe(lambda req, timeout: FakeResponse(body))
        self.assertTrue(result["ok"])
        self.assertTrue(result["is_json"])
        self.assertIn("data", result["structure"])

    def test_api_key_is_redacted_from_sample(self):
        body = json.dumps({"data": {"token": "testkey"}})
        result, _ = self._probe(lambda req, timeout: FakeResponse(body))
        self.assertNotIn("testkey", result["sample"])

    def test_http_401_is_reported_as_key_rejected(self):
        error = urllib.error.HTTPError(
            "http://192.168.0.215/graphql", 401, "Unauthorized", {}, io.BytesIO(b"{}"))
        result, _ = self._probe(lambda req, timeout: (_ for _ in ()).throw(error))
        self.assertFalse(result["ok"])
        self.assertEqual(result["status"], 401)
        self.assertIn("401", result["error"])

    def test_connection_refused_is_reported(self):
        error = urllib.error.URLError("offline")
        result, _ = self._probe(lambda req, timeout: (_ for _ in ()).throw(error))
        self.assertFalse(result["ok"])
        self.assertIsNone(result["status"])
        self.assertIn("verbindingsprobleem", result["error"])

    def test_timeout_is_reported(self):
        def raise_timeout(req, timeout):
            raise TimeoutError()

        result, _ = self._probe(raise_timeout)
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"], "timeout")


class ProbeEndpointTest(unittest.TestCase):
    def setUp(self):
        self.endpoint = unraid_probe.ENDPOINTS[0]  # Dashboard.php

    def _probe(self, side_effect, key_mode="header", api_key="testkey"):
        with mock.patch.object(unraid_probe.urllib.request, "urlopen",
                               side_effect=side_effect) as urlopen:
            result = unraid_probe.probe_endpoint(
                "http://192.168.0.215", self.endpoint, api_key, key_mode, 2.0)
        return result, urlopen

    def test_json_success_reports_structure_and_ok(self):
        body = json.dumps({"version": "7.2", "name": "unraid"})
        result, _ = self._probe(lambda req, timeout: FakeResponse(body))
        self.assertTrue(result["ok"])
        self.assertEqual(result["status"], 200)
        self.assertTrue(result["is_json"])
        self.assertIn("version", result["structure"])

    def test_header_key_is_sent_as_x_api_key_header(self):
        captured = {}

        def fake_urlopen(request, timeout):
            captured["headers"] = dict(request.headers)
            captured["url"] = request.full_url
            return FakeResponse("{}")

        result, _ = self._probe(fake_urlopen, key_mode="header")
        self.assertEqual(captured["headers"].get("X-api-key"), "testkey")
        self.assertNotIn("api_key", captured["url"])
        self.assertTrue(result["ok"])

    def test_query_key_mode_puts_key_in_url_not_header(self):
        captured = {}

        def fake_urlopen(request, timeout):
            captured["headers"] = dict(request.headers)
            captured["url"] = request.full_url
            return FakeResponse("{}")

        self._probe(fake_urlopen, key_mode="query")
        self.assertIn("api_key=testkey", captured["url"])
        self.assertNotIn("X-api-key", {k.lower() for k in captured["headers"]})

    def test_non_json_body_is_reported(self):
        result, _ = self._probe(lambda req, timeout: FakeResponse("<html>hi</html>"))
        self.assertTrue(result["ok"])
        self.assertFalse(result["is_json"])
        self.assertIn("geen JSON", result["structure"])

    def test_api_key_is_redacted_from_sample(self):
        body = json.dumps({"token": "testkey", "other": "safe"})
        result, _ = self._probe(lambda req, timeout: FakeResponse(body))
        self.assertNotIn("testkey", result["sample"])
        self.assertIn("***", result["sample"])

    def test_http_401_is_reported_as_key_rejected(self):
        error = urllib.error.HTTPError(
            "http://192.168.0.215/webGui/include/Dashboard.php", 401,
            "Unauthorized", {}, io.BytesIO(b"{}"))
        result, _ = self._probe(lambda req, timeout: (_ for _ in ()).throw(error))
        self.assertFalse(result["ok"])
        self.assertEqual(result["status"], 401)
        self.assertIn("401", result["error"])

    def test_connection_refused_is_reported(self):
        error = urllib.error.URLError("Verbinding geweigerd")
        result, _ = self._probe(lambda req, timeout: (_ for _ in ()).throw(error))
        self.assertFalse(result["ok"])
        self.assertIsNone(result["status"])
        self.assertIn("verbindingsprobleem", result["error"])

    def test_timeout_is_reported(self):
        def raise_timeout(req, timeout):
            raise TimeoutError()

        result, _ = self._probe(raise_timeout)
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"], "timeout")


class SummarizeTest(unittest.TestCase):
    def _result(self, category, ok):
        return {"id": f"{category}-{ok}", "path": f"/{category}", "category": category,
                "confidence": "zeker", "status": 200 if ok else 401, "is_json": ok,
                "structure": "", "sample": "", "error": None if ok else "HTTP-fout 401",
                "ok": ok}

    def test_summary_counts_working_endpoints_per_category(self):
        results = [
            self._result("array", True),
            self._result("array", False),
            self._result("disks", True),
        ]
        summary = unraid_probe.summarize(results)
        by_category = {entry["category"]: entry for entry in summary}
        self.assertEqual(by_category["array"]["total"], 2)
        self.assertEqual(by_category["array"]["working"], 1)
        self.assertEqual(by_category["array"]["working_ids"], ["array-True"])
        self.assertEqual(by_category["disks"]["working"], 1)

    def test_summary_categories_are_sorted(self):
        results = [self._result("vms", True), self._result("array", True)]
        summary = unraid_probe.summarize(results)
        self.assertEqual([entry["category"] for entry in summary], ["array", "vms"])

    def test_summary_with_nothing_working(self):
        results = [self._result("array", False)]
        summary = unraid_probe.summarize(results)
        self.assertEqual(summary[0]["working"], 0)
        self.assertEqual(summary[0]["working_ids"], [])


class MainTest(unittest.TestCase):
    def test_main_json_output_is_machine_readable(self):
        body = json.dumps({"data": {"info": {}}})
        with mock.patch.object(unraid_probe.urllib.request, "urlopen",
                               return_value=FakeResponse(body)):
            with mock.patch.object(sys, "stdout", new_callable=io.StringIO) as out:
                code = unraid_probe.main([
                    "--url", "http://192.168.0.215", "--api-key", "k", "--json"])
        payload = json.loads(out.getvalue())
        self.assertEqual(code, 0)
        expected_total = len(unraid_probe.ENDPOINTS) + len(unraid_probe.GRAPHQL_QUERIES)
        self.assertEqual(payload["total"], expected_total)
        self.assertEqual(payload["working"], expected_total)
        self.assertTrue(all(entry["ok"] for entry in payload["results"]))

    def test_main_human_output_mentions_summary(self):
        error = urllib.error.URLError("offline")
        with mock.patch.object(unraid_probe.urllib.request, "urlopen",
                               side_effect=lambda req, timeout: (_ for _ in ()).throw(error)):
            with mock.patch.object(sys, "stdout", new_callable=io.StringIO) as out:
                unraid_probe.main(["--url", "http://192.168.0.215", "--api-key", "k"])
        text = out.getvalue()
        self.assertIn("Samenvatting", text)
        self.assertIn("Officiële GraphQL API", text)
        expected_total = len(unraid_probe.ENDPOINTS) + len(unraid_probe.GRAPHQL_QUERIES)
        self.assertIn(f"0/{expected_total}", text)


if __name__ == "__main__":
    unittest.main()