"""Settings, Integrations, Parameters (src/parameters.py)."""

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from core.middleware import INTERNAL_TOOL_HEADER, INTERNAL_TOOL_TOKEN
from routes.parameter_routes import setup_parameter_routes
from src import parameters


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(parameters, "PARAMETERS_FILE", str(tmp_path / "parameters.json"))
    monkeypatch.setenv("AUTH_ENABLED", "false")
    app = FastAPI()
    app.include_router(setup_parameter_routes())
    return TestClient(app)


def test_save_change_and_remove(client, tmp_path):
    assert client.get("/api/parameters").json() == []
    client.post("/api/parameters", json={"name": " unraid_url ", "value": " http://tower "})
    shown = client.post("/api/parameters", json={"name": "UNRAID_API_KEY", "value": "very-secret"}).json()
    assert shown == [{"name": "UNRAID_API_KEY", "value": None}, {"name": "UNRAID_URL", "value": "http://tower"}]
    assert parameters.get_parameter("UNRAID_API_KEY") == "very-secret"
    stored = (tmp_path / "parameters.json").read_text()
    assert "very-secret" not in stored and "tower" not in stored

    client.post("/api/parameters", json={"name": "UNRAID_URL", "value": "http://other"})
    assert parameters.get_parameter("UNRAID_URL") == "http://other"
    assert client.delete("/api/parameters/UNRAID_URL").json() == [{"name": "UNRAID_API_KEY", "value": None}]
    assert parameters.get_parameter("UNRAID_URL", "none") == "none"


@pytest.mark.parametrize("name, value", [("", "x"), ("1A", "x"), ("A B", "x"), ("A", " "), ("A", "two\nlines"), ("A", "x" * 4001)])
def test_refuses_what_cannot_work(client, name, value):
    assert client.post("/api/parameters", json={"name": name, "value": value}).status_code == 400
    assert client.get("/api/parameters").json() == []


def test_a_model_cannot_read_or_change_them(client):
    headers = {INTERNAL_TOOL_HEADER: INTERNAL_TOOL_TOKEN}
    assert client.get("/api/parameters", headers=headers).status_code == 403
    assert client.post("/api/parameters", headers=headers, json={"name": "UNRAID_URL", "value": "http://bad"}).status_code == 403
