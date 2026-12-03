import pytest
from fastapi.testclient import TestClient

from backend.app.main import create_app


def test_global_memory_crud_is_persistent(tmp_path):
    with TestClient(create_app(tmp_path / "memory.sqlite3")) as client:
        created = client.post("/api/memories", json={"content": "用户偏好简洁、条理清楚的中文回答"})
        assert created.status_code == 201
        saved = created.json()
        assert saved["scope"] == "global"
        assert saved["agent_id"] is None

        listed = client.get("/api/memories?scope=global").json()
        assert [item["id"] for item in listed] == [saved["id"]]

        updated = client.patch(f"/api/memories/{saved['id']}", json={"content": "偏好简洁中文"})
        assert updated.status_code == 200
        assert updated.json()["content"] == "偏好简洁中文"

        assert client.delete(f"/api/memories/{saved['id']}").status_code == 204
        assert client.get("/api/memories").json() == []


def test_memory_creation_rejects_agent_scope_and_agent_id(tmp_path):
    with TestClient(create_app(tmp_path / "memory.sqlite3")) as client:
        responses = [
            client.post("/api/memories", json={"content": "private", "scope": "agent", "agent_id": "agent"}),
            client.post("/api/memories", json={"content": "private", "agent_id": "agent"}),
        ]

    assert [response.status_code for response in responses] == [422, 422]


@pytest.mark.parametrize(
    "method,url,params",
    [
        ("get", "/api/memories", {"scope": "agent", "agent_id": "agent"}),
        ("get", "/api/memories", {"scope": "global", "agent_id": "agent"}),
        ("delete", "/api/memories", {"scope": "agent", "agent_id": "agent"}),
        ("delete", "/api/memories", {"scope": "global", "agent_id": "agent"}),
    ],
)
def test_memory_list_and_clear_reject_agent_scope(method, url, params, tmp_path):
    with TestClient(create_app(tmp_path / "memory.sqlite3")) as client:
        response = getattr(client, method)(url, params=params)

    assert response.status_code == 422


def test_global_clear_only_removes_global_memories(tmp_path):
    with TestClient(create_app(tmp_path / "memory.sqlite3")) as client:
        saved = client.post("/api/memories", json={"content": "global"}).json()
        assert client.delete("/api/memories?scope=global").status_code == 204
        assert client.get("/api/memories").json() == []
        assert saved["scope"] == "global"
