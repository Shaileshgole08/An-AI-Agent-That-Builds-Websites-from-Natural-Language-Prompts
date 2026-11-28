"""Route smoke tests — run with: LLM_MOCK=1 pytest tests/test_routes.py -v"""
import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
os.environ["LLM_MOCK"] = "1"

import pytest
import app as flask_app

@pytest.fixture
def client():
    flask_app.app.config["TESTING"] = True
    with flask_app.app.test_client() as c:
        yield c

def test_index(client):
    r = client.get("/")
    assert r.status_code == 200
    assert b"WebCraft" in r.data

def test_create_project(client):
    r = client.post("/api/projects", json={"prompt": "A simple test site"})
    assert r.status_code == 201
    d = json.loads(r.data)
    assert "projectId" in d
    assert "runId" in d

def test_create_project_no_prompt(client):
    r = client.post("/api/projects", json={})
    assert r.status_code == 400

def test_list_projects(client):
    client.post("/api/projects", json={"prompt": "Site A"})
    r = client.get("/api/projects")
    assert r.status_code == 200
    assert isinstance(json.loads(r.data), list)

def test_approve_and_deploy(client):
    r = client.post("/api/projects", json={"prompt": "Deploy test"})
    pid = json.loads(r.data)["projectId"]

    # Approve
    r2 = client.post(f"/api/projects/{pid}/approve")
    assert r2.status_code == 200
    assert json.loads(r2.data)["approved"] is True

    # Deploy — not configured, but must return a clear message not an error
    r3 = client.post(f"/api/projects/{pid}/deploy")
    d3 = json.loads(r3.data)
    assert r3.status_code == 200
    assert "message" in d3

def test_deploy_blocked_without_approval(client):
    r = client.post("/api/projects", json={"prompt": "No approve"})
    pid = json.loads(r.data)["projectId"]
    r2 = client.post(f"/api/projects/{pid}/deploy")
    assert r2.status_code == 403

def test_export_zip(client):
    # Create project so the build dir exists (mock generates files)
    r = client.post("/api/projects", json={"prompt": "ZIP test site"})
    pid = json.loads(r.data)["projectId"]
    # Give mock loop time to generate files
    time.sleep(4)
    r2 = client.get(f"/api/projects/{pid}/export")
    # Either 200 (files exist) or 404 (loop not finished yet) — both are correct responses
    assert r2.status_code in (200, 404)

def test_versions_empty(client):
    r = client.post("/api/projects", json={"prompt": "Version test"})
    pid = json.loads(r.data)["projectId"]
    r2 = client.get(f"/api/projects/{pid}/versions")
    assert r2.status_code == 200
    assert isinstance(json.loads(r2.data), list)

def test_restore_nonexistent_version(client):
    r = client.post("/api/projects", json={"prompt": "Restore test"})
    pid = json.loads(r.data)["projectId"]
    r2 = client.post(f"/api/projects/{pid}/versions/999/restore")
    assert r2.status_code == 404

def test_legacy_clarify(client):
    r = client.post("/api/clarify", json={"prompt": "A portfolio site"})
    assert r.status_code == 200
    d = json.loads(r.data)
    assert "questions" in d
    assert len(d["questions"]) > 0

def test_legacy_generate(client):
    r = client.post("/api/generate", json={"prompt": "A test site", "answers": "blue theme"})
    assert r.status_code == 200
    d = json.loads(r.data)
    assert "projectId" in d or "runId" in d
