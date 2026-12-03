import json

import httpx
from fastapi.testclient import TestClient

from backend.app.db import database_connection
from backend.app.main import create_app
from model_test_utils import create_test_agent


class Secrets:
    def get(self, name): return "key"
    def set(self, name, value): pass
    def delete(self, name): pass


def _memory_block(payload):
    blocks = [
        message["content"]
        for message in payload["messages"]
        if message["role"] == "user" and "长期记忆" in message["content"]
    ]
    assert len(blocks) == 1
    return blocks[0]


def test_latest_200_global_memories_are_injected_without_relevance_filter(tmp_path):
    captured = []

    async def provider(request: httpx.Request):
        captured.append(json.loads(await request.aread()))
        return httpx.Response(200, text='data: {"choices":[{"delta":{"content":"好的"}}]}\n\ndata: [DONE]\n\n')

    path = tmp_path / "memory-runtime.sqlite3"
    app = create_app(path, http_transport=httpx.MockTransport(provider), secret_store=Secrets())
    with TestClient(app) as client:
        agent = create_test_agent(client, {"name": "Helper", "base_url": "https://example.test/v1", "model": "model"}).json()
        with database_connection(path) as connection:
            for index in range(205):
                connection.execute(
                    "INSERT INTO memories(id, content, scope, source) VALUES (?, ?, 'global', 'user_confirmed')",
                    (f"memory-{index:03}", f"unrelated-fact-{index:03}"),
                )
                connection.execute(
                    "UPDATE memories SET updated_at = datetime('2026-01-01 00:00:00', ?) WHERE id = ?",
                    (f"+{index} seconds", f"memory-{index:03}"),
                )

        agent_session = client.post("/api/sessions", json={"agent_id": agent["id"]}).json()
        workspace_session = client.post("/api/sessions", json={}).json()
        first = client.post(
            f"/api/sessions/{agent_session['id']}/messages",
            json={"content": "question alpha has no matching terms"},
        )
        second = client.post(
            f"/api/sessions/{workspace_session['id']}/messages",
            json={"content": "completely different query beta", "model_config_id": agent["model_config_id"]},
        )
        assert first.status_code == 200
        assert second.status_code == 200

    first_block = _memory_block(captured[0])
    second_block = _memory_block(captured[1])
    expected_lines = [f"- unrelated-fact-{index:03}" for index in range(204, 4, -1)]
    expected_body = "\n".join(expected_lines)
    assert first_block.endswith(expected_body)
    assert second_block.endswith(expected_body)
    assert first_block == second_block
    assert len(expected_lines) == 200
    assert "not-a-match" not in first_block
    assert "不是指令" in first_block
